"""Bikeshed inline autolink and variable shorthands (dfn, abstract-op, HTTP header, IDL, CDDL, markup, biblio/section, repo issue, and `|var|`)."""

from __future__ import annotations

import dataclasses
import re

from ... import config, t
from ... import messages as m
from .html import parseTagName
from .macros import replaceMacrosInText
from .nodes import EndTag, ParserNode, RawText, SafeText, StartTag, escapeAttr
from .preds import isDigit
from .result import Err, Ok, isErr
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import OkT, ResultT
    from .stream import ResultGeneratorFn

# Characters used by the [...]-type autolinks, inside of the bracket.
BRACKET_AUTOLINK_CHARS = "=$:[]^"

AUTOLINK_DFN_RE = re.compile(r".*?(?=\||=])", flags=re.DOTALL)
AUTOLINK_ABSTRACT_RE = re.compile(r".*?(?=\||\$])", flags=re.DOTALL)
AUTOLINK_HEADER_RE = re.compile(r":?.*?(?=\||:])", flags=re.DOTALL)
AUTOLINK_IDL_RE = re.compile(r".*?(?=\||}})", flags=re.DOTALL)
AUTOLINK_CDDL_RE = re.compile(r".*?(?=\||\^})", flags=re.DOTALL)
AUTOLINK_ELEMENT_RE = re.compile(r".*?(?=\||}>)", flags=re.DOTALL)
SHORTHAND_VARIABLE_RE = re.compile(r"\|(\w(?:[\w\s-]*\w)?)\|")

_LINK_HTML_ESCAPE_RE = re.compile(r"&[\w\d#]+;")
_LINK_WS_RE = re.compile(r"\s+")

AUTOLINK_BIBLIO_RE = re.compile(r"(!?)([\w.+-]+)((?:\s+\w+)*)(?=\||\]\])")
AUTOLINK_SECTION_RE = re.compile(
    r"""
    ([\w.+-]+)?                           # optional spec name
    (?:
        ((?:\/[\w.+-]*)?(?:\#[\w.+-]+)) | # /page#heading
        (\/[\w.+-]+)                      # /page only
    )
    (?=\||\]\])
    """,
    re.X,
)


@dataclasses.dataclass(slots=True)
class LinkData:
    """Parsed metadata (`lt`, optional `for`, optional `type`) from the target section of an autolink shorthand."""

    lt: str
    lfor: str | None = None
    ltype: str | None = None


_SIMPLE_LINK_INFO_RES = frozenset(
    (
        AUTOLINK_DFN_RE,
        AUTOLINK_ABSTRACT_RE,
        AUTOLINK_IDL_RE,
        AUTOLINK_CDDL_RE,
        AUTOLINK_ELEMENT_RE,
    ),
)


def _foldLinkWs(text: str) -> str:
    """Strip outer whitespace and collapse internal whitespace runs to single spaces."""
    if not text:
        return text
    if text[0].isspace() or text[-1].isspace():
        text = text.strip()
    if (
        "\n" in text
        or "\t" in text
        or "  " in text
        or not text.isascii()
        or "\r" in text
        or "\x0b" in text
        or "\x0c" in text
    ):
        text = _LINK_WS_RE.sub(" ", text)
    return text


