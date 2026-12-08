from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
from collections import defaultdict

from .. import config, constants, retrieve, t
from .. import messages as m
from . import utils
from .index import (
    IndexedAnchorStore,
    IndexedJsonStore,
    StaleIndexMtimeError,
    buildAnchorIndex,
    buildJsonObjectIndex,
    decodeAnchors,
)
from .ref import Ref
from .utils import LinkFailure

# Which sources use lazy-loading; other sources always have all their refs loaded immediately.
LAZY_LOADED_SOURCES: list[str] = ["foreign"]


class IndexedPaths(t.NamedTuple):
    dataPath: str
    idxPath: str
    isReadonly: bool = False


def _openOrRebuildStore[StoreT: (IndexedAnchorStore, IndexedJsonStore)](
    dataPath: str,
    idxPath: str,
    *,
    storeCls: type[StoreT],
    buildFn: t.Callable[[str, str], t.Any],
    isReadonly: bool,
) -> StoreT | None:
    """
    Open an mmap index store, auto-rebuilding `idxPath` in place when missing, corrupt,
    size-mismatched, or older than `dataPath`.

    If rebuilding fails (e.g. a read-only installed package directory) and the existing
    index only failed the mtime check under a `readonly` requester (such as parallel
    checkout or unordered archive extraction), accept the header- and size-validated
    index rather than loading the entire data file on every run.
    """
    mtimeStaleOnly = False
    if os.path.isfile(idxPath):
        try:
            return storeCls(dataPath, idxPath)
        except StaleIndexMtimeError:
            mtimeStaleOnly = True
        except (ValueError, OSError):
            pass
    try:
        buildFn(dataPath, idxPath)
        return storeCls(dataPath, idxPath)
    except (ValueError, OSError):
        if mtimeStaleOnly and isReadonly:
            with contextlib.suppress(ValueError, OSError):
                return storeCls(dataPath, idxPath, checkMtime=False)
        return None


