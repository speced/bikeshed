from __future__ import annotations

import contextlib
import dataclasses
import json
import mmap
import os
import re
import struct
import zlib
from collections import defaultdict

from .. import config, constants, retrieve, t
from .. import messages as m
from . import utils
from .ref import Ref
from .utils import LinkFailure

# Which sources use lazy-loading; other sources always have all their refs loaded immediately.
LAZY_LOADED_SOURCES: list[str] = ["foreign"]

ANCHOR_INDEX_MAGIC = b"BSAI"
ANCHOR_INDEX_VERSION = 1
JSON_INDEX_MAGIC = b"BSJI"
JSON_INDEX_VERSION = 1
_HEADER_STRUCT = struct.Struct("<4sIII")
_JSON_HEADER_STRUCT = struct.Struct("<4sIIII")
_U32_STRUCT = struct.Struct("<I")
_TWO_U32_STRUCT = struct.Struct("<II")
_EMPTY_SLOT = 0xFFFFFFFF
_CR_BYTE = 13


class IndexedPaths(t.NamedTuple):
    dataPath: str
    idxPath: str


class IndexBuildCounts(t.NamedTuple):
    numKeys: int
    numEntries: int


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

        # Optional single-file mmap-indexed anchor store (anchors.data + anchors.idx)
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
            idxPath = requester.path("anchors.idx")
            if os.path.isfile(dataPath):
                if os.path.isfile(idxPath):
                    try:
                        self._anchorStore = IndexedAnchorStore(dataPath, idxPath)
                        return self._anchorStore
                    except (ValueError, OSError):
                        pass
                # Missing or stale anchors.idx next to anchors.data: try rebuilding in place,
                # otherwise fall back to decoding anchors.data directly (never shadow with older fallback).
                try:
                    buildAnchorIndex(dataPath, idxPath)
                    self._anchorStore = IndexedAnchorStore(dataPath, idxPath)
                    return self._anchorStore
                except (ValueError, OSError):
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

    def _resolveIndexedJsonPaths(self, jsonName: str, idxName: str) -> IndexedPaths | None:
        requester: retrieve.DataFileRequester | None = self.dataFile
        while requester is not None:
            dataPath = requester.path(jsonName)
            idxPath = requester.path(idxName)
            if os.path.isfile(dataPath):
                if os.path.isfile(idxPath):
                    return IndexedPaths(dataPath, idxPath)
                # Unindexed JSON exists at this requester level; do not skip past it
                # to an older indexed fallback.
                return None
            requester = requester.fallback
        return None

    def initIndexedFors(self) -> bool:
        """Enable lazy mmap-indexed lookup for `fors.json` when a companion `fors.idx` exists."""
        paths = self._resolveIndexedJsonPaths("fors.json", "fors.idx")
        if paths is None:
            return False
        self._forsPaths = paths
        return True

    def initIndexedMethods(self) -> bool:
        """Enable lazy mmap-indexed lookup for `methods.json` when a companion `methods.idx` exists."""
        paths = self._resolveIndexedJsonPaths("methods.json", "methods.idx")
        if paths is None:
            return False
        self._methodsPaths = paths
        return True

    def _getForsStore(self) -> IndexedJsonStore | None:
        if self._forsStore is not None:
            return self._forsStore
        if self._forsPaths is None:
            return None
        dataPath, idxPath = self._forsPaths
        try:
            self._forsStore = IndexedJsonStore(dataPath, idxPath)
        except (ValueError, OSError):
            self._forsPaths = None
            with open(dataPath, encoding="utf-8") as fh:
                self.fors.update(json.loads(fh.read()))
            return None
        return self._forsStore

    def _getMethodsStore(self) -> IndexedJsonStore | None:
        if self._methodsStore is not None:
            return self._methodsStore
        if self._methodsPaths is None:
            return None
        dataPath, idxPath = self._methodsPaths
        try:
            self._methodsStore = IndexedJsonStore(dataPath, idxPath)
        except (ValueError, OSError):
            self._methodsPaths = None
            with open(dataPath, encoding="utf-8") as fh:
                for arglessSig, argfulls in json.loads(fh.read()).items():
                    self.methods[arglessSig] = decodeMethodVariants(arglessSig, argfulls)
            return None
        return self._methodsStore

    def fetchFors(self, key: str) -> list[str]:
        """Return anchor texts associated with `key`, lazily loading from `fors.idx` when enabled."""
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
        """Return method overload info for `key`, lazily loading from `methods.idx` when enabled."""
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

