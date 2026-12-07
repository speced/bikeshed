# pylint: disable=protected-access
from __future__ import annotations

import dataclasses
import itertools
import unittest

from bikeshed import h
from bikeshed.h.dom import _allAttrItems
from bikeshed.h.parser.nodes import StartTag, buildElementFromRawAttrs
from bikeshed.h.parser.treebuilder import _elementFromNode
from bikeshed.h.tree import (
    INDEXED_ATTRS,
    INDEXED_BS_ATTRS,
    PROMOTED_BS_ATTRS,
    DocumentIndex,
    Element,
    _orderKey,
)

# Boolean promoted bs-* attributes store a bool slot and report "" when present.
BOOL_PROMOTED_BS_ATTRS: frozenset[str] = frozenset(
    {
        "bs-deco",
        "bs-ignore",
        "bs-nohighlight",
        "bs-silently-dedup",
    },
)


@dataclasses.dataclass
class _DummySpec:
    document: Element
    informativeClassSet: frozenset[str] = frozenset({"note", "example", "non-normative", "informative"})


def makeIndexedDoc() -> tuple[Element, Element, Element, DocumentIndex]:
    """Create a minimal indexed `<html><head></head><body></body></html>` tree."""
    root = Element("html")
    idx = DocumentIndex(root, building=False)
    head = Element("head")
    body = Element("body")
    root.appendChild(head, body)
    return root, head, body, idx


