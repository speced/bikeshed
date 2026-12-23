"""InfoTree parsing and non-def datablocks (`anchors`, `biblio`, `link-defaults`, `info`, `include*`, `railroad`, `highlight-grammar`)."""

# pylint: disable=unused-argument
from __future__ import annotations

import io
import re
from collections import defaultdict

from .. import biblio, config, h, printjson, refs, t
from .. import messages as m
from ..highlight import grammarmanager
from .dedent import removeIndent

if t.TYPE_CHECKING:
    InfoTreeT: t.TypeAlias = list[defaultdict[str, list[str]]]


def transformRailroad(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform a `railroad` datablock into an inline SVG diagram wrapped in `<div class="railroad">`."""
    import railroad

    ret = el.transferAttributes(h.E.div())
    ret.addClass("railroad")
    lines = data.split("\n")
    if lines[0].strip() == "":
        lines = lines[1:]
    if lines and lines[-1].strip() == "":
        lines = lines[:-1]
    data = "\n".join(lines)
    try:
        diagram = railroad.parse(data)
    except railroad.ParseError as err:
        m.die(str(err), el=el)
        return None
    doc.extraJC.addRailroad()
    temp = io.StringIO()
    diagram.writeSvg(temp.write)
    elLine = h.approximateLineNumber(el)
    railroadContext = f"railroad diagram (at line {elLine})" if elLine else "railroad diagram"
    return h.parseInto(ret, temp.getvalue(), context=railroadContext)


def transformBiblio(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse a `biblio` datablock and register its entries on `doc.refs`."""
    storage: t.BiblioStorageT = defaultdict(list)
    biblio.processSpecrefBiblioFile(data, storage, order=1)
    for k, vs in storage.items():
        doc.refs.biblioKeys.add(k)
        doc.refs.biblios[k].extend(vs)
    return None


def transformAnchors(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse an `anchors` datablock and register its external anchor entries on `doc.refs`."""
    lineNum = h.parseLineNumber(el) if el is not None else 1
    anchors = parseInfoTree(data.split("\n"), lineNum)
    processAnchors(anchors, doc, lineNum)
    return None


def processAnchors(anchors: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    """Validate and register parsed `anchors` InfoTree entries into `doc.refs.anchorBlockRefs`."""
    for anchor in anchors:
        if "type" not in anchor or len(anchor["type"]) != 1:
            m.die(f"Each anchor needs exactly one type. Got:\n{printjson.printjson(anchor)}", lineNum=lineNum)
            continue
        aType = anchor["type"][0].lower()
        if aType not in config.dfnTypes:
            if aType in config.linkTypes:
                subtypes = sorted(config.linkTypeToDfnType[aType] & config.dfnTypes)
                if subtypes:
                    m.die(
                        f"Anchor type '{aType}' is a linking type, not a valid dfn type. "
                        + f"Please use one of its specific dfn types instead: {config.englishFromList(subtypes, 'or')}.",
                        lineNum=lineNum,
                    )
                else:
                    m.die(
                        f"Anchor type '{aType}' is a linking type, not a valid dfn type.",
                        lineNum=lineNum,
                    )
            else:
                m.die(
                    f"Unknown anchor type '{aType}'. Anchor types must be a valid dfn type.",
                    lineNum=lineNum,
                )
            continue
        if "text" not in anchor or len(anchor["text"]) != 1:
            m.die(f"Each anchor needs exactly one text. Got:\n{printjson.printjson(anchor)}", lineNum=lineNum)
            continue
        if "url" not in anchor and "urlPrefix" not in anchor:
            m.die(
                f"Each anchor needs a url and/or at least one urlPrefix. Got:\n{printjson.printjson(anchor)}",
                lineNum=lineNum,
            )
            continue
        if "urlPrefix" in anchor:
            urlPrefix = "".join(anchor["urlPrefix"])
        else:
            urlPrefix = ""
        if "url" in anchor:
            urlSuffix = anchor["url"][0]
        else:
            urlSuffix = config.simplifyText(anchor["text"][0])
        if "#" in urlPrefix or "#" in urlSuffix or urlPrefix == "":
            urlJoiner = ""
        else:
            urlJoiner = "#"
        url = urlPrefix + urlJoiner + urlSuffix

        if url.startswith("#"):
            m.die(
                f"<pre class=anchors> anchor was defined with a local link '{url}'. Please use urlPrefix and/or url to define an external URL.",
                lineNum=lineNum,
            )
        shortname = None
        level = None
        if "shortname" in anchor and "level" in anchor:
            shortname = anchor["shortname"][0]
            level = anchor["level"][0]
        spec = anchor["spec"][0] if "spec" in anchor else None
        if shortname and not spec:
            if level:
                spec = f"{shortname}-{level}"
            else:
                spec = shortname
        elif spec and not shortname:
            match = re.match(r"(.*)-(\d+)$", spec)
            if match:
                shortname = match.group(1)
                level = match.group(2)
            else:
                shortname = spec
                level = ""
        if "status" in anchor:
            status = anchor["status"][0]
            if status in config.linkStatuses:
                pass
            else:
                m.die(
                    f"Anchor statuses must be {config.englishFromList(config.linkStatuses)}. Got '{status}'.",
                    lineNum=lineNum,
                )
                continue
        else:
            status = "anchor-block"
        for displayText in anchor["text"]:
            if aType in config.lowercaseTypes:
                aText = displayText.lower()
            else:
                aText = displayText
            doc.refs.anchorBlockRefs.refs[aText].append(
                refs.Ref(
                    text=aText,
                    displayText=displayText,
                    type=aType,
                    url=url,
                    shortname=shortname.lower() if shortname is not None else doc.md.shortname,
                    level=level if level is not None else doc.md.level,
                    for_=anchor.get("for", []),
                    export=True,
                    normative=True,
                    status=status,
                    spec=spec.lower() if spec is not None else "",
                    # anchor-block refs sometimes share URLs between different refs
                    # (for example, just linking them all to an ID-less PDF)
                    # so add a uniquifier other code can rely on to tell them apart.
                    uniquifier=h.uniqueID(url, *anchor["text"], *anchor["for"]),
                ),
            )
        methodishStart = re.match(r"([^(]+\()[^)]", anchor["text"][0])
        if methodishStart:
            doc.refs.anchorBlockRefs.addMethodVariants(anchor["text"][0], anchor.get("for", []), doc.md.shortname)


def transformLinkDefaults(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse a `link-defaults` datablock and append its rules to `doc.md.linkDefaults`."""
    lineNum = h.parseLineNumber(el) if el is not None else 1
    lds = parseInfoTree(data.split("\n"), lineNum)
    processLinkDefaults(lds, doc, lineNum)
    return None


def processLinkDefaults(lds: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    """Validate and record parsed `link-defaults` InfoTree entries on `doc.md.linkDefaults`."""
    for ld in lds:
        if len(ld.get("type", [])) != 1:
            m.die(f"Every link default needs exactly one type. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        type = ld["type"][0].lower()

        if len(ld.get("spec", [])) != 1:
            m.die(f"Every link default needs exactly one spec. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        spec = ld["spec"][0].lower()

        if len(ld.get("text", [])) != 1:
            m.die(f"Every link default needs exactly one text. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        text = ld["text"][0]
        if not text.isascii():
            text = h.unfixTypography(text)
        if type in config.lowercaseTypes:
            text = text.lower()
        if "status" in ld:
            status = ld["status"][0]
        else:
            status = None

        if "for" in ld:
            for _for in ld["for"]:
                doc.md.linkDefaults[text].append((spec, type, status, _for))
        else:
            doc.md.linkDefaults[text].append((spec, type, status, None))


def transformIgnoredSpecs(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse an `ignored-specs` datablock and record ignored/replaced specs on `doc.refs`."""
    lineNum = h.parseLineNumber(el) if el is not None else 1
    specs = parseInfoTree(data.split("\n"), lineNum)
    processIgnoredSpecs(specs, doc, lineNum)
    return None


def processIgnoredSpecs(specs: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    """Validate and record parsed `ignored-specs` InfoTree entries on `doc.refs`."""
    for spec in specs:
        if len(spec.get("spec", [])) == 0:
            m.die(
                f"Every ignored spec line needs at least one 'spec' value. Got:\n{printjson.printjson(spec)}",
                lineNum=lineNum,
            )
            continue
        specNames = spec["spec"]
        if len(spec.get("replacedBy", [])) > 1:
            m.die(
                f"Every ignored spec line needs at most one 'replacedBy' value. Got:\n{printjson.printjson(spec)}",
                lineNum=lineNum,
            )
            continue
        replacedBy = spec["replacedBy"][0] if "replacedBy" in spec else None
        for specName in specNames:
            if replacedBy:
                doc.refs.replacedSpecs.add((specName, replacedBy))
            else:
                doc.refs.ignoredSpecs.add(specName)


def transformInfo(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse a generic `info` datablock and dispatch each entry by its `info` type."""
    # More generic InfoTree system.
    # A <pre class=info> can contain any of the InfoTree collections,
    # identified by an 'info' line.
    lineNum = h.parseLineNumber(el) if el is not None else 1
    infos = parseInfoTree(data.split("\n"), lineNum)
    processInfo(infos, doc, lineNum)
    return None


def processInfo(infos: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    """Group and dispatch parsed `info` InfoTree entries to their respective processors."""
    knownInfoTypes = {
        "anchors": processAnchors,
        "link-defaults": processLinkDefaults,
        "ignored-specs": processIgnoredSpecs,
    }
    infoCollections = defaultdict(list)
    for info in infos:
        if len(info.get("info", [])) != 1:
            m.die(
                f"Every info-block line needs exactly one 'info' type. Got:\n{printjson.printjson(info)}",
                lineNum=lineNum,
            )
            continue
        infoType = info["info"][0].lower()
        if infoType not in knownInfoTypes:
            m.die(f"Unknown info-block type '{infoType}'", lineNum=lineNum)
            continue
        infoCollections[infoType].append(info)
    for infoType, infoItem in infoCollections.items():
        knownInfoTypes[infoType](infoItem, doc, lineNum=0)


def transformHighlightGrammar(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    """Parse a `highlight-grammar` datablock and register its custom grammar on `doc.highlightGrammars`."""
    data = data.strip()
    try:
        grammar = grammarmanager.parseGrammarText(data)
    except ValueError as e:
        m.die(f"Error parsing highlight-grammar datablock: {e}", el=el)
        return None

    lang = None
    if el is not None:
        lang = el.get("for")
    if not lang:
        if "name" in grammar and isinstance(grammar["name"], str):
            lang = grammar["name"]
        elif "scopeName" in grammar and isinstance(grammar["scopeName"], str):
            parts = grammar["scopeName"].split(".")
            lang = parts[-1] if len(parts) > 1 else parts[0]

    if not lang:
        m.die(
            "highlight-grammar datablocks must specify a language name via 'for' on the element, or 'scopeName' in the grammar.",
            el=el,
        )
        return None

    doc.highlightGrammars.addGrammar(lang, grammar)
    return None


def transformInclude(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform an `include` datablock into a `<pre class="include" bs-path="...">` placeholder."""
    infos = parseInfoTree(data.split("\n"), h.parseLineNumber(el))
    path = None
    macros = {}
    for info in infos:
        if "path" in info:
            if path is None:
                path = info["path"][0]
            else:
                m.die("Include blocks must only contain a single 'path'.", el=el)
                return None
        if "macros" in info:
            for k, v in info.items():
                if k == "macros":
                    continue
                if k not in macros and len(v) == 1:
                    macros[k] = v[0]
                else:
                    m.die(
                        f"Include block defines the '{k}' local macro more than once.",
                        el=el,
                    )
                    return None
    if not path:
        m.die("Include blocks must contain a 'path' info.", el=el)
        return None

    ret = el.transferAttributes(h.E.pre())
    ret.addClass("include")
    ret.set("bs-path", path)
    for i, (macroName, macroVal) in enumerate(macros.items()):
        ret.set(f"bs-macro-{i}", f"{macroName} {macroVal}")
    return ret


def transformIncludeCode(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform an `include-code` datablock into a `<pre class="include-code">` placeholder."""
    infos = parseInfoTree(data.split("\n"), h.parseLineNumber(el))
    path = None
    highlight = None
    lineStart = None
    show = []
    lineHighlight = []
    lineNumbers = False
    for info in infos:
        if "path" in info:
            if path is None:
                path = info["path"][0]
            else:
                m.die(
                    "Include-code blocks must only contain a single 'path'.",
                    el=el,
                )
        if "highlight" in info:
            if highlight is None:
                highlight = info["highlight"][0]
            else:
                m.die(
                    "Include-code blocks must only contain a single 'highlight'.",
                    el=el,
                )
        if "line-start" in info:
            if lineStart is None:
                lineStart = info["line-start"][0]
            else:
                m.die(
                    "Include-code blocks must only contain a single 'line-start'.",
                    el=el,
                )
        if "show" in info:
            show.extend(info["show"])
        if "line-highlight" in info:
            lineHighlight.extend(info["line-highlight"])
        if "line-numbers" in info:
            lineNumbers = True
        if "no-line-numbers" in info:
            lineNumbers = False

    if not path:
        m.die("Include-code blocks must contain a 'path' info.", el=el)
        return None

    ret = el.transferAttributes(h.E.pre())
    ret.addClass("include-code")
    ret.set("bs-path", path)
    if highlight:
        ret.set("bs-highlight", highlight)
    if lineStart:
        ret.set("bs-line-start", lineStart)
    if show:
        ret.set("bs-code-show", ",".join(show))
    if lineHighlight:
        ret.set("bs-line-highlight", ",".join(lineHighlight))
    if lineNumbers:
        ret.set("bs-line-numbers", "")
    return ret


def transformIncludeRaw(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform an `include-raw` datablock into a `<pre class="include-raw">` placeholder."""
    infos = parseInfoTree(data.split("\n"), h.parseLineNumber(el))
    path = None
    for info in infos:
        if "path" in info:
            if path is None:
                path = info["path"][0]
            else:
                m.die("Include blocks must only contain a single 'path'.", el=el)
                return None
    if not path:
        m.die("Include-raw blocks must contain a 'path' info.", el=el)
        return None

    ret = el.transferAttributes(h.E.pre())
    ret.addClass("include-raw")
    ret.set("bs-path", path)
    return ret


def parseInfoTree(lines: list[str], lineNum: int | None = 0) -> InfoTreeT:
    """Parse indentation-nested `key: val; ...` InfoTree lines into a list of key-to-values mappings."""
    # Parses sets of info, which can be arranged into trees.
    # Each info is a set of key/value pairs, semicolon-separated:
    # key1: val1; key2: val2; key3: val3
    # Instead of semicolon-separating, pieces can be nested with higher indentation
    # key1: val1
    #     key2: val2
    #         key3: val3
    # Multiple fragments can be chained off of a single higher-level piece,
    # to avoid repetition:
    # key1: val1
    #     key2: val2
    #     key2a: val2a
    # ===
    # key1: val1; key2: val2
    # key1: val1; key2a: val2a
    # Starting a line with # will comment it out.

    lines = removeCommentLines(lines)
    # Strip any shared base indent without prematurely expanding tabs (longest common prefix
    # equals the LCP of the lexicographically smallest and largest non-empty indent strings).
    indents = [t.cast("t.Match", re.match(r"[ \t]*", line)).group(0) for line in lines if line.strip() != ""]
    if indents:
        first, last = min(indents), max(indents)
        prefixLen = 0
        while prefixLen < len(first) and first[prefixLen] == last[prefixLen]:
            prefixLen += 1
        if prefixLen:
            commonPrefix = first[:prefixLen]
            lines = [line[prefixLen:] if line.startswith(commonPrefix) else "" for line in lines]
        elif all(indents):
            # All lines are indented but mix leading tabs and spaces; fall back to 4-space tab expansion.
            lines = removeIndent(lines, 4)

    def extendData(datas: InfoTreeT, infoLevels: InfoTreeT) -> None:
        if not infoLevels:
            return
        newData = defaultdict(list)
        for infos in infoLevels:
            for k, v in infos.items():
                newData[k].extend(v)
        datas.append(newData)

    # Determine the indents, separate the lines.
    # Infer space indent width fresh from the first space-indented line rather than using doc.md.indent.
    datas: InfoTreeT = []
    infoLevels: InfoTreeT = []
    lastIndent = -1
    inferredIndent: int | None = None
    for i, line in enumerate(lines):
        if lineNum is not None:
            thisLine = int(lineNum) + i
        else:
            thisLine = None
        if line.strip() == "":
            continue
        if re.match(r"^\s*<!--.*-->\s*$", line):
            # HTML comment filling the whole line,
            # go ahead and strip it
            continue
        ws, text = t.cast("t.Match", re.match(r"(\s*)(.*)", line)).groups()
        if text.startswith("#"):  # comment
            continue
        if ws:
            if inferredIndent is None and "\t" not in ws:
                inferredIndent = len(ws)
            curIndent = inferredIndent if inferredIndent is not None else 4
            wsLen = len(ws.replace("\t", " " * curIndent))
            if wsLen % curIndent != 0:
                visibleWs = ws.replace("\t", "\\t").replace(" ", "\\s")
                m.die(
                    f"Line has inconsistent indentation; use tabs or {curIndent} spaces:\n{visibleWs + text}",
                    lineNum=thisLine,
                )
                return []
            wsLen = wsLen // curIndent
        else:
            wsLen = 0
        if wsLen >= lastIndent + 2:
            m.die(
                f"Line jumps {wsLen - lastIndent} indent levels:\n{text}",
                lineNum=thisLine,
            )
            return []
        if wsLen <= lastIndent:
            # Previous line was a leaf node; build its full data and add to the list
            extendData(datas, infoLevels[: lastIndent + 1])
        # Otherwise, chained data. Parse it, put it into infoLevels
        info = defaultdict(list)
        for piece in text.split(";"):
            if piece.strip() == "":
                continue
            match = re.match(r"([^:]+):\s*(.*)", piece)
            if not match:
                m.die(f"Line doesn't match the grammar `k:v; k:v; k:v`:\n{line}", lineNum=thisLine)
                return []
            key = match.group(1).strip()
            val = match.group(2).strip()
            info[key].append(val)
        if wsLen < len(infoLevels):
            infoLevels[wsLen] = info
        else:
            infoLevels.append(info)
        lastIndent = wsLen
    # Grab the last bit of data.
    extendData(datas, infoLevels[: lastIndent + 1])
    return datas


def removeCommentLines(lines: list[str]) -> list[str]:
    """Strip inline HTML comments (`<!--...-->`) from each line."""
    for i in range(len(lines)):
        while match := re.search(r"(.*)(<!--.*?-->)(.*)", lines[i]):
            lines[i] = match[1] + match[3]
    return lines
