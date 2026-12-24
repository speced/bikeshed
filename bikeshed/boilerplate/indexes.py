"""Generated index and back-matter sections: term indexes, property index, IDL/CDDL indexes, references, and issues."""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict

from .. import config, dfnpanels, h, t
from .. import messages as m
from .. import refs as r
from ..datablocks.defs import CANONICAL_DEF_KEYS
from ..translate import _t
from .core import getFillContainer


@dataclasses.dataclass
class IndexTerm:
    url: str
    disambiguator: str
    label: str | None = None


class CDDLModule(t.NamedTuple):
    id: str
    names: list[str]


def formatBiblioTerm(linkText: str) -> str:
    """
    If the term is all uppercase, leave it like that.
    If it's all lowercase, uppercase it.
    If it's mixed case, leave it like that.
    """
    if linkText.islower():
        return linkText.upper()
    return linkText


def addIndexSection(doc: t.SpecT) -> None:
    """Generate the Index section for locally and externally defined terms."""
    hasLocalDfns = h.hasDfns(doc)
    hasExternalDfns = doc.externalRefsUsed.hasRefs()
    if not hasLocalDfns and not hasExternalDfns:
        return

    container = getFillContainer("index", doc=doc, default=True)
    if container is None:
        return
    container.appendChild(h.E.h2({"class": "no-num no-ref", "id": h.safeID(doc, "index")}, _t("Index")))

    if hasLocalDfns:
        addIndexOfLocallyDefinedTerms(doc, container)

    if hasExternalDfns:
        addIndexOfExternallyDefinedTerms(doc, container)


def addIndexOfLocallyDefinedTerms(doc: t.SpecT, container: t.ElementT) -> None:
    """Append the 'Terms defined by this specification' subsection to `container`."""
    container.appendChild(
        h.E.h3(
            {"class": "no-num no-ref", "id": h.safeID(doc, "index-defined-here")},
            _t("Terms defined by this specification"),
        ),
    )

    indexEntries = defaultdict(list)
    for el in h.findDfns(doc):
        dfnID = el.get("id")
        dfnType = el.get("data-dfn-type")
        if dfnID is None or dfnType is None:
            continue
        linkTexts = h.linkTextsFromElement(el)
        headingLevel = h.headingLevelOfElement(el) or _t("Unnumbered section")
        if dfnType == "argument":
            # Don't generate index entries for arguments.
            continue
        if el.get("data-dfn-for") is not None:
            disamb = _t("{type} for {forVals}").format(
                type=dfnType,
                forVals=", ".join(config.splitForValues(el.get("data-dfn-for", ""))),
            )
        elif dfnType == "dfn":
            disamb = _t("definition of")
        else:
            disamb = "({})".format(dfnType)

        for linkText in linkTexts:
            entry = IndexTerm(
                url="#" + dfnID,
                label="§\u202f" + headingLevel,
                disambiguator=disamb,
            )
            indexEntries[linkText].append(entry)

    # Now print the indexes
    indexHTML = htmlFromIndexTerms(indexEntries)
    container.appendChild(indexHTML, allowEmpty=True)


def disambiguator(ref: r.Ref, types: set[str] | None, specs: list[str] | None) -> str:
    """Build a human-readable disambiguator label for an index entry."""
    disambInfo = []
    if types is None or len(types) > 1:
        disambInfo.append(ref.type)
    if specs is None or len(specs) > 1:
        disambInfo.append(_t("in {spec}").format(spec=ref.spec))
    if ref.for_:
        disambInfo.append(_t("for {forVals}").format(forVals=", ".join(x.strip() for x in ref.for_)))
    return ", ".join(disambInfo)


