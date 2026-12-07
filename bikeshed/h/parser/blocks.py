"""Block-level Markdown parser: headings, rules, paragraphs, blockquotes, block macros, and top-level block loop."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass

from ... import messages as m
from ... import t
from .. import elements
from ..tree import Element
from . import html, lists, macros, markdown
from .indents import (
    IndentChecker,
    consumeIndentAt,
    findLineEnd,
    isMidLine,
    lineLoc,
    nextLinePos,
    scanLineIndent,
    skipHws,
)
from .lists import ListItemKind, ListStop, blankEndsList, effectivePrevNodes, parseList, shouldStopForList
from .nodes import (
    _DIRECT_PARENT_CONTAINERS,
    Comment,
    Doctype,
    EndTag,
    ParentContext,
    ParserNode,
    RawText,
    SelfClosedTag,
    StartTag,
    TagStackEntry,
    isInlineTag,
    isTag,
    makeStartTag,
)
from .parser import parseInlineNodes
from .stream import ParseConfig, Stream

if t.TYPE_CHECKING:
    from .stream import MacroNodesCallback

type RawBlockKind = t.Literal["equals-line", "dash-line", "heading", "rule", "blockquote"] | ListItemKind


class _CommentOnlySentinel(enum.Enum):
    TOKEN = enum.auto()


_COMMENT_ONLY_LINE = _CommentOnlySentinel.TOKEN
# Shared immutable singleton — never mutate in place.
_NEWLINE_NODE = RawText(text="\n")
_EMPTY_PARENT_CONTEXT = ParentContext(None, None)


class _FenceMatch(t.NamedTuple):
    gtDepth: int
    fence: str
    isOpener: bool
    isCloser: bool


class _OpenFence(t.NamedTuple):
    gtDepth: int
    fenceChar: str
    fenceLen: int


_EQUALS_LINE_RE = re.compile(r"={3,}[ \t]*$")
_DASH_LINE_RE = re.compile(r"-{3,}[ \t]*$")
_HEADING_START_RE = re.compile(r"(#{1,5})[ \t]+(?=\S)")
_HEADING_ID_RE = re.compile(r"[ \t]*\{#([^ }]+)\}$")
_HEADING_CLOSING_HASHES_RE = re.compile(r"([ \t]*)(#+)$")
_MULTILINE_HEADING_ID_RE = re.compile(r"\s*\{\s*#([^ }]+)\s*\}\s*$")
_NOTE_START_RE = re.compile(r"(note[:,])(\s*)(.*)", re.I)
_ISSUE_PAREN_START_RE = re.compile(r"issue\(([^)]+)\):(.*)", re.I)
_BLOCK_MATH_DISPLAY_RE = re.compile(r"""(?<![\w._:-])display\s*=\s*(?:"block"|'block'|block(?:\s|>|/|$))""", re.I)
_RAW_BLOCK_START_CHARS = frozenset("=-#*_+:>0123456789")
_LIST_ITEM_START_CHARS = frozenset("*+-:0123456789")


@dataclass(slots=True)
class PendingLine:
    """Pre-parsed non-paragraph line handed back from `parseParagraph()` to `parseBlocks()` to avoid re-parsing."""

    kind: t.Literal["htmlblock", "blank"]
    lineNodes: list[ParserNode]
    nextI: int


@dataclass(slots=True)
class BlockState:
    """Mutable parsing state threaded across recursive block Markdown calls."""

    blockElements: set[str]
    blockquoteWarned: bool = False
    indentChecker: IndentChecker | None = None
    onMacroNodes: MacroNodesCallback | None = None


def parseBlockStream(s: Stream, *, indentChecker: IndentChecker | None = None) -> list[ParserNode]:
    """Parse block-level Markdown and inline HTML/Bikeshed markup from `s` in one pass."""
    assert not s.config.rawHtml
    if s.blockParser is None:
        s.blockParser = parseBlockStream
    state = BlockState(
        blockElements={*s.config.blockElements, "if-wrapper", "bs-macro"},
        indentChecker=indentChecker,
        onMacroNodes=indentChecker.checkMacroNodes if indentChecker is not None else None,
    )
    nodes, _ = parseBlocks(s, 0, state, checkIndents=indentChecker is not None)
    if s.config.markdownInline and s.openEls.hasEmphDelim:
        nodes = markdown.resolveEmphasis(nodes, state.blockElements)
    return nodes


def _reportUnderIndented(s: Stream, lineStart: int, lineEnd: int, minIndent: int) -> None:
    """Log a fatal error for a Markdown line inside a list item that lacks `minIndent` indentation levels."""
    tabs = f"{minIndent} tab{'' if minIndent == 1 else 's'}"
    totalSpaces = minIndent * s.config.indent
    spaces = f"{totalSpaces} space{'' if totalSpaces == 1 else 's'}"
    if s.config.indentChar == "\t":
        detail = tabs
    elif s.config.indentChar == " ":
        detail = spaces
    else:
        detail = f"{tabs} or {spaces}"
    m.die(
        f'Line {s.line(lineStart)} isn\'t indented enough (needs {minIndent} indent{"" if minIndent == 1 else "s"}: {detail}) to be valid Markdown:\n"{s.chars[lineStart:lineEnd]}"',
    )


def _classifyLineNodes(nodes: list[ParserNode]) -> ParserNode | _CommentOnlySentinel | None:
    """Return `None` if `nodes` is blank, `_COMMENT_ONLY_LINE` if a single comment/doctype, else the first non-ws node."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    nLen = len(nodes)
    firstIdx = -1
    for idx in range(nLen):
        node = nodes[idx]
        if type(node) is RawText:
            if node.text and not node.text.isspace():
                firstIdx = idx
                break
        else:
            firstIdx = idx
            break
    if firstIdx == -1:
        return None
    firstNode = nodes[firstIdx]
    if type(firstNode) is Comment or type(firstNode) is Doctype:
        for idx in range(nLen - 1, firstIdx, -1):
            node = nodes[idx]
            if type(node) is RawText:
                if node.text and not node.text.isspace():
                    return firstNode
            else:
                return firstNode
        return _COMMENT_ONLY_LINE
    return firstNode


def stripWsNodes(nodes: list[ParserNode]) -> list[ParserNode]:
    """Return `nodes` with leading and trailing whitespace stripped from outer RawText nodes.

    May return `nodes` uncopied when neither end requires stripping; callers that mutate the
    returned list should copy first.
    """
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    if not nodes:
        return []
    first = nodes[0]
    last = nodes[-1]
    firstNeedsStrip = type(first) is RawText and (not first.text or first.text[0].isspace())
    lastNeedsStrip = type(last) is RawText and (not last.text or last.text[-1].isspace())
    if not firstNeedsStrip and not lastNeedsStrip:
        return nodes
    res = list(nodes)
    if firstNeedsStrip:
        lstripNodes(res)
    if lastNeedsStrip:
        rstripNodes(res)
    return res