class RefSource:
    __slots__ = [
        "_allRefsLoaded",
        "_anchorStore",
        "_anchorStoreChecked",
        "_forsPaths",
        "_forsStore",
        "_isLazy",
        "_loadedAnchorGroups",
        "_methodsPaths",
        "_methodsStore",
        "_missingMethods",
        "dataFile",
        "fors",
        "ignoredSpecs",
        "methods",
        "refs",
        "replacedSpecs",
        "source",
        "specs",
    ]

    def __init__(
        self,
        source: str,
        specs: dict[str, dict[str, str]] | None = None,
        ignored: set[str] | None = None,
        replaced: set[tuple[str, str]] | None = None,
        fileRequester: t.DataFileRequester | None = None,
    ) -> None:
        """Initialize a reference source with storage for refs, methods, specs, and anchor groups."""
        # Requester used to retrieve data files.
        if fileRequester is None:
            self.dataFile = retrieve.defaultRequester
        else:
            self.dataFile = fileRequester

        # String identifying which refsource this is.
        self.source = source
        self._isLazy = source in LAZY_LOADED_SOURCES

        # Dict of {linking text => [anchor data]}
        self.refs: defaultdict[str, list[t.Ref]] = defaultdict(list)

        # Dict of {argless method signatures => {"argfull signature": {"args":[args], "for":[fors]}}}
        self.methods: dict[str, MethodVariants] = {}

        # Dict of {for value => [terms]}
        self.fors: defaultdict[str, list[str]] = defaultdict(list)

        # Dict of {spec name => {metadata}}
        self.specs: dict[str, dict[str, str]] = {} if specs is None else specs

        # Set of spec names to ignore when querying refs
        self.ignoredSpecs = set() if ignored is None else ignored

        # Set of (oldSpec, newSpec) tuples where oldSpec is replaced by newSpec
        self.replacedSpecs = set() if replaced is None else replaced

        # Dict of {group name => AnchorGroup} (legacy per-prefix files fallback)
        self._loadedAnchorGroups: dict[str, AnchorGroup] = {}

        # Optional single-file mmap-indexed anchor store (anchors.data + anchors.data.idx)
        self._anchorStore: IndexedAnchorStore | None = None
        self._anchorStoreChecked: bool = False
        self._allRefsLoaded: bool = False

        # Optional lazy mmap-indexed JSON stores for fors.json and methods.json
        self._forsPaths: IndexedPaths | None = None
        self._forsStore: IndexedJsonStore | None = None
        self._methodsPaths: IndexedPaths | None = None
        self._methodsStore: IndexedJsonStore | None = None
        self._missingMethods: set[str] = set()

    def _getAnchorStore(self) -> IndexedAnchorStore | None:
        if self._anchorStoreChecked:
            return self._anchorStore
        self._anchorStoreChecked = True
        requester: retrieve.DataFileRequester | None = self.dataFile
        while requester is not None:
            dataPath = requester.path("anchors.data")
            if os.path.isfile(dataPath):
                idxPath = f"{dataPath}.idx"
                store = _openOrRebuildStore(
                    dataPath,
                    idxPath,
                    storeCls=IndexedAnchorStore,
                    buildFn=buildAnchorIndex,
                    isReadonly=requester.fileType == "readonly",
                )
                if store is not None:
                    self._anchorStore = store
                    return store
                # Unwritable or invalid index: decode anchors.data directly (never shadow with older fallback).
                with open(dataPath, encoding="utf-8") as fh:
                    self.refs.update(decodeAnchors(fh))
                self._allRefsLoaded = True
                return None
            if _dirHasFiles(requester.path("anchors")):
                # Legacy per-prefix anchor directory is present at this requester level;
                # don't skip past it to an older fallback store.
                return None
            requester = requester.fallback
        return None

    def _resolveIndexedJsonPaths(self, jsonName: str) -> IndexedPaths | None:
        requester: retrieve.DataFileRequester | None = self.dataFile
        while requester is not None:
            dataPath = requester.path(jsonName)
            if os.path.isfile(dataPath):
                return IndexedPaths(dataPath, f"{dataPath}.idx", requester.fileType == "readonly")
            requester = requester.fallback
        return None

    def initIndexedFors(self) -> bool:
        """Enable lazy mmap-indexed lookup for `fors.json`, auto-building `fors.json.idx` on first read if needed."""
        paths = self._resolveIndexedJsonPaths("fors.json")
        if paths is None:
            return False
        self._forsPaths = paths
        return True

    def initIndexedMethods(self) -> bool:
        """Enable lazy mmap-indexed lookup for `methods.json`, auto-building `methods.json.idx` on first read if needed."""
        paths = self._resolveIndexedJsonPaths("methods.json")
        if paths is None:
            return False
        self._methodsPaths = paths
        return True

    def _getForsStore(self) -> IndexedJsonStore | None:
        if self._forsStore is not None:
            return self._forsStore
        if self._forsPaths is None:
            return None
        dataPath, idxPath, isReadonly = self._forsPaths
        store = _openOrRebuildStore(
            dataPath,
            idxPath,
            storeCls=IndexedJsonStore,
            buildFn=buildJsonObjectIndex,
            isReadonly=isReadonly,
        )
        if store is not None:
            self._forsStore = store
            return store
        self._forsPaths = None
        with open(dataPath, encoding="utf-8") as fh:
            self.fors.update(json.loads(fh.read()))
        return None

    def _getMethodsStore(self) -> IndexedJsonStore | None:
        if self._methodsStore is not None:
            return self._methodsStore
        if self._methodsPaths is None:
            return None
        dataPath, idxPath, isReadonly = self._methodsPaths
        store = _openOrRebuildStore(
            dataPath,
            idxPath,
            storeCls=IndexedJsonStore,
            buildFn=buildJsonObjectIndex,
            isReadonly=isReadonly,
        )
        if store is not None:
            self._methodsStore = store
            return store
        self._methodsPaths = None
        with open(dataPath, encoding="utf-8") as fh:
            for arglessSig, argfulls in json.loads(fh.read()).items():
                self.methods[arglessSig] = decodeMethodVariants(arglessSig, argfulls)
        return None

    def fetchFors(self, key: str) -> list[str]:
        """Return anchor texts associated with `key`, lazily loading from `fors.json.idx` when enabled."""
        if (cached := self.fors.get(key)) is not None:
            return cached
        if self._forsPaths is None:
            return []
        store = self._getForsStore()
        if store is None:
            return self.fors.get(key, [])
        val = store.get(key)
        res: list[str] = val if isinstance(val, list) else []
        # Cache misses directly in `self.fors` as `[]` (`self.fors` is a defaultdict(list)).
        self.fors[key] = res
        return res

    def fetchMethod(self, key: str) -> MethodVariants | None:
        """Return method overload info for `key`, lazily loading from `methods.json.idx` when enabled."""
        if (cached := self.methods.get(key)) is not None:
            return cached
        if self._methodsPaths is None or key in self._missingMethods:
            return None
        store = self._getMethodsStore()
        if store is None:
            return self.methods.get(key)
        raw = store.get(key)
        if not isinstance(raw, dict):
            # Track misses in `_missingMethods` rather than storing `None` in `self.methods`
            # so `self.methods` stays `dict[str, MethodVariants]` for callers iterating it directly.
            self._missingMethods.add(key)
            return None
        variants = decodeMethodVariants(key, raw)
        self.methods[key] = variants
        return variants

    def close(self) -> None:
        """Close any open mmap-backed anchor and JSON index store handles."""
        if self._anchorStore is not None:
            self._anchorStore.close()
            self._anchorStore = None
        if self._forsStore is not None:
            self._forsStore.close()
            self._forsStore = None
        self._forsPaths = None
        if self._methodsStore is not None:
            self._methodsStore.close()
            self._methodsStore = None
        self._methodsPaths = None

    def fetchRefs(self, key: str) -> list[t.Ref]:
        """Safe, lazy-loading version of self.refs[key]"""

        if (refs := self.refs.get(key)) is not None:
            return refs

        if not self._isLazy:
            return []

        return self.loadRefsFromKey(key)

    def loadRefsFromKey(self, key: str) -> list[t.Ref]:
        """Grabs the anchor data for `key`, lazily decoding and caching it before returning."""
        store = self._getAnchorStore()
        if self._allRefsLoaded:
            return self.refs.get(key, [])
        if store is not None:
            refs = store.decodeRefs(key)
            self.refs[key] = refs
            return refs

        group = groupFromKey(key)
        anchorGroup = self._loadedAnchorGroups.get(group)
        if anchorGroup is None:
            raw = self.dataFile.fetch("anchors", f"anchors-{group}.data", str=True, okayToFail=True)
            anchorGroup = AnchorGroup(raw)
            self._loadedAnchorGroups[group] = anchorGroup
        refs = anchorGroup.decodeRefs(key)
        self.refs[key] = refs
        return refs

    def fetchAllRefs(self) -> list[tuple[str, list[t.Ref]]]:
        """Nuts to lazy-loading, just load everything at once."""

        if not self._isLazy:
            return list(self.refs.items())

        store = self._getAnchorStore()
        if self._allRefsLoaded:
            return [item for item in self.refs.items() if item[1]]
        if store is not None:
            self.refs.update(store.decodeAll())
            self._allRefsLoaded = True
            return [item for item in self.refs.items() if item[1]]

        for file in self.dataFile.walkFiles("anchors"):
            match = re.match(r"anchors-(.{2})", file)
            if not match:
                m.warn(f"Ignoring a data file in the /anchors folder with a weird name: '{file}'")
                continue
            group = match[1]
            if (anchorGroup := self._loadedAnchorGroups.get(group)) is not None and anchorGroup.empty:
                # Already loaded
                continue
            with self.dataFile.fetch("anchors", file) as fh:
                # Directly decode and cache all the anchors...
                self.refs.update(decodeAnchors(fh))
                # So insert dummy empty AnchorGroups so misses won't try to load again.
                self._loadedAnchorGroups[group] = AnchorGroup("")
        return [item for item in self.refs.items() if item[1]]

    def queryRefs(
        self,
        *,
        text: str | None = None,
        spec: str | None = None,
        linkType: str | None = None,
        linkFor: str | list[str] | None = None,
        explicitFor: bool = False,
        linkForHint: str | None = None,
        status: str | None = None,
        statusHint: str | None = None,
        export: bool | None = None,
        ignoreObsoletes: bool = False,
        latestOnly: bool = True,
        dedupURLs: bool = True,
        exact: bool | None = None,
        error: bool = False,
        el: t.ElementT | None = None,
    ) -> tuple[list[t.Ref], LinkFailure | None, list[t.Ref]]:
        """Query refs by criteria, trying an exact match first and falling back to conjugating."""
        if not self._isLazy and not self.refs:
            return [], LinkFailure.Text, []
        if exact is None and not text:
            exact = True
        if exact is not None:
            return self._queryRefs(
                text=text,
                spec=spec,
                linkType=linkType,
                linkFor=linkFor,
                explicitFor=explicitFor,
                linkForHint=linkForHint,
                status=status,
                statusHint=statusHint,
                export=export,
                ignoreObsoletes=ignoreObsoletes,
                latestOnly=latestOnly,
                dedupURLs=dedupURLs,
                error=error,
                el=el,
                exact=exact,
            )
        else:
            # First search for the exact term, and only if it fails fall back to conjugating.
            results, linkFailure, _ = self._queryRefs(
                text=text,
                spec=spec,
                linkType=linkType,
                linkFor=linkFor,
                explicitFor=explicitFor,
                linkForHint=linkForHint,
                status=status,
                statusHint=statusHint,
                export=export,
                ignoreObsoletes=ignoreObsoletes,
                latestOnly=latestOnly,
                dedupURLs=dedupURLs,
                error=error,
                el=el,
                exact=True,
            )
            if linkFailure:
                return self._queryRefs(
                    text=text,
                    spec=spec,
                    linkType=linkType,
                    linkFor=linkFor,
                    explicitFor=explicitFor,
                    linkForHint=linkForHint,
                    status=status,
                    statusHint=statusHint,
                    export=export,
                    ignoreObsoletes=ignoreObsoletes,
                    latestOnly=latestOnly,
                    dedupURLs=dedupURLs,
                    error=error,
                    el=el,
                    exact=False,
                )
            else:
                return results, None, []

    def allRefsIterator(self) -> t.Generator[t.Ref, None, None]:
        """Yield all Ref objects across all loaded anchor groups."""
        for _, group in self.fetchAllRefs():
            yield from group

    def _queryRefs(
        self,
        *,
        text: str | None = None,
        spec: str | None = None,
        linkType: str | None = None,
        linkFor: str | list[str] | None = None,
        explicitFor: bool = False,
        linkForHint: str | None = None,
        status: str | None = None,
        statusHint: str | None = None,
        export: bool | None = None,
        ignoreObsoletes: bool = False,
        latestOnly: bool = True,
        dedupURLs: bool = True,
        exact: bool = False,
        error: bool = False,
        el: t.ElementT | None = None,
    ) -> tuple[list[t.Ref], LinkFailure | None, list[t.Ref]]:
        """Query the ref database against filtering criteria; if no match is found, return the failure stage."""

        # `fetchedRefs` tracks a direct reference to a cached `self.refs[key]` list so we avoid
        # copying on the hot path while still returning a defensive copy if no filter re-allocated it.
        fetchedRefs: list[t.Ref] | None = None
        if text:
            if exact:
                fetchedRefs = self.fetchRefs(text)
                refs = fetchedRefs
            else:
                textsToSearch = list(utils.linkTextVariations(text, linkType))

                if self.methods or self._methodsPaths is not None:
                    # Let argless methods (either with () at the end, or no parens at all)
                    # pull in their argful variants for searching.
                    extraVariants: list[str] = []
                    for st in textsToSearch:
                        if st.endswith("()"):
                            mv = self.fetchMethod(st)
                            if mv is not None:
                                extraVariants.extend(mv.variants)
                    if extraVariants:
                        textsToSearch.extend(extraVariants)

                if (linkType is None or linkType in config.lowercaseTypes) and text.lower() != text:
                    textsToSearch.extend([st.lower() for st in textsToSearch])

                if len(textsToSearch) == 1:
                    fetchedRefs = self.fetchRefs(textsToSearch[0])
                    refs = fetchedRefs
                else:
                    refs = []
                    refsDict = self.refs
                    if self._isLazy:
                        for x in textsToSearch:
                            r = refsDict.get(x)
                            if r is None:
                                r = self.loadRefsFromKey(x)
                            if r:
                                refs.extend(r)
                    else:
                        for x in textsToSearch:
                            r = refsDict.get(x)
                            if r:
                                refs.extend(r)
        elif linkFor:
            refs = []
            targetFors = [linkFor] if isinstance(linkFor, str) else linkFor
            refsDict = self.refs
            if self._isLazy:
                for for_ in targetFors:
                    for x in self.fetchFors(for_):
                        r = refsDict.get(x)
                        if r is None:
                            r = self.loadRefsFromKey(x)
                        if r:
                            refs.extend(r)
            else:
                for for_ in targetFors:
                    for x in self.fetchFors(for_):
                        r = refsDict.get(x)
                        if r:
                            refs.extend(r)
        else:
            refs = list(self.allRefsIterator())
        if not refs:
            return [], LinkFailure.Text, []

        oldRefs = refs
        if linkType:
            if linkType in config.linkTypeToDfnType:
                linkTypes = config.linkTypeToDfnType[linkType]
            elif linkType in config.dfnTypes:
                linkTypes = frozenset([linkType])
            else:
                if error:
                    m.linkerror(f"Unknown link type '{linkType}'.", el=el)
                return [], LinkFailure.Type, []
            refs = [x for x in refs if x.type in linkTypes]
        if not refs:
            return [], LinkFailure.Type, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        oldRefs = refs
        if export is not None:
            refs = [x for x in refs if x.export == export]
        if not refs:
            return [], LinkFailure.Export, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        oldRefs = refs
        if spec:
            refs = [x for x in refs if spec in (x.spec, x.shortname)]
        if not refs:
            return [], LinkFailure.Spec, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        """
        for=A | forHint=B | explicitFor
        ✘ | ✘ | ✘ = anything
        ✘ | ✘ | ✔ = /
        ✘ | ✔ | ✘ = B/, fallback to anything
        ✘ | ✔ | ✔ = B/, fallback to /
        ✔ | ✘ | ✘ = A/
        ✔ | ✘ | ✔ = A/
        ✔ | ✔ | ✘ = A/
        ✔ | ✔ | ✔ = A/
        """

        oldRefs = refs
        if linkFor:
            refs = filterByFor(refs, linkFor)
        elif linkForHint:
            if explicitFor:
                tempRefs = filterByFor(refs, linkForHint)
                if not tempRefs:
                    tempRefs = filterByFor(refs, "/")
                refs = tempRefs
            else:
                # Handled later, in the "just a hint" section.
                pass
        elif explicitFor:
            refs = filterByFor(refs, "/")
        if not refs:
            return [], LinkFailure.For, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        oldRefs = refs
        if status:
            refs = filterByStatus(self, refs, status)
        if not refs:
            return [], LinkFailure.Status, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        if status is None and statusHint:
            tempRefs = filterByStatus(self, refs, statusHint)
            if tempRefs:
                refs = tempRefs

        if linkForHint and not linkFor and not explicitFor:
            tempRefs = filterByFor(refs, linkForHint)
            if tempRefs:
                refs = tempRefs

        oldRefs = refs
        if ignoreObsoletes and not spec:
            # Remove any ignored or obsoleted specs
            # If you specified the spec, don't filter things - you know what you're doing.
            refs = utils.filterObsoletes(refs, replacedSpecs=self.replacedSpecs, ignoredSpecs=self.ignoredSpecs)
        if not refs:
            return [], LinkFailure.IgnoredSpecs, list(oldRefs) if oldRefs is fetchedRefs else oldRefs

        if dedupURLs and len(refs) > 1:
            # With non-exact texts, you might have multiple "anchors"
            # that point to the same url. Dedup them.
            seenUrls = set()
            tempRefs = []
            # Sort the refs so the kept one doesn't depend on ordering in the RefSource dict.
            for ref in sorted(refs, key=lambda x: x.text):
                if ref.url not in seenUrls:
                    tempRefs.append(ref)
                    seenUrls.add(ref.url)
            refs = tempRefs

        if latestOnly:
            # If multiple levels of the same shortname exist,
            # only use the latest level.
            # If generating for a snapshot, prefer the latest snapshot level,
            # unless that doesn't exist, in which case just prefer the latest level.
            refs = utils.filterOldVersions(refs, status=status or statusHint)

        return (list(refs) if refs is fetchedRefs else refs), None, []

    def addMethodVariants(self, methodSig: str, forVals: t.Iterable[str], shortname: str | None) -> None:
        """Parse a full method signature like 'foo(bar)' and record its variant details under self.methods."""
        match = re.match(r"([^(]+)\((.*)\)", methodSig)
        if not match:
            # Was fed something that's not a method signature.
            return None
        name, args = match.groups()
        arglessMethodSig = name + "()"
        self._missingMethods.discard(arglessMethodSig)
        if arglessMethodSig not in self.methods:
            self.methods[arglessMethodSig] = MethodVariants(arglessMethodSig, {})
        variants = self.methods[arglessMethodSig].variants
        if methodSig not in variants:
            args = [x.strip() for x in args.split(",")]
            variants[methodSig] = MethodVariant(signature=methodSig, args=args, for_=[], shortname=shortname)
        variants[methodSig].for_.extend(forVals)


