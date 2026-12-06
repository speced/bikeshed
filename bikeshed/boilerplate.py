from __future__ import annotations

import dataclasses
import re
from collections import OrderedDict, defaultdict
from datetime import datetime

from . import conditional, config, dfnpanels, h, repository, retrieve, t
from . import messages as m
from . import refs as r
from .translate import _t

_BIKESHED_VERSION_CACHE: dict[tuple[str, str | None], str] = {}

if t.TYPE_CHECKING:
    type MetadataValueT = t.NodeT | None
    type MetadataT = t.Mapping[str, list[MetadataValueT]]


def boilerplateFromHtml(doc: t.SpecT, htmlString: str, context: str) -> list[t.NodeT]:
    bp = h.E.div({}, *h.parseBikeshedHTML(doc, htmlString, context=context))
    conditional.processConditionals(doc, bp)
    return bp.childNodes(clear=True)


def loadBoilerplate(doc: t.SpecT, filename: str, bpname: str | None = None) -> None:
    if bpname is None:
        bpname = filename
    html = retrieve.retrieveBoilerplateFile(doc, filename)
    el = boilerplateFromHtml(doc, html, context=f"{filename} boilerplate")
    fillWith(bpname, el, doc=doc)


def addBikeshedVersion(doc: t.SpecT) -> None:
    # Adds a <meta> containing the current Bikeshed semver.
    if "generator" not in doc.md.boilerplate:
        return
    bikeshedVersion: str | None = None
    scriptDir = config.scriptPath()
    gitDirs = repository.findGitDirs(scriptDir)
    if gitDirs is not None:
        remotes = repository.getGitRemoteUrls(scriptDir, dirs=gitDirs)
        if remotes and any("bikeshed" in url for urls in remotes.values() for url in urls):
            # In Bikeshed's repo (-e install); cache by (gitDir, HEAD) to avoid repeated git calls.
            headRev = repository.getGitHeadRevision(scriptDir, dirs=gitDirs)
            cacheKey = (gitDirs.gitDir, headRev)
            bikeshedVersion = _BIKESHED_VERSION_CACHE.get(cacheKey)
            if bikeshedVersion is None:
                import subprocess  # noqa: PLC0415

                try:
                    bikeshedVersion = (
                        subprocess.check_output(
                            ["git", "log", "-1", "--format=Bikeshed version %h, updated %cd"],
                            cwd=scriptDir,
                            stderr=subprocess.DEVNULL,
                        )
                        .decode(encoding="utf-8")
                        .strip()
                    )
                    if bikeshedVersion:
                        _BIKESHED_VERSION_CACHE[cacheKey] = bikeshedVersion
                except (subprocess.CalledProcessError, OSError):
                    bikeshedVersion = None
    if not bikeshedVersion:
        # Not in Bikeshed's repo, so instead grab from the datafile.
        bikeshedVersion = doc.dataFile.fetch("bikeshed-version.txt", fileType="readonly", str=True).strip()
    doc.head.appendChild(h.E.meta({"name": "generator", "content": bikeshedVersion}))


def addCanonicalURL(doc: t.SpecT) -> None:
    # Adds a <link rel=canonical> to the configured canonical url
    if doc.md.canonicalURL:
        doc.head.appendChild(h.E.link({"rel": "canonical", "href": doc.md.canonicalURL}))


def addFavicon(doc: t.SpecT) -> None:
    # Adds a <link rel=icon> to the configured favicon url
    if doc.md.favicon:
        doc.head.appendChild(h.E.link({"rel": "icon", "href": doc.md.favicon}))


def addSpecVersion(doc: t.SpecT) -> None:
    # Adds a <meta> with the current spec revision, if one was detected
    if "document-revision" not in doc.md.boilerplate:
        return

    if not doc.inputSource.hasDirectory():
        return

    revision = repository.getVcsRevision(doc.inputSource.directory())
    if revision:
        doc.head.appendChild(h.E.meta({"name": "revision", "content": revision}))


def addHeaderFooter(doc: t.SpecT) -> None:
    header = retrieve.retrieveBoilerplateFile(doc, "header") if "header" in doc.md.boilerplate else ""
    footer = retrieve.retrieveBoilerplateFile(doc, "footer") if "footer" in doc.md.boilerplate else ""

    headerNodes = list(h.nodesFromHtml(header, h.ParseConfig.fromSpec(doc, context="header.include"), context=None))
    footerNodes = list(h.nodesFromHtml(footer, h.ParseConfig.fromSpec(doc, context="footer.include"), context=None))
    doc.nodes = [
        *headerNodes,
        h.RawText(text="\n"),
        *doc.nodes,
        h.RawText(text="\n"),
        *footerNodes,
    ]