def addExplicitIndexes(doc: t.SpecT) -> None:
    """Expand explicit `<index spec="...">` elements with filtered cross-reference lists."""
    for el in h.findByTag(doc, "index"):
        status = el.get("status")
        if status == "ED":
            status = "current"
        elif status == "TR":
            status = "snapshot"
        if status and status not in config.specStatuses:
            m.die(
                f"<index> has unknown value '{status}' for status. Must be {config.englishFromList(sorted(config.specStatuses))}.",
                el=el,
            )
            continue

        if el.get("type"):
            elTypes = {x.strip() for x in el.get("type", "").split(",")}
            for elType in sorted(elTypes):
                if elType not in config.dfnTypes:
                    m.die(
                        f"Unknown type value '{elType}' on <index>.",
                        el=el,
                    )
                    elTypes.remove(elType)
        else:
            elTypes = None

        if el.get("spec"):
            specs = sorted({x.strip() for x in el.get("spec", "").split(",")})
            for s in list(specs):
                if s not in doc.refs.specs:
                    m.die(f"Unknown spec name '{s}' on <index>.", el=el)
                    specs.remove(s)
        else:
            specs = None

        if el.get("for"):
            fors = {x.strip() for x in el.get("for", "").split(",")}
        else:
            fors = None

        rawExport = el.get("export")
        rawNoexport = el.get("noexport")
        export: bool | None = None
        if rawExport is not None and rawNoexport is not None:
            m.die("Can't specify both 'export' and 'noexport' on <index>.", el=el)
        elif rawExport is not None:
            if rawExport == "":
                export = True
            else:
                exportVal = rawExport.lower().strip()
                if exportVal in ("yes", "y", "true", "on"):
                    export = True
                elif exportVal in ("no", "n", "false", "off"):
                    export = False
                else:
                    m.die(
                        f"Unknown export value '{exportVal}' (should be boolish) on <index>.",
                        el=el,
                    )
        elif rawNoexport is not None:
            if rawNoexport == "":
                export = False
            else:
                m.die(
                    f"Unknown noexport value '{rawNoexport.strip()}' (should be a boolean attribute with no value) on <index>.",
                    el=el,
                )

        # Initial filter of the ref database according to the <index> parameters
        possibleRefs = []
        for ref in doc.refs.queryAllRefs(dedupURLs=False, latestOnly=False, ignoreObsoletes=False):
            ref.text = re.sub(r"\s{2,}", " ", ref.text.strip())
            if export is not None:
                # Local refs store `export=True` in `Ref` so local autolinks always resolve;
                # read the `<dfn>` element's actual export/noexport annotation when filtering `<index>`.
                refExport = (ref.el.get("data-export") is not None) if ref.el is not None else ref.export
                if refExport != export:
                    continue
            if specs is not None and ref.spec not in specs:
                continue
            if elTypes is not None and ref.type not in elTypes:
                continue
            if fors is not None and not (set(ref.for_) & fors):
                continue
            possibleRefs.append(ref)

        # Group entries by linking text,
        # ensuring no duplicate disambiguators.
        refsFromText: t.DefaultDict[str, list[r.Ref]] = defaultdict(list)
        for ref in possibleRefs:
            refDisambiguator = disambiguator(ref, elTypes, specs)
            for i, existingRef in enumerate(refsFromText[ref.text]):
                if disambiguator(existingRef, elTypes, specs) != refDisambiguator:
                    continue
                # Whoops, found an identical entry.
                if existingRef.status != ref.status:
                    if status:
                        if existingRef.status == status:
                            # Existing entry matches stated status, do nothing and don't add it.
                            break
                        if ref.status == status:
                            # New entry matches status, update and don't re-add it.
                            refsFromText[ref.text][i] = ref
                            break
                    else:
                        # Default to preferring current specs
                        if existingRef.status == "current":
                            break
                        if ref.status == "current":
                            refsFromText[ref.text][i] = ref
                            break
                else:
                    # Legit dupes. Shouldn't happen in a good spec, but whatever.
                    pass
            else:
                refsFromText[ref.text].append(ref)

        # Group entries by text/type/for,
        # then filter each group for obsolete/oldversions.
        refsFromTtf: t.DefaultDict[tuple[str, str, str | None], list[r.Ref]] = defaultdict(list)
        for text, entries in refsFromText.items():
            for ref in entries:
                ttf = (text, ref.type, "".join(ref.for_) if ref.for_ else None)
                refsFromTtf[ttf].append(ref)
        filteredRefs: t.DefaultDict[str, list[IndexTerm]] = defaultdict(list)
        for ttf, refs in list(refsFromTtf.items()):
            refs = doc.refs.filterObsoletes(refs)
            refs = r.utils.filterOldVersions(refs)
            if refs:
                filteredRefs[ttf[0]].extend(
                    IndexTerm(url=ref.url, disambiguator=disambiguator(ref, elTypes, specs)) for ref in refs
                )

        el.appendChild(htmlFromIndexTerms(filteredRefs), allowEmpty=True)
        el.tag = "div"
        el.removeAttr("export", "noexport", "for", "spec", "status", "type")


