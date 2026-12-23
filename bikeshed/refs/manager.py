from __future__ import annotations

import dataclasses
import json
import random
import re
from collections import defaultdict

from .. import biblio, config, constants, h, retrieve, t
from .. import messages as m
from . import headingdata, source, utils
from .ref import Ref
from .utils import LinkFailure

if t.TYPE_CHECKING:
    from ..idl.builders import NewIdlDfn

    SpecDataT: t.TypeAlias = dict[str, str]


# Kept as a bare 8-tuple (not NamedTuple) because `getRef()` allocates and hashes it on every autolink lookup:
# (linkType, text, spec, status, statusHint, linkFor, explicitFor, linkForHint).
RefCacheKeyT: t.TypeAlias = tuple[
    str,
    str,
    str | None,
    str | None,
    str,
    str | tuple[str, ...] | None,
    bool,
    str | None,
]


_DESCRIPTOR_FOR_RE = re.compile(r"@[a-zA-Z0-9-_]+/(.*)")


def _parseLocalDfnFors(dfnForAttr: str | None) -> tuple[list[str], list[str]]:
    if not dfnForAttr:
        return [], []
    rawFors = config.splitForValues(dfnForAttr)
    if not rawFors:
        return [], []
    if len(rawFors) == 1:
        term = rawFors[0]
        if term.startswith("@") and (match := _DESCRIPTOR_FOR_RE.match(term)):
            bare = match.group(1).strip()
            if bare != term:
                return rawFors, sorted((term, bare))
        return rawFors, rawFors
    checkFors = sorted(set(rawFors))
    dfnFor = set(checkFors)
    for term in checkFors:
        if term.startswith("@") and (match := _DESCRIPTOR_FOR_RE.match(term)):
            # Saying a value is for a descriptor with @foo/bar
            # should also make it for the bare descriptor bar.
            dfnFor.add(match.group(1).strip())
    # Convert back into a sorted list now, for easier JSONing.
    return checkFors, sorted(dfnFor)


@dataclasses.dataclass(slots=True)
class CachedRef:
    ref: Ref | None
    error: str | None = None