def fillWith(tag: str, newElements: t.Sequence[t.NodeT], doc: t.SpecT) -> None:
    for el in doc.fillContainers[tag]:
        el.replaceContents(newElements)


def getFillContainer(tag: str, doc: t.SpecT, default: bool = False) -> t.ElementT | None:
    """
    Gets the element that should be filled with the stuff corresponding to tag.
    If it returns None, don't generate the section.

    If default=True,
    indicates that this is a "default on" section,
    and will be appended to <body> unless explicitly suppressed.
    Otherwise,
    it'll only be appended if explicitly requested with a data-fill-with or data-replace-with attribute.
    """

    # If you've explicitly suppressed that section, don't do anything
    if tag not in doc.md.boilerplate:
        return None

    # If a fill-with is found, fill that
    if doc.fillContainers[tag]:
        return doc.fillContainers[tag][0]

    # Otherwise, append to the end of the document,
    # unless you're in the byos group
    if doc.doctype.group.name == "BYOS":
        return None
    if default:
        return doc.body
    return None


def addLogo(doc: t.SpecT) -> None:
    loadBoilerplate(doc, "logo")


def addCopyright(doc: t.SpecT) -> None:
    loadBoilerplate(doc, "copyright")


def addAbstract(doc: t.SpecT) -> None:
    if not doc.md.noAbstract:
        loadBoilerplate(doc, "abstract")
    else:
        container = getFillContainer("abstract", doc, default=False)
        if container is not None:
            container.remove()


def addStatusSection(doc: t.SpecT) -> None:
    loadBoilerplate(doc, "status")


# The CG assets style sheets and scripts
CG_ASSETS_BASE = "https://incubation.w3.org/assets/specs-2026/"
CG_ASSETS_STYLES = ("css/base.css", "css/cg-spec.css", "css/dark.css")
CG_ASSETS_SCRIPTS = ("js/cg-fixup.js", "js/dark.js", "js/cg-metadata.js")


def isCGRedesign(doc: t.SpecT) -> bool:
    return doc.doctype.status.name in ("CG-LIVING", "CG-SNAPSHOT")


def addCGAssets(doc: t.SpecT) -> None:
    if not isCGRedesign(doc):
        return
    for path in CG_ASSETS_STYLES:
        attrs = {"rel": "stylesheet", "href": CG_ASSETS_BASE + path}
        if path.endswith("dark.css"):
            attrs["class"] = "dark-mode"
            attrs["media"] = "(prefers-color-scheme: dark)"
        doc.head.appendChild(h.E.link(attrs))
    for path in CG_ASSETS_SCRIPTS:
        doc.head.appendChild(h.E.script({"src": CG_ASSETS_BASE + path, "defer": ""}))


def addCGStatusBlocks(doc: t.SpecT) -> None:
    if doc.doctype.status.name != "CG-LIVING":
        # A snapshot's notice is fixed, and lives in its header box.
        return
    maturity = doc.md.cgMaturity or "draft"
    loadBoilerplate(doc, f"cg-status-blocks-{maturity}", "cg-status-blocks")


def addCGFoot(doc: t.SpecT) -> None:
    # "Get involved" and "Usage guidance"
    if not isCGRedesign(doc):
        return
    variant = "snapshot" if doc.doctype.status.name == "CG-SNAPSHOT" else (doc.md.cgMaturity or "draft")
    loadBoilerplate(doc, f"cg-foot-{variant}", "cg-foot")


def addCGHeader(doc: t.SpecT) -> None:
    # The header box of a Community Group specification
    if not isCGRedesign(doc):
        return
    loadBoilerplate(doc, f"cg-header-{doc.doctype.status.name}", "cg-header")


def addExpiryNotice(doc: t.SpecT) -> None:
    if doc.md.expires is None:
        return
    if doc.md.date >= doc.md.expires or datetime.utcnow().date() >= doc.md.expires:
        boilerplate = "warning-expired"
    else:
        boilerplate = "warning-expires"
        doc.extraJC.addExpires()
    loadBoilerplate(doc, boilerplate, "warning")
    doc.body.addClass(boilerplate)


def addObsoletionNotice(doc: t.SpecT) -> None:
    if doc.md.warning:
        loadBoilerplate(doc, doc.md.warning[0], "warning")


