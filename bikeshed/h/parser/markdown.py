"""Inline Markdown constructs (emphasis, code spans, links, escapes) and fenced code blocks."""

from __future__ import annotations

import itertools
import re
import unicodedata
from dataclasses import dataclass

from ... import messages as m
from ... import t
from .. import elements
from ..tree import Element
from .html import CharRefContext, isDatablockClass, parseCharRef
from .nodes import (
    EmphDelim,
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
    TagNodeT,
    isInlineTag,
)
from .preds import isControl, isWhitespace
from .result import Err, Ok
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import ResultT
    from .stream import ExperimentalNodesFn

codeSpanStartRe = re.compile(r"`+")
# A few common lengths to pre-compile for speed.
codeSpanEnd1Re = re.compile(r"([^`])(`)([^`]|$)")
codeSpanEnd2Re = re.compile(r"([^`])(``)([^`]|$)")

fencedStartRe = re.compile(r"`{3,}|~{3,}")

_MARKDOWN_ESCAPE_CHARS = frozenset(r"""\!"#$%&'()*+,-./:;<=>?@[]^_`{|}~""")
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
_INLINE_EMPH_EXTRA_TAGS = frozenset({"ins", "del"})
_AUTO_CLOSE_START_TAGS = (
    elements.AUTO_CLOSE_P_START_ELEMENTS
    | frozenset(elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS)
    | frozenset(elements.AUTO_CLOSE_START_RULES)
)
_AUTO_CLOSE_END_TAGS = elements.AUTO_CLOSE_P_END_ELEMENTS | frozenset(elements.AUTO_CLOSE_END_RULES)
_AUTO_CLOSABLE_TAGS: frozenset[str] = frozenset(
    {"p"}
    | {tag for rules in elements.AUTO_CLOSE_START_RULES.values() for closeTags, _ in rules for tag in closeTags}
    | {tag for rules in elements.AUTO_CLOSE_END_RULES.values() for closeTags, _ in rules for tag in closeTags},
)


def parseEmphasisRun(s: Stream, start: int) -> ResultT[RawText]:
    """Parse a contiguous run of `*` characters at `start`, returning an `EmphDelim` if CommonMark-flanking or plain `RawText`."""
    if s[start] != "*":
        return Err(start)
    chars = s.chars
    length = s.length
    end = start + 1
    while end < length and chars[end] == "*":
        end += 1

    beforeChar = s[start - 1]
    afterChar = s[end]
    beforeIsWs = beforeChar == "" or beforeChar.isspace()
    afterIsWs = afterChar == "" or afterChar.isspace()
    beforeIsPunct = not beforeIsWs and unicodedata.category(beforeChar)[0] in ("P", "S")
    afterIsPunct = not afterIsWs and unicodedata.category(afterChar)[0] in ("P", "S")

    # CommonMark 6.2 flanking rules for `*` (intraword emphasis is permitted for `*`).
    canOpen = not afterIsWs and (not afterIsPunct or beforeIsWs or beforeIsPunct)
    canClose = not beforeIsWs and (not beforeIsPunct or afterIsWs or afterIsPunct)
    if not canOpen and not canClose:
        return Ok(RawText.fromStream(s, start, end), end)
    return Ok(EmphDelim.fromDelim(s, start, end, canOpen=canOpen, canClose=canClose), end)


@dataclass(slots=True)
class _DelimEntry:
    """One `*` delimiter run in the CommonMark doubly-linked delimiter stack."""

    pos: int
    nodeIdx: int
    delim: EmphDelim
    count: int
    origCount: int
    canOpen: bool
    canClose: bool
    leftPos: int
    rightPos: int
    prev: _DelimEntry | None = None
    next: _DelimEntry | None = None


def _isInlineEmphTag(node: TagNodeT, blockElements: t.Collection[str]) -> bool:
    """Return True if `node` is an inline HTML tag that emphasis may span across."""
    return isInlineTag(node, blockElements, _INLINE_EMPH_EXTRA_TAGS)


