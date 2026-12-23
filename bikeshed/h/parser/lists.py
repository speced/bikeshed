"""Markdown and mixed HTML/Markdown list parsing (`<ul>`, `<ol>`, `<dl>`) and indentation stop frames."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ... import messages as m
from ... import t
from .. import elements
from . import html
from .indents import (
    IndentChecker,
    consumeIndentAt,
    findLineEnd,
    formatIndentRequirement,
    isMidLine,
    lineLoc,
    nextLinePos,
    scanLineIndent,
    skipHws,
)
from .nodes import (
    Comment,
    Doctype,
    EndTag,
    ParserNode,
    RawText,
    StartTag,
    makeStartTag,
)
from .parser import parseInlineNodes
from .stream import Stream

if t.TYPE_CHECKING:
    from .stream import MacroNodesCallback

    class BlockRecurseFn(t.Protocol):
        """Callback invoking `blocks.parseBlocks()` for nested list-item bodies."""

        def __call__(
            self,
            s: Stream,
            start: int,
            *,
            minIndent: int = 0,
            minTagDepth: int = 0,
            firstLineTrimmed: bool = False,
            stopAt: ListStop | None = None,
            stopAtTagDepth: int | None = None,
            initialCanStartParagraph: bool = True,
            inheritedPrevNodes: list[ParserNode] | None = None,
        ) -> tuple[list[ParserNode], int]:
            """Parse nested block content inside a list item."""


RULE_RE = re.compile(r"(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_NUMBERED_START_RE = re.compile(r"(-?[0-9]+)\.(?:[ \t]+|$)")
_BULLETED_START_RE = re.compile(r"[*+-](?:[ \t]+|$)")
_DL_START_RE = re.compile(r"(:{1,2})(?:[ \t]+|$)")
_LIST_ITEM_ID_RE = re.compile(r"\{#([^ \t}\r]+)\}(?:[ \t]+|$)")

# Map parent tag -> child tags whose end tag is optional when that parent closes.
_AUTO_CLOSABLE_CHILDREN: dict[str, frozenset[str]] = {
    parent: frozenset(tag for rule in rules for tag in rule.closeTags)
    for parent, rules in elements.AUTO_CLOSE_END_RULES.items()
}


type ListItemKind = t.Literal["bulleted", "numbered", "dt", "dd"]


class HtmlTagPattern(t.NamedTuple):
    """Matches either an opening (`isClose=False`) or closing (`isClose=True`) HTML tag."""

    isClose: bool
    tag: str


class _HtmlListParentMatch(t.NamedTuple):
    matched: bool
    htmlExitTags: tuple[HtmlTagPattern, ...]
    autoCloseEndTags: list[EndTag]


_DL_EXIT_TAGS: tuple[HtmlTagPattern, ...] = (HtmlTagPattern(True, "dl"), HtmlTagPattern(False, "div"))
_DL_DIV_EXIT_TAGS: tuple[HtmlTagPattern, ...] = (HtmlTagPattern(True, "div"), HtmlTagPattern(True, "dl"))
_UL_EXIT_TAGS: tuple[HtmlTagPattern, ...] = (HtmlTagPattern(True, "ul"),)
_OL_EXIT_TAGS: tuple[HtmlTagPattern, ...] = (HtmlTagPattern(True, "ol"),)
_LIST_EXIT_TAGS: dict[str, tuple[HtmlTagPattern, ...]] = {
    "dl": _DL_EXIT_TAGS,
    "ul": _UL_EXIT_TAGS,
    "ol": _OL_EXIT_TAGS,
}


@dataclass(slots=True)
class ListStop:
    """Linked frame describing an enclosing Markdown list so nested blocks know when to exit."""

    baseIndent: int
    itemTypes: tuple[ListItemKind, ...]
    htmlItemTags: tuple[str, ...] = ()
    htmlExitTags: tuple[HtmlTagPattern, ...] = ()
    htmlCloseTag: str | None = None
    hasHtmlContainer: bool = False
    tagDepth: int = 0
    parent: ListStop | None = None


def matchListItemStart(
    chars: str,
    cStart: int,
    lineEnd: int,
    *,
    checkRule: bool = True,
) -> tuple[ListItemKind | None, re.Match[str] | None]:
    """Classify a Markdown list-item marker (`numbered`, `bulleted`, `dt`, `dd`) at `cStart`."""
    ch = chars[cStart]
    if checkRule and ch in ("*", "-") and RULE_RE.match(chars, cStart, lineEnd):
        return None, None
    if (ch == "-" or "0" <= ch <= "9") and (match := _NUMBERED_START_RE.match(chars, cStart, lineEnd)):
        return "numbered", match
    if ch in ("*", "+", "-") and (match := _BULLETED_START_RE.match(chars, cStart, lineEnd)):
        return "bulleted", match
    if ch == ":" and (match := _DL_START_RE.match(chars, cStart, lineEnd)):
        return ("dt" if len(match.group(1)) == 1 else "dd"), match
    return None, None


def isEmptyListMarker(kind: str | None, match: re.Match[str] | None, lineEnd: int) -> bool:
    """Return True if `(kind, match)` is a bulleted or numbered list marker with only spaces/tabs after it."""
    # `_NUMBERED_START_RE` and `_BULLETED_START_RE` already consume trailing `[ \t]+`.
    return kind in ("bulleted", "numbered") and match is not None and match.end() == lineEnd


def shouldStopForList(
    s: Stream,
    lineStart: int,
    lineEnd: int,
    absIndent: int,
    stopAt: ListStop | None,
    *,
    cStart: int | None = None,
) -> bool:
    """Return True if a line at `absIndent` exits any active enclosing list frame in `stopAt`."""
    stop = stopAt
    if stop is None:
        return False
    chars = s.chars
    tags = s.openEls.tags
    nTags = len(tags)
    itemKindChecked = False
    itemKind: ListItemKind | None = None
    htmlChecked = False
    htmlTag: HtmlTagPattern | None = None
    while stop is not None:
        if absIndent < stop.baseIndent:
            return True
        if absIndent == stop.baseIndent:
            if cStart is None:
                cStart = skipHws(chars, lineStart, lineEnd)
            if not itemKindChecked:
                itemKindChecked = True
                if cStart < lineEnd:
                    itemKind, _ = matchListItemStart(chars, cStart, lineEnd)
            stopDepth = stop.tagDepth
            inNestedList = False
            for idx in range(stopDepth, nTags):
                if tags[idx].startTag.tag in ("ul", "ol", "dl"):
                    inNestedList = True
                    break
            if itemKind is not None and itemKind in stop.itemTypes:
                # Inside an explicit HTML item (`htmlCloseTag`), don't exit for a Markdown item
                # belonging to a nested HTML `<ul>`/`<ol>`/`<dl>` opened inside that item.
                if stop.htmlCloseTag is None or not inNestedList:
                    return True
            if stop.htmlItemTags or stop.htmlExitTags:
                if not htmlChecked:
                    htmlChecked = True
                    peek = html.peekHtmlTagAt(s, cStart, lineEnd) if cStart < lineEnd and chars[cStart] == "<" else None
                    htmlTag = HtmlTagPattern(peek.isClose, peek.tagName) if peek is not None else None
                if htmlTag is not None:
                    isClose, tagName = htmlTag
                    if not isClose and tagName in stop.htmlItemTags and not inNestedList:
                        return True
                    if htmlTag in stop.htmlExitTags:
                        if isClose:
                            # Only exit on a closing tag (`</dl>`, `</ul>`, `</div>`) if no matching tag
                            # was opened inside this item above `stopDepth`.
                            hasMatch = False
                            for idx in range(stopDepth, nTags):
                                if tags[idx].startTag.tag == tagName:
                                    hasMatch = True
                                    break
                            if not hasMatch:
                                return True
                        elif stopDepth >= nTags:
                            # Opening exit tag (e.g. `<div>` directly inside `<dl>`) only exits at container depth.
                            return True
        stop = stop.parent
    return False


def blankEndsList(s: Stream, blankLineEnd: int, stopAt: ListStop) -> tuple[bool, int]:
    """Return `(endsList, nextContentPos)` for the blank/comment run starting after `blankLineEnd`.

    Returns `False` when the list continues (sibling item, deeper continuation, or matching close tag)
    so the blank lines remain inside the list; returns `True` when a non-list line follows so the list
    closes before the blank lines.
    """
    chars = s.chars
    length = s.length
    indent = s.config.indent
    j = nextLinePos(blankLineEnd, length)
    while j < length:
        if (nextAfterComment := html.trySkipCommentOrDoctypeLine(s, j)) is not None:
            j = nextAfterComment
            continue
        jEnd = findLineEnd(s, j)
        jCStart, nextAbsIndent = scanLineIndent(chars, j, jEnd, indent)
        if jCStart == jEnd:
            j = nextLinePos(jEnd, length)
            continue
        if nextAbsIndent < stopAt.baseIndent:
            return True, j
        if nextAbsIndent > stopAt.baseIndent:
            return False, j
        if matchListItemStart(chars, jCStart, jEnd)[0] in stopAt.itemTypes:
            return False, j
        if (peek := html.peekHtmlTagAt(s, jCStart, jEnd)) is not None:
            isClose, tagName, _ = peek
            if stopAt.htmlCloseTag is not None and isClose and tagName == stopAt.htmlCloseTag:
                return False, j
            if isClose and any(e.startTag.tag == tagName for e in s.openEls.tags[stopAt.tagDepth :]):
                return False, j
            if not stopAt.hasHtmlContainer and not isClose and tagName in stopAt.htmlItemTags:
                return False, j
        return True, j
    return True, length


def lastNonWsNode(nodes: list[ParserNode]) -> ParserNode | None:
    """Return the last node in `nodes` that is not pure whitespace text, Comment, or Doctype."""
    for node in reversed(nodes):
        if isinstance(node, (Comment, Doctype)):
            continue
        if isinstance(node, RawText) and not node.text.strip():
            continue
        return node
    return None


def effectivePrevNodes(
    nodes: list[ParserNode],
    inheritedPrevNodes: list[ParserNode] | None,
) -> list[ParserNode]:
    """Return `nodes` if it contains any significant node, otherwise `inheritedPrevNodes` (or `[]`)."""
    return nodes if lastNonWsNode(nodes) is not None else (inheritedPrevNodes or [])


def matchHtmlListParent(
    s: Stream,
    minTagDepth: int,
    listTag: str,
    baseIndent: int,
    prevNodes: list[ParserNode],
) -> _HtmlListParentMatch:
    """Check if `s.openEls` has an open HTML list container matching `listTag` at `>= minTagDepth`.

    Returns `_HtmlListParentMatch(matched, htmlExitTags, autoCloseEndTags)`. For a direct container match,
    verifies that the immediately preceding non-whitespace node in `prevNodes` is the container's start tag
    or a valid sibling item end tag (so an unclosed list left open far earlier in the document
    with intervening `<p>`/`<h4>` content does not swallow an unrelated Markdown list). If an
    unclosed HTML list item (`<li>`, `<dt>`, `<dd>`, optionally containing an unclosed `<p>`) is
    open at or past `baseIndent` directly inside a matching HTML list container, pops it from
    `s.openEls` and returns the corresponding `EndTag`s so the Markdown item merges as a sibling
    rather than nesting inside it.
    """
    tags = s.openEls.tags
    n = len(tags)
    if n <= minTagDepth:
        return _HtmlListParentMatch(False, (), [])

    topEntry = tags[-1]
    topTag = topEntry.startTag.tag

    # Case 1: Direct enclosing explicit HTML list container (<ul>, <ol>, <dl>, or <dl> > <div>).
    if topTag == listTag:
        prev = lastNonWsNode(prevNodes)
        if listTag == "dl":
            validPrev = (isinstance(prev, StartTag) and prev.tag == "dl") or (
                isinstance(prev, EndTag) and prev.tag in ("dt", "dd", "div")
            )
            exitTags = _DL_EXIT_TAGS
        else:
            validPrev = (isinstance(prev, StartTag) and prev.tag == listTag) or (
                isinstance(prev, EndTag) and prev.tag == "li"
            )
            exitTags = _LIST_EXIT_TAGS[listTag]
        if validPrev:
            return _HtmlListParentMatch(True, exitTags, [])
        return _HtmlListParentMatch(False, (), [])
    if listTag == "dl" and n >= minTagDepth + 2 and topTag == "div" and tags[-2].startTag.tag == "dl":
        prev = lastNonWsNode(prevNodes)
        if (isinstance(prev, StartTag) and prev.tag == "div") or (
            isinstance(prev, EndTag) and prev.tag in ("dt", "dd")
        ):
            return _HtmlListParentMatch(True, _DL_DIV_EXIT_TAGS, [])
        return _HtmlListParentMatch(False, (), [])

    # Case 2: Unclosed HTML list item directly inside a matching HTML list container.
    # Only merge as a sibling when not indented deeper than the HTML item (deeper means a sublist).
    itemIdx = n - 1
    if topTag == "p" and itemIdx > minTagDepth:
        itemIdx -= 1
    itemEntry = tags[itemIdx]
    itemTag = itemEntry.startTag.tag
    validItemTags = ("dt", "dd") if listTag == "dl" else ("li",)
    if itemTag not in validItemTags or itemIdx <= minTagDepth:
        return _HtmlListParentMatch(False, (), [])

    parentIdx = itemIdx - 1
    parentEntry = tags[parentIdx]
    parentTag = parentEntry.startTag.tag
    if parentTag == listTag:
        exitTags = _LIST_EXIT_TAGS[listTag]
    elif (
        listTag == "dl" and parentIdx > minTagDepth and parentTag == "div" and tags[parentIdx - 1].startTag.tag == "dl"
    ):
        exitTags = _DL_DIV_EXIT_TAGS
    else:
        return _HtmlListParentMatch(False, (), [])

    itemStart = itemEntry.startTag
    # Don't merge across stream boundaries (e.g. an outer `<li>` cannot have its indent compared against a substream).
    if itemStart.s is not s:
        return _HtmlListParentMatch(False, (), [])
    _, itemIndent = scanLineIndent(s.chars, s.currentLineStart(itemStart.start), itemStart.start, s.config.indent)
    if baseIndent > itemIndent:
        return _HtmlListParentMatch(False, (), [])

    endTags: list[EndTag] = []
    while len(tags) > itemIdx:
        entry = s.openEls.popEntry()
        endTags.append(EndTag(tag=entry.startTag.tag))
    return _HtmlListParentMatch(True, exitTags, endTags)


def skipBlanksToNextListItem(
    s: Stream,
    start: int,
    *,
    baseIndent: int,
    itemTypes: tuple[ListItemKind, ...],
    htmlItemTags: tuple[str, ...],
    indentChecker: IndentChecker | None,
) -> tuple[list[ParserNode], int] | None:
    """Skip blank/comment lines after a closed HTML item if another matching list item follows at `baseIndent`."""
    chars = s.chars
    length = s.length
    indent = s.config.indent
    j = start
    while j < length:
        if (nextAfterComment := html.trySkipCommentOrDoctypeLine(s, j)) is not None:
            j = nextAfterComment
            continue
        jEnd = findLineEnd(s, j)
        jCStart, jAbsIndent = scanLineIndent(chars, j, jEnd, indent)
        if jCStart == jEnd:
            j = nextLinePos(jEnd, length)
            continue
        if jAbsIndent != baseIndent:
            return None
        if matchListItemStart(chars, jCStart, jEnd)[0] in itemTypes:
            break
        peek = html.peekHtmlTagAt(s, jCStart, jEnd)
        if peek is not None and not peek.isClose and peek.tagName in htmlItemTags:
            break
        return None
    else:
        return None

    blankNodes: list[ParserNode] = []
    pos = start
    while pos < j:
        if indentChecker is not None:
            indentChecker.checkLine(s, pos)
        if (nextAfterComment := html.trySkipCommentOrDoctypeLine(s, pos, reporter=m.getState())) is not None:
            pos = nextAfterComment
            continue
        posEnd = findLineEnd(s, pos)
        if pos < posEnd:
            blankNodes.append(RawText.fromStream(s, pos, posEnd))
        blankNodes.append(RawText(text="\n"))
        pos = nextLinePos(posEnd, length)
    return blankNodes, j


def closeOpenElementsToDepth(
    s: Stream,
    endPos: int,
    targetDepth: int,
    itemTag: str,
    itemLineNum: int,
) -> list[EndTag]:
    """Close any HTML elements left open on `s.openEls` above `targetDepth` when a Markdown list item ends.

    Silently closes a trailing `<p>` and HTML optional-end-tag children whose unclosed parent is also
    being closed, logging a single error for the unclosed element(s) instead of letting them leak
    onto `s.openEls` across subsequent list items.
    """
    tags = s.openEls.tags
    if len(tags) <= targetDepth:
        return []

    endTags: list[EndTag] = []
    # A trailing unclosed <p> auto-closes cleanly when </li>, </dt>, or </dd> closes.
    if tags[-1].startTag.tag == "p":
        entry = s.openEls.popEntry()
        endTags.append(EndTag.fromStream(s, endPos, endPos, entry.startTag))
    if len(tags) <= targetDepth:
        return endTags

    leaked = list(tags[targetDepth:])
    while len(tags) > targetDepth:
        entry = s.openEls.popEntry()
        endTags.append(EndTag.fromStream(s, endPos, endPos, entry.startTag))

    # Only report elements that aren't validly auto-closed by an unclosed parent being closed here.
    unclosed = []
    for idx, entry in enumerate(leaked):
        tag = entry.startTag.tag
        if idx > 0 and tag in _AUTO_CLOSABLE_CHILDREN.get(leaked[idx - 1].startTag.tag, ()):
            continue
        unclosed.append(entry)

    endLine = s.line(max(0, endPos - 1)) if endPos > 0 else itemLineNum
    itemSpan = (
        f"started on line {itemLineNum}, ended on line {endLine}" if endLine > itemLineNum else f"on line {itemLineNum}"
    )
    if len(unclosed) == 1:
        entry = unclosed[0]
        m.die(
            f"<{entry.startTag.tag}> element was still open at the end of the markdown <{itemTag}> ({itemSpan})",
            lineNum=entry.startTag.loc,
        )
    elif unclosed:
        openList = [f"{x.name} at {x.startTag.loc}" for x in unclosed]
        m.die(
            f"{len(unclosed)} elements were still open at the end of the markdown <{itemTag}> ({itemSpan}).\nOpen tags: {', '.join(openList)}",
            lineNum=unclosed[0].startTag.loc,
        )
    return endTags


def parseHtmlListItem(
    s: Stream,
    lineStart: int,
    *,
    listStartTag: StartTag,
    baseIndent: int,
    itemTypes: tuple[ListItemKind, ...],
    htmlItemTags: tuple[str, ...],
    onMacroNodes: MacroNodesCallback | None,
    outerStopAt: ListStop | None,
    parseSubBlocks: BlockRecurseFn,
    atLineStart: bool = True,
) -> tuple[list[ParserNode], int]:
    """Parse an explicit HTML `<li>`/`<dt>`/`<dd>` item mixed into a synthetic Markdown list."""
    nodes: list[ParserNode] = []
    syntheticEntry = s.openEls.pushSynthetic(listStartTag)
    tagDepthBefore = len(s.openEls.tags)
    if atLineStart:
        bodyStart = consumeIndentAt(s, lineStart, s.config.indent, baseIndent)
        assert bodyStart is not None
    else:
        bodyStart = lineStart
    lineNodes, i = parseInlineNodes(
        s,
        bodyStart,
        stopAtNewline=True,
        minIndent=baseIndent,
        onMacroNodes=onMacroNodes,
        stopAtTagDepth=tagDepthBefore,
    )
    nodes.extend(lineNodes)
    if not s.inOpaqueElement() and not isMidLine(s, i):
        nodes.append(RawText(text="\n"))

    if len(s.openEls.tags) > tagDepthBefore and s.openEls.tags[tagDepthBefore].startTag.tag in htmlItemTags:
        openItemTag = s.openEls.tags[tagDepthBefore].startTag.tag
        itemStop = ListStop(
            baseIndent=baseIndent,
            itemTypes=itemTypes,
            htmlItemTags=htmlItemTags,
            htmlCloseTag=openItemTag,
            tagDepth=len(s.openEls.tags),
            parent=outerStopAt,
        )
        bodyNodes, i = parseSubBlocks(
            s,
            i,
            minIndent=baseIndent,
            minTagDepth=len(s.openEls.tags),
            stopAt=itemStop,
            stopAtTagDepth=tagDepthBefore,
            initialCanStartParagraph=False,
            inheritedPrevNodes=nodes,
        )
        nodes.extend(bodyNodes)

    # Close any inner unclosed tags and auto-close the HTML item itself if its end tag was omitted.
    if len(s.openEls.tags) > tagDepthBefore and s.openEls.tags[tagDepthBefore].startTag.tag in htmlItemTags:
        openItemTag = s.openEls.tags[tagDepthBefore].startTag.tag
        nodes.extend(closeOpenElementsToDepth(s, i, tagDepthBefore + 1, openItemTag, s.line(lineStart)))
        entry = s.openEls.popEntry()
        nodes.append(EndTag(tag=entry.startTag.tag))
    s.openEls.popSynthetic(syntheticEntry)

    return nodes, i


def _describeIndentPrefix(prefix: str) -> str:
    """Format a raw leading-whitespace prefix as a readable tab/space count."""
    tabCount = prefix.count("\t")
    spaceCount = len(prefix) - tabCount
    if tabCount == 0:
        return f"{spaceCount} space{'' if spaceCount == 1 else 's'}"
    tabs = f"{tabCount} tab{'' if tabCount == 1 else 's'}"
    if spaceCount == 0:
        return tabs
    return f"{tabs} and {spaceCount} space{'' if spaceCount == 1 else 's'}"


def _warnPartialListIndent(
    s: Stream,
    lineStart: int,
    prefix: str,
    *,
    basePrefix: str,
    baseLineNum: int,
    itemMinIndent: int,
    isSibling: bool,
) -> None:
    """Warn when a line is indented past a list's marker yet still rounds down to the list's `baseIndent`."""
    got = _describeIndentPrefix(prefix)
    base = _describeIndentPrefix(basePrefix)
    need = formatIndentRequirement(s, itemMinIndent)
    if isSibling:
        msg = (
            f"This list item is indented more than its list ({got} vs. {base} on line {baseLineNum}),"
            + f" but not enough to nest inside it (needs {need}), so it's treated as a sibling item."
            + " Indent it further to nest (or set 'Indent' metadata), or match the list's indentation."
        )
    else:
        msg = (
            f"This line is indented more than the preceding list ({got} vs. {base} on line {baseLineNum}),"
            + f" but not enough to stay inside its last item (needs {need}), so it closes the list."
            + " Indent it further to keep it in the list (or set 'Indent' metadata), or match the list's indentation."
        )
    m.warn(msg, lineNum=lineLoc(s, s.line(lineStart)))


def _checkAfterListIndent(
    s: Stream,
    blankLineEnd: int,
    *,
    baseIndent: int,
    basePrefix: str,
    baseLineNum: int,
    itemMinIndent: int,
) -> None:
    """Warn if the first non-blank line closing a list is indented past `basePrefix` at the same `baseIndent`."""
    chars = s.chars
    length = s.length
    indent = s.config.indent
    j = nextLinePos(blankLineEnd, length)
    while j < length:
        if (nextAfterComment := html.trySkipCommentOrDoctypeLine(s, j)) is not None:
            j = nextAfterComment
            continue
        jEnd = findLineEnd(s, j)
        jCStart, jAbsIndent = scanLineIndent(chars, j, jEnd, indent)
        if jCStart == jEnd:
            j = nextLinePos(jEnd, length)
            continue
        if jAbsIndent == baseIndent:
            jPrefix = chars[j:jCStart]
            if len(jPrefix) > len(basePrefix) and jPrefix.startswith(basePrefix):
                peek = html.peekHtmlTagAt(s, jCStart, jEnd) if chars[jCStart] == "<" else None
                if peek is None or not peek.isClose:
                    _warnPartialListIndent(
                        s,
                        j,
                        jPrefix,
                        basePrefix=basePrefix,
                        baseLineNum=baseLineNum,
                        itemMinIndent=itemMinIndent,
                        isSibling=False,
                    )
        return


def parseList(
    s: Stream,
    firstKind: ListItemKind,
    firstMatch: re.Match[str],
    firstLineStart: int,
    *,
    baseIndent: int,
    minTagDepth: int,
    prevNodes: list[ParserNode],
    indentChecker: IndentChecker | None,
    onMacroNodes: MacroNodesCallback | None,
    outerStopAt: ListStop | None,
    parseSubBlocks: BlockRecurseFn,
) -> tuple[list[ParserNode], int]:
    """Parse a bulleted, numbered, or definition list at `baseIndent` using streaming indentation frames.

    If `s.openEls` already has a matching HTML list container (`<ul>`, `<ol>`, `<dl>`, or `<dl> > <div>`),
    emits items directly into it without creating a synthetic wrapper. Inside a synthetic container,
    also accepts interleaved HTML `<li>`/`<dt>`/`<dd>` items at `baseIndent`.
    """
    if firstKind == "bulleted":
        itemTypes: tuple[ListItemKind, ...] = ("bulleted",)
        htmlItemTags: tuple[str, ...] = ("li",)
        listTag = "ul"
        listAttrs: dict[str, str] = {}
    elif firstKind == "numbered":
        itemTypes = ("numbered",)
        htmlItemTags = ("li",)
        listTag = "ol"
        startNum = int(firstMatch.group(1))
        listAttrs = {} if startNum == 1 else {"start": str(startNum)}
    else:
        itemTypes = ("dt", "dd")
        htmlItemTags = ("dt", "dd")
        listTag = "dl"
        listAttrs = {}

    hasHtmlContainer, htmlExitTags, autoCloseEndTags = matchHtmlListParent(
        s,
        minTagDepth,
        listTag,
        baseIndent,
        prevNodes,
    )
    listLineNum = s.line(firstLineStart)
    nodes: list[ParserNode] = list(autoCloseEndTags)
    listStartTag: StartTag | None = None
    if not hasHtmlContainer:
        s.openEls.autoCloseStartAt(s, listTag, firstLineStart)
        s.openEls.verifyDirectParent(listTag, lineLoc(s, listLineNum))
        listStartTag = makeStartTag(listTag, listLineNum, listAttrs)
        nodes.append(listStartTag)

    listStop = ListStop(
        baseIndent=baseIndent,
        itemTypes=itemTypes,
        htmlItemTags=htmlItemTags,
        htmlExitTags=htmlExitTags,
        hasHtmlContainer=hasHtmlContainer,
        tagDepth=len(s.openEls.tags),
        parent=outerStopAt,
    )
    itemMinIndent = baseIndent + 1
    chars = s.chars
    length = s.length
    indent = s.config.indent
    # Track the first line-start marker's raw prefix to warn on lines indented slightly deeper
    # that still round down to `baseIndent` (impossible when `indent <= 1`; deferred for mid-line `:: 1.`).
    basePrefix: str | None = (
        chars[firstLineStart : firstMatch.start()] if indent > 1 and not isMidLine(s, firstLineStart) else None
    )
    baseLineNum = listLineNum

    curKind: ListItemKind | None = firstKind
    curMatch: re.Match[str] | None = firstMatch
    curHtmlTag: str | None = None
    curHtmlAtLineStart = True
    curLineNum = listLineNum
    i = firstLineStart

    while True:
        if curHtmlTag is not None:
            assert listStartTag is not None
            htmlItemNodes, i = parseHtmlListItem(
                s,
                i,
                listStartTag=listStartTag,
                baseIndent=baseIndent,
                itemTypes=itemTypes,
                htmlItemTags=htmlItemTags,
                onMacroNodes=onMacroNodes,
                outerStopAt=outerStopAt,
                parseSubBlocks=parseSubBlocks,
                atLineStart=curHtmlAtLineStart,
            )
            nodes.extend(htmlItemNodes)
            curHtmlAtLineStart = True
            # If the HTML item closed mid-line, allow another sibling HTML item (e.g. `<li>a</li><li>b</li>`
            # or `<dt>a</dt><dd>b</dd>`) or trailing comments on the same line, otherwise exit the list so
            # non-list trailing content (e.g. `<div>`, `</section>`) parses outside the synthetic container.
            if isMidLine(s, i):
                remEnd = findLineEnd(s, i)
                trailingNodes: list[ParserNode] = []
                curPos = i
                j = skipHws(chars, curPos, remEnd)
                while j < remEnd and chars.startswith("<!--", j):
                    commentNode, afterComment, _ = html.parseComment(s, j, reporter=m.getState())
                    if commentNode is None:
                        break
                    if j > curPos:
                        trailingNodes.append(RawText.fromStream(s, curPos, j))
                    trailingNodes.append(commentNode)
                    curPos = afterComment
                    remEnd = findLineEnd(s, curPos)
                    j = skipHws(chars, curPos, remEnd)
                if j < remEnd:
                    peek = html.peekHtmlTagAt(s, j, remEnd)
                    if peek is not None and not peek.isClose and peek.tagName in htmlItemTags:
                        nodes.extend(trailingNodes)
                        if j > curPos:
                            nodes.append(RawText.fromStream(s, curPos, j))
                        i = j
                        curKind = None
                        curMatch = None
                        curHtmlTag = peek.tagName
                        curHtmlAtLineStart = False
                        continue
                    break
                nodes.extend(trailingNodes)
                if not s.inOpaqueElement():
                    nodes.append(RawText(text="\n"))
                i = nextLinePos(remEnd, length)
            skipped = skipBlanksToNextListItem(
                s,
                i,
                baseIndent=baseIndent,
                itemTypes=itemTypes,
                htmlItemTags=htmlItemTags,
                indentChecker=indentChecker,
            )
            if skipped is None:
                break
            blankNodes, i = skipped
            nodes.extend(blankNodes)
        else:
            assert curKind is not None and curMatch is not None
            itemTag = "li" if curKind in ("bulleted", "numbered") else curKind
            afterMarker = curMatch.end()
            itemAttrs: dict[str, str] = {"data-md": ""}
            if afterMarker < length and chars[afterMarker] == "{":
                curLineEnd = findLineEnd(s, afterMarker)
                if idMatch := _LIST_ITEM_ID_RE.match(chars, afterMarker, curLineEnd):
                    itemAttrs["id"] = idMatch.group(1)
                    afterMarker = idMatch.end()
            nodes.append(makeStartTag(itemTag, curLineNum, itemAttrs))
            itemTagDepth = len(s.openEls.tags)
            s.openEls.pushBlockParent(itemTag)
            itemNodes, i = parseSubBlocks(
                s,
                afterMarker,
                minIndent=itemMinIndent,
                minTagDepth=itemTagDepth,
                firstLineTrimmed=True,
                stopAt=listStop,
            )
            s.openEls.popBlockParent()
            nodes.extend(itemNodes)
            nodes.extend(closeOpenElementsToDepth(s, i, itemTagDepth, itemTag, curLineNum))
            nodes.append(EndTag(tag=itemTag))

        # `parseSubBlocks` returns only at EOF, a list-ending blank line, or a `shouldStopForList` line.
        if i >= length:
            break
        nextEnd = findLineEnd(s, i)
        nextCStart, nextAbsIndent = scanLineIndent(chars, i, nextEnd, indent)
        if nextCStart == nextEnd:
            if basePrefix is not None:
                _checkAfterListIndent(
                    s,
                    nextEnd,
                    baseIndent=baseIndent,
                    basePrefix=basePrefix,
                    baseLineNum=baseLineNum,
                    itemMinIndent=itemMinIndent,
                )
            break
        if nextAbsIndent != baseIndent:
            break
        nextKind, nextMatch = matchListItemStart(chars, nextCStart, nextEnd)
        if nextKind in itemTypes and nextMatch is not None:
            if indent > 1:
                nextPrefix = chars[i:nextCStart]
                if basePrefix is None:
                    basePrefix = nextPrefix
                    baseLineNum = s.line(i)
                elif len(nextPrefix) > len(basePrefix) and nextPrefix.startswith(basePrefix):
                    _warnPartialListIndent(
                        s,
                        i,
                        nextPrefix,
                        basePrefix=basePrefix,
                        baseLineNum=baseLineNum,
                        itemMinIndent=itemMinIndent,
                        isSibling=True,
                    )
            curKind = nextKind
            curMatch = nextMatch
            curHtmlTag = None
            curLineNum = s.line(i)
            continue
        if not hasHtmlContainer:
            peek = html.peekHtmlTagAt(s, nextCStart, nextEnd)
            if peek is not None and not peek.isClose and peek.tagName in htmlItemTags:
                curKind = None
                curMatch = None
                curHtmlTag = peek.tagName
                continue
        break

    if not hasHtmlContainer:
        nodes.append(EndTag(tag=listTag))
    return nodes, i