def htmlFromIndexTerms(entries: t.Mapping[str, list[IndexTerm]]) -> t.ElementT:
    """Render a mapping of `linkText -> [IndexTerm]` into a sorted `<ul class="index">`."""
    # entries: mapping of linkText=>{url, label, disambiguator}
    # label is used for the actual link (normally heading level), disambiguator is phrase to use when there are collisions

    def entryKey(x: tuple[str, t.Any]) -> tuple[str, str, str]:
        return (
            # first group by approximating a human-friendly "nearness" of terms
            re.sub(r"[^a-z0-9]", "", x[0].lower()),
            # then within that, by case-ignoring exact text
            x[0].lower(),
            # and finally uniquely by exact text
            x[0],
        )

    entries = dict(sorted(entries.items(), key=entryKey))

    topList = h.E.ul({"class": "index"})
    for text, items in entries.items():
        if len(items) == 1:
            item = items[0]
            li = topList.appendChild(
                h.E.li(
                    h.E.a({"href": item.url}, text),
                    h.E.span(_t(", in "), item.label) if item.label else "",
                ),
            )
        else:
            li = topList.appendChild(h.E.li(text))
            ul = li.appendChild(h.E.ul())
            for item in sorted(items, key=lambda x: x.disambiguator):
                ul.appendChild(
                    h.E.li(
                        h.E.a({"href": item.url}, item.disambiguator),
                        h.E.span(_t(", in "), item.label) if item.label else "",
                    ),
                )
    return topList


def addIndexOfExternallyDefinedTerms(doc: t.SpecT, container: t.ElementT) -> None:
    """Append the 'Terms defined by reference' subsection to `container`."""
    if not doc.externalRefsUsed.hasRefs():
        return

    def makeEntry(ref: t.Ref, contents: t.NodeListT) -> t.ElementT:
        return h.E.span(
            {"id": h.uniqueID("external-term", ref.url, ref.text)},
            *contents,
        )

    ul = h.E.ul({"class": "index"})

    for specName, specData in doc.externalRefsUsed.sorted():
        # Skip entries that are *solely* a biblio entry.
        if not specData.refs:
            continue

        # ref.spec is always lowercase; if the same string shows up in biblio data,
        # use its casing instead.
        biblioRef = specData.biblio or doc.refs.getBiblioRef(specName, quiet=True)
        if biblioRef:
            printableSpec = biblioRef.linkText
        else:
            printableSpec = specName

        attrs = {
            "bs-lt": specName,
            "data-link-type": "biblio",
            "bs-biblio-type": "informative",
            "bs-okay-to-fail": "true",
        }
        specLi = ul.appendChild(
            h.E.li(h.E.a(attrs, "[", formatBiblioTerm(printableSpec), "]"), _t(" defines the following terms:")),
        )
        termsUl = specLi.appendChild(h.E.ul())
        for _, refGroup in specData.sorted():
            if len(refGroup) == 1:
                ref = refGroup.single()
                entry = makeEntry(ref, ref.displayText)
                termsUl.appendChild(h.E.li(entry))
                dfnpanels.addExternalDfnPanel(entry, ref, doc)
            else:
                for forVal, ref in refGroup.sorted():
                    if forVal:
                        entry = makeEntry(
                            ref,
                            [ref.displayText, " ", h.E.small({}, _t("(for {forVal})").format(forVal=forVal))],
                        )
                    else:
                        entry = makeEntry(ref, ref.displayText)
                    termsUl.appendChild(h.E.li(entry))
                    dfnpanels.addExternalDfnPanel(entry, ref, doc)
    container.appendChild(
        h.E.h3(
            {"class": "no-num no-ref", "id": h.safeID(doc, "index-defined-elsewhere")},
            _t(
                "Terms defined by reference",
            ),
        ),
        ul,
    )


