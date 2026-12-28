"""Definition table datablocks (`propdef`, `descdef`, `elementdef`, `argumentdef`, `simpledef`) and post-processing."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .. import config, h, idl, t
from .. import messages as m
from ..translate import _t, _tMark

if t.TYPE_CHECKING:
    from ..idl.ast import Construct

CANONICAL_DEF_KEYS: tuple[str, ...] = (
    _tMark("Name"),
    _tMark("Value"),
    _tMark("New values"),
    _tMark("Initial"),
    _tMark("Applies to"),
    _tMark("Inherited"),
    _tMark("Percentages"),
    _tMark("Computed value"),
    _tMark("Canonical order"),
    _tMark("Animation type"),
    _tMark("Animatable"),
    _tMark("Logical property group"),
    _tMark("For"),
    _tMark("Categories"),
    _tMark("Contexts"),
    _tMark("Content model"),
    _tMark("Attributes"),
    _tMark("DOM Interfaces"),
)
_CANONICAL_DEF_KEY_SET: frozenset[str] = frozenset(CANONICAL_DEF_KEYS)


def _displayKeyNodes(key: str, keyNodes: list[t.NodeT]) -> list[t.NodeT]:
    if key in _CANONICAL_DEF_KEY_SET and keyNodes == [key]:
        return [_t(key)]
    return keyNodes


@dataclass(slots=True)
class _RawDefValue:
    lineNum: int
    text: str


@dataclass(slots=True)
class DefBlockEntry:
    """A single parsed `key: value` row from a Bikeshed def block, holding DOM nodes directly."""

    key: list[t.NodeT]
    val: list[t.NodeT]


def _parseToNodes(
    text: str,
    parseConfig: h.ParseConfig,
    *,
    startLine: int,
    context: t.ElementT,
) -> list[t.NodeT]:
    """Parse `text` with `parseConfig` and build a detached list of DOM nodes without an HTML round-trip."""
    frag = h.buildFragment(
        h.nodesFromHtml(text, parseConfig, startLine=startLine, closeElements=True, context=context),
    )
    return frag.childNodes(clear=True)


def _nodesText(nodes: t.Sequence[t.NodeT]) -> str:
    """Return the concatenated text content of a sequence of DOM nodes."""
    return "".join(n if isinstance(n, str) else n.textContent() for n in nodes)


def transformSimpleDef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform a `simpledef` datablock into a `<table class="def">`."""
    rows = parseDefBlock(data, "simpledef", el, doc, capitalizeKeys=False)
    table = el.transferAttributes(h.E.table())
    table.addClass("def")
    tbody = table.appendChild(h.E.tbody())
    for entry in rows.values():
        th = h.E.th({}, *entry.key, ":")
        td = h.E.td({}, *entry.val)
        tbody.appendChild(h.E.tr({}, th, td))
    return table


def transformPropdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform a `propdef` datablock into a CSS property definition table."""
    parsedAttrs = parseDefBlock(data, "propdef", el, doc)
    attrs: dict[str, str | None] = {}
    # Displays entries in the order specified in attrs,
    # then if there are any unknown parsedAttrs values,
    # they're displayed afterward in the order they were specified.
    # attrs with a value of None are required to be present in parsedAttrs;
    # attrs with any other value are optional, and use the specified value if not present in parsedAttrs
    table = el.transferAttributes(h.E.table())
    table.addClass("def")
    table.addClass("propdef")
    tbody = table.appendChild(h.E.tbody())

    if "Name" in parsedAttrs:
        table.set(
            "bs-link-for-hint",
            _nodesText(parsedAttrs["Name"].val).split(",", maxsplit=1)[0].strip(),
        )
    if table.hasClass("partial") or "New values" in parsedAttrs:
        attrs["Name"] = None
        attrs["New values"] = None
    elif table.hasClass("shorthand"):
        attrs["Name"] = None
        attrs["Value"] = None
        for defaultKey in [
            "Initial",
            "Applies to",
            "Inherited",
            "Percentages",
            "Computed value",
            "Animation type",
        ]:
            attrs[defaultKey] = _t("see individual properties")
        attrs["Canonical order"] = _t("per grammar")
    else:
        attrs["Name"] = None
        attrs["Value"] = None
        attrs["Initial"] = None
        attrs["Applies to"] = _t("all elements")
        attrs["Inherited"] = None
        attrs["Percentages"] = _t("n/a")
        attrs["Computed value"] = _t("as specified")
        attrs["Canonical order"] = _t("per grammar")
        attrs["Animation type"] = None
    if "Animatable" in parsedAttrs:
        animEntry = parsedAttrs.pop("Animatable")
        parsedAttrs["Animation type"] = DefBlockEntry(key=["Animation type"], val=animEntry.val)

    attrsToPrint = canonicalizeAttrs(parsedAttrs, attrs, "propdef", el)
    for key, entry in attrsToPrint:
        tr = tbody.appendChild(h.E.tr())
        th = h.E.th({}, *_displayKeyNodes(key, entry.key), ":")
        td = h.E.td({}, *entry.val)
        tr.appendChild(th, td)

        if key in ("Value", "New values"):
            tr.addClass("value")
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-values/#value-defs"}))
            td.addClass("prod")
        elif key == "Initial":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-cascade/#initial-values"}))
        elif key == "Inherited":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-cascade/#inherited-property"}))
        elif key == "Percentages":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-values/#percentages"}))
        elif key == "Computed value":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-cascade/#computed"}))
        elif key == "Animation type":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/web-animations/#animation-type"}))
        elif key == "Canonical order":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/cssom/#serializing-css-values"}))
        elif key == "Applies to":
            th.wrapContents(h.E.a({"href": "https://www.w3.org/TR/css-cascade/#applies-to"}))
            if (
                len(td.children) == 1
                and isinstance(td.children[0], str)
                and td.children[0].lower() in ("all elements", _t("all elements").lower())
            ):
                td.wrapContents(
                    h.E.a(
                        {
                            "href": "https://www.w3.org/TR/css-pseudo/#generated-content",
                            "title": _t("Includes ::before and ::after pseudo-elements."),
                        },
                    ),
                )
        elif key == "Logical property group":
            th.wrapContents(h.E.a({"href": "https://drafts.csswg.org/css-logical-1/#logical-property-group"}))
            td.wrapContents(h.E.a({"data-link-type": "property", "bs-okay-to-fail": ""}))

    return table


# TODO: Make these functions match transformPropdef's new structure


def transformDescdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform a `descdef` datablock into a CSS descriptor definition table."""
    parsedAttrs = parseDefBlock(data, "descdef", el, doc)
    table = el.transferAttributes(h.E.table())
    table.addClass("def")
    table.addClass("descdef")
    tbody = table.appendChild(h.E.tbody())

    if "For" in parsedAttrs:
        table.set("data-dfn-for", _nodesText(parsedAttrs["For"].val))
    if table.hasClass("partial") or "New values" in parsedAttrs:
        requiredKeys = ["Name", "For"]
    elif table.hasClass("mq"):
        requiredKeys = ["Name", "For", "Value"]
    else:
        requiredKeys = ["Name", "For", "Value", "Initial"]

    for key in requiredKeys:
        tr = tbody.appendChild(h.E.tr())
        entry = parsedAttrs.get(key)
        th = h.E.th({}, *(_displayKeyNodes(key, entry.key) if entry is not None else [_t(key)]), ":")
        td = h.E.td({}, *(entry.val if entry is not None else [_t("(no {key} specified)").format(key=_t(key))]))
        tr.appendChild(th, td)

        if key == "For":
            td.wrapContents(h.E.a({"data-link-type": "at-rule"}))
        elif key == "Value":
            td.addClass("prod")
        elif entry is not None:
            pass
        else:
            name = _nodesText(parsedAttrs["Name"].val) if "Name" in parsedAttrs else "(no Name specified)"
            m.die(f"The descdef for '{name}' is missing a '{key}' line", el=el)
    for key, entry in parsedAttrs.items():
        if key in requiredKeys:
            continue
        tr = tbody.appendChild(h.E.tr())
        th = h.E.th({}, *_displayKeyNodes(key, entry.key), ":")
        td = h.E.td({}, *entry.val)
        tr.appendChild(th, td)

    return table


def transformElementdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform an `elementdef` datablock into an element definition table."""
    parsedAttrs = parseDefBlock(data, "elementdef", el, doc)
    table = el.transferAttributes(h.E.table())
    table.addClass("def")
    table.addClass("elementdef")
    tbody = table.appendChild(h.E.tbody())

    attributeList = None
    if "Attribute groups" in parsedAttrs or "Attributes" in parsedAttrs:
        attributeList = h.E.ul()
        if "Attribute groups" in parsedAttrs:
            groups = [x.strip() for x in _nodesText(parsedAttrs["Attribute groups"].val).split(",")]
            for group in groups:
                attributeList.appendChild(
                    h.E.li(
                        {},
                        h.E.a({"data-link-type": "dfn", "bs-element-attr-group": ""}, group),
                    ),
                )
            del parsedAttrs["Attribute groups"]
        if "Attributes" in parsedAttrs:
            atts = [x.strip() for x in _nodesText(parsedAttrs["Attributes"].val).split(",")]
            dataFor = _nodesText(parsedAttrs["Name"].val) if "Name" in parsedAttrs else ""
            for att in atts:
                attributeList.appendChild(
                    h.E.li(
                        {},
                        h.E.a({"data-link-type": "element-attr", "bs-link-for": dataFor}, att),
                    ),
                )
        # Give a dummy value to signal that it was specified
        parsedAttrs["Attributes"] = DefBlockEntry(key=["Attributes"], val=[])

    attrs: dict[str, str | None] = {}
    attrs["Name"] = None
    attrs["Categories"] = None
    attrs["Contexts"] = None
    attrs["Content model"] = None
    attrs["Attributes"] = None
    attrs["Dom interfaces"] = None

    attrsToPrint = canonicalizeAttrs(parsedAttrs, attrs, "elementdef", el)
    for key, entry in attrsToPrint:
        tr = tbody.appendChild(h.E.tr())
        th = h.E.th({}, *_displayKeyNodes(key, entry.key), ":")
        if key == "Attributes":
            if attributeList is not None:
                td = h.E.td({}, attributeList)
            else:
                continue
        else:
            td = h.E.td({}, *entry.val)
        tr.appendChild(th, td)

        if key == "Name":
            td.replaceContents(wrapCommaList(td.textContent(), "dfn", "element"))
        elif key == "Categories":
            td.replaceContents(wrapCommaList(td.textContent(), "a", "dfn"))
        elif key == "Dom interfaces":
            th.replaceContents(_t("DOM Interfaces") + ":")
            td.replaceContents(wrapCommaList(td.textContent(), "a", "interface"))

    return table


def transformArgumentdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform an `argumentdef` datablock into a method argument definition table."""
    parsedAttrs = parseDefBlock(data, "argumentdef", el, doc, capitalizeKeys=False)
    table = el.transferAttributes(h.E.table())
    table.addClass("data")
    table.addClass("argumentdef")
    if table.hasAttr("for"):
        table.renameAttr("for", "data-dfn-for")
    if table.hasAttr("data-dfn-for"):
        forValue = table.get("data-dfn-for", "").strip()
        if "/" in forValue:
            interface, _, method = forValue.partition("/")
            interface = interface.strip()
            method = method.strip()
            if not interface or not method:
                m.die(
                    f"Argumentdef for='' values need to specify 'interface/method()' or 'method()'. Got '{forValue}'.",
                    el=el,
                )
                return None
        else:
            interface = ""
            method = forValue
            if not method:
                m.die("Argumentdef blocks need a non-empty for='interface/method()' attribute.", el=el)
                return None
    else:
        m.die("Argumentdef blocks need a for='interface/method()' attribute.", el=el)
        return None

    captionAttrs = {"data-link-type": "idl", "bs-lt": method, "bs-argumentdef-caption": ""}
    if interface:
        captionAttrs["bs-link-for"] = interface
    displayMethod = re.sub(r"^static\s+(?!\()", "", method)
    captionText = f"{interface}.{displayMethod}" if interface else displayMethod

    table.appendChild(
        h.E.caption(
            {},
            _t("Arguments for the "),
            h.E.a(captionAttrs, captionText),
            _t(" method."),
        ),
        h.E.thead(
            {},
            h.E.tr(
                {},
                h.E.th({}, _t("Parameter")),
                h.E.th({}, _t("Type")),
                h.E.th({"style": "text-align:center"}, _t("Nullable")),
                h.E.th({"style": "text-align:center"}, _t("Optional")),
                h.E.th(_t("Description")),
            ),
        ),
    )
    tbody = table.appendChild(h.E.tbody())

    for entry in parsedAttrs.values():
        tr = tbody.appendChild(h.E.tr())
        tr.appendChild(
            h.E.td({}, h.E.dfn({"data-dfn-type": "argument"}, *entry.key)),
            h.E.td(),
            h.E.td({"style": "text-align:center"}),
            h.E.td({"style": "text-align:center"}),
            h.E.td({}, *entry.val),
        )
    return table


