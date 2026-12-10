"""Bounded front-of-document metadata block and fallback `<h1>` extraction."""

from __future__ import annotations

import dataclasses
import io
import re

from ... import messages as m
from ... import t
from .. import elements
from . import html, markdown, shortcuts
from .nodes import RawElement, StartTag
from .result import Err, Ok
from .stream import MetadataSpansT, ParseConfig, Stream

if t.TYPE_CHECKING:
    from .result import ResultT

_METADATA_SCAN_RE = re.compile(
    r"<!--|<(?P<tag>pre|xmp|script|style|h1)[\t\n\x0c />]|^[ \t]*(?:`{3,}|~{3,})",
    re.I | re.M,
)
_H1_LINE_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I)
_METADATA_PRE_END_RE = re.compile(r"</pre>(.*)")
_METADATA_XMP_END_RE = re.compile(r"</xmp>(.*)")


def isMetadataBlock(startTag: StartTag) -> bool:
    """Return True if `startTag` is a `<pre class=metadata>` or `<xmp class=metadata>` opener."""
    if startTag.tag not in ("pre", "xmp"):
        return False
    return "metadata" in startTag.getClasses()


def parseMetadataBlockToEnd(s: Stream, start: int, startTag: StartTag, i: int) -> ResultT[RawElement]:
    """Consume an unindented `<pre/xmp class=metadata>` block through its closing tag."""
    if start != s.currentLineStart(start) or s.col(start) != 1:
        # Metadata blocks must have their start/end tags
        # on the left margin, completely unindented.
        return Err(start)
    line, i, _ = s.skipToNextLine(i)
    if line.strip() != "":
        m.die("Significant text on the same line as the metadata start tag isn't allowed.", lineNum=s.loc(start))
    contents = line
    endPattern = _METADATA_PRE_END_RE if startTag.tag == "pre" else _METADATA_XMP_END_RE
    while True:
        if s.eof(i):
            m.die("Hit EOF while trying to parse a metadata block.", lineNum=s.loc(start))
            break
        line, i, _ = s.skipToNextLine(i)
        match = endPattern.match(line)
        if not match:
            contents += line
            continue
        # Hit the end tag
        # Back up one char so we're actually ending at the end
        # of the construct, rather than on the next line.
        if line.endswith("\n"):
            i -= 1
        if match.group(1).strip() != "":
            m.die("Significant text on the same line as the metadata end tag isn't allowed.", lineNum=s.loc(i))
        break

    el = RawElement.fromStream(s, start, i, startTag, contents)
    return Ok(el, i)


@dataclasses.dataclass
class ExtractedMetadata:
    """Metadata blocks and optional fallback `<h1>` title extracted from near the start of a document."""

    blocks: list[RawElement] = dataclasses.field(default_factory=list)
    spans: MetadataSpansT = dataclasses.field(default_factory=dict)
    h1Title: str | None = None
    h1Line: int | None = None


def extractMetadata(text: str, config: ParseConfig | None = None) -> ExtractedMetadata:
    """Scan near the start of `text` using the HTML/Markdown parser primitives to extract metadata blocks.

    Skips comments, `<script>`, `<style>`, non-metadata `<xmp>`, other `<pre>` datablocks, and fenced code
    blocks so embedded `<pre class=metadata>` examples are ignored. Only scans up to `config.metadataScanLimit`
    non-metadata characters from the start of the document; any metadata block further down is flagged during
    the main parse.
    """
    result = ExtractedMetadata()
    rawConfig = ParseConfig(rawHtml=True) if config is None else dataclasses.replace(config, rawHtml=True)
    s = Stream(text, config=rawConfig)
    chars = s.chars
    length = s.length
    limit = s.config.metadataScanLimit
    i = 0

    # Silence errors from non-metadata scanning (those will be reported during the main parse),
    # restoring the caller's message state only when parsing an extracted metadata block (which is skipped later).
    with m.newMessageState(io.StringIO(), dieOn="nothing", silent=True) as savedState:
        while i < length and i < limit:
            match = _METADATA_SCAN_RE.search(chars, i)
            if match is None or match.start() >= limit:
                break
            pos = match.start()
            tag = match.group("tag")

            if tag is None:
                if chars.startswith("<!--", pos):
                    comment, nextI, _ = html.parseComment(s, pos, reporter=m.getState())
                    i = nextI if comment is not None else match.end()
                else:
                    fenceStart = pos
                    while fenceStart < length and chars[fenceStart] in (" ", "\t"):
                        fenceStart += 1
                    fence, nextI, _ = markdown.parseFencedCodeBlock(s, fenceStart)
                    i = nextI if fence is not None else match.end()
                continue

            tagLower = tag.lower()
            if tagLower == "h1":
                if result.h1Title is None and s.precedingTextOnLine(pos).strip() == "":
                    lineEnd = chars.find("\n", pos)
                    if lineEnd == -1:
                        lineEnd = length
                    h1Match = _H1_LINE_RE.match(chars, pos, lineEnd)
                    if h1Match is not None:
                        result.h1Title = h1Match.group(1)
                        result.h1Line = s.line(pos)
                        i = h1Match.end()
                        continue
                i = match.end("tag")
                continue

            startTag, tagEnd, _ = html.parseStartTag(s, pos, reporter=m.getState())
            if not isinstance(startTag, StartTag):
                i = tagEnd if startTag is not None else match.end("tag")
                continue

            if tagLower in ("pre", "xmp") and isMetadataBlock(startTag) and pos == s.currentLineStart(pos):
                with m.usingMessageState(savedState):
                    el, nextI, _ = parseMetadataBlockToEnd(s, pos, startTag, tagEnd)
                if el is not None:
                    result.blocks.append(el)
                    result.spans[el.start] = el.end
                    # Scan limit counts non-metadata characters, so extend past extracted blocks.
                    limit += el.end - el.start
                    i = nextI
                    continue

            if tagLower in elements.RAW_ELEMENTS:
                _, i, _ = html.parseRawElementToEnd(s, tagEnd, tagLower, reporter=m.getState())
            elif tagLower == "pre" and shortcuts.isDatablock(startTag, s.loc(tagEnd)):
                _, nextI, _ = html.parseDatablockPreToEnd(s, tagEnd, reporter=m.getState())
                i = nextI if nextI > tagEnd else tagEnd
            else:
                i = tagEnd

    return result