def filterByFor(refs: t.Sequence[t.Ref], linkFor: str | list[str]) -> list[t.Ref]:
    """Filter refs to those matching the given 'for' target(s)."""
    if isinstance(linkFor, str):
        if linkFor == "/":
            return [x for x in refs if not x.for_]
        return [x for x in refs if linkFor in x.for_]
    n = len(linkFor)
    if n == 0:
        return []
    if n == 1:
        target = linkFor[0]
        if target == "/":
            return [x for x in refs if not x.for_]
        return [x for x in refs if target in x.for_]
    targets = set(linkFor)
    if "/" in targets:
        targets.discard("/")
        if not targets:
            return [x for x in refs if not x.for_]
        isdisjoint = targets.isdisjoint
        return [x for x in refs if not x.for_ or not isdisjoint(x.for_)]
    isdisjoint = targets.isdisjoint
    return [x for x in refs if x.for_ and not isdisjoint(x.for_)]


def filterByStatus(source: RefSource, refs: t.Sequence[t.Ref], status: str) -> list[t.Ref]:
    """Filter refs by specification status (e.g. current vs. snapshot or local)."""
    if status in constants.refStatus:
        # If status is "current'", kill snapshot refs unless their spec *only* has a snapshot_url
        if status == constants.refStatus.current:
            return [
                ref
                for ref in refs
                if ref.status == "current"
                or (ref.status == "snapshot" and source.specs.get(ref.spec, {}).get("current_url") is None)
            ]
        # If status is "snapshot", kill current refs if there's a corresponding snapshot ref for the same spec.
        elif status == constants.refStatus.snapshot:
            snapshotSpecs = {ref.spec for ref in refs if ref.status == "snapshot"}
            return [
                ref
                for ref in refs
                if ref.status == "snapshot" or (ref.status == "current" and ref.spec not in snapshotSpecs)
            ]
    # Status is a non-refStatus, but is a valid linkStatus, like "local"
    elif status in config.linkStatuses:
        return [x for x in refs if x.status == status]

    msg = f"Status value of '{status}' not handled"
    raise Exception(msg)


