"""Top-level syntax dispatch, stream entrypoints, and open-element cleanup."""

from __future__ import annotations

from ... import messages as m
from ... import t
from .. import elements
from . import autolinks, css, html, inline, macros, markdown, metadata, shortcuts
from .inline import (
    ACTUAL_NODE_START_SET,
    EMPH_NODE_START_SET,
    EMPH_POSSIBLE_NODE_START_RE,
    POSSIBLE_NODE_START_RE,
    PROD_NODE_START_SET,
    PROD_POSSIBLE_NODE_START_RE,
    RAW_HTML_START_RE,
    SPECIAL_START_TAGS,
)
from .nodes import (
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
)
from .result import Err, Ok, isOk
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import OkT, ResultT
    from .stream import MacroNodesCallback


def parseInlineNodes(
    s: Stream,
    start: int,
    *,
    stopAtNewline: bool = False,
    minIndent: int = 0,
    onMacroNodes: MacroNodesCallback | None = None,
    stopAtTagDepth: int | None = None,
) -> tuple[list[ParserNode], int]:
    """Parse HTML/inline Bikeshed nodes from `s` starting at `start` using `parseNode()` dispatch."""
    return inline.parseInlineNodes(
        s,
        start,
        parseNode,
        stopAtNewline=stopAtNewline,
        minIndent=minIndent,
        onMacroNodes=onMacroNodes,
        stopAtTagDepth=stopAtTagDepth,
    )


def nodesFromStream(s: Stream, start: int) -> t.Generator[ParserNode, None, None]:
    """Consume `s` from `start` to EOF, yielding curlified and coalesced `ParserNode`s."""
    nodes, _ = inline.parseInlineNodes(s, start, parseNode)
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
        match = RAW_HTML_START_RE.search(s.chars, start + 1)
        i = match.start() if match else s.length
        node = RawText.fromStream(s, start, i)
        return Ok(node, i)
    inOpaque = s.inOpaqueElement()
    inProd = s.config.css and s.inProdElement()
    inEmph = s.config.markdownInline and not inOpaque and not inProd
    startSet = PROD_NODE_START_SET if inProd else (EMPH_NODE_START_SET if inEmph else ACTUAL_NODE_START_SET)
    if s.chars[start] in startSet:
        res = parseNode(s, start, parseFast=True, inOpaque=inOpaque, inProd=inProd)
        if isOk(res):
            if not experimental:
                s.observeResult(res)
            return res
    possRe = (
        PROD_POSSIBLE_NODE_START_RE if inProd else (EMPH_POSSIBLE_NODE_START_RE if inEmph else POSSIBLE_NODE_START_RE)
    )
    match = possRe.search(s.chars, start + 1)
    i = match.start() if match else s.length
    node = RawText.fromStream(s, start, i)
    return Ok(node, i)