def addAtRisk(doc: t.SpecT) -> None:
    if len(doc.md.atRisk) == 0:
        return
    html = [
        h.E.p({}, "The following features are at-risk, and may be dropped during the CR period:\n"),
    ]
    ul = h.E.ul()
    html.append(ul)
    for feature in doc.md.atRisk:
        li = h.E.li({}, *h.parseBikeshedHTML(doc, feature, context="At Risk metadata"))
        ul.appendChild(li)
    html.append(
        h.E.p(
            {},
            "“At-risk” is a W3C Process term-of-art, and does not necessarily imply that the feature is in danger of being dropped or delayed. "
            + "It means that the WG believes the feature may have difficulty being interoperably implemented in a timely manner, "
            + "and marking it as such allows the WG to drop the feature if necessary when transitioning to the Proposed Rec stage, "
            + "without having to publish a new Candidate Rec without the feature first.",
        ),
    )
    fillWith("at-risk", html, doc=doc)


def addStyles(doc: t.SpecT) -> None:
    el = getFillContainer("stylesheet", doc)
    if el is not None:
        el.clearContents()
        el.appendText(retrieve.retrieveBoilerplateFile(doc, "stylesheet"))


def addCustomBoilerplate(doc: t.SpecT) -> None:
    for el in h.findByBs(doc, "bs-boilerplate"):
        tag = el.get("bs-boilerplate", "")
        if doc.fillContainers[tag]:
            doc.fillContainers[tag][0].replaceContents(el)
            el.remove()


def removeUnwantedBoilerplate(doc: t.SpecT) -> None:
    for tag, els in doc.fillContainers.items():
        if tag not in doc.md.boilerplate:
            for el in els:
                el.remove()


def w3cStylesheetInUse(doc: t.SpecT) -> bool:
    return doc.md.prepTR or doc.doctype.group.name == "W3C"


def addBikeshedBoilerplate(doc: t.SpecT) -> None:
    for style in doc.extraJC.getStyles(doc.md.boilerplate):
        container = getFillContainer("style-" + style.name, doc)
        if container is None:
            container = getFillContainer("bs-styles", doc, default=True)
        if container is not None:
            container.appendChild(style.toElement(darkMode=doc.md.darkMode))
    for script in doc.extraJC.getScripts(doc.md.boilerplate):
        container = getFillContainer("script-" + script.name, doc)
        if container is None:
            container = getFillContainer("bs-scripts", doc, default=True)
        if container is not None:
            container.appendChild(script.toElement())


def addIndexSection(doc: t.SpecT) -> None:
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
    disambInfo = []
    if types is None or len(types) > 1:
        disambInfo.append(ref.type)
    if specs is None or len(specs) > 1:
        disambInfo.append(_t("in {spec}").format(spec=ref.spec))
    if ref.for_:
        disambInfo.append(_t("for {forVals}").format(forVals=", ".join(x.strip() for x in ref.for_)))
    return ", ".join(disambInfo)


def addExplicitIndexes(doc: t.SpecT) -> None:
    # Explicit indexes can be requested for specs with <index spec="example-spec-1"></index>

    for el in h.findByTag(doc, "index"):
        status = el.get("bs-link-status")
        if status == "ED":
            status = "current"
        elif status == "TR":
            status = "snapshot"
        if status and status not in config.specStatuses:
            m.die(
                f"<index> has unknown value '{status}' for status. Must be {config.englishFromList(config.specStatuses)}.",
                el=el,
            )
            continue

        if el.get("type"):
            elTypes = {x.strip() for x in el.get("type", "").split(",")}
            for elType in elTypes:
                if elType not in config.dfnTypes:
                    m.die(
                        f"Unknown type value '{elType}' on {h.outerHTML(el)}",
                        el=el,
                    )
                    elTypes.remove(elType)
        else:
            elTypes = None

        if el.get("bs-link-spec"):
            # Yes, this is dumb. Accidental over-firing of a shortcut attribute. >_<
            specs = sorted({x.strip() for x in el.get("bs-link-spec", "").split(",")})
            for s in list(specs):
                if s not in doc.refs.specs:
                    m.die(f"Unknown spec name '{s}' on {h.outerHTML(el)}", el=el)
                    specs.remove(s)
        else:
            specs = None

        if el.get("for"):
            fors = {x.strip() for x in el.get("for", "").split(",")}
        else:
            fors = None

        if el.get("export"):
            exportVal = el.get("export", "").lower().strip()
            if exportVal in ["yes", "y", "true", "on"]:
                export = True
            elif exportVal in ["no", "n", "false", "off"]:
                export = False
            else:
                m.die(
                    f"Unknown export value '{exportVal}' (should be boolish) on {h.outerHTML(el)}",
                    el=el,
                )
                export = None
        else:
            export = None

        # Initial filter of the ref database according to the <index> parameters
        possibleRefs = []
        for ref in doc.refs.queryAllRefs(dedupURLs=False, latestOnly=False, ignoreObsoletes=False):
            ref.text = re.sub(r"\s{2,}", " ", ref.text.strip())
            if export is not None and ref.export != export:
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
        el.removeAttr("export", "for", "spec", "status", "type")


