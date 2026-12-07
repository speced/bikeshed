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
        "bs-include-if",
        "bs-inline-github",
        "bs-opaque",
        "bs-remote-issue-id",
        "bs-spec-section",
        "bs-tracking-vector",
    },
)

# High-frequency internal `bs-*` attributes promoted to direct typed slots on `Element`.
# All remaining low-frequency `bs-*` attributes live in `Element.rareBs`.
# Invariants:
# - None of these are in `INDEXED_BS_ATTRS` (so direct slot writes never bypass `DocumentIndex`).
# - Boolean presence flags (`bs-deco`, `bs-ignore`, `bs-nohighlight`, `bs-silently-dedup`) discard
#   attribute values on set and always return `""` from `.get()`.
# - Adding/renaming an entry requires updating: `Element` slots/`__init__`/`newEmpty`/`get`/`set`/
#   `_deleteAttr`/`hasAttr`/`hasAttrs`/`transferAttributes`/`clone`/`_cloneElForIDLIndex`,
#   `dom._allAttrItems`, and `parser/nodes.py` (`buildElementFromRawAttrs`, `sortAttrs`).
PROMOTED_BS_ATTRS: frozenset[str] = frozenset(
    {
        "bs-autolink-syntax",
        "bs-deco",
        "bs-ignore",
        "bs-line-number",
        "bs-link-for",
        "bs-lt",
        "bs-nohighlight",
        "bs-parse-context",
        "bs-silently-dedup",
    },
)


def _orderKey(el: Element) -> tuple[float, ...]:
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


def _renumberChildOrders(parent: Element) -> None:
    """Reassign clean integer `_sibOrder` floats to all direct Element children of `parent`."""
    cur = parent._firstChildEl
    order = 1.0
    while cur is not None:
        cur._sibOrder = order
        order += 1.0
        cur = cur._nextEl


def _normalizeInsertNodes(nodes: t.Sequence[t.NodeT]) -> list[t.NodeT]:
    """Detach any attached Elements in `nodes`, skip empty strings, and coalesce adjacent strings."""
    res: list[t.NodeT] = []
    for n in nodes:
        if isinstance(n, Element):
            if n.parent is not None:
                n.remove()
            res.append(n)
        elif n:
            if res and isinstance(res[-1], str):
                res[-1] += n
            else:
                res.append(n)
    return res


def _spliceChildren(parent: Element, pos: int, nodes: list[t.NodeT], nextEl: Element | None) -> None:
    """Splice normalized `nodes` into `parent.children` at `pos`, updating sibling links, boundary strings, and index."""
    if not nodes:
        return
    pChildren = parent.children
    idx = parent.index

    # Coalesce right boundary with pChildren[pos] if both are strings.
    if pos < len(pChildren):
        right = pChildren[pos]
        lastNode = nodes[-1]
        if isinstance(lastNode, str) and isinstance(right, str):
            nodes.pop()
            pChildren[pos] = lastNode + right
            if not nodes:
                return

    # Coalesce left boundary with pChildren[pos - 1] if both are strings.
    if pos > 0:
        left = pChildren[pos - 1]
        firstNode = nodes[0]
        if isinstance(firstNode, str) and isinstance(left, str):
            pChildren[pos - 1] = left + firstNode
            nodes = nodes[1:]
            if not nodes:
                return

    pChildren[pos:pos] = nodes
    newEls = [n for n in nodes if isinstance(n, Element)]
    if newEls:
        for el in newEls:
            el.parent = parent
        parent._linkInsertElsBefore(newEls, nextEl)
        if idx is not None:
            for el in newEls:
                idx.attachSubtree(el)


