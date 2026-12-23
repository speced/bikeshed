"""Inline stream scanning loop, scan-mode lookup tables, and fast-path HTML/autolink emission."""

from __future__ import annotations

import re

from ... import config, t
from ... import messages as m
from .. import elements
from ..tree import Element
from . import autolinks, css, markdown
from .nodes import (
    Comment,
    Doctype,
    EmphDelim,
    EndTag,
    ParserNode,
    PreparsedNodes,
    RawText,
    SafeText,
    StartTag,
)
from .result import isOk
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import ResultT
    from .stream import MacroNodesCallback

    class ParseNodeFn(t.Protocol):
        """Callable matching `parseNode(s, start, *, atLineStart=..., parseFast=..., inOpaque=..., inProd=...)`."""

        def __call__(
            self,
            s: Stream,
            start: int,
            *,
            atLineStart: bool = False,
            parseFast: bool = False,
            inOpaque: bool = False,
            inProd: bool = False,
        ) -> ResultT[ParserNode | list[ParserNode]]:
            """Parse one or more nodes starting at `start` in `s`."""


type _InlineModeKey = tuple[bool, bool, bool, bool]


class _InlineScanMode(t.NamedTuple):
    startSet: frozenset[str]
    search: t.Callable[..., re.Match[str] | None]


# This needs to be any character that can start a node,
# *or anything that can signal the end of a markup shorthand*,
# since I depend on the ends of markup shorthands being at the
# start of unconsumed text.
# (Adding more just means parseAnything will break text into
#  smaller chunks; it doesn't affect correctness.)
POSSIBLE_NODE_START_CHARS = "&<>`'~[]{}()\\-|" + autolinks.BRACKET_AUTOLINK_CHARS
POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(POSSIBLE_NODE_START_CHARS)}]")
ACTUAL_NODE_START_CHARS = "&<`'~[{|\\-"
ACTUAL_NODE_START_SET = frozenset(ACTUAL_NODE_START_CHARS)
_ACTUAL_NODE_START_RE = re.compile(r"[&<`'\[|\\]|--\n|~~~|\{\{|\{\^")
# Line-stop patterns use a single character class (no top-level `|`) so CPython's regex engine uses
# its C-level charset fast-scan; `--\n` is caught right before breaking on `\n`.
_ACTUAL_LINE_STOP_RE = re.compile(r"[\n&<`'\[|\\{~]")
_OPAQUE_NODE_START_SET = frozenset("&<`~[\\")
_OPAQUE_NODE_START_RE = re.compile(r"[&<`\[\\]|~~~")
_PROD_NODE_START_CHARS = "".join(config.uniqueList(ACTUAL_NODE_START_CHARS + css.PROD_GRAMMAR_START_CHARS))
PROD_NODE_START_SET = frozenset(_PROD_NODE_START_CHARS)
_PROD_NODE_START_RE = re.compile(
    f"[{re.escape(''.join(c for c in _PROD_NODE_START_CHARS if c not in ('-', '~')))}]|--\\n|~~~",
)
_PROD_LINE_STOP_RE = re.compile(
    f"[\\n{re.escape(''.join(c for c in _PROD_NODE_START_CHARS if c != '-'))}]",
)
_PROD_POSSIBLE_NODE_START_CHARS = "".join(config.uniqueList(POSSIBLE_NODE_START_CHARS + css.PROD_GRAMMAR_START_CHARS))
PROD_POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(_PROD_POSSIBLE_NODE_START_CHARS)}]")
_EMPH_NODE_START_CHARS = ACTUAL_NODE_START_CHARS + "*"
EMPH_NODE_START_SET = frozenset(_EMPH_NODE_START_CHARS)
_EMPH_NODE_START_RE = re.compile(r"[&<`'\[|\\*]|--\n|~~~|\{\{|\{\^")
_EMPH_LINE_STOP_RE = re.compile(r"[\n&<`'\[|\\*{~]")
EMPH_POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(POSSIBLE_NODE_START_CHARS + '*')}]")
RAW_HTML_START_RE = re.compile(r"[&<]")
_SIMPLE_START_TAG_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9._-]*)>")
_SIMPLE_END_TAG_RE = re.compile(r"</([a-zA-Z][a-zA-Z0-9._-]*)>")
SPECIAL_START_TAGS = frozenset(("l", "bs-macro", "title", "pre", "script", "style", "xmp"))

