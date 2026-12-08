"""Markdown blockquote (`>`) collection, lazy-continuation detection, and recursive block parsing."""

from __future__ import annotations

from ... import messages as m
from ... import t
from . import html, markdown
from .indents import (
    IndentChecker,
    findLineEnd,
    lineLoc,
    nextLinePos,
    scanLineIndent,
    skipHws,
)
from .lists import ListStop, shouldStopForList
from .nodes import EndTag, ParserNode, RawText, makeStartTag
from .stream import Stream

if t.TYPE_CHECKING:
    import re

    from .stream import ParseConfig

    class RawBlockMatcherFn(t.Protocol):
        """Callable matching `blocks.matchRawBlockStart(s, cStart, lineEnd, config)`."""

        def __call__(
            self,
            s: Stream,
            cStart: int,
            lineEnd: int,
            config: ParseConfig,
        ) -> tuple[str | None, re.Match[str] | None]:
            """Classify a raw-text Markdown block opener at `cStart`."""

    class BlockHtmlCheckFn(t.Protocol):
        """Callable matching `blocks.isBlockHtmlStart(s, cStart, lineEnd, blockElements)`."""

        def __call__(self, s: Stream, cStart: int, lineEnd: int, blockElements: set[str]) -> bool:
            """Return True if `cStart` begins with a block-level HTML tag."""

    class BlockquoteRecurseFn(t.Protocol):
        """Callback invoking `blocks.parseBlocks()` on a blockquote's stripped child `Stream`."""

        def __call__(self, subStream: Stream, *, minTagDepth: int) -> list[ParserNode]:
            """Parse nested block content inside a blockquote."""


# Shared immutable singleton — never mutate in place.
_NEWLINE_NODE = RawText(text="\n")


class _FenceMatch(t.NamedTuple):
    gtDepth: int
    fence: str
    isOpener: bool
    isCloser: bool


class _OpenFence(t.NamedTuple):
    gtDepth: int
    fenceChar: str
    fenceLen: int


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
    *,
    matchRawBlock: RawBlockMatcherFn,
    isBlockHtml: BlockHtmlCheckFn,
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
    if markdown.isFencedCodeStart(s, pos, lineEnd):
        return False
    if isBlockHtml(s, pos, lineEnd, blockElements):
        return False
    rawKind, rawMatch = matchRawBlock(s, pos, lineEnd, s.config)
    if rawKind is None:
        return True
    if rawKind in ("bulleted", "numbered", "dt", "dd"):
        assert rawMatch is not None
        return bqLineAllowsLazyContinuation(
            s,
            rawMatch.end(),
            lineEnd,
            blockElements,
            matchRawBlock=matchRawBlock,
            isBlockHtml=isBlockHtml,
        )
    return False


def _isLazyContinuationLine(
    s: Stream,
    cStart: int,
    lineEnd: int,
    blockElements: set[str],
    *,
    matchRawBlock: RawBlockMatcherFn,
    isBlockHtml: BlockHtmlCheckFn,
) -> bool:
    """Return True if a non-`>` line at `cStart` is a plain text line eligible to lazily continue a blockquote."""
    rawKind, _ = matchRawBlock(s, cStart, lineEnd, s.config)
    return (
        rawKind is None
        and not markdown.isFencedCodeStart(s, cStart, lineEnd)
        and not isBlockHtml(s, cStart, lineEnd, blockElements)
    )


def parseBlockquote(
    s: Stream,
    lineStart: int,
    cStart: int,
    lineEnd: int,
    *,
    bqAbsIndent: int,
    blockElements: set[str],
    indentChecker: IndentChecker | None,
    stopAt: ListStop | None,
    matchRawBlock: RawBlockMatcherFn,
    isBlockHtml: BlockHtmlCheckFn,
    parseSubBlocks: BlockquoteRecurseFn,
    warnUnset: bool = False,
) -> tuple[list[ParserNode], int]:
    """Collect consecutive `>`-prefixed (and lazy-continuation) lines and parse them recursively in a child Stream."""
    chars = s.chars
    length = s.length
    indent = s.config.indent
    lineNum = s.line(lineStart)
    s.openEls.autoCloseStartAt(s, "blockquote", lineStart)
    s.openEls.verifyDirectParent("blockquote", lineLoc(s, lineNum))

    if warnUnset:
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
        allows = bqLineAllowsLazyContinuation(
            s,
            contentStart,
            contentEnd,
            blockElements,
            matchRawBlock=matchRawBlock,
            isBlockHtml=isBlockHtml,
        )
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
                        elif canLazyContinue and _isLazyContinuationLine(
                            s,
                            pCStart,
                            pEnd,
                            blockElements,
                            matchRawBlock=matchRawBlock,
                            isBlockHtml=isBlockHtml,
                        ):
                            continues = True
            if not continues:
                break
            curCommentI = curLineStart
            while curCommentI < peekI:
                if indentChecker is not None:
                    indentChecker.checkLine(s, curCommentI)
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
            if indentChecker is not None:
                indentChecker.checkLine(s, curLineStart)
            consumeQuotedLine(curLineStart, curCStart, curLineEnd)
            i = nextLinePos(curLineEnd, length)
            continue

        # Potential lazy continuation line: only allowed after an open paragraph
        # (CommonMark §5.1) and only if it's a plain text line.
        if not canLazyContinue or not _isLazyContinuationLine(
            s,
            curCStart,
            curLineEnd,
            blockElements,
            matchRawBlock=matchRawBlock,
            isBlockHtml=isBlockHtml,
        ):
            break

        if indentChecker is not None:
            indentChecker.checkLine(s, curLineStart)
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
    innerNodes = parseSubBlocks(subStream, minTagDepth=len(s.openEls.tags))
    s.openEls.popBlockParent()
    return [
        makeStartTag("blockquote", lineNum),
        *innerNodes,
        EndTag(tag="blockquote"),
        _NEWLINE_NODE,
    ], i