# Initially we just do a search on the raw text,
# but after enough queries in a group, we pay the
# tax of indexing to make future queries faster.
QUERY_INDEX_SWITCHOVER = 5

# Each entry is separated by a line containing just a single -
ENTRY_SEPARATOR = "\n-\n"


def groupFromKey(key: str, length: int = 2) -> str:
    """Generates a filename-safe "group" from a key, of a specified length."""
    if key in GROUP_FROM_KEY_CACHE:
        return GROUP_FROM_KEY_CACHE[key]
    safeChars = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
    group = ""
    for char in key.lower():
        if len(group) == length:
            GROUP_FROM_KEY_CACHE[key] = group
            return group
        if char in safeChars:
            group += char
    group = group.ljust(length, "_")
    GROUP_FROM_KEY_CACHE[key] = group
    return group


GROUP_FROM_KEY_CACHE: dict[str, str] = {}


def _dirHasFiles(dirPath: str) -> bool:
    if not os.path.isdir(dirPath):
        return False
    try:
        with os.scandir(dirPath) as entries:
            return any(entry.is_file() for entry in entries)
    except OSError:
        return False


class AnchorGroup:
    __slots__ = ["_entries", "_indexed", "_queries", "_raw", "empty"]

    def __init__(self, raw: str) -> None:
        """Initialize an anchor group with raw text for lazy decoding."""
        self._raw = "\n-\n" + raw if raw else ""
        self._queries = 0
        self._indexed = False
        self._entries: dict[str, str | list[str]] = {}
        self.empty = raw == ""

    def decodeRefs(self, key: str) -> list[t.Ref]:
        """
        Decode and return refs for a specific key, indexing the group if queried repeatedly.
        """
        if self.empty:
            return []
        if not self._indexed:
            self._queries += 1
            if self._queries <= QUERY_INDEX_SWITCHOVER:
                return decodeRefsFromRaw(self._raw, key)
            else:
                self._entries = indexAnchorEntries(self._raw)
                self._raw = ""
                self._indexed = True
        entries = self._entries.get(key)
        if not entries:
            return []
        return decodeRefsFromEntries(key, entries)