# Lookup table keyed by `(inOpaque, inProd, inEmph, stopLine)` -> `(startSet, scanRe)`.
# Only 8 of the 16 bool combinations are reachable because `inEmph` is always False when
# `inOpaque` or `inProd` is True, and `stopLine` is always False when `inOpaque` is True.
_INLINE_MODE_TABLE: dict[_InlineModeKey, tuple[frozenset[str], t.Pattern]] = {
    (True, True, False, False): (PROD_NODE_START_SET, _PROD_NODE_START_RE),
    (False, True, False, False): (PROD_NODE_START_SET, _PROD_NODE_START_RE),
    (False, True, False, True): (PROD_NODE_START_SET, _PROD_LINE_STOP_RE),
    (False, False, True, False): (EMPH_NODE_START_SET, _EMPH_NODE_START_RE),
    (False, False, True, True): (EMPH_NODE_START_SET, _EMPH_LINE_STOP_RE),
    (True, False, False, False): (_OPAQUE_NODE_START_SET, _OPAQUE_NODE_START_RE),
    (False, False, False, False): (ACTUAL_NODE_START_SET, _ACTUAL_NODE_START_RE),
    (False, False, False, True): (ACTUAL_NODE_START_SET, _ACTUAL_LINE_STOP_RE),
}
_INLINE_MODE_SEARCH_TABLE: dict[_InlineModeKey, _InlineScanMode] = {
    k: _InlineScanMode(startSet, rx.search) for k, (startSet, rx) in _INLINE_MODE_TABLE.items()
}


def _getInlineMode(
    inOpaque: bool,
    inProd: bool,
    inEmph: bool,
    stopLine: bool,
    *,
    s: Stream | None = None,
    pos: int = 0,
) -> tuple[frozenset[str], t.Pattern]:
    """Look up `(startSet, scanRe)` for the active inline parser state, dying loudly on unexpected states."""
    if mode := _INLINE_MODE_TABLE.get((inOpaque, inProd, inEmph, stopLine)):
        return mode
    m.die(
        f"PROGRAMMING ERROR: Unhandled inline parser mode (inOpaque={inOpaque}, inProd={inProd}, inEmph={inEmph}, stopLine={stopLine}). Please report this!",
        lineNum=s.loc(pos) if s is not None else None,
    )
    return (ACTUAL_NODE_START_SET, _ACTUAL_LINE_STOP_RE if stopLine else _ACTUAL_NODE_START_RE)


def _resolveInlineScanMode(
    inOpaque: bool,
    inProd: bool,
    mdInline: bool,
    stopAtNewline: bool,
    *,
    s: Stream,
    pos: int,
) -> tuple[bool, frozenset[str], t.Callable[..., re.Match[str] | None]]:
    """Compute `(stopLine, startSet, scanSearch)` whenever opacity or prod state changes."""
    inEmph = mdInline and not inOpaque and not inProd
    stopLine = stopAtNewline and not inOpaque
    mode = _INLINE_MODE_SEARCH_TABLE.get((inOpaque, inProd, inEmph, stopLine))
    if mode is not None:
        return stopLine, mode.startSet, mode.search
    startSet, scanRe = _getInlineMode(inOpaque, inProd, inEmph, stopLine, s=s, pos=pos)
    return stopLine, startSet, scanRe.search


