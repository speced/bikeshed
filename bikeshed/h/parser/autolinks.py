"""Bikeshed inline autolink and variable shorthands (dfn, abstract-op, HTTP header, IDL, CDDL, markup, biblio/section, repo issue, and `|var|`)."""

from __future__ import annotations

import dataclasses
import re

from ... import config, t
from ... import messages as m
from ..tree import Element
from .html import parseTagName
from .macros import replaceMacrosInText
from .nodes import EndTag, ParserNode, RawText, SafeText, StartTag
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
    return " ".join(text.split())


def _parseSimpleLinkInfo(
    s: Stream,
    innerStart: int,
    startSigil: str,
    endSigil: str,
) -> tuple[str, str, str | None, str | None, int] | None:
    """Fast-path target parser for simple `for/lt!!type` autolinks, returning `(innerText, lt, linkFor, linkType, innerEnd)`."""
    start = innerStart - len(startSigil)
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
        return None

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

    linkFor: str | None = None
    linkType: str | None = None
    if "/" in lt:
        linkFor, _, lt = lt.rpartition("/")
        linkFor = "/" if linkFor == "" else " ".join(linkFor.split())
    if "!!" in lt:
        lt, _, linkType = lt.partition("!!")
        linkType = linkType.strip()
    if lt:
        lt = " ".join(lt.split())

    if linkFor and linkFor.startswith("\\[["):
        linkFor = linkFor[1:]
    if lt and lt.startswith("\\[["):
        lt = lt[1:]

    return innerText, lt, linkFor, linkType, innerEnd