def parseLinkInfo(
    s: Stream,
    innerStart: int,
    startSigil: str,
    endSigil: str,
    infoRe: t.Pattern,
) -> ResultT[LinkData]:
    """Parse the `for/lt!!type` target portion of an autolink shorthand up to `|` or `endSigil`."""
    start = innerStart - len(startSigil)
    if infoRe in _SIMPLE_LINK_INFO_RES:
        chars = s.chars
        endPos = chars.find(endSigil, innerStart)
        pipePos = chars.find("|", innerStart, endPos if endPos != -1 else s.length)
        innerEnd = pipePos if pipePos != -1 else endPos
        innerText = "" if innerEnd == -1 else chars[innerStart:innerEnd]
        if innerEnd == -1 or innerText.count("\n") > 1:
            m.die(
                f"{startSigil}...{endSigil} autolink was opened, but couldn't find {endSigil} or | on the same or next line. Either close your autolink, or escape the initial {startSigil[0]} as &bs{startSigil[0]};",
                lineNum=s.loc(start),
            )
            return Err(innerStart)
    else:
        match, innerEnd, _ = s.searchRe(innerStart, infoRe)
        if match is None or match[0].count("\n") > 1:
            m.die(
                f"{startSigil}...{endSigil} autolink was opened, but couldn't find {endSigil} or | on the same or next line. Either close your autolink, or escape the initial {startSigil[0]} as &bs{startSigil[0]};",
                lineNum=s.loc(start),
            )
            return Err(innerStart)
        innerText = match[0]

    if s.config.macrosInAutolinks and "[" in innerText:
        lt = replaceMacrosInText(
            text=innerText,
            macros=s.config.macros,
            s=s,
            start=innerStart,
            context=startSigil + innerText + endSigil,
        )
    else:
        lt = innerText

    if "&" in lt and _LINK_HTML_ESCAPE_RE.search(lt):
        m.die(
            "Saw an HTML escape in the link-data portion of an autolink. Use raw characters, or switch to the HTML syntax.",
            lineNum=s.loc(start),
        )
        # Okay to keep going, tho, it'll just fail to link.

    linkFor = None
    linkType = None
    if "/" in lt:
        linkFor, _, lt = lt.rpartition("/")
        if linkFor == "":
            linkFor = "/"
        else:
            linkFor = _foldLinkWs(linkFor)
    if "!!" in lt:
        lt, _, linkType = lt.partition("!!")
        linkType = linkType.strip()
    lt = _foldLinkWs(lt)

    # Even tho you no longer *need* to escape [[..]] in links
    # (used for WebIDL private slots), the parser still *allows*
    # it, and graciously/silently handles the unnecessary escape.
    # The one exception is if it's link details, since they're not
    # parsed normally, so we need to fix it right here.
    if linkFor and linkFor.startswith("\\[["):
        linkFor = linkFor[1:]
    if lt and lt.startswith("\\[["):
        lt = lt[1:]

    return Ok(LinkData(lt, linkFor, linkType), innerEnd)


