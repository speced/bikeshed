# pylint: disable=protected-access
from __future__ import annotations

from collections import defaultdict

from .. import t

# HTML attributes indexed in DocumentIndex.byAttr (in addition to `id` in `byId` and `class` in `byClass`).
INDEXED_ATTRS: frozenset[str] = frozenset(
    {
        "data-algorithm",
        "data-dfn-for",
        "data-dfn-type",
        "data-export",
        "data-fill-with",
        "data-link-type",
        "data-lt",
        "data-md",
        "data-noexport",
        "data-replace-with",
        "rel",
        "scoped",
    },
)

# Internal `bs-*` attributes indexed in DocumentIndex.byBs (all stored in `Element.rareBs`).
INDEXED_BS_ATTRS: frozenset[str] = frozenset(
    {
        "bs-assert",
        "bs-attribute-info",
        "bs-boilerplate",
        "bs-caniuse",
        "bs-datablock-type",
        "bs-dict-member-info",
        "bs-exclude-if",
        "bs-heading",
        "bs-ignore",
        "bs-include-if",
        "bs-inline-github",
        "bs-opaque",
        "bs-remote-issue-id",
        "bs-spec-section",
        "bs-tracking-vector",
    },
)


def _orderKey(el: t.ElementT) -> tuple[float, ...]:
    """
    Compute the lexicographic document-order path of `el` from root using per-parent
    monotonic `_sibOrder` floats. Runs in O(depth) (~2-6 hops) with zero full-tree walks.
    Depths 0-5 are unrolled directly to avoid temp list + reverse + tuple allocations for ~99% of nodes.
    """
    p1 = el.parent
    if p1 is None:
        return ()
    p2 = p1.parent
    if p2 is None:
        return (el._sibOrder,)
    p3 = p2.parent
    if p3 is None:
        return (p1._sibOrder, el._sibOrder)
    p4 = p3.parent
    if p4 is None:
        return (p2._sibOrder, p1._sibOrder, el._sibOrder)
    p5 = p4.parent
    if p5 is None:
        return (p3._sibOrder, p2._sibOrder, p1._sibOrder, el._sibOrder)
    p6 = p5.parent
    if p6 is None:
        return (p4._sibOrder, p3._sibOrder, p2._sibOrder, p1._sibOrder, el._sibOrder)
    path = [el._sibOrder, p1._sibOrder, p2._sibOrder, p3._sibOrder, p4._sibOrder, p5._sibOrder]
    cur = p6
    while cur.parent is not None:
        path.append(cur._sibOrder)
        cur = cur.parent
    path.reverse()
    return tuple(path)