def parseDefBlock(
    data: str,
    type: str,
    el: t.ElementT,
    doc: t.SpecT,
    capitalizeKeys: bool = True,
) -> dict[str, DefBlockEntry]:
    """Parse a `key: val` def block into an ordered mapping of parsed DOM node fragments."""
    # Concatenates values (with a newline) from lines with the same key
    vals: dict[str, _RawDefValue] = {}
    startLine = h.parseLineNumber(el) or 1
    lines = data.split("\n")
    if lines[0].strip() == "":
        lines = lines[1:]
        startLine += 1
    if lines and lines[-1].strip() == "":
        lines = lines[:-1]
    if not lines:
        return {}
    lastKey = None
    for lineNum, line in enumerate(lines, startLine):
        if "<!--" in line:
            commentMatch = re.match(r"(.*)<!--.*?-->(.*)", line)
            if not commentMatch:
                m.die(
                    f"Detected the start of a comment on a line, but couldn't find the end. Please remove the comment, or keep it on a single line:\n{line}",
                    lineNum=lineNum,
                )
                continue
            # Just pull the comment out, and continue
            line = commentMatch[1] + commentMatch[2]
            if line.strip() == "":
                # If the whole line was a comment, just ignore it.
                continue
        match = re.match(r"\s*([^:]+):\s*(\S.*)?", line)
        if match is None:
            if lastKey is not None and (line.strip() == "" or re.match(r"\s+", line)):
                key = lastKey
                val = line.strip()
            else:
                name = vals["Name"].text if "Name" in vals else "???"
                m.die(f"Incorrectly formatted {type} line for '{name}':\n{line}", lineNum=lineNum)
                continue
        else:
            key = match.group(1).strip()
            if capitalizeKeys:
                key = key.capitalize()
            lastKey = key
            val = (match.group(2) or "").strip()
        if key in vals:
            vals[key].text += "\n" + val
        else:
            vals[key] = _RawDefValue(lineNum, val)
    retVals: dict[str, DefBlockEntry] = {}
    keyConfig = h.ParseConfig.fromSpec(doc, "the line's key (before the colon)")
    valConfig = h.ParseConfig.fromSpec(doc, "the line's value (after the colon)")
    # `Value`/`New values` cells contain CSS value-definition grammar, so enable `inProd` shorthands.
    prodValConfig = replace(valConfig, inProd=True)
    for rawKey, rawVal in vals.items():
        lineNum = rawVal.lineNum
        val = rawVal.text
        keyNodes = _parseToNodes(rawKey, keyConfig, startLine=lineNum, context=el)
        # Prefer the post-parsed text (e.g. expanded text macros or unescaped entities) as the
        # canonical dict key when it parses to a single unique plain-text node.
        dictKey = (
            keyNodes[0]
            if len(keyNodes) == 1 and isinstance(keyNodes[0], str) and keyNodes[0] not in retVals
            else rawKey
        )
        if type in ("propdef", "descdef") and dictKey == "Name":
            nameNodes: list[h.ParserNode] = []
            reportedMarkup = False
            for node in h.nodesFromHtml(val, valConfig, startLine=lineNum, closeElements=True, context=el):
                if isinstance(node, h.parser.Text):
                    nameNodes.append(node)
                elif not reportedMarkup:
                    m.die(
                        f"'Name' key should contain just the property/descriptor name, or a comma-separated list. Found markup:\n  {val}",
                        lineNum=lineNum,
                    )
                    reportedMarkup = True
            valNodes = h.buildFragment(nameNodes).childNodes(clear=True)
        else:
            isProdVal = (type == "propdef" and dictKey in ("Value", "New values")) or (
                type == "descdef" and dictKey == "Value"
            )
            valNodes = _parseToNodes(
                val,
                prodValConfig if isProdVal else valConfig,
                startLine=lineNum,
                context=el,
            )
        retVals[dictKey] = DefBlockEntry(key=keyNodes, val=valNodes)
    return retVals