def lstripNodes(nodes: list[ParserNode]) -> None:
    """Strip leading whitespace in-place from the start of `nodes`."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    while nodes and type(nodes[0]) is RawText:
        trimmed = nodes[0].text.lstrip()
        if not trimmed:
            nodes.pop(0)
        else:
            if trimmed != nodes[0].text:
                nodes[0] = RawText(s=nodes[0].s, start=nodes[0].start, end=nodes[0].end, text=trimmed)
            break


def rstripNodes(nodes: list[ParserNode]) -> None:
    """Strip trailing whitespace in-place from the end of `nodes`."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    while nodes and type(nodes[-1]) is RawText:
        trimmed = nodes[-1].text.rstrip()
        if not trimmed:
            nodes.pop()
        else:
            if trimmed != nodes[-1].text:
                nodes[-1] = RawText(s=nodes[-1].s, start=nodes[-1].start, end=nodes[-1].end, text=trimmed)
            break


def sliceFirstText(nodes: list[ParserNode], offset: int) -> list[ParserNode]:
    """Return a copy of `nodes` with the first `offset` characters removed from the leading RawText node."""
    if not nodes:
        return []
    first = nodes[0]
    assert isinstance(first, RawText)
    rest = first.text[offset:]
    if rest:
        return [RawText(s=first.s, start=first.start, end=first.end, text=rest), *nodes[1:]]
    return list(nodes[1:])


def isInlineStart(node: ParserNode, blockElements: set[str]) -> bool:
    """Return whether `node` is an inline tag (or non-tag) that can start a Markdown text line."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node check skips isTag() on the dominant RawText path.
    if type(node) is RawText:
        return True
    return not isTag(node) or isInlineTag(node, blockElements)


def matchRawBlockStart(
    s: Stream,
    cStart: int,
    lineEnd: int,
    config: ParseConfig,
) -> tuple[RawBlockKind | None, re.Match[str] | None]:
    """Classify a non-blank line's raw-text Markdown block opener at `cStart`."""
    chars = s.chars
    ch = chars[cStart]
    # Check `ch >= "\x80"` so Unicode digits matched by `_NUMBERED_START_RE`'s `\d` are not skipped.
    if ch not in _RAW_BLOCK_START_CHARS and (ch < "\x80" or not ch.isdigit()):
        return None, None
    if ch == "=" and _EQUALS_LINE_RE.match(chars, cStart, lineEnd):
        return "equals-line", None
    if ch == "-" and _DASH_LINE_RE.match(chars, cStart, lineEnd):
        return "dash-line", None
    if ch == "#" and (match := _HEADING_START_RE.match(chars, cStart, lineEnd)):
        return "heading", match
    if ch in ("*", "-", "_") and lists.RULE_RE.match(chars, cStart, lineEnd):
        return "rule", None
    if ch in _LIST_ITEM_START_CHARS or ch >= "\x80":
        listKind, listMatch = lists.matchListItemStart(chars, cStart, lineEnd, checkRule=False)
        if listKind is not None:
            return listKind, listMatch
    if config.markdownBlockquotes and ch == ">":
        return "blockquote", None
    return None, None


def _isBsMacroStart(s: Stream, cStart: int, lineEnd: int) -> bool:
    """Return True if `cStart` (already verified to be `<`) begins an opening `<bs-macro>` tag."""
    chars = s.chars
    if (
        cStart + 8 < s.length
        and chars[cStart + 1] in ("b", "B")
        and chars[cStart + 1 : cStart + 9].lower() == "bs-macro"
    ):
        peek = html.peekHtmlTagAt(s, cStart, lineEnd)
        return peek is not None and not peek.isClose and peek.tagName == "bs-macro"
    return False


def isFencedCodeStart(s: Stream, cStart: int, lineEnd: int) -> bool:
    """Return True if `cStart` starts a valid fenced code block opener (no backticks in info string)."""
    chars = s.chars
    if cStart >= lineEnd or chars[cStart] not in ("`", "~"):
        return False
    match = markdown.fencedStartRe.match(chars, cStart, lineEnd)
    if match is None:
        return False
    return "`" not in chars[match.end() : lineEnd]


def isBlockHtmlStart(s: Stream, cStart: int, lineEnd: int, blockElements: set[str]) -> bool:
    """Read-only peek: return whether `cStart` begins with a block-level HTML tag."""
    peek = html.peekHtmlTagAt(s, cStart, lineEnd)
    if peek is None:
        return False
    isClose, tagname, afterName = peek
    chars = s.chars
    if tagname == "math":
        if tagname in blockElements:
            return True
        if isClose:
            entry = s.openEls.getDeepestFromTag("math")
            if entry is not None:
                disp = entry.startTag.getAttr("display")
                if disp is not None and disp.lower() == "block":
                    return True
            return False
        gt = chars.find(">", afterName)
        tagSlice = chars[afterName : gt if gt != -1 else lineEnd]
        return bool(_BLOCK_MATH_DISPLAY_RE.search(tagSlice))
    if tagname in elements.INLINE_ELEMENTS:
        return False
    if "-" in tagname and tagname not in blockElements:
        return False
    return True


def peekSetextUnderline(
    s: Stream,
    start: int,
    minIndent: int,
    stopAt: ListStop | None,
) -> tuple[t.Literal["h2", "h3"], int] | None:
    """Peek past comment-only lines for a Setext underline (`===` or `---`), returning `(tagName, nextI)`."""
    chars = s.chars
    length = s.length
    j = start
    while j < length:
        jEnd = findLineEnd(s, j)
        cStart, absIndent = scanLineIndent(chars, j, jEnd, s.config.indent)
        if cStart == jEnd:
            return None
        ch = chars[cStart]
        if ch == "<":
            if (nextAfterComment := html.trySkipCommentOrDoctypeAt(s, cStart, peekOnly=True)) is not None:
                j = nextAfterComment
                continue
            return None
        if ch not in ("=", "-"):
            return None
        if shouldStopForList(s, j, jEnd, absIndent, stopAt):
            return None
        if absIndent < minIndent:
            return None
        nextI = nextLinePos(jEnd, length)
        if ch == "=" and _EQUALS_LINE_RE.match(chars, cStart, jEnd):
            return "h2", nextI
        if ch == "-" and _DASH_LINE_RE.match(chars, cStart, jEnd):
            return "h3", nextI
        return None
    return None


def extractSingleLineHeadingId(
    nodes: list[ParserNode],
    hashes: str,
    loc: str | int,
) -> str | None:
    """Extract any trailing `{#id}` and strip optional closing `#`s from `nodes` in-place."""
    if not nodes or not isinstance(nodes[-1], RawText):
        return None
    lastNode = nodes[-1]
    lastText = lastNode.text
    prefix = lastText

    headingId: str | None = None
    idMatch = _HEADING_ID_RE.search(prefix)
    if idMatch:
        headingId = idMatch.group(1)
        prefix = prefix[: idMatch.start()]

    hashMatch = _HEADING_CLOSING_HASHES_RE.search(prefix)
    if hashMatch:
        ws, closingHashes = hashMatch.group(1), hashMatch.group(2)
        if ws or closingHashes == hashes:
            prefix = prefix[: hashMatch.start()]
            if closingHashes != hashes:
                m.die(
                    f"Markdown heading started with '{hashes}', but ended with '{closingHashes}'.",
                    lineNum=loc,
                )

    if prefix == lastText:
        return headingId
    if prefix:
        nodes[-1] = RawText(
            s=lastNode.s,
            start=lastNode.start,
            end=lastNode.end,
            text=prefix,
        )
    else:
        nodes.pop()
    return headingId