def _resolveDelimFrame(
    delims: list[_DelimEntry],
    openTagsAfter: dict[int, list[StartTag]],
    closeTagsBefore: dict[int, list[EndTag]],
    remaining: dict[int, tuple[int, int]],
) -> None:
    """Run the CommonMark emphasis-matching algorithm on `delims`, recording tag insertions by `nodeIdx`."""
    if not delims:
        return

    for k, entry in enumerate(delims):
        entry.pos = k
        entry.prev = delims[k - 1] if k > 0 else None
        entry.next = delims[k + 1] if k + 1 < len(delims) else None

    def unlink(entry: _DelimEntry) -> None:
        """Remove `entry` from the active doubly-linked delimiter stack in O(1)."""
        if entry.prev is not None:
            entry.prev.next = entry.next
        if entry.next is not None:
            entry.next.prev = entry.prev
        entry.prev = None
        entry.next = None

    # Track the lowest unmatched search boundary per `(closer.origCount % 3, closer.canOpen)` for O(N) time.
    openersBottom: dict[tuple[int, bool], int] = {}
    closer: _DelimEntry | None = delims[0]
    while closer is not None:
        if not closer.canClose or closer.count == 0:
            closer = closer.next
            continue

        bottomKey = (closer.origCount % 3, closer.canOpen)
        bottom = openersBottom.get(bottomKey, -1)
        opener = closer.prev
        foundOpener: _DelimEntry | None = None
        while opener is not None and opener.pos > bottom:
            if opener.canOpen and opener.count > 0:
                oddMatch = (
                    (opener.canClose or closer.canOpen)
                    and closer.origCount % 3 != 0
                    and (opener.origCount + closer.origCount) % 3 == 0
                )
                if not oddMatch:
                    foundOpener = opener
                    break
            opener = opener.prev

        if foundOpener is None:
            openersBottom[bottomKey] = closer.pos - 1
            nextCloser = closer.next
            if not closer.canOpen:
                unlink(closer)
            closer = nextCloser
            continue

        useDelims = 2 if (foundOpener.count >= 2 and closer.count >= 2) else 1
        tagName = "strong" if useDelims == 2 else "em"

        openEnd = foundOpener.rightPos
        openStart = openEnd - useDelims
        foundOpener.rightPos = openStart
        foundOpener.count -= useDelims

        closeStart = closer.leftPos
        closeEnd = closeStart + useDelims
        closer.leftPos = closeEnd
        closer.count -= useDelims

        assert foundOpener.delim.s is not None and closer.delim.s is not None
        startTag = StartTag.fromElement(Element.newEmpty(tagName), foundOpener.delim.s, openStart, openEnd)
        endTag = EndTag.fromStream(closer.delim.s, closeStart, closeEnd, startTag)
        openTagsAfter.setdefault(foundOpener.nodeIdx, []).append(startTag)
        closeTagsBefore.setdefault(closer.nodeIdx, []).append(endTag)

        # Drop all delimiters strictly between opener and closer in O(1).
        foundOpener.next = closer
        closer.prev = foundOpener

        if foundOpener.count == 0:
            unlink(foundOpener)
        if closer.count == 0:
            nextCloser = closer.next
            unlink(closer)
            closer = nextCloser

    for entry in delims:
        remaining[entry.nodeIdx] = (entry.leftPos, entry.rightPos)


def _autoCloseTagTop(
    frameTags: list[str | None],
    delimsByDepth: dict[int, list[_DelimEntry]],
    closeTags: tuple[str, ...],
    *,
    openTagsAfter: dict[int, list[StartTag]],
    closeTagsBefore: dict[int, list[EndTag]],
    remaining: dict[int, tuple[int, int]],
    stopTags: tuple[str, ...] | None = None,
) -> None:
    """Flush and pop the top frame if its tag matches `closeTags` (without crossing `stopTags`)."""
    if len(frameTags) <= 1:
        return
    topTag = frameTags[-1]
    if stopTags and topTag in stopTags:
        return
    if topTag in closeTags:
        if delims := delimsByDepth.pop(len(frameTags) - 1, None):
            _resolveDelimFrame(delims, openTagsAfter, closeTagsBefore, remaining)
        frameTags.pop()