# The minimum entry is 10 lines long. "For" values can make it longer.
MINIMUM_ENTRY_LINES = 10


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


def _writeAtomicBinary(path: str, writeFn: t.Callable[[t.BinaryIO], None]) -> None:
    """Write a binary index file via a sibling temporary file and atomic `os.replace`."""
    tmpPath = f"{path}.{os.getpid()}.{id(writeFn)}.tmp"
    try:
        with open(tmpPath, "wb") as fh:
            writeFn(fh)
        os.replace(tmpPath, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmpPath)
        raise


def _writeAnchorIndexFile(
    idxPath: str,
    *,
    numKeys: int,
    tableSize: int,
    hashTable: list[int],
    dataOffsets: list[int],
    keyOffsets: list[int],
    keyChunks: list[bytes],
) -> None:
    def _write(idxf: t.BinaryIO) -> None:
        idxf.write(_HEADER_STRUCT.pack(ANCHOR_INDEX_MAGIC, ANCHOR_INDEX_VERSION, numKeys, tableSize))
        idxf.write(struct.pack(f"<{tableSize}I", *hashTable))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *dataOffsets))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *keyOffsets))
        idxf.write(b"".join(keyChunks))

    _writeAtomicBinary(idxPath, _write)


def _buildHashTable(keyChunks: list[bytes]) -> tuple[int, list[int]]:
    """
    Build an open-addressing uint32 hash table for `keyChunks`.
    Uses `zlib.crc32` (deterministic across Python processes/PYTHONHASHSEED and fast in C)
    and keeps load factor <= 50% so linear probing stays O(1) and always terminates.
    """
    tableSize = 16
    minSlots = max(16, len(keyChunks) * 2)
    while tableSize < minSlots:
        tableSize <<= 1
    tableMask = tableSize - 1

    hashTable = [_EMPTY_SLOT] * tableSize
    for idx, keyBytes in enumerate(keyChunks):
        slot = zlib.crc32(keyBytes) & tableMask
        while hashTable[slot] != _EMPTY_SLOT:
            slot = (slot + 1) & tableMask
        hashTable[slot] = idx
    return tableSize, hashTable


def _probeHashTable(
    imm: mmap.mmap,
    keyBytes: bytes,
    *,
    htBase: int,
    koffBase: int,
    kblobBase: int,
    tableMask: int,
) -> int | None:
    """Look up `keyBytes` in an open-addressing mmap hash table and return its key index, or None."""
    keyLen = len(keyBytes)
    unpackU32 = _U32_STRUCT.unpack_from
    unpack2U32 = _TWO_U32_STRUCT.unpack_from
    slot = zlib.crc32(keyBytes) & tableMask
    while True:
        keyIdx: int = unpackU32(imm, htBase + slot * 4)[0]
        if keyIdx == _EMPTY_SLOT:
            return None
        ks, ke = unpack2U32(imm, koffBase + keyIdx * 4)
        if ke - ks == keyLen and imm[kblobBase + ks : kblobBase + ke] == keyBytes:
            return keyIdx
        slot = (slot + 1) & tableMask


