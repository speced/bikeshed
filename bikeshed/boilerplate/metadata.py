"""Specification metadata `<dl>` rendering (`addSpecMetadataSection`, `createMdEntry`, `htmlFromMd`)."""

from __future__ import annotations

from .. import h, t
from .. import messages as m
from ..metadata import parsers
from ..translate import _t, _tMark
from .core import fillWith, hasCustomBoilerplate, isCGRedesign

# Canonical spec-metadata display labels kept in English as dict keys (for Metadata Order/Include)
# and marked here so `xgettext` extracts them for runtime translation in `createMdEntry()`.
_BUILTIN_MD_LABELS: tuple[str, ...] = (
    _tMark("This version"),
    _tMark("Latest published version"),
    _tMark("Editor's Draft"),
    _tMark("Previous Version"),
    _tMark("Previous Versions"),
    _tMark("History"),
    _tMark("Version History"),
    _tMark("Feedback"),
    _tMark("Implementation Report"),
    _tMark("Test Suite"),
    _tMark("Test Suites"),
    _tMark("Issue Tracking"),
    _tMark("Editor"),
    _tMark("Editors"),
    _tMark("Former Editor"),
    _tMark("Former Editors"),
    _tMark("Translations"),
    _tMark("Audience"),
    _tMark("Toggle Diffs"),
)

if t.TYPE_CHECKING:
    type MetadataValueT = t.NodeT | None
    type MetadataT = t.Mapping[str, list[MetadataValueT]]


def addSpecMetadataSection(doc: t.SpecT) -> None:
    """Build the spec metadata `<dl>` from `doc.md` and populate the `spec-metadata` fill container."""
    if hasCustomBoilerplate(doc, "spec-metadata"):
        return

    def printEditor(editor: parsers.Editor) -> t.ElementT | None:
        dd = h.E.dd({"class": "editor p-author h-card vcard"})
        if editor.w3cid:
            dd.set("data-editor-id", editor.w3cid)
        if editor.link:
            dd.appendChild(
                h.E.a(
                    {"class": "p-name fn u-url url", "href": editor.link},
                    editor.name,
                ),
            )
        elif editor.email:
            dd.appendChild(
                h.E.a(
                    {
                        "class": "p-name fn u-email email",
                        "href": "mailto:" + editor.email,
                    },
                    editor.name,
                ),
            )
        else:
            dd.appendChild(h.E.span({"class": "p-name fn"}, editor.name))
        if editor.org:
            if editor.orglink:
                el = h.E.a({"class": "p-org org", "href": editor.orglink}, editor.org)
            else:
                el = h.E.span({"class": "p-org org"}, editor.org)
            dd.appendChild(" (", el, ")")
        if editor.email and editor.link:
            dd.appendChild(
                " ",
                h.E.a(
                    {"class": "u-email email", "href": "mailto:" + editor.email},
                    editor.email,
                ),
            )
        return dd

    def printTranslation(tr: parsers.Translation) -> t.ElementT | None:
        # canonicalize the lang-code structure
        lang = tr.langCode.lower().replace("_", "-")
        name = tr.name
        nativeName = tr.nativeName
        url = tr.url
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
                f"Bikeshed doesn't have all the translation info for '{lang}'. Please add to source/languages.json in speced/bikeshed-data and submit a PR!",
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

    def printPreviousVersion(v: parsers.PreviousVersion) -> t.ElementT | None:
        match v:
            case parsers.PreviousVersionUrl(url=url):
                return h.E.a({"href": url, "rel": "prev"}, url)
            case parsers.PreviousVersionBiblio(key=biblioKey):
                # Generate an implicit line from the latest known dated biblio entry.
                key = biblioKey if biblioKey is not None else doc.md.vshortname
                if key is None:
                    return None
                dated = doc.refs.getLatestBiblioRef(key)
                if not dated:
                    m.die(
                        f"While trying to generate a Previous Version line, couldn't find a dated biblio reference for {key}.",
                    )
                    return None
                return h.E.a({"href": dated.url, "rel": "prev"}, dated.url)

    md: dict[str, list[MetadataValueT]] = {}
    mac = doc.macros
    if "VERSION" in mac:
        md.setdefault("This version", []).append(h.E.a({"href": mac["VERSION"], "class": "u-url"}, mac["VERSION"]))
    if doc.md.TR:
        md.setdefault("Latest published version", []).append(h.E.a({"href": doc.md.TR}, doc.md.TR))
    if doc.md.ED and doc.doctype.status and "TR" in doc.doctype.status.requires:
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
            _t(" with subject line “"),
            h.E.kbd("[", mac["SHORTNAME"], "] ", h.E.i(_t("… message topic …"))),
            "”",
        )
        if doc.md.mailingListArchives:
            span.appendChild(
                " (",
                h.E.a(
                    {"rel": "discussion", "href": doc.md.mailingListArchives},
                    _t("archives"),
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
                _t("Hide deleted text"),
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
    otherMd: dict[str, list[MetadataValueT]] = {}
    for k, vs in doc.md.otherMetadata.items():
        parsed: list[MetadataValueT] = [
            h.E.inline({}, *h.parseBikeshedHTML(doc, v, context=f"!{k} metadata")) for v in vs if v != ""
        ]
        if k in md:
            md[k].extend(parsed)
        else:
            otherMd[k] = parsed
    if doc.md.wptTestSuiteUrl is not None:
        wptDd = h.E.dd(
            {"class": "wpt-overview"},
            h.E.a({"href": doc.md.wptTestSuiteUrl}, doc.md.wptTestSuiteUrl),
        )
        target = md if "Test Suite" in md else otherMd
        target.setdefault("Test Suite", []).append(wptDd)

    fillWith("spec-metadata", [htmlFromMd(md, otherMd, doc)], doc=doc)


def createMdEntry(key: str, dirtyVals: t.Sequence[MetadataValueT], doc: t.SpecT) -> list[t.ElementT]:
    """Convert a metadata key/values pair into `<dt>`/`<dd>` elements."""
    vals: list[t.NodeT] = [x for x in dirtyVals if x is not None]
    if not vals:
        return []
    # Convert the canonical key to a display version
    if key == "Editor":
        displayKey = doc.md.editorTerm.singular
    elif key == "Former Editor":
        displayKey = "Former " + doc.md.editorTerm.singular
    else:
        displayKey = key
    # Pluralize appropriate words
    pluralization = {
        "Previous Version": "Previous Versions",
        "Test Suite": "Test Suites",
        doc.md.editorTerm.singular: doc.md.editorTerm.plural,
        "Former " + doc.md.editorTerm.singular: "Former " + doc.md.editorTerm.plural,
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
    """Build the `<dl>` element for canonical and custom metadata according to `doc.md.metadataOrder`."""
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
