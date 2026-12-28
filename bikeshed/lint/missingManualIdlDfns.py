from __future__ import annotations

from .. import config, h, t
from .. import messages as m
from .unmatchedIdlDfns import isIgnoredIdlDfn


def missingManualIdlDfns(doc: t.SpecT) -> None:
    """
    Checks that every IDL `method` and `attribute` in a normative IDL block has a matching
    manual `<dfn>` instead of being auto-defined by the IDL block itself.
    Skips `[Default]` operations, HTML's full-reflection `[Reflect*]` attributes,
    `callback interface` members, manual `<dfn>`/`<a>` markup inside IDL blocks,
    definitions already flagged as `for`-capitalization mismatches, `ignore` subtrees,
    definitions with `bs-unmatched-idl-dfn` on themselves or an ancestor,
    and entries listed in `Ignored IDL Dfns`.
    """
    if not doc.md.complainAbout["missing-manual-idl-dfns"]:
        return

    candidates = doc.idlCddl.missingManualIdlDfns
    if not candidates:
        return

    ignored: set[str] | None = None

    for block in doc.idlCddl.normativeIdlBlocks:
        if block.treeAttr("bs-unmatched-idl-dfn") is not None or h.isIgnored(block):
            continue
        for el in block.iterElements("dfn"):
            if el not in candidates:
                continue
            if el.treeAttr("bs-unmatched-idl-dfn") is not None or h.isIgnored(el):
                continue
            dfnType = el.get("data-dfn-type")
            if dfnType is None:
                continue

            try:
                linkTexts = h.linkTextsFromElement(el)
            except h.DuplicatedLinkText as e:
                linkTexts = e.allTexts
            if not linkTexts:
                continue

            rawFor = el.get("data-dfn-for")
            forVals = config.splitForValues(rawFor) if rawFor else []

            if ignored is None:
                ignored = set(doc.md.ignoredIdlDfns)
            if isIgnoredIdlDfn(ignored, dfnType, linkTexts, forVals):
                continue

            primaryLt = linkTexts[0]
            label = f"{forVals[0]}/{primaryLt}" if forVals else primaryLt
            m.lint(
                f"The IDL '{dfnType}' '{label}' doesn't have a matching manual <dfn>. "
                + "If this is intentional, silence this lint with "
                + f"`Ignored IDL Dfns: {label}` or an `unmatched-idl-dfn` attribute.",
                el=el,
            )
