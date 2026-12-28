from __future__ import annotations

from .. import config, h, t
from .. import messages as m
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


# Pre-populated WebIDL built-in Ref objects matching WebRef's webidl anchor records.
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


def _normalizeIdlSegment(text: str) -> str:
    parts = text.split()
    if len(parts) >= 2 and parts[0] == "static" and not parts[1].startswith("("):
        return "static " + "".join(parts[1:]).replace(",", ", ")
    return "".join(parts).replace(",", ", ")


def normalizeIdlWhitespace(text: str) -> str:
    # Remove all whitespace except a single space after commas and after a leading `static` keyword
    # (including after `/` in `Interface/static method(...)` argument `for` values).
    if "/" in text:
        return "/".join(_normalizeIdlSegment(part) for part in text.split("/"))
    return _normalizeIdlSegment(text)


def _formatStaticDomId(owner: str | None, rest: str, *, slot: bool = False) -> str:
    """Build a `dom-<owner>-!static-<rest>` ID, keeping `!static` outside `config.simplifyText()`."""
    ownerPart = config.simplifyText(owner) if owner else ""
    restPart = config.simplifyText(rest)
    prefix = f"dom-{ownerPart}-!static" if ownerPart else "dom-!static"
    rawId = f"{prefix}-{restPart}" if restPart else prefix
    return f"{rawId}-slot" if slot else rawId


def staticIdlDfnIds(
    dfnType: str,
    primaryDfnText: str,
    singleFor: str | None,
) -> tuple[str, str | None] | None:
    """
    Return `(id, alternateId)` with a `!static` token when an IDL definition's primary
    linking text (or, for an argument, its primary `for` method) carries a `static ` prefix.
    """
    if dfnType == "method" and primaryDfnText.startswith("static "):
        bareText = primaryDfnText.removeprefix("static ").lstrip()
        parenIdx = bareText.find("(")
        parenless = bareText[:parenIdx] if parenIdx >= 0 else bareText
        isSlot = bareText.startswith("[[")
        return (
            _formatStaticDomId(singleFor, f"{parenless}()", slot=isSlot),
            _formatStaticDomId(singleFor, bareText, slot=isSlot),
        )
    if dfnType == "attribute" and primaryDfnText.startswith("static "):
        bareText = primaryDfnText.removeprefix("static ").lstrip()
        return (_formatStaticDomId(singleFor, bareText, slot=bareText.startswith("[[")), None)
    if dfnType == "argument" and singleFor is not None:
        owner, sep, methodPart = singleFor.partition("/")
        if not sep:
            owner, methodPart = "", singleFor
        if methodPart.startswith("static "):
            bareMethod = methodPart.removeprefix("static ").lstrip()
            return (_formatStaticDomId(owner, f"{bareMethod}-{primaryDfnText}"), None)
    return None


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


def _hasExactIdlOwner(doc: t.SpecT, ownerName: str) -> bool:
    """Return True if `ownerName` matches an actual parsed IDL construct or member path in `doc.widl`."""
    if not doc.hasWidl:
        return False
    if "/" not in ownerName:
        return ownerName in doc.widl.symbolTable
    return doc.widl.find(ownerName) is not None


def _warnCaseMismatchedFor(
    doc: t.SpecT,
    linkTypes: t.AbstractSet[str],
    unmatchedCandidates: list[tuple[str, list[Ref]]],
    linkFors: t.Sequence[str],
) -> bool:
    """Warn if an unmatched IDL construct had a prose `<dfn>` whose `for` differed only in capitalization."""
    ignored = set(doc.md.ignoredIdlCase)
    loweredFors = [(lf, lf.lower()) for lf in linkFors]
    warnedEls: set[t.ElementT | None] = set()
    for idlText, candidates in unmatchedCandidates:
        idlTextLower = idlText.lower()
        idlTextUnquotedLower = idlTextLower.strip('"')
        for ref in candidates:
            if ref.type not in linkTypes or not ref.for_ or ref.el in warnedEls:
                continue
            for linkFor, linkForLower in loweredFors:
                if ignored and (
                    linkForLower in ignored
                    or f"{linkForLower}/{idlTextLower}" in ignored
                    or f"{linkForLower}/{idlTextUnquotedLower}" in ignored
                ):
                    continue
                for badFor in ref.for_:
                    if badFor != linkFor and badFor.lower() == linkForLower and not _hasExactIdlOwner(doc, badFor):
                        m.warn(
                            f"The prose <dfn> for '{idlText}' uses for='{badFor}', which differs only in capitalization from the IDL definition's '{linkFor}'. "
                            + "Because IDL names are case-sensitive, the IDL block defined a separate <dfn> instead of linking to this one. "
                            + f"If this is intentional, silence this warning with `Ignored IDL Case: {linkFor}/{idlText}`.",
                            el=ref.el,
                        )
                        if ref.el is not None:
                            ref.el.set("bs-idl-case-warned", "")
                        warnedEls.add(ref.el)
                        break
                if ref.el in warnedEls:
                    break
    return bool(warnedEls)