class IndexedAnchorStore:
    """
    O(1) memory-mapped reader for a single `anchors.data` file paired with its
    precomputed binary hash index (`anchors.idx`).

    Index layout (little-endian):
      - Header (16 bytes): magic `b"BSAI"`, version `uint32` (1), `numKeys` `uint32`, `tableSize` `uint32` (power of 2)
      - `hashTable`: `tableSize` x `uint32` key indices (`0xFFFFFFFF` = empty slot), probed via `crc32(keyBytes)`
      - `dataOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `anchors.data`
      - `keyOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `keyBlob`
      - `keyBlob`: concatenated UTF-8 bytes of all `numKeys` unique anchor keys
    """

    __slots__ = [
        "_closed",
        "_dataMmap",
        "_dataOffsetsBase",
        "_hashTableBase",
        "_idxMmap",
        "_keyBlobBase",
        "_keyOffsetsBase",
        "_numKeys",
        "_tableMask",
    ]

    def __init__(self, dataPath: str, idxPath: str) -> None:
        self._closed = False
        self._idxMmap: mmap.mmap | None = None
        self._dataMmap: mmap.mmap | None = None
        try:
            with open(idxPath, "rb") as idxFile:
                if os.fstat(idxFile.fileno()).st_size < _HEADER_STRUCT.size:
                    msg = f"Truncated anchor index header in {idxPath}"
                    raise ValueError(msg)
                self._idxMmap = mmap.mmap(idxFile.fileno(), 0, access=mmap.ACCESS_READ)
            magic, version, numKeys, tableSize = _HEADER_STRUCT.unpack_from(self._idxMmap, 0)
            if magic != ANCHOR_INDEX_MAGIC or version != ANCHOR_INDEX_VERSION:
                msg = f"Unsupported anchor index header in {idxPath}: magic={magic!r}, version={version}"
                raise ValueError(msg)
            if tableSize == 0 or (tableSize & (tableSize - 1)) != 0 or numKeys >= tableSize:
                msg = f"Invalid anchor index tableSize in {idxPath}: numKeys={numKeys}, tableSize={tableSize}"
                raise ValueError(msg)

            self._numKeys = numKeys
            self._tableMask = tableSize - 1
            self._hashTableBase = _HEADER_STRUCT.size
            self._dataOffsetsBase = self._hashTableBase + tableSize * 4
            self._keyOffsetsBase = self._dataOffsetsBase + (numKeys + 1) * 4
            self._keyBlobBase = self._keyOffsetsBase + (numKeys + 1) * 4
            if len(self._idxMmap) < self._keyBlobBase:
                msg = f"Truncated anchor index tables in {idxPath}"
                raise ValueError(msg)
            keyBlobSize: int = _U32_STRUCT.unpack_from(self._idxMmap, self._keyOffsetsBase + numKeys * 4)[0]
            if len(self._idxMmap) < self._keyBlobBase + keyBlobSize:
                msg = f"Truncated anchor index key blob in {idxPath}"
                raise ValueError(msg)

            expectedDataSize: int = _U32_STRUCT.unpack_from(self._idxMmap, self._dataOffsetsBase + numKeys * 4)[0]
            with open(dataPath, "rb") as dataFile:
                actualDataSize = os.fstat(dataFile.fileno()).st_size
                if actualDataSize != expectedDataSize:
                    msg = f"Anchor index size mismatch for {dataPath}: expected {expectedDataSize} bytes, found {actualDataSize}"
                    raise ValueError(msg)
                # Guard `actualDataSize > 0` because `mmap.mmap(fd, 0)` raises `ValueError` on empty files.
                if numKeys > 0 and actualDataSize > 0:
                    self._dataMmap = mmap.mmap(dataFile.fileno(), 0, access=mmap.ACCESS_READ)
        except Exception:
            self.close()
            raise

    def decodeRefs(self, key: str) -> list[t.Ref]:
        """Look up `key` in O(1) via the mmap hash index and decode its contiguous `anchors.data` slice."""
        if self._numKeys == 0 or self._idxMmap is None or self._dataMmap is None:
            return []
        keyIdx = _probeHashTable(
            self._idxMmap,
            key.encode("utf-8"),
            htBase=self._hashTableBase,
            koffBase=self._keyOffsetsBase,
            kblobBase=self._keyBlobBase,
            tableMask=self._tableMask,
        )
        if keyIdx is None:
            return []
        ds, de = _TWO_U32_STRUCT.unpack_from(self._idxMmap, self._dataOffsetsBase + keyIdx * 4)
        return _decodeKeySlice(key, self._dataMmap[ds:de].decode("utf-8"))

    def decodeAll(self) -> defaultdict[str, list[t.Ref]]:
        """Decode every anchor entry from `anchors.data` in a single sequential pass."""
        if self._dataMmap is None:
            return defaultdict(list)
        return decodeAnchors(self._dataMmap[:].decode("utf-8"))

    def close(self) -> None:
        """Close the memory maps."""
        if self._closed:
            return
        self._closed = True
        if self._dataMmap is not None:
            self._dataMmap.close()
            self._dataMmap = None
        if self._idxMmap is not None:
            self._idxMmap.close()
            self._idxMmap = None

    def __del__(self) -> None:
        self.close()