@dataclasses.dataclass
class IndexTerm:
    url: str
    disambiguator: str
    label: str | None = None


def htmlFromIndexTerms(entries: t.Mapping[str, list[IndexTerm]]) -> t.ElementT:
    # entries: dict (preferably OrderedDict, if you want stability) of linkText=>{url, label, disambiguator}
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

    entries = OrderedDict(sorted(entries.items(), key=entryKey))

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
            h.E.li(h.E.a(attrs, "[", formatBiblioTerm(printableSpec), "]"), " defines the following terms:"),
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
                        entry = makeEntry(ref, [ref.displayText, " ", h.E.small({}, f"({_t('for')} {forVal})")])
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
    # Extract all the data from the propdef and descdef tables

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

    def extractKeyValFromRow(cells: list[t.ElementT], table: t.ElementT) -> tuple[str, str]:
        # Extract the key, minus the trailing :
        result = re.match(r"(.*):", cells[0].textContent().strip())
        if result is None:
            m.die(
                f"Propdef row headers must be a word followed by a colon. Got:\n{cells[0].textContent().strip()}",
                el=table,
            )
            return "", ""
        key = result.group(1).strip().capitalize()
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
                return "Inh."
            if name == "Percentages":
                return "%ages"
            if name == "Animatable":
                return "Ani\xadmat\xadable"
            if name == "Animation type":
                return "Anim\xadation type"
            if name == "Computed value":
                return "Com\xadputed value"
            return name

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
        html.appendChild(h.E.p("No properties defined."))

    if len(atRules) > 0:
        atRuleNames = sorted(atRules.keys())
        for atRuleName in atRuleNames:
            descs = atRules[atRuleName]
            if atRuleName == "":
                atRuleName = "Miscellaneous"
            columns = ["Name", "Value", "Initial"]
            allKeys = set()
            for desc in descs:
                allKeys |= set(desc.keys())
            columns.extend(sorted(allKeys - set(columns)))
            id = config.simplifyText(atRuleName) + "-descriptor-table"
            if atRuleName:
                html.appendChild(
                    h.E.h3(
                        {"class": "no-num no-ref", "id": h.safeID(doc, id)},
                        h.E.a({"data-link-type": "at-rule"}, atRuleName),
                        " Descriptors",
                    ),
                )
            else:
                html.appendChild(
                    h.E.h3(
                        {"class": "no-num no-ref", "id": h.safeID(doc, id)},
                        "Miscellaneous Descriptors",
                    ),
                )
            html.appendChild(
                h.E.div(
                    {"class": "big-element-wrapper"},
                    h.E.table(
                        {"class": "index"},
                        h.E.thead(h.E.tr(*[h.E.th({"scope": "col"}, column) for column in columns])),
                        h.E.tbody(*[createRow(desc, "descriptor", for_=atRuleName) for desc in descs]),
                    ),
                ),
            )


class CDDLModule(t.NamedTuple):
    id: str
    names: list[str]


def addIDLSection(doc: t.SpecT) -> None:
    if doc.normativeIdlBlocks:
        # Filter to blocks still attached to the document (`x.index is not None`), in case an
        # intermediate pass (e.g. conditional include/exclude) removed one after `markupIDL()`.
        idlBlocks = [x for x in doc.normativeIdlBlocks if x.index is not None]
    else:
        # Fallback if `addIDLSection` is called directly without `idl.markupIDL()` populating the cache.
        idlBlocks = [x for x in h.findByClass(doc, "idl") if x.tag in ("pre", "xmp") and h.isNormative(doc, x)]
    if len(idlBlocks) == 0:
        return
    html = getFillContainer("idl-index", doc=doc, default=True)
    if html is None:
        return

    html.appendChild(h.E.h2({"class": "no-num no-ref", "id": h.safeID(doc, "idl-index")}, _t("IDL Index")))

    # Build the IDL Index <pre> completely detached in a single clone pass that strips
    # IDs and converts <dfn id=X> into <a href="#X">, avoiding live DocumentIndex thrashing.
    container = h.Element.newEmpty("pre")
    container.classes = {"idl", "highlight"}
    nodes: list[t.NodeT] = []
    for block in idlBlocks:
        if block.hasClass("extract"):
            continue
        block.cloneChildrenForIDLIndex(nodes)
        if nodes and isinstance(nodes[-1], str):
            nodes[-1] += "\n"
        else:
            nodes.append("\n")
    container.setFreshChildren(nodes)
    html.appendElement(container)