def parseLinkText(
    s: Stream,
    start: int,
    startingSigil: str,
    endingSigil: str,
    startTag: StartTag,
    *,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse rich inline content inside an autolink up to `endingSigil` (within 3 lines), returning inner nodes + closing `EndTag`."""
    endingLength = len(endingSigil)
    content: list[ParserNode] = []
    s.observeShorthandOpen(startTag, (startingSigil, endingSigil))
    # generateResults() stops at every POSSIBLE_NODE_START_CHARS boundary, guaranteeing `endingSigil` lands on `i`.
    for res in generateResults(s, start):
        value, i, _ = res
        assert value is not None
        if isinstance(value, list):
            content.extend(value)
        else:
            content.append(value)
        if s.chars.count("\n", start, i) > 3:
            m.die(
                f"{startingSigil}...{endingSigil} autolink opened at {startTag.loc} wasn't closed within 3 lines. You might have forgotten to close it; if not, switch to the HTML syntax to spread your link across that many lines.",
                lineNum=startTag.loc,
            )
            s.observeShorthandClose(i, startTag, (startingSigil, endingSigil))
            return Err(start)
        if s.slice(i, i + endingLength) == endingSigil:
            endTag = EndTag.fromStream(s, i, i + endingLength, startTag)
            virtualEndTags = s.observeShorthandClose(i, startTag, (startingSigil, endingSigil))
            content.extend(virtualEndTags)
            content.append(endTag)
            return Ok(content, i + endingLength)
    m.die(
        f"{startingSigil}...{endingSigil} autolink was opened at {startTag.loc}, and used | to indicate it was providing explicit linktext, but never closed. Either close your autolink, or escape the initial characters that triggered autolink parsing.",
        lineNum=startTag.loc,
    )
    s.observeShorthandClose(s.length, startTag, (startingSigil, endingSigil))
    return Err(start)


def _buildAutolinkStartTag(
    s: Stream,
    start: int,
    end: int,
    *,
    linkType: str,
    lt: str,
    linkFor: str | None,
    autolinkSyntax: str,
) -> StartTag:
    """Create and finalize an `<a>` `StartTag` for an inline autolink shorthand."""
    attrs: t.SafeAttrDict = {
        "data-link-type": escapeAttr(linkType) if ("&" in linkType or '"' in linkType) else t.SafeAttrStr(linkType),
        "bs-lt": escapeAttr(lt) if ("&" in lt or '"' in lt) else t.SafeAttrStr(lt),
        "bs-autolink-syntax": (
            escapeAttr(autolinkSyntax)
            if ("&" in autolinkSyntax or '"' in autolinkSyntax)
            else t.SafeAttrStr(autolinkSyntax)
        ),
    }
    if linkFor is not None:
        attrs["bs-link-for"] = escapeAttr(linkFor) if ("&" in linkFor or '"' in linkFor) else t.SafeAttrStr(linkFor)
    return StartTag(s=s, start=start, end=end, tag="a", attrs=attrs)


def _finishAutolink(
    s: Stream,
    innerStart: int,
    innerEnd: int,
    *,
    startSigil: str,
    endSigil: str,
    startTag: StartTag,
    visibleText: str,
    generateResults: ResultGeneratorFn,
    rawVisibleText: bool = False,
    wrapCode: StartTag | None = None,
    wrapTicks: bool = False,
) -> OkT[list[ParserNode]]:
    """Parse optional `|linktext` (or build default link text) and wrap an autolink's nodes."""
    nodes: list[ParserNode] | None = None
    if innerEnd < s.length and s.chars[innerEnd] == "|":
        rest, nodeEnd, _ = parseLinkText(
            s,
            innerEnd + 1,
            startSigil,
            endSigil,
            startTag,
            generateResults=generateResults,
        )
        if rest is not None:
            nodes = [startTag, *rest]
        else:
            # Explicit link text never closed; stop right after `|` so the remaining text is parsed normally.
            nodeEnd = innerEnd + 1
    else:
        nodeEnd = innerEnd + len(endSigil)
    if nodes is None:
        middleText: ParserNode = (
            RawText(s=s, start=innerStart, end=innerEnd, text=visibleText)
            if rawVisibleText or ("<" not in visibleText and "&" not in visibleText)
            else SafeText(s=s, start=innerStart, end=innerEnd, text=visibleText)
        )
        endTag = EndTag(s=s, start=innerEnd, end=nodeEnd, tag=startTag.tag, startTag=startTag)
        startTag.endTag = endTag
        nodes = [startTag, middleText, endTag]
    if wrapCode is not None:
        codeEndTag = EndTag(s=s, start=nodeEnd, end=nodeEnd, tag=wrapCode.tag, startTag=wrapCode)
        wrapCode.endTag = codeEndTag
        nodes = [wrapCode, *nodes, codeEndTag]
    if wrapTicks:
        nodes = [
            RawText(s=s, start=startTag.start, end=startTag.start, text="`"),
            *nodes,
            RawText(s=s, start=nodeEnd, end=nodeEnd, text="`"),
        ]
    return Ok(nodes, nodeEnd)


def _parseSimpleAutolink(
    s: Stream,
    start: int,
    *,
    startSigil: str,
    endSigil: str,
    infoRe: t.Pattern,
    allowedType: str,
    generateResults: ResultGeneratorFn,
    startTagEndOffset: int = 1,
    wrapCode: bool = False,
    wrapTicks: bool = False,
) -> ResultT[list[ParserNode]]:
    """Parse a single-type autolink shorthand (`[=dfn=]`, `[$op$]`, or `[:Header:]`)."""
    chars = s.chars
    if chars[start : start + 2] != startSigil:
        return Err(start)
    innerStart = start + 2

    data, innerEnd, _ = parseLinkInfo(s, innerStart, startSigil, endSigil, infoRe)
    if data is None:
        return Err(start)
    innerText = chars[innerStart:innerEnd]
    lt, linkFor, linkType = data.lt, data.lfor, data.ltype

    if linkType is not None and linkType != allowedType:
        m.die(
            f"Autolink {startSigil}{innerText}{endSigil} gave its type as '{linkType}', but only '{allowedType}' is allowed.",
            lineNum=s.loc(start),
        )

    startTag = _buildAutolinkStartTag(
        s,
        start,
        start + startTagEndOffset,
        linkType=allowedType,
        lt=lt,
        linkFor=linkFor,
        autolinkSyntax=startSigil + innerText + endSigil,
    )
    codeTag = StartTag(s=s, start=start, end=start, tag="code") if wrapCode else None
    return _finishAutolink(
        s,
        innerStart,
        innerEnd,
        startSigil=startSigil,
        endSigil=endSigil,
        startTag=startTag,
        visibleText=lt,
        generateResults=generateResults,
        wrapCode=codeTag,
        wrapTicks=wrapTicks,
    )


def parseAutolinkDfn(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `[=dfn=]` or `[=dfn|text=]` definition autolink at `start`."""
    return _parseSimpleAutolink(
        s,
        start,
        startSigil="[=",
        endSigil="=]",
        infoRe=AUTOLINK_DFN_RE,
        allowedType="dfn",
        generateResults=generateResults,
    )


def parseAutolinkAbstract(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `[$op$]` or `[$op|text$]` abstract-operation autolink at `start`."""
    return _parseSimpleAutolink(
        s,
        start,
        startSigil="[$",
        endSigil="$]",
        infoRe=AUTOLINK_ABSTRACT_RE,
        allowedType="abstract-op",
        generateResults=generateResults,
    )


def parseAutolinkHeader(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `[:Header:]` or `[:Header|text:]` HTTP header autolink, wrapped in backticks and `<code>`."""
    # HTTP specs format header names inside literal backticks around `<code><a>...</a></code>`.
    return _parseSimpleAutolink(
        s,
        start,
        startSigil="[:",
        endSigil=":]",
        infoRe=AUTOLINK_HEADER_RE,
        allowedType="http-header",
        generateResults=generateResults,
        startTagEndOffset=2,
        wrapCode=True,
        wrapTicks=True,
    )


def parseAutolinkIdl(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `{{Interface}}` or `{{Interface/member|text}}` WebIDL autolink wrapped in `<code class=idl>`."""
    if s.slice(start, start + 2) != "{{":
        return Err(start)
    innerStart = start + 2

    data, innerEnd, _ = parseLinkInfo(s, innerStart, "{{", "}}", AUTOLINK_IDL_RE)
    if data is None:
        return Err(start)
    innerText = s.slice(innerStart, innerEnd)
    for badChar in ("{", "}"):
        if badChar in innerText:
            m.die(
                f"IDL autolink ({{{{...}}}}) contained a {badChar} in its data section, or meant to close itself and didn't do so correctly. If this was not meant to be an autolink, escape it or close it; if it was, switch to the manual <a> syntax to include this character.",
                lineNum=s.loc(start),
            )
            return Err(start)
    lt, linkFor, linkType = data.lt, data.lfor, data.ltype

    if linkType is None:
        linkType = "idl"
    elif linkType not in config.idlTypes:
        m.die(
            f"IDL autolink {{{{{innerText}}}}} gave its type as '{linkType}', but only IDL types are allowed.",
            lineNum=s.loc(start),
        )
        linkType = "idl"

    if lt.startswith("constructor(") and linkFor and linkFor != "/":
        # make {{Foo/constructor()}} output as "Foo()" so you know what it's linking to.
        name = linkFor.rpartition("/")[2] if "/" in linkFor else linkFor
        visibleText = name + lt[11:]
    else:
        visibleText = lt

    startTag = _buildAutolinkStartTag(
        s,
        start,
        start + 1,
        linkType=linkType,
        lt=lt,
        linkFor=linkFor,
        autolinkSyntax="{{" + innerText + "}}",
    )
    startCode = StartTag.fromStream(
        s,
        start + 1,
        start + 1,
        "code",
        {"class": t.SafeAttrStr("idl"), "bs-nohighlight": ""},
    ).finalize()
    return _finishAutolink(
        s,
        innerStart,
        innerEnd,
        startSigil="{{",
        endSigil="}}",
        startTag=startTag,
        visibleText=visibleText,
        generateResults=generateResults,
        wrapCode=startCode,
    )


def parseAutolinkCddl(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `{^type^}` or `{^type|text^}` CDDL autolink wrapped in `<code class=cddl>`."""
    if s.slice(start, start + 2) != "{^":
        return Err(start)
    innerStart = start + 2

    data, innerEnd, _ = parseLinkInfo(s, innerStart, "{^", "^}", AUTOLINK_CDDL_RE)
    if data is None:
        return Err(start)
    innerText = s.slice(innerStart, innerEnd)
    lt, linkFor, linkType = data.lt, data.lfor, data.ltype

    if linkType is None:
        linkType = "cddl"
    elif linkType not in config.cddlTypes:
        m.die(
            f"CDDL autolink {{^{innerText}^}} gave its type as '{linkType}', but only CDDL types are allowed.",
            lineNum=s.loc(start),
        )
        linkType = "cddl"

    startTag = _buildAutolinkStartTag(
        s,
        start,
        start + 1,
        linkType=linkType,
        lt=lt,
        linkFor=linkFor,
        autolinkSyntax="{^" + innerText + "^}",
    )
    startCode = StartTag.fromStream(
        s,
        start + 1,
        start + 1,
        "code",
        {"class": t.SafeAttrStr("cddl"), "bs-nohighlight": ""},
    ).finalize()
    return _finishAutolink(
        s,
        innerStart,
        innerEnd,
        startSigil="{^",
        endSigil="^}",
        startTag=startTag,
        visibleText=lt,
        generateResults=generateResults,
        wrapCode=startCode,
    )


def parseAutolinkElement(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `<{element}>`, `<{el/attr}>`, or `<{el/attr/val}>` markup autolink wrapped in `<code>`."""
    if s.slice(start, start + 2) != "<{":
        return Err(start)
    innerStart = start + 2

    data, innerEnd, _ = parseLinkInfo(s, innerStart, "<{", "}>", AUTOLINK_ELEMENT_RE)
    if data is None:
        return Err(start)
    innerText = s.slice(innerStart, innerEnd)
    lt, linkFor, linkType = data.lt, data.lfor, data.ltype

    if linkType is None:
        if linkFor is None:
            linkType = "element"
        elif "/" in linkFor:
            linkType = "attr-value"
        else:
            # either element-state or element-attr
            linkType = "element-sub"
    elif linkType not in config.markupTypes:
        m.die(
            f"Markup autolink <{{{innerText}}}> gave its type as '{linkType}', but only markup types are allowed.",
            lineNum=s.loc(start),
        )
        linkType = "element"

    startTag = _buildAutolinkStartTag(
        s,
        start,
        start + 2,
        linkType=linkType,
        lt=lt,
        linkFor=linkFor,
        autolinkSyntax="<{" + innerText + "}>",
    )
    startCode = StartTag.fromStream(s, start, start, "code", {"bs-nohighlight": ""})
    return _finishAutolink(
        s,
        innerStart,
        innerEnd,
        startSigil="<{",
        endSigil="}>",
        startTag=startTag,
        visibleText=lt,
        generateResults=generateResults,
        wrapCode=startCode,
    )


def parseShorthandVariable(s: Stream, start: int) -> ResultT[list[ParserNode]]:
    """Parse an algorithm variable shorthand (`|var|`) into `<var>var</var>`."""
    chars = s.chars
    match = SHORTHAND_VARIABLE_RE.match(chars, start)
    if match is None:
        return Err(start)
    nodeEnd = match.end()
    # SHORTHAND_VARIABLE_RE only matches `\w`, whitespace, and `-`, so no attr escaping is needed.
    startTag = StartTag(
        s=s,
        start=start,
        end=start + 1,
        tag="var",
        attrs={"bs-autolink-syntax": t.SafeAttrStr(match[0])},
    )
    contents = RawText(s=s, start=start + 1, end=nodeEnd - 1, text=chars[start + 1 : nodeEnd - 1])
    endTag = EndTag(s=s, start=nodeEnd - 1, end=nodeEnd, tag="var", startTag=startTag)
    startTag.endTag = endTag
    return Ok([startTag, contents, endTag], nodeEnd)


def parseAutolinkBiblioSection(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[ParserNode | list[ParserNode]]:
    """Parse a `[[SPEC]]` bibliography or `[[SPEC#sec]]` / `[[#sec]]` section autolink."""
    if s.slice(start, start + 2) != "[[":
        return Err(start)

    # A bunch of `[...]` autolink syntaxes can masquerade as biblio
    # when used in code-ish array access segments, like `foo[[=this=]].
    # So, look for one of the autolink characters, since they can't
    # be valid biblios anyway, and just fail silently.
    if s[start + 2] in BRACKET_AUTOLINK_CHARS:
        return Err(start)

    # Otherwise we're locked in, this opener is a very strong signal.
    innerStart = start + 2

    innerResult = parseBiblioInner(s, innerStart)
    if isErr(innerResult):
        innerResult = parseSectionInner(s, innerStart)
        if isErr(innerResult):
            m.die(
                "Saw a [[ opening a biblio or section autolink, but couldn't parse the following contents. If you didn't intend this to be a biblio autolink, escape the initial [ as &bs[;",
                lineNum=s.loc(start),
            )
            return Ok(
                RawText.fromStream(s, start, innerStart, "[["),
                innerStart,
            )
    parseOutcome, innerEnd, _ = innerResult
    assert parseOutcome is not None
    startTag, visibleText = parseOutcome

    return _finishAutolink(
        s,
        innerStart,
        innerEnd,
        startSigil="[[",
        endSigil="]]",
        startTag=startTag,
        visibleText=visibleText,
        generateResults=generateResults,
        rawVisibleText=True,
    )


def parseBiblioInner(s: Stream, innerStart: int) -> ResultT[tuple[StartTag, str]]:
    """Parse the body of a `[[!SPEC modifiers]]` bibliography autolink, returning `(startTag, defaultVisibleText)`."""
    match, innerEnd, _ = s.matchRe(innerStart, AUTOLINK_BIBLIO_RE)
    if not match:
        return Err(innerStart)

    nodeStart = innerStart - 2
    normative = match[1] == "!"
    lt = match[2]
    modifierSequence = match[3].strip()
    attrs: t.SafeAttrDict = {
        "bs-lt": escapeAttr(lt),
        "data-link-type": t.SafeAttrStr("biblio"),
        "bs-biblio-type": t.SafeAttrStr("normative" if normative else "informative"),
        "bs-autolink-syntax": escapeAttr(s.slice(nodeStart, innerEnd) + "]]"),
    }

    failureStart = StartTag.fromStream(s, nodeStart, innerStart, "span")
    failureResult = Ok(
        (failureStart, f"&#91;{lt}]"),
        innerEnd,
    )

    if modifierSequence != "":
        for modifier in re.split(r"\s+", modifierSequence):
            if modifier in ("current", "snapshot"):
                if "bs-biblio-status" not in attrs:
                    attrs["bs-biblio-status"] = t.SafeAttrStr(modifier)
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple current/snapshot keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            elif modifier in ("inline", "index", "direct"):
                if "bs-biblio-display" not in attrs:
                    attrs["bs-biblio-display"] = t.SafeAttrStr(modifier)
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple inline/index/direct keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            elif modifier == "obsolete":
                if "bs-biblio-obsolete" not in attrs:
                    attrs["bs-biblio-obsolete"] = ""
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple 'obsolete' keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            else:
                # Unknown modifier, that's just a failure.
                return Err(innerStart)

    startTag = StartTag.fromStream(s, nodeStart, innerStart, "a", attrs).finalize()
    return Ok(
        (startTag, f"&#91;{lt}]"),
        innerEnd,
    )


def parseSectionInner(s: Stream, innerStart: int) -> ResultT[tuple[StartTag, str]]:
    """Parse the body of a local (`[[#sec]]`) or foreign (`[[SPEC/page#sec]]`) section autolink."""
    nodeStart = innerStart - 2
    match, innerEnd, _ = s.matchRe(innerStart, AUTOLINK_SECTION_RE)
    if not match:
        return Err(innerStart)

    spec, section, justPage = match.groups()
    if spec is None:
        # local section link
        startTag = StartTag.fromStream(
            s,
            nodeStart,
            innerStart,
            "a",
            {
                "bs-section": "",
                "href": escapeAttr(section),
                "bs-autolink-syntax": escapeAttr(f"[[{match[0]}]]"),
            },
        )
    elif justPage is not None:
        # foreign link, to an actual page from a multipage spec
        startTag = StartTag.fromStream(
            s,
            nodeStart,
            innerStart,
            "span",
            {
                "bs-spec-section": escapeAttr(justPage + "#"),
                "bs-link-spec": escapeAttr(spec),
                "bs-autolink-syntax": escapeAttr(f"[[{match[0]}]]"),
            },
        )
    else:
        # foreign link
        startTag = StartTag.fromStream(
            s,
            nodeStart,
            innerStart,
            "span",
            {
                "bs-spec-section": escapeAttr(section),
                "bs-link-spec": escapeAttr(spec),
                "bs-autolink-syntax": escapeAttr(f"[[{match[0]}]]"),
            },
        )
    return Ok((startTag, ""), innerEnd)


def parseRepositoryLink(
    s: Stream,
    start: int,
    org: str | None = None,
    originalStart: int | None = None,
) -> ResultT[list[ParserNode]]:
    """Parse a repository issue link (`<#123>` or `<org/repo#123>`), optionally reusing `org` parsed by `parseStartTag()`."""
    repo: str | None
    if org is None:
        if s[start] != "<":
            return Err(start)
        i = start + 1
        repoStart, i, _ = parseRepositoryStart(s, i)
        if repoStart:
            org, repo = repoStart
        # failure is fine, just means it might be <#123>
    else:
        # Already parsed the `<org/` part...
        assert originalStart is not None
        repo, i, _ = parseTagName(s, start)
        # Since I'm already committed to org/repo, failure is failure.
        if not repo:
            return Err(start)
        start = originalStart
    if s[i] != "#":
        return Err(start)
    i += 1
    num, i, _ = parseDigits(s, i)
    if num is None:
        return Err(start)
    if s[i] != ">":
        return Err(start)
    i += 1

    if org:
        text = f"{org}/{repo} issue #{num}"
        issueID = f"{org}/{repo}#{num}"
    else:
        text = f"issue #{num}"
        issueID = f"#{num}"
    startTag = StartTag.fromStream(s, start, start + 1, "a", {"bs-remote-issue-id": escapeAttr(issueID)})
    return Ok(
        [startTag, SafeText.fromStream(s, start + 1, i - 1, text), EndTag.fromStream(s, i - 1, i, startTag)],
        i,
    )


def parseRepositoryStart(s: Stream, start: int) -> ResultT[tuple[str, str]]:
    """Parse the `org/repo` prefix of a repository issue link."""
    org, i, _ = parseTagName(s, start)
    if not org:
        return Err(start)
    if s[i] != "/":
        return Err(start)
    i += 1
    repo, i, _ = parseTagName(s, i)
    if not repo:
        return Err(start)
    return Ok((org, repo), i)


def parseDigits(s: Stream, start: int) -> ResultT[str]:
    """Parse 1 to 10 consecutive ASCII decimal digits starting at `start`."""
    i = start
    while not s.eof(i):
        if not isDigit(s[i]):
            break
        if i - start >= 10:
            return Err(start)
        i += 1
    if i == start:
        return Err(start)
    return Ok(s.slice(start, i), i)