def _autoCloseEmphFramesForStart(
    tag: str,
    frameTags: list[str | None],
    delimsByDepth: dict[int, list[_DelimEntry]],
    *,
    openTagsAfter: dict[int, list[StartTag]],
    closeTagsBefore: dict[int, list[EndTag]],
    remaining: dict[int, tuple[int, int]],
) -> None:
    """Apply HTML optional-end-tag auto-closing rules for opening `tag` on the emphasis frame stack."""
    if len(frameTags) <= 1:
        return
    if tag in elements.AUTO_CLOSE_P_START_ELEMENTS:
        _autoCloseTagTop(
            frameTags,
            delimsByDepth,
            ("p",),
            openTagsAfter=openTagsAfter,
            closeTagsBefore=closeTagsBefore,
            remaining=remaining,
        )
    if pScopes := elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS.get(tag):
        _autoCloseTagTop(
            frameTags,
            delimsByDepth,
            ("p",),
            openTagsAfter=openTagsAfter,
            closeTagsBefore=closeTagsBefore,
            remaining=remaining,
            stopTags=pScopes,
        )
    if rules := elements.AUTO_CLOSE_START_RULES.get(tag):
        for closeTags, stopTags in rules:
            _autoCloseTagTop(
                frameTags,
                delimsByDepth,
                closeTags,
                openTagsAfter=openTagsAfter,
                closeTagsBefore=closeTagsBefore,
                remaining=remaining,
                stopTags=stopTags,
            )


def _autoCloseEmphFramesForEnd(
    tag: str,
    frameTags: list[str | None],
    delimsByDepth: dict[int, list[_DelimEntry]],
    *,
    openTagsAfter: dict[int, list[StartTag]],
    closeTagsBefore: dict[int, list[EndTag]],
    remaining: dict[int, tuple[int, int]],
) -> None:
    """Apply HTML optional-end-tag auto-closing rules for closing `tag` on the emphasis frame stack."""
    if len(frameTags) <= 1:
        return
    if tag in elements.AUTO_CLOSE_P_END_ELEMENTS:
        _autoCloseTagTop(
            frameTags,
            delimsByDepth,
            ("p",),
            openTagsAfter=openTagsAfter,
            closeTagsBefore=closeTagsBefore,
            remaining=remaining,
        )
    if rules := elements.AUTO_CLOSE_END_RULES.get(tag):
        for closeTags, stopTags in rules:
            _autoCloseTagTop(
                frameTags,
                delimsByDepth,
                closeTags,
                openTagsAfter=openTagsAfter,
                closeTagsBefore=closeTagsBefore,
                remaining=remaining,
                stopTags=stopTags,
            )