def findLocalManualDfn(
    doc: t.SpecT,
    idlType: str,
    linkingTexts: t.Sequence[str],
    linkFors: t.Sequence[str],
    el: t.ElementT | None = None,
) -> tuple[Ref | str | None, str, bool]:
    """
    Find a local manual `<dfn>` matching an IDL construct's `idlType`, `linkingTexts`, and `linkFors`.

    Returns `(ref, matchedText, caseWarned)`, where `caseWarned` is True when no match was found
    and a `for`-capitalization mismatch warning was emitted for a prose `<dfn>`.

    Checks exact linking texts first, then IDL spelling variations (`_foo` <-> `foo`,
    `Name` -> `Name()` for non-functionish constructs such as callbacks, and `"val"` <-> `val`
    for enum values). Does NOT expand empty-paren signatures like `foo()` to argful overloads
    such as `foo(bar)` via `localRefs.methods`; that shorthand is for prose autolinks only.
    """
    localRefs = doc.refs.localRefs
    refsDict = localRefs.refs
    linkTypes = config.linkTypeToDfnType.get(idlType) or frozenset((idlType,))
    forsToCheck: t.Sequence[str | None] = linkFors if linkFors else (None,)
    isLowercase = idlType in config.lowercaseTypes

    def fallbackGetRef(text: str, linkFor: str | None) -> Ref | str | None:
        return doc.refs.getRef(
            text=text,
            linkType=idlType,
            linkFor=linkFor,
            status="local",
            el=el,
            error=False,
        )

    def filterCandidates(candidates: list[Ref], linkFor: str | None) -> list[Ref]:
        if linkFor is None:
            matched = [r for r in candidates if r.type in linkTypes]
        else:
            matched = [r for r in candidates if r.type in linkTypes and linkFor in r.for_]
        if len(matched) > 1:
            seenUrls: set[str] = set()
            deduped: list[Ref] = []
            for r in sorted(matched, key=lambda x: x.text):
                if r.url not in seenUrls:
                    deduped.append(r)
                    seenUrls.add(r.url)
            matched = deduped
        return matched

    def hasAmbiguousForlessForeign(queryText: str) -> bool:
        forlessRefs, _, _ = doc.refs.anchorBlockRefs.queryRefs(
            linkType=idlType,
            text=queryText,
            linkFor="/",
            export=True,
        )
        forlessRefs = doc.refs.filterObsoletes(forlessRefs)
        if not forlessRefs:
            forlessRefs, _, _ = doc.refs.foreignRefs.queryRefs(
                linkType=idlType,
                text=queryText,
                linkFor="/",
                export=True,
            )
            forlessRefs = doc.refs.filterObsoletes(forlessRefs)
        return bool(forlessRefs)

    lastText = ""
    unmatchedCandidates: list[tuple[str, list[Ref]]] | None = None
    for idlText in linkingTexts:
        lastText = idlText
        queryText = idlText if idlText.isascii() else h.unfixTypography(idlText)
        if isLowercase:
            queryText = queryText.lower()

        if idlType == "dfn":
            for linkFor in forsToCheck:
                ref = fallbackGetRef(idlText, linkFor)
                if ref:
                    return ref, idlText, False
            if linkFors and (dfnCands := refsDict.get(queryText)):
                if unmatchedCandidates is None:
                    unmatchedCandidates = []
                unmatchedCandidates.append((idlText, dfnCands))
            continue

        directCandidates = refsDict.get(queryText)
        varCandidates: list[Ref] | None = None

        for linkFor in forsToCheck:
            if directCandidates:
                matched = filterCandidates(directCandidates, linkFor)
                if len(matched) == 1:
                    if linkFor is None and matched[0].for_ and hasAmbiguousForlessForeign(queryText):
                        continue
                    return matched[0], idlText, False
                if len(matched) > 1:
                    continue

            if varCandidates is None:
                varCandidates = []
                if queryText:
                    if queryText.startswith("static ") and len(queryText) > 7:
                        rest = queryText[7:]
                        if rest[0] == "_":
                            altTexts = [f"static {rest[1:]}"] if len(rest) > 1 else []
                        else:
                            altTexts = [f"static _{rest}"]
                    else:
                        altTexts = [queryText[1:] if queryText.startswith("_") else f"_{queryText}"]
                    if "(" not in queryText:
                        altTexts.append(f"{queryText}()")
                    if idlType == "enum-value":
                        if len(queryText) >= 2 and queryText[0] == '"' and queryText[-1] == '"':
                            altTexts.append(queryText[1:-1])
                        elif queryText[0] != '"':
                            altTexts.append(f'"{queryText}"')
                    for alt in altTexts:
                        if cand := refsDict.get(alt):
                            varCandidates.extend(cand)
            if varCandidates:
                matched = filterCandidates(varCandidates, linkFor)
                if len(matched) == 1:
                    if linkFor is None and matched[0].for_ and hasAmbiguousForlessForeign(queryText):
                        continue
                    return matched[0], idlText, False

        if linkFors:
            if directCandidates:
                if unmatchedCandidates is None:
                    unmatchedCandidates = []
                unmatchedCandidates.append((idlText, directCandidates))
            if varCandidates:
                if unmatchedCandidates is None:
                    unmatchedCandidates = []
                unmatchedCandidates.append((idlText, varCandidates))

    caseWarned = False
    if unmatchedCandidates is not None:
        caseWarned = _warnCaseMismatchedFor(doc, linkTypes, unmatchedCandidates, linkFors)
    return None, lastText, caseWarned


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