def wrapCommaList(text: str, tagName: str, type: str) -> list[t.NodeT]:
    """Wrap each term in a comma-separated list in a `<dfn>` or `<a>` element of the given type."""
    ret: list[t.NodeT] = []
    for term in [x.strip() for x in text.split(",")]:
        typeAttr = "data-dfn-type" if tagName == "dfn" else "data-link-type"
        ret.append(h.createElement(tagName, {typeAttr: type}, term))
        ret.append(", ")
    # Drop the trailing comma
    return ret[:-1]


def canonicalizeAttrs(
    parsedAttrs: dict[str, DefBlockEntry],
    attrs: dict[str, str | None],
    type: str,
    el: t.ElementT,
) -> list[tuple[str, DefBlockEntry]]:
    """Order `parsedAttrs` per `attrs`, checking required keys (`None`) and applying defaults."""
    attrsToPrint: list[tuple[str, DefBlockEntry]] = []
    for key, defaultVal in attrs.items():
        if key in parsedAttrs:
            # Key was provided
            attrsToPrint.append((key, parsedAttrs[key]))
            continue
        elif defaultVal is None:
            # Required key, not provided
            if "Name" in parsedAttrs:
                m.die(
                    f"The {type} block for '{_nodesText(parsedAttrs['Name'].val)}' is missing a '{key}' line.",
                    el=el,
                )
            else:
                m.die(f"The {type} block is missing a '{key}' line.", el=el)
            continue
        else:
            # Optional key, just use default
            attrsToPrint.append((key, DefBlockEntry(key=[key], val=[defaultVal] if defaultVal else [])))
    for key, entry in parsedAttrs.items():
        # Find any "custom" provided keys
        if key not in attrs:
            attrsToPrint.append((key, entry))
    return attrsToPrint


def fixManualDefTables(doc: t.SpecT) -> None:
    """Wrap name cells in manually written `propdef`/`descdef`/`elementdef` tables with `<dfn>`/`<a>`."""
    # Def tables generated via datablocks are guaranteed correct,
    # but manually-written ones often don't link up the names in the first row.
    for table in h.findByClass(doc, "propdef", "descdef", "elementdef"):
        if table.tag != "table":
            continue
        if table.hasClass("partial"):
            tag = "a"
            attr = "data-link-type"
        else:
            tag = "dfn"
            attr = "data-dfn-type"
        if table.hasClass("propdef"):
            type = "property"
        elif table.hasClass("descdef"):
            type = "descriptor"
        elif table.hasClass("elementdef"):
            type = "element"
        cell = None
        for tr in table.iterElements("tr"):
            if tr.parent is not None and tr.parent.firstChildElement() is tr:
                rowCells = tr.elementChildren()
                if len(rowCells) >= 2:
                    cell = rowCells[1]
                    break
        if cell is not None:
            names = [x.strip() for x in cell.textContent().split(",")]
            newContents = list(config.intersperse((h.createElement(tag, {attr: type}, name) for name in names), ", "))
            cell.replaceContents(newContents)