def assertTreeInvariants(tc: unittest.TestCase, root: Element, idx: DocumentIndex | None = None) -> None:
    """Assert all DOM structural, text-normalization, sibling-link, order-key, and DocumentIndex invariants."""
    allEls: list[Element] = []

    def walk(node: Element, expectedParent: Element | None) -> None:
        tc.assertIs(node.parent, expectedParent)
        tc.assertIs(node.index, idx)
        allEls.append(node)

        # Text normalization: no empty strings, no adjacent strings.
        prevWasStr = False
        elChildren: list[Element] = []
        for child in node.children:
            if isinstance(child, str):
                tc.assertNotEqual(child, "", f"Empty string child found in {node}")
                tc.assertFalse(prevWasStr, f"Adjacent string children found in {node}: {node.children!r}")
                prevWasStr = True
            else:
                prevWasStr = False
                elChildren.append(child)

        # Doubly-linked element sibling pointers match children list.
        if not elChildren:
            tc.assertIsNone(node._firstChildEl)
            tc.assertIsNone(node._lastChildEl)
        else:
            tc.assertIs(node._firstChildEl, elChildren[0])
            tc.assertIs(node._lastChildEl, elChildren[-1])
            forward: list[Element] = []
            cur = node._firstChildEl
            while cur is not None:
                forward.append(cur)
                cur = cur._nextEl
            tc.assertEqual(forward, elChildren)

            backward: list[Element] = []
            cur = node._lastChildEl
            while cur is not None:
                backward.append(cur)
                cur = cur._prevEl
            backward.reverse()
            tc.assertEqual(backward, elChildren)

            # Strictly increasing `_sibOrder` floats across siblings.
            for a, b in itertools.pairwise(elChildren):
                tc.assertLess(a._sibOrder, b._sibOrder, f"Non-increasing _sibOrder between {a} and {b}")

        for childEl in elChildren:
            walk(childEl, node)

    walk(root, None)

    # `_orderKey` must produce exact pre-order DFS order across the entire tree.
    keys = [_orderKey(el) for el in allEls]
    tc.assertEqual(keys, sorted(keys))
    tc.assertEqual(len(set(keys)), len(allEls), "Duplicate _orderKey values detected")

    if idx is None:
        return

    allSet = set(allEls)

    # Verify byTag
    expectedByTag: dict[str, list[Element]] = {}
    for el in allEls:
        expectedByTag.setdefault(el.tag, []).append(el)
    for tag, bucket in idx.byTag.items():
        tc.assertEqual(set(bucket), set(expectedByTag.get(tag, [])))
        tc.assertEqual(idx.byTagOrdered(tag), expectedByTag.get(tag, []))
    for tag, els in expectedByTag.items():
        tc.assertEqual(idx.byTagOrdered(tag), els)

    # Verify byClass & langClassEls
    expectedByClass: dict[str, list[Element]] = {}
    expectedLangEls: list[Element] = []
    for el in allEls:
        if el.classes:
            hasLang = False
            for cls in el.classes:
                expectedByClass.setdefault(cls, []).append(el)
                if "lang-" in cls or "language-" in cls:
                    hasLang = True
            if hasLang:
                expectedLangEls.append(el)
    for cls, bucket in idx.byClass.items():
        tc.assertEqual(set(bucket), set(expectedByClass.get(cls, [])))
        tc.assertEqual(idx.byClassOrdered(cls), expectedByClass.get(cls, []))
    tc.assertEqual(set(idx.langClassEls), set(expectedLangEls))
    tc.assertEqual(idx.byLangClassOrdered(), expectedLangEls)

    # Verify byId & dupeIds
    expectedById: dict[str, list[Element]] = {}
    for el in allEls:
        if el.attrs is not None and "id" in el.attrs:
            expectedById.setdefault(el.attrs["id"], []).append(el)
    tc.assertEqual(set(idx.byId.keys()), set(expectedById.keys()))
    expectedDupes = {k for k, v in expectedById.items() if len(v) > 1}
    tc.assertEqual(idx.dupeIds, expectedDupes)
    for idVal, els in expectedById.items():
        tc.assertEqual(idx.byIdOrdered(idVal), els)

    # Verify byAttr
    expectedByAttr: dict[str, list[Element]] = {}
    for el in allEls:
        if el.attrs:
            for k in el.attrs:
                if k in INDEXED_ATTRS:
                    expectedByAttr.setdefault(k, []).append(el)
    for attr, bucket in idx.byAttr.items():
        tc.assertEqual(set(bucket), set(expectedByAttr.get(attr, [])))
        tc.assertEqual(idx.byAttrOrdered(attr), expectedByAttr.get(attr, []))

    # Verify byBs
    expectedByBs: dict[str, list[Element]] = {}
    for el in allEls:
        if el.rareBs:
            for k in el.rareBs:
                if k in INDEXED_BS_ATTRS:
                    expectedByBs.setdefault(k, []).append(el)
    for bsAttr, bucket in idx.byBs.items():
        tc.assertEqual(set(bucket), set(expectedByBs.get(bsAttr, [])))
        tc.assertEqual(idx.byBsOrdered(bsAttr), expectedByBs.get(bsAttr, []))

    # No stale elements anywhere.
    for bucket in idx.byTag.values():
        tc.assertTrue(set(bucket).issubset(allSet))