def _parseCharRefNode(s: Stream, start: int) -> OkT[RawText | SafeText]:
    """Parse a character reference at `start`, returning a normalized `RawText` or fallback `SafeText`."""
    ch, i, _ = html.parseCharRef(s, start, context=html.CharRefContext.NonAttr, reporter=m.getState())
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
      (`PROD_NODE_START_SET`, `EMPH_NODE_START_SET`, or `ACTUAL_NODE_START_SET`), and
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
        startSet = PROD_NODE_START_SET if inProd else (EMPH_NODE_START_SET if inEmph else ACTUAL_NODE_START_SET)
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
                if s.openEls.inTagContext("a"):
                    m.die(
                        "Parsed a CSS production autolink (<<foo>>) inside of an <a> or another autolink. Either close the <a> properly, or escape the autolink.",
                        lineNum=s.loc(start),
                    )
                    return Ok(SafeText.fromStream(s, start, start + 2), start + 2)
                prodRes = css.parseCSSProduction(s, start, reporter=m.getState())
                if isOk(prodRes):
                    return prodRes
        elif nextCh == "{" and cfg.markup and not inOpaque:
            if cfg.idl and start + 2 < length and chars[start + 2] == "{":
                # Catch things like `{{Promise}}<{{Foo}}>` from being parsed as element links
                return Ok(SafeText.fromStream(s, start, start + 1), start + 1)
            inA = s.openEls.inTagContext("a")
            elementRes = autolinks.parseAutolinkElement(s, start, generateResults)
            if isOk(elementRes):
                if inA:
                    _dieAutolinkInA("a markup autolink (<{...}>)", s, start)
                return elementRes
        return Ok(SafeText.fromStream(s, start, start + 1), start + 1)

    if first1 == "&":
        if inProd and not s.openEls.inTagContext("a"):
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
                maybeRes = css.parseCSSMaybe(
                    s,
                    start,
                    generateResults,
                    generateExperimentalNodes,
                    reporter=m.getState(),
                )
                if isOk(maybeRes):
                    return maybeRes
                return Err(start)
            inA = s.openEls.inTagContext("a")
            propdescRes = css.parseCSSPropdesc(s, start, reporter=m.getState())
            if isOk(propdescRes):
                if inA:
                    _dieAutolinkInA("a CSS property autolink ('foo')", s, start)
                return propdescRes
        if inProd and not s.openEls.inTagContext("a"):
            litRes = css.parseCSSProductionLiteral(s, start)
            if isOk(litRes):
                return litRes
        return Err(start)

    if first1 == "[":
        if not inOpaque:
            nextCh = chars[start + 1] if start + 1 < length else ""
            if nextCh == "=" and cfg.dfn:
                inA = s.openEls.inTagContext("a")
                dfnRes = autolinks.parseAutolinkDfn(s, start, generateResults)
                if isOk(dfnRes):
                    if inA:
                        _dieAutolinkInA("a dfn autolink ([=...=])", s, start)
                    return dfnRes
            elif nextCh == "$" and cfg.dfn:
                inA = s.openEls.inTagContext("a")
                abstractRes = autolinks.parseAutolinkAbstract(s, start, generateResults)
                if isOk(abstractRes):
                    if inA:
                        _dieAutolinkInA("an abstract-op autolink ([$...$])", s, start)
                    return abstractRes
            elif nextCh == ":" and cfg.header:
                inA = s.openEls.inTagContext("a")
                headerRes = autolinks.parseAutolinkHeader(s, start, generateResults)
                if isOk(headerRes):
                    if inA:
                        _dieAutolinkInA("an http-header autolink ([:...:])", s, start)
                    return headerRes
            elif nextCh == "[" and cfg.biblio:
                if not (s.openEls.inTagContext("a") or s.openEls.inTagContext("dfn")):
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
        if not s.inNoMacrosElement() and (start == 0 or chars[start - 1] != "[") and macros.isMacroStart(s, start + 1):
            macroRes = macros.parseMacroToNodes(s, start, nodesFromStream)
            if isOk(macroRes):
                return macroRes
        return Err(start)

    if first1 == "{":
        if inProd and not s.openEls.inTagContext("a"):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if not inOpaque:
            nextCh = chars[start + 1] if start + 1 < length else ""
            if nextCh == "{" and cfg.idl:
                inA = s.openEls.inTagContext("a")
                idlRes = autolinks.parseAutolinkIdl(s, start, generateResults)
                if isOk(idlRes):
                    if inA:
                        _dieAutolinkInA("an IDL autolink ({{...}})", s, start)
                    return idlRes
            elif nextCh == "^" and cfg.cddl:
                inA = s.openEls.inTagContext("a")
                cddlRes = autolinks.parseAutolinkCddl(s, start, generateResults)
                if isOk(cddlRes):
                    if inA:
                        _dieAutolinkInA("a CDDL autolink ({^...^})", s, start)
                    return cddlRes
        return Err(start)

    if first1 == "|":
        if inProd and not s.openEls.inTagContext("a"):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if cfg.algorithm and not inOpaque:
            varRes = autolinks.parseShorthandVariable(s, start)
            if isOk(varRes):
                return varRes
        return Err(start)

    if first1 == "*":
        if inProd and not s.openEls.inTagContext("a"):
            grammarRes = css.parseCSSProductionGrammar(s, start)
            if isOk(grammarRes):
                return grammarRes
        if cfg.markdownInline and not inOpaque:
            return markdown.parseEmphasisRun(s, start)
        return Err(start)

    if first1 == "`":
        if cfg.markdownInline and not inOpaque:
            els, i, _ = markdown.parseCodeSpan(s, start)
            if els is not None:
                return Ok(els, i)
        return Err(start)

    if first1 == "-":
        if (
            not inOpaque
            and not (cfg.inNoTypography or s.openEls.inNoTypographyElement())
            and chars[start : start + 3] == "--\n"
            and (start == 0 or chars[start - 1] != "-")
        ):
            i = start + 3
            while i < length and chars[i].isspace():
                i += 1
            if i < length:
                replacement = "—" if start == 0 or chars[start - 1].isspace() else " —"
                return Ok(RawText.fromStream(s, start, start + 2, replacement), start + 2)
        return Err(start)

    if first1 == "\\":
        next1 = chars[start + 1 : start + 2]
        next2 = chars[start + 1 : start + 3]
        if cfg.css and next2 == "<<":
            return Ok(SafeText.fromStream(s, start, start + 3, "<<"), start + 3)
        if not inOpaque:
            if cfg.css and next1 == "'":
                return Ok(RawText.fromStream(s, start, start + 2, "'"), start + 2)
            if cfg.dfn and next2 in ("[=", "[$"):
                return Ok(RawText.fromStream(s, start, start + 3, "[" + chars[start + 2]), start + 3)
            if cfg.header and next2 == "[:":
                return Ok(RawText.fromStream(s, start, start + 3, "[:"), start + 3)
            if cfg.idl and next2 == "{{":
                return Ok(RawText.fromStream(s, start, start + 3, "{{"), start + 3)
            if cfg.cddl and next2 == "{^":
                return Ok(RawText.fromStream(s, start, start + 3, "{^"), start + 3)
            if cfg.markup and next2 == "<{":
                return Ok(SafeText.fromStream(s, start, start + 3, "<{"), start + 3)
            if cfg.algorithm and next1 == "|":
                return Ok(RawText.fromStream(s, start, start + 2, "|"), start + 2)
            if cfg.biblio and next2 == "[[":
                return Ok(RawText.fromStream(s, start, start + 3, "[["), start + 3)
            if cfg.markdownInline:
                if next1 == "`":
                    return Ok(RawText.fromStream(s, start, start + 2, "`"), start + 2)
                if next1 == "[":
                    return Ok(RawText.fromStream(s, start, start + 2, "["), start + 2)
                if next1 == "*":
                    return Ok(RawText.fromStream(s, start, start + 2, "*"), start + 2)
        if not s.inNoMacrosElement() and next1 == "[" and macros.isMacroStart(s, start + 2):
            # an escaped macro, so handle it here
            return Ok(RawText.fromStream(s, start, start + 2, "["), start + 2)
        if cfg.markdownEscapes and not inOpaque and markdown.isMarkdownEscape(s, start):
            return Ok(RawText.fromStream(s, start, start + 2, f"&#{ord(chars[start + 1])};"), start + 2)
        return Err(start)

    if inProd and not s.openEls.inTagContext("a") and first1 in css.PROD_GRAMMAR_START_SET:
        grammarRes = css.parseCSSProductionGrammar(s, start)
        if isOk(grammarRes):
            return grammarRes

    return Err(start)