def addCDDLSection(doc: t.SpecT) -> None:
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
    # one or more modules through a "bs-cddl-module" (from "data-cddl-module") attribute.
    # When modules are defined, CDDL blocks that do not reference a module
    # are considered to apply to all modules. In particular, they do not create
    # a "default" module
    cddlModuleEls = [
        x
        for x in h.findByAttr(doc, "data-dfn-type", ordered=False)
        if x.tag == "dfn" and x.attrs is not None and x.attrs.get("data-dfn-type") == "cddl-module"
    ]
    if len(cddlModuleEls) > 1 and doc.document.index is not None:
        cddlModuleEls = doc.document.index.sortInDocumentOrder(cddlModuleEls)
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
            forModules = [x.strip() for x in block.get("bs-cddl-module", "").split(",")]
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
        container = html.appendChild(h.E.pre({"class": "cddl"}))
        for block in cddlBlocks:
            if block.hasClass("extract"):
                continue
            blockCopy = block.copy()
            container.appendContents(blockCopy)
            container.appendChild("\n")
        for el in h.findByAttr(container, "id"):
            if el.tag == "dfn":
                el.tag = "a"
                el.set("href", "#" + el.get("id", ""))
            el.removeAttr("id")
        container.addClass("highlight")


def addTOCSection(doc: t.SpecT) -> None:
    toc = getFillContainer("table-of-contents", doc=doc, default=False)
    if toc is None:
        return
    toc.appendChild(
        h.E.h2(
            {"class": "no-num no-toc no-ref", "id": h.safeID(doc, "contents")},
            _t("Table of Contents"),
        ),
    )

    # containers[n] holds the current <ol> for inserting each heading's <li> into.
    # containers[1] is initialized with something arbitrary
    # (anything non-int and non-None will do, to avoid tripping error-handling),
    # and containers[2] is initialized with the top-level <ol>
    # (because <h2>s and below are all that should show up in your doc)
    # and whenever we hit a heading of level N,
    # we append an <li> for it to containers[N],
    # and create a new <ol> at containers[N+1] to hold its child sections
    # (nested inside the <li>).
    # We'll clean up empty subsections at the end.
    # There's a containers[0] just to make the levels map directly to indexes,
    # and a containers[7] just to avoid IndexErrors when dealing with <h6>s.
    # Aside from the above initialization,
    # containers[N] is initialized to an int,
    # arbitrarily set to the index just for readability.
    # If a heading specifies it shouldn't be in the ToC,
    # it sets containers[N+1] to None
    # to indicate that no children should go there.
    previousLevel = 1
    containers: list[t.ElementT | None] = [None, None, None, None, None, None, None, None]
    containers[1] = toc
    containers[2] = toc.appendChild(h.E.ol({"class": "toc"}))
    for header in h.findHeadings(doc):
        level = int(header.tag[-1])
        container = containers[level]
        if isinstance(container, int):
            # Saw a low-level heading without first seeing a higher heading.
            m.die(
                f"Saw an <h{level}> without seeing an <h{level-1}> first. Please order your headings properly.\n{h.outerHTML(header)}",
                el=header,
            )
            return
        if level > previousLevel + 1:
            # Jumping two levels is a no-no.
            m.die(
                f"Heading level jumps more than one level, from h{previousLevel} to h{level}:\n{h.outerHTML(header)}",
                el=header,
            )
            return

        addToTOC = True
        if header.hasClass("no-toc"):
            # Hit a no-toc, suppress the entire section.
            addToTOC = False
        elif container is None:
            addToTOC = False
        elif (level - 1) > (doc.md.maxToCDepth or float("inf")):
            addToTOC = False

        if addToTOC:
            assert container is not None
            content = h.findFirstByClass(header, "content")
            assert content is not None
            li = container.appendChild(
                h.E.li(
                    h.E.a(
                        {"href": "#" + header.get("id", "")},
                        h.E.span({"class": "secno"}, header.get("data-level", "")),
                        " ",
                        content.copy(),
                    ),
                ),
            )
            containers[level + 1] = li.appendChild(h.E.ol({"class": "toc"}))
        else:
            containers[level + 1] = None
        previousLevel = level

    container = t.cast("t.ElementT", containers[1])
    for contentEl in h.findByClass(container, "content"):
        for el in contentEl.iterElements():
            if el.tag in ("a", "dfn"):
                el.tag = "span"
                el.removeAttr("href", "data-link-type")
            if el.attrs is not None and "id" in el.attrs:
                el.removeAttr("id")
    for el in [ol for ol in container.iterElements("ol") if not ol.children]:
        el.remove()


