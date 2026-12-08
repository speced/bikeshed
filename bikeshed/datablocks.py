# pylint: disable=unused-argument
from __future__ import annotations

import io
import re
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field, replace

from . import biblio, config, h, idl, printjson, railroadparser, refs, t
from . import messages as m
from .highlight import grammarmanager

if t.TYPE_CHECKING:
    InfoTreeT: t.TypeAlias = list[defaultdict[str, list[str]]]

    class TransformFuncT(t.Protocol):
        def __call__(
            self,
            data: str,
            el: t.ElementT,
            doc: t.SpecT,
        ) -> t.ElementT | None: ...


@dataclass(slots=True)
class _TextSlot:
    """A single string child in `parent.children[childIdx]` split on newlines for in-place editing."""

    parent: t.ElementT
    childIdx: int
    # Setting a part to "" clears its text while keeping the newline; None removes the line break too.
    parts: list[str | None]


class _TextSegment(t.NamedTuple):
    slot: _TextSlot
    partIdx: int


@dataclass(slots=True)
class _DomLine:
    """One logical line spanning one or more text slots and tags inside an element."""

    hasOpenTag: bool = False
    hasCloseTag: bool = False
    segments: list[_TextSegment] = field(default_factory=list)
    # First text segment on the line if no tag preceded it; None means the line starts with a tag (indent 0).
    leadingSegment: _TextSegment | None = None


@dataclass(slots=True)
class _RawDefValue:
    lineNum: int
    text: str


_LEADING_INDENT_RE = re.compile(r"([ \t]+)(.*)")


def _applyDataBlock(
    doc: t.SpecT,
    el: t.ElementT,
    blockType: str,
    customOpaqueElements: frozenset[str],
    atomicTags: frozenset[str],
) -> None:
    el.removeAttr("bs-datablock-type")
    transform = _BLOCK_TYPES.get(blockType)
    if transform is None:
        m.die(f"Unknown datablock type '{blockType}'.", el=el)
        return
    blockData = el.children[0] if el.children and isinstance(el.children[0], str) else ""
    newEl = transform(blockData, el, doc)
    if newEl is not None:
        el.replaceWith(newEl)
        _transformDataBlocksInSubtree(doc, newEl, customOpaqueElements, atomicTags)
    else:
        el.remove()


def _isDedentableOpaque(el: t.ElementT, customOpaqueElements: frozenset[str]) -> bool:
    if el.tag in customOpaqueElements:
        return True
    # Dedent block-level/custom `bs-opaque` elements (like `<div bs-opaque>`),
    # skipping default opaque tags (`<pre>` uses `transformPre`; `<script>`/`<style>` stay raw)
    # and inline `bs-opaque` elements (such as backtick `<code>`, `<<prod>>` `<a>`, or `<span bs-opaque>`).
    return (
        el.tag not in h.DEFAULT_OPAQUE_ELEMENTS
        and el.tag not in h.INLINE_ELEMENTS
        and el.rareBs is not None
        and "bs-opaque" in el.rareBs
    )


def transformDataBlocks(doc: t.SpecT, tree: t.SpecT | t.ElementT) -> None:
    root = tree if h.isElement(tree) else tree.document
    customOpaqueElements = frozenset(doc.md.opaqueElements) - h.DEFAULT_OPAQUE_ELEMENTS
    atomicTags = h.DEFAULT_OPAQUE_ELEMENTS | customOpaqueElements

    idx = root.index
    if idx is not None and root is idx.root:
        candidates: dict[t.ElementT, None] = {}
        if b := idx.byBs.get("bs-datablock-type"):
            candidates.update(b)
        if b := idx.byTag.get("pre"):
            candidates.update(b)
        for tag in customOpaqueElements:
            if b := idx.byTag.get(tag):
                candidates.update(b)
        if b := idx.byBs.get("bs-opaque"):
            for el in b:
                if el.tag not in h.DEFAULT_OPAQUE_ELEMENTS and el.tag not in h.INLINE_ELEMENTS:
                    candidates[el] = None
        for el in idx.sortInDocumentOrder(candidates):
            if el.index is None or el is root:
                continue
            blockType = el.get("bs-datablock-type")
            if blockType is not None:
                _applyDataBlock(doc, el, blockType, customOpaqueElements, atomicTags)
            elif el.tag == "pre":
                transformPre(el, atomicTags)
            elif _isDedentableOpaque(el, customOpaqueElements):
                transformOpaque(el, atomicTags)
        return

    _transformDataBlocksInSubtree(doc, root, customOpaqueElements, atomicTags)