class Element:
    """
    Bespoke Python HTML element node with real DOM child lists (`Element | str`),
    O(1) doubly-linked element sibling pointers + fractional sibling order keys,
    separated HTML/internal (`bs-*`) attributes, parsed CSS classes, and optional
    live registration in a `DocumentIndex`.
    """

    __slots__ = (
        "_firstChildEl",
        "_lastChildEl",
        "_nextEl",
        "_normative",
        "_prevEl",
        "_sibOrder",
        "_tag",
        "attrs",
        "bsAutolinkSyntax",
        "bsDeco",
        "bsIgnore",
        "bsLinkFor",
        "bsLt",
        "bsNohighlight",
        "bsSilentlyDedup",
        "children",
        "classes",
        "index",
        "lineNumber",
        "parent",
        "parseContext",
        "rareBs",
    )

    _tag: str
    attrs: dict[str, str] | None
    rareBs: dict[str, str] | None
    classes: set[str] | None
    lineNumber: str | None
    parseContext: str | None
    bsLt: str | None
    bsAutolinkSyntax: str | None
    bsLinkFor: str | None
    bsSilentlyDedup: bool
    bsNohighlight: bool
    bsDeco: bool
    bsIgnore: bool
    children: list[Element | str]
    parent: Element | None
    _firstChildEl: Element | None
    _lastChildEl: Element | None
    _prevEl: Element | None
    _nextEl: Element | None
    _sibOrder: float
    index: DocumentIndex | None
    _normative: bool | None

    def __init__(self, tag: str, attrs: t.Mapping[str, str | None] | None = None) -> None:
        self._tag = tag
        self.attrs = None
        self.rareBs = None
        self.classes = None
        self.lineNumber = None
        self.parseContext = None
        self.bsLt = None
        self.bsAutolinkSyntax = None
        self.bsLinkFor = None
        self.bsSilentlyDedup = False
        self.bsNohighlight = False
        self.bsDeco = False
        self.bsIgnore = False
        self.children = []
        self.parent = None
        self._firstChildEl = None
        self._lastChildEl = None
        self._prevEl = None
        self._nextEl = None
        self._sibOrder = 0.0
        self.index = None
        self._normative = None

        if attrs:
            htmlAttrs: dict[str, str] | None = None
            rareBsAttrs: dict[str, str] | None = None
            for k, v in attrs.items():
                if v is None:
                    continue
                c0 = k[0] if k else ""
                if c0 == "c" and k == "class":
                    self.classes = set(v.split()) if v else set()
                elif c0 == "b" and k.startswith("bs-"):
                    if k in PROMOTED_BS_ATTRS:
                        if k == "bs-lt":
                            self.bsLt = v
                        elif k == "bs-link-for":
                            self.bsLinkFor = v
                        elif k == "bs-nohighlight":
                            self.bsNohighlight = True
                        elif k == "bs-autolink-syntax":
                            self.bsAutolinkSyntax = v
                        elif k == "bs-silently-dedup":
                            self.bsSilentlyDedup = True
                        elif k == "bs-deco":
                            self.bsDeco = True
                        elif k == "bs-ignore":
                            self.bsIgnore = True
                        elif k == "bs-line-number":
                            self.lineNumber = v
                        elif k == "bs-parse-context":
                            self.parseContext = v
                        else:
                            msg = f"Unhandled promoted bs-* attr: {k}"
                            raise AssertionError(msg)
                    elif rareBsAttrs is None:
                        rareBsAttrs = {k: v}
                    else:
                        rareBsAttrs[k] = v
                else:
                    if htmlAttrs is None:
                        htmlAttrs = {k: v}
                    else:
                        htmlAttrs[k] = v
            self.attrs = htmlAttrs
            self.rareBs = rareBsAttrs

    @classmethod
    def newEmpty(cls, tag: str) -> Element:
        """Fast-path empty constructor used by TreeBuilder before populating slots directly."""
        el = object.__new__(cls)
        el._tag = tag
        el.attrs = None
        el.rareBs = None
        el.classes = None
        el.lineNumber = None
        el.parseContext = None
        el.bsLt = None
        el.bsAutolinkSyntax = None
        el.bsLinkFor = None
        el.bsSilentlyDedup = False
        el.bsNohighlight = False
        el.bsDeco = False
        el.bsIgnore = False
        el.children = []
        el.parent = None
        el._firstChildEl = None
        el._lastChildEl = None
        el._prevEl = None
        el._nextEl = None
        el._sibOrder = 0.0
        el.index = None
        el._normative = None
        return el

    @property
    def tag(self) -> str:
        return self._tag

    @tag.setter
    def tag(self, newTag: str) -> None:
        oldTag = self._tag
        if newTag == oldTag:
            return
        self._tag = newTag
        idx = self.index
        if idx is not None:
            idx.onTagChange(self, oldTag, newTag)

    @t.overload
    def get(self, name: str) -> str | None: ...

    @t.overload
    def get[T](self, name: str, default: T) -> str | T: ...

    def get[T](self, name: str, default: T | None = None) -> str | T | None:
        attrs = self.attrs
        if attrs is not None:
            val = attrs.get(name)
            if val is not None:
                return val
        if not name:
            return default
        c0 = name[0]
        if c0 == "b":
            if name in PROMOTED_BS_ATTRS:
                if name == "bs-lt":
                    return self.bsLt if self.bsLt is not None else default
                if name == "bs-link-for":
                    return self.bsLinkFor if self.bsLinkFor is not None else default
                if name == "bs-nohighlight":
                    return "" if self.bsNohighlight else default
                if name == "bs-line-number":
                    return self.lineNumber if self.lineNumber is not None else default
                if name == "bs-autolink-syntax":
                    return self.bsAutolinkSyntax if self.bsAutolinkSyntax is not None else default
                if name == "bs-silently-dedup":
                    return "" if self.bsSilentlyDedup else default
                if name == "bs-deco":
                    return "" if self.bsDeco else default
                if name == "bs-ignore":
                    return "" if self.bsIgnore else default
                if name == "bs-parse-context":
                    return self.parseContext if self.parseContext is not None else default
                msg = f"Unhandled promoted bs-* attr: {name}"
                raise AssertionError(msg)
            rareBs = self.rareBs
            if rareBs is not None and name.startswith("bs-"):
                val = rareBs.get(name)
                if val is not None:
                    return val
        elif c0 == "c" and name == "class":
            classes = self.classes
            if classes is None:
                return default
            return " ".join(sorted(classes)) if classes else ""
        return default

    def set(self, name: str, value: str) -> None:
        idx = self.index
        c0 = name[0] if name else ""
        if c0 == "c" and name == "class":
            newClasses = set(value.split()) if value else set()
            oldClasses = self.classes
            self.classes = newClasses
            if idx is not None:
                if oldClasses:
                    for c in oldClasses - newClasses:
                        idx.onClassRemoved(self, c)
                for c in newClasses - oldClasses if oldClasses else newClasses:
                    idx.onClassAdded(self, c)
            if self._normative is not None:
                self.invalidateNormative()
            return
        if c0 == "b" and name.startswith("bs-"):
            if name in PROMOTED_BS_ATTRS:
                if name == "bs-lt":
                    self.bsLt = value
                elif name == "bs-link-for":
                    self.bsLinkFor = value
                elif name == "bs-silently-dedup":
                    self.bsSilentlyDedup = True
                elif name == "bs-autolink-syntax":
                    self.bsAutolinkSyntax = value
                elif name == "bs-nohighlight":
                    self.bsNohighlight = True
                elif name == "bs-deco":
                    self.bsDeco = True
                elif name == "bs-ignore":
                    self.bsIgnore = True
                elif name == "bs-line-number":
                    self.lineNumber = value
                elif name == "bs-parse-context":
                    self.parseContext = value
                else:
                    msg = f"Unhandled promoted bs-* attr: {name}"
                    raise AssertionError(msg)
                return
            if self.rareBs is None:
                self.rareBs = {name: value}
                if idx is not None and name in INDEXED_BS_ATTRS:
                    idx.onBsAdded(self, name)
            else:
                existed = name in self.rareBs
                self.rareBs[name] = value
                if not existed and idx is not None and name in INDEXED_BS_ATTRS:
                    idx.onBsAdded(self, name)
            return
        if c0 == "i" and name == "id":
            oldId = self.attrs.get("id") if self.attrs is not None else None
            if self.attrs is None:
                self.attrs = {"id": value}
            else:
                self.attrs["id"] = value
            if idx is not None and oldId != value:
                idx.onIdChange(self, oldId, value)
            return
        if self.attrs is None:
            self.attrs = {name: value}
            if idx is not None and name in INDEXED_ATTRS:
                idx.onAttrAdded(self, name)
        else:
            existed = name in self.attrs
            self.attrs[name] = value
            if not existed and idx is not None and name in INDEXED_ATTRS:
                idx.onAttrAdded(self, name)

    def _deleteAttr(self, name: str) -> None:
        idx = self.index
        c0 = name[0] if name else ""
        if c0 == "c" and name == "class":
            oldClasses = self.classes
            if oldClasses is not None:
                self.classes = None
                if idx is not None:
                    for c in oldClasses:
                        idx.onClassRemoved(self, c)
                if self._normative is not None:
                    self.invalidateNormative()
            return
        if c0 == "b" and name.startswith("bs-"):
            if name in PROMOTED_BS_ATTRS:
                if name == "bs-lt":
                    self.bsLt = None
                elif name == "bs-link-for":
                    self.bsLinkFor = None
                elif name == "bs-silently-dedup":
                    self.bsSilentlyDedup = False
                elif name == "bs-autolink-syntax":
                    self.bsAutolinkSyntax = None
                elif name == "bs-nohighlight":
                    self.bsNohighlight = False
                elif name == "bs-deco":
                    self.bsDeco = False
                elif name == "bs-ignore":
                    self.bsIgnore = False
                elif name == "bs-line-number":
                    self.lineNumber = None
                elif name == "bs-parse-context":
                    self.parseContext = None
                else:
                    msg = f"Unhandled promoted bs-* attr: {name}"
                    raise AssertionError(msg)
                return
            if self.rareBs is not None and name in self.rareBs:
                del self.rareBs[name]
                if not self.rareBs:
                    self.rareBs = None
                if idx is not None and name in INDEXED_BS_ATTRS:
                    idx.onBsRemoved(self, name)
            return
        if self.attrs is not None and name in self.attrs:
            oldVal = self.attrs.pop(name)
            if not self.attrs:
                self.attrs = None
            if idx is not None:
                if c0 == "i" and name == "id":
                    idx.onIdChange(self, oldVal, None)
                elif name in INDEXED_ATTRS:
                    idx.onAttrRemoved(self, name)

    def removeAttr(self, *attrNames: str) -> Element:
        for attrName in attrNames:
            self._deleteAttr(attrName)
        return self

    def renameAttr(self, oldAttr: str, newAttr: str) -> Element:
        if oldAttr == newAttr:
            return self
        val = self.get(oldAttr)
        if val is not None:
            self.set(newAttr, val)
            self._deleteAttr(oldAttr)
        return self

    def hasAttr(self, name: str) -> bool:
        attrs = self.attrs
        if attrs is not None and name in attrs:
            return True
        if not name:
            return False
        c0 = name[0]
        if c0 == "b":
            if name in PROMOTED_BS_ATTRS:
                if name == "bs-nohighlight":
                    return self.bsNohighlight
                if name == "bs-lt":
                    return self.bsLt is not None
                if name == "bs-link-for":
                    return self.bsLinkFor is not None
                if name == "bs-silently-dedup":
                    return self.bsSilentlyDedup
                if name == "bs-autolink-syntax":
                    return self.bsAutolinkSyntax is not None
                if name == "bs-deco":
                    return self.bsDeco
                if name == "bs-ignore":
                    return self.bsIgnore
                if name == "bs-line-number":
                    return self.lineNumber is not None
                if name == "bs-parse-context":
                    return self.parseContext is not None
                msg = f"Unhandled promoted bs-* attr: {name}"
                raise AssertionError(msg)
            return self.rareBs is not None and name in self.rareBs
        if c0 == "c" and name == "class":
            return self.classes is not None
        return False

    def hasAnyAttr(self, *attrNames: str) -> bool:
        return any(self.hasAttr(attrName) for attrName in attrNames)

    def hasAttrs(self) -> bool:
        return (
            bool(self.attrs)
            or bool(self.rareBs)
            or self.classes is not None
            or self.lineNumber is not None
            or self.parseContext is not None
            or self.bsLt is not None
            or self.bsAutolinkSyntax is not None
            or self.bsLinkFor is not None
            or self.bsSilentlyDedup
            or self.bsNohighlight
            or self.bsDeco
            or self.bsIgnore
        )

    def transferAttributes(self, target: Element, *, mergeClass: bool = False) -> Element:
        if self.attrs:
            for k, v in self.attrs.items():
                target.set(k, v)
        if self.rareBs:
            for k, v in self.rareBs.items():
                target.set(k, v)
        if self.lineNumber is not None:
            target.lineNumber = self.lineNumber
        if self.parseContext is not None:
            target.parseContext = self.parseContext
        if self.bsLt is not None:
            target.bsLt = self.bsLt
        if self.bsAutolinkSyntax is not None:
            target.bsAutolinkSyntax = self.bsAutolinkSyntax
        if self.bsLinkFor is not None:
            target.bsLinkFor = self.bsLinkFor
        if self.bsSilentlyDedup:
            target.bsSilentlyDedup = True
        if self.bsNohighlight:
            target.bsNohighlight = True
        if self.bsDeco:
            target.bsDeco = True
        if self.bsIgnore:
            target.bsIgnore = True
        if self.classes is not None:
            if mergeClass and target.classes is not None:
                idx = target.index
                changed = False
                for c in self.classes:
                    if c not in target.classes:
                        target.classes.add(c)
                        changed = True
                        if idx is not None:
                            idx.onClassAdded(target, c)
                if changed and target._normative is not None:
                    target.invalidateNormative()
            else:
                newClasses = self.classes.copy()
                oldClasses = target.classes
                target.classes = newClasses
                idx = target.index
                if idx is not None:
                    if oldClasses:
                        for c in oldClasses - newClasses:
                            idx.onClassRemoved(target, c)
                    for c in newClasses - oldClasses if oldClasses else newClasses:
                        idx.onClassAdded(target, c)
                if target._normative is not None:
                    target.invalidateNormative()
        return target

    def treeAttr(self, attrName: str) -> str | None:
        cur: Element | None = self
        if attrName.startswith("bs-") and attrName not in PROMOTED_BS_ATTRS:
            while cur is not None:
                if cur.rareBs is not None and attrName in cur.rareBs:
                    return cur.rareBs[attrName]
                cur = cur.parent
            return None
        while cur is not None:
            val = cur.get(attrName)
            if val is not None:
                return val
            cur = cur.parent
        return None

    def closestAttr(self, *attrs: str) -> tuple[str, str] | tuple[None, None]:
        cur: Element | None = self
        if all(a.startswith("bs-") and a not in PROMOTED_BS_ATTRS for a in attrs):
            while cur is not None:
                rareBs = cur.rareBs
                if rareBs is not None:
                    for attrName in attrs:
                        val = rareBs.get(attrName)
                        if val is not None:
                            return attrName, val
                cur = cur.parent
            return None, None
        while cur is not None:
            for attrName in attrs:
                val = cur.get(attrName)
                if val is not None:
                    return attrName, val
            cur = cur.parent
        return None, None

    def hasClass(self, cls: str) -> bool:
        return self.classes is not None and cls in self.classes

    def addClass(self, cls: str) -> Element:
        if " " in cls or "\t" in cls or "\n" in cls:
            tokens = cls.split()
            if not tokens:
                return self
            if self.classes is None:
                self.classes = set()
            idx = self.index
            for tok in tokens:
                if tok not in self.classes:
                    self.classes.add(tok)
                    if idx is not None:
                        idx.onClassAdded(self, tok)
            if self._normative is not None:
                self.invalidateNormative()
            return self
        if not cls:
            return self
        if self.classes is None:
            self.classes = {cls}
        elif cls in self.classes:
            return self
        else:
            self.classes.add(cls)
        if self.index is not None:
            self.index.onClassAdded(self, cls)
        if self._normative is not None:
            self.invalidateNormative()
        return self

    def removeClass(self, cls: str) -> Element:
        if self.classes is None or cls not in self.classes:
            return self
        self.classes.remove(cls)
        if not self.classes:
            self.classes = None
        if self.index is not None:
            self.index.onClassRemoved(self, cls)
        if self._normative is not None:
            self.invalidateNormative()
        return self

    def invalidateNormative(self) -> None:
        """
        Clear cached `_normative` flags on this subtree (pruning branches where already None).
        Only indexed (attached) elements cache `_normative`, so pruning is sound because an
        attached descendant can only have a cached `_normative` while an ancestor is None if a
        nearer ancestor had an explicit normative/informative class that already overrides `self`.
        """
        stack = [self]
        while stack:
            node = stack.pop()
            if node._normative is None:
                continue
            node._normative = None
            cur = node._firstChildEl
            while cur is not None:
                if cur._normative is not None:
                    stack.append(cur)
                cur = cur._nextEl

    def appendText(self, text: str) -> None:
        if not text:
            return
        children = self.children
        if children and isinstance(children[-1], str):
            children[-1] += text
        else:
            children.append(text)

    def _linkAppendEl(self, child: Element) -> None:
        last = self._lastChildEl
        if last is None:
            self._firstChildEl = child
            self._lastChildEl = child
            child._prevEl = None
            child._nextEl = None
            child._sibOrder = 1.0
        else:
            last._nextEl = child
            child._prevEl = last
            child._nextEl = None
            self._lastChildEl = child
            child._sibOrder = last._sibOrder + 1.0

    def _linkInsertElsBefore(self, newEls: list[Element], nextEl: Element | None) -> None:
        """Link a non-empty list of detached Elements into `self`'s sibling chain right before `nextEl` (or at end)."""
        if nextEl is None:
            for el in newEls:
                self._linkAppendEl(el)
            return

        prevEl = nextEl._prevEl
        firstNew = newEls[0]
        lastNew = newEls[-1]

        # Wire doubly-linked list pointers
        if prevEl is not None:
            prevEl._nextEl = firstNew
            firstNew._prevEl = prevEl
        else:
            self._firstChildEl = firstNew
            firstNew._prevEl = None

        for i in range(len(newEls) - 1):
            a = newEls[i]
            b = newEls[i + 1]
            a._nextEl = b
            b._prevEl = a

        lastNew._nextEl = nextEl
        nextEl._prevEl = lastNew

        # Assign strictly increasing `_sibOrder` floats
        k = len(newEls)
        if prevEl is None:
            base = nextEl._sibOrder - k
            for i, el in enumerate(newEls):
                el._sibOrder = base + i
        else:
            lo = prevEl._sibOrder
            hi = nextEl._sibOrder
            step = (hi - lo) / (k + 1)
            prevOrder = lo
            ok = True
            for i, el in enumerate(newEls, 1):
                o = lo + step * i
                if o <= prevOrder or o >= hi:
                    ok = False
                    break
                el._sibOrder = o
                prevOrder = o
            if not ok:
                _renumberChildOrders(self)

    def appendElement(self, child: Element) -> Element:
        if child.parent is not None:
            child.remove()
        self.children.append(child)
        child.parent = self
        self._linkAppendEl(child)
        idx = self.index
        if idx is not None:
            if idx.building and child._firstChildEl is None:
                idx.registerDuringBuild(child)
            else:
                idx.attachSubtree(child)
        return child

    @t.overload
    def appendChild(self, first: Element, /, *rest: Element, allowEmpty: bool = False) -> Element: ...

    @t.overload
    def appendChild(self, *children: t.NodeT | None, allowEmpty: bool = False) -> Element | None: ...

    def appendChild(self, *children: t.NodeT | None, allowEmpty: bool = False) -> Element | None:
        if len(children) == 0:
            if not allowEmpty:
                msg = "Empty child list appended without allowEmpty=True"
                raise Exception(msg)
            return None
        pChildren = self.children
        idx = self.index
        ret: Element | None = None
        for child in children:
            if child is None:
                continue
            if isinstance(child, Element):
                if child.parent is not None:
                    child.remove()
                pChildren.append(child)
                child.parent = self
                last = self._lastChildEl
                if last is None:
                    self._firstChildEl = child
                    self._lastChildEl = child
                    child._prevEl = None
                    child._nextEl = None
                    child._sibOrder = 1.0
                else:
                    last._nextEl = child
                    child._prevEl = last
                    child._nextEl = None
                    self._lastChildEl = child
                    child._sibOrder = last._sibOrder + 1.0
                if idx is not None:
                    idx.attachSubtree(child)
                ret = child
            else:
                if child:
                    if pChildren and isinstance(pChildren[-1], str):
                        pChildren[-1] += child
                    else:
                        pChildren.append(child)
                ret = None
        return ret

    def prependChild(self, *children: t.NodeT) -> None:
        if not children:
            return
        nodes = _normalizeInsertNodes(children)
        _spliceChildren(self, 0, nodes, self._firstChildEl)

    def insertBefore(self, *els: t.NodeT) -> Element:
        parent = self.parent
        assert parent is not None
        if not els:
            return self
        nodes = _normalizeInsertNodes(els)
        pos = parent.children.index(self)
        _spliceChildren(parent, pos, nodes, self)
        return self

    def insertAfter(self, *els: t.NodeT) -> Element:
        """Insert `els` immediately after `self` in its parent's children."""
        parent = self.parent
        assert parent is not None
        if not els:
            return self
        nodes = _normalizeInsertNodes(els)
        pos = parent.children.index(self) + 1
        _spliceChildren(parent, pos, nodes, self._nextEl)
        for n in reversed(nodes):
            if isinstance(n, Element):
                return n
        return self

    def insertAfterText(self, *els: t.NodeT) -> Element:
        """Insert `els` after `self` and any immediately following text node in its parent's children."""
        parent = self.parent
        assert parent is not None
        if not els:
            return self
        nodes = _normalizeInsertNodes(els)
        pos = parent.children.index(self) + 1
        if pos < len(parent.children) and isinstance(parent.children[pos], str):
            pos += 1
        _spliceChildren(parent, pos, nodes, self._nextEl)
        for n in reversed(nodes):
            if isinstance(n, Element):
                return n
        return self

    def remove(self) -> Element:
        """Remove `self` from its parent (coalescing adjacent text siblings) and detach from its DocumentIndex."""
        parent = self.parent
        if parent is None:
            return self
        # Unlink from parent's doubly-linked element sibling list in O(1)
        prev = self._prevEl
        nxt = self._nextEl
        if prev is not None:
            prev._nextEl = nxt
        else:
            parent._firstChildEl = nxt
        if nxt is not None:
            nxt._prevEl = prev
        else:
            parent._lastChildEl = prev
        self._prevEl = None
        self._nextEl = None

        children = parent.children
        i = children.index(self)
        del children[i]
        if 0 < i < len(children):
            left = children[i - 1]
            right = children[i]
            if isinstance(left, str) and isinstance(right, str):
                children[i - 1] = left + right
                del children[i]
        self.parent = None
        idx = self.index
        if idx is not None:
            idx.detachSubtree(self)
        return self

    def replaceWith(self, *replacements: t.NodeT) -> t.NodeT | None:
        if not replacements:
            self.remove()
            return None
        if len(replacements) == 1 and self is replacements[0]:
            # Sometimes we replace a node.... with itself
            return self
        parent = self.parent
        assert parent is not None
        # Detach any attached replacement elements other than `self` first so `pos` stays valid.
        for n in replacements:
            if isinstance(n, Element) and n is not self and n.parent is not None:
                n.remove()

        pChildren = parent.children
        pos = pChildren.index(self)
        prevEl = self._prevEl
        nextEl = self._nextEl
        if prevEl is not None:
            prevEl._nextEl = nextEl
        else:
            parent._firstChildEl = nextEl
        if nextEl is not None:
            nextEl._prevEl = prevEl
        else:
            parent._lastChildEl = prevEl
        self._prevEl = None
        self._nextEl = None
        self.parent = None
        idx = self.index
        if idx is not None:
            idx.detachSubtree(self)

        # Normalize replacements (skip empty strings, coalesce adjacent strings).
        nodes: list[t.NodeT] = []
        for n in replacements:
            if isinstance(n, Element):
                nodes.append(n)
            elif n:
                if nodes and isinstance(nodes[-1], str):
                    nodes[-1] += n
                else:
                    nodes.append(n)

        if not nodes:
            del pChildren[pos]
            if 0 < pos < len(pChildren):
                left = pChildren[pos - 1]
                right = pChildren[pos]
                if isinstance(left, str) and isinstance(right, str):
                    pChildren[pos - 1] = left + right
                    del pChildren[pos]
            return replacements[0]

        start = pos
        end = pos + 1
        if end < len(pChildren):
            right = pChildren[end]
            lastNode = nodes[-1]
            if isinstance(lastNode, str) and isinstance(right, str):
                nodes[-1] = lastNode + right
                end += 1
        if start > 0:
            left = pChildren[start - 1]
            firstNode = nodes[0]
            if isinstance(firstNode, str) and isinstance(left, str):
                nodes[0] = left + firstNode
                start -= 1
        pChildren[start:end] = nodes

        newEls = [n for n in nodes if isinstance(n, Element)]
        if newEls:
            for el in newEls:
                el.parent = parent
            parent._linkInsertElsBefore(newEls, nextEl)
            pIdx = parent.index
            if pIdx is not None:
                for el in newEls:
                    pIdx.attachSubtree(el)
        return replacements[0]

    def removeTrailingWhitespaceSibling(self) -> Element:
        """Remove an immediately following whitespace-only text sibling in `self.parent.children`, if any."""
        parent = self.parent
        if parent is None:
            return self
        children = parent.children
        pos = children.index(self)
        if pos + 1 < len(children):
            nxt = children[pos + 1]
            if isinstance(nxt, str) and nxt.isspace():
                del children[pos + 1]
        return self

    def replaceWithContents(self) -> t.NodeT | None:
        return self.replaceWith(*self.clearChildren())

    def clearChildren(self) -> list[Element | str]:
        """Remove and return all children (detaching any Element children from parent and DocumentIndex)."""
        old = self.children
        if not old:
            return []
        self.children = []
        idx = self.index
        cur = self._firstChildEl
        self._firstChildEl = None
        self._lastChildEl = None
        while cur is not None:
            nxt = cur._nextEl
            cur.parent = None
            cur._prevEl = None
            cur._nextEl = None
            if idx is not None:
                idx.detachSubtree(cur)
            cur = nxt
        return old

    def clearContents(self) -> Element:
        self.clearChildren()
        return self

    def appendContents(self, container: Element | t.NodeListT) -> Element:
        if isinstance(container, Element):
            nodes: t.NodeListT = container.clearChildren()
        else:
            nodes = container
        self.appendChild(*nodes, allowEmpty=True)
        return self

    def replaceContents(self, newElements: Element | t.NodeListT) -> Element:
        self.clearChildren()
        return self.appendContents(newElements)

    def setFreshChildren(self, nodes: list[Element | str]) -> None:
        """
        Fast-path replacement of children with freshly constructed, detached `Element | str` nodes.
        Preconditions:
        - `nodes` is already text-normalized (no `""` entries and no adjacent `str` items).
        - No `Element` in `nodes` has a parent or live `DocumentIndex`.
        - Takes ownership of `nodes` directly without copying.
        """
        self.clearChildren()
        if not nodes:
            return
        self.children = nodes
        prevEl: Element | None = None
        order = 1.0
        idx = self.index
        for n in nodes:
            if isinstance(n, Element):
                n.parent = self
                n._sibOrder = order
                order += 1.0
                if prevEl is None:
                    self._firstChildEl = n
                    n._prevEl = None
                else:
                    prevEl._nextEl = n
                    n._prevEl = prevEl
                prevEl = n
        if prevEl is not None:
            prevEl._nextEl = None
        self._lastChildEl = prevEl
        if idx is not None and self._firstChildEl is not None:
            cur: Element | None = self._firstChildEl
            while cur is not None:
                idx.attachSubtree(cur)
                cur = cur._nextEl

    def wrapContents(self, wrapperEl: Element) -> Element:
        wrapperEl.appendContents(self)
        self.appendChild(wrapperEl, allowEmpty=True)
        return self

    def copy(self) -> Element:
        """Deep copy of this element with line numbers stripped (detached from parent and index)."""
        return self.clone(deep=True, stripLineNumbers=True)

    def clone(self, *, deep: bool = True, stripLineNumbers: bool = False) -> Element:
        """Fast deep or shallow copy of this element (always detached, with `parent=None`, `index=None`)."""
        newEl = object.__new__(Element)
        newEl._tag = self._tag
        newEl.attrs = self.attrs.copy() if self.attrs is not None else None
        newEl.rareBs = self.rareBs.copy() if self.rareBs is not None else None
        newEl.classes = self.classes.copy() if self.classes is not None else None
        newEl.lineNumber = None if stripLineNumbers else self.lineNumber
        newEl.parseContext = self.parseContext
        newEl.bsLt = self.bsLt
        newEl.bsAutolinkSyntax = self.bsAutolinkSyntax
        newEl.bsLinkFor = self.bsLinkFor
        newEl.bsSilentlyDedup = self.bsSilentlyDedup
        newEl.bsNohighlight = self.bsNohighlight
        newEl.bsDeco = self.bsDeco
        newEl.bsIgnore = self.bsIgnore
        newEl.parent = None
        newEl._firstChildEl = None
        newEl._lastChildEl = None
        newEl._prevEl = None
        newEl._nextEl = None
        newEl._sibOrder = 0.0
        newEl.index = None
        newEl._normative = None
        if deep and self.children:
            newChildren: list[Element | str] = []
            prevCopy: Element | None = None
            order = 1.0
            for c in self.children:
                if isinstance(c, Element):
                    cc = c.clone(deep=True, stripLineNumbers=stripLineNumbers)
                    cc.parent = newEl
                    cc._sibOrder = order
                    order += 1.0
                    if prevCopy is None:
                        newEl._firstChildEl = cc
                    else:
                        prevCopy._nextEl = cc
                        cc._prevEl = prevCopy
                    prevCopy = cc
                    newChildren.append(cc)
                else:
                    newChildren.append(c)
            newEl._lastChildEl = prevCopy
            newEl.children = newChildren
        else:
            newEl.children = []
        return newEl

    def cloneChildrenForIDLIndex(self, outNodes: list[Element | str]) -> None:
        """
        Append deep detached clones of this element's children to `outNodes` for the IDL Index,
        simultaneously stripping `lineNumber` and `id` attributes and converting `<dfn id=X>`
        into `<a href="#X">` without touching any live `DocumentIndex`.
        """
        for c in self.children:
            if isinstance(c, Element):
                outNodes.append(c._cloneElForIDLIndex())
            elif c:
                if outNodes and isinstance(outNodes[-1], str):
                    outNodes[-1] += c
                else:
                    outNodes.append(c)

    def _cloneElForIDLIndex(self) -> Element:
        newEl = object.__new__(Element)
        srcAttrs = self.attrs
        if srcAttrs is not None and "id" in srcAttrs:
            idVal = srcAttrs["id"]
            newAttrs = {k: v for k, v in srcAttrs.items() if k != "id"}
            if self._tag == "dfn":
                newEl._tag = "a"
                newAttrs["href"] = "#" + idVal
            else:
                newEl._tag = self._tag
            newEl.attrs = newAttrs if newAttrs else None
        else:
            newEl._tag = self._tag
            newEl.attrs = srcAttrs.copy() if srcAttrs is not None else None
        newEl.rareBs = self.rareBs.copy() if self.rareBs is not None else None
        newEl.classes = self.classes.copy() if self.classes is not None else None
        newEl.lineNumber = None
        newEl.parseContext = self.parseContext
        newEl.bsLt = self.bsLt
        newEl.bsAutolinkSyntax = self.bsAutolinkSyntax
        newEl.bsLinkFor = self.bsLinkFor
        newEl.bsSilentlyDedup = self.bsSilentlyDedup
        newEl.bsNohighlight = self.bsNohighlight
        newEl.bsDeco = self.bsDeco
        newEl.bsIgnore = self.bsIgnore
        newEl.parent = None
        newEl._firstChildEl = None
        newEl._lastChildEl = None
        newEl._prevEl = None
        newEl._nextEl = None
        newEl._sibOrder = 0.0
        newEl.index = None
        newEl._normative = None
        if self.children:
            newChildren: list[Element | str] = []
            prevCopy: Element | None = None
            order = 1.0
            for c in self.children:
                if isinstance(c, Element):
                    cc = c._cloneElForIDLIndex()
                    cc.parent = newEl
                    cc._sibOrder = order
                    order += 1.0
                    if prevCopy is None:
                        newEl._firstChildEl = cc
                    else:
                        prevCopy._nextEl = cc
                        cc._prevEl = prevCopy
                    prevCopy = cc
                    newChildren.append(cc)
                else:
                    newChildren.append(c)
            newEl._lastChildEl = prevCopy
            newEl.children = newChildren
        else:
            newEl.children = []
        return newEl

    def childNodes(self, *, clear: bool = False) -> list[Element | str]:
        if clear:
            return self.clearChildren()
        return list(self.children)

    def childElements(self) -> t.Iterator[Element]:
        """Lazy iterator over direct Element children (do not mutate siblings while iterating)."""
        cur = self._firstChildEl
        while cur is not None:
            yield cur
            cur = cur._nextEl

    def elementChildren(self) -> list[Element]:
        """Materialized list snapshot of direct Element children (safe to mutate DOM while iterating)."""
        res: list[Element] = []
        cur = self._firstChildEl
        while cur is not None:
            res.append(cur)
            cur = cur._nextEl
        return res

    def firstChildElement(self) -> Element | None:
        return self._firstChildEl

    def hasChildElements(self) -> bool:
        return self._firstChildEl is not None

    def isEmpty(self) -> bool:
        children = self.children
        if not children:
            return True
        return len(children) == 1 and isinstance(children[0], str) and children[0].isspace()

    def hasOnlyChild(self, *, wsAllowed: bool = True) -> Element | None:
        children = self.children
        n = len(children)
        # Under text normalization (no adjacent strings), a single element has at most [ws, el, ws].
        if n == 0 or n > 3:
            return None
        single: Element | None = None
        for c in children:
            if isinstance(c, Element):
                if single is not None:
                    return None
                single = c
            else:
                if not wsAllowed or not c.isspace():
                    return None
        return single

    def isOnlyChild(self, *, wsAllowed: bool = True) -> bool:
        parent = self.parent
        if parent is None:
            return True
        return parent.hasOnlyChild(wsAllowed=wsAllowed) is not None

    def closestAncestor(self, pred: t.Callable[[Element], bool]) -> Element | None:
        cur = self.parent
        while cur is not None:
            if pred(cur):
                return cur
            cur = cur.parent
        return None

    def closestAncestorTag(self, *tags: str) -> Element | None:
        cur = self.parent
        if len(tags) == 1:
            target = tags[0]
            while cur is not None:
                if cur._tag == target:
                    return cur
                cur = cur.parent
            return None
        while cur is not None:
            if cur._tag in tags:
                return cur
            cur = cur.parent
        return None

    def filterAncestors(self, pred: t.Callable[[Element], bool]) -> t.Iterator[Element]:
        cur = self.parent
        while cur is not None:
            if pred(cur):
                yield cur
            cur = cur.parent

    def hasAncestor(self, pred: t.Callable[[Element], bool]) -> bool:
        cur = self.parent
        while cur is not None:
            if pred(cur):
                return True
            cur = cur.parent
        return False

    def hasAncestorTag(self, *tags: str) -> bool:
        return self.closestAncestorTag(*tags) is not None

    def hasAncestorClass(self, cls: str) -> bool:
        cur = self.parent
        while cur is not None:
            if cur.classes is not None and cls in cur.classes:
                return True
            cur = cur.parent
        return False

    def nodeIter(self, *, clear: bool = False) -> t.Iterator[Element | str]:
        yield self
        children = self.clearChildren() if clear else list(self.children)
        for c in children:
            if isinstance(c, Element):
                yield from c.nodeIter(clear=clear)
            else:
                yield c

    def iterElements(self, *tags: str) -> t.Iterator[Element]:
        """Pre-order DFS yielding `self` and all descendant Elements, optionally filtered by `tags`."""
        if not tags:
            stack = [self]
            while stack:
                el = stack.pop()
                yield el
                cur = el._lastChildEl
                while cur is not None:
                    stack.append(cur)
                    cur = cur._prevEl
        elif len(tags) == 1:
            target = tags[0]
            stack = [self]
            while stack:
                el = stack.pop()
                if el._tag == target:
                    yield el
                cur = el._lastChildEl
                while cur is not None:
                    stack.append(cur)
                    cur = cur._prevEl
        else:
            tagSet = frozenset(tags)
            stack = [self]
            while stack:
                el = stack.pop()
                if el._tag in tagSet:
                    yield el
                cur = el._lastChildEl
                while cur is not None:
                    stack.append(cur)
                    cur = cur._prevEl

    def iterAncestors(self, tag: str | None = None, *, includeSelf: bool = False) -> t.Iterator[Element]:
        cur: Element | None = self if includeSelf else self.parent
        if tag is None:
            while cur is not None:
                yield cur
                cur = cur.parent
        else:
            while cur is not None:
                if cur._tag == tag:
                    yield cur
                cur = cur.parent

    def nextSiblingElement(self) -> Element | None:
        return self._nextEl

    def iterSiblings(self, *, preceding: bool = False) -> t.Iterator[Element]:
        if preceding:
            cur = self._prevEl
            while cur is not None:
                yield cur
                cur = cur._prevEl
        else:
            cur = self._nextEl
            while cur is not None:
                yield cur
                cur = cur._nextEl

    def textContent(self, *, exact: bool = False) -> str:
        """
        Return the descendant text content of this element.
        If `exact` is False (default), elements with `bsDeco=True` (`bs-deco`) are skipped.
        """
        children = self.children
        if not children:
            return ""
        if len(children) == 1:
            c0 = children[0]
            if isinstance(c0, str):
                return c0
            if not exact and c0.bsDeco:
                return ""
            c0Children = c0.children
            if not c0Children:
                return ""
            if len(c0Children) == 1 and isinstance(c0Children[0], str):
                return c0Children[0]
        parts: list[str] = []
        stack: list[Element | str] = list(reversed(children))
        if exact:
            while stack:
                item = stack.pop()
                if isinstance(item, Element):
                    if item.children:
                        stack.extend(reversed(item.children))
                else:
                    parts.append(item)
        else:
            while stack:
                item = stack.pop()
                if isinstance(item, Element):
                    if not item.bsDeco and item.children:
                        stack.extend(reversed(item.children))
                else:
                    parts.append(item)
        if not parts:
            return ""
        if len(parts) == 1:
            return parts[0]
        return "".join(parts)

    def fixSurroundingTypography(self) -> Element:
        parent = self.parent
        if parent is None:
            return self
        children = parent.children
        idx = children.index(self)
        if idx + 1 < len(children):
            nxt = children[idx + 1]
            if isinstance(nxt, str) and nxt.startswith("'"):
                children[idx + 1] = "’" + nxt[1:]
        return self

    def dispose(self) -> None:
        """
        Break all parent/sibling/index reference cycles across this subtree so CPython's
        refcounting reclaims the DOM immediately without cyclic GC pauses.
        """
        idx = self.index
        if idx is not None and idx.root is self:
            # Fast path: DocumentIndex.byTag already holds every Element in flat buckets.
            for bucket in idx.byTag.values():
                for node in bucket:
                    if node.children:
                        node.children.clear()
                    node.parent = None
                    node._firstChildEl = None
                    node._lastChildEl = None
                    node._prevEl = None
                    node._nextEl = None
                    node.index = None
            idx.dispose()
            if self.children:
                self.children.clear()
            self.parent = None
            self._firstChildEl = None
            self._lastChildEl = None
            self._prevEl = None
            self._nextEl = None
            self.index = None
            return

        if self.parent is not None:
            # Unlink from enclosing parent (and detach this subtree from any enclosing DocumentIndex
            # without destroying the parent document's index).
            self.remove()
        stack = [self]
        pop = stack.pop
        append = stack.append
        while stack:
            node = pop()
            child = node._firstChildEl
            while child is not None:
                append(child)
                nxt = child._nextEl
                child._prevEl = None
                child._nextEl = None
                child = nxt
            if node.children:
                node.children.clear()
            node.parent = None
            node._firstChildEl = None
            node._lastChildEl = None
            node.index = None
        self._prevEl = None
        self._nextEl = None

    def __repr__(self) -> str:
        return f"<Element {self._tag}>"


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

    root: Element | None
    byTag: defaultdict[str, dict[Element, None]]
    byClass: defaultdict[str, dict[Element, None]]
    # Elements with a class containing "lang-" or "language-" (matches `[class*=lang-], [class*=language-]`).
    langClassEls: dict[Element, None]
    # Plain dict (not defaultdict) deleting empty buckets so keys accurately reflect all live IDs.
    byId: dict[str, dict[Element, None]]
    dupeIds: set[str]
    byAttr: defaultdict[str, dict[Element, None]]
    byBs: defaultdict[str, dict[Element, None]]
    building: bool
    dirtyTags: set[str]
    dirtyClasses: set[str]
    dirtyAttrs: set[str]
    dirtyBs: set[str]
    dirtyIds: set[str]
    dirtyLangClass: bool

    def __init__(self, root: Element, *, building: bool = False) -> None:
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

    def registerAttrsDuringBuild(self, el: Element) -> None:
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

    def registerDuringBuild(self, el: Element) -> None:
        """Register a freshly created element in strict pre-order during `buildDocument`."""
        el.index = self
        self.byTag[el._tag][el] = None
        if el.classes or el.attrs or el.rareBs:
            self.registerAttrsDuringBuild(el)

    def attachSubtree(self, root: Element) -> None:
        """Attach `root` and all its descendants to this index."""
        byTag = self.byTag
        dirtyTags = self.dirtyTags
        indexedAttrs = INDEXED_ATTRS
        indexedBs = INDEXED_BS_ATTRS

        node = root
        stack: list[Element] | None = None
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

    def detachSubtree(self, root: Element) -> None:
        """Detach `root` and all its descendants from this index (preserving order of remaining entries)."""
        byTag = self.byTag
        indexedAttrs = INDEXED_ATTRS
        indexedBs = INDEXED_BS_ATTRS

        node = root
        stack: list[Element] | None = None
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

    def onTagChange(self, el: Element, oldTag: str, newTag: str) -> None:
        self.byTag[oldTag].pop(el, None)
        tb = self.byTag[newTag]
        tb[el] = None
        if len(tb) > 1 and not self.building:
            self.dirtyTags.add(newTag)

    def onClassAdded(self, el: Element, cls: str) -> None:
        cb = self.byClass[cls]
        cb[el] = None
        if len(cb) > 1 and not self.building:
            self.dirtyClasses.add(cls)
        if "lang" in cls and ("lang-" in cls or "language-" in cls) and el not in self.langClassEls:
            self.langClassEls[el] = None
            if len(self.langClassEls) > 1 and not self.building:
                self.dirtyLangClass = True

    def onClassRemoved(self, el: Element, cls: str) -> None:
        self.byClass[cls].pop(el, None)
        if "lang" in cls and ("lang-" in cls or "language-" in cls):
            if not (el.classes and any("lang" in c and ("lang-" in c or "language-" in c) for c in el.classes)):
                self.langClassEls.pop(el, None)

    def onIdChange(self, el: Element, oldId: str | None, newId: str | None) -> None:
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

    def onAttrAdded(self, el: Element, name: str) -> None:
        ab = self.byAttr[name]
        ab[el] = None
        if len(ab) > 1 and not self.building:
            self.dirtyAttrs.add(name)

    def onAttrRemoved(self, el: Element, name: str) -> None:
        self.byAttr[name].pop(el, None)

    def onBsAdded(self, el: Element, name: str) -> None:
        bb = self.byBs[name]
        bb[el] = None
        if len(bb) > 1 and not self.building:
            self.dirtyBs.add(name)

    def onBsRemoved(self, el: Element, name: str) -> None:
        self.byBs[name].pop(el, None)

    def sortInDocumentOrder(self, els: t.Iterable[Element]) -> list[Element]:
        res = list(els)
        if len(res) <= 1:
            return res
        res.sort(key=_orderKey)
        return res

    def _orderedBucket(
        self,
        buckets: dict[str, dict[Element, None]],
        dirtySet: set[str],
        key: str,
    ) -> list[Element]:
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

    def byTagOrdered(self, tag: str) -> list[Element]:
        return self._orderedBucket(self.byTag, self.dirtyTags, tag)

    def byTagsOrdered(self, *tags: str) -> list[Element]:
        if len(tags) == 1:
            return self.byTagOrdered(tags[0])
        nonEmpty: list[str] = [tag for tag in tags if self.byTag.get(tag)]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byTagOrdered(nonEmpty[0])
        res: list[Element] = []
        for tag in nonEmpty:
            res.extend(self.byTag[tag])
        if len(res) <= 1:
            return res
        res.sort(key=_orderKey)
        return res

    def byClassOrdered(self, cls: str) -> list[Element]:
        return self._orderedBucket(self.byClass, self.dirtyClasses, cls)

    def byClassesOrdered(self, *classes: str) -> list[Element]:
        if len(classes) == 1:
            return self.byClassOrdered(classes[0])
        nonEmpty = [c for c in classes if self.byClass.get(c)]
        if not nonEmpty:
            return []
        if len(nonEmpty) == 1:
            return self.byClassOrdered(nonEmpty[0])
        seen: dict[Element, None] = {}
        for c in nonEmpty:
            seen.update(self.byClass[c])
        if len(seen) <= 1:
            return list(seen)
        return sorted(seen, key=_orderKey)

    def byAttrOrdered(self, attr: str) -> list[Element]:
        if attr == "id":
            return self.allWithIdOrdered()
        return self._orderedBucket(self.byAttr, self.dirtyAttrs, attr)

    def byBsOrdered(self, bsAttr: str) -> list[Element]:
        return self._orderedBucket(self.byBs, self.dirtyBs, bsAttr)

    def byLangClassOrdered(self) -> list[Element]:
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

    def byIdOrdered(self, idVal: str) -> list[Element]:
        return self._orderedBucket(self.byId, self.dirtyIds, idVal)

    def allWithIdOrdered(self) -> list[Element]:
        if not self.byId:
            return []
        res: list[Element] = []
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

    def idMap(self) -> dict[str, Element]:
        """Return `{id: last_element_with_id}` matching `{el.get('id'): el for el in findAll('[id]', doc)}`."""
        if not self.dupeIds:
            return {k: next(iter(v)) for k, v in self.byId.items()}
        res: dict[str, Element] = {}
        for k, v in self.byId.items():
            if len(v) == 1:
                res[k] = next(iter(v))
            else:
                ordered = self.byIdOrdered(k)
                res[k] = ordered[-1]
        return res