def addSpecMetadataSection(doc: t.SpecT) -> None:
    def printEditor(editor: dict[str, str | None]) -> t.ElementT | None:
        dd = h.E.dd({"class": "editor p-author h-card vcard"})
        if editor["w3cid"]:
            dd.set("data-editor-id", editor["w3cid"])
        if editor["link"]:
            dd.appendChild(
                h.E.a(
                    {"class": "p-name fn u-url url", "href": editor["link"]},
                    editor["name"],
                ),
            )
        elif editor["email"]:
            dd.appendChild(
                h.E.a(
                    {
                        "class": "p-name fn u-email email",
                        "href": "mailto:" + editor["email"],
                    },
                    editor["name"],
                ),
            )
        else:
            dd.appendChild(h.E.span({"class": "p-name fn"}, editor["name"]))
        if editor["org"]:
            if editor["orglink"]:
                el = h.E.a({"class": "p-org org", "href": editor["orglink"]}, editor["org"])
            else:
                el = h.E.span({"class": "p-org org"}, editor["org"])
            dd.appendChild(" (", el, ")")
        if editor["email"] and editor["link"]:
            dd.appendChild(
                " ",
                h.E.a(
                    {"class": "u-email email", "href": "mailto:" + editor["email"]},
                    editor["email"],
                ),
            )
        return dd

    def printTranslation(tr: dict[str, str]) -> t.ElementT | None:
        lang = tr["lang-code"]
        # canonicalize the lang-code structure
        lang = lang.lower().replace("_", "-")
        name = tr["name"]
        nativeName = tr["native-name"]
        url = tr["url"]
        missingInfo = False
        if name is None:
            if lang in doc.languages:
                name = doc.languages[lang].name
            else:
                missingInfo = True
        if nativeName is None:
            if lang in doc.languages:
                nativeName = doc.languages[lang].nativeName
            else:
                missingInfo = True
        if missingInfo:
            m.warn(
                f"Bikeshed doesn't have all the translation info for '{lang}'. Please add to bikeshed/spec-data/readonly/languages.json and submit a PR!",
            )
        if nativeName:
            return h.E.span(
                {"title": name or lang},
                h.E.a(
                    {"href": url, "hreflang": lang, "rel": "alternate", "lang": lang},
                    nativeName,
                ),
            )
        if name:
            return h.E.a({"href": url, "hreflang": lang, "rel": "alternate", "title": lang}, name)
        return h.E.a({"href": url, "hreflang": lang, "rel": "alternate"}, lang)

    def printPreviousVersion(v: dict[str, str]) -> t.ElementT | None:
        if v["type"] == "url":
            return h.E.a({"href": v["value"], "rel": "prev"}, v["value"])
        # Otherwise, generate an implicit line from the latest known
        key: str
        if v["type"] == "from-biblio":
            key = v["value"]
        elif v["type"] == "from-biblio-implicit":  # "from-biblio-implicit"
            if doc.md.vshortname is None:
                return None
            key = doc.md.vshortname
        dated = doc.refs.getLatestBiblioRef(key)
        if not dated:
            m.die(
                f"While trying to generate a Previous Version line, couldn't find a dated biblio reference for {key}.",
            )
            return None
        return h.E.a({"href": dated.url, "rel": "prev"}, dated.url)

    md: OrderedDict[str, list[MetadataValueT]] = OrderedDict()
    mac = doc.macros
    if "VERSION" in mac:
        md.setdefault("This version", []).append(h.E.a({"href": mac["VERSION"], "class": "u-url"}, mac["VERSION"]))
    if doc.md.TR:
        md.setdefault("Latest published version", []).append(h.E.a({"href": doc.md.TR}, doc.md.TR))
    if doc.md.ED and "TR" in doc.doctype.status.requires:
        md.setdefault("Editor's Draft", []).append(h.E.a({"href": doc.md.ED}, doc.md.ED))
    if doc.md.previousVersions:
        md["Previous Versions"] = [printPreviousVersion(ver) for ver in doc.md.previousVersions]
    if "HISTORY" in mac:
        md["History"] = [h.E.a({"href": mac["HISTORY"], "class": "u-url"}, mac["HISTORY"])]
    else:
        if doc.md.versionHistory:
            md["Version History"] = [h.E.a({"href": vh}, vh) for vh in doc.md.versionHistory]
    if doc.md.mailingList:
        span = h.E.span(
            h.E.a(
                {
                    "href": "mailto:"
                    + doc.md.mailingList
                    + "?subject=%5B"
                    + mac["SHORTNAME"]
                    + "%5D%20YOUR%20TOPIC%20HERE",
                },
                doc.md.mailingList,
            ),
            " with subject line “",
            h.E.kbd("[", mac["SHORTNAME"], "] ", h.E.i("… message topic …")),
            "”",
        )
        if doc.md.mailingListArchives:
            span.appendChild(
                " (",
                h.E.a(
                    {"rel": "discussion", "href": doc.md.mailingListArchives},
                    "archives",
                ),
                ")",
            )
        md.setdefault("Feedback", []).append(span)
    if doc.md.implementationReport is not None:
        md.setdefault("Implementation Report", []).append(
            h.E.a({"href": doc.md.implementationReport}, doc.md.implementationReport),
        )
    if doc.md.testSuite is not None:
        md.setdefault("Test Suite", []).append(h.E.a({"href": doc.md.testSuite}, doc.md.testSuite))
    if doc.md.issues:
        if doc.md.TR:
            md.setdefault("Feedback", []).extend([h.E.a({"href": href}, text) for text, href in doc.md.issues])
        else:
            md["Issue Tracking"] = [h.E.a({"href": href}, text) for text, href in doc.md.issues]
    if doc.md.editors:
        md["Editor"] = list(map(printEditor, doc.md.editors))
    if doc.md.previousEditors:
        md["Former Editor"] = list(map(printEditor, doc.md.previousEditors))
    if doc.md.translations:
        md["Translations"] = list(map(printTranslation, doc.md.translations))
    if doc.md.audience:
        md["Audience"] = [", ".join(doc.md.audience)]
    if doc.md.toggleDiffs:
        md["Toggle Diffs"] = [
            h.E.label(
                {"for": h.safeID(doc, "hidedel"), "id": h.safeID(doc, "hidedel-label")},
                "Hide deleted text",
            ),
        ]
        doc.body.prependChild(
            h.E.input(
                {
                    "type": "checkbox",
                    "id": h.safeID(doc, "hidedel"),
                    "style": "display:none",
                },
            ),
        )
        doc.extraJC.addHidedel()

    # Merge "custom" metadata into non-custom, when they match up
    # and upgrade html-text values into real elements
    otherMd: OrderedDict[str, list[MetadataValueT]] = OrderedDict()
    for k, vs in doc.md.otherMetadata.items():
        parsed: list[t.NodeT | None] = []
        for v in vs:
            if isinstance(v, str):
                if v == "":
                    continue
                parsed.append(h.E.inline({}, *h.parseBikeshedHTML(doc, v, context=f"!{k} metadata")))
            else:
                parsed.append(v)
        if k in md:
            md[k].extend(parsed)
        else:
            otherMd[k] = parsed

    fillWith("spec-metadata", [htmlFromMd(md, otherMd, doc)], doc=doc)


