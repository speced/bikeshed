"""Table of Contents generation (`addTOCSection`)."""

from __future__ import annotations

from .. import h, t
from .. import messages as m
from ..translate import _t
from .core import getFillContainer


def addTOCSection(doc: t.SpecT) -> None:
    """Build the nested `<ol class="toc">` Table of Contents from document headings."""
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
    # containers[1] holds the outer `toc` container, and containers[2] holds the top-level <ol>
    # (because <h2>s and below are all that should show up in your doc).
    # Whenever we hit a heading of level N, we append an <li> for it to containers[N],
    # and create a new <ol> at containers[N+1] to hold its child sections (nested inside the <li>).
    # We'll clean up empty subsections at the end.
    # containers[0] makes levels map directly to indexes, and containers[7] avoids IndexErrors for <h6>s.
    # If a heading specifies it shouldn't be in the ToC, it sets containers[N+1] to None
    # to indicate that no children should go there.
    previousLevel = 1
    containers: list[t.ElementT | None] = [None, None, None, None, None, None, None, None]
    containers[1] = toc
    containers[2] = toc.appendChild(h.E.ol({"class": "toc"}))
    for header in h.findHeadings(doc):
        level = int(header.tag[-1])
        container = containers[level]
        if level > previousLevel + 1:
            # Jumping two levels is a no-no.
            m.die(
                f"Heading level jumps more than one level, from h{previousLevel} to h{level}.",
                el=header,
            )
            return

        addToTOC = True
        if header.hasClass("no-toc"):
            # Hit a no-toc, suppress the entire section.
            addToTOC = False
        elif container is None:
            addToTOC = False
        elif doc.md.maxToCDepth is not None and (level - 1) > doc.md.maxToCDepth:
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