def addPropertyIndex(doc: t.SpecT) -> None:
    """Build the Property Index and at-rule Descriptor tables from `propdef` and `descdef` tables."""
    propdefTables = [el for el in h.findByClass(doc, "propdef") if el.tag == "table"]
    descdefTables = [el for el in h.findByClass(doc, "descdef") if el.tag == "table"]
    if not propdefTables and not descdefTables:
        return
    html = getFillContainer("property-index", doc=doc, default=True)
    if html is None:
        return

    html.appendChild(
        h.E.h2(
            {"class": "no-num no-ref", "id": h.safeID(doc, "property-index")},
            _t("Property Index"),
        ),
    )

    canonicalByLabel = {_t(k).lower(): k for k in CANONICAL_DEF_KEYS}

    def extractKeyValFromRow(cells: list[t.ElementT], table: t.ElementT) -> tuple[str, str]:
        # Extract the key, minus the trailing :
        result = re.match(r"(.*):", cells[0].textContent().strip())
        if result is None:
            m.die(
                f"Propdef row headers must be a word followed by a colon. Got:\n{cells[0].textContent().strip()}",
                el=table,
            )
            return "", ""
        rawKey = result.group(1).strip()
        key = canonicalByLabel.get(rawKey.lower(), rawKey.capitalize())
        # Extract the value from the second cell
        val = cells[1].textContent().strip()
        return key, val

    # Extract propdef info
    props = []
    for table in propdefTables:
        prop = {}
        names = []
        for row in h.findByTag(table, "tr"):
            cells = row.elementChildren()
            key, val = extractKeyValFromRow(cells, table)
            if key == "Name":
                names = [x.textContent() for x in h.findByTag(cells[1], "dfn")]
            else:
                prop[key] = val
        for name in names:
            tempProp = prop.copy()
            tempProp["Name"] = name
            props.append(tempProp)
    props.sort(key=lambda x: x["Name"])
    # Extract descdef info
    atRules = defaultdict(list)
    for table in descdefTables:
        desc = {}
        names = []
        atRule = ""
        for row in h.findByTag(table, "tr"):
            cells = row.elementChildren()
            key, val = extractKeyValFromRow(cells, table)
            if key == "Name":
                names = [x.textContent() for x in h.findByTag(cells[1], "dfn")]
            elif key == "For":
                atRule = val
            else:
                desc[key] = val
        for name in names:
            tempDesc = desc.copy()
            tempDesc["Name"] = name
            atRules[atRule].append(tempDesc)
    for descs in atRules.values():
        descs.sort(key=lambda x: x["Name"])

    def createRow(prop: dict[str, str], linkType: str, for_: str | None = None) -> t.ElementT:
        attrs = {"data-link-type": linkType}
        if for_:
            attrs["bs-link-for"] = for_
        return h.E.tr(
            h.E.th({"scope": "row"}, h.E.a(attrs, prop["Name"])),
            *[h.E.td(prop.get(column, "")) for column in columns[1:]],
        )

    if len(props) > 0:
        # Set up the initial table columns for properties
        columns = ["Name", "Value", "Initial", "Applies to", "Inherited", "Percentages"]
        # Add any additional keys used in the document.
        allKeys = set()
        for prop in props:
            allKeys |= set(prop.keys())
        columns.extend(sorted(allKeys - set(columns)))
        # Create the table

        def formatColumnName(name: str) -> str:
            if name == "Inherited":
                return _t("Inh.")
            if name == "Percentages":
                return _t("%ages")
            if name == "Animatable":
                return _t("Ani\xadmat\xadable")
            if name == "Animation type":
                return _t("Anim\xadation type")
            if name == "Computed value":
                return _t("Com\xadputed value")
            return _t(name)

        html.appendChild(
            h.E.div(
                {"class": "big-element-wrapper"},
                h.E.table(
                    {"class": "index"},
                    h.E.thead(h.E.tr(*[h.E.th({"scope": "col"}, formatColumnName(column)) for column in columns])),
                    h.E.tbody(*[createRow(prop, "property") for prop in props]),
                ),
            ),
        )
    else:
        html.appendChild(h.E.p(_t("No properties defined.")))

    if len(atRules) > 0:
        atRuleNames = sorted(atRules.keys())
        for atRuleName in atRuleNames:
            descs = atRules[atRuleName]
            columns = ["Name", "Value", "Initial"]
            allKeys = set()
            for desc in descs:
                allKeys |= set(desc.keys())
            columns.extend(sorted(allKeys - set(columns)))
            id = config.simplifyText(atRuleName or "Miscellaneous") + "-descriptor-table"
            if atRuleName:
                html.appendChild(
                    h.E.h3(
                        {"class": "no-num no-ref", "id": h.safeID(doc, id)},
                        h.E.a({"data-link-type": "at-rule"}, atRuleName),
                        _t(" Descriptors"),
                    ),
                )
            else:
                html.appendChild(
                    h.E.h3(
                        {"class": "no-num no-ref", "id": h.safeID(doc, id)},
                        _t("Miscellaneous Descriptors"),
                    ),
                )
            html.appendChild(
                h.E.div(
                    {"class": "big-element-wrapper"},
                    h.E.table(
                        {"class": "index"},
                        h.E.thead(h.E.tr(*[h.E.th({"scope": "col"}, _t(column)) for column in columns])),
                        h.E.tbody(*[createRow(desc, "descriptor", for_=atRuleName or None) for desc in descs]),
                    ),
                ),
            )