def _tryMarkdownAutolink(s: Stream, start: int) -> ResultT[list[ParserNode]]:
    cfg = s.config
    if cfg.markdownInline and not cfg.rawHtml and not s.inOpaqueElement():
        return markdown.parseMarkdownAutolink(s, start)
    return Err(start)


def _parseSvgCdata(s: Stream, start: int) -> ResultT[SafeText]:
    """Parse CDATA as literal text inside SVG, respecting HTML integration points."""
    for depth, entry in enumerate(reversed(s.openEls.tags)):
        tag = entry.startTag.tag
        if tag == "svg":
            break
        if depth and tag in ("foreignobject", "desc", "title"):
            return Err(start)
    else:
        return Err(start)
    dataStart = start + len("<![CDATA[")
    dataEnd = s.chars.find("]]>", dataStart)
    if dataEnd == -1:
        m.die("Hit EOF in the middle of a CDATA section.", lineNum=s.loc(start))
        return Ok(SafeText.fromStream(s, start, s.length, s.chars[dataStart:]), s.length)
    end = dataEnd + 3
    return Ok(SafeText.fromStream(s, start, end, s.chars[dataStart:dataEnd]), end)


def parseAngleStart(s: Stream, start: int) -> ResultT[ParserNode | list[ParserNode]]:
    """Dispatch constructs starting with `<`: doctypes, comments, tags, raw elements, metadata blocks, repo links, and Markdown autolinks."""
    if s.metadataSpans and (metaEnd := s.metadataSpans.get(start)) is not None:
        return Ok(RawText.fromStream(s, start, metaEnd, ""), metaEnd)
    i = start + 1
    nextCh = s.chars[i] if i < s.length else ""
    if nextCh == "!":
        if s.chars.startswith("<![CDATA[", start):
            cdataRes = _parseSvgCdata(s, start)
            if isOk(cdataRes):
                return cdataRes
        if not s.chars.startswith("--", i + 1):
            autolinkRes = _tryMarkdownAutolink(s, start)
            if isOk(autolinkRes):
                return autolinkRes
        dtRes = html.parseDoctype(s, start, reporter=m.getState())
        if isOk(dtRes):
            return dtRes
        commentRes = html.parseComment(s, start, reporter=m.getState())
        if isOk(commentRes):
            return commentRes
        return Err(start)

    if nextCh == "?":
        autolinkRes = _tryMarkdownAutolink(s, start)
        if isOk(autolinkRes):
            return autolinkRes
        # XML PI, definitely invalid.
        m.die("XML Processing Instructions are invalid in HTML.", lineNum=s.loc(start))
        return Err(start)

    if nextCh == "/":
        autolinkRes = _tryMarkdownAutolink(s, start)
        if isOk(autolinkRes):
            return autolinkRes
        endTag, i, _ = html.parseEndTag(s, start, reporter=m.getState())
        if endTag is not None:
            if not s.config.rawHtml and endTag.tag == "l":
                # Should have been caught by parseLToEnd().
                # Since it wasn't, that means there was a parse error.
                endTag.tag = "span"
            return Ok(endTag, i)
        return Err(start)

    startTag, i, _ = html.parseStartTag(
        s,
        start,
        parseRepoLink=autolinks.parseRepositoryLink,
        parseAutolink=markdown.parseMarkdownAutolink,
        reporter=m.getState(),
    )
    if startTag is not None:
        if isinstance(startTag, (SelfClosedTag, list)):
            return Ok(startTag, i)
        tag = startTag.tag
        if s.config.rawHtml:
            if tag in elements.RAW_ELEMENTS:
                text, i, _ = html.parseRawElementToEnd(s, i, tag, reporter=m.getState())
                return Ok(RawElement.fromStream(s, start, i, startTag, text), i)
            return Ok(startTag, i)
        if tag not in SPECIAL_START_TAGS:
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
        if tag == "bs-macro" and not s.inOpaqueElement() and not s.inNoMacrosElement():
            return parseBsMacro(s, startTag, i)
        el: ParserNode | None
        if tag == "title" and not s.openEls.inTagContext("svg"):
            # Stash the HTML `<title>` text in an attribute so later pipeline stages can inspect it cleanly.
            titleNoMacros = (
                True
                if startTag.hasAttr("bs-no-macros")
                else False if startTag.hasAttr("bs-macros") else s.inNoMacrosElement()
            )
            text, endI, _ = html.parseTitleToEnd(s, i, reporter=m.getState(), noMacros=titleNoMacros)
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
            and metadata.isMetadataBlock(startTag)
            and not s.inOpaqueElement()
            and start == s.currentLineStart(start)
            and s.col(start) == 1
        ):
            el, endI, _ = metadata.parseMetadataBlockToEnd(s, start, startTag, i)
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
            if blockType := shortcuts.isDatablock(startTag, s.loc(i)):
                text, i, _ = html.parseDatablockPreToEnd(s, i, reporter=m.getState())
                if text is None:
                    return Err(start)
                if startTag.hasAttr("bs-macros") and not startTag.hasAttr("bs-no-macros"):
                    text = macros.replaceMacrosInText(text, s, start, context="<pre> contents")
                startTag.setAttr("bs-datablock-type", blockType)
                el = SafeElement.fromStream(s, start, i, startTag, text)
                return Ok(el, i)
            else:
                return Ok(startTag, i)
        elif tag in ("script", "style"):
            text, i, _ = html.parseRawElementToEnd(s, i, tag, reporter=m.getState())
            if startTag.hasAttr("bs-macros") and not startTag.hasAttr("bs-no-macros"):
                text = macros.replaceMacrosInText(
                    text,
                    s,
                    start,
                    context=f"<{tag}> contents",
                )
            blockType = shortcuts.isDatablock(startTag, s.loc(start))
            if (
                tag == "script"
                and not s.config.rawHtml
                and (scriptType := startTag.getAttr("type")) is not None
                and (scriptTypeLower := scriptType.lower()) in ("idl", "cddl")
            ):
                if blockType is not None:
                    m.die(
                        f"Found both type='{scriptType}' and datablock class '{blockType}' on <script>; please use only one.",
                        lineNum=s.loc(start),
                    )
                    el = RawElement.fromStream(s, start, i, startTag, text)
                    return Ok(el, i)
                # Rewrite `<script type=idl|cddl>` to `<pre class="idl|cddl">` (like `<xmp>`),
                # so it receives `<pre>` dedenting, line-number adjustment, and HTML-escaped output.
                startTag.setTag("pre")
                startTag.popAttr("type")
                startTag.addClass(scriptTypeLower)
                el = SafeElement.fromStream(s, start, i, startTag, text)
                return Ok(el, i)
            if blockType is not None:
                startTag.setAttr("bs-datablock-type", blockType)
            el = RawElement.fromStream(s, start, i, startTag, text)
            return Ok(el, i)
        elif tag == "xmp":
            # Rewrite deprecated `<xmp>` to `<pre bs-was-xmp>` with HTML-escaped body.
            startTag.setTag("pre")
            startTag.setAttr("bs-was-xmp", "")
            bodyStart = i
            text, i, _ = html.parseRawElementToEnd(s, i, "xmp", reporter=m.getState())
            hasMacros = startTag.hasAttr("bs-macros") and not startTag.hasAttr("bs-no-macros")
            if hasMacros:
                text = macros.replaceMacrosInText(text, s, start, context="<xmp> contents")
            if blockType := shortcuts.isDatablock(startTag, s.loc(i)):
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

    # Letter-starting Markdown autolinks are handled inside parseStartTag();
    # this catches email autolinks starting with digits or punctuation (e.g. `<123@example.com>`).
    if nextCh and nextCh != "<" and not ("a" <= nextCh <= "z" or "A" <= nextCh <= "Z"):
        autolinkRes = _tryMarkdownAutolink(s, start)
        if isOk(autolinkRes):
            return autolinkRes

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
        nodes, i, _ = css.parseCSSMaybe(s, start, generateResults, generateExperimentalNodes, reporter=m.getState())
    elif first1 == "'":
        nodes, i, _ = css.parseCSSPropdesc(s, start, reporter=m.getState())
    elif first2 == "<<":
        nodes, i, _ = css.parseCSSProduction(s, start, reporter=m.getState())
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
    endTag, i, _ = html.parseEndTag(s, i, reporter=m.getState())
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
    fallbackText, endI, _ = macros.parseBsMacroToEnd(s, bodyStart, startTag)
    if fallbackText is None:
        return Ok([], s.length)
    match macros.resolveBsMacro(s, startTag, fallbackText, bodyStart):
        case None:
            return Ok([], endI)
        case macros.BsMacroNodes(nodes):
            return Ok(nodes, endI)
        case macros.BsMacroStream(stream):
            if s.config.markdownBlock and s.blockParser is not None:
                return Ok(s.blockParser(stream), endI)
            return Ok(list(nodesFromStream(stream, 0)), endI)
