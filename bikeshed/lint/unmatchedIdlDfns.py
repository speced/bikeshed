from __future__ import annotations

from .. import config, h, t
from .. import messages as m

# IDL dfn types that are actually emitted as defining terms in WebIDL blocks.
# Excludes prose-only types (event, permission, exception, extended-attribute)
# and legacy/declaration-only types that IDLBuilder never emits as <dfn>/<idl>.
_IDL_BLOCK_DFN_TYPES: frozenset[str] = config.idlTypes - frozenset(
    (
        "event",
        "permission",
        "exception",
        "extended-attribute",
        "serializer",
        "iterator",
        "maplike",
        "setlike",
    ),
)


def unmatchedIdlDfns(doc: t.SpecT) -> None:
    """
    Checks that every prose IDL definition matches a defining term in a normative IDL block.
    Skips prose-only IDL types, internal slots/methods (`[[...]]`), definitions inside IDL blocks,
    definitions already flagged as case-mismatched or unregistered (e.g. duplicates / `no-ref`),
    definitions with `bs-unmatched-idl-dfn` on themselves or an ancestor,
    and entries listed in `Ignored IDL Dfns`.
    """
    if not doc.md.complainAbout["unmatched-idl-dfns"]:
        return

    matched = doc.idlCddl.matchedIdlDfns
    idlBlocks: set[t.ElementT] | None = None
    defLinkIds: set[str] | None = None
    ignored: set[str] | None = None

    for el in h.findDfns(doc):
        if el in matched:
            continue
        dfnType = el.get("data-dfn-type")
        if dfnType is None or dfnType not in _IDL_BLOCK_DFN_TYPES:
            continue
        dfnId = el.get("id")
        if dfnId is None or el.hasClass("no-ref") or el.hasAttr("bs-idl-case-warned"):
            continue
        if el.treeAttr("bs-unmatched-idl-dfn") is not None:
            continue

        if idlBlocks is None:
            idlBlocks = set(doc.idlCddl.normativeIdlBlocks)
        if idlBlocks and any(anc in idlBlocks for anc in el.iterAncestors()):
            continue

        try:
            linkTexts = h.linkTextsFromElement(el)
        except h.DuplicatedLinkText as e:
            linkTexts = e.allTexts
        if not linkTexts:
            continue

        rawFor = el.get("data-dfn-for")
        forVals = config.splitForValues(rawFor) if rawFor else []
        if _isInternalSlot(linkTexts, forVals):
            continue

        if idlBlocks:
            if defLinkIds is None:
                defLinkIds = _collectIdlDefLinkIds(idlBlocks)
            if dfnId in defLinkIds:
                continue

        if not _isRegisteredInLocalRefs(doc, el, linkTexts):
            continue

        if ignored is None:
            ignored = set(doc.md.ignoredIdlDfns)
        if isIgnoredIdlDfn(ignored, dfnType, linkTexts, forVals):
            continue

        primaryLt = linkTexts[0]
        label = f"{forVals[0]}/{primaryLt}" if forVals else primaryLt
        m.lint(
            f"The prose '{dfnType}' <dfn> for '{label}' doesn't match any term in a local IDL block. "
            + "If this is intentional (or if the IDL block lives in another spec), silence this "
            + f"lint with `Ignored IDL Dfns: {label}` or an `unmatched-idl-dfn` attribute.",
            el=el,
        )


def _isInternalSlot(linkTexts: list[str], forVals: list[str]) -> bool:
    if any(lt.startswith("[[") for lt in linkTexts):
        return True
    return bool(forVals) and all(any(seg.startswith("[[") for seg in f.split("/")) for f in forVals)


def _collectIdlDefLinkIds(idlBlocks: set[t.ElementT]) -> set[str]:
    """Collect local target IDs of defining `<a>` links in IDL blocks (unnamed special ops and manual merged links)."""
    ids: set[str] = set()
    for block in idlBlocks:
        for link in block.iterElements("a"):
            if link.rareBs is None or "bs-idl-def-link" not in link.rareBs:
                continue
            href = link.get("href")
            if href and href.startswith("#"):
                ids.add(href[1:])
    return ids


def _isRegisteredInLocalRefs(doc: t.SpecT, el: t.ElementT, linkTexts: list[str]) -> bool:
    # None of `_IDL_BLOCK_DFN_TYPES` are in `config.lowercaseTypes`, so keys preserve case.
    refsDict = doc.refs.localRefs.refs
    for lt in linkTexts:
        key = lt if lt.isascii() else h.unfixTypography(lt)
        existing = refsDict.get(key)
        if existing and any(ref.el is el for ref in existing):
            return True
    return False


def isIgnoredIdlDfn(ignored: set[str], dfnType: str, linkTexts: list[str], forVals: list[str]) -> bool:
    if not ignored:
        return False
    if not forVals:
        return any(lt in ignored for lt in linkTexts)
    for forVal in forVals:
        if forVal in ignored:
            return True
        if dfnType == "argument" and forVal.partition("/")[0] in ignored:
            return True
        for lt in linkTexts:
            if f"{forVal}/{lt}" in ignored:
                return True
            if dfnType == "enum-value":
                unquoted = lt.strip('"')
                if f'{forVal}/"{unquoted}"' in ignored or (unquoted and f"{forVal}/{unquoted}" in ignored):
                    return True
    return False