def _transformDataBlocksInSubtree(
    doc: t.SpecT,
    parent: t.ElementT,
    customOpaqueElements: frozenset[str],
    atomicTags: frozenset[str],
) -> None:
    for el in parent.elementChildren():
        blockType = el.get("bs-datablock-type")
        if blockType is not None:
            _applyDataBlock(doc, el, blockType, customOpaqueElements, atomicTags)
        else:
            if el.tag == "pre":
                transformPre(el, atomicTags)
            elif _isDedentableOpaque(el, customOpaqueElements):
                transformOpaque(el, atomicTags)
            _transformDataBlocksInSubtree(doc, el, customOpaqueElements, atomicTags)


def transformPre(el: t.ElementT, atomicTags: frozenset[str]) -> None:
    # Removes empty initial lines and shared indent, treating a leading `<code>` wrapper as
    # transparent (and dropping trailing whitespace after `</code>`, which is safe to pop directly
    # from `el.children` because text nodes are not tracked in DocumentIndex or sibling links).
    children = el.children
    unwrapOuterCode = (
        bool(children)
        and h.isElement(children[0])
        and children[0].tag == "code"
        and not children[0].hasAttr("bs-opaque")
    )
    if (
        unwrapOuterCode
        and len(children) >= 2
        and isinstance(children[-1], str)
        and children[-1].isspace()
        and h.isElement(children[-2])
        and children[-2].tag == "code"
    ):
        children.pop()
    lineNumAdjustment = dedentElement(
        el,
        stripLeadingBlankLines=True,
        atomicTags=atomicTags,
        unwrapOuterCode=unwrapOuterCode,
    )
    if lineNumAdjustment:
        el.set("bs-line-number-content-adjustment", str(lineNumAdjustment))


def transformOpaque(el: t.ElementT, atomicTags: frozenset[str]) -> None:
    # Just removes indent, nothing else.
    dedentElement(el, stripLeadingBlankLines=False, atomicTags=atomicTags)