def _syncScanMode(
    s: Stream,
    pos: int,
    *,
    stopAtNewline: bool,
    inOpaque: bool,
    inProd: bool,
    stopLine: bool,
    startSet: frozenset[str],
    scanSearch: t.Callable[..., re.Match[str] | None],
) -> tuple[bool, bool, bool, frozenset[str], t.Callable[..., re.Match[str] | None]]:
    """Recompute inline scan-mode state if opacity or CSS-production nesting actually changed."""
    cfg = s.config
    openEls = s.openEls
    newOpaque = cfg.inOpaque or openEls.inOpaqueElement()
    newProd = cfg.css and (cfg.inProd or openEls.inProdElement())
    if newOpaque != inOpaque or newProd != inProd:
        stopLine, startSet, scanSearch = _resolveInlineScanMode(
            newOpaque,
            newProd,
            cfg.markdownInline,
            stopAtNewline,
            s=s,
            pos=pos,
        )
        return newOpaque, newProd, stopLine, startSet, scanSearch
    return inOpaque, inProd, stopLine, startSet, scanSearch


def _stripIndentAfterNewlines(text: str, indent: int, numIndents: int) -> str:
    """Strips up to `numIndents` indentation levels after each `\\n` in multi-line inline text."""
    spaces = " " * indent
    parts = text.split("\n")
    for idx in range(1, len(parts)):
        part = parts[idx]
        offset = 0
        for _ in range(numIndents):
            if offset < len(part) and part[offset] == "\t":
                offset += 1
            elif part.startswith(spaces, offset):
                offset += indent
            else:
                break
        if offset:
            parts[idx] = part[offset:]
    return "\n".join(parts)


def _parseRawHtmlNodes(s: Stream, start: int, parseNodeFn: ParseNodeFn) -> tuple[list[ParserNode], int]:
    """Fast-path plain-HTML parser for `rawHtml` mode, skipping Bikeshed shorthands and macros."""
    nodes: list[ParserNode] = []
    chars = s.chars
    end = s.length
    i = start
    lastRaw: RawText | None = None
    # Start offset of an accumulated plain-text run (-1 when no run is open).
    textStart = -1

    def pushRaw(node: RawText, canMerge: bool) -> None:
        nonlocal lastRaw
        if canMerge and lastRaw is not None and lastRaw.end == node.start:
            lastRaw.text += node.text
            lastRaw.end = node.end
        else:
            if lastRaw is not None:
                nodes.append(lastRaw)
            if canMerge:
                lastRaw = node
            else:
                nodes.append(node)
                lastRaw = None

    while i < end:
        ch = chars[i]
        if ch in ("&", "<"):
            res = parseNodeFn(s, i)
            if isOk(res):
                if textStart != -1:
                    pushRaw(RawText.fromStream(s, textStart, i), canMerge=True)
                    textStart = -1
                val, i, _ = res
                assert not isinstance(val, list)
                if isinstance(val, SafeText):
                    val = RawText.fromSafeText(val)
                if isinstance(val, RawText):
                    canMerge = val.s is s and val.text.count("\n") == chars.count("\n", val.start, val.end)
                    pushRaw(val, canMerge)
                else:
                    if lastRaw is not None:
                        nodes.append(lastRaw)
                        lastRaw = None
                    s.observeNode(val)
                    nodes.append(val)
                continue
        if textStart == -1:
            textStart = i
        match = RAW_HTML_START_RE.search(chars, i + 1)
        i = match.start() if match else end

    if textStart != -1:
        pushRaw(RawText.fromStream(s, textStart, i), canMerge=True)
    if lastRaw is not None:
        nodes.append(lastRaw)
    return nodes, i


def _flushTextRun(
    s: Stream,
    textStart: int,
    endPos: int,
    nodes: list[ParserNode],
    *,
    inOpaque: bool,
    inNoTypo: bool,
    minIndent: int,
    lastNode: ParserNode | None,
    heldLast: bool,
    heldCanMerge: bool,
) -> ParserNode:
    """Flush `s.chars[textStart:endPos]` into `nodes`/`lastNode` (merging contiguous RawText), returning the new `lastNode`."""
    # pylint: disable=unidiomatic-typecheck
    txt = s.chars[textStart:endPos]
    rawNode: RawText | None = None
    if not inOpaque:
        if minIndent > 0 and "\n" in txt:
            txt = _stripIndentAfterNewlines(txt, s.config.indent, minIndent)
        if not inNoTypo and "'" in txt:
            rawNode = RawText.fromParts(s, textStart, endPos, txt)
            rawNode.curlifyApostrophes(lastNode)
            txt = rawNode.text
    if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
        lastNode.text += txt
        lastNode.end = endPos
        return lastNode
    if heldLast:
        assert lastNode is not None
        nodes.append(lastNode)
    return RawText.fromParts(s, textStart, endPos, txt) if rawNode is None else rawNode