class ReferenceManager:
    __slots__ = [
        "anchorBlockRefs",
        "biblioKeys",
        "biblioNumericSuffixes",
        "biblios",
        "cachedRefs",
        "dataFile",
        "defaultSpecs",
        "defaultStatus",
        "foreignRefs",
        "headings",
        "ignoredSpecs",
        "loadedBiblioGroups",
        "localRefs",
        "preferredBiblioNames",
        "replacedSpecs",
        "shortname",
        "specLevel",
        "specs",
        "testing",
        "vshortname",
    ]

    def __init__(
        self,
        defaultStatus: str | None = None,
        fileRequester: t.DataFileRequester | None = None,
        testing: bool = False,
    ) -> None:
        self.dataFile: t.DataFileRequester
        if fileRequester is None:
            self.dataFile = retrieve.defaultRequester
        else:
            self.dataFile = fileRequester

        self.testing: bool = testing

        # Dict of {spec vshortname => spec data}
        self.specs: dict[str, SpecDataT] = {}

        # Dict of {linking text => link-defaults data}
        self.defaultSpecs: t.LinkDefaultsT = defaultdict(list)

        # Set of spec vshortnames to remove from consideration when there are other possible anchors
        self.ignoredSpecs: set[str] = set()

        # Set of (obsolete spec vshortname, replacing spec vshortname), when both obsolete and replacing specs are possible anchors
        self.replacedSpecs: set[tuple[str, str]] = set()

        # Dict of {biblio term => biblio data}
        # Sparsely populated, with more loaded on demand
        self.biblios: defaultdict[str, list[biblio.BiblioEntry]] = defaultdict(list)
        self.loadedBiblioGroups: dict[str, biblio.BiblioGroup] = {}

        # Most of the biblio keys, for biblio near-miss correction
        # (Excludes dated versions, and all huge "foo\d+" groups that can't usefully correct typos.)
        self.biblioKeys: set[str] = set()

        # Dict of {suffixless key => [keys with numeric suffixes]}
        # (So you can tell when it's appropriate to default a numeric-suffix ref to a suffixless one.)
        self.biblioNumericSuffixes: dict[str, list[str]] = {}

        # Dict of {base key name => preferred display name}
        self.preferredBiblioNames: dict[str, str] = {}

        # Dict of {spec vshortname => headings}
        self.headings: dict[str, headingdata.SpecHeadings] = {}

        self.cachedRefs: dict[RefCacheKeyT, CachedRef] = {}

        self.defaultStatus: str
        if defaultStatus is None:
            self.defaultStatus = constants.refStatus.current
        else:
            self.defaultStatus = constants.refStatus[defaultStatus]

        self.localRefs: source.RefSource = source.RefSource("local", fileRequester=fileRequester)
        self.anchorBlockRefs: source.RefSource = source.RefSource("anchor-block", fileRequester=fileRequester)
        self.foreignRefs: source.RefSource = source.RefSource(
            "foreign",
            specs=self.specs,
            ignored=self.ignoredSpecs,
            replaced=self.replacedSpecs,
            fileRequester=fileRequester,
        )
        self.shortname: str | None = None
        self.specLevel: str | None = None
        self.vshortname: str | None = None

    def close(self) -> None:
        """Close any open mmap-backed anchor stores."""
        self.foreignRefs.close()

    def initializeRefs(self, datablocks: t.ModuleType, doc: t.SpecT | None = None) -> None:
        """
        Load up the xref data
        This is oddly split up into sub-functions to make it easier to track performance.
        """

        def initSpecs() -> None:
            self.specs.update(json.loads(self.dataFile.fetch("specs.json", str=True)))

        initSpecs()

        def initMethods() -> None:
            if self.foreignRefs.initIndexedMethods():
                return
            for arglessSig, argfulls in json.loads(self.dataFile.fetch("methods.json", str=True)).items():
                self.foreignRefs.methods[arglessSig] = source.decodeMethodVariants(arglessSig, argfulls)

        initMethods()

        def initFors() -> None:
            if self.foreignRefs.initIndexedFors():
                return
            self.foreignRefs.fors.update(json.loads(self.dataFile.fetch("fors.json", str=True)))

        initFors()

        def initLinkDefaults() -> None:
            ldData = self.dataFile.fetch("link-defaults.infotree").read()
            datablocks.transformInfo(ldData, None, doc=doc)

        initLinkDefaults()

        if doc and doc.useConfig:
            configAnchorsPath = config.configPath("anchors.bsdata")
            try:
                with open(configAnchorsPath, encoding="utf-8") as fh:
                    datablocks.transformAnchors(fh.read(), None, doc=doc)
            except OSError:
                pass
            configLinkDefaultsPath = config.configPath("link-defaults.infotree")
            try:
                with open(configLinkDefaultsPath, encoding="utf-8") as fh:
                    datablocks.transformInfo(fh.read(), None, doc=doc)
            except OSError:
                pass

        if doc and doc.inputSource and doc.inputSource.hasDirectory():
            # Get local anchor data
            shouldGetLocalAnchorData = doc.md.externalInfotrees["anchors.bsdata"]
            if not shouldGetLocalAnchorData and doc.inputSource.cheaplyExists("anchors.bsdata"):
                m.warn(
                    "Found anchors.bsdata next to the specification without a matching\n"
                    + "External Infotrees: anchors.bsdata yes\n"
                    + "in the metadata. This data won't be found when building via a URL.",
                )
                # We should remove this after giving specs time to react to the warning:
                shouldGetLocalAnchorData = True
            if shouldGetLocalAnchorData:
                try:
                    anchorFile = doc.inputSource.relative("anchors.bsdata")
                    if not anchorFile:
                        raise OSError
                    anchorData = anchorFile.read().content
                    datablocks.transformAnchors(anchorData, None, doc=doc)
                except OSError:
                    m.warn("anchors.bsdata not found despite being listed in the External Infotrees metadata.")

            # Get local link defaults
            shouldGetLocalLinkDefaults = doc.md.externalInfotrees["link-defaults.infotree"]
            if not shouldGetLocalLinkDefaults and doc.inputSource.cheaplyExists("link-defaults.infotree"):
                m.warn(
                    "Found link-defaults.infotree next to the specification without a matching\n"
                    + "External Infotrees: link-defaults.infotree yes\n"
                    + "in the metadata. This data won't be found when building via a URL.",
                )
                # We should remove this after giving specs time to react to the warning:
                shouldGetLocalLinkDefaults = True
            if shouldGetLocalLinkDefaults:
                try:
                    ldFile = doc.inputSource.relative("link-defaults.infotree")
                    if not ldFile:
                        raise OSError
                    ldData = ldFile.read().content
                    datablocks.transformInfo(ldData, None, doc=doc)
                except OSError:
                    m.warn("link-defaults.infotree not found despite being listed in the External Infotrees metadata.")

    def fetchHeadings(self, spec: str) -> headingdata.SpecHeadings:
        if spec in self.headings:
            return self.headings[spec]
        with self.dataFile.fetch("headings", f"headings-{spec}.json", okayToFail=True) as fh:
            try:
                data = json.load(fh)
            except ValueError:
                # JSON couldn't be decoded, *should* only be because of empty file
                data = {}
            specHeadings = headingdata.SpecHeadings(spec, data)
            self.headings[spec] = specHeadings
            return specHeadings

    def fetchHeading(
        self,
        spec: str,
        id: str,
        status: str | None = None,
        el: t.ElementT | None = None,
    ) -> dict[str, str] | None:
        specHeadings = self.fetchHeadings(spec)
        if status is None:
            status = self.defaultStatus
        return specHeadings.get(id, status, el)

    def initializeBiblio(self, doc: t.SpecT) -> None:
        self.biblioKeys.update(json.loads(self.dataFile.fetch("biblio-keys.json", str=True)))
        self.biblioNumericSuffixes.update(json.loads(self.dataFile.fetch("biblio-numeric-suffixes.json", str=True)))

        # Get local bibliography data, then user config bibliography data (keeping spec-local ahead of config at order=2).
        storage: t.BiblioStorageT = defaultdict(list)
        biblioPaths: list[str] = []
        localBiblioPath = config.docPath(doc, "biblio.json")
        if localBiblioPath:
            biblioPaths.append(localBiblioPath)
        if doc.useConfig:
            biblioPaths.append(config.configPath("biblio.json"))
        for biblioPath in biblioPaths:
            try:
                with open(biblioPath, encoding="utf-8") as fh:
                    biblio.processSpecrefBiblioFile(fh.read(), storage, order=2)
            except OSError:
                # Missing file is fine
                pass
        for k, vs in storage.items():
            self.biblioKeys.add(k)
            self.biblios[k].extend(vs)

        # Hardcode RFC2119, used in most spec's boilerplates,
        # to avoid having to parse the entire biblio-rf.data file for this single reference.
        self.biblioKeys.add("rfc2119")
        self.biblios["rfc2119"].append(
            biblio.NormalBiblioEntry(
                linkText="rfc2119",
                date="March 1997",
                status="Best Current Practice",
                title="Key words for use in RFCs to Indicate Requirement Levels",
                snapshotURL="https://datatracker.ietf.org/doc/html/rfc2119",
                order=3,
                authors=["S. Bradner"],
            ),
        )

    def setSpecData(self, doc: t.SpecT) -> None:
        if doc.md.defaultRefStatus:
            self.defaultStatus = doc.md.defaultRefStatus
        elif doc.doctype.status:
            if "TR" in doc.doctype.status.requires:
                self.defaultStatus = constants.refStatus.snapshot
            else:
                self.defaultStatus = constants.refStatus.current
        self.shortname = doc.md.shortname
        self.specLevel = doc.md.level
        self.vshortname = doc.md.vshortname

        for term, defaults in doc.md.linkDefaults.items():
            for default in defaults:
                self.defaultSpecs[term].append(default)

        # Need to get a real versioned shortname,
        # with the possibility of overriding the "shortname-level" pattern.
        self.removeSameSpecRefs()

    def removeSameSpecRefs(self) -> None:
        # Kill all the non-local anchors with the same shortname as the current spec,
        # so you don't end up accidentally linking to something that's been removed from the local copy.
        # TODO: This is dumb.
        for _, refs in self.foreignRefs.refs.items():
            for ref in refs:
                if ref.status != "local" and ref.shortname.rstrip() == self.shortname:
                    ref.export = False
        self.cachedRefs.clear()

    def _registerLocalDfnTexts(
        self,
        el: t.ElementT,
        elId: str,
        linkType: str,
        linkTexts: t.Iterable[str],
        *,
        checkFors: list[str],
        dfnForList: list[str],
        skipIfSameEl: bool = False,
    ) -> None:
        localRefs = self.localRefs
        refsDict = localRefs.refs
        forsDict = localRefs.fors
        spec = self.vshortname
        shortname = self.shortname
        level = self.specLevel
        url = "#" + elId
        isLowercase = linkType in config.lowercaseTypes
        for linkText in linkTexts:
            if not linkText.isascii():
                linkText = h.unfixTypography(linkText)
            refKey, displayKey = config.adjustKey(linkText, linkType) if isLowercase else (linkText, linkText)
            existing = refsDict.get(refKey)
            if existing:
                if not checkFors:
                    dupFound = False
                    sameElFound = False
                    for r in existing:
                        if r.type == linkType and not r.for_:
                            if r.el is not el:
                                dupFound = True
                                break
                            sameElFound = True
                    if dupFound:
                        m.die(
                            f"Multiple local '{linkType}' <dfn>s have the same linking text '{refKey}'.",
                            el=el,
                        )
                        continue
                    if skipIfSameEl and sameElFound:
                        continue
                else:
                    encounteredError = False
                    alreadyRegistered = skipIfSameEl
                    for singleFor in checkFors:
                        matchedSameEl = False
                        for r in existing:
                            if r.type == linkType and singleFor in r.for_:
                                if r.el is not el:
                                    encounteredError = True
                                    m.die(
                                        f"Multiple local '{linkType}' <dfn>s for '{singleFor}' have the same linking text '{refKey}'.",
                                        el=el,
                                    )
                                    break
                                matchedSameEl = True
                        if encounteredError:
                            break
                        if not matchedSameEl:
                            alreadyRegistered = False
                    if encounteredError or alreadyRegistered:
                        continue
            ref = Ref(
                text=refKey,
                displayText=displayKey,
                type=linkType,
                status="local",
                spec=spec,
                shortname=shortname,
                level=level,
                url=url,
                export=True,
                normative=True,
                for_=dfnForList,
                el=el,
            )
            refsDict[refKey].append(ref)
            for for_ in dfnForList:
                forsDict[for_].append(refKey)
            parenIdx = refKey.find("(")
            if parenIdx > 0 and parenIdx + 1 < len(refKey) and refKey[parenIdx + 1] != ")":
                localRefs.addMethodVariants(refKey, dfnForList, shortname)

    def addLocalDfns(self, dfns: t.Iterable[t.ElementT]) -> None:
        for el in dfns:
            if el.hasClass("no-ref"):
                continue
            elId = el.get("id")
            assert elId is not None
            try:
                linkTexts = h.linkTextsFromElement(el)
            except h.DuplicatedLinkText as e:
                m.die(
                    f"The term '{e.offendingText}' is in both lt and local-lt.",
                    el=e.el,
                )
                linkTexts = e.allTexts
            if not linkTexts:
                continue
            linkType = el.treeAttr("data-dfn-type")
            if linkType not in config.dfnTypes:
                m.die(f"Unknown local dfn type '{linkType}'.", el=el)
                continue
            checkFors, dfnForList = _parseLocalDfnFors(el.treeAttr("data-dfn-for"))
            self._registerLocalDfnTexts(
                el,
                elId,
                linkType,
                linkTexts,
                checkFors=checkFors,
                dfnForList=dfnForList,
            )
        self.cachedRefs.clear()

    def addIdlLocalDfns(
        self,
        idlDfns: t.Iterable[NewIdlDfn],
    ) -> None:
        """
        Fast-path local dfn registration for auto-generated IDL `<dfn>` elements whose
        type, linking texts, and `for` lists are already known from the WebIDL AST.
        """
        for el, linkType, linkingTexts, rawFors in idlDfns:
            elId = el.attrs.get("id") if el.attrs is not None else None
            if elId is None:
                continue
            dfnForList = sorted(set(rawFors)) if len(rawFors) > 1 else rawFors
            self._registerLocalDfnTexts(
                el,
                elId,
                linkType,
                linkingTexts,
                checkFors=dfnForList,
                dfnForList=dfnForList,
            )
        self.cachedRefs.clear()

    def addLocalDfnTexts(self, dfn: t.ElementT, extraLinkTexts: t.Iterable[str]) -> None:
        """
        Register only newly added linking texts (e.g. optional-argument method aliases)
        for an already-classified manual local `<dfn>`, avoiding duplicate `Ref` entries.
        """
        if dfn.hasClass("no-ref"):
            return
        elId = dfn.get("id")
        if elId is None:
            return
        linkType = dfn.treeAttr("data-dfn-type")
        if linkType not in config.dfnTypes:
            m.die(f"Unknown local dfn type '{linkType}'.", el=dfn)
            return
        checkFors, dfnForList = _parseLocalDfnFors(dfn.treeAttr("data-dfn-for"))
        self._registerLocalDfnTexts(
            dfn,
            elId,
            linkType,
            extraLinkTexts,
            checkFors=checkFors,
            dfnForList=dfnForList,
            skipIfSameEl=True,
        )
        self.cachedRefs.clear()

    def updateLocalDfnUrls(self, renamedIds: t.Mapping[t.ElementT, str]) -> None:
        """
        Keep already-registered local `Ref` URLs in sync when `h.dedupIDs()` renames a `<dfn>`
        element's `id` (e.g. when an earlier IDL `<dfn>` collides with a later manual `<dfn>`).
        """
        if not renamedIds or not self.localRefs.refs:
            return
        changed = False
        for refList in self.localRefs.refs.values():
            for ref in refList:
                if ref.el is not None and (newId := renamedIds.get(ref.el)) is not None:
                    newUrl = "#" + newId
                    if ref.url != newUrl:
                        ref.url = newUrl
                        changed = True
        if changed:
            self.cachedRefs.clear()

    def filterObsoletes(self, refs: list[Ref]) -> list[Ref]:
        return utils.filterObsoletes(
            refs,
            replacedSpecs=self.replacedSpecs,
            ignoredSpecs=self.ignoredSpecs,
            localShortname=self.shortname,
            localSpec=self.vshortname,
        )

    def queryAllRefs(self, **kwargs: t.Any) -> list[Ref]:
        r1, _, _ = self.localRefs.queryRefs(**kwargs)
        r2, _, _ = self.anchorBlockRefs.queryRefs(**kwargs)
        r3, _, _ = self.foreignRefs.queryRefs(**kwargs)
        refs = r1 + r2 + r3
        if kwargs.get("ignoreObsoletes") is True:
            refs = self.filterObsoletes(refs)
        return refs

    def getRef(
        self,
        *,
        linkType: str,
        text: str,
        spec: str | None = None,
        status: str | None = None,
        statusHint: str | None = None,
        linkFor: str | list[str] | None = None,
        explicitFor: bool = False,
        linkForHint: str | None = None,
        error: bool = True,
        el: t.ElementT | None = None,
    ) -> Ref | str | None:
        # If error is False, this function just shuts up and returns a reference or None
        # Otherwise, it pops out debug messages for the user,
        # and might return an error message as a str.

        if not text.isascii():
            text = h.unfixTypography(text)
        if linkType in config.lowercaseTypes:
            text = text.lower()
        if spec is not None:
            spec = spec.lower()
        if statusHint is None:
            statusHint = self.defaultStatus
        if status is not None and status not in config.linkStatuses:
            if error:
                m.die(
                    f"Unknown spec status '{status}'. Status must be {config.englishFromList(config.linkStatuses)}.",
                    el=el,
                )
            return None

        key: RefCacheKeyT = (
            linkType,
            text,
            spec,
            status,
            statusHint,
            tuple(linkFor) if isinstance(linkFor, list) else linkFor,
            explicitFor,
            linkForHint,
        )
        cached = self.cachedRefs.get(key)
        if cached is None:
            cached = self._getRef(
                linkType=linkType,
                text=text,
                spec=spec,
                status=status,
                statusHint=statusHint,
                linkFor=linkFor,
                explicitFor=explicitFor,
                linkForHint=linkForHint,
            )
            self.cachedRefs[key] = cached
        if error and cached.error:
            m.linkerror(cached.error, el=el)
        if cached.ref:
            return cached.ref
        if error and cached.error:
            return cached.error
        return None

    def _getRef(
        self,
        *,
        linkType: str,
        text: str,
        spec: str | None,
        status: str | None,
        statusHint: str,
        linkFor: str | list[str] | None,
        explicitFor: bool,
        linkForHint: str | None,
    ) -> CachedRef:
        # Local refs always get precedence, unless you manually specified a spec.
        if spec is None:
            localRefs, _, _ = self.localRefs.queryRefs(
                linkType=linkType,
                text=text,
                linkFor=linkFor,
                linkForHint=linkForHint,
                explicitFor=explicitFor,
            )
            # If the autolink was for-less, it found a for-full local link,
            # but there was a for-less version in a foreign spec,
            # emit a warning (unless it was supressed).
            if localRefs and linkFor is None and any(x.for_ for x in localRefs):
                forlessRefs, _, _ = self.anchorBlockRefs.queryRefs(
                    linkType=linkType,
                    text=text,
                    linkFor="/",
                    export=True,
                )
                forlessRefs = self.filterObsoletes(forlessRefs)
                if not forlessRefs:
                    forlessRefs, _, _ = self.foreignRefs.queryRefs(
                        linkType=linkType,
                        text=text,
                        linkFor="/",
                        export=True,
                    )
                forlessRefs = self.filterObsoletes(forlessRefs)
                if forlessRefs:
                    err = reportAmbiguousForlessLink(text, forlessRefs, localRefs)
                    return CachedRef(ref=None, error=err)
            if len(localRefs) == 1:
                return CachedRef(ref=localRefs[0])
            elif len(localRefs) > 1:
                if self.testing:
                    # Generate a stable answer
                    chosenRef = sorted(localRefs, key=lambda x: x.url)[0]
                else:
                    # CHAOS MODE (so you're less likely to rely on it)
                    chosenRef = random.choice(localRefs)  # noqa: S311
                err = f"Multiple possible '{linkType}' local refs for '{text}'.\nRandomly chose one of them; other instances might get a different random choice."
                return CachedRef(ref=chosenRef, error=err)

        if status == "local":
            # Already checked local refs, can early-exit now.
            return CachedRef(ref=None)

        # Take defaults into account
        if not spec or not status or not linkFor:
            variedTexts = [v for v in utils.linkTextVariations(text, linkType) if v in self.defaultSpecs]
            if variedTexts:
                for dfnSpec, dfnType, dfnStatus, dfnFor in reversed(self.defaultSpecs[variedTexts[0]]):
                    if not config.linkTypeIn(dfnType, linkType):
                        continue
                    if linkFor and dfnFor:
                        if isinstance(linkFor, str) and linkFor != dfnFor:
                            continue
                        if dfnFor not in linkFor:
                            continue
                    spec = spec or dfnSpec
                    status = status or dfnStatus
                    linkFor = linkFor or dfnFor
                    linkType = dfnType
                    break

        # Then anchor-block refs get preference
        blockRefs, _, _ = self.anchorBlockRefs.queryRefs(
            linkType=linkType,
            text=text,
            spec=spec,
            linkFor=linkFor,
            linkForHint=linkForHint,
            explicitFor=explicitFor,
        )
        if blockRefs and linkFor is None and any(x.for_ for x in blockRefs):
            forlessRefs, _, _ = self.foreignRefs.queryRefs(
                linkType=linkType,
                text=text,
                linkFor="/",
                export=True,
            )
            forlessRefs = self.filterObsoletes(forlessRefs)
            if forlessRefs:
                err = reportAmbiguousForlessLink(text, forlessRefs, blockRefs)
                return CachedRef(ref=None, error=err)
        if len(blockRefs) == 1:
            return CachedRef(ref=blockRefs[0])
        elif len(blockRefs) > 1:
            err = reportMultiplePossibleRefs(
                simplifyPossibleRefs(blockRefs),
                linkText=text,
                linkType=linkType,
                linkFor=linkFor,
                defaultRef=blockRefs[0],
            )
            return CachedRef(ref=blockRefs[0], error=err)

        # Get the relevant refs
        if spec is None:
            export = True
        else:
            export = None
        refs, failure, oldRefs = self.foreignRefs.queryRefs(
            text=text,
            linkType=linkType,
            spec=spec,
            status=status,
            statusHint=statusHint,
            linkFor=linkFor,
            linkForHint=linkForHint,
            explicitFor=explicitFor,
            export=export,
            ignoreObsoletes=True,
        )

        if (
            failure
            and linkType in ("argument", "idl")
            and linkFor is not None
            and any(x.endswith("()") for x in linkFor)
        ):
            # foo()/bar failed, because foo() is technically the wrong signature
            # let's see if we can find the right signature, and it's unambiguous
            for lf in linkFor:
                if not lf.endswith("()"):
                    continue
                if "/" in lf:
                    interfaceName, _, methodName = lf.partition("/")
                else:
                    methodName = lf
                    interfaceName = None
                methodSignatures = self.foreignRefs.fetchMethod(methodName)
                if methodSignatures is None:
                    # Nope, foo() is just wrong entirely.
                    # Jump out and fail in a normal way
                    break
                # Find all method signatures that contain the arg in question
                # and, if interface is specified, are for that interface.
                # Dedup/collect by url, so I'll get all the signatures for a given dfn.
                possibleMethodsDict: defaultdict[str, list[str]] = defaultdict(list)
                for variant in methodSignatures.variants.values():
                    if (
                        text in variant.args
                        and (interfaceName in variant.for_ or interfaceName is None)
                        and variant.shortname != self.shortname
                    ):
                        possibleMethodsDict[variant.shortname or ""].append(variant.signature)
                possibleMethods = list(possibleMethodsDict.values())
                if not possibleMethods:
                    # No method signatures with this argument/interface.
                    # Jump out and fail in a normal way.
                    break
                if len(possibleMethods) > 1:
                    # Too many to disambiguate.
                    err = (
                        f"The argument autolink '{text}' for '{linkFor}' has too many possible overloads to disambiguate. Please specify the full method signature this argument is for."
                        if zeroRefsError(linkType)
                        else None
                    )
                    return CachedRef(ref=None, error=err)
                # Try out all the combinations of interface/status/signature
                linkForPatterns = ["{interface}/{method}", "{method}"]
                statuses = ["local", status]
                for p in linkForPatterns:
                    for s in statuses:
                        for method in possibleMethods[0]:
                            refs, _, _ = self.foreignRefs.queryRefs(
                                text=text,
                                linkType=linkType,
                                spec=spec,
                                status=s,
                                linkFor=p.format(interface=interfaceName, method=method),
                                ignoreObsoletes=True,
                            )
                            if refs:
                                break
                        if refs:
                            break
                    if refs:
                        break
                # Now we can break out and just let the normal error-handling machinery take over.
                break

            # Allow foo(bar) to be for'd to with just foo() if it's completely unambiguous.
            methodPrefix = methodName[:-1]
            candidates, _, _ = self.localRefs.queryRefs(linkType="functionish", linkFor=interfaceName)
            methodRefs = list({c.url: c for c in candidates if c.text.startswith(methodPrefix)}.values())
            if not methodRefs:
                # Look for non-locals, then
                c1, _, _ = self.anchorBlockRefs.queryRefs(
                    linkType="functionish",
                    spec=spec,
                    status=status,
                    statusHint=statusHint,
                    linkFor=interfaceName,
                    export=export,
                    ignoreObsoletes=True,
                )
                c2, _, _ = self.foreignRefs.queryRefs(
                    linkType="functionish",
                    spec=spec,
                    status=status,
                    statusHint=statusHint,
                    linkFor=interfaceName,
                    export=export,
                    ignoreObsoletes=True,
                )
                candidates = c1 + c2
                methodRefs = list({c.url: c for c in candidates if c.text.startswith(methodPrefix)}.values())
            if zeroRefsError(linkType) and len(methodRefs) > 1:
                # More than one possible foo() overload, can't tell which to link to
                err = f"Too many possible method targets to disambiguate '{linkFor}/{text}'. Please specify the names of the required args, like 'foo(bar, baz)', in the 'for' attribute."
                return CachedRef(ref=None, error=err)
            # Otherwise

        if failure:
            if failure == LinkFailure.Export and zeroRefsError(linkType):
                err = self._reportUnexportedRefFailure(
                    linkType=linkType,
                    text=text,
                    linkFor=linkFor,
                    linkForHint=linkForHint,
                    explicitFor=explicitFor,
                    spec=spec,
                    status=status,
                    statusHint=statusHint,
                )
            else:
                err = errorFromFailureCategory(
                    failure,
                    oldRefs,
                    linkType=linkType,
                    text=text,
                    linkFor=linkFor,
                    spec=spec,
                    status=status,
                )
            return CachedRef(ref=None, error=err)

        if len(refs) == 1:
            # Success!
            return CachedRef(ref=refs[0])

        # If we hit this point, there are >1 possible refs to choose from.
        # Default to linking to the first one.
        defaultRef = refs[0]
        if linkType == "propdesc":
            # If both props and descs are possible, default to prop.
            for ref in refs:
                if ref.type == "property":
                    defaultRef = ref
                    break
        err = reportMultiplePossibleRefs(
            simplifyPossibleRefs(refs),
            linkText=text,
            linkType=linkType,
            linkFor=linkFor,
            defaultRef=defaultRef,
        )
        return CachedRef(ref=defaultRef, error=err)

    def _reportUnexportedRefFailure(
        self,
        *,
        linkType: str,
        text: str,
        linkFor: str | list[str] | None,
        linkForHint: str | None,
        explicitFor: bool,
        spec: str | None,
        status: str | None,
        statusHint: str | None,
    ) -> str | None:
        unexportedRefs, unexportedFailure, _ = self.foreignRefs.queryRefs(
            text=text,
            linkType=linkType,
            spec=spec,
            status=status,
            statusHint=statusHint,
            linkFor=linkFor,
            linkForHint=linkForHint,
            explicitFor=explicitFor,
            export=None,
            ignoreObsoletes=True,
            latestOnly=False,
            exact=False,
        )
        if unexportedFailure is not None:
            return errorFromFailureCategory(
                unexportedFailure,
                [],
                linkType=linkType,
                text=text,
                linkFor=linkFor,
                spec=spec,
                status=status,
            )
        hasCurrentSpecRef = self.vshortname is not None and any(r.spec == self.vshortname for r in unexportedRefs)
        candidates = [r for r in unexportedRefs if r.spec != self.vshortname]
        if not candidates:
            return reportUnexportedRefs(
                [],
                linkType=linkType,
                text=text,
                linkFor=linkFor,
                onlyCurrentSpec=hasCurrentSpecRef,
            )
        candidates = utils.filterOldVersions(candidates, status=status or statusHint)
        sameSpecFamilyOnly = self.shortname is not None and all(r.shortname == self.shortname for r in candidates)
        return reportUnexportedRefs(
            simplifyPossibleRefs(candidates),
            linkType=linkType,
            text=text,
            linkFor=linkFor,
            sameSpecFamilyOnly=sameSpecFamilyOnly,
        )

    def getBiblioRef(
        self,
        text: str,
        *,
        status: str | None = None,
        generateFakeRef: bool = False,
        allowObsolete: bool = False,
        el: t.ElementT | None = None,
        quiet: bool = False,
        depth: int = 0,
    ) -> biblio.BiblioEntry | None:
        if depth > 100:
            m.die(f"Data error in biblio files; infinitely recursing trying to find [{text}].", el=el)
            return None
        key = text.lower()
        if status is None:
            status = self.defaultStatus
        while True:
            candidates = self.bibliosFromKey(key)
            if candidates:
                break

            # Did it fail because SpecRef *only* has the *un*versioned name?
            # Aka you said [[foo-1]], but SpecRef only has [[foo]].
            # "Only" is important - if there are versioned names that just don't match what you gave,
            # then I shouldn't autofix;
            # if you say [[foo-2]], and [[foo]] and [[foo-1]] exist,
            # then [[foo-2]] is just an error.
            match = re.match(r"(.+)-\d+$", key)
            failFromWrongSuffix = False
            if match:
                unversionedKey = match.group(1)
                if unversionedCandidates := self.bibliosFromKey(unversionedKey):
                    if unversionedKey in self.biblioNumericSuffixes:
                        # Nope, there are more numeric-suffixed versions,
                        # just not the one you asked for
                        failFromWrongSuffix = True
                    else:
                        # Load up the unversioned url!
                        candidates = unversionedCandidates
                        break

            # Did it fail because I only know about the spec from WebRef?
            if key in self.specs and generateFakeRef:
                spec = self.specs[key]
                return biblio.SpecBiblioEntry(spec, preferredStatus=status)

            if failFromWrongSuffix and not quiet:
                numericSuffixes = self.biblioNumericSuffixes[unversionedKey]
                m.die(
                    f"A biblio link references {text}, but only {config.englishFromList(numericSuffixes)} exists in SpecRef.",
                    el=el,
                )
            return None

        bib: biblio.BiblioEntry = self._bestCandidateBiblio(candidates)
        # TODO: When SpecRef definitely has all the CSS specs, turn on this code.
        # if candidates[0].order > 3: # 3 is SpecRef level
        #    m.warn(f"Bibliography term '{text}' wasn't found in SpecRef.\n         Please find the equivalent key in SpecRef, or submit a PR to SpecRef.")
        if isinstance(bib, biblio.AliasBiblioEntry):
            # Follow the chain to the real candidate
            newBib = self.getBiblioRef(bib.aliasOf, status=status, el=el, quiet=True, depth=depth + 1)
            if newBib is None:
                if not quiet:
                    m.die(f"Biblio ref [{text}] claims to be an alias of [{bib.aliasOf}], which doesn't exist.", el=el)
                return None
            else:
                bib = newBib
        elif bib.obsoletedBy:
            # Obsoleted by something. Unless otherwise indicated, follow the chain.
            if allowObsolete:
                pass
            else:
                newBib = self.getBiblioRef(
                    bib.obsoletedBy,
                    status=status,
                    el=el,
                    quiet=True,
                    depth=depth + 1,
                )
                if newBib is None:
                    if not quiet:
                        oldName = bib.originalLinkText or bib.linkText
                        m.die(
                            f"[{oldName}] claims to be obsoleted by [{bib.obsoletedBy}], which doesn't exist. Either change the reference, of use [{oldName} obsolete] to ignore the obsoletion chain.",
                            el=el,
                        )
                    return None
                if not quiet:
                    oldName = bib.originalLinkText or bib.linkText
                    newName = newBib.originalLinkText or newBib.linkText
                    m.linkerror(
                        f"Obsolete biblio ref: [{oldName}] is replaced by [{newName}]. Either update the reference, or use [{oldName} obsolete] if this is an intentionally-obsolete reference.",
                        el=el,
                    )
                bib = newBib

        # If a canonical name has been established, use it.
        if not bib.originalLinkText and bib.linkText in self.preferredBiblioNames:
            bib.originalLinkText, bib.linkText = (
                bib.linkText,
                self.preferredBiblioNames[bib.linkText],
            )

        bib.preferredStatus = status
        return bib

    def _getBiblioGroup(self, group: str) -> biblio.BiblioGroup:
        biblioGroup = self.loadedBiblioGroups.get(group)
        if biblioGroup is None:
            raw = self.dataFile.fetch("biblio", f"biblio-{group}.data", str=True, okayToFail=True)
            biblioGroup = biblio.BiblioGroup(raw)
            self.loadedBiblioGroups[group] = biblioGroup
        return biblioGroup

    def bibliosFromKey(self, key: str) -> list[biblio.BiblioEntry]:
        # Load up the biblio data necessary to fetch the given key
        # and then actually fetch it.
        # If you don't call this,
        # the current data might not be reliable.
        if (entries := self.biblios.get(key)) is not None:
            return entries
        biblioGroup = self._getBiblioGroup(key[0:2])
        entries = biblioGroup.decodeBiblio(key)
        self.biblios[key] = entries
        return entries

    def _bestCandidateBiblio(self, candidates: list[biblio.BiblioEntry]) -> biblio.BiblioEntry:
        if len(candidates) == 1:
            return candidates[0]
        return sorted(candidates, key=lambda x: x.order or 0)[0]

    def getLatestBiblioRef(self, key: str) -> biblio.BiblioEntry | None:
        # Takes a biblio reference name,
        # returns the latest dated variant of that name
        # (names in the form FOO-19700101)
        candidates = self.bibliosFromKey(key)
        if not candidates:
            return None
        latestDate = None
        latestKey = None
        group = self._getBiblioGroup(key[0:2])
        possibleKeys = {k for k, v in self.biblios.items() if v and k.startswith(key)}
        possibleKeys.update(group.keysWithPrefix(key))
        for k in possibleKeys:
            match = re.search(r"(\d{8})$", k)
            if not match:
                continue
            date = match.group(1)
            if latestDate is None or date > latestDate:
                latestDate = date
                latestKey = k
        if latestKey is None:
            return None
        return self._bestCandidateBiblio(self.bibliosFromKey(latestKey))

    def vNamesFromSpecNames(self, specName: str) -> list[str]:
        # Takes an unversioned specName,
        # returns the versioned names that WebRef knows about.

        chosenVNames = []
        for vSpecName in self.specs:
            if not vSpecName.startswith(specName):
                continue
            match = re.match(r"-?(\d+)", vSpecName[len(specName) :])
            if match is None:
                continue
            chosenVNames.append(vSpecName)
        return chosenVNames