def buildSingleLineHeading(
    lineNum: int,
    hashes: str,
    contentNodes: list[ParserNode],
    *,
    loc: str | int | None = None,
) -> list[ParserNode]:
    """Wrap ATX heading content in `<h2>`-`<h6>` (level = `len(hashes) + 1`), extracting any trailing `{#id}`."""
    headingNodes = list(stripWsNodes(contentNodes))
    headingId = extractSingleLineHeadingId(headingNodes, hashes, lineNum if loc is None else loc)
    headingNodes = stripWsNodes(headingNodes)
    attrs: dict[str, str] = {}
    if headingId:
        attrs["id"] = headingId
    tagName = f"h{len(hashes) + 1}"
    return [
        makeStartTag(tagName, lineNum, attrs),
        *headingNodes,
        EndTag(tag=tagName),
        _NEWLINE_NODE,
    ]


def buildMultiLineHeading(
    lineNum: int,
    tagName: str,
    strippedNodes: list[ParserNode],
) -> list[ParserNode]:
    """Wrap Setext heading content in `<h2>`/`<h3>`, extracting and stripping any trailing `{#id}`."""
    attrs: dict[str, str] = {}
    headingNodes = list(strippedNodes)
    if headingNodes and isinstance(headingNodes[-1], RawText):
        lastText = headingNodes[-1].text
        if match := _MULTILINE_HEADING_ID_RE.search(lastText):
            attrs["id"] = match.group(1)
            prefix = lastText[: match.start()]
            if prefix:
                headingNodes[-1] = RawText(
                    s=headingNodes[-1].s,
                    start=headingNodes[-1].start,
                    end=headingNodes[-1].end,
                    text=prefix,
                )
            else:
                headingNodes.pop()
                rstripNodes(headingNodes)
    return [
        makeStartTag(tagName, lineNum, attrs),
        *headingNodes,
        EndTag(tag=tagName),
        _NEWLINE_NODE,
    ]


def _parseParagraphOpener(
    lineNum: int,
    contentNodes: list[ParserNode],
    cfg: ParseConfig,
) -> tuple[list[ParserNode], list[ParserNode], list[ParserNode]]:
    """Classify a paragraph's leading admonition prefix (`Note:`, `Issue:`, `Assert:`, `Advisement:`), returning `(prefixNodes, contentNodes, endTags)`."""
    endTags: list[ParserNode] = [EndTag(tag="p")]
    if contentNodes and isinstance(contentNodes[0], RawText):
        firstText = contentNodes[0].text
        if firstText and firstText[0] in "nNiIaA":
            lowerPrefix = firstText[:11].lower()
            if matchNote := _NOTE_START_RE.match(firstText):
                contentNodes = sliceFirstText(contentNodes, matchNote.start(3))
                prefixNodes: list[ParserNode] = [
                    makeStartTag("p", lineNum, {"class": cfg.noteClass}),
                    makeStartTag("span", lineNum, {"class": "marker"}),
                    RawText(text=matchNote.group(1)),
                    EndTag(tag="span"),
                ]
                if matchNote.group(2):
                    prefixNodes.append(RawText(text=matchNote.group(2)))
                return prefixNodes, contentNodes, endTags
            if lowerPrefix.startswith("issue:"):
                contentNodes = sliceFirstText(contentNodes, 6)
                return [makeStartTag("p", lineNum, {"class": cfg.issueClass})], contentNodes, endTags
            if lowerPrefix.startswith("assert:"):
                return [makeStartTag("p", lineNum, {"class": cfg.assertionClass})], contentNodes, endTags
            if lowerPrefix.startswith("advisement:"):
                contentNodes = sliceFirstText(contentNodes, 11)
                prefixNodes = [
                    makeStartTag("p", lineNum),
                    makeStartTag("strong", lineNum, {"class": cfg.advisementClass}),
                ]
                return prefixNodes, contentNodes, [EndTag(tag="strong"), EndTag(tag="p")]
            if match := _ISSUE_PAREN_START_RE.match(firstText):
                contentNodes = sliceFirstText(contentNodes, match.start(2))
                return (
                    [makeStartTag("p", lineNum, {"bs-remote-issue-id": match.group(1), "class": cfg.issueClass})],
                    contentNodes,
                    endTags,
                )
    return [makeStartTag("p", lineNum)], contentNodes, endTags


def parseParagraph(
    s: Stream,
    lineNum: int,
    firstStrippedNodes: list[ParserNode],
    *,
    initialRelIndent: int,
    startAfterLine1: int,
    state: BlockState,
    minIndent: int,
    stopAt: ListStop | None,
    stopAtTagDepth: int | None = None,
    checkIndents: bool,
) -> tuple[list[ParserNode], int, PendingLine | None]:
    """Build a `<p>` block starting with `firstStrippedNodes` and consume continuation lines."""
    # pylint: disable=protected-access,unidiomatic-typecheck
    prefixNodes, contentNodes, endTags = _parseParagraphOpener(lineNum, list(firstStrippedNodes), s.config)

    i = startAfterLine1
    chars = s.chars
    length = s.length
    cfg = s.config
    cfgInOpaque = cfg.inOpaque
    indent = cfg.indent
    openEls = s.openEls
    tags = openEls.tags
    indentChecker = state.indentChecker if checkIndents else None
    blockElements = state.blockElements
    onMacroNodes = state.onMacroNodes
    rawBlockStartChars = _RAW_BLOCK_START_CHARS
    pending: PendingLine | None = None

    while i < length:
        if stopAtTagDepth is not None and len(tags) <= stopAtTagDepth:
            break
        if indentChecker is not None and not cfgInOpaque and openEls._opaqueCount == 0:
            indentChecker.checkLine(s, i)
        nl = chars.find("\n", i)
        lineEnd = length if nl == -1 else nl
        cStart, absIndent = scanLineIndent(chars, i, lineEnd, indent)
        if cStart == lineEnd:
            break
        firstCh = chars[cStart]
        if firstCh == "<" and (nextAfterComment := html.trySkipCommentOrDoctypeAt(s, cStart)) is not None:
            i = nextAfterComment
            continue
        if stopAt is not None and shouldStopForList(s, i, lineEnd, absIndent, stopAt, cStart=cStart):
            break
        underIndented = absIndent < minIndent
        if underIndented:
            # Insufficiently indented line inside a list item; only consume if
            # initialRelIndent == 0 and it's a plain text line (otherwise let parseBlocks handle it).
            if initialRelIndent > 0:
                break
        elif absIndent - minIndent < initialRelIndent:
            break
        # Check `firstCh >= "\x80"` too for Unicode digits in ordered list markers (`_NUMBERED_START_RE`).
        if firstCh in rawBlockStartChars or firstCh >= "\x80":
            rawKind, _ = matchRawBlockStart(s, cStart, lineEnd, cfg)
            if rawKind is not None:
                break
        if firstCh == "<" and _isBsMacroStart(s, cStart, lineEnd):
            break

        if underIndented or minIndent == 0:
            bodyStart = i
        else:
            consumed = consumeIndentAt(s, i, indent, minIndent)
            assert consumed is not None
            bodyStart = consumed

        lineNodes, nextI = parseInlineNodes(
            s,
            bodyStart,
            stopAtNewline=True,
            minIndent=minIndent,
            onMacroNodes=onMacroNodes,
            stopAtTagDepth=stopAtTagDepth,
        )
        # Fast path: printable ASCII (`"!" <= ch <= "~"`) is guaranteed non-whitespace without calling `.isspace()`,
        # so a leading non-whitespace RawText is guaranteed non-blank, non-comment, and inline-start.
        if (
            lineNodes
            and type(lineNodes[0]) is RawText
            and (t0 := lineNodes[0].text)
            and (("!" <= t0[0] <= "~") or not t0.isspace())
        ):
            if underIndented:
                _reportUnderIndented(s, i, lineEnd, minIndent)
            contentNodes.append(_NEWLINE_NODE)
            contentNodes.extend(lineNodes)
            i = nextI
            continue
        if lineNodes and (type(lineNodes[0]) is StartTag or type(lineNodes[0]) is EndTag):
            classified: ParserNode | _CommentOnlySentinel | None = lineNodes[0]
        else:
            classified = _classifyLineNodes(lineNodes)
        if classified is None:
            pending = PendingLine(kind="blank", lineNodes=lineNodes, nextI=nextI)
            break
        if classified is _COMMENT_ONLY_LINE:
            i = nextI
            continue
        if underIndented:
            _reportUnderIndented(s, i, lineEnd, minIndent)
        if not isInlineStart(classified, blockElements):
            pending = PendingLine(kind="htmlblock", lineNodes=lineNodes, nextI=nextI)
            break
        contentNodes.append(_NEWLINE_NODE)
        contentNodes.extend(lineNodes)
        i = nextI

    rstripNodes(contentNodes)
    prefixNodes.extend(contentNodes)
    prefixNodes.extend(endTags)
    if not isMidLine(s, i):
        prefixNodes.append(_NEWLINE_NODE)
    return prefixNodes, i, pending