class DocumentIndex:
    """
    Live inverted index maintained over a document's `Element` tree.

    Buckets are insertion-ordered `dict[Element, None]` maps giving O(1) insert, O(1) delete,
    and O(1) membership. During `buildDocument`, elements are registered in exact pre-order so
    every bucket starts clean and in document order. Out-of-order insertions mark only affected
    buckets dirty; ordered queries lazily Timsort ONLY the requested dirty bucket using O(depth)
    `_orderKey` paths (never doing a full-tree walk!).
    """

    __slots__ = (
        "building",
        "byAttr",
        "byBs",
        "byClass",
        "byId",
        "byTag",
        "dirtyAttrs",
        "dirtyBs",
        "dirtyClasses",
        "dirtyIds",
        "dirtyLangClass",
        "dirtyTags",
        "dupeIds",
        "langClassEls",
        "root",
    )

    root: t.ElementT | None
    byTag: defaultdict[str, dict[t.ElementT, None]]
    byClass: defaultdict[str, dict[t.ElementT, None]]
    # Elements with a class containing "lang-" or "language-" (matches `[class*=lang-], [class*=language-]`).
    langClassEls: dict[t.ElementT, None]
    # Plain dict (not defaultdict) deleting empty buckets so keys accurately reflect all live IDs.
    byId: dict[str, dict[t.ElementT, None]]
    dupeIds: set[str]
    byAttr: defaultdict[str, dict[t.ElementT, None]]
    byBs: defaultdict[str, dict[t.ElementT, None]]
    building: bool
    dirtyTags: set[str]
    dirtyClasses: set[str]
    dirtyAttrs: set[str]
    dirtyBs: set[str]
    dirtyIds: set[str]
    dirtyLangClass: bool

    def __init__(self, root: t.ElementT, *, building: bool = False) -> None:
        self.root = root
        self.byTag = defaultdict(dict)
        self.byClass = defaultdict(dict)
        self.langClassEls = {}
        self.byId = {}
        self.dupeIds = set()
        self.byAttr = defaultdict(dict)
        self.byBs = defaultdict(dict)
        self.building = building
        self.dirtyTags = set()
        self.dirtyClasses = set()
        self.dirtyAttrs = set()
        self.dirtyBs = set()
        self.dirtyIds = set()
        self.dirtyLangClass = False
        if root._firstChildEl is None:
            self.registerDuringBuild(root)
        else:
            self.attachSubtree(root)

    def registerAttrsDuringBuild(self, el: t.ElementT) -> None:
        """Register an element's classes, attrs, and rareBs during `buildDocument` (tag/index already set)."""
        classes = el.classes
        if classes:
            byClass = self.byClass
            for c in classes:
                byClass[c][el] = None
                # Fast "lang" short-circuit; substring match mirrors `[class*=lang-], [class*=language-]`.
                if "lang" in c and ("lang-" in c or "language-" in c):
                    self.langClassEls[el] = None
        attrs = el.attrs
        if attrs:
            idVal = attrs.get("id")
            if idVal is not None:
                idBucket = self.byId.get(idVal)
                if idBucket is None:
                    self.byId[idVal] = {el: None}
                else:
                    idBucket[el] = None
                    self.dupeIds.add(idVal)
                if len(attrs) == 1:
                    attrs = None
            if attrs:
                indexedAttrs = INDEXED_ATTRS
                byAttr = self.byAttr
                for k in attrs:
                    if k in indexedAttrs:
                        byAttr[k][el] = None
        rareBs = el.rareBs
        if rareBs:
            indexedBs = INDEXED_BS_ATTRS
            byBs = self.byBs
            for k in rareBs:
                if k in indexedBs:
                    byBs[k][el] = None

    def registerDuringBuild(self, el: t.ElementT) -> None:
        """Register a freshly created element in strict pre-order during `buildDocument`."""
        el.index = self
        self.byTag[el._tag][el] = None
        if el.classes or el.attrs or el.rareBs:
            self.registerAttrsDuringBuild(el)

    def attachSubtree(self, root: t.ElementT) -> None:
        """Attach `root` and all its descendants to this index."""
        byTag = self.byTag
        dirtyTags = self.dirtyTags
        indexedAttrs = INDEXED_ATTRS
        indexedBs = INDEXED_BS_ATTRS

        node = root
        stack: list[t.ElementT] | None = None
        while True:
            node.index = self
            node._normative = None

            tag = node._tag
            tb = byTag[tag]
            tb[node] = None
            if len(tb) > 1:
                dirtyTags.add(tag)

            classes = node.classes
            if classes:
                byClass = self.byClass
                dirtyClasses = self.dirtyClasses
                for c in classes:
                    cb = byClass[c]
                    cb[node] = None
                    if len(cb) > 1:
                        dirtyClasses.add(c)
                    if "lang" in c and ("lang-" in c or "language-" in c):
                        langClassEls = self.langClassEls
                        langClassEls[node] = None
                        if len(langClassEls) > 1:
                            self.dirtyLangClass = True

            attrs = node.attrs
            if attrs:
                idVal = attrs.get("id")
                if idVal is not None:
                    byId = self.byId
                    ib = byId.get(idVal)
                    if ib is None:
                        byId[idVal] = {node: None}
                    else:
                        ib[node] = None
                        self.dupeIds.add(idVal)
                        self.dirtyIds.add(idVal)
                    if len(attrs) == 1:
                        attrs = None
                if attrs:
                    byAttr = self.byAttr
                    dirtyAttrs = self.dirtyAttrs
                    for k in attrs:
                        if k in indexedAttrs:
                            ab = byAttr[k]
                            ab[node] = None
                            if len(ab) > 1:
                                dirtyAttrs.add(k)

            rareBs = node.rareBs
            if rareBs:
                byBs = self.byBs
                dirtyBs = self.dirtyBs
                for k in rareBs:
                    if k in indexedBs:
                        bb = byBs[k]
                        bb[node] = None
                        if len(bb) > 1:
                            dirtyBs.add(k)

            cur = node._lastChildEl
            if cur is not None:
                if stack is None:
                    stack = []
                while cur is not None:
                    stack.append(cur)
                    cur = cur._prevEl
            if not stack:
                break
            node = stack.pop()

    def detachSubtree(self, root: t.ElementT) -> None:
        """Detach `root` and all its descendants from this index (preserving order of remaining entries)."""
        byTag = self.byTag
        indexedAttrs = INDEXED_ATTRS
        indexedBs = INDEXED_BS_ATTRS

        node = root
        stack: list[t.ElementT] | None = None
        while True:
            node.index = None
            node._normative = None

            byTag[node._tag].pop(node, None)

            classes = node.classes
            if classes:
                byClass = self.byClass
                for c in classes:
                    byClass[c].pop(node, None)
                    if "lang" in c and ("lang-" in c or "language-" in c):
                        self.langClassEls.pop(node, None)

            attrs = node.attrs
            if attrs:
                if "id" in attrs:
                    idVal = attrs["id"]
                    byId = self.byId
                    ib = byId.get(idVal)
                    if ib is not None:
                        ib.pop(node, None)
                        if not ib:
                            del byId[idVal]
                            self.dupeIds.discard(idVal)
                        elif len(ib) == 1:
                            self.dupeIds.discard(idVal)
                byAttr = self.byAttr
                for k in attrs:
                    if k in indexedAttrs:
                        byAttr[k].pop(node, None)

            rareBs = node.rareBs
            if rareBs:
                byBs = self.byBs
                for k in rareBs:
                    if k in indexedBs:
                        byBs[k].pop(node, None)

            cur = node._lastChildEl
            if cur is not None:
                if stack is None:
                    stack = []
                while cur is not None:
                    stack.append(cur)
                    cur = cur._prevEl
            if not stack:
                break
            node = stack.pop()

    def onTagChange(self, el: t.ElementT, oldTag: str, newTag: str) -> None:
        self.byTag[oldTag].pop(el, None)
        tb = self.byTag[newTag]
        tb[el] = None
        if len(tb) > 1 and not self.building:
            self.dirtyTags.add(newTag)

    def onClassAdded(self, el: t.ElementT, cls: str) -> None:
        cb = self.byClass[cls]
        cb[el] = None
        if len(cb) > 1 and not self.building:
            self.dirtyClasses.add(cls)
        if "lang" in cls and ("lang-" in cls or "language-" in cls) and el not in self.langClassEls:
            self.langClassEls[el] = None
            if len(self.langClassEls) > 1 and not self.building:
                self.dirtyLangClass = True

    def onClassRemoved(self, el: t.ElementT, cls: str) -> None:
        self.byClass[cls].pop(el, None)
        if "lang" in cls and ("lang-" in cls or "language-" in cls):
            if not (el.classes and any("lang" in c and ("lang-" in c or "language-" in c) for c in el.classes)):
                self.langClassEls.pop(el, None)

    def onIdChange(self, el: t.ElementT, oldId: str | None, newId: str | None) -> None:
        if oldId is not None:
            oldBucket = self.byId.get(oldId)
            if oldBucket is not None:
                oldBucket.pop(el, None)
                if not oldBucket:
                    del self.byId[oldId]
                    self.dupeIds.discard(oldId)
                elif len(oldBucket) == 1:
                    self.dupeIds.discard(oldId)
        if newId is not None:
            newBucket = self.byId.get(newId)
            if newBucket is None:
                self.byId[newId] = {el: None}
            else:
                newBucket[el] = None
                self.dupeIds.add(newId)
                if not self.building:
                    self.dirtyIds.add(newId)

    def onAttrAdded(self, el: t.ElementT, name: str) -> None:
        ab = self.byAttr[name]
        ab[el] = None
        if len(ab) > 1 and not self.building:
            self.dirtyAttrs.add(name)

    def onAttrRemoved(self, el: t.ElementT, name: str) -> None:
        self.byAttr[name].pop(el, None)

    def onBsAdded(self, el: t.ElementT, name: str) -> None:
        bb = self.byBs[name]
        bb[el] = None
        if len(bb) > 1 and not self.building:
            self.dirtyBs.add(name)

    def onBsRemoved(self, el: t.ElementT, name: str) -> None:
        self.byBs[name].pop(el, None)

    def sortInDocumentOrder(self, els: t.Iterable[t.ElementT]) -> list[t.ElementT]:
        res = list(els)
        if len(res) <= 1:
            return res
        res.sort(key=_orderKey)
        return res

    def _orderedBucket(
        self,
        buckets: dict[str, dict[t.ElementT, None]],
        dirtySet: set[str],
        key: str,
    ) -> list[t.ElementT]:
        bucket = buckets.get(key)
        if not bucket:
            return []
        if len(bucket) == 1:
            return list(bucket)
        if key in dirtySet:
            ordered = sorted(bucket, key=_orderKey)
            buckets[key] = dict.fromkeys(ordered)
            dirtySet.discard(key)
            return ordered
        return list(bucket)

    def byTagOrdered(self, tag: str) -> list[t.ElementT]:
        return self._orderedBucket(self.byTag, self.dirtyTags, tag)

    def byTagsOrdered(self, *tags: str) -> list[t.ElementT]:
        if len(tags) == 1:
            return self.byTagOrdered(tags[0])
        nonEmpty: list[str] = [tag for tag in tags if self.byTag.get(tag)]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byTagOrdered(nonEmpty[0])
        res: list[t.ElementT] = []
        for tag in nonEmpty:
            res.extend(self.byTag[tag])
        if len(res) <= 1:
            return res
        res.sort(key=_orderKey)
        return res

    def byClassOrdered(self, cls: str) -> list[t.ElementT]:
        return self._orderedBucket(self.byClass, self.dirtyClasses, cls)

    def byClassesOrdered(self, *classes: str) -> list[t.ElementT]:
        if len(classes) == 1:
            return self.byClassOrdered(classes[0])
        nonEmpty = [c for c in classes if self.byClass.get(c)]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byClassOrdered(nonEmpty[0])
        seen: dict[t.ElementT, None] = {}
        for c in nonEmpty:
            seen.update(self.byClass[c])
        if len(seen) <= 1:
            return list(seen)
        return sorted(seen, key=_orderKey)

    def byAttrOrdered(self, attr: str) -> list[t.ElementT]:
        if attr == "id":
            return self.allWithIdOrdered()
        return self._orderedBucket(self.byAttr, self.dirtyAttrs, attr)

    def byAttrsOrdered(self, *attrs: str) -> list[t.ElementT]:
        if len(attrs) == 1:
            return self.byAttrOrdered(attrs[0])
        nonEmpty = [a for a in attrs if (self.byId if a == "id" else self.byAttr.get(a))]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byAttrOrdered(nonEmpty[0])
        seen: dict[t.ElementT, None] = {}
        for a in nonEmpty:
            if a == "id":
                for bucket in self.byId.values():
                    seen.update(bucket)
            else:
                seen.update(self.byAttr[a])
        if len(seen) <= 1:
            return list(seen)
        return sorted(seen, key=_orderKey)

    def byBsOrdered(self, bsAttr: str) -> list[t.ElementT]:
        return self._orderedBucket(self.byBs, self.dirtyBs, bsAttr)

    def byBsesOrdered(self, *bsAttrs: str) -> list[t.ElementT]:
        if len(bsAttrs) == 1:
            return self.byBsOrdered(bsAttrs[0])
        nonEmpty = [a for a in bsAttrs if self.byBs.get(a)]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byBsOrdered(nonEmpty[0])
        seen: dict[t.ElementT, None] = {}
        for a in nonEmpty:
            seen.update(self.byBs[a])
        if len(seen) <= 1:
            return list(seen)
        return sorted(seen, key=_orderKey)

    def byLangClassOrdered(self) -> list[t.ElementT]:
        bucket = self.langClassEls
        if not bucket:
            return []
        if len(bucket) == 1:
            return list(bucket)
        if self.dirtyLangClass:
            ordered = sorted(bucket, key=_orderKey)
            self.langClassEls = dict.fromkeys(ordered)
            self.dirtyLangClass = False
            return ordered
        return list(bucket)

    def byIdOrdered(self, idVal: str) -> list[t.ElementT]:
        return self._orderedBucket(self.byId, self.dirtyIds, idVal)

    def allWithIdOrdered(self) -> list[t.ElementT]:
        if not self.byId:
            return []
        res: list[t.ElementT] = []
        for bucket in self.byId.values():
            res.extend(bucket)
        if len(res) <= 1:
            return res
        res.sort(key=_orderKey)
        return res

    def dispose(self) -> None:
        """Clear all index buckets and drop the root reference to break cycles with Elements."""
        self.byTag.clear()
        self.byClass.clear()
        self.langClassEls.clear()
        self.byId.clear()
        self.dupeIds.clear()
        self.byAttr.clear()
        self.byBs.clear()
        self.dirtyTags.clear()
        self.dirtyClasses.clear()
        self.dirtyAttrs.clear()
        self.dirtyBs.clear()
        self.dirtyIds.clear()
        self.dirtyLangClass = False
        self.root = None

    def idMap(self) -> dict[str, t.ElementT]:
        """Return `{id: last_element_with_id}` matching `{el.get('id'): el for el in findAll('[id]', doc)}`."""
        if not self.dupeIds:
            return {k: next(iter(v)) for k, v in self.byId.items()}
        res: dict[str, t.ElementT] = {}
        for k, v in self.byId.items():
            if len(v) == 1:
                res[k] = next(iter(v))
            else:
                ordered = self.byIdOrdered(k)
                res[k] = ordered[-1]
        return res
