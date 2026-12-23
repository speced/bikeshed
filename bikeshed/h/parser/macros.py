"""Bikeshed `[MACRO]`, `[MACRO?]`, and `<bs-macro>` text macro parsing and expansion."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ... import constants, t
from ... import messages as m
from .. import elements
from .indents import skipHws
from .nodes import ParserNode, RawText, StartTag, cloneParserNodes
from .preds import WHITESPACE_CHARS
from .result import Err, Ok
from .stream import Stream
from .tagstack import TagStack

if t.TYPE_CHECKING:
    from .result import ResultT

# Require at least one uppercase ASCII letter so numeric spans like `[012]` or `[-012]` don't match.
_MACRO_NAME_PAT = r"[A-Z0-9-]*[A-Z][A-Z0-9-]*"
_MACRO_START_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")
MACRO_RE = re.compile(rf"({_MACRO_NAME_PAT})(\??)\]")

# Treat [ as an escape character, too, so [[RFC2119]]/etc won't
# get accidentally recognized as a macro.
MACRO_ATTRIBUTE_RE = re.compile(rf"([\[\\]?)\[({_MACRO_NAME_PAT})(\??)\]")

_BS_MACRO_SCAN_RE = re.compile(
    r"<!--|<(?P<tag>[a-zA-Z][a-zA-Z0-9._-]*)[\t\n\x0c />]|</bs-macro>|^[ \t]*(?P<fence>`{3,}|~{3,})",
    re.I | re.M,
)
_BS_MACRO_RAW_CLOSE_RES: dict[str, t.Pattern] = {tag: re.compile(rf"</{tag}>", re.I) for tag in elements.RAW_ELEMENTS}
_BS_MACRO_OPAQUE_SCAN_RES: dict[str, t.Pattern] = {}


@dataclass(slots=True)
class _MacroMissingOptional:
    """An optional `[MACRO?]` whose name was not defined."""

    end: int


@dataclass(slots=True)
class _MacroError:
    """An unmatched required `[MACRO]` or recursion-overflow macro (error already reported)."""

    end: int


@dataclass(slots=True)
class _MacroNodes:
    """A `[MACRO]` resolved directly to cloned pre-parsed `ParserNode`s."""

    end: int
    nodes: list[ParserNode]


@dataclass(slots=True)
class _MacroStream:
    """A `[MACRO]` resolved to a child `Stream` for further parsing/expansion."""

    end: int
    display: str
    text: str
    streamContext: str
    stream: Stream
    preExpanded: bool = False


type _ResolvedTextMacro = _MacroMissingOptional | _MacroError | _MacroStream
type _ResolvedMacro = _ResolvedTextMacro | _MacroNodes


@dataclass(slots=True)
class BsMacroNodes:
    """A `<bs-macro>` resolved directly to cloned pre-parsed `ParserNode`s."""

    nodes: list[ParserNode]


@dataclass(slots=True)
class BsMacroStream:
    """A `<bs-macro>` resolved to a child `Stream` (either the macro value or its fallback body)."""

    stream: Stream
    isFallback: bool = False


type ResolvedBsMacro = BsMacroNodes | BsMacroStream | None


def resolveBsMacro(
    s: Stream,
    startTag: StartTag,
    fallbackText: str,
    fallbackStart: int,
    *,
    openEls: TagStack | None = None,
) -> ResolvedBsMacro:
    """Resolve `<bs-macro>` attributes and body into pre-parsed nodes, a child `Stream`, or `None` if empty."""
    rawNameAttr = startTag.getAttr("name")
    rawName = rawNameAttr.strip() if rawNameAttr is not None else ""
    if not rawName:
        m.die("<bs-macro> element requires a 'name' attribute.", lineNum=startTag.loc)
        return None

    macroName = rawName.upper()
    if macroName in s.config.nodeMacros:
        preparsed = s.config.nodeMacros[macroName]
        if preparsed:
            return BsMacroNodes(nodes=cloneParserNodes(preparsed))
        macroText: str | None = ""
    else:
        macroText = s.config.macros.get(macroName)
        if macroText:
            streamContext = f'<bs-macro name="{rawName}"> (line {startTag.loc})'
            try:
                sub = s.subStream(context=streamContext, chars=macroText, openEls=openEls)
            except RecursionError:
                m.die(
                    f'Macro replacement for <bs-macro name="{rawName}"> recursed more than {s.depth} levels deep; probably your text macros are accidentally recursive.',
                    lineNum=startTag.loc,
                )
                return None
            return BsMacroStream(stream=sub)

    if fallbackText.strip():
        # Preserve original document column numbers across the `<bs-macro ...>` opener and any outer
        # blockquote `colOffsets`, without incrementing `depth` since fallback is literal source text.
        startLineIdx = s.lineIndex(fallbackStart)
        startLine = s.line(fallbackStart, startLineIdx)
        firstColOffset = (fallbackStart - s.currentLineStart(fallbackStart)) + s.colOffset(startLineIdx)
        numLines = fallbackText.count("\n") + 1
        colOffsets = [firstColOffset]
        for offsetIdx in range(1, numLines):
            colOffsets.append(s.colOffset(startLineIdx + offsetIdx))
        sub = s.subStream(
            context=s.config.context,
            chars=fallbackText,
            startLine=startLine,
            colOffsets=colOffsets,
            openEls=openEls,
            depth=s.depth,
        )
        return BsMacroStream(stream=sub, isFallback=True)

    if macroText is None and not startTag.hasAttr("optional"):
        m.die(
            f'Found unmatched <bs-macro name="{rawName}">. Correct the macro name, add fallback content, or add an `optional` attribute.',
            lineNum=startTag.loc,
        )
    return None


def isMacroStart(s: Stream, start: int) -> bool:
    """Fast pre-check returning True if `s[start]` could begin a `[MACRO]` name."""
    return s[start] in _MACRO_START_CHARS


@t.overload
def _resolveMacro(s: Stream, start: int, *, allowNodes: t.Literal[False] = False) -> _ResolvedTextMacro | None: ...


@t.overload
def _resolveMacro(s: Stream, start: int, *, allowNodes: t.Literal[True]) -> _ResolvedMacro | None: ...


def _resolveMacro(s: Stream, start: int, *, allowNodes: bool = False) -> _ResolvedMacro | None:
    """Match `[MACRO]` / `[MACRO?]` at `start`, look up its value, and build a child `Stream` (or cloned nodes)."""
    if s[start] != "[":
        return None
    match, i, _ = s.matchRe(start + 1, MACRO_RE)
    if match is None:
        return None
    macroName = match[1]
    optional = match[2] == "?"
    if macroName not in s.config.macros and macroName not in s.config.nodeMacros:
        if optional:
            return _MacroMissingOptional(end=i)
        m.die(
            f"Found unmatched text macro {s.slice(start, i)}. Correct the macro, or escape it by replacing the opening [ with &bs[;",
            lineNum=s.loc(i),
        )
        return _MacroError(end=i)
    macroDisplay = s.slice(start, i)
    if allowNodes and macroName in s.config.nodeMacros:
        return _MacroNodes(
            end=i,
            nodes=cloneParserNodes(s.config.nodeMacros[macroName]),
        )
    macroText = s.config.macros[macroName]
    streamContext = f"macro {macroDisplay} (line {s.loc(start)})"
    try:
        newStream = s.subStream(context=streamContext, chars=macroText)
    except RecursionError:
        m.die(
            f"Macro replacement for {macroDisplay} recursed more than {s.depth} levels deep; probably your text macros are accidentally recursive.",
            lineNum=s.loc(start),
        )
        return _MacroError(end=i)
    return _MacroStream(
        end=i,
        display=macroDisplay,
        text=macroText,
        streamContext=streamContext,
        stream=newStream,
        preExpanded=macroName == "TITLE" and "TITLE" in s.config.nodeMacros,
    )


def parseMacroToNodes(
    s: Stream,
    start: int,
    parseStream: t.Callable[[Stream, int], t.Iterable[ParserNode]],
) -> ResultT[ParserNode | list[ParserNode]]:
    """Parse a `[MACRO]` at `start` and expand its replacement text into `ParserNode`s."""
    match _resolveMacro(s, start, allowNodes=True):
        case None:
            return Err(start)
        case _MacroMissingOptional(end):
            return Ok([], end)
        case _MacroError(end):
            return Ok(RawText.fromStream(s, start, end), end)
        case _MacroNodes(end, nodes):
            return Ok(nodes, end)
        case _MacroStream(end=end, stream=stream):
            return Ok(list(parseStream(stream, 0)), end)


def parseMacroToAttrs(
    s: Stream,
    start: int,
    parseAttrList: t.Callable[[Stream, int], ResultT[dict[str, str]]],
) -> ResultT[dict[str, str]]:
    """Parse a `[MACRO]` at `start` and expand its replacement text into a dict of HTML attributes."""
    match _resolveMacro(s, start):
        case None:
            return Err(start)
        case _MacroMissingOptional(end) | _MacroError(end):
            return Ok({}, end)
        case _MacroStream(end=end, display=display, stream=stream):
            attrs, attrsEnd, _ = parseAttrList(stream, 0)
            wsEnd = attrsEnd
            subChars = stream.chars
            subLen = stream.length
            while wsEnd < subLen and subChars[wsEnd] in WHITESPACE_CHARS:
                wsEnd += 1
            if attrs is not None and wsEnd < subLen:
                m.die(
                    f"While parsing {display} (on {s.loc(start)}) as an attribute list, found non-attribute content: {stream.slice(attrsEnd, attrsEnd+10)}...",
                    lineNum=stream.loc(attrsEnd),
                )
            return Ok(attrs or {}, end)


def parseMacroToText(s: Stream, start: int) -> ResultT[str]:
    """Parse a `[MACRO]` at `start` and expand its replacement text recursively as a string."""
    match _resolveMacro(s, start):
        case None:
            return Err(start)
        case _MacroMissingOptional(end):
            return Ok("", end)
        case _MacroError(end):
            return Ok(s.slice(start, end), end)
        case _MacroStream(end=end, text=text, preExpanded=True):
            return Ok(text, end)
        case _MacroStream(end=end, text=text, streamContext=streamContext, stream=stream):
            macroText = replaceMacrosInText(text, stream, 0, streamContext)
            return Ok(macroText, end)


def replaceMacrosInText(text: str, s: Stream, start: int, context: str) -> str:
    """Iteratively expand `[MACRO]` references inside plain-text contexts (attributes, raw blocks, autolink data)."""
    if "[" not in text:
        return text
    # Wrap each substitution in sentinel chars (stripped at the end) so adjacent
    # expansions cannot accidentally fuse into a new `[MACRO]`, and temporarily protect
    # escaped/`[[...]]`/unmatched brackets with private-use sentinels so later loop
    # iterations skip them without leaking HTML entities into non-HTML contexts.
    macros = s.config.macros
    hasPreExpandedTitle = "TITLE" in s.config.nodeMacros
    msc = constants.macroStartChar
    mec = constants.macroEndChar
    meo = constants.macroEscapedOpenChar
    mecl = constants.macroEscapedCloseChar

    def doRep(match: t.Match) -> str:
        """Expand a single `MACRO_ATTRIBUTE_RE` match, preserving escaped or `[[...]]` brackets."""
        escaped = match[1] == "\\"
        biblio = match[1] == "["
        macroName = match[2]
        optional = match[3] == "?"
        body = match[2] + match[3]
        if escaped:
            return msc + meo + body + mecl + mec
        if biblio:
            return msc + meo + meo + body + mecl + mec
        if macroName in macros:
            val = macros[macroName]
            if hasPreExpandedTitle and macroName == "TITLE" and "[" in val:
                val = val.replace("[", meo).replace("]", mecl)
            return msc + val + mec
        if optional:
            return msc + mec
        m.die(
            f"Found unmatched text macro {match[0]} in {context}. Correct the macro, or escape it by replacing the opening [ with &bs[;.",
            lineNum=s.loc(start),
        )
        return msc + meo + body + mecl + mec

    text, count = MACRO_ATTRIBUTE_RE.subn(doRep, text)
    if count > 0:
        loops = 1
        while True:
            if loops > 10:
                m.die(
                    f"Macro replacement in {context} recursed more than 10 levels deep; probably your text macros are accidentally recursive.",
                    lineNum=s.loc(start),
                )
                break
            if "[" not in text:
                break
            newText = MACRO_ATTRIBUTE_RE.sub(doRep, text)
            if text == newText:
                break
            text = newText
            loops += 1
    return text.replace(msc, "").replace(mec, "").replace(meo, "[").replace(mecl, "]")


def _skipFencedCodeBlockInScan(chars: str, length: int, fence: str, afterFence: int) -> int:
    """Advance past a fenced code block starting with `fence` if closed; otherwise return `afterFence`."""
    lineEnd = chars.find("\n", afterFence)
    if lineEnd == -1:
        return afterFence
    if "`" in chars[afterFence:lineEnd]:
        return afterFence
    fenceChar = fence[0]
    scanPos = lineEnd + 1
    while scanPos < length:
        nextLineEnd = chars.find("\n", scanPos)
        if nextLineEnd == -1:
            nextLineEnd = length
        cPos = skipHws(chars, scanPos, nextLineEnd)
        if chars.startswith(fence, cPos):
            fEnd = cPos + len(fence)
            while fEnd < nextLineEnd and chars[fEnd] == fenceChar:
                fEnd += 1
            return fEnd
        scanPos = nextLineEnd + 1
    # Unclosed fence: resume after the opener so `parseBsMacroToEnd` still finds a later `</bs-macro>`.
    return afterFence


def _scanTagEndAndOpaqueAttr(chars: str, length: int, pos: int) -> tuple[int, bool, bool]:
    """Advance past a start tag's attribute list and closing `>`, returning `(afterGt, isSelfClosed, hasOpaqueAttr)`."""
    hasOpaqueAttr = False
    while pos < length:
        while pos < length and chars[pos] in " \t\n\r\f":
            pos += 1
        if pos >= length:
            return pos, False, hasOpaqueAttr
        ch = chars[pos]
        if ch == ">":
            return pos + 1, False, hasOpaqueAttr
        if ch == "/":
            if pos + 1 < length and chars[pos + 1] == ">":
                return pos + 2, True, hasOpaqueAttr
            pos += 1
            continue
        nameStart = pos
        while pos < length and chars[pos] not in " \t\n\r\f=/>":
            pos += 1
        if pos == nameStart:
            pos += 1
            continue
        if chars[nameStart:pos].lower() in ("bs-opaque", "data-opaque"):
            hasOpaqueAttr = True
        while pos < length and chars[pos] in " \t\n\r\f":
            pos += 1
        if pos < length and chars[pos] == "=":
            pos += 1
            while pos < length and chars[pos] in " \t\n\r\f":
                pos += 1
            if pos < length and chars[pos] in ('"', "'"):
                quote = chars[pos]
                qEnd = chars.find(quote, pos + 1)
                pos = length if qEnd == -1 else qEnd + 1
            else:
                while pos < length and chars[pos] not in " \t\n\r\f>":
                    pos += 1
    return pos, False, hasOpaqueAttr