class TestPromotedBsAttrsConsistency(unittest.TestCase):
    """Guardrail ensuring every `PROMOTED_BS_ATTRS` entry stays in sync across all dispatch sites."""

    def test_promoted_bs_attrs_disjoint_from_indexed_bs(self) -> None:
        self.assertTrue(PROMOTED_BS_ATTRS.isdisjoint(INDEXED_BS_ATTRS))
        self.assertTrue(BOOL_PROMOTED_BS_ATTRS.issubset(PROMOTED_BS_ATTRS))

    def test_round_trip_all_dispatch_sites(self) -> None:
        for attr in sorted(PROMOTED_BS_ATTRS):
            isBool = attr in BOOL_PROMOTED_BS_ATTRS
            rawVal = "" if isBool else f"val-{attr}"
            expectedVal = "" if isBool else rawVal

            with self.subTest(attr=attr):
                # 1. __init__
                el = Element("span", {attr: rawVal})
                self.assertIsNone(el.attrs)
                self.assertIsNone(el.rareBs)
                self.assertTrue(el.hasAttr(attr))
                self.assertTrue(el.hasAttrs())
                self.assertEqual(el.get(attr), expectedVal)
                self.assertIn((attr, expectedVal), _allAttrItems(el, includeBs=True))
                self.assertEqual(_allAttrItems(el, includeBs=False), [])

                # 2. set / get / hasAttr / removeAttr on fresh Element
                el2 = Element("span")
                self.assertFalse(el2.hasAttr(attr))
                self.assertFalse(el2.hasAttrs())
                self.assertIsNone(el2.get(attr))
                self.assertEqual(el2.get(attr, "fallback"), "fallback")

                el2.set(attr, rawVal)
                self.assertIsNone(el2.attrs)
                self.assertIsNone(el2.rareBs)
                self.assertTrue(el2.hasAttr(attr))
                self.assertTrue(el2.hasAttrs())
                self.assertEqual(el2.get(attr), expectedVal)
                self.assertIn((attr, expectedVal), _allAttrItems(el2, includeBs=True))

                # 3. transferAttributes
                target = Element("div")
                el2.transferAttributes(target)
                self.assertTrue(target.hasAttr(attr))
                self.assertEqual(target.get(attr), expectedVal)
                self.assertIsNone(target.rareBs)

                # 4. clone (deep & shallow, stripLineNumbers=False and True)
                cloned = el2.clone(deep=True, stripLineNumbers=False)
                self.assertTrue(cloned.hasAttr(attr))
                self.assertEqual(cloned.get(attr), expectedVal)

                stripped = el2.clone(deep=True, stripLineNumbers=True)
                if attr == "bs-line-number":
                    self.assertFalse(stripped.hasAttr(attr))
                    self.assertIsNone(stripped.get(attr))
                else:
                    self.assertTrue(stripped.hasAttr(attr))
                    self.assertEqual(stripped.get(attr), expectedVal)

                # 5. removeAttr clears the slot completely
                el2.removeAttr(attr)
                self.assertFalse(el2.hasAttr(attr))
                self.assertFalse(el2.hasAttrs())
                self.assertIsNone(el2.get(attr))
                self.assertEqual(_allAttrItems(el2, includeBs=True), [])

                # 6. buildElementFromRawAttrs + treebuilder._elementFromNode
                node = StartTag.fromElement(buildElementFromRawAttrs("span", {attr: rawVal}))
                built = _elementFromNode(node)
                self.assertIsNone(built.attrs)
                self.assertIsNone(built.rareBs)
                self.assertTrue(built.hasAttr(attr))
                self.assertEqual(built.get(attr), expectedVal)
                self.assertIn((attr, expectedVal), _allAttrItems(built, includeBs=True))