def _decodeKeySlice(key: str, rawSlice: str) -> list[t.Ref]:
    """Decode one or more contiguous entries for `key` from an `anchors.data` byte slice."""
    if "\r" in rawSlice:
        rawSlice = rawSlice.replace("\r\n", "\n")
    res: list[t.Ref] = []
    lines = rawSlice.split("\n")
    n = len(lines) - 1
    i = 0
    while i < n:
        j = i + MINIMUM_ENTRY_LINES
        while lines[j] != "-":
            j += 1
        res.append(
            Ref(
                text=key,
                displayText=lines[i + 1],
                type=lines[i + 2],
                spec=lines[i + 3],
                shortname=lines[i + 4],
                level=lines[i + 5],
                status=lines[i + 6],
                url=lines[i + 7],
                export=bool(lines[i + 8]),
                normative=bool(lines[i + 9]),
                for_=lines[i + MINIMUM_ENTRY_LINES : j],
            ),
        )
        i = j + 1
    return res


def writeIndexedAnchors(anchorsByKey: t.Mapping[str, list[str]], dataPath: str, idxPath: str) -> IndexBuildCounts:
    """
    Write grouped anchor entries to a single `anchors.data` file and its companion
    precomputed hash index `anchors.idx`.

    Each value in `anchorsByKey` is a list of complete formatted entry blocks (ending with `-\\n`).
    Returns `IndexBuildCounts(numKeys, numEntries)`.
    """
    # Sort by UTF-8 bytes so the output order is deterministic and locale-independent across platforms.
    sortedKeys = sorted(anchorsByKey.keys(), key=lambda s: s.encode("utf-8"))
    numKeys = len(sortedKeys)
    numEntries = 0

    dataOffsets: list[int] = []
    keyOffsets: list[int] = []
    keyChunks: list[bytes] = []
    dataPos = 0
    keyPos = 0

    with open(dataPath, "wb") as df:
        for key in sortedKeys:
            entries = anchorsByKey[key]
            numEntries += len(entries)
            dataOffsets.append(dataPos)
            keyBytes = key.encode("utf-8")
            keyOffsets.append(keyPos)
            keyChunks.append(keyBytes)
            keyPos += len(keyBytes)
            payload = "".join(entries).encode("utf-8")
            df.write(payload)
            dataPos += len(payload)
    dataOffsets.append(dataPos)
    keyOffsets.append(keyPos)

    tableSize, hashTable = _buildHashTable(keyChunks)
    _writeAnchorIndexFile(
        idxPath,
        numKeys=numKeys,
        tableSize=tableSize,
        hashTable=hashTable,
        dataOffsets=dataOffsets,
        keyOffsets=keyOffsets,
        keyChunks=keyChunks,
    )

    return IndexBuildCounts(numKeys, numEntries)


