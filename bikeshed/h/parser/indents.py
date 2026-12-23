"""Line-scanning, indentation-counting, and mixed-indentation linting helpers for the unified parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ... import messages as m
from ... import t
from .. import elements
from .nodes import (
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SelfClosedTag,
    StartTag,
)
from .stream import Stream
from .tagstack import _AUTO_CLOSE_END_TAGS, _AUTO_CLOSE_START_TAGS

_MIXED_INDENT_TAB_AFTER_SPACE_RE = re.compile(r"\t* +\t")
_SPACES_CACHE: dict[int, str] = {i: " " * i for i in range(1, 9)}


class _IndentIssue(t.NamedTuple):
    lineNum: str | int
    message: str


def skipHws(chars: str, pos: int, end: int) -> int:
    """Advance `pos` past ASCII spaces and tabs up to `end`."""
    while pos < end and chars[pos] in (" ", "\t"):
        pos += 1
    return pos


def findLineEnd(s: Stream, pos: int) -> int:
    """Return the index of the next `\\n` at or after `pos` (or `s.length` at EOF)."""
    lineEnd = s.chars.find("\n", pos)
    return s.length if lineEnd == -1 else lineEnd


def nextLinePos(lineEnd: int, length: int) -> int:
    """Return the index immediately after a line ending at `lineEnd` (clamped to `length`)."""
    return lineEnd + 1 if lineEnd < length else length


def isMidLine(s: Stream, pos: int) -> bool:
    """Return True if `pos` is strictly inside a line (not at stream start, EOF, or right after `\\n`)."""
    return 0 < pos < s.length and s.chars[pos - 1] != "\n"


def lineLoc(s: Stream, lineNum: int) -> str | int:
    """Format `lineNum` with `s.context` when present so errors inside macros identify their source."""
    return f"{lineNum} of {s.context}" if s.context else lineNum


def formatIndentRequirement(s: Stream, numIndents: int) -> str:
    """Format `numIndents` as e.g. `'2 indents: 4 spaces'` using `s.config.indent` and `indentChar`."""
    tabs = f"{numIndents} tab{'' if numIndents == 1 else 's'}"
    totalSpaces = numIndents * s.config.indent
    spaces = f"{totalSpaces} space{'' if totalSpaces == 1 else 's'}"
    if s.config.indentChar == "\t":
        detail = tabs
    elif s.config.indentChar == " ":
        detail = spaces
    else:
        detail = f"{tabs} or {spaces}"
    return f"{numIndents} indent{'' if numIndents == 1 else 's'}: {detail}"


def _mixedPrefixCount(chars: str, start: int, end: int, indent: int) -> int:
    spaces = _SPACES_CACHE.get(indent) or (" " * indent)
    i = start
    prefixLen = 0
    while i < end:
        if chars[i] == "\t":
            i += 1
            prefixLen += 1
        elif chars.startswith(spaces, i):
            i += indent
            prefixLen += 1
        else:
            break
    return prefixLen


def scanLineIndent(chars: str, lineStart: int, lineEnd: int, indent: int) -> tuple[int, int]:
    """Scan leading ASCII spaces/tabs on `chars[lineStart:lineEnd]` once, returning `(cStart, indentCount)`."""
    if lineStart >= lineEnd:
        return lineStart, 0
    ch = chars[lineStart]
    if ch not in (" ", "\t"):
        return lineStart, 0
    p = lineStart + 1
    if ch == " ":
        while p < lineEnd and chars[p] == " ":
            p += 1
        if p == lineEnd or chars[p] != "\t":
            return p, (p - lineStart) // indent
        cStart = p + 1
        while cStart < lineEnd and chars[cStart] in (" ", "\t"):
            cStart += 1
        return cStart, _mixedPrefixCount(chars, lineStart, cStart, indent)
    while p < lineEnd and chars[p] == "\t":
        p += 1
    if p == lineEnd or chars[p] != " ":
        return p, p - lineStart
    q = p + 1
    while q < lineEnd and chars[q] == " ":
        q += 1
    if q == lineEnd or chars[q] != "\t":
        return q, (p - lineStart) + (q - p) // indent
    cStart = q + 1
    while cStart < lineEnd and chars[cStart] in (" ", "\t"):
        cStart += 1
    return cStart, _mixedPrefixCount(chars, lineStart, cStart, indent)


def consumeIndentAt(s: Stream, lineStart: int, indent: int, numIndents: int) -> int | None:
    """Advance `lineStart` past `numIndents` indentation levels, or return `None` if fewer are present."""
    if numIndents == 0:
        return lineStart
    i = lineStart
    chars = s.chars
    length = s.length
    spaces = _SPACES_CACHE.get(indent) or (" " * indent)
    for _ in range(numIndents):
        if i < length and chars[i] == "\t":
            i += 1
        elif chars.startswith(spaces, i):
            i += indent
        else:
            return None
    return i


def _popMatchingTop(openTags: list[tuple[str, bool]], closeTags: tuple[str, ...]) -> int:
    """Pop the top entry of `openTags` if its tag is in `closeTags`, returning 1 if it was opaque else 0."""
    if openTags and openTags[-1][0] in closeTags:
        return 1 if openTags.pop()[1] else 0
    return 0


def _autoCloseForStart(openTags: list[tuple[str, bool]], tag: str) -> int:
    """Apply HTML start-tag auto-closing to `openTags`, returning the number of opaque entries popped."""
    if not openTags or tag not in _AUTO_CLOSE_START_TAGS:
        return 0
    closedOpaque = 0
    if tag in elements.AUTO_CLOSE_P_START_ELEMENTS or tag in elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS:
        closedOpaque += _popMatchingTop(openTags, ("p",))
    if rules := elements.AUTO_CLOSE_START_RULES.get(tag):
        for closeTags, _ in rules:
            closedOpaque += _popMatchingTop(openTags, closeTags)
    return closedOpaque


def _autoCloseForEnd(openTags: list[tuple[str, bool]], tag: str) -> int:
    """Apply HTML end-tag auto-closing to `openTags`, returning the number of opaque entries popped."""
    if not openTags or tag not in _AUTO_CLOSE_END_TAGS:
        return 0
    closedOpaque = 0
    if tag in elements.AUTO_CLOSE_P_END_ELEMENTS:
        closedOpaque += _popMatchingTop(openTags, ("p",))
    if rules := elements.AUTO_CLOSE_END_RULES.get(tag):
        for closeTags, _ in rules:
            closedOpaque += _popMatchingTop(openTags, closeTags)
    return closedOpaque


@dataclass(slots=True)
class IndentChecker:
    """Records mixed-indentation lint issues during parsing for emission afterward."""

    indentChar: str
    opaqueTags: frozenset[str] = elements.DEFAULT_OPAQUE_ELEMENTS
    issues: list[_IndentIssue] = field(default_factory=list)
    _lastCheckedStream: Stream | None = None
    _lastCheckedStart: int = -1

    def __post_init__(self) -> None:
        if not self.opaqueTags:
            self.opaqueTags = elements.DEFAULT_OPAQUE_ELEMENTS
        elif self.opaqueTags is not elements.DEFAULT_OPAQUE_ELEMENTS:
            self.opaqueTags = elements.DEFAULT_OPAQUE_ELEMENTS | self.opaqueTags

    def _recordIssues(self, lineNum: str | int, *, wrongChar: bool, tabAfterSpace: bool) -> None:
        if wrongChar:
            if self.indentChar == " ":
                self.issues.append(_IndentIssue(lineNum, "Line starts with tabs, but document is space-indented"))
            else:
                self.issues.append(_IndentIssue(lineNum, "Line starts with spaces, but document is tab-indented"))
        if tabAfterSpace:
            self.issues.append(_IndentIssue(lineNum, "Line's indent contains tabs after spaces."))

    def _checkPart(self, part: str, lineNum: str | int) -> None:
        """Record any wrong-indent-character or tab-after-space lint issues on a line slice."""
        badIndentChar = " " if self.indentChar == "\t" else "\t"
        wrongChar = part[0] == badIndentChar
        tabAfterSpace = _MIXED_INDENT_TAB_AFTER_SPACE_RE.match(part) is not None
        if wrongChar or tabAfterSpace:
            self._recordIssues(lineNum, wrongChar=wrongChar, tabAfterSpace=tabAfterSpace)

    def checkLine(self, s: Stream, lineStart: int) -> None:
        """Check indentation on the physical line at `lineStart`, skipping lines already checked."""
        length = s.length
        if lineStart >= length:
            return
        # Skip mid-line substreams (e.g. inline `<bs-macro>` fallback starting past column 0).
        if lineStart == 0 and s.colOffset(0) > 0:
            return
        # Deduplicate lines inspected by both parseParagraph() and parseBlocks() (e.g. after a break).
        if s is self._lastCheckedStream and lineStart <= self._lastCheckedStart:
            return
        self._lastCheckedStream = s
        self._lastCheckedStart = lineStart
        chars = s.chars
        ch = chars[lineStart]
        if ch not in (" ", "\t"):
            return
        badIndentChar = " " if self.indentChar == "\t" else "\t"
        wrongChar = ch == badIndentChar
        p = lineStart + 1
        if ch == " ":
            while p < length and chars[p] == " ":
                p += 1
            tabAfterSpace = p < length and chars[p] == "\t"
        else:
            while p < length and chars[p] == "\t":
                p += 1
            if p < length and chars[p] == " ":
                p += 1
                while p < length and chars[p] == " ":
                    p += 1
                tabAfterSpace = p < length and chars[p] == "\t"
            else:
                tabAfterSpace = False
        if wrongChar or tabAfterSpace:
            self._recordIssues(lineLoc(s, s.line(lineStart)), wrongChar=wrongChar, tabAfterSpace=tabAfterSpace)

    def _isOpaqueStart(self, node: StartTag) -> bool:
        """Return True if `node` opens an opaque element (matching `Spec.isOpaqueElement()`)."""
        return node.tag in self.opaqueTags or node.hasAttr("bs-opaque")

    def checkNodes(self, nodes: t.Sequence[ParserNode], *, atLineStart: bool = True) -> None:
        """Walk parsed `nodes` and check indentation on non-opaque lines (used for macros and non-block mode)."""
        openTags: list[tuple[str, bool]] = []
        opaqueDepth = 0
        for node in nodes:
            if isinstance(node, RawText):
                if opaqueDepth > 0:
                    atLineStart = False
                    continue
                parts = node.text.split("\n")
                for j, part in enumerate(parts):
                    if atLineStart and part:
                        partLineNo = node.line + j
                        lineNum: str | int = f"{partLineNo} of {node.context}" if node.context else partLineNo
                        self._checkPart(part, lineNum)
                    if j < len(parts) - 1:
                        atLineStart = True
                    # A zero-text RawText from a stripped source span (e.g. metadata) still moves past column 0.
                    elif part or (j == 0 and node.start != node.end):
                        atLineStart = False
            elif isinstance(node, StartTag):
                opaqueDepth -= _autoCloseForStart(openTags, node.tag)
                isOp = self._isOpaqueStart(node)
                openTags.append((node.tag, isOp))
                if isOp:
                    opaqueDepth += 1
                atLineStart = False
            elif isinstance(node, EndTag):
                tag = node.tag
                opaqueDepth -= _autoCloseForEnd(openTags, tag)
                for idx in range(len(openTags) - 1, -1, -1):
                    if openTags[idx][0] == tag:
                        for _, wasOpaque in openTags[idx:]:
                            if wasOpaque:
                                opaqueDepth -= 1
                        del openTags[idx:]
                        break
                atLineStart = False
            elif isinstance(node, (SelfClosedTag, RawElement, SafeElement)):
                opaqueDepth -= _autoCloseForStart(openTags, node.tag)
                atLineStart = False
            else:
                atLineStart = False

    def checkMacroNodes(self, nodes: t.Sequence[ParserNode], atLineStart: bool) -> None:
        """Callback to lint indentation inside macro-expanded nodes."""
        self.checkNodes(nodes, atLineStart=atLineStart)

    def emit(self) -> None:
        """Emit all recorded indentation lint messages."""
        for lineNum, msg in self.issues:
            m.lint(msg, lineNum=lineNum)