def simplifyPossibleRefs(refs: list[Ref], alwaysShowFor: bool = False) -> list[SimplifiedRef]:
    # "Simplifies" the set of possible refs according to their 'for' value;
    # returns a list of text/type/spec/for objects,
    # with the for value filled in *only if necessary for disambiguation*.
    forVals = defaultdict(list)
    for ref in refs:
        if ref.for_:
            for for_ in ref.for_:  # ref.for_ is a list
                forVals[(ref.text, ref.type, ref.spec)].append((for_, ref.url))
        else:
            forVals[(ref.text, ref.type, ref.spec)].append(("/", ref.url))
    retRefs = []
    for (text, type, spec), fors in forVals.items():
        if len(fors) >= 2 or alwaysShowFor:
            # Needs for-based disambiguation
            for for_, url in fors:
                retRefs.append(SimplifiedRef(text=text, type=type, spec=spec, for_=for_, url=url))
        else:
            retRefs.append(
                SimplifiedRef(
                    text=text,
                    type=type,
                    spec=spec,
                    for_=None,
                    url=fors[0][1],
                ),
            )
    return retRefs


@dataclasses.dataclass
class SimplifiedRef:
    text: str
    type: str
    spec: str
    for_: str | None
    url: str


def refToText(ref: SimplifiedRef) -> str:
    if ref.for_ is not None:
        return f"spec:{ref.spec}; type:{ref.type}; for:{ref.for_}; text:{ref.text}"
    else:
        return f"spec:{ref.spec}; type:{ref.type}; text:{ref.text}"