def buildAnchorIndex(dataPath: str, idxPath: str) -> IndexBuildCounts:
    """
    Build a precomputed `BSAI` v1 binary hash index (`idxPath`) for an existing
    single-file grouped `anchors.data` file (`dataPath`).

    All entries for a given key must appear contiguously in `dataPath`.
    Returns `IndexBuildCounts(numKeys, numEntries)`.
    """
    with open(dataPath, "rb") as df:
        raw = df.read()

    dataOffsets: list[int] = []
    keyOffsets: list[int] = []
    keyChunks: list[bytes] = []
    seenKeys: set[bytes] = set()
    prevKey: bytes | None = None
    keyPos = 0
    numEntries = 0
    pos = 0
    n = len(raw)
    find = raw.find
    hasCr = b"\r\n" in raw

    while pos < n:
        nl = find(b"\n", pos)
        if nl == -1:
            msg = f"Malformed anchor entry in {dataPath} at byte {pos}: missing newline"
            raise ValueError(msg)
        keyEnd = nl - 1 if hasCr and nl > pos and raw[nl - 1] == _CR_BYTE else nl
        keyBytes = raw[pos:keyEnd]
        if keyBytes != prevKey:
            if keyBytes in seenKeys:
                msg = f"Non-contiguous anchor key {keyBytes!r} in {dataPath} at byte {pos}"
                raise ValueError(msg)
            seenKeys.add(keyBytes)
            dataOffsets.append(pos)
            keyOffsets.append(keyPos)
            keyChunks.append(keyBytes)
            keyPos += len(keyBytes)
            prevKey = keyBytes

        p = nl
        for _ in range(MINIMUM_ENTRY_LINES - 1):
            p = find(b"\n", p + 1)
            if p == -1:
                msg = f"Truncated anchor entry in {dataPath} at byte {pos}"
                raise ValueError(msg)
        if not hasCr:
            sep = find(b"\n-\n", p)
            if sep == -1:
                msg = f"Missing '-' terminator in {dataPath} at byte {pos}"
                raise ValueError(msg)
            pos = sep + 3
        else:
            lineStart = p + 1
            while True:
                lineEnd = find(b"\n", lineStart)
                if lineEnd == -1:
                    msg = f"Missing '-' terminator in {dataPath} at byte {pos}"
                    raise ValueError(msg)
                strippedEnd = lineEnd - 1 if lineEnd > lineStart and raw[lineEnd - 1] == _CR_BYTE else lineEnd
                if raw[lineStart:strippedEnd] == b"-":
                    pos = lineEnd + 1
                    break
                lineStart = lineEnd + 1
        numEntries += 1

    dataOffsets.append(n)
    keyOffsets.append(keyPos)
    numKeys = len(keyChunks)
    tableSize, hashTable = _buildHashTable(keyChunks)
    _writeAnchorIndexFile(
        idxPath,
        numKeys=numKeys,
        tableSize=tableSize,
        hashTable=hashTable,
        dataOffsets=dataOffsets,
        keyOffsets=keyOffsets,
        keyChunks=keyChunks,
    )

    return IndexBuildCounts(numKeys, numEntries)


def mergeAnchorDirToIndexed(anchorsDir: str, dataPath: str, idxPath: str) -> IndexBuildCounts:
    """Merge legacy `anchors-*.data` files in `anchorsDir` into indexed `anchors.data` + `anchors.idx`."""
    anchorsByKey: defaultdict[str, list[str]] = defaultdict(list)
    for filename in sorted(os.listdir(anchorsDir)):
        if not filename.startswith("anchors-") or not filename.endswith(".data"):
            continue
        with open(os.path.join(anchorsDir, filename), encoding="utf-8") as fh:
            raw = fh.read()
        if not raw:
            continue
        lines = raw.split("\n")
        n = len(lines) - 1
        i = 0
        while i < n:
            key = lines[i]
            j = i + MINIMUM_ENTRY_LINES
            while lines[j] != "-":
                j += 1
            anchorsByKey[key].append("\n".join(lines[i : j + 1]) + "\n")
            i = j + 1
    return writeIndexedAnchors(anchorsByKey, dataPath, idxPath)