def dedentElement(
    el: t.ElementT,
    *,
    stripLeadingBlankLines: bool,
    atomicTags: frozenset[str],
    unwrapOuterCode: bool = False,
    tabSize: int = 2,
) -> int:
    """
    Dedents `el` in place on the DOM without serializing/reparsing HTML.
    Optionally strips leading blank lines (returning the count removed),
    expands leading tabs to `tabSize` spaces (2 by historical Bikeshed `<pre>` convention),
    and removes the smallest shared indent.
    """
    # Fast path when `el` contains only plain text (no child elements).
    children = el.children
    if not children:
        return 0
    if len(children) == 1 and isinstance(children[0], str):
        lines = children[0].split("\n")
        lineNumAdjustment = 0
        if stripLeadingBlankLines:
            while lineNumAdjustment < len(lines) and lines[lineNumAdjustment].strip() == "":
                lineNumAdjustment += 1
            if lineNumAdjustment:
                lines = lines[lineNumAdjustment:]
        lines = removeIndent(lines, tabSize)
        joined = "\n".join(lines) if lines else ""
        if joined:
            children[0] = joined
        else:
            children.clear()
        return lineNumAdjustment

    # Walk the DOM in document order to map text children onto logical lines.
    slots: list[_TextSlot] = []
    domLines: list[_DomLine] = [_DomLine()]

    def addTextSlot(parent: t.ElementT, childIdx: int, text: str) -> None:
        if not text:
            return
        parts: list[str | None] = list(text.split("\n"))
        slot = _TextSlot(parent, childIdx, parts)
        slots.append(slot)
        curLine = domLines[-1]
        firstSeg = _TextSegment(slot, 0)
        curLine.segments.append(firstSeg)
        if not curLine.hasOpenTag and not curLine.hasCloseTag and curLine.leadingSegment is None:
            curLine.leadingSegment = firstSeg
        for partIdx in range(1, len(parts)):
            seg = _TextSegment(slot, partIdx)
            domLines.append(
                _DomLine(
                    segments=[seg],
                    leadingSegment=seg,
                ),
            )

    def walk(node: t.ElementT, *, skipFirstOpenTag: bool = False) -> None:
        seenElement = False
        for childIdx, child in enumerate(node.children):
            if isinstance(child, str):
                addTextSlot(node, childIdx, child)
                continue
            # When unwrapping `<pre><code>...`, treat the first `<code>` open tag as transparent
            # on line 0 so leading blank lines and indentation inside `<code>` are handled normally.
            if not (skipFirstOpenTag and not seenElement):
                domLines[-1].hasOpenTag = True
            seenElement = True
            # Skip recursing into nested opaque/datablock elements; they are dedented on their own visit.
            if (
                child.tag not in atomicTags
                and not child.hasAttr("bs-datablock-type")
                and not child.hasAttr("bs-opaque")
            ):
                walk(child)
                domLines[-1].hasCloseTag = True

    walk(el, skipFirstOpenTag=unwrapOuterCode)

    def isBlankLine(line: _DomLine, *, isLast: bool = False) -> bool:
        if line.hasOpenTag:
            return False
        # Allow closing-tag-only final lines (e.g. `  </code></pre>`) to be treated as blank
        # so their trailing indent doesn't lower the shared indent for the whole block.
        if line.hasCloseTag and not isLast:
            return False
        for slot, idx in line.segments:
            part = slot.parts[idx]
            if part is not None and part.strip() != "":
                return False
        return True

    # Drop leading blank lines (removing both text and newlines via None).
    lastIdx = len(domLines) - 1
    lineNumAdjustment = 0
    startIdx = 0
    if stripLeadingBlankLines:
        while startIdx < len(domLines) and isBlankLine(domLines[startIdx], isLast=(startIdx == lastIdx)):
            for slot, idx in domLines[startIdx].segments:
                slot.parts[idx] = None
            lineNumAdjustment += 1
            startIdx += 1

    # Measure minimum shared indent across non-blank lines (expanding leading tabs to `tabSize` spaces),
    # and clear stray whitespace on blank lines while preserving their newlines.
    minIndentSize: int | None = None
    nonBlankLines: list[_DomLine] = []
    for lineIdx in range(startIdx, len(domLines)):
        line = domLines[lineIdx]
        if isBlankLine(line, isLast=(lineIdx == lastIdx)):
            for slot, idx in line.segments:
                slot.parts[idx] = ""
            continue
        nonBlankLines.append(line)
        if line.leadingSegment is None:
            minIndentSize = 0
            continue
        slot, idx = line.leadingSegment
        part = slot.parts[idx]
        assert part is not None
        match = _LEADING_INDENT_RE.match(part)
        if not match:
            minIndentSize = 0
            continue
        indent = match[1]
        if "\t" in indent:
            indent = indent.replace("\t", " " * tabSize)
            slot.parts[idx] = indent + match[2]
        minIndentSize = len(indent) if minIndentSize is None else min(minIndentSize, len(indent))

    # Strip the shared indent from each non-blank line's leading text segment.
    if minIndentSize is not None and minIndentSize > 0:
        minIndent = " " * minIndentSize
        for line in nonBlankLines:
            if line.leadingSegment is None:
                continue
            slot, idx = line.leadingSegment
            part = slot.parts[idx]
            if part is not None and part.startswith(minIndent):
                slot.parts[idx] = part[minIndentSize:]

    # Rejoin each text slot and write it back to its `parent.children[childIdx]`.
    parentsWithEmpties: dict[t.ElementT, None] = {}
    for slot in slots:
        newText = "\n".join(p for p in slot.parts if p is not None)
        slot.parent.children[slot.childIdx] = newText
        if newText == "":
            parentsWithEmpties[slot.parent] = None
    for parent in parentsWithEmpties:
        parent.children = [c for c in parent.children if c != ""]

    return lineNumAdjustment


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
    parsedAttrs = parseDefBlock(data, "propdef", el, doc)
    attrs: OrderedDict[str, str | None] = OrderedDict()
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
            attrs[defaultKey] = "see individual properties"
        attrs["Canonical order"] = "per grammar"
    else:
        attrs["Name"] = None
        attrs["Value"] = None
        attrs["Initial"] = None
        attrs["Applies to"] = "all elements"
        attrs["Inherited"] = None
        attrs["Percentages"] = "n/a"
        attrs["Computed value"] = "as specified"
        attrs["Canonical order"] = "per grammar"
        attrs["Animation type"] = None
    if "Animatable" in parsedAttrs:
        animEntry = parsedAttrs.pop("Animatable")
        parsedAttrs["Animation type"] = DefBlockEntry(key=["Animation type"], val=animEntry.val)

    attrsToPrint = canonicalizeAttrs(parsedAttrs, attrs, "propdef", el)
    for key, entry in attrsToPrint:
        tr = tbody.appendChild(h.E.tr())
        th = h.E.th({}, *entry.key, ":")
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
            if len(td.children) == 1 and isinstance(td.children[0], str) and td.children[0].lower() == "all elements":
                td.wrapContents(
                    h.E.a(
                        {
                            "href": "https://www.w3.org/TR/css-pseudo/#generated-content",
                            "title": "Includes ::before and ::after pseudo-elements.",
                        },
                    ),
                )
        elif key == "Logical property group":
            th.wrapContents(h.E.a({"href": "https://drafts.csswg.org/css-logical-1/#logical-property-group"}))
            td.wrapContents(h.E.a({"data-link-type": "property", "bs-okay-to-fail": ""}))

    return table