def _buildIndexPre(blocks: t.Sequence[t.ElementT], langClass: str) -> t.ElementT:
    """Build a detached `<pre>` cloning `blocks`, stripping IDs and turning `<dfn id=X>` into `<a href="#X">`."""
    container = h.E.pre({"class": f"{langClass} highlight"})
    for block in blocks:
        if block.hasClass("extract"):
            continue
        container.appendContents(block.copy())
        container.appendChild("\n")
    for el in container.iterElements():
        idVal = el.get("id")
        if idVal is not None:
            if el.tag == "dfn":
                el.tag = "a"
                el.set("href", "#" + idVal)
            el.removeAttr("id")
    return container


def addIDLSection(doc: t.SpecT) -> None:
    """Build the IDL Index `<pre>` by cloning normative IDL blocks into links."""
    if doc.idlCddl.normativeIdlBlocks:
        # Filter to blocks still attached to the document (`x.index is not None`), in case an
        # intermediate pass (e.g. conditional include/exclude) removed one after `markupIDL()`.
        idlBlocks = [x for x in doc.idlCddl.normativeIdlBlocks if x.index is not None]
    else:
        # Fallback if `addIDLSection` is called directly without `idl.markupIDL()` populating the cache.
        idlBlocks = [x for x in h.findByClass(doc, "idl") if x.tag in ("pre", "xmp") and h.isNormative(doc, x)]
    if len(idlBlocks) == 0:
        return
    html = getFillContainer("idl-index", doc=doc, default=True)
    if html is None:
        return

    html.appendChild(h.E.h2({"class": "no-num no-ref", "id": h.safeID(doc, "idl-index")}, _t("IDL Index")))
    html.appendChild(_buildIndexPre(idlBlocks, "idl"))


def addCDDLSection(doc: t.SpecT) -> None:
    """Build the CDDL Index section, grouped by `cddl-module` definitions when present."""
    allCddlBlocks = [x for x in h.findByClass(doc, "cddl") if x.tag in ("pre", "xmp") and h.isNormative(doc, x)]
    if len(allCddlBlocks) == 0:
        return
    html = getFillContainer("cddl-index", doc=doc, default=True)
    if html is None:
        return

    html.appendChild(h.E.h2({"class": "no-num no-ref", "id": h.safeID(doc, "cddl-index")}, _t("CDDL Index")))

    # Specs such as WebDriver BiDi define two sets of CDDL definitions for
    # the local and remote ends of the protocol. These modules need to be
    # defined with a dfn of type "cddl-module". CDDL blocks can then reference
    # one or more modules through a "data-cddl-module" attribute.
    # When modules are defined, CDDL blocks that do not reference a module
    # are considered to apply to all modules. In particular, they do not create
    # a "default" module
    cddlModuleEls = h.sortInDocumentOrder(
        x
        for x in h.findByAttr(doc, "data-dfn-type", ordered=False)
        if x.tag == "dfn" and x.attrs is not None and x.attrs.get("data-dfn-type") == "cddl-module"
    )
    cddlModules = [
        CDDLModule(
            x.get("id", ""),
            (x.get("data-lt") or x.textContent()).split("|"),
        )
        for x in cddlModuleEls
    ]
    if len(cddlModules) == 0:
        cddlModules = [CDDLModule("", [""])]
    for module in cddlModules:
        cddlBlocks = []
        for block in allCddlBlocks:
            forModules = [x.strip() for x in block.get("data-cddl-module", "").split(",")]
            if (len(forModules) == 1 and forModules[0] == "") or any(name in forModules for name in module.names):
                cddlBlocks.append(block)
        if len(cddlBlocks) == 0:
            continue
        if module.names[0] != "":
            html.appendChild(
                h.E.h3(
                    {"class": "no-num no-ref", "id": h.safeID(doc, "cddl-index-" + module.id)},
                    _t(module.names[0].capitalize()),
                ),
            )
        html.appendChild(_buildIndexPre(cddlBlocks, "cddl"))