def resolveEmphasis(nodes: list[ParserNode], blockElements: t.Collection[str] = ()) -> list[ParserNode]:
    """Resolve `EmphDelim` nodes in `nodes` into balanced `<em>`/`<strong>` tags using CommonMark rules scoped per HTML element."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    delimIndices = [idx for idx, node in enumerate(nodes) if type(node) is EmphDelim]
    if not delimIndices:
        return nodes

    openTagsAfter: dict[int, list[StartTag]] = {}
    closeTagsBefore: dict[int, list[EndTag]] = {}
    remaining: dict[int, tuple[int, int]] = {}

    frameTags: list[str | None] = [None]
    depth = 0
    delimsByDepth: dict[int, list[_DelimEntry]] = {}
    trailingNewline = False
    autoCloseStartTags = _AUTO_CLOSE_START_TAGS
    autoCloseEndTags = _AUTO_CLOSE_END_TAGS
    autoClosableTags = _AUTO_CLOSABLE_TAGS
    lastDelimIdx = delimIndices[-1]

    for idx, node in enumerate(itertools.islice(nodes, lastDelimIdx + 1)):
        if type(node) is RawText:
            if not delimsByDepth or depth not in delimsByDepth:
                continue
            text = node.text
            if "\n" in text:
                if _BLANK_LINE_RE.search(text) or (trailingNewline and text.split("\n", 1)[0].strip(" \t") == ""):
                    _resolveDelimFrame(delimsByDepth.pop(depth), openTagsAfter, closeTagsBefore, remaining)
                trailingNewline = text.rsplit("\n", 1)[1].strip(" \t") == ""
            elif text.strip(" \t") != "":
                trailingNewline = False
        elif type(node) is StartTag:
            tag = node.tag
            if depth > 0 and frameTags[-1] in autoClosableTags and tag in autoCloseStartTags:
                _autoCloseEmphFramesForStart(
                    tag,
                    frameTags,
                    delimsByDepth,
                    openTagsAfter=openTagsAfter,
                    closeTagsBefore=closeTagsBefore,
                    remaining=remaining,
                )
                depth = len(frameTags) - 1
            if delimsByDepth and depth in delimsByDepth and not _isInlineEmphTag(node, blockElements):
                _resolveDelimFrame(delimsByDepth.pop(depth), openTagsAfter, closeTagsBefore, remaining)
            frameTags.append(tag)
            depth += 1
            trailingNewline = False
        elif type(node) is EndTag:
            tag = node.tag
            if depth > 0 and frameTags[-1] in autoClosableTags and tag in autoCloseEndTags:
                _autoCloseEmphFramesForEnd(
                    tag,
                    frameTags,
                    delimsByDepth,
                    openTagsAfter=openTagsAfter,
                    closeTagsBefore=closeTagsBefore,
                    remaining=remaining,
                )
                depth = len(frameTags) - 1
            if depth > 0:
                if frameTags[-1] == tag:
                    if delimsByDepth and (delims := delimsByDepth.pop(depth, None)):
                        _resolveDelimFrame(delims, openTagsAfter, closeTagsBefore, remaining)
                    frameTags.pop()
                    depth -= 1
                else:
                    for matchIdx in range(depth - 1, 0, -1):
                        if frameTags[matchIdx] == tag:
                            while depth >= matchIdx:
                                if delimsByDepth and (delims := delimsByDepth.pop(depth, None)):
                                    _resolveDelimFrame(delims, openTagsAfter, closeTagsBefore, remaining)
                                frameTags.pop()
                                depth -= 1
                            break
            if delimsByDepth and depth in delimsByDepth and not _isInlineEmphTag(node, blockElements):
                _resolveDelimFrame(delimsByDepth.pop(depth), openTagsAfter, closeTagsBefore, remaining)
            trailingNewline = False
        elif type(node) is EmphDelim:
            count = len(node.text)
            entry = _DelimEntry(
                pos=0,
                nodeIdx=idx,
                delim=node,
                count=count,
                origCount=count,
                canOpen=node.canOpen,
                canClose=node.canClose,
                leftPos=node.start,
                rightPos=node.end,
            )
            frameDelims = delimsByDepth.get(depth)
            if frameDelims is None:
                delimsByDepth[depth] = [entry]
            else:
                frameDelims.append(entry)
            trailingNewline = False
        elif type(node) is SafeText:
            if not delimsByDepth or depth not in delimsByDepth:
                continue
            text = node.text
            if "\n" in text:
                if _BLANK_LINE_RE.search(text) or (trailingNewline and text.split("\n", 1)[0].strip(" \t") == ""):
                    _resolveDelimFrame(delimsByDepth.pop(depth), openTagsAfter, closeTagsBefore, remaining)
                trailingNewline = text.rsplit("\n", 1)[1].strip(" \t") == ""
            elif text.strip(" \t") != "":
                trailingNewline = False
        elif type(node) is SelfClosedTag or type(node) is RawElement or type(node) is SafeElement:
            tag = node.tag
            if depth > 0 and frameTags[-1] in autoClosableTags and tag in autoCloseStartTags:
                _autoCloseEmphFramesForStart(
                    tag,
                    frameTags,
                    delimsByDepth,
                    openTagsAfter=openTagsAfter,
                    closeTagsBefore=closeTagsBefore,
                    remaining=remaining,
                )
                depth = len(frameTags) - 1
            if delimsByDepth and depth in delimsByDepth and not _isInlineEmphTag(node, blockElements):
                _resolveDelimFrame(delimsByDepth.pop(depth), openTagsAfter, closeTagsBefore, remaining)
            trailingNewline = False

    if delimsByDepth:
        for depth in sorted(delimsByDepth, reverse=True):
            _resolveDelimFrame(delimsByDepth[depth], openTagsAfter, closeTagsBefore, remaining)

    out: list[ParserNode] = []
    prevIdx = 0
    nNodes = len(nodes)
    for idx in delimIndices:
        if idx > prevIdx:
            out.extend(nodes[prevIdx:idx])
        delimNode = nodes[idx]
        assert isinstance(delimNode, EmphDelim)
        closes = closeTagsBefore.get(idx)
        if closes:
            out.extend(closes)
        leftPos, rightPos = remaining[idx]
        opens = openTagsAfter.get(idx)
        justClosedEmph: EndTag | None = None
        if rightPos > leftPos:
            assert delimNode.s is not None
            out.append(RawText.fromStream(delimNode.s, leftPos, rightPos))
        elif closes and not opens:
            justClosedEmph = closes[-1]
        if opens:
            out.extend(reversed(opens))
        prevIdx = idx + 1
        if justClosedEmph is not None and prevIdx < nNodes:
            nextNode = nodes[prevIdx]
            if type(nextNode) is RawText and nextNode.text.startswith("'"):
                nextNode.curlifyApostrophes(justClosedEmph)
    if prevIdx < nNodes:
        out.extend(nodes[prevIdx:])
    return out


def parseCodeSpan(s: Stream, start: int) -> ResultT[list[ParserNode]]:
    """Parse an inline Markdown backtick code span (`` `code` ``) into an opaque `<code>` element."""
    if s[start - 1] == "`" and s.slice(start - 2, start) != "\\`":
        return Err(start)
    if s[start] != "`":
        return Err(start)
    match, i, _ = s.matchRe(start, codeSpanStartRe)
    assert match is not None
    ticks = match[0]
    contentStart = i

    if len(ticks) == 1:
        endRe = codeSpanEnd1Re
    elif len(ticks) == 2:
        endRe = codeSpanEnd2Re
    else:
        endRe = re.compile(r"([^`])(" + ticks + ")([^`]|$)")
    match, _, _ = s.searchRe(i, endRe)
    if match is None:
        # Allowed to be unmatched, they're just ticks then.
        return Err(start)
    contentEnd = match.end(1)
    i = match.end(2)

    text = s.slice(contentStart, contentEnd).replace("\n", " ")
    if text.startswith(" ") and text.endswith(" ") and text.strip() != "":
        # If you start and end with spaces, but aren't *all* spaces,
        # strip one space off.
        # (So you can put ticks at the start/end of your code span.)
        text = text[1:-1]

    codeEl = Element.newEmpty("code")
    codeEl.bsAutolinkSyntax = f"{ticks}{text}{ticks}"
    codeEl.rareBs = {"bs-opaque": ""}
    startTag = StartTag.fromElement(codeEl, s, start, contentStart)
    content = SafeText.fromStream(s, contentStart, contentEnd, text)
    endTag = EndTag.fromStream(s, contentEnd, i, startTag)
    return Ok([startTag, content, endTag], i)


def parseFencedCodeBlock(s: Stream, start: int, *, atLineStart: bool = False) -> ResultT[SafeElement]:
    """Parse a Markdown fenced code block (```` ``` ```` or `~~~`) into a `<pre>` `SafeElement`."""
    if not atLineStart and s.precedingTextOnLine(start).strip() != "":
        return Err(start)

    match, i, _ = s.matchRe(start, fencedStartRe)
    if match is None:
        return Err(start)
    openingFence = match.group(0)

    infoString, i, _ = s.skipToNextLine(i)
    assert infoString is not None
    infoString = infoString.strip()
    if "`" in infoString:
        # This isn't allowed, because it collides with inline code spans.
        return Err(start)

    contents = ""
    while True:
        # Ending fence has to use same character and be
        # at least as long, so just search for the opening
        # fence itself, as a start.

        text, i, _ = s.skipTo(i, openingFence)

        # No ending fence in the rest of the document
        if text is None:
            m.die("Hit EOF while parsing fenced code block.", lineNum=s.loc(start))
            contents += s.slice(i, None)
            i = len(s)
            break

        # Found a possible ending fence, put preceding text
        # into the contents string.
        contents += text

        # Ending fence needs only whitespace preceding it (tolerating minor indent differences per CommonMark).
        if s.precedingTextOnLine(i).strip() == "":
            # Consume the whole fence, since it can be longer.
            _, i, _ = s.matchRe(i, fencedStartRe)
            break

        # Otherwise I just hit a line that happens to have
        # a fence lookalike- on it, but not closing this one.
        # Skip the fence and continue.

        match, i, _ = s.matchRe(i, fencedStartRe)
        assert match is not None
        contents += match.group(0)

    # At this point i is past the end of the code block.
    preEl = Element.newEmpty("pre")
    if infoString:
        preEl.rareBs = {"bs-infostring": infoString}
        lang = infoString.split(" ")[0]
        if isDatablockClass(lang) or lang == "prod":
            preEl.classes = {lang}
        else:
            preEl.classes = {f"language-{lang}"}
    tag = StartTag.fromElement(preEl, s, start, start)
    el = SafeElement.fromStream(s, start, i, tag, contents)
    return Ok(el, i)


def parseMarkdownLink(
    s: Stream,
    start: int,
    generateExperimentalNodes: ExperimentalNodesFn,
) -> ResultT[ParserNode | list[ParserNode]]:
    """Parse an inline Markdown `[text](dest "title")` link into an `<a>` element."""
    linkTextStart = start + 1
    startingSigil = "["
    endingSigil = "](...)"

    linkEl = Element.newEmpty("a")
    startTag = StartTag.fromElement(linkEl, s, start, linkTextStart)

    # At this point, we're still not committed to this being
    # an autolink, so it should silently fail.
    nodes: list[ParserNode] = []
    for i in generateExperimentalNodes(s, linkTextStart, nodes):
        if s.chars.count("\n", start, i) > 3:
            return Err(start)
        if s.slice(i, i + 2) == "](":
            linkTextEnd = i
            linkDestStart = i + 2
            break
        if s[i] == "]":
            return Err(start)
    else:
        return Err(start)
    # Now that we've seen the ](, we're committed.
    s.observeShorthandOpen(startTag, (startingSigil, endingSigil))
    s.observeNodes(nodes)
    virtualEndTags = s.observeShorthandClose(linkTextEnd, startTag, (startingSigil, endingSigil))

    # I'm not doing bracket-checking in the link text,
    # as CommonMark requires, because I've already lost
    # the information about whether they were escaped.
    result, nodeEnd, _ = parseMarkdownLinkDestTitle(s, linkDestStart)
    if result is None:
        # Return the already-parsed stuff, with the syntax
        # chars turned back into text.
        openingSquare = RawText.fromStream(s, start, start + 1)
        middleBit = RawText.fromStream(s, linkTextEnd, linkDestStart)
        return Ok([openingSquare, *nodes, middleBit], linkDestStart)
    dest, title = result
    linkEl.attrs = {"href": dest, "title": title} if title else {"href": dest}
    linkEl.bsAutolinkSyntax = s.slice(start, nodeEnd)
    endTag = EndTag.fromStream(s, nodeEnd - 1, nodeEnd, startTag)
    return Ok([startTag, *nodes, *virtualEndTags, endTag], nodeEnd)


def parseMarkdownLinkDestTitle(s: Stream, start: int) -> ResultT[tuple[str, str]]:
    """Parse the `(dest "title")` tail of a Markdown link starting after `(`, returning `(dest, title)`."""
    res, i, _ = parseMarkdownLinkWhitespace(s, start)
    if res is None:
        return Err(start)

    TITLE_START_CHARS = ('"', "'", "(")

    dest: str | None = ""
    title: str | None = ""
    if s[i] == ")":
        # Perfectly fine to be empty.
        return Ok(("", ""), i + 1)

    # Parse an optional destination
    if s[i] == "<":
        dest, i, _ = parseMarkdownLinkAngleDest(s, i + 1)
        sawDest = True
    elif s[i] in TITLE_START_CHARS:
        # This indicates a title, so a skipped dest,
        # which is totally fine.
        sawDest = False
    else:
        dest, i, _ = parseMarkdownLinkIdentDest(s, i)
        sawDest = True
    if dest is None:
        return Err(start)

    ws, i, _ = parseMarkdownLinkWhitespace(s, i)
    if ws is None:
        return Err(start)
    if s[i] == ")":
        return Ok((dest, ""), i + 1)

    if s[i] in TITLE_START_CHARS:
        if ws == "" and sawDest:
            # If you do have a dest, you *must* have whitespace
            # between it and the title.
            m.die("Missing required whitespace between markdown link's destination and title", lineNum=s.loc(i))
            return Err(start)

        title, i, _ = parseMarkdownLinkTitle(s, i + 1, s[i])
        if title is None:
            return Err(start)
    assert title is not None

    ws, i, _ = parseMarkdownLinkWhitespace(s, i)
    if ws is None:
        return Err(start)

    if s[i] == ")":
        return Ok((dest, title), i + 1)
    else:
        m.die(
            "Tried to parse a markdown link's destination/title, but ran into some unexpected characters",
            lineNum=s.loc(i),
        )
        return Err(start)


def parseMarkdownLinkWhitespace(s: Stream, start: int) -> ResultT[str]:
    """Consume whitespace inside a Markdown link's destination/title, disallowing blank lines and EOF."""
    seenLinebreak = False
    i = start
    while isWhitespace(s[i]):
        if s[i] == "\n":
            if seenLinebreak:
                m.die("The destination/title of a markdown link can't contain a blank line.", lineNum=s.loc(start))
                return Err(start)
            else:
                seenLinebreak = True
        i += 1
    if s.eof(i):
        m.die("Hit EOF while parsing the destination/title of a markdown link", lineNum=s.loc(start))
        return Err(start)
    return Ok(s.slice(start, i), i)


def _parseMarkdownLinkEscapeOrCharRef(s: Stream, start: int) -> ResultT[str]:
    """Decode a Markdown backslash escape or HTML attribute character reference at `start`."""
    if s.config.markdownEscapes and s[start] == "\\":
        return parseMarkdownEscape(s, start)
    if s[start] == "&":
        ch, nextI, _ = parseCharRef(s, start, context=CharRefContext.Attr)
        if ch is not None:
            return Ok(ch.text if isinstance(ch, SafeText) else ch, nextI)
    return Err(start)


def parseMarkdownLinkAngleDest(s: Stream, start: int) -> ResultT[str]:
    """Parse an angle-bracketed `<url>` Markdown link destination starting after `<`."""
    i = start
    val = ""
    startSeg = i
    while True:
        if s.eof(i):
            m.die("Hit EOF while parsing the destination of a markdown link", lineNum=s.loc(start - 1))
            return Err(start)
        elif s[i] in ("\\", "&"):
            ch, nextI, _ = _parseMarkdownLinkEscapeOrCharRef(s, i)
            if ch is None:
                i += 1
                continue
            val += s.slice(startSeg, i) + ch
            i = startSeg = nextI
            continue
        elif s[i] == ">":
            break
        elif s[i] == "<":
            m.die(
                "The <>-wrapped destination of a markdown link can't contain further unescaped < characters",
                lineNum=s.loc(i),
            )
            return Err(start)
        elif s[i] == "\n":
            m.die("The <>-wrapped destination of a markdown link can't contain a newline", lineNum=s.loc(start))
            return Err(start)
        else:
            i += 1
    val += s.slice(startSeg, i)
    return Ok(val, i + 1)


def parseMarkdownLinkIdentDest(s: Stream, start: int) -> ResultT[str]:
    """Parse a bare (non-angle-bracketed) Markdown link destination, allowing balanced parentheses."""
    i = start
    parenDepth = 0
    val = ""
    startSeg = i
    while True:
        if s.eof(i):
            m.die("Hit EOF while parsing the destination of a markdown link", lineNum=s.loc(start))
            return Err(start)
        elif s[i] in ("\\", "&"):
            ch, nextI, _ = _parseMarkdownLinkEscapeOrCharRef(s, i)
            if ch is None:
                i += 1
                continue
            val += s.slice(startSeg, i) + ch
            i = startSeg = nextI
            continue
        elif isControl(s[i]):
            m.die(
                f"The destination of a markdown link can't contain ASCII control characters ({hex(ord(s[i]))})",
                lineNum=s.loc(i),
            )
            return Err(start)
        elif isWhitespace(s[i]):
            break
        elif s[i] == "(":
            parenDepth += 1
            i += 1
        elif s[i] == ")":
            if parenDepth == 0:
                break
            else:
                parenDepth -= 1
                i += 1
        else:
            i += 1
    val += s.slice(startSeg, i)
    # no ending character so no bumping the i
    return Ok(val, i)


def parseMarkdownLinkTitle(s: Stream, start: int, startChar: str) -> ResultT[str]:
    """Parse a `'...'`, `"..."`, or `(...)` Markdown link title starting after its opening delimiter."""
    i = start
    if startChar == "'":
        endChar = "'"
    elif startChar == '"':
        endChar = '"'
    elif startChar == "(":
        endChar = ")"
    else:
        assert False, "unreachable"
    val = ""
    startSeg = i
    while True:
        if s.eof(i):
            m.die("Hit EOF while parsing the title of a markdown link", lineNum=s.loc(start))
            return Err(start)
        elif s[i] in ("\\", "&"):
            ch, nextI, _ = _parseMarkdownLinkEscapeOrCharRef(s, i)
            if ch is None:
                i += 1
                continue
            val += s.slice(startSeg, i) + ch
            i = startSeg = nextI
            continue
        elif s[i] == endChar:
            break
        elif s[i] == startChar:
            m.die(
                f"The title of a markdown link can't contain the starting char ({startChar}) unless it's escaped",
                lineNum=s.loc(i),
            )
            return Err(start)
        elif isWhitespace(s[i]):
            ws, i, _ = parseMarkdownLinkWhitespace(s, i)
            if ws is None:
                return Err(start)
        else:
            i += 1
    val += s.slice(startSeg, i)
    return Ok(val, i + 1)


def parseMarkdownEscape(s: Stream, start: int) -> ResultT[str]:
    """Parse a Markdown backslash escape at `start`, returning the unescaped character."""
    if isMarkdownEscape(s, start):
        return Ok(s[start + 1], start + 2)
    return Err(start)


def isMarkdownEscape(s: Stream, start: int) -> bool:
    """Return True if `s[start:start+2]` is a handled Markdown backslash escape."""
    return s[start] == "\\" and s[start + 1] in _MARKDOWN_ESCAPE_CHARS