# TODO: Make these functions match transformPropdef's new structure


def transformDescdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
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
        th = h.E.th({}, *(entry.key if entry is not None else [key]), ":")
        td = h.E.td({}, *(entry.val if entry is not None else [f"(no {key} specified)"]))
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
        th = h.E.th({}, *entry.key, ":")
        td = h.E.td({}, *entry.val)
        tr.appendChild(th, td)

    return table


def transformElementdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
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

    attrs: OrderedDict[str, str | None] = OrderedDict()
    attrs["Name"] = None
    attrs["Categories"] = None
    attrs["Contexts"] = None
    attrs["Content model"] = None
    attrs["Attributes"] = None
    attrs["Dom interfaces"] = None

    attrsToPrint = canonicalizeAttrs(parsedAttrs, attrs, "elementdef", el)
    for key, entry in attrsToPrint:
        tr = tbody.appendChild(h.E.tr())
        th = h.E.th({}, *entry.key, ":")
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
            th.replaceContents("DOM Interfaces:")
            td.replaceContents(wrapCommaList(td.textContent(), "a", "interface"))

    return table


def transformArgumentdef(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    parsedAttrs = parseDefBlock(data, "argumentdef", el, doc, capitalizeKeys=False)
    table = el.transferAttributes(h.E.table())
    table.addClass("data")
    table.addClass("argumentdef")
    if table.hasAttr("for"):
        table.renameAttr("for", "data-dfn-for")
    if table.hasAttr("data-dfn-for"):
        forValue = table.get("data-dfn-for", "")
        interface, _, method = forValue.partition("/")
        interface = interface.strip()
        method = method.strip()
        if not interface or not method:
            m.die(f"Argumentdef for='' values need to specify 'interface/method()'. Got '{forValue}'.", el=el)
            return None
    else:
        m.die("Argumentdef blocks need a for='interface/method()' attribute.", el=el)
        return None

    table.appendChild(
        h.E.caption(
            {},
            "Arguments for the ",
            h.E.a(
                {"data-link-type": "idl", "bs-lt": method, "bs-link-for": interface},
                f"{interface}.{method}",
            ),
            " method.",
        ),
        h.E.thead(
            {},
            h.E.tr(
                {},
                h.E.th({}, "Parameter"),
                h.E.th({}, "Type"),
                h.E.th({"style": "text-align:center"}, "Nullable"),
                h.E.th({"style": "text-align:center"}, "Optional"),
                h.E.th("Description"),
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
) -> OrderedDict[str, DefBlockEntry]:
    # Parses a 'def block' (lines of key:val pairs)
    # Returns an OrderedDict mapping keys to parsed DOM node fragments.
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
        return OrderedDict()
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
    retVals: OrderedDict[str, DefBlockEntry] = OrderedDict()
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
            for node in h.nodesFromHtml(val, valConfig, startLine=lineNum, closeElements=True, context=el):
                if isinstance(node, h.parser.Text):
                    nameNodes.append(node)
                else:
                    m.die(
                        f"'Name' key should contain just the property/descriptor name, or a comma-separated list. Found markup:\n  {val}",
                        lineNum=lineNum,
                    )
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
    # Takes a comma-separated list of terms,
    # and wraps each term in a dfn or link of the specified type.
    ret: list[t.NodeT] = []
    for term in [x.strip() for x in text.split(",")]:
        typeAttr = "data-dfn-type" if tagName == "dfn" else "data-link-type"
        ret.append(h.createElement(tagName, {typeAttr: type}, term))
        ret.append(", ")
    # Drop the trailing comma
    return ret[:-1]


def canonicalizeAttrs(
    parsedAttrs: OrderedDict[str, DefBlockEntry],
    attrs: OrderedDict[str, str | None],
    type: str,
    el: t.ElementT,
) -> list[tuple[str, DefBlockEntry]]:
    # Processes and re-orders parsedAttrs.
    # attrs specifies the keys that are required (with a value of None)
    # and optional (with a non-None default value).
    # The order of attrs keys is also respected,
    # with any additional keys in parsedAttrs put at the end.
    # Returns a list of (key, DefBlockEntry) tuples, in the desired order.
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


def transformRailroad(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    ret = el.transferAttributes(h.E.div())
    ret.addClass("railroad")
    lines = data.split("\n")
    if lines[0].strip() == "":
        lines = lines[1:]
    if lines and lines[-1].strip() == "":
        lines = lines[:-1]
    data = "\n".join(lines)
    diagram = railroadparser.parse(data, el=el)
    if diagram:
        doc.extraJC.addRailroad()
        temp = io.StringIO()
        diagram.writeSvg(temp.write)
        elLine = h.approximateLineNumber(el)
        railroadContext = f"railroad diagram (at line {elLine})" if elLine else "railroad diagram"
        return h.parseInto(ret, temp.getvalue(), context=railroadContext)
    return None


def transformBiblio(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    storage: t.BiblioStorageT = defaultdict(list)
    biblio.processSpecrefBiblioFile(data, storage, order=1)
    for k, vs in storage.items():
        doc.refs.biblioKeys.add(k)
        doc.refs.biblios[k].extend(vs)
    return None


def transformAnchors(data: str, el: t.ElementT | None, doc: t.SpecT) -> t.ElementT | None:
    lineNum = h.parseLineNumber(el) if el is not None else 1
    anchors = parseInfoTree(data.split("\n"), lineNum)
    processAnchors(anchors, doc, lineNum)
    return None


def processAnchors(anchors: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    for anchor in anchors:
        if "type" not in anchor or len(anchor["type"]) != 1:
            m.die(f"Each anchor needs exactly one type. Got:\n{printjson.printjson(anchor)}", lineNum=lineNum)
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
        aType = anchor["type"][0].lower()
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
    lineNum = h.parseLineNumber(el) if el is not None else 1
    lds = parseInfoTree(data.split("\n"), lineNum)
    processLinkDefaults(lds, doc, lineNum)
    return None


def processLinkDefaults(lds: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
    for ld in lds:
        if len(ld.get("type", [])) != 1:
            m.die(f"Every link default needs exactly one type. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        type = ld["type"][0]

        if len(ld.get("spec", [])) != 1:
            m.die(f"Every link default needs exactly one spec. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        spec = ld["spec"][0]

        if len(ld.get("text", [])) != 1:
            m.die(f"Every link default needs exactly one text. Got:\n{printjson.printjson(ld)}", lineNum=lineNum)
            continue

        text = ld["text"][0]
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
    lineNum = h.parseLineNumber(el) if el is not None else 1
    specs = parseInfoTree(data.split("\n"), lineNum)
    processIgnoredSpecs(specs, doc, lineNum)
    return None


def processIgnoredSpecs(specs: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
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
    # More generic InfoTree system.
    # A <pre class=info> can contain any of the InfoTree collections,
    # identified by an 'info' line.
    lineNum = h.parseLineNumber(el) if el is not None else 1
    infos = parseInfoTree(data.split("\n"), lineNum)
    processInfo(infos, doc, lineNum)
    return None


def processInfo(infos: InfoTreeT, doc: t.SpecT, lineNum: int | None = None) -> None:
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
    data = data.strip()
    try:
        grammar = grammarmanager.parseGrammarText(data)
    except Exception as e:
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


_BLOCK_TYPES: dict[str, TransformFuncT] = {
    "simpledef": transformSimpleDef,
    "propdef": transformPropdef,
    "descdef": transformDescdef,
    "elementdef": transformElementdef,
    "argumentdef": transformArgumentdef,
    "railroad": transformRailroad,
    "biblio": transformBiblio,
    "anchors": transformAnchors,
    "link-defaults": transformLinkDefaults,
    "ignored-specs": transformIgnoredSpecs,
    "info": transformInfo,
    "highlight-grammar": transformHighlightGrammar,
    "include": transformInclude,
    "include-code": transformIncludeCode,
    "include-raw": transformIncludeRaw,
}


def parseInfoTree(lines: list[str], lineNum: int | None = 0) -> InfoTreeT:
    # Parses sets of info, which can be arranged into trees.
    # Each info is a set of key/value pairs, semicolon-separated:
    # key1: val1; key2: val2; key3: val3
    # Intead of semicolon-separating, pieces can be nested with higher indentation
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
    # removes comments from a line
    for i in range(len(lines)):
        while match := re.search(r"(.*)(<!--.*?-->)(.*)", lines[i]):
            lines[i] = match[1] + match[3]
    return lines


def removeIndent(lines: list[str], tabSize: int) -> list[str]:
    # Finds the smallest indent from non-WS lines,
    # and removes it from all lines.
    minIndentSize: int | None = None
    for i, line in enumerate(lines):
        if line.strip() == "":
            lines[i] = ""
            continue
        match = _LEADING_INDENT_RE.match(line)
        if not match:
            minIndentSize = 0
            continue
        indent = match[1]
        if "\t" in indent:
            indent = indent.replace("\t", " " * tabSize)
            lines[i] = indent + match[2]
        indentSize = len(indent)
        minIndentSize = indentSize if minIndentSize is None else min(minIndentSize, indentSize)
    if minIndentSize is None or minIndentSize == 0:
        # nothing to remove
        return lines
    minIndent = " " * minIndentSize
    for i, line in enumerate(lines):
        if line.startswith(minIndent):
            lines[i] = line[minIndentSize:]
    return lines


def fixManualDefTables(doc: t.SpecT) -> None:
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


def formatArgumentdefTables(doc: t.SpecT) -> None:
    for table in h.findByClass(doc, "argumentdef"):
        if table.tag != "table":
            continue
        forMethod = table.get("data-dfn-for", "")
        if not forMethod:
            continue
        methods = doc.widl.findMethods(forMethod, ui=idl.IDLUI.fromEl(table))
        if len(methods) > 1:
            methodOptions = "\n".join("  " + method.fullName for method in methods if method.fullName)
            m.die(
                f"Multiple methods matching the argument signature '{forMethod}'. Switch to one of the following to disambiguate:\n{methodOptions}",
                el=table,
            )
            continue
        elif not methods:
            m.die(f"Can't find method '{forMethod}'.", el=table)
            continue
        else:
            method = methods[0]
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
