"""Core inline stream parsing loop, top-level syntax dispatch, and open-element cleanup."""

from __future__ import annotations

import re

from ... import messages as m
from ... import t
from .. import elements
from ..tree import Element
from . import autolinks, css, html, macros, markdown
from .nodes import (
    _AUTO_CLOSE_END_TAGS,
    _AUTO_CLOSE_START_TAGS,
    _DIRECT_PARENT_CONTAINERS,
    _TAG_CONTEXT_REQS,
    Comment,
    Doctype,
    EmphDelim,
    EndTag,
    ParserNode,
    PreparsedNodes,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
    TagStackEntry,
)
from .result import Err, Ok, isOk
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import OkT, ResultT
    from .stream import MacroNodesCallback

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
POSSIBLE_NODE_START_CHARS = "&<>`'~[]{}()\\—-|" + autolinks.BRACKET_AUTOLINK_CHARS
POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(POSSIBLE_NODE_START_CHARS)}]")
ACTUAL_NODE_START_CHARS = "&<`'~[{|\\—-"
ACTUAL_NODE_START_SET = frozenset(ACTUAL_NODE_START_CHARS)
_ACTUAL_NODE_START_RE = re.compile(r"[&<`'\[|\\]|--\n|—\n|~~~|\{\{|\{\^")
# Line-stop patterns use a single character class (no top-level `|`) so CPython's regex engine uses
# its C-level charset fast-scan; `--\n` is caught right before breaking on `\n`.
_ACTUAL_LINE_STOP_RE = re.compile(r"[\n&<`'\[|\\{~—]")
_OPAQUE_NODE_START_SET = frozenset("&<`~[\\—-")
_OPAQUE_NODE_START_RE = re.compile(r"[&<`\[\\]|--\n|—\n|~~~")
_PROD_NODE_START_CHARS = "".join(dict.fromkeys(ACTUAL_NODE_START_CHARS + css.PROD_GRAMMAR_START_CHARS))
_PROD_NODE_START_SET = frozenset(_PROD_NODE_START_CHARS)
_PROD_NODE_START_RE = re.compile(
    f"[{re.escape(''.join(c for c in _PROD_NODE_START_CHARS if c not in ('-', '—', '~')))}]|--\\n|—\\n|~~~",
)
_PROD_LINE_STOP_RE = re.compile(
    f"[\\n{re.escape(''.join(c for c in _PROD_NODE_START_CHARS if c != '-'))}]",
)
_PROD_POSSIBLE_NODE_START_CHARS = "".join(dict.fromkeys(POSSIBLE_NODE_START_CHARS + css.PROD_GRAMMAR_START_CHARS))
_PROD_POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(_PROD_POSSIBLE_NODE_START_CHARS)}]")
_EMPH_NODE_START_CHARS = ACTUAL_NODE_START_CHARS + "*"
_EMPH_NODE_START_SET = frozenset(_EMPH_NODE_START_CHARS)
_EMPH_NODE_START_RE = re.compile(r"[&<`'\[|\\*]|--\n|—\n|~~~|\{\{|\{\^")
_EMPH_LINE_STOP_RE = re.compile(r"[\n&<`'\[|\\*{~—]")
_EMPH_POSSIBLE_NODE_START_RE = re.compile(f"[{re.escape(POSSIBLE_NODE_START_CHARS + '*')}]")
_RAW_HTML_START_RE = re.compile(r"[&<]")
_SIMPLE_START_TAG_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9._-]*)>")
_SIMPLE_END_TAG_RE = re.compile(r"</([a-zA-Z][a-zA-Z0-9._-]*)>")
_SPECIAL_START_TAGS = frozenset(("l", "bs-macro", "title", "pre", "script", "style", "xmp"))
emdashRe = re.compile(r"(?:(?<!-)(—|--))\n\s*(?=\S)")