def _emitRawNode(
    rawItem: RawText,
    s: Stream,
    nodes: list[ParserNode],
    *,
    itemOpaque: bool,
    itemNoTypo: bool,
    minIndent: int,
    lastNode: ParserNode | None,
    heldLast: bool,
    heldCanMerge: bool,
) -> tuple[ParserNode, bool]:
    """Dedent, curlify, and merge/buffer `rawItem`, returning `(newLastNode, newHeldCanMerge)`."""
    # pylint: disable=unidiomatic-typecheck
    nodeCanMerge = rawItem.s is s and rawItem.text.count("\n") == s.chars.count("\n", rawItem.start, rawItem.end)
    if not itemOpaque:
        if minIndent > 0 and "\n" in rawItem.text and rawItem.s is s:
            rawItem.text = _stripIndentAfterNewlines(rawItem.text, s.config.indent, minIndent)
        if not itemNoTypo and "'" in rawItem.text:
            rawItem.curlifyApostrophes(lastNode)
    if heldLast and heldCanMerge and nodeCanMerge and type(lastNode) is RawText and lastNode.end == rawItem.start:
        lastNode.text += rawItem.text
        lastNode.end = rawItem.end
        return lastNode, True
    if heldLast:
        assert lastNode is not None
        nodes.append(lastNode)
    return rawItem, nodeCanMerge


