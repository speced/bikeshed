from __future__ import annotations

from .. import config, t
from ..refs.ref import Ref


class _BuiltinSpec(t.NamedTuple):
    name: str
    linkType: str
    frag: str


def parseForcedInterfaces(el: t.ElementT) -> set[str] | None:
    """Parse `bs-dfn-force` attribute tokens into forced interface names (or None if unset)."""
    rawForce = el.treeAttr("bs-dfn-force")
    if not rawForce:
        return None
    return {x.removesuffix("<interface>") for x in rawForce.split()}


def canPreResolveLinks(el: t.ElementT) -> bool:
    """Return True if no ancestor link-override attrs prevent pre-resolving IDL links inside `el`."""
    return not (
        el.treeAttr("bs-link-spec")
        or el.treeAttr("bs-link-status")
        or el.treeAttr("bs-link-for")
        or el.treeAttr("bs-link-for-hint")
    )


# Pre-populated WebIDL built-in Ref objects matching Shepherd's webidl anchor records.
# Used as a fast path for IDL-block links when not building WebIDL itself and not overridden
# locally, via <pre class=anchors>, or via link-defaults.
_WEBIDL_BUILTIN_SPECS: tuple[_BuiltinSpec, ...] = (
    _BuiltinSpec("DOMString", "interface", "idl-DOMString"),
    _BuiltinSpec("USVString", "interface", "idl-USVString"),
    _BuiltinSpec("ByteString", "interface", "idl-ByteString"),
    _BuiltinSpec("boolean", "interface", "idl-boolean"),
    _BuiltinSpec("byte", "interface", "idl-byte"),
    _BuiltinSpec("octet", "interface", "idl-octet"),
    _BuiltinSpec("short", "interface", "idl-short"),
    _BuiltinSpec("unsigned short", "interface", "idl-unsigned-short"),
    _BuiltinSpec("long", "interface", "idl-long"),
    _BuiltinSpec("unsigned long", "interface", "idl-unsigned-long"),
    _BuiltinSpec("long long", "interface", "idl-long-long"),
    _BuiltinSpec("unsigned long long", "interface", "idl-unsigned-long-long"),
    _BuiltinSpec("float", "interface", "idl-float"),
    _BuiltinSpec("unrestricted float", "interface", "idl-unrestricted-float"),
    _BuiltinSpec("double", "interface", "idl-double"),
    _BuiltinSpec("unrestricted double", "interface", "idl-unrestricted-double"),
    _BuiltinSpec("undefined", "interface", "idl-undefined"),
    _BuiltinSpec("bigint", "interface", "idl-bigint"),
    _BuiltinSpec("object", "interface", "idl-object"),
    _BuiltinSpec("ArrayBuffer", "interface", "idl-ArrayBuffer"),
    _BuiltinSpec("DataView", "interface", "idl-DataView"),
    _BuiltinSpec("Int8Array", "interface", "idl-Int8Array"),
    _BuiltinSpec("Int16Array", "interface", "idl-Int16Array"),
    _BuiltinSpec("Int32Array", "interface", "idl-Int32Array"),
    _BuiltinSpec("Uint8Array", "interface", "idl-Uint8Array"),
    _BuiltinSpec("Uint16Array", "interface", "idl-Uint16Array"),
    _BuiltinSpec("Uint32Array", "interface", "idl-Uint32Array"),
    _BuiltinSpec("Uint8ClampedArray", "interface", "idl-Uint8ClampedArray"),
    _BuiltinSpec("Float16Array", "interface", "idl-Float16Array"),
    _BuiltinSpec("Float32Array", "interface", "idl-Float32Array"),
    _BuiltinSpec("Float64Array", "interface", "idl-Float64Array"),
    _BuiltinSpec("any", "interface", "idl-any"),
    _BuiltinSpec("Promise", "interface", "idl-promise"),
    _BuiltinSpec("FrozenArray", "interface", "idl-frozen-array"),
    _BuiltinSpec("ObservableArray", "interface", "idl-observable-array"),
    _BuiltinSpec("sequence", "dfn", "idl-sequence"),
    _BuiltinSpec("record", "dfn", "idl-record"),
    _BuiltinSpec("iterable", "dfn", "dfn-iterable"),
    _BuiltinSpec("maplike", "dfn", "dfn-maplike"),
    _BuiltinSpec("setlike", "dfn", "dfn-setlike"),
)

_WEBIDL_BUILTIN_REFS: dict[tuple[str, str], Ref] = {
    (spec.name, spec.linkType): Ref(
        text=spec.name,
        displayText=spec.name,
        type=spec.linkType,
        status="current",
        spec="webidl",
        shortname="webidl",
        level="1",
        url=f"https://webidl.spec.whatwg.org/#{spec.frag}",
        export=True,
        normative=True,
        for_=[],
    )
    for spec in _WEBIDL_BUILTIN_SPECS
}


def normalizeIdlWhitespace(text: str) -> str:
    # Remove all whitespace, then add a single space after commas.
    return "".join(text.split()).replace(",", ", ")


