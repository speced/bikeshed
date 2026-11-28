from __future__ import annotations

from .. import config, h, t
from .. import messages as m


def unusedInternalDfns(doc: t.SpecT) -> None:
    """
    The export/noexport distinction assumes that noexport dfns are meant to be internal-only.
    If you don't actually *use* a noexport dfn, that's probably an error.
    In particular, this'll probably help find *untagged* dfns that are defaulting to noexport.
    """
    noexportDfns = [el for el in h.findDfns(doc) if warnAboutUnused(el)]
    if not noexportDfns:
        return

    hasIndex = h.hasByClass(doc, "index")
    localHrefs: set[str] = set()
    for el in h.findByTag(doc, "a", ordered=False):
        attrs = el.attrs
        if attrs is None:
            continue
        href = attrs.get("href")
        if href is None or not href.startswith("#"):
            continue
        if el.classes is not None and "self-link" in el.classes:
            continue
        if hasIndex and el.hasAncestorClass("index"):
            continue
        localHrefs.add(href[1:])

    for el in noexportDfns:
        if el.get("id") not in localHrefs:
            m.lint(
                f"Unexported dfn for '{el.textContent()}' that's not referenced locally - did you mean to export it?",
                el=el,
            )


def warnAboutUnused(el: t.ElementT) -> bool:
    return el.get("data-noexport") == "by-default" and el.get("data-dfn-type") not in config.unexportedIgnorableTypes