def matchFenceAt(s: Stream, contentStart: int, lineEnd: int) -> _FenceMatch | None:
    """If `contentStart` (after stripping nested `>` markers) starts with a code fence, return `_FenceMatch`."""
    chars = s.chars
    pos = skipHws(chars, contentStart, lineEnd)
    gtDepth = 0
    while pos < lineEnd and chars[pos] == ">":
        gtDepth += 1
        pos = skipHws(chars, pos + 1, lineEnd)
    if pos >= lineEnd or chars[pos] not in ("`", "~"):
        return None
    match = markdown.fencedStartRe.match(chars, pos, lineEnd)
    if match is None:
        return None
    isOpener = "`" not in chars[match.end() : lineEnd]
    isCloser = skipHws(chars, match.end(), lineEnd) == lineEnd
    return _FenceMatch(gtDepth, match.group(0), isOpener, isCloser)


def bqLineAllowsLazyContinuation(
    s: Stream,
    contentStart: int,
    lineEnd: int,
    blockElements: set[str],
) -> bool | None:
    """Return whether a blockquote line's stripped content leaves a paragraph open for lazy continuation.

    Returns `None` for single-line standalone comments/doctypes (which are transparent).
    """
    chars = s.chars
    pos = skipHws(chars, contentStart, lineEnd)
    while pos < lineEnd and chars[pos] == ">":
        pos = skipHws(chars, pos + 1, lineEnd)
    if pos >= lineEnd:
        return False
    afterComment = html.trySkipCommentOrDoctypeAt(s, pos, peekOnly=True)
    # Only single-line comments/doctypes are transparent (multi-line ones advance past `nextLinePos(lineEnd)`).
    if afterComment is not None and afterComment == nextLinePos(lineEnd, s.length):
        return None
    if isFencedCodeStart(s, pos, lineEnd):
        return False
    if isBlockHtmlStart(s, pos, lineEnd, blockElements):
        return False
    rawKind, rawMatch = matchRawBlockStart(s, pos, lineEnd, s.config)
    if rawKind is None:
        return True
    if rawKind in ("bulleted", "numbered", "dt", "dd"):
        assert rawMatch is not None
        return bqLineAllowsLazyContinuation(s, rawMatch.end(), lineEnd, blockElements)
    return False


def _isLazyContinuationLine(s: Stream, cStart: int, lineEnd: int, blockElements: set[str]) -> bool:
    """Return True if a non-`>` line at `cStart` is a plain text line eligible to lazily continue a blockquote."""
    rawKind, _ = matchRawBlockStart(s, cStart, lineEnd, s.config)
    return (
        rawKind is None
        and not isFencedCodeStart(s, cStart, lineEnd)
        and not isBlockHtmlStart(s, cStart, lineEnd, blockElements)
    )


def _autoClosePreLineParagraph(
    s: Stream,
    tagName: str,
    lineStart: int,
    *,
    preLineTopP: TagStackEntry | None,
    preLineHasBuriedP: bool,
    preLineTagDepth: int,
    preLineParentContext: ParentContext,
    hasContainer: bool,
) -> tuple[int, ParentContext]:
    """Auto-close an HTML `<p>` that was open prior to an inline-parsed line now becoming a block (`<p>` or Setext heading).

    Because inline parsing ran before we knew line 1 would become a block, it may have pushed inline
    tags above the pre-existing `<p>`; popping by snapshotted index `preLineTagDepth - 1` closes that
    `<p>` without disturbing tags opened on line 1 itself.
    """
    if (
        preLineTopP is not None
        and preLineTagDepth - 1 < len(s.openEls.tags)
        and s.openEls.tags[preLineTagDepth - 1] is preLineTopP
    ):
        s.openEls.popEntry(preLineTagDepth - 1)
        preLineTagDepth -= 1
        if hasContainer:
            preLineParentContext = s.openEls.directParentContext(preLineTagDepth)
    elif preLineHasBuriedP and s.openEls.inTagContext("p"):
        s.openEls.autoCloseStartAt(s, tagName, lineStart)
    return preLineTagDepth, preLineParentContext