def decodeRefsFromRaw(rawGroup: str, key: str) -> list[t.Ref]:
    """Find and decode refs for a key directly within raw anchor file text without indexing."""
    if not rawGroup:
        return []
    needle = f"{ENTRY_SEPARATOR}{key}\n"
    pos = rawGroup.find(needle)
    if pos == -1:
        return []
    res: list[t.Ref] = []
    needleLen = len(needle)
    while pos != -1:
        start = pos + needleLen
        end = rawGroup.find(ENTRY_SEPARATOR, start)
        lines = rawGroup[start:end].split("\n")
        res.append(
            Ref(
                text=key,
                displayText=lines[0],
                type=lines[1],
                spec=lines[2],
                shortname=lines[3],
                level=lines[4],
                status=lines[5],
                url=lines[6],
                export=bool(lines[7]),
                normative=bool(lines[8]),
                for_=lines[9:],
            ),
        )
        pos = rawGroup.find(needle, end)
    return res


def indexAnchorEntries(raw: str) -> dict[str, str | list[str]]:
    """Split raw anchor text into entry chunks and map each anchor key to its chunk(s)."""
    if not raw:
        return {}
    entries: dict[str, str | list[str]] = {}
    entriesGet = entries.get
    chunks = iter(raw.split(ENTRY_SEPARATOR))
    next(chunks, None)
    for chunk in chunks:
        if not chunk:
            continue
        nl = chunk.find("\n")
        aText = chunk[:nl]
        prev = entriesGet(aText)
        if prev is None:
            entries[aText] = chunk
        elif isinstance(prev, list):
            prev.append(chunk)
        else:
            entries[aText] = [prev, chunk]
    return entries