def createMdEntry(key: str, dirtyVals: t.Sequence[MetadataValueT], doc: t.SpecT) -> list[t.ElementT]:
    # Turns a metadata key/vals pair
    # into a list of dt/dd elements.

    vals: list[t.NodeT] = [x for x in dirtyVals if x is not None]
    if not vals:
        return []
    # Convert the canonical key to a display version
    if key == "Editor":
        displayKey = doc.md.editorTerm["singular"]
    elif key == "Former Editor":
        displayKey = "Former " + doc.md.editorTerm["singular"]
    else:
        displayKey = key
    # Pluralize appropriate words
    pluralization = {
        "Previous Version": "Previous Versions",
        "Test Suite": "Test Suites",
        doc.md.editorTerm["singular"]: doc.md.editorTerm["plural"],
        "Former " + doc.md.editorTerm["singular"]: "Former " + doc.md.editorTerm["plural"],
    }
    if len(vals) > 1 and displayKey in pluralization:
        displayKey = pluralization[displayKey]
    displayKey = _t(displayKey)
    # Handle some custom <dt> structures
    if key in ("Editor", "Former Editor"):
        ret = [h.E.dt({"class": "editor"}, displayKey, ":")]
    elif key == "Translations":
        ret = [h.E.dt(displayKey, " ", h.E.small(_t("(non-normative)")), ":")]
    else:
        ret = [h.E.dt(displayKey, ":")]
    # Add all the values, wrapping in a <dd> if necessary.
    for val in vals:
        if h.isElement(val) and val.tag == "dd":
            ret.append(val)
        else:
            ret.append(h.E.dd({}, val))
    return ret