# Lookup table keyed by `(inOpaque, inProd, inEmph, stopLine)` -> `(startSet, scanRe)`.
# Only 8 of the 16 bool combinations are reachable because `inEmph` is always False when
# `inOpaque` or `inProd` is True, and `stopLine` is always False when `inOpaque` is True.
_INLINE_MODE_TABLE: dict[_InlineModeKey, tuple[frozenset[str], t.Pattern]] = {
    (True, True, False, False): (_PROD_NODE_START_SET, _PROD_NODE_START_RE),
    (False, True, False, False): (_PROD_NODE_START_SET, _PROD_NODE_START_RE),
    (False, True, False, True): (_PROD_NODE_START_SET, _PROD_LINE_STOP_RE),
    (False, False, True, False): (_EMPH_NODE_START_SET, _EMPH_NODE_START_RE),
    (False, False, True, True): (_EMPH_NODE_START_SET, _EMPH_LINE_STOP_RE),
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


def _parseRawHtmlNodes(s: Stream, start: int) -> tuple[list[ParserNode], int]:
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
            res = parseNode(s, i)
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
        match = _RAW_HTML_START_RE.search(chars, i + 1)
        i = match.start() if match else end

    if textStart != -1:
        pushRaw(RawText.fromStream(s, textStart, i), canMerge=True)
    if lastRaw is not None:
        nodes.append(lastRaw)
    return nodes, i


def parseInlineNodes(
    s: Stream,
    start: int,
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
    # pylint: disable=unidiomatic-typecheck,protected-access  # Exact concrete-node checks and direct TagStack slot reads keep the hot loop fast.
    if s.config.rawHtml:
        assert not stopAtNewline
        return _parseRawHtmlNodes(s, start)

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
    tagCounts = openEls._tagCounts
    blockParents = openEls._blockParents
    opaqueTags = openEls.opaqueTags
    metadataSpans = s.metadataSpans
    cfg = s.config
    cssEnabled = cfg.css
    cfgInOpaque = cfg.inOpaque
    cfgInProd = cfg.inProd
    mdInline = cfg.markdownInline
    algoEnabled = cfg.algorithm
    indent = cfg.indent

    simpleStartMatch = _SIMPLE_START_TAG_RE.match
    simpleEndMatch = _SIMPLE_END_TAG_RE.match
    shorthandVarMatch = autolinks.SHORTHAND_VARIABLE_RE.match
    specialStartTags = _SPECIAL_START_TAGS
    voidEls = elements.VOID_ELEMENTS
    autoCloseStartTags = _AUTO_CLOSE_START_TAGS
    autoCloseEndTags = _AUTO_CLOSE_END_TAGS
    autoCloseStartRules = elements.AUTO_CLOSE_START_RULES
    autoCloseEndRules = elements.AUTO_CLOSE_END_RULES
    directParentContainers = _DIRECT_PARENT_CONTAINERS
    tagContextReqs = _TAG_CONTEXT_REQS

    inOpaque = cfgInOpaque or openEls._opaqueCount > 0
    inProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
    stopLine, startSet, scanSearch = _resolveInlineScanMode(inOpaque, inProd, mdInline, stopAtNewline, s=s, pos=i)
    stoppedAtTag = False

    while i < end:
        ch = chars[i]
        if ch not in startSet:
            if stopLine and ch == "\n":
                break
            if textStart == -1:
                textStart = i
            scanFrom = i + 1
            match = scanSearch(chars, scanFrom)
            if match is None:
                i = end
                break
            i = match.start()
            ch = chars[i]
            if stopLine and ch == "\n":
                # Check `i - 2 >= scanFrom` (not `i >= 2`): if `--\n` fails `emdashRe` (e.g. before EOF
                # or a blank line), `scanFrom = i + 1` steps past the first `-` so we don't back up and loop.
                if i - 2 >= scanFrom and chars[i - 1] == "-" and chars[i - 2] == "-" and (i < 3 or chars[i - 3] != "-"):
                    i -= 2
                    ch = "-"
                else:
                    break

        # Fast inline path for common attribute-less `<tag>` and `</tag>` HTML tags
        # (avoids parseNode -> parseAngleStart -> html.parseStartTag/parseEndTag -> Ok() -> TagStack.update).
        if ch == "<" and i + 2 < end and (metadataSpans is None or i not in metadataSpans):
            if chars[i + 1] == "/":
                mEnd = simpleEndMatch(chars, i)
                if mEnd is not None:
                    rawTag = mEnd.group(1)
                    tag = rawTag if rawTag.islower() else rawTag.lower()
                    if tag != "l" and tag not in voidEls:
                        if textStart != -1:
                            txt = chars[textStart:i]
                            rawNode: RawText | None = None
                            if not inOpaque:
                                if minIndent > 0 and "\n" in txt:
                                    txt = _stripIndentAfterNewlines(txt, indent, minIndent)
                                if "'" in txt:
                                    rawNode = RawText.fromParts(s, textStart, i, txt)
                                    rawNode.curlifyApostrophes(lastNode)
                                    txt = rawNode.text
                            if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
                                lastNode.text += txt
                                lastNode.end = i
                            else:
                                if heldLast:
                                    assert lastNode is not None
                                    nodes.append(lastNode)
                                lastNode = RawText.fromParts(s, textStart, i, txt) if rawNode is None else rawNode
                                heldLast = True
                                heldCanMerge = True
                            textStart = -1
                        nextI = mEnd.end()
                        endNode = EndTag.fromParts(s, i, nextI, tag)
                        if (
                            tags
                            and tags[-1].matchesEndTag(endNode)
                            # Safe to fast-pop when `tag` cannot trigger auto-closing: either not an
                            # auto-close end tag, or only closes `<p>` when no `<p>` is open.
                            and (tag not in autoCloseEndTags or (tag not in autoCloseEndRules and not openEls._pCount))
                        ):
                            entry = tags.pop()
                            if tag in directParentContainers:
                                openEls._containerCount -= 1
                            elif tag == "p":
                                openEls._pCount -= 1
                            tagCounts[tag] -= 1
                            if entry.isOpaque or entry.isProd:
                                if entry.isOpaque:
                                    openEls._opaqueCount -= 1
                                if entry.isProd:
                                    openEls._prodCount -= 1
                                newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                                newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                                if newOpaque != inOpaque or newProd != inProd:
                                    inOpaque = newOpaque
                                    inProd = newProd
                                    stopLine, startSet, scanSearch = _resolveInlineScanMode(
                                        inOpaque,
                                        inProd,
                                        mdInline,
                                        stopAtNewline,
                                        s=s,
                                        pos=i,
                                    )
                        else:
                            openEls.update(endNode)
                            newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                            newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                            if newOpaque != inOpaque or newProd != inProd:
                                inOpaque = newOpaque
                                inProd = newProd
                                stopLine, startSet, scanSearch = _resolveInlineScanMode(
                                    inOpaque,
                                    inProd,
                                    mdInline,
                                    stopAtNewline,
                                    s=s,
                                    pos=i,
                                )
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                        nodes.append(endNode)
                        lastNode = endNode
                        heldLast = False
                        heldCanMerge = False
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
                            txt = chars[textStart:i]
                            rawNode = None
                            if not inOpaque:
                                if minIndent > 0 and "\n" in txt:
                                    txt = _stripIndentAfterNewlines(txt, indent, minIndent)
                                if "'" in txt:
                                    rawNode = RawText.fromParts(s, textStart, i, txt)
                                    rawNode.curlifyApostrophes(lastNode)
                                    txt = rawNode.text
                            if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
                                lastNode.text += txt
                                lastNode.end = i
                            else:
                                if heldLast:
                                    assert lastNode is not None
                                    nodes.append(lastNode)
                                lastNode = RawText.fromParts(s, textStart, i, txt) if rawNode is None else rawNode
                                heldLast = True
                                heldCanMerge = True
                            textStart = -1
                        nextI = mStart.end()
                        st = StartTag.fromElement(Element.newEmpty(tag), s, i, nextI)
                        if (
                            tag not in tagContextReqs
                            and not (
                                tags and tag in autoCloseStartTags and (tag in autoCloseStartRules or openEls._pCount)
                            )
                            and not (
                                openEls._containerCount
                                and tags
                                and tags[-1].startTag.tag in directParentContainers
                                and not (blockParents and blockParents[-1][0] >= len(tags))
                            )
                        ):
                            entry = object.__new__(TagStackEntry)
                            entry.startTag = st
                            isOp = tag in opaqueTags
                            entry.isOpaque = isOp
                            entry.isProd = False
                            tags.append(entry)
                            if tag in directParentContainers:
                                openEls._containerCount += 1
                            elif tag == "p":
                                openEls._pCount += 1
                            tagCounts[tag] = tagCounts.get(tag, 0) + 1
                            if isOp:
                                openEls._opaqueCount += 1
                                if not inOpaque:
                                    inOpaque = True
                                    stopLine, startSet, scanSearch = _resolveInlineScanMode(
                                        True,
                                        inProd,
                                        mdInline,
                                        stopAtNewline,
                                        s=s,
                                        pos=i,
                                    )
                        else:
                            openEls.update(st)
                            newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                            newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                            if newOpaque != inOpaque or newProd != inProd:
                                inOpaque = newOpaque
                                inProd = newProd
                                stopLine, startSet, scanSearch = _resolveInlineScanMode(
                                    inOpaque,
                                    inProd,
                                    mdInline,
                                    stopAtNewline,
                                    s=s,
                                    pos=i,
                                )
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                        nodes.append(st)
                        lastNode = st
                        heldLast = False
                        heldCanMerge = False
                        i = nextI
                        continue

        # Fast inline path for `|var|` algorithm variables (avoids parseNode + Ok + throwaway list).
        if ch == "|" and not inProd and not inOpaque and algoEnabled:
            mVar = shorthandVarMatch(chars, i)
            if mVar is not None:
                if textStart != -1:
                    txt = chars[textStart:i]
                    rawNode = None
                    if minIndent > 0 and "\n" in txt:
                        txt = _stripIndentAfterNewlines(txt, indent, minIndent)
                    if "'" in txt:
                        rawNode = RawText.fromParts(s, textStart, i, txt)
                        rawNode.curlifyApostrophes(lastNode)
                        txt = rawNode.text
                    if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
                        lastNode.text += txt
                        lastNode.end = i
                    else:
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                        lastNode = RawText.fromParts(s, textStart, i, txt) if rawNode is None else rawNode
                        heldLast = True
                        heldCanMerge = True
                    textStart = -1
                nextI = mVar.end()
                varEl = Element.newEmpty("var")
                varEl.bsAutolinkSyntax = mVar[0]
                st = StartTag.fromElement(varEl, s, i, i + 1)
                if (
                    openEls._containerCount
                    and tags
                    and tags[-1].startTag.tag in directParentContainers
                    and not (blockParents and blockParents[-1][0] >= len(tags))
                ):
                    openEls.verifyDirectParent("var", st)
                varTxt = chars[i + 1 : nextI - 1]
                if minIndent > 0 and "\n" in varTxt:
                    varTxt = _stripIndentAfterNewlines(varTxt, indent, minIndent)
                varNode = RawText.fromParts(s, i + 1, nextI - 1, varTxt)
                endNode = EndTag.fromParts(s, nextI - 1, nextI, "var", st)
                if heldLast:
                    assert lastNode is not None
                    nodes.append(lastNode)
                    heldLast = False
                    heldCanMerge = False
                nodes.append(st)
                nodes.append(varNode)
                nodes.append(endNode)
                lastNode = endNode
                i = nextI
                continue
            # Not in prod/opaque and didn't match `|var|`, so parseNode would return Err.
            if textStart == -1:
                textStart = i
            scanFrom = i + 1
            match = scanSearch(chars, scanFrom)
            if match is None:
                i = end
                break
            i = match.start()
            if stopLine and chars[i] == "\n":
                if i - 2 >= scanFrom and chars[i - 1] == "-" and chars[i - 2] == "-" and (i < 3 or chars[i - 3] != "-"):
                    i -= 2
                else:
                    break
            continue

        # Allow fenced code blocks on the first line of a Markdown list item (after the marker is stripped).
        isAtLineStart = atLineStart and lastNode is None and (textStart == -1 or chars[textStart:i].strip() == "")
        res = parseNode(s, i, atLineStart=isAtLineStart, parseFast=True, inOpaque=inOpaque, inProd=inProd)
        if isOk(res):
            if textStart != -1:
                txt = chars[textStart:i]
                rawNode = None
                if not inOpaque:
                    if minIndent > 0 and "\n" in txt:
                        txt = _stripIndentAfterNewlines(txt, indent, minIndent)
                    if "'" in txt:
                        rawNode = RawText.fromParts(s, textStart, i, txt)
                        rawNode.curlifyApostrophes(lastNode)
                        txt = rawNode.text
                if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
                    lastNode.text += txt
                    lastNode.end = i
                else:
                    if heldLast:
                        assert lastNode is not None
                        nodes.append(lastNode)
                    lastNode = RawText.fromParts(s, textStart, i, txt) if rawNode is None else rawNode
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
                        newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                        newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                        if newOpaque != inOpaque or newProd != inProd:
                            inOpaque = newOpaque
                            inProd = newProd
                            stopLine, startSet, scanSearch = _resolveInlineScanMode(
                                inOpaque,
                                inProd,
                                mdInline,
                                stopAtNewline,
                                s=s,
                                pos=i,
                            )
                    if val:
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                            heldLast = False
                            heldCanMerge = False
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
                # [<code>, <a>, text, </a>, </code>]): net stack delta is 0, so only verifyDirectParent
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
                    if (
                        openEls._containerCount
                        and tags
                        and tags[-1].startTag.tag in directParentContainers
                        and not (blockParents and blockParents[-1][0] >= len(tags))
                    ):
                        openEls.verifyDirectParent(val[0].tag, val[0])
                    midNode: RawText = RawText.fromSafeText(val[1]) if type(val[1]) is SafeText else val[1]  # type: ignore[assignment]
                    el0 = val[0]._el
                    if not (
                        inOpaque or val[0].tag in opaqueTags or (el0.rareBs is not None and "bs-opaque" in el0.rareBs)
                    ):
                        if minIndent > 0 and "\n" in midNode.text and midNode.s is s:
                            midNode.text = _stripIndentAfterNewlines(midNode.text, indent, minIndent)
                        if "'" in midNode.text:
                            midNode.curlifyApostrophes(val[0])
                    if heldLast:
                        assert lastNode is not None
                        nodes.append(lastNode)
                        heldLast = False
                        heldCanMerge = False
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
                    if (
                        openEls._containerCount
                        and tags
                        and tags[-1].startTag.tag in directParentContainers
                        and not (blockParents and blockParents[-1][0] >= len(tags))
                    ):
                        openEls.verifyDirectParent("code", val[0])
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
                        if "'" in midNode.text:
                            midNode.curlifyApostrophes(val[1])
                    if heldLast:
                        assert lastNode is not None
                        nodes.append(lastNode)
                        heldLast = False
                        heldCanMerge = False
                    nodes.append(val[0])
                    nodes.append(val[1])
                    nodes.append(midNode)
                    nodes.append(val[3])
                    nodes.append(val[4])
                    lastNode = val[4]
                    i = nextI
                    continue
                # Macro expansions are parsed in a child Stream, so `val[0].s is not s` identifies them.
                if onMacroNodes is not None and not inOpaque and val and val[0].s is not None and val[0].s is not s:
                    onMacroNodes(val, s.col(i) == 1)
                # Update `openEls` incrementally per item so opaque tags inside `val`
                # (e.g. macro-expanded `<pre>` / `<code>` or `<xmp class=prod>`) suppress
                # curlification and indent-stripping on their enclosed text.
                itemOpaque = inOpaque
                sawEndTag = False
                for item in val:
                    if type(item) is SafeText:
                        item = RawText.fromSafeText(item)
                    if type(item) is RawText:
                        nodeCanMerge = item.s is s and item.text.count("\n") == chars.count("\n", item.start, item.end)
                        if not itemOpaque:
                            if minIndent > 0 and "\n" in item.text and item.s is s:
                                item.text = _stripIndentAfterNewlines(item.text, indent, minIndent)
                            if "'" in item.text:
                                item.curlifyApostrophes(lastNode)
                        if (
                            heldLast
                            and heldCanMerge
                            and nodeCanMerge
                            and type(lastNode) is RawText
                            and lastNode.end == item.start
                        ):
                            lastNode.text += item.text
                            lastNode.end = item.end
                        else:
                            if heldLast:
                                assert lastNode is not None
                                nodes.append(lastNode)
                            lastNode = item
                            heldLast = True
                            heldCanMerge = nodeCanMerge
                    else:
                        it = type(item)
                        if it is not EmphDelim and it is not Comment and it is not Doctype:
                            openEls.update(item)
                            itemOpaque = cfgInOpaque or openEls._opaqueCount > 0
                            if it is EndTag:
                                sawEndTag = True
                        if heldLast:
                            assert lastNode is not None
                            nodes.append(lastNode)
                        nodes.append(item)
                        lastNode = item
                        heldLast = False
                        heldCanMerge = False
                newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                if newOpaque != inOpaque or newProd != inProd:
                    inOpaque = newOpaque
                    inProd = newProd
                    stopLine, startSet, scanSearch = _resolveInlineScanMode(
                        inOpaque,
                        inProd,
                        mdInline,
                        stopAtNewline,
                        s=s,
                        pos=i,
                    )
                if stopAtTagDepth is not None and sawEndTag and len(tags) <= stopAtTagDepth:
                    i = nextI
                    stoppedAtTag = True
                    break
            elif type(val) is RawText or type(val) is SafeText:
                rawItem: RawText = RawText.fromSafeText(val) if type(val) is SafeText else val  # type: ignore[assignment]
                nodeCanMerge = rawItem.s is s and rawItem.text.count("\n") == chars.count(
                    "\n",
                    rawItem.start,
                    rawItem.end,
                )
                if not inOpaque:
                    if minIndent > 0 and "\n" in rawItem.text and rawItem.s is s:
                        rawItem.text = _stripIndentAfterNewlines(rawItem.text, indent, minIndent)
                    if "'" in rawItem.text:
                        rawItem.curlifyApostrophes(lastNode)
                if (
                    heldLast
                    and heldCanMerge
                    and nodeCanMerge
                    and type(lastNode) is RawText
                    and lastNode.end == rawItem.start
                ):
                    lastNode.text += rawItem.text
                    lastNode.end = rawItem.end
                else:
                    if heldLast:
                        assert lastNode is not None
                        nodes.append(lastNode)
                    lastNode = rawItem
                    heldLast = True
                    heldCanMerge = nodeCanMerge
            else:
                vt = type(val)
                if vt is not EmphDelim and vt is not Comment and vt is not Doctype:
                    openEls.update(val)
                    newOpaque = cfgInOpaque or openEls._opaqueCount > 0
                    newProd = cssEnabled and (cfgInProd or openEls._prodCount > 0)
                    if newOpaque != inOpaque or newProd != inProd:
                        inOpaque = newOpaque
                        inProd = newProd
                        stopLine, startSet, scanSearch = _resolveInlineScanMode(
                            inOpaque,
                            inProd,
                            mdInline,
                            stopAtNewline,
                            s=s,
                            pos=i,
                        )
                if heldLast:
                    assert lastNode is not None
                    nodes.append(lastNode)
                nodes.append(val)
                lastNode = val
                heldLast = False
                heldCanMerge = False
                if stopAtTagDepth is not None and vt is EndTag and len(tags) <= stopAtTagDepth:
                    i = nextI
                    stoppedAtTag = True
                    break
            i = nextI
            continue

        if textStart == -1:
            textStart = i
        scanFrom = i + 1
        match = scanSearch(chars, scanFrom)
        if match is None:
            i = end
            break
        i = match.start()
        if stopLine and chars[i] == "\n":
            if i - 2 >= scanFrom and chars[i - 1] == "-" and chars[i - 2] == "-" and (i < 3 or chars[i - 3] != "-"):
                i -= 2
            else:
                break

    if textStart != -1:
        txt = chars[textStart:i]
        rawNode = None
        if not inOpaque:
            if minIndent > 0 and "\n" in txt:
                txt = _stripIndentAfterNewlines(txt, indent, minIndent)
            if "'" in txt:
                rawNode = RawText.fromParts(s, textStart, i, txt)
                rawNode.curlifyApostrophes(lastNode)
                txt = rawNode.text
        if heldLast and heldCanMerge and type(lastNode) is RawText and lastNode.end == textStart:
            lastNode.text += txt
            lastNode.end = i
        else:
            if heldLast:
                assert lastNode is not None
                nodes.append(lastNode)
            lastNode = RawText.fromParts(s, textStart, i, txt) if rawNode is None else rawNode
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


def nodesFromStream(s: Stream, start: int) -> t.Generator[ParserNode, None, None]:
    """Consume `s` from `start` to EOF, yielding curlified and coalesced `ParserNode`s."""
    nodes, _ = parseInlineNodes(s, start)
    yield from nodes


def closeOpenElements(s: Stream, context: str | StartTag | t.ElementT | None = None) -> list[EndTag]:
    """Close any elements still open on `s.openEls` at EOF (silently for a trailing `<p>`, logging an error otherwise)."""
    nodes = []
    i = len(s)
    stopper: StartTag | None = None
    if context is None:
        containerLoc = "document"
    elif isinstance(context, str):
        containerLoc = context
    elif isinstance(context, StartTag):
        containerLoc = f"<{context.tag}> (at {context.loc})"
        stopper = context
    else:
        containerLoc = f"<{context.tag}>"
        if lineNum := context.get("bs-line-number"):
            containerLoc += f" (at {lineNum})"
    tags = s.openEls.tags
    stopDepth = 0
    if stopper is not None:
        for idx in range(len(tags) - 1, -1, -1):
            if tags[idx].startTag is stopper:
                stopDepth = idx + 1
                break
    if len(tags) > stopDepth and tags[-1].startTag.tag == "p":
        # A final open <p> is fine, it's meant to auto-close itself
        entry = s.openEls.popEntry()
        nodes.append(EndTag.fromStream(s, i, i, entry.startTag))
    # If there's still stuff open above `stopDepth`, tho, that's a problem
    leaked = tags[stopDepth:]
    if leaked:
        if len(leaked) == 1:
            entry = leaked[0]
            if containerLoc:
                msg = f"<{entry.startTag.tag}> element was still open at the end of the {containerLoc}"
            else:
                msg = f"<{entry.startTag.tag}> element was still open at the end of your document."
            m.die(msg, lineNum=entry.startTag.loc)
        else:
            endTarget = f"the {containerLoc}" if containerLoc else "your document"
            m.die(
                f"{len(leaked)} elements were still open at the end of {endTarget}.\nOpen tags: {', '.join(s.openEls.printOpenTags(stopDepth))}",
            )
        while len(tags) > stopDepth:
            entry = s.openEls.popEntry()
            nodes.append(EndTag.fromStream(s, i, i, entry.startTag))
    return nodes


def generateResults(
    s: Stream,
    start: int,
    experimental: bool = False,
) -> t.Generator[OkT[ParserNode | list[ParserNode]], None, None]:
    """Yield raw `Ok` parse results from `parseAnything()` until EOF, stopping at every `POSSIBLE_NODE_START_CHARS` boundary."""
    i = start
    end = len(s)
    while i < end:
        res = parseAnything(s, i, experimental=experimental)
        if isOk(res):
            yield res
            _, i, _ = res
        else:
            return


def generateExperimentalNodes(s: Stream, start: int, coll: list[ParserNode]) -> t.Generator[int, None, None]:
    """
    Does an experimental parse, collecting ParserNodes into the passed list.
    Yields the stream index it's up to.
    Intended to be used in a for-loop, where you manually break when you detect the end.
    """
    for res in generateResults(s, start, experimental=True):
        node, i, _ = res
        if isinstance(node, list):
            coll.extend(node)
        else:
            coll.append(node)
        yield i


def parseAnything(s: Stream, start: int, experimental: bool = False) -> ResultT[ParserNode | list[ParserNode]]:
    """
    Either returns ParserNode(s) a la parseNode(),
    or returns a RawText node up to the next POSSIBLE_NODE_START_CHAR
    (possibly starting with such a char).
    (It does not parse the next node,
    but if the possible start char it ends at
    does not, in fact, start a node,
    it can return multiple RawTexts in a row.)

    Unlike parseNode(), this never fails to generate a result
    unless the stream is at eof.
    """
    if s.eof(start):
        return Err(start)
    if s.config.rawHtml:
        if s.chars[start] in ("&", "<"):
            res = parseNode(s, start)
            if isOk(res):
                return res
        match = _RAW_HTML_START_RE.search(s.chars, start + 1)
        i = match.start() if match else s.length
        node = RawText.fromStream(s, start, i)
        return Ok(node, i)
    inOpaque = s.inOpaqueElement()
    inProd = s.config.css and s.inProdElement()
    inEmph = s.config.markdownInline and not inOpaque and not inProd
    startSet = _PROD_NODE_START_SET if inProd else (_EMPH_NODE_START_SET if inEmph else ACTUAL_NODE_START_SET)
    if s.chars[start] in startSet:
        res = parseNode(s, start, parseFast=True, inOpaque=inOpaque, inProd=inProd)
        if isOk(res):
            if not experimental:
                s.observeResult(res)
            return res
    possRe = (
        _PROD_POSSIBLE_NODE_START_RE if inProd else (_EMPH_POSSIBLE_NODE_START_RE if inEmph else POSSIBLE_NODE_START_RE)
    )
    match = possRe.search(s.chars, start + 1)
    i = match.start() if match else s.length
    node = RawText.fromStream(s, start, i)
    return Ok(node, i)


def _parseCharRefNode(s: Stream, start: int) -> OkT[RawText | SafeText]:
    """Parse a character reference at `start`, returning a normalized `RawText` or fallback `SafeText`."""
    ch, i, _ = html.parseCharRef(s, start, context=html.CharRefContext.NonAttr)
    if ch is not None:
        if isinstance(ch, str):
            return Ok(RawText.fromStream(s, start, i, f"&#{ord(ch)};"), i)
        return Ok(ch, i)
    return Ok(SafeText.fromStream(s, start, start + 1), start + 1)


def _dieAutolinkInA(description: str, s: Stream, start: int) -> None:
    """Log an error when an autolink shorthand was parsed inside an already-open `<a>`."""
    m.die(
        f"Parsed {description} inside of an <a>. Either close the <a> properly, or escape the autolink.",
        lineNum=s.loc(start),
    )


def parseNode(
    s: Stream,
    start: int,
    *,
    atLineStart: bool = False,
    parseFast: bool = False,
    inOpaque: bool = False,
    inProd: bool = False,
) -> ResultT[ParserNode | list[ParserNode]]:
    """
    Parses one or more Nodes from the start of the stream.
    Might return multiple nodes, as a list.
    Failure means the stream doesn't start with a special Node
    (it'll just be text),
    but Text *can* be validly returned sometimes as the node.

    When `parseFast` is True, the caller guarantees that:
    - `start < s.length` (not at EOF),
    - `s.config.rawHtml` is False,
    - `s.chars[start]` is already in the active candidate start set
      (`_PROD_NODE_START_SET`, `_EMPH_NODE_START_SET`, or `ACTUAL_NODE_START_SET`), and
    - `inOpaque` and `inProd` reflect the current `Stream` / `TagStack` state.
    Hot-path callers (`parseInlineNodes()`, `parseAnything()`) pass `parseFast=True`
    to skip redundant EOF, `rawHtml`, `startSet`, and tag-stack checks.
    """
    # pylint: disable=protected-access
    chars = s.chars
    length = s.length
    cfg = s.config
    node: ParserNode | list[ParserNode] | None
    if not parseFast:
        if start >= length:
            return Err(start)
        first1 = chars[start]
        if cfg.rawHtml:
            if first1 == "&":
                return _parseCharRefNode(s, start)
            if first1 == "<":
                node, i, _ = parseAngleStart(s, start)
                if node is not None:
                    return Ok(node, i)
                return Ok(SafeText.fromStream(s, start, start + 1), start + 1)
            return Err(start)

        inOpaque = s.inOpaqueElement()
        inProd = cfg.css and s.inProdElement()
        inEmph = cfg.markdownInline and not inOpaque and not inProd
        startSet = _PROD_NODE_START_SET if inProd else (_EMPH_NODE_START_SET if inEmph else ACTUAL_NODE_START_SET)
        if first1 not in startSet:
            return Err(start)
    else:
        first1 = chars[start]

    if first1 == "<":
        node, i, _ = parseAngleStart(s, start)
        if node is not None:
            return Ok(node, i)
        nextCh = chars[start + 1] if start + 1 < length else ""
        if nextCh == "<":
            if cfg.css:
                if s.openEls._tagCounts.get("a", 0):
                    m.die(
                        "Parsed a CSS production autolink (<<foo>>) inside of an <a> or another autolink. Either close the <a> properly, or escape the autolink.",
                        lineNum=s.loc(start),
                    )
                    return Ok(SafeText.fromStream(s, start, start + 2), start + 2)
                prodRes = css.parseCSSProduction(s, start)
                if isOk(prodRes):
                    return prodRes
        elif nextCh == "{" and cfg.markup and not inOpaque:
            if cfg.idl and start + 2 < length and chars[start + 2] == "{":
                # Catch things like `{{Promise}}<{{Foo}}>` from being parsed as element links
                return Ok(SafeText.fromStream(s, start, start + 1), start + 1)
            inA = s.openEls._tagCounts.get("a", 0) > 0
            elementRes = autolinks.parseAutolinkElement(s, start, generateResults)
            if isOk(elementRes):
                if inA:
                    _dieAutolinkInA("a markup autolink (<{...}>)", s, start)
                return elementRes
        return Ok(SafeText.fromStream(s, start, start + 1), start + 1)

    if first1 == "&":
        if inProd and not s.openEls._tagCounts.get("a", 0):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        return _parseCharRefNode(s, start)

    if first1 == "'":
        if cfg.css and not inOpaque:
            if chars[start : start + 3] == "'''":
                i = start + 3
                while i < length and chars[i] == "'":
                    i += 1
                m.die(
                    f"Saw {chars[start:i]}. This is probably a typo intended to be a double apostrophe, starting a CSS maybe autolink; if not, please escape some of the apostrophes.",
                    lineNum=s.loc(start),
                )
                return Ok(RawText.fromStream(s, start, i), i)
            if start + 1 < length and chars[start + 1] == "'" and (start == 0 or chars[start - 1] != "="):
                # Avoid treating empty single-quoted HTML attributes like `attr=''` as a CSS maybe autolink.
                maybeRes = css.parseCSSMaybe(s, start, generateResults, generateExperimentalNodes)
                if isOk(maybeRes):
                    return maybeRes
                return Err(start)
            inA = s.openEls._tagCounts.get("a", 0) > 0
            propdescRes = css.parseCSSPropdesc(s, start)
            if isOk(propdescRes):
                if inA:
                    _dieAutolinkInA("a CSS property autolink ('foo')", s, start)
                return propdescRes
        if inProd and not s.openEls._tagCounts.get("a", 0):
            litRes = css.parseCSSProductionLiteral(s, start)
            if isOk(litRes):
                return litRes
        return Err(start)

    if first1 == "[":
        if not inOpaque:
            nextCh = chars[start + 1] if start + 1 < length else ""
            if nextCh == "=" and cfg.dfn:
                inA = s.openEls._tagCounts.get("a", 0) > 0
                dfnRes = autolinks.parseAutolinkDfn(s, start, generateResults)
                if isOk(dfnRes):
                    if inA:
                        _dieAutolinkInA("a dfn autolink ([=...=])", s, start)
                    return dfnRes
            elif nextCh == "$" and cfg.dfn:
                inA = s.openEls._tagCounts.get("a", 0) > 0
                abstractRes = autolinks.parseAutolinkAbstract(s, start, generateResults)
                if isOk(abstractRes):
                    if inA:
                        _dieAutolinkInA("an abstract-op autolink ([$...$])", s, start)
                    return abstractRes
            elif nextCh == ":" and cfg.header:
                inA = s.openEls._tagCounts.get("a", 0) > 0
                headerRes = autolinks.parseAutolinkHeader(s, start, generateResults)
                if isOk(headerRes):
                    if inA:
                        _dieAutolinkInA("an http-header autolink ([:...:])", s, start)
                    return headerRes
            elif nextCh == "[" and cfg.biblio:
                if not (s.openEls._tagCounts.get("a", 0) or s.openEls._tagCounts.get("dfn", 0)):
                    # The WebIDL "private slot" syntax overlaps with biblio autolinks,
                    # but biblios don't belong in links or dfns *anyway*. So I'll just
                    # not parse biblios *at all* in those contexts, rather than throw
                    # errors like the other autolinks.
                    biblioRes = autolinks.parseAutolinkBiblioSection(s, start, generateResults)
                    if isOk(biblioRes):
                        return biblioRes
            if cfg.markdownInline and (start == 0 or chars[start - 1] != "["):
                linkRes = markdown.parseMarkdownLink(s, start, generateExperimentalNodes)
                if isOk(linkRes):
                    return linkRes
        if (start == 0 or chars[start - 1] != "[") and macros.isMacroStart(s, start + 1):
            macroRes = macros.parseMacroToNodes(s, start, nodesFromStream)
            if isOk(macroRes):
                return macroRes
        return Err(start)

    if first1 == "{":
        if inProd and not s.openEls._tagCounts.get("a", 0):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if not inOpaque:
            nextCh = chars[start + 1] if start + 1 < length else ""
            if nextCh == "{" and cfg.idl:
                inA = s.openEls._tagCounts.get("a", 0) > 0
                idlRes = autolinks.parseAutolinkIdl(s, start, generateResults)
                if isOk(idlRes):
                    if inA:
                        _dieAutolinkInA("an IDL autolink ({{...}})", s, start)
                    return idlRes
            elif nextCh == "^" and cfg.cddl:
                inA = s.openEls._tagCounts.get("a", 0) > 0
                cddlRes = autolinks.parseAutolinkCddl(s, start, generateResults)
                if isOk(cddlRes):
                    if inA:
                        _dieAutolinkInA("a CDDL autolink ({^...^})", s, start)
                    return cddlRes
        return Err(start)

    if first1 == "|":
        if inProd and not s.openEls._tagCounts.get("a", 0):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if cfg.algorithm and not inOpaque:
            varRes = autolinks.parseShorthandVariable(s, start)
            if isOk(varRes):
                return varRes
        return Err(start)

    if first1 == "*":
        if inProd and not s.openEls._tagCounts.get("a", 0):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if cfg.markdownInline and not inOpaque:
            return markdown.parseEmphasisRun(s, start)
        return Err(start)

    if first1 in ("`", "~"):
        el, i, _ = markdown.parseFencedCodeBlock(s, start, atLineStart=atLineStart)
        if el is not None:
            if blockType := html.isDatablock(el.startTag, s.loc(i)):
                el.startTag.setAttr("bs-datablock-type", blockType)
                return Ok(el, i)
            if cfg.css and "prod" in el.startTag.getClasses():
                bodyNodes = css.parseCSSProductionGrammarInText(s, s.nextLineStart(start), el.data)
                return Ok([el.startTag, *bodyNodes, EndTag.fromStream(s, i, i, el.startTag)], i)
            return Ok(el, i)
        if first1 == "`" and cfg.markdownInline:
            els, i, _ = markdown.parseCodeSpan(s, start)
            if els is not None:
                return Ok(els, i)
        return Err(start)

    if first1 in ("-", "—"):
        if (first1 == "-" and chars[start : start + 3] == "--\n") or (
            first1 == "—" and chars[start : start + 2] == "—\n"
        ):
            match, i, _ = s.matchRe(start, emdashRe)
            if match is not None:
                return Ok(RawText.fromStream(s, start, i, "—\u200b"), i)
        return Err(start)

    if first1 == "\\":
        first2 = chars[start : start + 2]
        first3 = chars[start : start + 3]
        if cfg.markdownInline and first2 == r"\`":
            return Ok(RawText.fromStream(s, start, start + 2, "`"), start + 2)
        if cfg.css and not inOpaque and first2 == r"\'":
            i = start + 2
            while i < length and chars[i] == "'":
                i += 1
            return Ok(RawText.fromStream(s, start, i, chars[start + 1 : i]), i)
        if cfg.css and first3 == "\\<<":
            return Ok(SafeText.fromStream(s, start, start + 3, "<<"), start + 3)
        if not inOpaque:
            if cfg.dfn and first3 in ("\\[=", "\\[$"):
                return Ok(RawText.fromStream(s, start, start + 3, "[" + chars[start + 2]), start + 3)
            if cfg.header and first3 == "\\[:":
                return Ok(RawText.fromStream(s, start, start + 3, "[:"), start + 3)
            if cfg.idl and first3 == "\\{{":
                return Ok(RawText.fromStream(s, start, start + 3, "{{"), start + 3)
            if cfg.cddl and first3 == "\\{^":
                return Ok(RawText.fromStream(s, start, start + 3, "{^"), start + 3)
            if cfg.markup and first3 == "\\<{":
                return Ok(SafeText.fromStream(s, start, start + 3, "<{"), start + 3)
            if cfg.algorithm and first2 == "\\|":
                return Ok(RawText.fromStream(s, start, start + 2, "|"), start + 2)
            if cfg.biblio and first3 == "\\[[":
                return Ok(RawText.fromStream(s, start, start + 3, "[["), start + 3)
            if cfg.markdownInline:
                if first2 == "\\[":
                    return Ok(RawText.fromStream(s, start, start + 2, "["), start + 2)
                if first2 == "\\*":
                    return Ok(RawText.fromStream(s, start, start + 2, "*"), start + 2)
        if first2 == "\\[" and macros.isMacroStart(s, start + 2):
            # an escaped macro, so handle it here
            return Ok(RawText.fromStream(s, start, start + 2, "["), start + 2)
        if cfg.markdownEscapes and not inOpaque and markdown.isMarkdownEscape(s, start):
            return Ok(RawText.fromStream(s, start, start + 2, f"&#{ord(chars[start + 1])};"), start + 2)
        return Err(start)

    if inProd and not s.openEls._tagCounts.get("a", 0) and first1 in css.PROD_GRAMMAR_START_SET:
        grammarRes = css.parseCSSProductionGrammar(s, start)
        if isOk(grammarRes):
            return grammarRes

    return Err(start)


def parseAngleStart(s: Stream, start: int) -> ResultT[ParserNode | list[ParserNode]]:
    """Dispatch constructs starting with `<`: doctypes, comments, tags, raw elements, metadata blocks, and repo links."""
    if s.metadataSpans and (metaEnd := s.metadataSpans.get(start)) is not None:
        return Ok(RawText.fromStream(s, start, metaEnd, ""), metaEnd)
    i = start + 1
    nextCh = s.chars[i] if i < s.length else ""
    if nextCh == "!":
        dtRes = html.parseDoctype(s, start)
        if isOk(dtRes):
            return dtRes
        commentRes = html.parseComment(s, start)
        if isOk(commentRes):
            return commentRes
        return Err(start)

    if nextCh == "?":
        # XML PI, definitely invalid.
        m.die("XML Processing Instructions are invalid in HTML.", lineNum=s.loc(start))
        return Err(start)

    if nextCh == "/":
        endTag, i, _ = html.parseEndTag(s, start)
        if endTag is not None:
            if not s.config.rawHtml and endTag.tag == "l":
                # Should have been caught by parseLToEnd().
                # Since it wasn't, that means there was a parse error.
                endTag.tag = "span"
            return Ok(endTag, i)
        return Err(start)

    startTag, i, _ = html.parseStartTag(s, start, parseRepoLink=autolinks.parseRepositoryLink)
    if startTag is not None:
        if isinstance(startTag, (SelfClosedTag, list)):
            return Ok(startTag, i)
        tag = startTag.tag
        if s.config.rawHtml:
            if tag in elements.RAW_ELEMENTS:
                text, i, _ = html.parseRawElementToEnd(s, i, tag)
                return Ok(RawElement.fromStream(s, start, i, startTag, text), i)
            return Ok(startTag, i)
        if tag not in _SPECIAL_START_TAGS:
            return Ok(startTag, i)
        if tag == "l":
            nodes, i, _ = parseLToEnd(s, i, startTag)
            if nodes is not None:
                return Ok(nodes, i)
            # Fall back to a plain `<span>`, renaming `data-link-type` so downstream autolink passes ignore it.
            startTag.setTag("span")
            if (linkType := startTag.popAttr("data-link-type")) is not None:
                startTag.setAttr("bs-link-type", linkType)
            return Ok(startTag, i)
        if tag == "bs-macro" and not s.inOpaqueElement():
            return parseBsMacro(s, startTag, i)
        el: ParserNode | None
        if tag == "title" and not s.openEls.inTagContext("svg"):
            # Stash the HTML `<title>` text in an attribute so later pipeline stages can inspect it cleanly.
            text, endI, _ = html.parseTitleToEnd(s, i)
            if text is not None:
                startTag.setAttr("bs-title-contents", text)
                el = RawElement.fromStream(s, start, endI, startTag, "")
                return Ok(el, endI)
            else:
                # <title> was never closed. Go ahead and close it empty.
                # parseTitleToEnd() already emitted an error message.
                els = [startTag, EndTag.fromStream(s, i, i, startTag)]
                return Ok(els, i)
        elif (
            tag in ("pre", "xmp")
            and html.isMetadataBlock(startTag)
            and not s.inOpaqueElement()
            and start == s.currentLineStart(start)
            and s.col(start) == 1
        ):
            el, endI, _ = html.parseMetadataBlockToEnd(s, start, startTag, i)
            if el is not None:
                if s.metadataSpans is not None:
                    m.die(
                        "Found a metadata block too far down in the document; please move all metadata blocks near the top of the document.",
                        lineNum=s.loc(start),
                    )
                # Just remove it from the doc.
                rawText = RawText.fromStream(s, start, endI, "")
                return Ok(rawText, endI)
        elif tag == "pre":
            if blockType := html.isDatablock(startTag, s.loc(i)):
                text, i, _ = html.parseDatablockPreToEnd(s, i)
                if text is None:
                    return Err(start)
                if startTag.hasAttr("bs-macros"):
                    text = macros.replaceMacrosInText(text, s, start, context="<pre> contents")
                startTag.setAttr("bs-datablock-type", blockType)
                el = SafeElement.fromStream(s, start, i, startTag, text)
                return Ok(el, i)
            else:
                return Ok(startTag, i)
        elif tag in ("script", "style"):
            text, i, _ = html.parseRawElementToEnd(s, i, tag)
            if startTag.hasAttr("bs-macros"):
                text = macros.replaceMacrosInText(
                    text,
                    s,
                    start,
                    context=f"<{tag}> contents",
                )
            if blockType := html.isDatablock(startTag, s.loc(i)):
                startTag.setAttr("bs-datablock-type", blockType)
            el = RawElement.fromStream(s, start, i, startTag, text)
            return Ok(el, i)
        elif tag == "xmp":
            # Rewrite deprecated `<xmp>` to `<pre bs-was-xmp>` with HTML-escaped body.
            startTag.setTag("pre")
            startTag.setAttr("bs-was-xmp", "")
            bodyStart = i
            text, i, _ = html.parseRawElementToEnd(s, i, "xmp")
            hasMacros = startTag.hasAttr("bs-macros")
            if hasMacros:
                text = macros.replaceMacrosInText(text, s, start, context="<xmp> contents")
            if blockType := html.isDatablock(startTag, s.loc(i)):
                startTag.setAttr("bs-datablock-type", blockType)
            elif s.config.css and "prod" in startTag.getClasses():
                bodyNodes = css.parseCSSProductionGrammarInText(s, bodyStart, text, exactOffsets=not hasMacros)
                return Ok([startTag, *bodyNodes, EndTag.fromStream(s, i, i, startTag)], i)
            el = SafeElement.fromStream(s, start, i, startTag, text)
            return Ok(el, i)
        else:
            return Ok(startTag, i)

    # `<org/repo#123>` is handled inside parseStartTag(); this catches tagless `<#123>` links.
    if s.config.repositoryLinks:
        repolink, i, _ = autolinks.parseRepositoryLink(s, start)
        if repolink is not None:
            return Ok(repolink, i)

    return Err(start)


def parseLToEnd(s: Stream, start: int, lTag: StartTag) -> ResultT[ParserNode | list[ParserNode]]:
    """
    Parses the contents of an <l>, which should be a bikeshed inline shorthand of some kind.
    This is done without checking for opaqueness (as it's an explicit request)
    and without even checking which autolink syntaxes are turned on
    (again, it's an explicit request, so there's no possibility of accidents).

    Call with s[i] after the opening <l> tag.
    Returns with s[i] after the </l> tag,
    with the shorthand element in the Result.
    """
    if s.eof(start):
        return Err(start)

    first1 = s[start]
    first2 = s.slice(start, start + 2)

    # First, parse an autolink
    nodes: ParserNode | list[ParserNode] | None
    if first2 == "''":
        nodes, i, _ = css.parseCSSMaybe(s, start, generateResults, generateExperimentalNodes)
    elif first1 == "'":
        nodes, i, _ = css.parseCSSPropdesc(s, start)
    elif first2 == "<<":
        nodes, i, _ = css.parseCSSProduction(s, start)
    elif first2 == "[=":
        nodes, i, _ = autolinks.parseAutolinkDfn(s, start, generateResults)
    elif first2 == "[$":
        nodes, i, _ = autolinks.parseAutolinkAbstract(s, start, generateResults)
    elif first2 == "[:":
        nodes, i, _ = autolinks.parseAutolinkHeader(s, start, generateResults)
    elif first2 == "{{":
        nodes, i, _ = autolinks.parseAutolinkIdl(s, start, generateResults)
    elif first2 == "{^":
        nodes, i, _ = autolinks.parseAutolinkCddl(s, start, generateResults)
    elif first2 == "<{":
        nodes, i, _ = autolinks.parseAutolinkElement(s, start, generateResults)
    elif first2 == "[[":
        nodes, i, _ = autolinks.parseAutolinkBiblioSection(s, start, generateResults)
    else:
        # No recognized syntax
        nodes, i = None, start
    if nodes is None:
        m.die("<l> element didn't contain a recognized autolink syntax", lineNum=s.loc(start))
        return Err(start)
    assert isinstance(nodes, list)

    # Then, parse a </l>
    endTag, i, _ = html.parseEndTag(s, i)
    if endTag is None:
        m.die("<l> element had unrecognized syntax after the autolink", lineNum=s.loc(i))
        return Err(start)
    elif endTag.tag != "l":
        m.die("<l> element wasn't closed by a </l>", lineNum=s.loc(i))
        return Err(start)

    # Find the <a> start tag in the results
    for node in nodes:
        if isinstance(node, StartTag) and node.tag in ("a", "bs-link"):
            realStart = node
            break
    else:
        m.die(
            "Programming error - successfully parsed an autolink, but couldn't find the <a> in the parsed results. Please report this!",
            lineNum=s.loc(start),
        )
        return Err(start)

    # Transfer any <l> attributes to the autolink start tag
    lTag.transferAttrsTo(realStart)

    # Now just return the autolink, but with cursor set past the </l>
    return Ok(nodes, i)


def parseBsMacro(s: Stream, startTag: StartTag, bodyStart: int) -> ResultT[list[ParserNode]]:
    """Consume a `<bs-macro>` body through `</bs-macro>` and expand the macro or its fallback into nodes."""
    fallbackText, endI, _ = html.parseBsMacroToEnd(s, bodyStart, startTag)
    if fallbackText is None:
        return Ok([], s.length)
    resolved = macros.resolveBsMacro(s, startTag, fallbackText, bodyStart)
    if resolved.nodes is not None:
        return Ok(resolved.nodes, endI)
    if resolved.stream is None:
        return Ok([], endI)
    if s.config.markdownBlock and s.blockParser is not None:
        return Ok(s.blockParser(resolved.stream), endI)
    return Ok(list(nodesFromStream(resolved.stream, 0)), endI)