def resolveWebIDLBuiltin(
    doc: t.SpecT,
    text: str,
    linkType: str,
    cache: dict[tuple[str, str], Ref | None],
) -> Ref | None:
    """Return the pre-populated WebIDL built-in `Ref` if safe to bypass `getRef`, else `None`."""
    key = (text, linkType)
    if key in cache:
        return cache[key]
    ref = _WEBIDL_BUILTIN_REFS.get(key)
    if ref is None:
        cache[key] = None
        return None
    refsMgr = doc.refs
    if (
        refsMgr.shortname == "webidl"
        or "webidl" in refsMgr.ignoredSpecs
        or any(old == "webidl" for old, _ in refsMgr.replacedSpecs)
    ):
        cache[key] = None
        return None
    if text in refsMgr.localRefs.refs or text in refsMgr.anchorBlockRefs.refs:
        cache[key] = None
        return None
    for candText in (text, text.lower()):
        defaults = refsMgr.defaultSpecs.get(candText)
        if defaults:
            for dfnSpec, dfnType, dfnStatus, _ in defaults:
                if (dfnSpec != "webidl" or dfnStatus not in (None, "current")) and config.linkTypeIn(dfnType, linkType):
                    cache[key] = None
                    return None
    cache[key] = ref
    return ref


def findLocalManualDfn(
    doc: t.SpecT,
    idlType: str,
    linkingTexts: t.Sequence[str],
    linkFors: t.Sequence[str],
    el: t.ElementT | None = None,
) -> tuple[Ref | str | None, str]:
    """
    Fast local-only lookup matching `doc.refs.getRef(..., status='local', error=False)`.
    Checks `localRefs.refs` directly in O(1) and only falls back to full `getRef` on
    ambiguous matches, `dfn` conjugations, or IDL text variations (`_foo`, `foo()`, enum quotes).

    Returns `(refOrSentinel, matchedText)`, where a `str` sentinel (e.g. `"ambiguous"` from
    `ReferenceManager.getRef(..., error=False)`) indicates a non-unique/failed lookup and is
    treated identically to `None` by callers. Keep variation checks in sync with
    `ReferenceManager.queryRefs()` (`bikeshed/refs/manager.py`).
    """
    localRefs = doc.refs.localRefs
    refsDict = localRefs.refs
    localMethods = localRefs.methods
    linkTypes = config.linkTypeToDfnType.get(idlType) or frozenset((idlType,))
    forsToCheck: t.Sequence[str | None] = linkFors if linkFors else (None,)

    def fallbackGetRef(text: str, linkFor: str | None) -> Ref | str | None:
        return doc.refs.getRef(
            text=text,
            linkType=idlType,
            linkFor=linkFor,
            status="local",
            el=el,
            error=False,
        )

    lastText = ""
    for idlText in linkingTexts:
        lastText = idlText
        if idlType == "dfn":
            for linkFor in forsToCheck:
                ref = fallbackGetRef(idlText, linkFor)
                if ref:
                    return ref, idlText
            continue

        directCandidates = refsDict.get(idlText)
        hasVariation = False
        if not directCandidates:
            alt1 = idlText[1:] if idlText.startswith("_") else ("_" + idlText)
            if alt1 in refsDict:
                hasVariation = True
            elif "(" not in idlText and (
                (idlText + "()") in refsDict or (localMethods and (idlText + "()") in localMethods)
            ):
                hasVariation = True
            elif idlText.endswith("()") and localMethods and idlText in localMethods:
                hasVariation = True
            elif idlType == "enum-value":
                altQuote = (
                    idlText[1:-1] if len(idlText) >= 2 and idlText[0] == '"' and idlText[-1] == '"' else f'"{idlText}"'
                )
                if altQuote in refsDict:
                    hasVariation = True

        for linkFor in forsToCheck:
            if directCandidates:
                if linkFor is None:
                    matched = [r for r in directCandidates if r.type in linkTypes]
                else:
                    matched = [r for r in directCandidates if r.type in linkTypes and linkFor in r.for_]
                if len(matched) == 1:
                    if linkFor is not None or not matched[0].for_:
                        return matched[0], idlText
                    # For-less match on a for-full local ref requires getRef's ambiguity check.
                    ref = fallbackGetRef(idlText, linkFor)
                    if ref:
                        return ref, idlText
                    continue
                if len(matched) > 1:
                    ref = fallbackGetRef(idlText, linkFor)
                    if ref:
                        return ref, idlText
                    continue
            if hasVariation or (
                directCandidates and idlText.endswith("()") and localMethods and idlText in localMethods
            ):
                ref = fallbackGetRef(idlText, linkFor)
                if ref:
                    return ref, idlText
    return None, lastText


def mergeManualDfnLinkingTexts(
    dfn: t.ElementT,
    idlLinkingTexts: t.Sequence[str],
    updatedLocalDfns: dict[t.ElementT, list[str]],
) -> None:
    """
    Merge auto-generated IDL linking texts onto a matched manual `<dfn>`, updating `data-lt`
    only when changed and recording only genuinely new linking texts for `localRefs` registration.
    """
    oldLt = dfn.get("data-lt")
    if (
        len(idlLinkingTexts) == 1
        and oldLt == idlLinkingTexts[0]
        and " " not in oldLt
        and "\t" not in oldLt
        and "\n" not in oldLt
        and "," not in oldLt
    ):
        return
    oldParts = oldLt.split("|") if oldLt is not None else []
    oldRawSet = set(oldParts)
    newParts = [normalizeIdlWhitespace(x) for x in idlLinkingTexts]
    for lt in (normalizeIdlWhitespace(x) for x in oldParts):
        if lt not in newParts:
            newParts.append(lt)
    newLt = "|".join(newParts)
    if newLt != oldLt:
        dfn.set("data-lt", newLt)
    added = [lt for lt in newParts if lt not in oldRawSet]
    if added:
        existingAdded = updatedLocalDfns.get(dfn)
        if existingAdded is None:
            updatedLocalDfns[dfn] = added
        else:
            for lt in added:
                if lt not in existingAdded:
                    existingAdded.append(lt)