def formatElementdefTables(doc: t.SpecT) -> None:
    """Expand `bs-element-attr-group` placeholders inside `elementdef` tables into `<details>` lists."""
    for table in h.findByClass(doc, "elementdef"):
        if table.tag != "table":
            continue
        elements: list[t.ElementT] = []
        for tr in table.iterElements("tr"):
            if tr.parent is not None and tr.parent.firstChildElement() is tr:
                elements.extend(tr.iterElements("dfn"))
        elementsFor = " ".join(x.textContent() for x in elements)
        for el in table.iterElements("a"):
            if el.rareBs is None or "bs-element-attr-group" not in el.rareBs:
                continue
            groupName = el.textContent().strip()
            groupAttrs = sorted(
                doc.refs.queryAllRefs(linkType="element-attr", linkFor=groupName),
                key=lambda x: x.text,
            )
            if len(groupAttrs) == 0:
                m.die(
                    f"The element-attr group '{groupName}' doesn't have any attributes defined for it.",
                    el=el,
                )
                continue
            el.tag = "details"
            el.clearContents()
            el.removeAttr("data-link-type")
            ul = el.appendChild(h.E.summary(h.E.a({"data-link-type": "dfn"}, groupName)), h.E.ul())
            for ref in groupAttrs:
                id = "element-attrdef-" + config.simplifyText(elements[0].textContent()) + "-" + ref.text
                ul.appendChild(
                    h.E.li(
                        h.E.dfn(
                            {
                                "id": h.safeID(doc, id),
                                "for": elementsFor,
                                "data-dfn-type": "element-attr",
                            },
                            h.E.a(
                                {"data-link-type": "element-attr", "for": groupName},
                                ref.text.strip(),
                            ),
                        ),
                    ),
                )


def _updateArgumentdefCaption(table: t.ElementT, method: Construct) -> None:
    """Point a generated `argumentdef` caption link at the resolved canonical method."""
    interfaceName = method.parent.name if method.parent is not None else None
    linkingTexts = method.linkingTexts
    if not interfaceName or not linkingTexts:
        return
    for child in table.elementChildren():
        if child.tag != "caption":
            continue
        for link in child.iterElements("a"):
            if not link.hasAttr("bs-argumentdef-caption"):
                continue
            link.removeAttr("bs-argumentdef-caption")
            hadInterface = bool(link.get("bs-link-for"))
            link.set("bs-link-for", interfaceName)
            if link.get("bs-lt") not in linkingTexts:
                # Prefer methodName (`constructor(...)` for constructors) so a constructor caption
                # won't collide with a same-named `method` <dfn> under `data-link-type="idl"`,
                # as long as it remains a valid linking text (clashing static methods omit bare names).
                methodName = method.methodName
                link.set("bs-lt", methodName if methodName in linkingTexts else linkingTexts[0])
            if not hadInterface:
                label = link.textContent()
                if not label.startswith((f"{interfaceName}.", f"{interfaceName}(")):
                    link.replaceContents([f"{interfaceName}.{label}"])
            return


def formatArgumentdefTables(doc: t.SpecT) -> None:
    """Resolve `data-dfn-for` and populate Type/Nullable/Optional columns in `argumentdef` tables."""
    for table in h.findByClass(doc, "argumentdef"):
        if table.tag != "table":
            continue
        forMethod = table.get("data-dfn-for", "")
        if not forMethod:
            continue
        resolved = idl.resolveArgumentMethod(doc, forMethod, el=table, requireMatch=True)
        if resolved is None:
            continue
        method, forList = resolved
        if forList:
            table.set("data-dfn-for", ", ".join(forList))
        _updateArgumentdefCaption(table, method)
        tbodyRows = [tr for tbody in table.iterElements("tbody") for tr in tbody.elementChildren() if tr.tag == "tr"]
        for i, tr in enumerate(tbodyRows):
            tds = list(tr.iterElements("td"))
            try:
                argCell, typeCell, nullCell, optCell, _ = tds
            except ValueError:
                m.die(
                    f"In the argumentdef table for '{method.fullName}', row {i} is misformatted, with {len(tds)} cells instead of 5.",
                    el=table,
                )
                continue
            argName = argCell.textContent().strip()
            arg = method.findArgument(argName)
            if arg is not None:
                typeCell.appendChild(idl.nodesFromType(arg.type))
                if arg.type.nullable:
                    nullCell.appendChild(h.E.span({"class": "yes"}, "✔"))
                else:
                    nullCell.appendChild(h.E.span({"class": "no"}, "✘"))
                if arg.optional:
                    optCell.appendChild(h.E.span({"class": "yes"}, "✔"))
                else:
                    optCell.appendChild(h.E.span({"class": "no"}, "✘"))
            else:
                m.die(
                    f"Can't find the '{argName}' argument of method '{method.fullName}' in the argumentdef block.",
                    el=table,
                )
                continue