def _decodeRefChunk(key: str, chunk: str) -> t.Ref:
    lines = chunk.split("\n")
    return Ref(
        text=key,
        displayText=lines[1],
        type=lines[2],
        spec=lines[3],
        shortname=lines[4],
        level=lines[5],
        status=lines[6],
        url=lines[7],
        export=bool(lines[8]),
        normative=bool(lines[9]),
        for_=lines[10:],
    )


def decodeRefsFromEntries(key: str, entries: str | list[str]) -> list[t.Ref]:
    """Decode refs for a key from indexed entry chunk(s)."""
    if isinstance(entries, str):
        return [_decodeRefChunk(key, entries)]
    return [_decodeRefChunk(key, chunk) for chunk in entries]


def decodeMethodVariants(arglessSig: str, argfulls: t.Mapping[str, t.Mapping[str, t.Any]]) -> MethodVariants:
    """Decode one `methods.json` entry into a `MethodVariants` container."""
    return MethodVariants(
        arglessSig,
        {
            argfullSig: MethodVariant(
                argfullSig,
                data["args"],
                data["for"],
                data["shortname"],
            )
            for argfullSig, data in argfulls.items()
        },
    )


def getArgfulMethodVariants(maybeMethodSig: str, refs: RefSource) -> list[str]:
    """Return all known argument-bearing signatures matching an argless method signature like 'foo()'."""
    if maybeMethodSig.endswith("()"):
        mv = refs.fetchMethod(maybeMethodSig)
        if mv is not None:
            return list(mv.variants.keys())
    return []


@dataclasses.dataclass(slots=True)
class MethodVariants:
    arglessSignature: str
    variants: dict[str, MethodVariant]


@dataclasses.dataclass(slots=True)
class MethodVariant:
    signature: str
    args: list[str]
    for_: list[str]
    shortname: str | None