def _skipOpaqueTagInScan(chars: str, length: int, start: int, tagName: str) -> int:
    """Advance past the matching `</tagName>` for an opaque element opened at `start`, or return `start` if unclosed."""
    if rawCloseRe := _BS_MACRO_RAW_CLOSE_RES.get(tagName):
        closeMatch = rawCloseRe.search(chars, start)
        return closeMatch.end() if closeMatch is not None else start
    scanRe = _BS_MACRO_OPAQUE_SCAN_RES.get(tagName)
    if scanRe is None:
        scanRe = re.compile(rf"<!--|<(/?)({re.escape(tagName)})[\t\n\x0c />]", re.I)
        _BS_MACRO_OPAQUE_SCAN_RES[tagName] = scanRe
    depth = 1
    pos = start
    while True:
        match = scanRe.search(chars, pos)
        if match is None:
            return start
        if match.group(0) == "<!--":
            endComment = chars.find("-->", match.end())
            if endComment == -1:
                return start
            pos = endComment + 3
        elif match.group(1):
            gt = chars.find(">", match.end(2))
            if gt == -1:
                return start
            depth -= 1
            pos = gt + 1
            if depth == 0:
                return pos
        else:
            afterGt, isSelfClosed, _ = _scanTagEndAndOpaqueAttr(chars, length, match.end(2))
            if not isSelfClosed:
                depth += 1
            pos = afterGt