def reportMultiplePossibleRefs(
    possibleRefs: t.Sequence[SimplifiedRef],
    *,
    linkText: str,
    linkType: str,
    linkFor: str | list[str] | None,
    defaultRef: Ref,
) -> str:
    # Sometimes a badly-written spec has indistinguishable dfns.
    # Detect this by seeing if more than one stringify to the same thing.
    allRefs = defaultdict(list)
    for ref in possibleRefs:
        allRefs[refToText(ref)].append(ref)
    uniqueRefs = []
    mergedRefs = []
    for refs in allRefs.values():
        if len(refs) == 1:
            uniqueRefs.append(refs[0])
        else:
            mergedRefs.append(refs)

    if linkFor:
        error = f"Multiple possible '{linkText}' {linkType} refs for '{linkFor}'."
    else:
        error = f"Multiple possible '{linkText}' {linkType} refs."
    error += f"\nArbitrarily chose {defaultRef.url}"
    if uniqueRefs:
        error += "\nTo auto-select one of the following refs, insert one of these lines into a <pre class=link-defaults> block:\n"
        error += "\n".join(refToText(r) for r in uniqueRefs)
    if mergedRefs:
        error += "\nThe following refs show up multiple times in their spec, in a way that Bikeshed can't distinguish between. Either create a manual link, or ask the spec maintainer to add disambiguating attributes (usually a for='' attribute to all of them)."
        for refs in mergedRefs:
            error += "\n" + refToText(refs[0])
            for ref in refs:
                error += "\n  " + ref.url
    return error