def parseLinkInfo(
    s: Stream,
    innerStart: int,
    startSigil: str,
    endSigil: str,
    infoRe: t.Pattern,
) -> ResultT[LinkData]:
    """Parse the `for/lt!!type` target portion of an autolink shorthand up to `|` or `endSigil`."""
    if infoRe in _SIMPLE_LINK_INFO_RES:
        parsed = _parseSimpleLinkInfo(s, innerStart, startSigil, endSigil)
        if parsed is None:
            return Err(innerStart)
        _, lt, linkFor, linkType, innerEnd = parsed
        return Ok(LinkData(lt, linkFor, linkType), innerEnd)

    start = innerStart - len(startSigil)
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
        linkFor = "/" if linkFor == "" else " ".join(linkFor.split())
    if "!!" in lt:
        lt, _, linkType = lt.partition("!!")
        linkType = linkType.strip()
    if lt:
        lt = " ".join(lt.split())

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
    """Create a pre-built `<a>` `StartTag` for an inline autolink shorthand."""
    el = Element.newEmpty("a")
    el.attrs = {"data-link-type": linkType}
    el.bsLt = lt
    el.bsAutolinkSyntax = autolinkSyntax
    if linkFor is not None:
        el.bsLinkFor = linkFor
    return StartTag.fromElement(el, s, start, end)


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
            RawText.fromParts(s, innerStart, innerEnd, visibleText)
            if rawVisibleText or ("<" not in visibleText and "&" not in visibleText)
            else SafeText(s=s, start=innerStart, end=innerEnd, text=visibleText)
        )
        endTag = EndTag.fromParts(s, innerEnd, nodeEnd, startTag.tag, startTag)
        startTag.endTag = endTag
        if wrapCode is not None:
            codeEndTag = EndTag.fromParts(s, nodeEnd, nodeEnd, wrapCode.tag, wrapCode)
            wrapCode.endTag = codeEndTag
            nodes = [wrapCode, startTag, middleText, endTag, codeEndTag]
        else:
            nodes = [startTag, middleText, endTag]
    elif wrapCode is not None:
        codeEndTag = EndTag.fromParts(s, nodeEnd, nodeEnd, wrapCode.tag, wrapCode)
        wrapCode.endTag = codeEndTag
        nodes = [wrapCode, *nodes, codeEndTag]
    if wrapTicks:
        nodes = [
            RawText.fromParts(s, startTag.start, startTag.start, "`"),
            *nodes,
            RawText.fromParts(s, nodeEnd, nodeEnd, "`"),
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

    if infoRe in _SIMPLE_LINK_INFO_RES:
        parsed = _parseSimpleLinkInfo(s, innerStart, startSigil, endSigil)
        if parsed is None:
            return Err(start)
        innerText, lt, linkFor, linkType, innerEnd = parsed
    else:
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

    el = Element.newEmpty("a")
    el.attrs = {"data-link-type": allowedType}
    el.bsLt = lt
    el.bsAutolinkSyntax = startSigil + innerText + endSigil
    if linkFor is not None:
        el.bsLinkFor = linkFor
    startTag = StartTag.fromElement(el, s, start, start + startTagEndOffset)
    codeTag = StartTag.fromElement(Element.newEmpty("code"), s, start, start) if wrapCode else None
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
    chars = s.chars
    if chars[start : start + 2] != "{{":
        return Err(start)
    innerStart = start + 2

    parsed = _parseSimpleLinkInfo(s, innerStart, "{{", "}}")
    if parsed is None:
        return Err(start)
    innerText, lt, linkFor, linkType, innerEnd = parsed
    if "{" in innerText or "}" in innerText:
        badChar = "{" if "{" in innerText else "}"
        m.die(
            f"IDL autolink ({{{{...}}}}) contained a {badChar} in its data section, or meant to close itself and didn't do so correctly. If this was not meant to be an autolink, escape it or close it; if it was, switch to the manual <a> syntax to include this character.",
            lineNum=s.loc(start),
        )
        return Err(start)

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

    el = Element.newEmpty("a")
    el.attrs = {"data-link-type": linkType}
    el.bsLt = lt
    el.bsAutolinkSyntax = "{{" + innerText + "}}"
    if linkFor is not None:
        el.bsLinkFor = linkFor
    startTag = StartTag.fromElement(el, s, start, start + 1)
    codeEl = Element.newEmpty("code")
    codeEl.classes = {"idl"}
    codeEl.bsNohighlight = True
    startCode = StartTag.fromElement(codeEl, s, start + 1, start + 1)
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
    codeEl = Element.newEmpty("code")
    codeEl.classes = {"cddl"}
    codeEl.bsNohighlight = True
    startCode = StartTag.fromElement(codeEl, s, start + 1, start + 1)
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
    codeEl = Element.newEmpty("code")
    codeEl.bsNohighlight = True
    startCode = StartTag.fromElement(codeEl, s, start, start)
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
    varEl = Element.newEmpty("var")
    varEl.bsAutolinkSyntax = match[0]
    startTag = StartTag.fromElement(varEl, s, start, start + 1)
    contents = RawText.fromParts(s, start + 1, nodeEnd - 1, chars[start + 1 : nodeEnd - 1])
    endTag = EndTag.fromParts(s, nodeEnd - 1, nodeEnd, "var", startTag)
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
    el = Element.newEmpty("a")
    el.attrs = {"data-link-type": "biblio"}
    el.bsLt = lt
    el.bsAutolinkSyntax = s.slice(nodeStart, innerEnd) + "]]"
    rareBs: dict[str, str] = {"bs-biblio-type": "normative" if normative else "informative"}

    failureStart = StartTag.fromElement(Element.newEmpty("span"), s, nodeStart, innerStart)
    failureResult = Ok(
        (failureStart, f"&#91;{lt}]"),
        innerEnd,
    )

    if modifierSequence != "":
        for modifier in re.split(r"\s+", modifierSequence):
            if modifier in ("current", "snapshot"):
                if "bs-biblio-status" not in rareBs:
                    rareBs["bs-biblio-status"] = modifier
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple current/snapshot keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            elif modifier in ("inline", "index", "direct"):
                if "bs-biblio-display" not in rareBs:
                    rareBs["bs-biblio-display"] = modifier
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple inline/index/direct keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            elif modifier == "obsolete":
                if "bs-biblio-obsolete" not in rareBs:
                    rareBs["bs-biblio-obsolete"] = ""
                else:
                    m.die(
                        f"Biblio shorthand [{lt} ...] contains multiple 'obsolete' keywords. Please use only one.",
                        lineNum=s.loc(nodeStart),
                    )
                    return failureResult
            else:
                # Unknown modifier, that's just a failure.
                return Err(innerStart)

    el.rareBs = rareBs
    startTag = StartTag.fromElement(el, s, nodeStart, innerStart)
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
        el = Element.newEmpty("a")
        el.attrs = {"href": section}
        el.rareBs = {"bs-section": ""}
        el.bsAutolinkSyntax = f"[[{match[0]}]]"
        startTag = StartTag.fromElement(el, s, nodeStart, innerStart)
    elif justPage is not None:
        # foreign link, to an actual page from a multipage spec
        el = Element.newEmpty("span")
        el.rareBs = {"bs-spec-section": justPage + "#", "bs-link-spec": spec}
        el.bsAutolinkSyntax = f"[[{match[0]}]]"
        startTag = StartTag.fromElement(el, s, nodeStart, innerStart)
    else:
        # foreign link
        el = Element.newEmpty("span")
        el.rareBs = {"bs-spec-section": section, "bs-link-spec": spec}
        el.bsAutolinkSyntax = f"[[{match[0]}]]"
        startTag = StartTag.fromElement(el, s, nodeStart, innerStart)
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
    repoEl = Element.newEmpty("a")
    repoEl.rareBs = {"bs-remote-issue-id": issueID}
    startTag = StartTag.fromElement(repoEl, s, start, start + 1)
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
