from __future__ import annotations

from collections import OrderedDict

from .. import h, t
from .. import messages as m
from ..translate import _t


def addDfnPanels(doc: t.SpecT, dfns: list[t.ElementT]) -> None:
    # Constructs "dfn panels" which show all the local references to a term
    # Gather all the <a href>s together
    linksFromTargetId: OrderedDict[str, list[t.ElementT]] = OrderedDict()
    sectionNameFromLink = h.collectLinksWithSectionNames(doc)
    for a in sectionNameFromLink:
        attrs = a.attrs
        if attrs is None:
            continue
        href = attrs.get("href")
        if href is None or not href.startswith("#"):
            continue
        linksFromTargetId.setdefault(href[1:], []).append(a)
    panelsJSON = doc.extraJC.addDfnPanels()
    for dfn in dfns:
        id = dfn.attrs.get("id") if dfn.attrs is not None else None
        dfnText = dfn.textContent()
        if not id:
            # Something went wrong, bail.
            continue
        refsFromSection: OrderedDict[str, list[t.ElementT]] = OrderedDict()
        for link in linksFromTargetId.get(id, []):
            sectionName = sectionNameFromLink.get(link)
            if sectionName is not None:
                refsFromSection.setdefault(sectionName, []).append(link)
        dfn.addClass("dfn-paneled")
        sectionsJson = []
        for text, els in refsFromSection.items():
            refsJson = []
            for el in els:
                refID = el.attrs.get("id") if el.attrs is not None else None
                if refID is None:
                    refID = f"ref-for-{id}"
                    el.set("id", h.safeID(doc, refID))
                refsJson.append({"id": refID})
            sectionsJson.append(
                {
                    "refs": refsJson,
                    "title": text,
                },
            )
        panelsJSON[id] = {
            "dfnID": id,
            "url": "#" + h.escapeUrlFrag(id),
            "dfnText": dfnText,
            "refSections": sectionsJson,
            "external": False,
        }


def addExternalDfnPanel(termEl: t.ElementT, ref: t.Ref, doc: t.SpecT) -> None:
    # Constructs "dfn panels" which show all the local references to an external term

    # Calculate and cache the doc's external links and section names in one pass,
    # so I'm not iterating the doc for links or walking headings constantly.
    if doc.cachedLinkSectionNames is None:
        # Preserve raw heading text (`collapseWhitespace=False`) and include nested links
        # (`includeNestedLinks=True`) to match the historical `findAll("a")` + `sectionName()` behavior.
        sectionNames = h.collectLinksWithSectionNames(doc, collapseWhitespace=False, includeNestedLinks=True)
        doc.cachedLinkSectionNames = sectionNames
        for a in sectionNames:
            attrs = a.attrs
            if attrs is None:
                continue
            href = attrs.get("href")
            if href is None or href.startswith("#"):
                continue
            doc.cachedLinksFromHref.setdefault(href, []).append(a)

    if ref.url not in doc.cachedLinksFromHref:
        return

    panelsJSON = doc.extraJC.addDfnPanels()

    # Group the relevant links according to the section they're in.
    sectionNames = doc.cachedLinkSectionNames
    unnumberedSection = _t("Unnumbered Section")
    refsFromSection: OrderedDict[str, list[t.ElementT]] = OrderedDict()
    for link in doc.cachedLinksFromHref[ref.url]:
        section = sectionNames.get(link) or unnumberedSection
        refsFromSection.setdefault(section, []).append(link)

    termEl.addClass("dfn-paneled")
    termID = termEl.get("id")
    if termID is None:
        m.warn(f"An external reference index entry ended up without an ID:\n{ref}")
        return
    termText = termEl.textContent()
    sectionsJson = []
    counter = 0
    for text, els in refsFromSection.items():
        refsJson = []
        for el in els:
            linkID = el.get("id")
            if linkID is None:
                linkID = h.uniqueID("external-link", ref.url, termID) + str(counter)
                counter += 1
                el.set("id", h.safeID(doc, linkID))
            refsJson.append(
                {
                    "id": linkID,
                },
            )
        sectionsJson.append(
            {
                "refs": refsJson,
                "title": text,
            },
        )
    panelsJSON[termID] = {
        "dfnID": termID,
        "url": ref.url,
        "dfnText": termText,
        "refSections": sectionsJson,
        "external": True,
    }