def htmlFromMd(md: MetadataT, otherMd: MetadataT, doc: t.SpecT) -> t.ElementT:
    # Turns canonical and "other" metadata
    # into a <dl>, per Metadata Order.

    attrs = {"bs-line-number": "[auto-generated spec-metadata block]"}
    if isCGRedesign(doc):
        # The redesign lays the people out in a grid, as the header box's other
        # description list is.
        attrs["class"] = "grid"
    dl = h.E.dl(attrs)
    for key in doc.md.metadataOrder:
        if key == "*":
            # Do all the non-explicit non-custom keys
            for k, vs in md.items():
                if k in doc.md.metadataOrder:
                    # Handled explicitly, don't put in the * spot
                    continue
                if k not in doc.md.metadataInclude:
                    # Explicitly excluded
                    continue
                dl.appendChild(*createMdEntry(k, vs, doc), allowEmpty=True)
        elif key == "!*":
            # Do all the non-explicit custom keys
            for k, vs in otherMd.items():
                if k in doc.md.metadataOrder:
                    continue
                if k not in doc.md.metadataInclude:
                    continue
                dl.appendChild(*createMdEntry(k, vs, doc), allowEmpty=True)
        elif key not in doc.md.metadataInclude:
            # Key explicitly excluded
            continue
        elif key in md:
            dl.appendChild(*createMdEntry(key, md[key], doc), allowEmpty=True)
        elif key in otherMd:
            dl.appendChild(*createMdEntry(key, otherMd[key], doc), allowEmpty=True)
    return dl


def addReferencesSection(doc: t.SpecT) -> None:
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
    issues = h.findByClass(doc, doc.md.issueClass)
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
    container = container.appendChild(h.E.div({"style": "counter-reset:issue"}))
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


def formatBiblioTerm(linkText: str) -> str:
    """
    If the term is all uppercase, leave it like that.
    If it's all lowercase, uppercase it.
    If it's mixed case, leave it like that.
    """
    if linkText.islower():
        return linkText.upper()
    return linkText


def addDarkmodeIndicators(doc: t.SpecT) -> None:
    # Unless otherwise indicated, Bikeshed docs are assumed
    # to be darkmode-aware.
    if not doc.md.darkMode:
        return

    # If a boilerplate already contains a color-scheme,
    # assume they know what they're doing.
    # Otherwise, add the color-scheme meta to indicate darkmode-ness.
    existingColorScheme = next((el for el in h.findByTag(doc, "meta") if el.get("name") == "color-scheme"), None)
    if existingColorScheme is not None:
        return
    doc.head.appendChild(h.E.meta({"name": "color-scheme", "content": "dark light"}))

    # Specs using the Bikeshed stylesheet will get darkmode colors
    # automatically, but W3C specs don't. Instead, auto-add their
    # darkmode styles.
    w3cStylesheet = next(
        (el for el in h.findByTag(doc, "link") if el.get("href", "").startswith("https://www.w3.org/StyleSheets/TR")),
        None,
    )
    if w3cStylesheet is not None:
        doc.head.appendChild(
            h.E.link(
                {
                    "rel": "stylesheet",
                    "href": "https://www.w3.org/StyleSheets/TR/2021/dark.css",
                    "type": "text/css",
                    "media": "(prefers-color-scheme: dark)",
                },
            ),
        )


def correctFrontMatter(doc: t.SpecT) -> None:
    # Detect and move around some bits of information,
    # if you provided them in your
    # If you provided an <h1> manually, use that element rather than whatever the boilerplate contains.
    h1s = [h1 for h1 in h.findByTag(doc, "h1") if h.isNormative(doc, h1)]
    if len(h1s) == 2:
        h1s[0].replaceWith(h1s[1])


def locateFillContainers(doc: t.SpecT) -> t.FillContainersT:
    fillContainers = defaultdict(list)
    replaceEls = h.findByAttr(doc, "data-replace-with", ordered=False)
    if not replaceEls:
        for el in h.findByAttr(doc, "data-fill-with"):
            fillContainers[t.cast(str, el.get("data-fill-with"))].append(el)
        return fillContainers
    combined: dict[t.ElementT, str] = {}
    for el in h.findByAttr(doc, "data-fill-with", ordered=False):
        combined[el] = t.cast(str, el.get("data-fill-with"))
    for el in replaceEls:
        if el in combined:
            m.warn(
                "Element has both data-fill-with and data-replace-with attributes; ignoring data-replace-with.",
                el=el,
            )
            el.removeAttr("data-replace-with")
            continue
        combined[el] = t.cast(str, el.get("data-replace-with"))
    idx = doc.document.index
    orderedEls = idx.sortInDocumentOrder(combined) if idx is not None else list(combined)
    for el in orderedEls:
        fillContainers[combined[el]].append(el)
    return fillContainers


def unwrapReplaceContainers(doc: t.SpecT) -> None:
    for el in h.findByAttr(doc, "data-replace-with", ordered=False):
        if el.parent is not None and el is not doc.head and el is not doc.body:
            el.replaceWithContents()