def reportAmbiguousForlessLink(
    text: str,
    forlessRefs: list[Ref],
    localRefs: list[Ref],
) -> str:
    localRefText = "\n".join([refToText(ref) for ref in simplifyPossibleRefs(localRefs, alwaysShowFor=True)])
    forlessRefText = "\n".join([refToText(ref) for ref in simplifyPossibleRefs(forlessRefs, alwaysShowFor=True)])
    msg = f"Ambiguous for-less link for '{text}', please see <https://speced.github.io/bikeshed/#ambi-for> for instructions:\nLocal references:\n{localRefText}\nfor-less references:\n{forlessRefText}"
    return msg


def reportUnexportedRefs(
    possibleRefs: t.Sequence[SimplifiedRef],
    *,
    linkType: str,
    text: str,
    linkFor: str | list[str] | None,
    onlyCurrentSpec: bool = False,
    sameSpecFamilyOnly: bool = False,
) -> str:
    forSuffix = f" with for='{linkFor}'" if linkFor else ""
    if not possibleRefs:
        if onlyCurrentSpec:
            return (
                f"No '{linkType}' refs found for '{text}'{forSuffix}.\n"
                + "(A previously published version of this spec defined it, so it may have been renamed or removed locally.)"
            )
        return f"No '{linkType}' refs found for '{text}'{forSuffix} that are marked for export."

    lines = sorted({refToText(r) for r in possibleRefs})
    if sameSpecFamilyOnly:
        return (
            f"No '{linkType}' refs found for '{text}'{forSuffix} in this spec.\n"
            + "Bikeshed doesn't automatically link to other levels of the same spec; "
            + 'if you intended to link to one, add a spec="" attribute or insert one of these lines '
            + "into a <pre class=link-defaults> block:\n"
            + "\n".join(lines)
        )
    return (
        f"No '{linkType}' refs found for '{text}'{forSuffix} that are marked for export.\n"
        + "If this is meant to be a local term, define it in this spec (or check for a typo).\n"
        + "If you want to link to one of these unexported definitions, ask the defining spec to export it, "
        + 'or force-link to it via a spec="" attribute or by inserting one of these lines into a '
        + "<pre class=link-defaults> block (see <https://speced.github.io/bikeshed/#link-unexported>):\n"
        + "\n".join(lines)
    )