def addReferencesSection(doc: t.SpecT) -> None:
    """Generate the Normative and Non-Normative References sections."""
    if not doc.normativeRefs and not doc.informativeRefs:
        return
    container = getFillContainer("references", doc=doc, default=True)
    if container is None:
        return

    container.appendChild(h.E.h2({"class": "no-num no-ref", "id": h.safeID(doc, "references")}, _t("References")))

    normRefs = sorted(doc.normativeRefs.values(), key=lambda r: r.linkText.lower())
    normRefKeys = {r.linkText.lower() for r in doc.normativeRefs.values()}
    if len(normRefs) > 0:
        dl = container.appendChild(
            h.E.h3(
                {"class": "no-num no-ref", "id": h.safeID(doc, "normative")},
                _t("Normative References"),
            ),
            h.E.dl(),
        )
        for ref in normRefs:
            id = "biblio-" + config.simplifyText(ref.linkText)
            dl.appendChild(
                h.E.dt(
                    {"id": h.safeID(doc, id), "bs-no-self-link": ""},
                    "[" + formatBiblioTerm(ref.linkText) + "]",
                ),
            )
            dl.appendChild(h.E.dd({}, ref.toHTML()))

    informRefs = [
        x
        for x in sorted(doc.informativeRefs.values(), key=lambda r: r.linkText.lower())
        if x.linkText.lower() not in normRefKeys
    ]
    if len(informRefs) > 0:
        dl = container.appendChild(
            h.E.h3(
                {"class": "no-num no-ref", "id": h.safeID(doc, "informative")},
                _t("Non-Normative References"),
            ),
            h.E.dl(),
        )
        for ref in informRefs:
            id = "biblio-" + config.simplifyText(ref.linkText)
            dl.appendChild(
                h.E.dt(
                    {"id": h.safeID(doc, id), "bs-no-self-link": ""},
                    "[" + formatBiblioTerm(ref.linkText) + "]",
                ),
            )
            dl.appendChild(h.E.dd({}, ref.toHTML()))


def addIssuesSection(doc: t.SpecT) -> None:
    """Generate the Issues Index by cloning all issue blocks with back-links to their sections."""
    issues = h.withoutIgnored(doc, h.findByClass(doc, doc.md.issueClass))
    if len(issues) == 0:
        return
    container = getFillContainer("issues-index", doc=doc, default=True)
    if container is None:
        return

    container.appendChild(
        h.E.h2(
            {"class": "no-num no-ref", "id": h.safeID(doc, "issues-index")},
            _t("Issues Index"),
        ),
    )
    container = container.appendChild(h.E.div({"style": "counter-reset:issue", "bs-issues-index": ""}))
    for issue in issues:
        el = issue.copy()
        if el.tag not in ("pre", "xmp"):
            el.tag = "div"
        container.appendChild(el)
        el.appendChild(
            " ",
            h.E.a({"href": "#" + issue.get("id", ""), "class": "issue-return", "title": _t("Jump to section")}, "↵"),
        )
    for idel in h.findByAttr(container, "id"):
        idel.removeAttr("id")
    for dfnel in h.findDfns(container):
        dfnel.tag = "span"