def parseBlockquote(
    s: Stream,
    lineStart: int,
    cStart: int,
    lineEnd: int,
    *,
    bqAbsIndent: int,
    state: BlockState,
    stopAt: ListStop | None,
    checkIndents: bool,
) -> tuple[list[ParserNode], int]:
    """Collect consecutive `>`-prefixed (and lazy-continuation) lines and parse them recursively in a child Stream."""
    chars = s.chars
    length = s.length
    indent = s.config.indent
    lineNum = s.line(lineStart)
    s.openEls.autoCloseStartAt(s, "blockquote", lineStart)
    s.openEls.verifyDirectParent("blockquote", lineLoc(s, lineNum))

    if not state.blockquoteWarned and not s.config.markdownBlockquotesExplicit:
        state.blockquoteWarned = True
        m.warn(
            f"Line {lineNum} looks like the start of a markdown blockquote.\nIf this is intended, please set `Markup Shorthands: markdown-blockquotes yes`; if not, set it to `no`.\nSee https://speced.github.io/bikeshed/#md-blockquote for details.",
        )

    # Tracks an open fenced code block so lazy continuation is disabled until a matching closer at the same depth.
    openFence: _OpenFence | None = None
    canLazyContinue = False
    subLines: list[str] = []
    # Track stripped prefix widths per line so errors inside the child stream report accurate columns.
    colOffsets: list[int] = []

    def observeBqContent(contentStart: int, contentEnd: int) -> None:
        """Update open-fence and lazy-continuation eligibility after consuming a blockquote line."""
        nonlocal openFence, canLazyContinue
        fence = matchFenceAt(s, contentStart, contentEnd)
        if openFence is not None:
            if (
                fence is not None
                and fence.gtDepth == openFence.gtDepth
                and fence.fence[0] == openFence.fenceChar
                and len(fence.fence) >= openFence.fenceLen
                and fence.isCloser
            ):
                openFence = None
            canLazyContinue = False
            return
        if fence is not None and fence.isOpener:
            openFence = _OpenFence(fence.gtDepth, fence.fence[0], len(fence.fence))
            canLazyContinue = False
            return
        allows = bqLineAllowsLazyContinuation(s, contentStart, contentEnd, state.blockElements)
        if allows is not None:
            canLazyContinue = allows

    def consumeQuotedLine(physStart: int, gtPos: int, endPos: int) -> None:
        """Strip one `>` prefix (and optional space/tab), record line content and column offset, and update state."""
        afterGt = gtPos + 1
        if afterGt < endPos and chars[afterGt] in (" ", "\t"):
            afterGt += 1
        subLines.append(chars[afterGt:endPos])
        colOffsets.append((afterGt - physStart) + s.colOffset(s.lineIndex(gtPos)))
        observeBqContent(afterGt, endPos)

    # Use `currentLineStart(cStart)` (not `lineStart`) because on a list item's first line (`* > quote`),
    # `lineStart` starts past the list marker rather than at column 0.
    consumeQuotedLine(s.currentLineStart(cStart), cStart, lineEnd)

    i = nextLinePos(lineEnd, length)
    while i < length:
        curLineStart = i
        curLineEnd = findLineEnd(s, curLineStart)
        curCStart, curAbsIndent = scanLineIndent(chars, curLineStart, curLineEnd, indent)

        # Blank line without `>` always terminates the blockquote.
        if curCStart == curLineEnd:
            break

        # Handle comment-only lines without `>` inside a blockquote: preserve their line count
        # if the blockquote continues afterward, otherwise stop before them.
        if chars[curCStart] != ">" and (
            afterComment := html.trySkipCommentOrDoctypeLine(s, curLineStart, peekOnly=True)
        ):
            # Peek past consecutive comment-only lines to see if the blockquote continues.
            peekI = afterComment
            while peekI < length:
                if (nextC := html.trySkipCommentOrDoctypeLine(s, peekI, peekOnly=True)) is not None:
                    peekI = nextC
                    continue
                break
            continues = False
            if peekI < length:
                pEnd = findLineEnd(s, peekI)
                pCStart, pAbsIndent = scanLineIndent(chars, peekI, pEnd, indent)
                if pCStart < pEnd:
                    if pAbsIndent >= bqAbsIndent and not shouldStopForList(s, peekI, pEnd, pAbsIndent, stopAt):
                        if chars[pCStart] == ">":
                            continues = True
                        elif canLazyContinue and _isLazyContinuationLine(s, pCStart, pEnd, state.blockElements):
                            continues = True
            if not continues:
                break
            curCommentI = curLineStart
            while curCommentI < peekI:
                if checkIndents and state.indentChecker is not None:
                    state.indentChecker.checkLine(s, curCommentI)
                nextCommentI = html.trySkipCommentOrDoctypeLine(s, curCommentI, peekOnly=True)
                assert nextCommentI is not None
                # Preserve exact physical lines of the comment so child stream line numbers stay 1:1.
                commentSlice = chars[curCommentI:nextCommentI]
                if commentSlice.endswith("\n"):
                    commentSlice = commentSlice[:-1]
                commentStartIdx = s.lineIndex(curCommentI)
                for offsetIdx, commentLine in enumerate(commentSlice.split("\n")):
                    subLines.append(commentLine)
                    colOffsets.append(s.colOffset(commentStartIdx + offsetIdx))
                curCommentI = nextCommentI
            i = peekI
            continue

        if curAbsIndent < bqAbsIndent:
            break
        if shouldStopForList(s, curLineStart, curLineEnd, curAbsIndent, stopAt):
            break

        if chars[curCStart] == ">":
            if checkIndents and state.indentChecker is not None:
                state.indentChecker.checkLine(s, curLineStart)
            consumeQuotedLine(curLineStart, curCStart, curLineEnd)
            i = nextLinePos(curLineEnd, length)
            continue

        # Potential lazy continuation line: only allowed after an open paragraph
        # (CommonMark §5.1) and only if it's a plain text line.
        if not canLazyContinue or not _isLazyContinuationLine(s, curCStart, curLineEnd, state.blockElements):
            break

        if checkIndents and state.indentChecker is not None:
            state.indentChecker.checkLine(s, curLineStart)
        subLines.append(chars[curCStart:curLineEnd])
        colOffsets.append((curCStart - curLineStart) + s.colOffset(s.lineIndex(curLineStart)))
        i = nextLinePos(curLineEnd, length)

    # Preserve a trailing newline so inline constructs that inspect `s[self.end] == "\n"`
    # (like trailing possessive `|var|'`) behave identically inside blockquotes.
    hadTrailingNewline = i > lineStart and chars[i - 1] == "\n"
    subChars = "\n".join(subLines)
    if hadTrailingNewline:
        subChars += "\n"
        colOffsets.append(0)
    subStream = s.subStream(
        context=s.config.context,
        chars=subChars,
        startLine=lineNum,
        colOffsets=colOffsets,
        openEls=s.openEls,
        depth=s.depth,
    )
    s.openEls.pushBlockParent("blockquote")
    innerNodes, _ = parseBlocks(
        subStream,
        0,
        state,
        minTagDepth=len(s.openEls.tags),
        checkIndents=False,
    )
    s.openEls.popBlockParent()
    return [
        makeStartTag("blockquote", lineNum),
        *innerNodes,
        EndTag(tag="blockquote"),
        _NEWLINE_NODE,
    ], i