class IndexedJsonStore:
    """
    O(1) memory-mapped reader for a top-level JSON object file (e.g. `fors.json`,
    `methods.json`) paired with a precomputed binary hash index (`*.idx`).

    Index layout (little-endian):
      - Header (20 bytes): magic `b"BSJI"`, version `uint32` (1), `numKeys` `uint32`,
        `tableSize` `uint32` (power of 2), `dataSize` `uint32` (expected byte length of JSON file)
      - `hashTable`: `tableSize` x `uint32` key indices (`0xFFFFFFFF` = empty slot)
      - `valueSpans`: `numKeys` x `(uint32 start, uint32 end)` byte spans into the JSON file
      - `keyOffsets`: `(numKeys + 1)` x `uint32` byte offsets into `keyBlob`
      - `keyBlob`: concatenated UTF-8 bytes of all `numKeys` unique keys
    """

    __slots__ = [
        "_closed",
        "_dataMmap",
        "_hashTableBase",
        "_idxMmap",
        "_keyBlobBase",
        "_keyOffsetsBase",
        "_numKeys",
        "_tableMask",
        "_valueSpansBase",
    ]

    def __init__(self, jsonPath: str, idxPath: str) -> None:
        self._closed = False
        self._idxMmap: mmap.mmap | None = None
        self._dataMmap: mmap.mmap | None = None
        try:
            with open(idxPath, "rb") as idxFile:
                if os.fstat(idxFile.fileno()).st_size < _JSON_HEADER_STRUCT.size:
                    msg = f"Truncated JSON index header in {idxPath}"
                    raise ValueError(msg)
                self._idxMmap = mmap.mmap(idxFile.fileno(), 0, access=mmap.ACCESS_READ)
            magic, version, numKeys, tableSize, expectedDataSize = _JSON_HEADER_STRUCT.unpack_from(self._idxMmap, 0)
            if magic != JSON_INDEX_MAGIC or version != JSON_INDEX_VERSION:
                msg = f"Unsupported JSON index header in {idxPath}: magic={magic!r}, version={version}"
                raise ValueError(msg)
            if tableSize == 0 or (tableSize & (tableSize - 1)) != 0 or numKeys >= tableSize:
                msg = f"Invalid JSON index tableSize in {idxPath}: numKeys={numKeys}, tableSize={tableSize}"
                raise ValueError(msg)

            self._numKeys = numKeys
            self._tableMask = tableSize - 1
            self._hashTableBase = _JSON_HEADER_STRUCT.size
            self._valueSpansBase = self._hashTableBase + tableSize * 4
            self._keyOffsetsBase = self._valueSpansBase + numKeys * 8
            self._keyBlobBase = self._keyOffsetsBase + (numKeys + 1) * 4
            if len(self._idxMmap) < self._keyBlobBase:
                msg = f"Truncated JSON index tables in {idxPath}"
                raise ValueError(msg)
            keyBlobSize: int = _U32_STRUCT.unpack_from(self._idxMmap, self._keyOffsetsBase + numKeys * 4)[0]
            if len(self._idxMmap) < self._keyBlobBase + keyBlobSize:
                msg = f"Truncated JSON index key blob in {idxPath}"
                raise ValueError(msg)

            with open(jsonPath, "rb") as dataFile:
                actualDataSize = os.fstat(dataFile.fileno()).st_size
                if actualDataSize != expectedDataSize:
                    msg = f"JSON index size mismatch for {jsonPath}: expected {expectedDataSize} bytes, found {actualDataSize}"
                    raise ValueError(msg)
                # Guard `actualDataSize > 0` because `mmap.mmap(fd, 0)` raises `ValueError` on empty files.
                if numKeys > 0 and actualDataSize > 0:
                    self._dataMmap = mmap.mmap(dataFile.fileno(), 0, access=mmap.ACCESS_READ)
        except Exception:
            self.close()
            raise

    def get(self, key: str, default: t.Any = None) -> t.Any:
        """Look up `key` in O(1) and JSON-decode only its value slice."""
        if self._numKeys == 0 or self._idxMmap is None or self._dataMmap is None:
            return default
        keyIdx = _probeHashTable(
            self._idxMmap,
            key.encode("utf-8"),
            htBase=self._hashTableBase,
            koffBase=self._keyOffsetsBase,
            kblobBase=self._keyBlobBase,
            tableMask=self._tableMask,
        )
        if keyIdx is None:
            return default
        ds, de = _TWO_U32_STRUCT.unpack_from(self._idxMmap, self._valueSpansBase + keyIdx * 8)
        return json.loads(self._dataMmap[ds:de])

    def close(self) -> None:
        """Close the memory maps."""
        if self._closed:
            return
        self._closed = True
        if self._dataMmap is not None:
            self._dataMmap.close()
            self._dataMmap = None
        if self._idxMmap is not None:
            self._idxMmap.close()
            self._idxMmap = None

    def __del__(self) -> None:
        self.close()