def parseBsMacroToEnd(s: Stream, start: int, startTag: StartTag) -> ResultT[str]:
    """Read a `<bs-macro>` body from `start` through its matching `</bs-macro>`, skipping comments, opaque elements, and code fences."""
    chars = s.chars
    length = s.length
    opaqueTags = s.openEls.opaqueTags
    depth = 1
    pos = start
    while True:
        match = _BS_MACRO_SCAN_RE.search(chars, pos)
        if match is None:
            m.die("<bs-macro> element was never closed.", lineNum=startTag.loc)
            return Err(start)
        tok = match.group(0).lower()
        if tok == "<!--":
            endComment = chars.find("-->", match.end())
            if endComment == -1:
                m.die("<bs-macro> element was never closed.", lineNum=startTag.loc)
                return Err(start)
            pos = endComment + 3
        elif tok == "</bs-macro>":
            depth -= 1
            if depth == 0:
                return Ok(s.slice(start, match.start()), match.end())
            pos = match.end()
        elif (fence := match.group("fence")) is not None:
            pos = _skipFencedCodeBlockInScan(chars, length, fence, match.end())
        else:
            tagName = match.group("tag").lower()
            afterGt, isSelfClosed, hasOpaqueAttr = _scanTagEndAndOpaqueAttr(chars, length, match.end("tag"))
            if tagName == "bs-macro":
                if not isSelfClosed:
                    depth += 1
                pos = afterGt
            elif (
                (tagName in opaqueTags or hasOpaqueAttr) and not isSelfClosed and tagName not in elements.VOID_ELEMENTS
            ):
                pos = _skipOpaqueTagInScan(chars, length, afterGt, tagName)
            else:
                pos = afterGt