def parseBlockBsMacro(
    s: Stream,
    lineStart: int,
    cStart: int,
    lineEnd: int,
    *,
    state: BlockState,
    minIndent: int,
    minTagDepth: int,
    prevNodes: list[ParserNode],
    underIndented: bool,
    checkIndents: bool,
) -> tuple[list[ParserNode], int, bool]:
    """Parse a block-level `<bs-macro>` starting at `cStart` and expand the macro or its fallback via `parseBlocks()`."""
    startTag, afterStart, _ = html.parseStartTag(s, cStart)
    if not isinstance(startTag, StartTag) or startTag.tag != "bs-macro":
        restNodes, nextI = parseInlineNodes(
            s,
            cStart + 1,
            stopAtNewline=True,
            minIndent=minIndent,
            onMacroNodes=state.onMacroNodes,
        )
        fallbackOut: list[ParserNode] = [RawText.fromStream(s, cStart, cStart + 1, "&#60;"), *restNodes]
        if not s.inOpaqueElement():
            fallbackOut.append(_NEWLINE_NODE)
        return fallbackOut, nextI, True

    fallbackText, afterClose, _ = html.parseBsMacroToEnd(s, afterStart, startTag)
    if fallbackText is None:
        return [], s.length, False

    resolved = macros.resolveBsMacro(s, startTag, fallbackText, afterStart, openEls=s.openEls)
    expandedNodes: list[ParserNode] = []
    if resolved.nodes is not None:
        expandedNodes = resolved.nodes
        if s.openEls.tags:
            s.openEls.applyPreparsedFragment(expandedNodes)
        if state.onMacroNodes is not None and expandedNodes:
            state.onMacroNodes(expandedNodes, True)
    elif resolved.stream is not None:
        # Save/reset/restore `hasEmphDelim` across the shared `TagStack` so emphasis inside the macro
        # resolves locally without leaking across macro boundaries or clobbering the outer flag.
        prevHasEmph = resolved.stream.openEls.hasEmphDelim
        resolved.stream.openEls.hasEmphDelim = False
        expandedNodes, _ = parseBlocks(
            resolved.stream,
            0,
            state,
            minTagDepth=minTagDepth,
            inheritedPrevNodes=prevNodes,
            checkIndents=checkIndents and resolved.kind == "fallback",
        )
        if resolved.stream.config.markdownInline and resolved.stream.openEls.hasEmphDelim and expandedNodes:
            expandedNodes = markdown.resolveEmphasis(expandedNodes, state.blockElements)
        resolved.stream.openEls.hasEmphDelim = prevHasEmph
        if resolved.kind == "macro" and state.onMacroNodes is not None and expandedNodes:
            state.onMacroNodes(expandedNodes, True)

    afterLineEnd = findLineEnd(s, afterClose)
    if skipHws(s.chars, afterClose, afterLineEnd) == afterLineEnd:
        nextI = nextLinePos(afterLineEnd, s.length)
        tailNodes: list[ParserNode] = []
    else:
        tailNodes, nextI = parseInlineNodes(
            s,
            afterClose,
            stopAtNewline=True,
            minIndent=minIndent,
            onMacroNodes=state.onMacroNodes,
        )

    producedContent = _classifyLineNodes(expandedNodes) is not None or _classifyLineNodes(tailNodes) is not None
    if underIndented and producedContent:
        _reportUnderIndented(s, lineStart, lineEnd, minIndent)

    outNodes: list[ParserNode] = []
    if expandedNodes:
        outNodes.extend(expandedNodes)
        if not tailNodes and not s.inOpaqueElement():
            last = outNodes[-1]
            if not (isinstance(last, RawText) and last.text.endswith("\n")):
                outNodes.append(_NEWLINE_NODE)
    if tailNodes:
        outNodes.extend(tailNodes)
        if not s.inOpaqueElement():
            outNodes.append(_NEWLINE_NODE)
    elif not expandedNodes:
        outNodes.append(_NEWLINE_NODE)
    return outNodes, nextI, producedContent


def _makeListBodyParser(state: BlockState, *, checkIndents: bool) -> lists.BlockRecurseFn:
    """Bind `state` and `checkIndents` into a `BlockRecurseFn` callback for `lists.parseList()`."""

    def _recurse(
        s: Stream,
        start: int,
        *,
        minIndent: int = 0,
        minTagDepth: int = 0,
        firstLineTrimmed: bool = False,
        stopAt: ListStop | None = None,
        stopAtTagDepth: int | None = None,
        initialCanStartParagraph: bool = True,
    ) -> tuple[list[ParserNode], int]:
        return parseBlocks(
            s,
            start,
            state,
            minIndent=minIndent,
            minTagDepth=minTagDepth,
            firstLineTrimmed=firstLineTrimmed,
            stopAt=stopAt,
            stopAtTagDepth=stopAtTagDepth,
            initialCanStartParagraph=initialCanStartParagraph,
            checkIndents=checkIndents,
        )

    return _recurse


def _parseInlineBlockLine(
    s: Stream,
    nodes: list[ParserNode],
    *,
    lineStart: int,
    lineEnd: int,
    bodyStart: int,
    cStart: int,
    relIndent: int,
    underIndented: bool,
    wasFirstLineTrimmed: bool,
    state: BlockState,
    minIndent: int,
    stopAt: ListStop | None,
    stopAtTagDepth: int | None,
    canStartParagraph: bool,
    checkIndents: bool,
) -> tuple[int, bool, PendingLine | None]:
    """Parse a non-opener logical line in inline/HTML mode and resolve Setext headings, paragraphs, or bare text."""
    # pylint: disable=protected-access,unidiomatic-typecheck
    openEls = s.openEls
    cfgInOpaque = s.config.inOpaque
    tags = openEls.tags
    # Snapshot `<p>` state before inline parsing; if line 1 turns into a block (`<p>` or Setext heading),
    # `_autoClosePreLineParagraph()` uses this to close the prior `<p>` even if line 1 pushed inline tags.
    preLineTagDepth = len(tags)
    preLineTopP = tags[-1] if preLineTagDepth and tags[-1].startTag.tag == "p" else None
    preLineHasBuriedP = preLineTopP is None and openEls._pCount > 0

    # When a line will be wrapped in a Markdown `<p>` or Setext heading, push a temporary
    # `"p"` block parent so inline tags on line 1 (e.g. `<b>`, `<dfn>`) don't trigger
    # duplicate direct-child errors on an enclosing `<ul>`/`<ol>`/`<dl>` alongside `<p>`.
    # Both `preLineParentContext` and this guard only matter when an HTML container is open.
    chars = s.chars
    hasContainer = openEls._containerCount > 0
    preLineParentContext = openEls.directParentContext(preLineTagDepth) if hasContainer else _EMPTY_PARENT_CONTEXT
    willWrapLine = False
    if canStartParagraph and hasContainer:
        firstCh = chars[cStart]
        willWrapLine = (
            not (firstCh == "<" and isBlockHtmlStart(s, cStart, lineEnd, state.blockElements))
            and not (firstCh in ("`", "~") and isFencedCodeStart(s, cStart, lineEnd))
            and not (firstCh == "[" and macros.isMacroStart(s, cStart + 1))
        )
    if willWrapLine:
        openEls.pushBlockParent("p", tagDepth=preLineTagDepth)
    lineNodes, nextI = parseInlineNodes(
        s,
        bodyStart,
        stopAtNewline=True,
        minIndent=minIndent,
        onMacroNodes=state.onMacroNodes,
        atLineStart=wasFirstLineTrimmed,
        stopAtTagDepth=stopAtTagDepth,
    )
    if willWrapLine:
        openEls.popBlockParent()

    stoppedMidLine = isMidLine(s, nextI)

    # Fast path: printable ASCII (`"!" <= ch <= "~"`) is guaranteed non-whitespace without calling `.isspace()`,
    # so a leading non-whitespace RawText is guaranteed non-blank, non-comment, and inline-start.
    if (
        lineNodes
        and type(lineNodes[0]) is RawText
        and (t0 := lineNodes[0].text)
        and (("!" <= t0[0] <= "~") or not t0.isspace())
    ):
        if underIndented:
            _reportUnderIndented(s, lineStart, lineEnd, minIndent)
    else:
        if lineNodes and (type(lineNodes[0]) is StartTag or type(lineNodes[0]) is EndTag):
            classified: ParserNode | _CommentOnlySentinel | None = lineNodes[0]
        else:
            classified = _classifyLineNodes(lineNodes)
        if classified is None:
            # e.g. <pre class=metadata> stripped to empty, or empty optional macro.
            nodes.extend(lineNodes)
            if not cfgInOpaque and openEls._opaqueCount == 0 and not stoppedMidLine:
                nodes.append(_NEWLINE_NODE)
            return nextI, True, None
        if classified is _COMMENT_ONLY_LINE:
            return nextI, canStartParagraph, None
        if underIndented:
            # Deferred until after inline parsing so stripped metadata blocks or empty optional
            # macros inside a list item do not falsely trigger under-indentation errors.
            _reportUnderIndented(s, lineStart, lineEnd, minIndent)
        if not isInlineStart(classified, state.blockElements):
            nodes.extend(lineNodes)
            if not cfgInOpaque and openEls._opaqueCount == 0 and not stoppedMidLine:
                nodes.append(_NEWLINE_NODE)
            return nextI, False, None

    # Plain text line: check Setext heading first (skipping peek when next line can't start with =/-/</hws),
    # then paragraph vs bare text.
    if (
        not stoppedMidLine
        and nextI < s.length
        and chars[nextI] in ("=", "-", "<", " ", "\t")
        and (setext := peekSetextUnderline(s, nextI, minIndent, stopAt)) is not None
    ):
        headingTag, afterUnderline = setext
        preLineTagDepth, preLineParentContext = _autoClosePreLineParagraph(
            s,
            headingTag,
            lineStart,
            preLineTopP=preLineTopP,
            preLineHasBuriedP=preLineHasBuriedP,
            preLineTagDepth=preLineTagDepth,
            preLineParentContext=preLineParentContext,
            hasContainer=hasContainer,
        )
        lineNum = s.line(lineStart)
        if preLineParentContext.parent in _DIRECT_PARENT_CONTAINERS:
            openEls.verifyDirectParent(headingTag, lineLoc(s, lineNum), parentContext=preLineParentContext)
        # Skip/validate any intervening comment/doctype lines and check indent on underline.
        scanI = nextI
        while scanI < afterUnderline:
            if checkIndents and state.indentChecker is not None and not cfgInOpaque and openEls._opaqueCount == 0:
                state.indentChecker.checkLine(s, scanI)
            if (afterC := html.trySkipCommentOrDoctypeLine(s, scanI)) is not None:
                scanI = afterC
                continue
            break
        nodes.extend(buildMultiLineHeading(lineNum, headingTag, stripWsNodes(lineNodes)))
        return afterUnderline, False, None

    if canStartParagraph:
        preLineTagDepth, preLineParentContext = _autoClosePreLineParagraph(
            s,
            "p",
            lineStart,
            preLineTopP=preLineTopP,
            preLineHasBuriedP=preLineHasBuriedP,
            preLineTagDepth=preLineTagDepth,
            preLineParentContext=preLineParentContext,
            hasContainer=hasContainer,
        )
        lineNum = s.line(lineStart)
        if preLineParentContext.parent in _DIRECT_PARENT_CONTAINERS:
            openEls.verifyDirectParent("p", lineLoc(s, lineNum), parentContext=preLineParentContext)
        if hasContainer:
            openEls.pushBlockParent("p", tagDepth=preLineTagDepth)
        paraNodes, afterParaI, pending = parseParagraph(
            s,
            lineNum,
            stripWsNodes(lineNodes),
            initialRelIndent=relIndent,
            startAfterLine1=nextI,
            state=state,
            minIndent=minIndent,
            stopAt=stopAt,
            stopAtTagDepth=stopAtTagDepth,
            checkIndents=checkIndents,
        )
        if hasContainer:
            openEls.popBlockParent()
        nodes.extend(paraNodes)
        return afterParaI, False, pending

    nodes.extend(lineNodes)
    if not cfgInOpaque and openEls._opaqueCount == 0 and not stoppedMidLine:
        nodes.append(_NEWLINE_NODE)
    return nextI, False, None