def buildJsonObjectIndex(jsonPath: str, idxPath: str) -> int:
    """
    Build a precomputed `BSJI` v1 binary hash index (`idxPath`) for a top-level JSON object file (`jsonPath`).

    Returns the number of indexed unique keys.
    """
    with open(jsonPath, "rb") as fh:
        rawBytes = fh.read()
    text = rawBytes.decode("utf-8")
    n = len(text)
    decoder = json.JSONDecoder()
    ws = " \t\r\n"

    pos = 0
    while pos < n and text[pos] in ws:
        pos += 1
    if pos >= n or text[pos] != "{":
        msg = f"Expected top-level JSON object in {jsonPath}"
        raise ValueError(msg)
    pos += 1

    spansByKey: dict[bytes, tuple[int, int]] = {}
    bytePos = 0
    lastChar = 0

    # `JSONDecoder.raw_decode()` reports Unicode code-point offsets into `text`, whereas
    # `IndexedJsonStore` slices UTF-8 bytes from the mmap; track a monotonic cursor so
    # converting offsets across the file stays O(n) total.
    def toByteOffset(charPos: int) -> int:
        nonlocal bytePos, lastChar
        if charPos != lastChar:
            bytePos += len(text[lastChar:charPos].encode("utf-8"))
            lastChar = charPos
        return bytePos

    while True:
        while pos < n and text[pos] in ws:
            pos += 1
        if pos < n and text[pos] == "}":
            break
        key, pos = decoder.raw_decode(text, pos)
        if not isinstance(key, str):
            msg = f"Expected string key in JSON object {jsonPath} at char {pos}"
            raise ValueError(msg)
        while pos < n and text[pos] in ws:
            pos += 1
        if pos >= n or text[pos] != ":":
            msg = f"Expected ':' after key {key!r} in {jsonPath}"
            raise ValueError(msg)
        pos += 1
        while pos < n and text[pos] in ws:
            pos += 1
        valStartChar = pos
        _, valEndChar = decoder.raw_decode(text, pos)
        spansByKey[key.encode("utf-8")] = (toByteOffset(valStartChar), toByteOffset(valEndChar))
        pos = valEndChar
        while pos < n and text[pos] in ws:
            pos += 1
        if pos < n and text[pos] == ",":
            pos += 1
        elif pos < n and text[pos] == "}":
            break
        else:
            msg = f"Unexpected token in JSON object {jsonPath} at char {pos}"
            raise ValueError(msg)

    sortedItems = sorted(spansByKey.items())
    numKeys = len(sortedItems)
    keyChunks: list[bytes] = []
    keyOffsets: list[int] = []
    valueSpans: list[int] = []
    keyPos = 0
    for keyBytes, (vs, ve) in sortedItems:
        keyOffsets.append(keyPos)
        keyChunks.append(keyBytes)
        keyPos += len(keyBytes)
        valueSpans.append(vs)
        valueSpans.append(ve)
    keyOffsets.append(keyPos)

    tableSize, hashTable = _buildHashTable(keyChunks)

    def _writeJsonIdx(idxf: t.BinaryIO) -> None:
        idxf.write(_JSON_HEADER_STRUCT.pack(JSON_INDEX_MAGIC, JSON_INDEX_VERSION, numKeys, tableSize, len(rawBytes)))
        idxf.write(struct.pack(f"<{tableSize}I", *hashTable))
        if valueSpans:
            idxf.write(struct.pack(f"<{numKeys * 2}I", *valueSpans))
        idxf.write(struct.pack(f"<{numKeys + 1}I", *keyOffsets))
        idxf.write(b"".join(keyChunks))

    _writeAtomicBinary(idxPath, _writeJsonIdx)

    return numKeys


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


def decodeAnchors(linesIter: t.Iterator[str] | str) -> defaultdict[str, list[t.Ref]]:
    """Decode an entire anchor data file into a mapping of {key: [Ref, ...]}."""
    anchors: defaultdict[str, list[t.Ref]] = defaultdict(list)
    if isinstance(linesIter, str):
        raw = linesIter
    else:
        read = getattr(linesIter, "read", None)
        raw = read() if callable(read) else "".join(linesIter)
    if not raw:
        return anchors
    if "\r" in raw:
        raw = raw.replace("\r\n", "\n")
    lines = raw.split("\n")
    n = len(lines) - 1
    i = 0
    while i < n:
        aText = lines[i]
        displayText = lines[i + 1]
        j = i + MINIMUM_ENTRY_LINES
        while lines[j] != "-":
            j += 1
        for_ = lines[i + MINIMUM_ENTRY_LINES : j]
        nxt = j + 1
        anchors[aText].append(
            Ref(
                text=aText,
                displayText=displayText,
                type=lines[i + 2],
                spec=lines[i + 3],
                shortname=lines[i + 4],
                level=lines[i + 5],
                status=lines[i + 6],
                url=lines[i + 7],
                export=bool(lines[i + 8]),
                normative=bool(lines[i + 9]),
                for_=for_,
            ),
        )
        i = nxt
    return anchors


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