def zeroRefsError(linkType: str) -> bool:
    # 'maybe' and 'extended-attribute' links might not link up,
    # so it's fine for them to have no references.
    return linkType not in ("maybe", "extended-attribute")


def errorFromFailureCategory(
    failure: LinkFailure,
    oldRefs: list[t.Ref],
    *,
    linkType: str,
    text: str,
    linkFor: str | list[str] | None,
    spec: str | None,
    status: str | None,
) -> str | None:
    if not zeroRefsError(linkType):
        return None
    if failure == LinkFailure.Text or failure == LinkFailure.Type:  # noqa: PLR1714
        if linkType in ("property", "propdesc", "descriptor") and text.startswith("--"):
            # Custom properties/descriptors aren't ever defined anywhere
            return None
        return f"No '{linkType}' refs found for '{text}'."
    elif failure == LinkFailure.Export:
        msg = f"No '{linkType}' refs found for '{text}' that are marked for export."
        if oldRefs:
            msg += "\n  (Possible specs this could be from: "
            msg += config.englishFromList(sorted({x.spec for x in oldRefs if x.spec is not None}), "or")
            msg += ")"
        return msg
    elif failure == LinkFailure.Spec:
        return f"No '{linkType}' refs found for '{text}' with spec '{spec}'."
    elif failure == LinkFailure.For:
        if spec is None:
            return f"No '{linkType}' refs found for '{text}' with for='{linkFor}'."
        else:
            return f"No '{linkType}' refs found for '{text}' with for='{linkFor}' in spec '{spec}'."
    elif failure == LinkFailure.Status:
        if spec is None:
            return f"No '{linkType}' refs found for '{text}' compatible with status '{status}'."
        else:
            return f"No '{linkType}' refs found for '{text}' compatible with status '{status}' in spec '{spec}'."
    elif failure == LinkFailure.IgnoredSpecs:
        return f"The only '{linkType}' refs for '{text}' were in ignored specs."
    else:
        t.assert_never(failure)