def parseBlocks(
    s: Stream,
    start: int,
    state: BlockState,
    *,
    minIndent: int = 0,
    minTagDepth: int = 0,
    firstLineTrimmed: bool = False,
    stopAt: ListStop | None = None,
    stopAtTagDepth: int | None = None,
    initialCanStartParagraph: bool = True,
    inheritedPrevNodes: list[ParserNode] | None = None,
    checkIndents: bool = False,
) -> tuple[list[ParserNode], int]:
    """Parse block-level Markdown + HTML/inline Bikeshed markup from `s` starting at `start`."""
    # pylint: disable=protected-access
    nodes: list[ParserNode] = []
    i = start
    chars = s.chars
    length = s.length
    cfg = s.config
    cfgInOpaque = cfg.inOpaque
    indent = cfg.indent
    openEls = s.openEls
    tags = openEls.tags
    metadataSpans = s.metadataSpans
    indentChecker = state.indentChecker if checkIndents else None
    onMacroNodes = state.onMacroNodes
    rawBlockStartChars = _RAW_BLOCK_START_CHARS
    canStartParagraph = initialCanStartParagraph
    pending: PendingLine | None = None
    listBodyParser: lists.BlockRecurseFn | None = None
    # Tracks the first non-blank line after a verified non-ending blank run inside a list to avoid O(K^2) lookahead.
    listContinuesUntil = -1

    while i < length or pending is not None:
        if pending is not None:
            p = pending
            pending = None
            i = p.nextI
            nodes.extend(p.lineNodes)
            if not cfgInOpaque and openEls._opaqueCount == 0 and not isMidLine(s, i):
                nodes.append(_NEWLINE_NODE)
            canStartParagraph = p.kind == "blank"
            if stopAtTagDepth is not None and len(tags) <= stopAtTagDepth:
                break
            continue

        if stopAtTagDepth is not None and len(tags) <= stopAtTagDepth:
            break

        if cfgInOpaque or openEls._opaqueCount > 0:
            # An unclosed opaque element (e.g., opened inside a blockquote) must not
            # trigger Markdown block constructs until its closing tag is encountered.
            firstLineTrimmed = False
            lineNodes, i = parseInlineNodes(
                s,
                i,
                stopAtNewline=True,
                minIndent=minIndent,
                onMacroNodes=onMacroNodes,
                stopAtTagDepth=stopAtTagDepth,
            )
            nodes.extend(lineNodes)
            if not cfgInOpaque and openEls._opaqueCount == 0 and not isMidLine(s, i):
                nodes.append(_NEWLINE_NODE)
            canStartParagraph = False
            continue

        wasFirstLineTrimmed = firstLineTrimmed
        firstLineTrimmed = False
        lineStart = i

        if wasFirstLineTrimmed:
            # First line of a list item: the list marker (and its leading indent) were already
            # consumed by parseList(), so `lineStart` starts at the item's effective `minIndent`.
            nl = chars.find("\n", lineStart)
            lineEnd = length if nl == -1 else nl
            bodyStart = lineStart
            cStart, relIndent = scanLineIndent(chars, bodyStart, lineEnd, indent)
            absIndent = minIndent + relIndent
            if cStart == lineEnd:
                # Empty remainder on a list item's opening line (e.g. `*\n`).
                if bodyStart < lineEnd:
                    nodes.append(RawText.fromStream(s, bodyStart, lineEnd))
                nodes.append(_NEWLINE_NODE)
                canStartParagraph = True
                i = lineEnd + 1 if lineEnd < length else length
                continue
            if chars[cStart] == "<" and (nextAfterComment := html.trySkipCommentOrDoctypeAt(s, cStart)) is not None:
                i = nextAfterComment
                continue
            underIndented = False
        else:
            if metadataSpans and (metaEnd := metadataSpans.get(lineStart)) is not None:
                nodes.append(_NEWLINE_NODE)
                canStartParagraph = True
                i = metaEnd + 1 if metaEnd < length and chars[metaEnd] == "\n" else metaEnd
                continue
            if indentChecker is not None:
                indentChecker.checkLine(s, lineStart)
            nl = chars.find("\n", lineStart)
            lineEnd = length if nl == -1 else nl
            cStart, absIndent = scanLineIndent(chars, lineStart, lineEnd, indent)
            if cStart == lineEnd:
                if stopAt is not None and lineStart >= listContinuesUntil:
                    endsList, nextContentPos = blankEndsList(s, lineEnd, stopAt)
                    if endsList:
                        break
                    listContinuesUntil = nextContentPos
                if lineStart < lineEnd:
                    nodes.append(RawText.fromStream(s, lineStart, lineEnd))
                nodes.append(_NEWLINE_NODE)
                canStartParagraph = True
                i = lineEnd + 1 if lineEnd < length else length
                continue
            if chars[cStart] == "<" and (nextAfterComment := html.trySkipCommentOrDoctypeAt(s, cStart)) is not None:
                i = nextAfterComment
                continue
            if stopAt is not None and shouldStopForList(s, lineStart, lineEnd, absIndent, stopAt, cStart=cStart):
                break
            if absIndent < minIndent:
                underIndented = True
                bodyStart = lineStart
                relIndent = 0
            elif minIndent == 0:
                underIndented = False
                bodyStart = lineStart
                relIndent = absIndent
            else:
                underIndented = False
                consumed = consumeIndentAt(s, lineStart, indent, minIndent)
                assert consumed is not None
                bodyStart = consumed
                relIndent = absIndent - minIndent

        firstCh = chars[cStart]
        # Check `firstCh >= "\x80"` too for Unicode digits in ordered list markers (`_NUMBERED_START_RE`).
        if firstCh in rawBlockStartChars or firstCh >= "\x80":
            rawKind, rawMatch = matchRawBlockStart(s, cStart, lineEnd, cfg)
        else:
            rawKind, rawMatch = None, None
        if rawKind is not None:
            if underIndented:
                _reportUnderIndented(s, lineStart, lineEnd, minIndent)
            if rawKind == "heading":
                assert rawMatch is not None
                headingLineNum = s.line(lineStart)
                headingTag = f"h{len(rawMatch.group(1)) + 1}"
                openEls.autoCloseStartAt(s, headingTag, lineStart)
                openEls.verifyDirectParent(headingTag, lineLoc(s, headingLineNum))
                openEls.pushBlockParent(headingTag)
                headingContent, i = parseInlineNodes(
                    s,
                    rawMatch.end(),
                    stopAtNewline=True,
                    minIndent=minIndent,
                    onMacroNodes=onMacroNodes,
                )
                openEls.popBlockParent()
                nodes.extend(
                    buildSingleLineHeading(
                        headingLineNum,
                        rawMatch.group(1),
                        headingContent,
                        loc=lineLoc(s, headingLineNum),
                    ),
                )
                canStartParagraph = False
                continue
            if rawKind in ("rule", "dash-line"):
                openEls.autoCloseStartAt(s, "hr", lineStart)
                openEls.verifyDirectParent("hr", lineLoc(s, s.line(lineStart)))
                nodes.append(SelfClosedTag.fromElement(Element.newEmpty("hr")))
                nodes.append(_NEWLINE_NODE)
                canStartParagraph = False
                i = lineEnd + 1 if lineEnd < length else length
                continue
            if rawKind == "equals-line":
                # Orphan `===` with no preceding text line is emitted bare.
                nodes.append(RawText.fromStream(s, bodyStart, lineEnd))
                nodes.append(_NEWLINE_NODE)
                canStartParagraph = False
                i = lineEnd + 1 if lineEnd < length else length
                continue
            if rawKind in ("bulleted", "numbered", "dt", "dd"):
                assert rawMatch is not None
                if listBodyParser is None:
                    listBodyParser = _makeListBodyParser(state, checkIndents=checkIndents)
                listNodes, i = parseList(
                    s,
                    rawKind,
                    rawMatch,
                    lineStart,
                    baseIndent=absIndent,
                    minTagDepth=minTagDepth,
                    prevNodes=effectivePrevNodes(nodes, inheritedPrevNodes),
                    indentChecker=indentChecker,
                    onMacroNodes=onMacroNodes,
                    outerStopAt=stopAt,
                    parseSubBlocks=listBodyParser,
                )
                nodes.extend(listNodes)
                if isMidLine(s, i):
                    # An HTML list item closed mid-line with non-list content following on the same
                    # line (e.g. `<li>a</li><div>` or `<li>a</li></section>`); parse the remainder
                    # outside the closed list without treating mid-line spaces as line indentation.
                    nl = chars.find("\n", i)
                    remEnd = length if nl == -1 else nl
                    remCStart = skipHws(chars, i, remEnd)
                    if remCStart == remEnd:
                        if i < remEnd:
                            nodes.append(RawText.fromStream(s, i, remEnd))
                        nodes.append(_NEWLINE_NODE)
                        canStartParagraph = True
                        i = remEnd + 1 if remEnd < length else length
                    else:
                        i, canStartParagraph, pending = _parseInlineBlockLine(
                            s,
                            nodes,
                            lineStart=i,
                            lineEnd=remEnd,
                            bodyStart=i,
                            cStart=remCStart,
                            relIndent=0,
                            underIndented=False,
                            wasFirstLineTrimmed=False,
                            state=state,
                            minIndent=minIndent,
                            stopAt=stopAt,
                            stopAtTagDepth=stopAtTagDepth,
                            canStartParagraph=False,
                            checkIndents=checkIndents,
                        )
                else:
                    canStartParagraph = False
                continue
            if rawKind == "blockquote":
                bqNodes, i = parseBlockquote(
                    s,
                    lineStart,
                    cStart,
                    lineEnd,
                    bqAbsIndent=absIndent,
                    state=state,
                    stopAt=stopAt,
                    checkIndents=checkIndents,
                )
                nodes.extend(bqNodes)
                canStartParagraph = False
                continue

        if firstCh == "<" and _isBsMacroStart(s, cStart, lineEnd):
            macroNodes, i, producedContent = parseBlockBsMacro(
                s,
                lineStart,
                cStart,
                lineEnd,
                state=state,
                minIndent=minIndent,
                minTagDepth=minTagDepth,
                prevNodes=effectivePrevNodes(nodes, inheritedPrevNodes),
                underIndented=underIndented,
                checkIndents=checkIndents,
            )
            nodes.extend(macroNodes)
            canStartParagraph = not producedContent
            continue

        i, canStartParagraph, pending = _parseInlineBlockLine(
            s,
            nodes,
            lineStart=lineStart,
            lineEnd=lineEnd,
            bodyStart=bodyStart,
            cStart=cStart,
            relIndent=relIndent,
            underIndented=underIndented,
            wasFirstLineTrimmed=wasFirstLineTrimmed,
            state=state,
            minIndent=minIndent,
            stopAt=stopAt,
            stopAtTagDepth=stopAtTagDepth,
            canStartParagraph=canStartParagraph,
            checkIndents=checkIndents,
        )

    return nodes, i