def parseInlineNodes(
    s: Stream,
    start: int,
    parseNodeFn: ParseNodeFn,
    *,
    stopAtNewline: bool = False,
    minIndent: int = 0,
    onMacroNodes: MacroNodesCallback | None = None,
    atLineStart: bool = False,
    stopAtTagDepth: int | None = None,
) -> tuple[list[ParserNode], int]:
    """Parses HTML/inline Bikeshed nodes from `s` starting at `start`, applying curly
    apostrophes and merging contiguous `RawText` nodes.

    When `stopAtNewline` is True, stops at (and consumes) the first `\\n` outside any
    multi-line construct and outside any open opaque element (`s.inOpaqueElement()`).
    When `atLineStart` is True, `start` is treated as column 0 of the logical line
    (e.g. after a list marker) so leading fenced code blocks are recognized.
    When `stopAtTagDepth` is set, stops immediately after an `EndTag` closes `s.openEls`
    to `<= stopAtTagDepth` (consuming any trailing horizontal whitespace + `\\n` if the
    rest of the line is empty, otherwise leaving `i` mid-line right after the closing tag).
    """
    # pylint: disable=unidiomatic-typecheck,protected-access  # Exact concrete-node checks and `StartTag._el` reads keep the hot loop fast.
    if s.config.rawHtml:
        assert not stopAtNewline
        return _parseRawHtmlNodes(s, start, parseNodeFn)

    nodes: list[ParserNode] = []
    # `lastNode` is always the previous emitted node (for curlifyApostrophes context);
    # when `heldLast` is True, it is an unappended RawText buffered for merging.
    lastNode: ParserNode | None = None
    heldLast = False
    heldCanMerge = False
    textStart = -1
    chars = s.chars
    end = s.length
    i = start
    openEls = s.openEls
    tags = openEls.tags
    opaqueTags = openEls.opaqueTags
    metadataSpans = s.metadataSpans
    cfg = s.config
    cssEnabled = cfg.css
    cfgInOpaque = cfg.inOpaque
    cfgInNoTypo = cfg.inNoTypography
    cfgInProd = cfg.inProd
    mdInline = cfg.markdownInline
    algoEnabled = cfg.algorithm
    indent = cfg.indent

    simpleStartMatch = _SIMPLE_START_TAG_RE.match
    simpleEndMatch = _SIMPLE_END_TAG_RE.match
    shorthandVarMatch = autolinks.SHORTHAND_VARIABLE_RE.match
    specialStartTags = SPECIAL_START_TAGS
    voidEls = elements.VOID_ELEMENTS

    inOpaque = cfgInOpaque or openEls.inOpaqueElement()
    inProd = cssEnabled and (cfgInProd or openEls.inProdElement())
    stopLine, startSet, scanSearch = _resolveInlineScanMode(inOpaque, inProd, mdInline, stopAtNewline, s=s, pos=i)
    stoppedAtTag = False

    while i < end:
        ch = chars[i]
        if ch in startSet:
            # Fast inline path for common attribute-less `<tag>` and `</tag>` HTML tags
            # (avoids parseNode -> parseAngleStart -> html.parseStartTag/parseEndTag -> Ok()).
            if ch == "<" and i + 2 < end and (metadataSpans is None or i not in metadataSpans):
                if chars[i + 1] == "/":
                    mEnd = simpleEndMatch(chars, i)
                    if mEnd is not None:
                        rawTag = mEnd.group(1)
                        tag = rawTag if rawTag.islower() else rawTag.lower()
                        if tag != "l" and tag not in voidEls:
                            if textStart != -1:
                                lastNode = _flushTextRun(
                                    s,
                                    textStart,
                                    i,
                                    nodes,
                                    inOpaque=inOpaque,
                                    inNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
                                    minIndent=minIndent,
                                    lastNode=lastNode,
                                    heldLast=heldLast,
                                    heldCanMerge=heldCanMerge,
                                )
                                heldLast = True
                                heldCanMerge = True
                                textStart = -1
                            nextI = mEnd.end()
                            endNode = EndTag.fromParts(s, i, nextI, tag)
                            if openEls.updateEndTag(endNode):
                                inOpaque, inProd, stopLine, startSet, scanSearch = _syncScanMode(
                                    s,
                                    i,
                                    stopAtNewline=stopAtNewline,
                                    inOpaque=inOpaque,
                                    inProd=inProd,
                                    stopLine=stopLine,
                                    startSet=startSet,
                                    scanSearch=scanSearch,
                                )
                            if heldLast:
                                assert lastNode is not None
                                nodes.append(lastNode)
                                heldLast = False
                            nodes.append(endNode)
                            lastNode = endNode
                            i = nextI
                            if stopAtTagDepth is not None and len(tags) <= stopAtTagDepth:
                                stoppedAtTag = True
                                break
                            continue
                else:
                    mStart = simpleStartMatch(chars, i)
                    if mStart is not None:
                        rawTag = mStart.group(1)
                        tag = rawTag if rawTag.islower() else rawTag.lower()
                        if tag not in specialStartTags and tag not in voidEls:
                            if textStart != -1:
                                lastNode = _flushTextRun(
                                    s,
                                    textStart,
                                    i,
                                    nodes,
                                    inOpaque=inOpaque,
                                    inNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
                                    minIndent=minIndent,
                                    lastNode=lastNode,
                                    heldLast=heldLast,
                                    heldCanMerge=heldCanMerge,
                                )
                                heldLast = True
                                heldCanMerge = True
                                textStart = -1
                            nextI = mStart.end()
                            st = StartTag.fromElement(Element.newEmpty(tag), s, i, nextI)
                            if openEls.updateStartTag(st):
                                inOpaque, inProd, stopLine, startSet, scanSearch = _syncScanMode(
                                    s,
                                    i,
                                    stopAtNewline=stopAtNewline,
                                    inOpaque=inOpaque,
                                    inProd=inProd,
                                    stopLine=stopLine,
                                    startSet=startSet,
                                    scanSearch=scanSearch,
                                )
                            if heldLast:
                                assert lastNode is not None
                                nodes.append(lastNode)
                                heldLast = False
                            nodes.append(st)
                            lastNode = st
                            i = nextI
                            continue

            # Fast inline path for `|var|` algorithm variables (avoids parseNode + Ok + throwaway list).
            if ch == "|" and not inProd and not inOpaque and algoEnabled:
                mVar = shorthandVarMatch(chars, i)
                if mVar is not None:
                    if textStart != -1:
                        lastNode = _flushTextRun(
                            s,
                            textStart,
                            i,
                            nodes,
                            inOpaque=inOpaque,
                            inNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
                            minIndent=minIndent,
                            lastNode=lastNode,
                            heldLast=heldLast,
                            heldCanMerge=heldCanMerge,
                        )
                        heldLast = True
                        heldCanMerge = True
                        textStart = -1
                    nextI = mVar.end()
                    varEl = Element.newEmpty("var")
                    varEl.bsAutolinkSyntax = mVar[0]
                    st = StartTag.fromElement(varEl, s, i, i + 1)
                    if openEls._containerCount:
                        openEls.checkDirectParent("var", st)
                    varTxt = chars[i + 1 : nextI - 1]
                    if minIndent > 0 and "\n" in varTxt:
                        varTxt = _stripIndentAfterNewlines(varTxt, indent, minIndent)
                    varNode = RawText.fromParts(s, i + 1, nextI - 1, varTxt)
                    endNode = EndTag.fromParts(s, nextI - 1, nextI, "var", st)
                    if heldLast:
                        assert lastNode is not None
                        nodes.append(lastNode)
                        heldLast = False
                    nodes.append(st)
                    nodes.append(varNode)
                    nodes.append(endNode)
                    lastNode = endNode
                    i = nextI
                    continue
                # Not in prod/opaque and didn't match `|var|`, so parseNode would return Err; fall through to scan.
            else:
                # Allow fenced code blocks on the first line of a Markdown list item (after the marker is stripped).
                isAtLineStart = (
                    atLineStart and lastNode is None and (textStart == -1 or chars[textStart:i].strip() == "")
                )
                res = parseNodeFn(s, i, atLineStart=isAtLineStart, parseFast=True, inOpaque=inOpaque, inProd=inProd)
                if isOk(res):
                    if textStart != -1:
                        lastNode = _flushTextRun(
                            s,
                            textStart,
                            i,
                            nodes,
                            inOpaque=inOpaque,
                            inNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
                            minIndent=minIndent,
                            lastNode=lastNode,
                            heldLast=heldLast,
                            heldCanMerge=heldCanMerge,
                        )
                        heldLast = True
                        heldCanMerge = True
                        textStart = -1

                    val, nextI, _ = res
                    if isinstance(val, list):
                        if type(val) is PreparsedNodes:
                            if onMacroNodes is not None and not inOpaque and val:
                                onMacroNodes(val, s.col(i) == 1)
                            if tags:
                                openEls.applyPreparsedFragment(val)
                                inOpaque, inProd, stopLine, startSet, scanSearch = _syncScanMode(
                                    s,
                                    i,
                                    stopAtNewline=stopAtNewline,
                                    inOpaque=inOpaque,
                                    inProd=inProd,
                                    stopLine=stopLine,
                                    startSet=startSet,
                                    scanSearch=scanSearch,
                                )
                            if val:
                                if heldLast:
                                    assert lastNode is not None
                                    nodes.append(lastNode)
                                    heldLast = False
                                for item in val:
                                    nodes.append(RawText.fromSafeText(item) if type(item) is SafeText else item)
                                lastNode = nodes[-1]
                            if stopAtTagDepth is not None and len(tags) <= stopAtTagDepth:
                                i = nextI
                                stoppedAtTag = True
                                break
                            i = nextI
                            continue
                        nVal = len(val)
                        # Fast path for balanced inline autolink/shorthand wrappers (e.g. [<a>, text, </a>] or
                        # [<code>, <a>, text, </a>, </code>]): net stack delta is 0, so only checkDirectParent
                        # is needed and the middle text node can be emitted directly without merge/newline checks.
                        if (
                            nVal == 3
                            and type(val[0]) is StartTag
                            and val[0].s is s
                            and val[0].tag in ("a", "var", "code")
                            and (type(val[1]) is SafeText or type(val[1]) is RawText)
                            and type(val[2]) is EndTag
                            and val[2].tag == val[0].tag
                        ):
                            if openEls._containerCount:
                                openEls.checkDirectParent(val[0].tag, val[0])
                            midNode: RawText = RawText.fromSafeText(val[1]) if type(val[1]) is SafeText else val[1]  # type: ignore[assignment]
                            el0 = val[0]._el
                            if not (
                                inOpaque
                                or val[0].tag in opaqueTags
                                or (el0.rareBs is not None and "bs-opaque" in el0.rareBs)
                            ):
                                if minIndent > 0 and "\n" in midNode.text and midNode.s is s:
                                    midNode.text = _stripIndentAfterNewlines(midNode.text, indent, minIndent)
                                if (
                                    not (
                                        cfgInNoTypo
                                        or openEls._noTypoCount > 0
                                        or val[0].tag in elements.NO_TYPOGRAPHY_ELEMENTS
                                    )
                                    and "'" in midNode.text
                                ):
                                    midNode.curlifyApostrophes(val[0])
                            if heldLast:
                                assert lastNode is not None
                                nodes.append(lastNode)
                                heldLast = False
                            nodes.append(val[0])
                            nodes.append(midNode)
                            nodes.append(val[2])
                            lastNode = val[2]
                            i = nextI
                            continue
                        if (
                            nVal == 5
                            and type(val[0]) is StartTag
                            and val[0].s is s
                            and val[0].tag == "code"
                            and type(val[1]) is StartTag
                            and val[1].tag == "a"
                            and (type(val[2]) is SafeText or type(val[2]) is RawText)
                            and type(val[3]) is EndTag
                            and val[3].tag == "a"
                            and type(val[4]) is EndTag
                            and val[4].tag == "code"
                        ):
                            if openEls._containerCount:
                                openEls.checkDirectParent("code", val[0])
                            midNode = RawText.fromSafeText(val[2]) if type(val[2]) is SafeText else val[2]  # type: ignore[assignment]
                            el0 = val[0]._el
                            el1 = val[1]._el
                            if not (
                                inOpaque
                                or "code" in opaqueTags
                                or "a" in opaqueTags
                                or (el0.rareBs is not None and "bs-opaque" in el0.rareBs)
                                or (el1.rareBs is not None and "bs-opaque" in el1.rareBs)
                            ):
                                if minIndent > 0 and "\n" in midNode.text and midNode.s is s:
                                    midNode.text = _stripIndentAfterNewlines(midNode.text, indent, minIndent)
                            if heldLast:
                                assert lastNode is not None
                                nodes.append(lastNode)
                                heldLast = False
                            nodes.append(val[0])
                            nodes.append(val[1])
                            nodes.append(midNode)
                            nodes.append(val[3])
                            nodes.append(val[4])
                            lastNode = val[4]
                            i = nextI
                            continue
                        # Macro expansions are parsed in a child Stream, so `val[0].s is not s` identifies them.
                        if (
                            onMacroNodes is not None
                            and not inOpaque
                            and val
                            and val[0].s is not None
                            and val[0].s is not s
                        ):
                            onMacroNodes(val, s.col(i) == 1)
                        # Update `openEls` incrementally per item so opaque tags inside `val`
                        # (e.g. macro-expanded `<pre>` / `<code>` or `<xmp class=prod>`) suppress
                        # curlification and indent-stripping on their enclosed text.
                        itemOpaque = inOpaque
                        itemNoTypo = cfgInNoTypo or openEls._noTypoCount > 0
                        sawEndTag = False
                        for item in val:
                            if type(item) is SafeText:
                                item = RawText.fromSafeText(item)
                            if type(item) is RawText:
                                lastNode, heldCanMerge = _emitRawNode(
                                    item,
                                    s,
                                    nodes,
                                    itemOpaque=itemOpaque,
                                    itemNoTypo=itemNoTypo,
                                    minIndent=minIndent,
                                    lastNode=lastNode,
                                    heldLast=heldLast,
                                    heldCanMerge=heldCanMerge,
                                )
                                heldLast = True
                            else:
                                it = type(item)
                                if it is not EmphDelim and it is not Comment and it is not Doctype:
                                    openEls.update(item)
                                    itemOpaque = cfgInOpaque or openEls.inOpaqueElement()
                                    itemNoTypo = cfgInNoTypo or openEls._noTypoCount > 0
                                    if it is EndTag:
                                        sawEndTag = True
                                if heldLast:
                                    assert lastNode is not None
                                    nodes.append(lastNode)
                                    heldLast = False
                                nodes.append(item)
                                lastNode = item
                        inOpaque, inProd, stopLine, startSet, scanSearch = _syncScanMode(
                            s,
                            i,
                            stopAtNewline=stopAtNewline,
                            inOpaque=inOpaque,
                            inProd=inProd,
                            stopLine=stopLine,
                            startSet=startSet,
                            scanSearch=scanSearch,
                        )
                        if stopAtTagDepth is not None and sawEndTag and len(tags) <= stopAtTagDepth:
                            i = nextI
                            stoppedAtTag = True
                            break
                    elif type(val) is RawText or type(val) is SafeText:
                        rawItem: RawText = RawText.fromSafeText(val) if type(val) is SafeText else val  # type: ignore[assignment]
                        lastNode, heldCanMerge = _emitRawNode(
                            rawItem,
                            s,
                            nodes,
                            itemOpaque=inOpaque,
                            itemNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
                            minIndent=minIndent,
                            lastNode=lastNode,
                            heldLast=heldLast,
                            heldCanMerge=heldCanMerge,
                        )
                        heldLast = True
                    else:
                        vt = type(val)
                        if vt is not EmphDelim and vt is not Comment and vt is not Doctype:
                            if openEls.update(val):
                                inOpaque, inProd, stopLine, startSet, scanSearch = _syncScanMode(
                                    s,
                                    i,
                                    stopAtNewline=stopAtNewline,
                                    inOpaque=inOpaque,
                                    inProd=inProd,
                                    stopLine=stopLine,
                                    startSet=startSet,
                                    scanSearch=scanSearch,
                                )
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                            heldLast = False
                        nodes.append(val)
                        lastNode = val
                        if stopAtTagDepth is not None and vt is EndTag and len(tags) <= stopAtTagDepth:
                            i = nextI
                            stoppedAtTag = True
                            break
                    i = nextI
                    continue
        elif stopLine and ch == "\n":
            break

        if textStart == -1:
            textStart = i
        scanFrom = i + 1
        match = scanSearch(chars, scanFrom)
        if match is None:
            i = end
            break
        i = match.start()
        if stopLine and chars[i] == "\n":
            # Check `i - 2 >= scanFrom` (not `i >= 2`): if `--\n` fails `emdashRe` (e.g. before EOF
            # or a blank line), `scanFrom = i + 1` steps past the first `-` so we don't back up and loop.
            if (
                not (cfgInNoTypo or openEls._noTypoCount > 0)
                and i - 2 >= scanFrom
                and chars[i - 1] == "-"
                and chars[i - 2] == "-"
                and (i < 3 or chars[i - 3] != "-")
            ):
                i -= 2
            else:
                break

    if textStart != -1:
        lastNode = _flushTextRun(
            s,
            textStart,
            i,
            nodes,
            inOpaque=inOpaque,
            inNoTypo=cfgInNoTypo or openEls._noTypoCount > 0,
            minIndent=minIndent,
            lastNode=lastNode,
            heldLast=heldLast,
            heldCanMerge=heldCanMerge,
        )
        heldLast = True
    if heldLast:
        assert lastNode is not None
        nodes.append(lastNode)
    if stoppedAtTag:
        if stopLine and i < end:
            j = i
            while j < end and chars[j] in (" ", "\t"):
                j += 1
            if j == end or chars[j] == "\n":
                if j > i:
                    nodes.append(RawText.fromParts(s, i, j, chars[i:j]))
                i = j + 1 if j < end else end
    elif stopLine and i < end and chars[i] == "\n":
        i += 1
    if not stopAtNewline and mdInline and openEls.hasEmphDelim:
        nodes = markdown.resolveEmphasis(nodes, cfg.blockElements)
    return nodes, i