class TestElementAttributesAndClasses(unittest.TestCase):
    def test_attr_partitioning_and_none_skipped(self) -> None:
        el = Element(
            "div",
            {
                "id": "main",
                "class": "alpha  beta\tgamma",
                "data-lt": "foo",
                "bs-lt": "bar",
                "bs-custom": "baz",
                "ignored": None,
            },
        )
        self.assertEqual(el.attrs, {"id": "main", "data-lt": "foo"})
        self.assertEqual(el.classes, {"alpha", "beta", "gamma"})
        self.assertEqual(el.bsLt, "bar")
        self.assertEqual(el.rareBs, {"bs-custom": "baz"})
        self.assertFalse(el.hasAttr("ignored"))
        self.assertEqual(el.get("class"), "alpha beta gamma")
        self.assertEqual(el.get("bs-custom"), "baz")
        self.assertEqual(el.get("missing", "dflt"), "dflt")
        self.assertEqual(el.get("", "empty"), "empty")
        self.assertFalse(el.hasAttr(""))

    def test_class_empty_vs_absent_and_mutations(self) -> None:
        el = Element("p")
        self.assertFalse(el.hasAttr("class"))
        self.assertIsNone(el.get("class"))

        el.set("class", "")
        self.assertTrue(el.hasAttr("class"))
        self.assertEqual(el.get("class"), "")
        self.assertEqual(el.classes, set())

        el.addClass("b a")
        self.assertEqual(el.get("class"), "a b")
        self.assertTrue(el.hasClass("a"))
        self.assertTrue(el.hasClass("b"))

        # Whitespace-only / empty addClass is a no-op
        el.addClass("")
        el.addClass("   \t ")
        self.assertEqual(el.classes, {"a", "b"})

        # Removing last class sets classes to None
        el.removeClass("a").removeClass("nonexistent").removeClass("b")
        self.assertIsNone(el.classes)
        self.assertFalse(el.hasAttr("class"))

    def test_rename_and_remove_attrs(self) -> None:
        el = Element("a", {"data-old": "v1", "bs-rare": "v2", "class": "c1 c2"})
        el.renameAttr("data-old", "data-new")
        self.assertFalse(el.hasAttr("data-old"))
        self.assertEqual(el.get("data-new"), "v1")
        # Same-name rename is a no-op
        el.renameAttr("data-new", "data-new")
        self.assertEqual(el.get("data-new"), "v1")
        # Missing source attr does nothing
        el.renameAttr("nope", "other")
        self.assertFalse(el.hasAttr("other"))

        el.removeAttr("data-new", "bs-rare", "class", "missing")
        self.assertFalse(el.hasAttrs())
        self.assertIsNone(el.attrs)
        self.assertIsNone(el.rareBs)
        self.assertIsNone(el.classes)

    def test_treeAttr_and_closestAttr(self) -> None:
        grandparent = Element("section", {"data-dfn-for": "Foo", "bs-rare-a": "gp", "bs-line-number": "10"})
        parent = Element("div", {"bs-rare-b": "p"})
        child = Element("span", {"data-x": "c"})
        grandparent.appendChild(parent)
        parent.appendChild(child)

        self.assertEqual(child.treeAttr("data-dfn-for"), "Foo")
        self.assertEqual(child.treeAttr("bs-rare-a"), "gp")
        self.assertEqual(child.treeAttr("bs-line-number"), "10")
        self.assertIsNone(child.treeAttr("missing"))
        self.assertIsNone(child.treeAttr("bs-missing-rare"))

        self.assertEqual(child.closestAttr("bs-rare-a", "bs-rare-b"), ("bs-rare-b", "p"))
        self.assertEqual(child.closestAttr("data-dfn-for", "bs-rare-b"), ("bs-rare-b", "p"))
        self.assertEqual(child.closestAttr("bs-missing-1", "bs-missing-2"), (None, None))
        self.assertEqual(child.closestAttr("missing-1", "missing-2"), (None, None))

    def test_transferAttributes_merge_vs_replace_class_with_index(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        src = Element("div", {"id": "new-id", "class": "beta lang-js", "data-lt": "x", "bs-heading": "y", "bs-lt": "z"})
        dst = Element("div", {"id": "old-id", "class": "alpha"})
        body.appendChild(dst)

        src.transferAttributes(dst, mergeClass=True)
        self.assertEqual(dst.classes, {"alpha", "beta", "lang-js"})
        self.assertEqual(dst.get("id"), "new-id")
        self.assertEqual(dst.get("data-lt"), "x")
        self.assertEqual(dst.get("bs-heading"), "y")
        self.assertEqual(dst.get("bs-lt"), "z")
        assertTreeInvariants(self, root, idx)

        src2 = Element("div", {"class": "gamma"})
        src2.transferAttributes(dst, mergeClass=False)
        self.assertEqual(dst.classes, {"gamma"})
        assertTreeInvariants(self, root, idx)


class TestElementMutationsAndInvariants(unittest.TestCase):
    def test_text_coalescing_across_all_mutations(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        p = Element("p")
        body.appendChild(p)

        p.appendText("")
        self.assertEqual(p.children, [])
        p.appendText("hello")
        p.appendText(" ")
        p.appendText("world")
        self.assertEqual(p.children, ["hello world"])

        span = Element("span")
        span.appendText("mid")
        p.appendChild(span, "!", "", "?")
        self.assertEqual(p.children, ["hello world", span, "!?"])

        # Removing the middle element must coalesce surrounding strings!
        span.remove()
        self.assertEqual(p.children, ["hello world!?"])
        assertTreeInvariants(self, root, idx)

        # prependChild coalescing with leading text
        p.prependChild("", "start: ", "more: ")
        self.assertEqual(p.children, ["start: more: hello world!?"])

        # insertBefore / insertAfter / insertAfterText boundary coalescing
        em = Element("em")
        p.appendChild(em, " tail")
        em.insertBefore(" before1", "", " before2 ")
        self.assertEqual(p.children, ["start: more: hello world!? before1 before2 ", em, " tail"])
        em.insertAfter(" after1", " after2")
        self.assertEqual(p.children, ["start: more: hello world!? before1 before2 ", em, " after1 after2 tail"])

        strong = Element("strong")
        em.insertAfterText(strong)
        self.assertEqual(p.children, ["start: more: hello world!? before1 before2 ", em, " after1 after2 tail", strong])
        assertTreeInvariants(self, root, idx)

    def test_appendChild_empty_guard_and_reparenting(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        a = Element("div", {"id": "a"})
        b = Element("div", {"id": "b"})
        child = Element("span", {"id": "c", "class": "cls"})
        body.appendChild(a, b)
        a.appendChild(child)
        assertTreeInvariants(self, root, idx)

        with self.assertRaises(Exception):
            a.appendChild()
        self.assertIsNone(a.appendChild(allowEmpty=True))

        # Moving child from a -> b detaches from a and preserves index consistency.
        b.appendChild(child)
        self.assertEqual(a.children, [])
        self.assertEqual(b.children, [child])
        self.assertIs(child.parent, b)
        assertTreeInvariants(self, root, idx)

    def test_replaceWith_edge_cases(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        a = Element("a", {"id": "a"})
        b = Element("b", {"id": "b"})
        c = Element("c", {"id": "c"})
        body.appendChild("t0 ", a, " t1 ", b, " t2 ", c, " t3")
        assertTreeInvariants(self, root, idx)

        # Replace with self is a no-op
        self.assertIs(b.replaceWith(b), b)
        assertTreeInvariants(self, root, idx)

        # Replace b with (new1, b, new2) - self included among multiple replacements!
        new1 = Element("em", {"id": "e1"})
        new2 = Element("em", {"id": "e2"})
        b.replaceWith("x", new1, b, new2, "y")
        self.assertEqual(body.children, ["t0 ", a, " t1 x", new1, b, new2, "y t2 ", c, " t3"])
        assertTreeInvariants(self, root, idx)

        # Replace b with its immediate next sibling (new2) - exercises pointer adjustment!
        b.replaceWith(new2)
        self.assertIsNone(b.parent)
        self.assertIsNone(b.index)
        self.assertEqual(body.children, ["t0 ", a, " t1 x", new1, new2, "y t2 ", c, " t3"])
        assertTreeInvariants(self, root, idx)

        # Replace with empty strings only -> removes element and coalesces adjacent text
        a.replaceWith("", "")
        self.assertEqual(body.children, ["t0  t1 x", new1, new2, "y t2 ", c, " t3"])
        assertTreeInvariants(self, root, idx)

        # Replace with no args -> removes element
        c.replaceWith()
        self.assertEqual(body.children, ["t0  t1 x", new1, new2, "y t2  t3"])
        assertTreeInvariants(self, root, idx)

    def test_replaceWithContents_wrapContents_clearChildren(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        box = Element("div", {"id": "box"})
        inner1 = Element("span", {"id": "s1"})
        inner2 = Element("span", {"id": "s2"})
        box.appendChild("before", inner1, "mid", inner2, "after")
        body.appendChild("lead-", box, "-trail")
        assertTreeInvariants(self, root, idx)

        wrapper = Element("section", {"id": "wrap"})
        box.wrapContents(wrapper)
        self.assertEqual(box.children, [wrapper])
        self.assertEqual(wrapper.children, ["before", inner1, "mid", inner2, "after"])
        assertTreeInvariants(self, root, idx)

        wrapper.replaceWithContents()
        self.assertIsNone(wrapper.parent)
        self.assertIsNone(wrapper.index)
        self.assertEqual(box.children, ["before", inner1, "mid", inner2, "after"])
        assertTreeInvariants(self, root, idx)

        box.replaceWithContents()
        self.assertEqual(body.children, ["lead-before", inner1, "mid", inner2, "after-trail"])
        assertTreeInvariants(self, root, idx)

        old = body.clearChildren()
        self.assertEqual(old, ["lead-before", inner1, "mid", inner2, "after-trail"])
        self.assertIsNone(inner1.parent)
        self.assertIsNone(inner1.index)
        assertTreeInvariants(self, root, idx)

    def test_sibOrder_precision_exhaustion_triggers_renumbering(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        first = Element("li", {"id": "first"})
        last = Element("li", {"id": "last"})
        body.appendChild(first, last)

        # Repeatedly insert immediately before `last`; float midpoint halving exhausts
        # IEEE-754 53-bit mantissa precision after ~53 steps and triggers `_renumberChildOrders`.
        inserted: list[Element] = []
        for i in range(80):
            node = Element("li", {"id": f"n{i}"})
            last.insertBefore(node)
            inserted.append(node)

        expected = [first, *inserted, last]
        self.assertEqual(body.elementChildren(), expected)
        self.assertEqual(idx.byTagOrdered("li"), expected)
        assertTreeInvariants(self, root, idx)

    def test_deep_nesting_orderKey_beyond_unrolled_depth(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        # Nest 12 levels deep (beyond the 6-hop unrolled fast path in `_orderKey`).
        cur = body
        chain: list[Element] = []
        for i in range(12):
            nxt = Element("div", {"id": f"d{i}"})
            cur.appendChild(nxt)
            chain.append(nxt)
            cur = nxt
        # Add a sibling at the deepest level and one at level 3 to test ordering across depths.
        deepLeafA = Element("span", {"id": "deep-a"})
        deepLeafB = Element("span", {"id": "deep-b"})
        cur.appendChild(deepLeafB)
        deepLeafB.insertBefore(deepLeafA)
        shallowSibling = Element("span", {"id": "shallow-after"})
        chain[2].insertAfter(shallowSibling)

        self.assertEqual(idx.byTagOrdered("span"), [deepLeafA, deepLeafB, shallowSibling])
        assertTreeInvariants(self, root, idx)

    def test_clone_deep_and_shallow_detached_independence(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        orig = Element(
            "div",
            {"id": "orig", "class": "a b", "bs-line-number": "42", "bs-lt": "term", "bs-custom": "v"},
        )
        child = Element("span", {"class": "inner", "bs-line-number": "43"})
        child.appendText("hello")
        orig.appendChild("pre ", child, " post")
        body.appendChild(orig)

        shallow = orig.clone(deep=False)
        self.assertIsNone(shallow.parent)
        self.assertIsNone(shallow.index)
        self.assertEqual(shallow.children, [])
        self.assertEqual(shallow.get("id"), "orig")
        self.assertEqual(shallow.classes, {"a", "b"})
        self.assertEqual(shallow.lineNumber, "42")

        deep = orig.clone(deep=True)
        self.assertIsNone(deep.parent)
        self.assertIsNone(deep.index)
        self.assertEqual(deep.textContent(), "pre hello post")
        self.assertEqual(deep.lineNumber, "42")
        clonedChild = deep.firstChildElement()
        assert clonedChild is not None
        self.assertIsNot(clonedChild, child)
        self.assertIs(clonedChild.parent, deep)
        self.assertEqual(clonedChild.lineNumber, "43")

        # copy() strips line numbers recursively
        copied = orig.copy()
        self.assertIsNone(copied.lineNumber)
        copiedChild = copied.firstChildElement()
        assert copiedChild is not None
        self.assertIsNone(copiedChild.lineNumber)

        # Mutating clone does not affect original or index
        deep.set("id", "mutated")
        deep.addClass("extra")
        deep.set("bs-custom", "changed")
        self.assertEqual(orig.get("id"), "orig")
        self.assertEqual(orig.classes, {"a", "b"})
        self.assertEqual(orig.get("bs-custom"), "v")
        assertTreeInvariants(self, root, idx)

    def test_textContent_and_bsDeco(self) -> None:
        el = Element("p")
        deco = Element("span", {"bs-deco": ""})
        deco.appendText("§1 ")
        code = Element("code")
        code.appendText("foo")
        el.appendChild(deco, code, " bar")

        self.assertEqual(el.textContent(), "foo bar")
        self.assertEqual(el.textContent(exact=True), "§1 foo bar")

        # Single-child fast path with bsDeco
        onlyDeco = Element("div")
        onlyDeco.appendChild(Element("span", {"bs-deco": ""}))
        onlyDeco.firstChildElement().appendText("hidden")  # type: ignore[union-attr]
        self.assertEqual(onlyDeco.textContent(), "")
        self.assertEqual(onlyDeco.textContent(exact=True), "hidden")

    def test_predicates_and_traversal_helpers(self) -> None:
        parent = Element("div", {"class": "outer"})
        self.assertTrue(parent.isEmpty())
        self.assertIsNone(parent.hasOnlyChild())

        parent.appendText("   \n\t ")
        self.assertTrue(parent.isEmpty())

        c1 = Element("span")
        parent.appendChild(c1)
        self.assertFalse(parent.isEmpty())
        self.assertIs(parent.hasOnlyChild(wsAllowed=True), c1)
        self.assertIsNone(parent.hasOnlyChild(wsAllowed=False))
        self.assertTrue(c1.isOnlyChild(wsAllowed=True))
        self.assertFalse(c1.isOnlyChild(wsAllowed=False))

        c2 = Element("em")
        parent.appendChild(c2)
        self.assertIsNone(parent.hasOnlyChild())
        self.assertFalse(c1.isOnlyChild())
        self.assertIs(c1.nextSiblingElement(), c2)
        self.assertEqual(list(c1.iterSiblings()), [c2])
        self.assertEqual(list(c2.iterSiblings(preceding=True)), [c1])
        self.assertTrue(c1.hasAncestorTag("div"))
        self.assertTrue(c1.hasAncestorClass("outer"))
        self.assertIs(c1.closestAncestorTag("section", "div"), parent)
        self.assertEqual(list(c1.iterAncestors(includeSelf=True)), [c1, parent])

        # removeTrailingWhitespaceSibling and fixSurroundingTypography
        p = Element("p")
        code = Element("code")
        p.appendChild(code, "   ", Element("b"))
        code.removeTrailingWhitespaceSibling()
        self.assertEqual([type(c) for c in p.children], [Element, Element])

        p2 = Element("p")
        var = Element("var")
        p2.appendChild(var, "'s value")
        var.fixSurroundingTypography()
        self.assertEqual(p2.children[1], "’s value")


class TestDocumentIndexAndLifecycle(unittest.TestCase):
    def test_live_index_updates_on_tag_id_class_attr_bs_changes(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        el1 = Element("span", {"id": "dup", "class": "foo lang-js", "data-lt": "a", "bs-heading": "1"})
        el2 = Element("div", {"id": "unique", "class": "bar"})
        body.appendChild(el2)
        el2.insertBefore(el1)

        # Tag rename updates byTag and marks new tag bucket dirty
        el1.tag = "div"
        self.assertEqual(idx.byTagOrdered("span"), [])
        self.assertEqual(idx.byTagOrdered("div"), [el1, el2])

        # Duplicate ID tracking & idMap returns last in document order
        el2.set("id", "dup")
        self.assertIn("dup", idx.dupeIds)
        self.assertEqual(idx.byIdOrdered("dup"), [el1, el2])
        self.assertIs(idx.idMap()["dup"], el2)

        # Insert a third duplicate *before* el1 and verify idMap still returns el2
        el0 = Element("p", {"id": "dup"})
        el1.insertBefore(el0)
        self.assertEqual(idx.byIdOrdered("dup"), [el0, el1, el2])
        self.assertIs(idx.idMap()["dup"], el2)

        # Remove duplicates until unique -> dupeIds cleared
        el2.removeAttr("id")
        self.assertIn("dup", idx.dupeIds)
        el0.remove()
        self.assertNotIn("dup", idx.dupeIds)
        self.assertIs(idx.idMap()["dup"], el1)

        # Multiple lang-* classes: removing one must keep element in langClassEls
        el1.addClass("language-python")
        el1.removeClass("lang-js")
        self.assertIn(el1, idx.langClassEls)
        el1.removeClass("language-python")
        self.assertNotIn(el1, idx.langClassEls)

        # Indexed attr & indexed bs-attr removal
        el1.removeAttr("data-lt", "bs-heading")
        self.assertEqual(idx.byAttrOrdered("data-lt"), [])
        self.assertEqual(idx.byBsOrdered("bs-heading"), [])

        assertTreeInvariants(self, root, idx)

    def test_isNormative_cache_invalidation(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        spec = _DummySpec(document=root)

        section = Element("section")
        inner = Element("div")
        leaf = Element("span")
        section.appendChild(inner)
        inner.appendChild(leaf)
        body.appendChild(section)

        # Initially normative (and cached across subtree)
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        self.assertIs(section._normative, True)
        self.assertIs(inner._normative, True)
        self.assertIs(leaf._normative, True)

        # Adding an informative class on ancestor invalidates descendant caches
        section.addClass("note")
        self.assertIsNone(section._normative)
        self.assertIsNone(leaf._normative)
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]

        # Explicit `.normative` overrides informative ancestor
        inner.addClass("normative")
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]

        # Removing `.normative` reverts to informative ancestor
        inner.removeClass("normative")
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]

        # Reparenting `leaf` directly into `body` clears `_normative` and restores True
        body.appendChild(leaf)
        self.assertIsNone(leaf._normative)
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        assertTreeInvariants(self, root, idx)

    def test_isNormative_detached_trees_never_stale(self) -> None:
        root, _, body, idx = makeIndexedDoc()
        spec = _DummySpec(document=root)

        noteDiv = Element("div", {"class": "note"})
        leaf = Element("span")
        noteDiv.appendChild(leaf)

        # Querying a detached subtree does not populate `_normative`
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        self.assertIsNone(noteDiv._normative)
        self.assertIsNone(leaf._normative)

        # Detaching from an informative detached parent reflects the new state immediately
        leaf.remove()
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        self.assertIsNone(leaf._normative)

        # Reparenting under a detached ancestor and mutating that ancestor's class stays accurate
        outer = Element("section")
        outer.appendChild(leaf)
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        outer.addClass("example")
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        leaf.addClass("normative")
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        leaf.removeClass("normative")
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]

        # Attaching the detached subtree starts caching again, and detaching clears it
        body.appendChild(outer)
        self.assertFalse(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        self.assertIs(outer._normative, False)
        self.assertIs(leaf._normative, False)
        outer.remove()
        self.assertIsNone(outer._normative)
        self.assertIsNone(leaf._normative)
        outer.removeClass("example")
        self.assertTrue(h.isNormative(spec, leaf))  # type: ignore[arg-type]
        assertTreeInvariants(self, root, idx)

    def test_dispose_breaks_cycles_and_is_idempotent(self) -> None:
        root, head, body, idx = makeIndexedDoc()
        child = Element("p", {"id": "p1", "class": "note"})
        child.appendText("text")
        body.appendChild(child)

        root.dispose()
        self.assertEqual(root.children, [])
        self.assertIsNone(root.index)
        self.assertIsNone(head.parent)
        self.assertIsNone(body.parent)
        self.assertIsNone(child.parent)
        self.assertIsNone(child.index)
        self.assertIsNone(idx.root)
        self.assertEqual(len(idx.byTag), 0)
        self.assertEqual(len(idx.byId), 0)
        self.assertEqual(len(idx.byClass), 0)

        # Second dispose is a safe no-op
        root.dispose()
        idx.dispose()


if __name__ == "__main__":
    unittest.main()
