from __future__ import annotations

from . import config, h, t
from . import messages as m


def processHeadings(doc: t.SpecT, scope: t.Literal["doc", "all"] = "doc") -> None:
    # scope arg can be "doc" or "all"
    # "doc" ignores things that are part of boilerplate
    allHeadings = h.findHeadings(doc)
    for el in allHeadings:
        el.addClass("heading")
    headings = []
    for el in allHeadings:
        if el.hasClass("settled"):
            continue
        if scope == "doc" and el.treeAttr("bs-boilerplate"):
            continue
        headings.append(el)
    resetHeadings(headings)
    determineHeadingLevels(headings)
    addHeadingIds(doc, headings)
    addHeadingAlgorithms(headings)
    h.fixupIDs(doc, headings)
    addHeadingBonuses(headings)
    for el in headings:
        el.addClass("settled")
    if scope == "all" and doc.doctype.group and doc.doctype.group.privSec:
        checkPrivacySecurityHeadings(
            doc,
            [el for el in h.findByClass(doc, "heading") if not h.isIgnoredHeading(el)],
        )


def resetHeadings(headings: list[t.ElementT]) -> None:
    for header in headings:
        header.wrapContents(h.E.span({"class": "content"}))


def addHeadingIds(doc: t.SpecT, headings: list[t.ElementT]) -> None:
    neededIds = set()
    for header in headings:
        if header.get("id") is None:
            if header.get("data-dfn-type") is None:
                # dfn headings will get their IDs assigned by the dfn code
                neededIds.add(header)
                contentEl = t.cast("t.ElementT", h.findFirstByClass(header, "content"))
                id = config.simplifyText(contentEl.textContent())
                header.set("id", h.safeID(doc, id))
    h.addOldIDs(headings)
    if len(neededIds) == 0:
        pass
    elif 1 <= len(neededIds) <= 5:
        for el in h.sortElements(neededIds):
            m.warn(f"The heading '{el.textContent()}' needs a manually-specified ID.", el=el)
    else:
        m.warn(
            "You should manually provide IDs for your headings:\n"
            + "\n".join("  " + el.textContent() for el in h.sortElements(neededIds)),
        )


def checkPrivacySecurityHeadings(doc: t.SpecT, headings: list[t.ElementT]) -> None:
    security = False
    privacy = False
    for header in headings:
        contentEl = t.cast("t.ElementT", h.findFirstByClass(header, "content"))
        text = contentEl.textContent().lower()
        if "security" in text and "considerations" in text:
            security = True
        if "privacy" in text and "considerations" in text:
            privacy = True
        if (
            "security" in text
            and "privacy" in text
            and "considerations" in text
            and doc.doctype.org
            and doc.doctype.org.name == "W3C"
        ):
            m.warn(
                "W3C policy requires Privacy Considerations and Security Considerations to be separate sections, but you appear to have them combined into one.",
                el=header,
            )
        if security and privacy:
            return
    if not security and not privacy:
        m.warn(
            "This specification has neither a 'Security Considerations' nor a 'Privacy Considerations' section. Please consider adding both, see https://w3ctag.github.io/security-questionnaire/.",
        )
    elif not security:
        m.warn(
            "This specification does not have a 'Security Considerations' section. Please consider adding one, see https://w3ctag.github.io/security-questionnaire/.",
        )
    elif not privacy:
        m.warn(
            "This specification does not have a 'Privacy Considerations' section. Please consider adding one, see https://w3ctag.github.io/security-questionnaire/.",
        )


def addHeadingAlgorithms(headings: list[t.ElementT]) -> None:
    for header in headings:
        if header.get("data-algorithm") == "":
            header.set("data-algorithm", header.textContent().strip())


def determineHeadingLevels(headings: list[t.ElementT]) -> None:
    headerLevel = [0, 0, 0, 0, 0]

    def incrementLevel(level: int) -> None:
        headerLevel[level - 2] += 1
        for i in range(level - 1, 5):
            headerLevel[i] = 0

    def printLevel() -> str:
        return ".".join(str(x) for x in headerLevel if x > 0)

    skipLevel = float("inf")
    for header in headings:
        # Add the heading number.
        try:
            level = int(header.tag[-1])
        except ValueError:
            continue

        # Reset, if this is a re-run.
        if header.get("data-level"):
            header.removeAttr("data-level")

        # If we encounter a no-num or an appendix, don't number it or any in the same section.
        if header.hasClass("no-num") or header.textContent().lstrip()[0:9].lower() == "appendix ":
            skipLevel = min(level, skipLevel)
            continue
        if skipLevel < level:
            continue

        skipLevel = float("inf")

        incrementLevel(level)
        header.set("data-level", printLevel())


def addHeadingBonuses(headings: list[t.ElementT]) -> None:
    for header in headings:
        level = header.get("data-level")
        if level is not None:
            secno = h.E.span({"class": "secno"}, level + ". ")
            header.prependChild(secno)
