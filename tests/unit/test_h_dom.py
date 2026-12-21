# pylint: disable=protected-access
from __future__ import annotations

import dataclasses
import io
import unittest

from bikeshed import h
from bikeshed import messages as m
from bikeshed.h.dom import (
    DuplicatedLinkText,
    E,
    _serializeTag,
    _SortableLineNumber,
    _sortableLineNumber,
    _validUrlUnit,
)
from bikeshed.h.index import DocumentIndex
from bikeshed.h.tree import Element
from tests.unit.dom_selectors import find, findAll


@dataclasses.dataclass
class _DummyMd:
    translateIDs: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class _DummySpec:
    document: Element
    head: Element
    body: Element
    md: _DummyMd = dataclasses.field(default_factory=_DummyMd)
    informativeClassSet: frozenset[str] = frozenset({"note", "example", "non-normative", "informative"})


def makeSpec(htmlStr: str, *, indexed: bool = True) -> _DummySpec:
    nodes = h.parseRawHTML(htmlStr, context="test")
    root = Element("html")
    idx = DocumentIndex(root, building=False) if indexed else None
    head = Element("head")
    body = Element("body")
    root.appendChild(head, body)
    body.appendChild(*nodes, allowEmpty=True)
    if idx is not None:
        assert root.index is idx
    return _DummySpec(document=root, head=head, body=body)


class TestCssSelectorEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.html = """
        <div id="top" class="container main" data-role="wrapper" data-tags="alpha beta gamma" lang="en-US">
            <h2 id="sec1" data-dfn-type="dfn">Heading</h2>
            <p class="intro lead" data-prefix="pre-val" data-suffix="val-suf" data-sub="mid-part-here">First</p>
            <p class="empty-p"></p>
            <ul id="list">
                <li class="item first" data-n="1"><a href="#a">one</a></li>
                <li class="item second" data-n="2"><span id="foo:bar" class="c:1">two</span></li>
                <li class="item third" data-n="3" bs-ignore=""><span>three</span></li>
            </ul>
            <section id="nested">
                <div class="inner"><span class="deep">nested-span</span></div>
            </section>
        </div>
        """
        self.indexedSpec = makeSpec(self.html, indexed=True)
        self.unindexedSpec = makeSpec(self.html, indexed=False)

    def assertSelectorMatches(self, selector: str, expectedTagsOrIds: list[str], *, byId: bool = False) -> None:
        """Verify indexed and unindexed `findAll` agree and match expected elements."""
        resIndexed = findAll(selector, self.indexedSpec)  # type: ignore[arg-type]
        resUnindexed = findAll(selector, self.unindexedSpec)  # type: ignore[arg-type]
        keyFn = (lambda el: el.get("id") or "") if byId else (lambda el: el.tag)
        gotIndexed = [keyFn(el) for el in resIndexed]
        gotUnindexed = [keyFn(el) for el in resUnindexed]
        self.assertEqual(gotIndexed, expectedTagsOrIds, f"Indexed mismatch for {selector!r}")
        self.assertEqual(gotUnindexed, expectedTagsOrIds, f"Unindexed mismatch for {selector!r}")

    def test_basic_selectors_and_combinators(self) -> None:
        self.assertSelectorMatches("li", ["li", "li", "li"])
        self.assertSelectorMatches("#top", ["top"], byId=True)
        self.assertSelectorMatches(".item.second", ["li"])
        self.assertSelectorMatches("div > ul > li", ["li", "li", "li"])
        self.assertSelectorMatches("div > li", [])
        self.assertSelectorMatches("#top span", ["span", "span", "span"])
        self.assertSelectorMatches("#nested > div > span.deep", ["span"])

    def test_attribute_operators(self) -> None:
        self.assertSelectorMatches("[data-role]", ["div"])
        self.assertSelectorMatches('[data-role="wrapper"]', ["div"])
        self.assertSelectorMatches("[data-role='wrapper']", ["div"])
        self.assertSelectorMatches("[data-role=wrapper]", ["div"])
        self.assertSelectorMatches("[data-tags~=beta]", ["div"])
        self.assertSelectorMatches("[data-tags~=bet]", [])
        self.assertSelectorMatches("[lang|=en]", ["div"])
        self.assertSelectorMatches("[lang|=en-US]", ["div"])
        self.assertSelectorMatches("[lang|=fr]", [])
        self.assertSelectorMatches("[data-prefix^=pre]", ["p"])
        self.assertSelectorMatches('[data-prefix^=""]', [])
        self.assertSelectorMatches("[data-suffix$=suf]", ["p"])
        self.assertSelectorMatches('[data-suffix$=""]', [])
        self.assertSelectorMatches("[data-sub*=part]", ["p"])
        self.assertSelectorMatches('[data-sub*=""]', [])
        self.assertSelectorMatches('[id="sec1"]', ["sec1"], byId=True)
        self.assertSelectorMatches('[class~="lead"]', ["p"])

    def test_pseudo_classes_and_negation(self) -> None:
        self.assertSelectorMatches("p:empty", ["p"])
        self.assertSelectorMatches("li:first-child", ["li"])
        self.assertSelectorMatches("li:nth-child(2)", ["li"])
        self.assertSelectorMatches("li:nth-child(0)", [])
        self.assertSelectorMatches("li:not(.second)", ["li", "li"])
        self.assertSelectorMatches("li:not([bs-ignore])", ["li", "li"])
        firstLi = find("li:nth-child(2)", self.indexedSpec)  # type: ignore[arg-type]
        assert firstLi is not None
        self.assertEqual(firstLi.get("data-n"), "2")

    def test_escaped_idents_and_namespace_prefix(self) -> None:
        self.assertSelectorMatches(r"#foo\:bar", ["foo:bar"], byId=True)
        self.assertSelectorMatches(r".c\:1", ["span"])
        self.assertSelectorMatches(r"html|h2", ["h2"])

    def test_selector_list_deduplicates_and_preserves_document_order(self) -> None:
        # Order of branches is reversed relative to document order, and `.first` overlaps `li`.
        res = findAll("span.deep, li.first, h2, li.first", self.indexedSpec)  # type: ignore[arg-type]
        self.assertEqual([el.tag for el in res], ["h2", "li", "span"])
        resUnindexed = findAll("span.deep, li.first, h2, li.first", self.unindexedSpec)  # type: ignore[arg-type]
        self.assertEqual([el.tag for el in resUnindexed], ["h2", "li", "span"])

    def test_subtree_context_bounds_ancestor_matching(self) -> None:
        # Querying inside `#nested` with `div span` should match `.inner > span.deep`
        # (because `.inner` is inside `#nested`), NOT `#top` which is outside `#nested`.
        nested = find("#nested", self.indexedSpec)  # type: ignore[arg-type]
        assert nested is not None
        self.assertEqual(len(findAll("div span", nested)), 1)
        self.assertEqual(findAll("#top span", nested), [])
        # `root` itself can match an ancestor part of a combinator
        self.assertEqual(len(findAll("#nested span", nested)), 1)

    def test_unsupported_selector_emits_error_and_returns_empty(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            self.assertEqual(findAll("div:hover", self.indexedSpec), [])  # type: ignore[arg-type]
            self.assertEqual(findAll("div + p", self.indexedSpec), [])  # type: ignore[arg-type]
            self.assertIsNone(find("div:unknown-pseudo", self.indexedSpec))  # type: ignore[arg-type]
        self.assertIn("Unsupported pseudo-class", buf.getvalue())
        self.assertIn("Unexpected character", buf.getvalue())


class TestIndexedQueriesAndBodyFastPath(unittest.TestCase):
    def test_indexed_and_unindexed_query_parity(self) -> None:
        bodyHtml = """
            <h2 id="h2" data-dfn-type="dfn">H</h2>
            <dfn id="d1">term1</dfn>
            <dfn id="d2" bs-ignore="">ignored</dfn>
            <pre class="lang-js">code1</pre>
            <code class="language-css">code2</code>
            <a href="#h2">href-link</a>
            <a>autolink</a>
            <a data-link-type="biblio">bib</a>
            <bs-link>bslink</bs-link>
            <div bs-boilerplate="foo" data-unindexed="1" bs-unindexed="2">x</div>
            """
        specIdx = makeSpec(bodyHtml, indexed=True)
        # Put extra elements in <head> to test _bodyFastPathExcluded!
        specIdx.head.appendChild(
            Element("link", {"id": "head-id"}),
            Element("a", {"id": "head-link"}),
            Element("code", {"id": "head-code"}),
        )
        specIdx.document.set("id", "root-id")

        specPlain = makeSpec(bodyHtml, indexed=False)
        specPlain.head.appendChild(
            Element("link", {"id": "head-id"}),
            Element("a", {"id": "head-link"}),
            Element("code", {"id": "head-code"}),
        )
        specPlain.document.set("id", "root-id")

        self.assertEqual(
            [e.get("id") for e in h.findDfns(specIdx)],  # type: ignore[arg-type]
            ["h2", "d1"],
        )
        self.assertEqual(
            [e.get("id") for e in h.findDfns(specPlain)],  # type: ignore[arg-type]
            ["h2", "d1"],
        )
        self.assertTrue(h.hasDfns(specIdx))  # type: ignore[arg-type]
        self.assertTrue(h.hasDfns(specPlain))  # type: ignore[arg-type]

        self.assertEqual(
            [e.tag for e in h.findByLangClass(specIdx)],  # type: ignore[arg-type]
            ["pre", "code"],
        )
        self.assertEqual(
            [e.tag for e in h.findByLangClass(specPlain)],  # type: ignore[arg-type]
            ["pre", "code"],
        )
        self.assertTrue(h.hasByBsValue(specIdx, "bs-boilerplate", "foo"))  # type: ignore[arg-type]
        self.assertFalse(h.hasByBsValue(specIdx, "bs-boilerplate", "bar"))  # type: ignore[arg-type]
        self.assertTrue(h.hasByBsValue(specPlain, "bs-boilerplate", "foo"))  # type: ignore[arg-type]

        # Unindexed attrs fall back to tree walk seamlessly
        self.assertEqual(len(h.findByAttr(specIdx, "data-unindexed")), 1)  # type: ignore[arg-type]
        self.assertEqual(len(h.findByBs(specIdx, "bs-unindexed")), 1)  # type: ignore[arg-type]

        # Body fast path excludes <head> and <html> elements!
        bodyIdsIdx = h.collectIds(specIdx.body)
        bodyIdsPlain = h.collectIds(specPlain.body)
        self.assertEqual(set(bodyIdsIdx.keys()), set(bodyIdsPlain.keys()))
        self.assertNotIn("head-id", bodyIdsIdx)
        self.assertNotIn("root-id", bodyIdsIdx)
        self.assertIn("h2", bodyIdsIdx)

        # Document-level collectIds includes root & head IDs
        docIds = h.collectIds(specIdx.document)
        self.assertIn("root-id", docIds)
        self.assertIn("head-id", docIds)

        # collectAutolinks excludes <head> links, href links, and biblio links
        autolinksIdx = h.collectAutolinks(specIdx.body)
        autolinksPlain = h.collectAutolinks(specPlain.body)
        self.assertEqual([e.tag for e in autolinksIdx], ["a", "bs-link"])
        self.assertEqual([e.tag for e in autolinksPlain], ["a", "bs-link"])

        # collectSyntaxHighlightables excludes <head> <code>
        hlIdx = h.collectSyntaxHighlightables(specIdx.body)
        hlPlain = h.collectSyntaxHighlightables(specPlain.body)
        self.assertEqual([e.tag for e in hlIdx], ["pre", "code"])
        self.assertEqual([e.tag for e in hlPlain], ["pre", "code"])

    def test_variadic_findByBs_findByAttr_findUnion_and_sortInDocumentOrder(self) -> None:
        bodyHtml = """
        <div id="d1" bs-include-if="A" data-fill-with="x">
            <span id="s1" class="note" bs-exclude-if="B" bs-unindexed="1">one</span>
            <if-wrapper id="w1" bs-include-if="A">two</if-wrapper>
        </div>
        <p id="p1" class="example" data-replace-with="y" data-unindexed="1">three</p>
        <li id="l1" bs-attribute-info="">four</li>
        """
        for indexed in (True, False):
            spec = makeSpec(bodyHtml, indexed=indexed)
            # Prepend a new matching node to dirty the index buckets and verify ordering
            early = Element("span", {"id": "early", "bs-exclude-if": "Z", "data-fill-with": "z"})
            spec.body.prependChild(early)

            # Variadic findByBs (ordered, unordered, single, empty, unindexed fallback)
            self.assertEqual(
                [e.get("id") for e in h.findByBs(spec, "bs-include-if", "bs-exclude-if")],  # type: ignore[arg-type]
                ["early", "d1", "s1", "w1"],
            )
            self.assertEqual(
                {e.get("id") for e in h.findByBs(spec, "bs-include-if", "bs-exclude-if", ordered=False)},  # type: ignore[arg-type]
                {"early", "d1", "s1", "w1"},
            )
            self.assertEqual(
                [e.get("id") for e in h.findByBs(spec, "bs-include-if", "bs-unindexed")],  # type: ignore[arg-type]
                ["d1", "s1", "w1"],
            )
            self.assertEqual(h.findByBs(spec), [])  # type: ignore[arg-type]

            # Variadic findByAttr (indexed + id + unindexed fallback + empty)
            self.assertEqual(
                [e.get("id") for e in h.findByAttr(spec, "data-fill-with", "data-replace-with")],  # type: ignore[arg-type]
                ["early", "d1", "p1"],
            )
            self.assertEqual(
                [e.get("id") for e in h.findByAttr(spec, "data-fill-with", "data-unindexed")],  # type: ignore[arg-type]
                ["early", "d1", "p1"],
            )
            self.assertEqual(
                [e.get("id") for e in h.findByAttr(spec, "id", "data-fill-with")],  # type: ignore[arg-type]
                ["early", "d1", "s1", "w1", "p1", "l1"],
            )
            self.assertEqual(h.findByAttr(spec), [])  # type: ignore[arg-type]

            # findUnion across tags, classes, attrs, and bsAttrs (deduplicated & ordered)
            unionIds = [
                e.get("id")
                for e in h.findUnion(
                    spec,  # type: ignore[arg-type]
                    tags=("if-wrapper", "li"),
                    classes=("example",),
                    attrs=("data-fill-with",),
                    bsAttrs=("bs-include-if", "bs-exclude-if"),
                )
            ]
            self.assertEqual(unionIds, ["early", "d1", "s1", "w1", "p1", "l1"])
            # Root Element uses the indexed path identically to Spec; subtree Element scopes to subtree
            self.assertEqual(
                [e.get("id") for e in h.findUnion(spec.document, tags=("if-wrapper",), bsAttrs=("bs-include-if",))],
                ["d1", "w1"],
            )
            d1 = spec.body.elementChildren()[1]
            self.assertEqual(
                [e.get("id") for e in h.findUnion(d1, tags=("if-wrapper",), bsAttrs=("bs-exclude-if",))],
                ["s1", "w1"],
            )
            self.assertEqual(h.findUnion(spec), [])  # type: ignore[arg-type]

            # sortInDocumentOrder works directly and with key= on both indexed and unindexed trees
            allEls = h.findByAttr(spec, "id", ordered=False)  # type: ignore[arg-type]
            revEls = list(reversed(allEls))
            self.assertEqual(
                [e.get("id") for e in h.sortInDocumentOrder(revEls)],
                ["early", "d1", "s1", "w1", "p1", "l1"],
            )
            wrapped = list(enumerate(revEls))
            self.assertEqual(
                [pair[1].get("id") for pair in h.sortInDocumentOrder(wrapped, key=lambda pair: pair[1])],
                ["early", "d1", "s1", "w1", "p1", "l1"],
            )
            self.assertEqual(h.sortInDocumentOrder([]), [])
            self.assertEqual(h.sortInDocumentOrder([early]), [early])


class TestOuterInnerHtmlAndEscaping(unittest.TestCase):
    def test_innerHTML_escapes_direct_and_nested_text(self) -> None:
        # Regression test for Review Item 3: direct text children must be HTML-escaped.
        el = Element("p")
        el.appendChild("a < b & c > d", E.code("x < y"))
        self.assertEqual(h.innerHTML(el), "a &lt; b &amp; c &gt; d<code>x &lt; y</code>")
        self.assertEqual(h.innerHTML(None), "")

    def test_outerHTML_and_bsAutolinkSyntax(self) -> None:
        link = Element(
            "a",
            {"href": "https://example.com/?a=1&b=2", "title": 'say "hi"', "bs-autolink-syntax": "[[FOO]]"},
        )
        link.appendText("FOO")
        self.assertEqual(h.outerHTML(link), "[[FOO]]")
        self.assertEqual(
            h.outerHTML(link, literal=True),
            '<a href="https://example.com/?a=1&amp;b=2" title=\'say "hi"\'>FOO</a>',
        )
        # Void element has no end tag; bs-* attrs are omitted
        br = Element("br", {"class": "b a", "bs-line-number": "5"})
        self.assertEqual(h.outerHTML(br), '<br class="a b">')
        # String and None inputs
        self.assertEqual(h.outerHTML("plain"), "plain")
        self.assertEqual(h.outerHTML(None), "")

        # Attribute containing both single and double quotes escapes double quotes
        el = Element("span", {"data-q": """a'b"c"""})
        self.assertEqual(h.outerHTML(el), '<span data-q="a\'b&quot;c"></span>')

    def test_serializeTag_and_printNodeTree(self) -> None:
        el = Element("div", {"id": "x", "data-long": "a" * 50, "bs-lt": "foo"})
        self.assertEqual(_serializeTag(el, includeBs=False), f'<div data-long="{"a" * 50}" id="x">')
        self.assertIn('bs-lt="foo"', _serializeTag(el, includeBs=True))
        self.assertIn("[...]", _serializeTag(el, shortenAttrs=True))
        tree = h.printNodeTree(el)
        self.assertIn("<div", tree)
        self.assertIn('bs-lt="foo"', tree)

    def test_validUrlUnit_and_escapeUrlFrag(self) -> None:
        # ASCII allowed & disallowed
        self.assertTrue(_validUrlUnit("a"))
        self.assertTrue(_validUrlUnit("~"))
        self.assertTrue(_validUrlUnit("!"))
        self.assertFalse(_validUrlUnit(" "))
        self.assertFalse(_validUrlUnit('"'))
        self.assertFalse(_validUrlUnit("#"))
        self.assertFalse(_validUrlUnit("<"))
        self.assertFalse(_validUrlUnit("\x7f"))

        # BMP noncharacters and surrogates
        self.assertFalse(_validUrlUnit("\ud800"))
        self.assertFalse(_validUrlUnit("\udfff"))
        self.assertFalse(_validUrlUnit("\ufdd0"))
        self.assertFalse(_validUrlUnit("\ufdef"))
        self.assertFalse(_validUrlUnit("\ufffe"))
        self.assertFalse(_validUrlUnit("\uffff"))

        # Regression test for Review Item 6 (`& 0xFFFF` vs `% 0xFFFF`):
        # Supplementary-plane noncharacters U+1FFFE..U+10FFFF must be rejected,
        # while U+1FFFD and U+20000 must be allowed!
        for plane in range(1, 17):
            base = plane << 16
            self.assertFalse(_validUrlUnit(chr(base | 0xFFFE)), f"U+{base | 0xFFFE:X} must be invalid")
            self.assertFalse(_validUrlUnit(chr(base | 0xFFFF)), f"U+{base | 0xFFFF:X} must be invalid")
            self.assertTrue(_validUrlUnit(chr(base | 0xFFFD)), f"U+{base | 0xFFFD:X} must be valid")
        self.assertTrue(_validUrlUnit(chr(0x1FFFD)))
        self.assertTrue(_validUrlUnit(chr(0x20000)))
        self.assertTrue(_validUrlUnit("é"))

        # escapeUrlFrag fast path and percent-encoding
        self.assertEqual(h.escapeUrlFrag("simple-frag_1.0"), "simple-frag_1.0")
        self.assertEqual(h.escapeUrlFrag("a b#c"), "a%20b%23c")
        self.assertEqual(h.escapeUrlFrag("é"), "é")
        self.assertEqual(h.escapeUrlFrag("\U0001fffe"), "%f0%9f%bf%be")

    def test_misc_text_and_line_helpers(self) -> None:
        self.assertEqual(h.escapeHTML("a < b & c"), "a &lt; b &amp; c")
        self.assertEqual(h.escapeAttr("""a&b'c"d"""), "a&amp;b&apos;c&quot;d")
        self.assertEqual(h.unescape("&lt;&amp;&quot;"), '<&"')
        self.assertEqual(h.foldWhitespace("a  \n\t\xa0 b"), "a b")
        self.assertEqual(h.unfixTypography("foo’s—<wbr>bar"), "foo's--bar")

        self.assertEqual(h.circledDigits(0), "⓪")
        self.assertEqual(h.circledDigits(42), "④②")
        self.assertEqual(h.circledDigits(300), "③⓪⓪")

        # Line number parsing and approximation
        parent = Element("div", {"bs-line-number": "12:4"})
        child = Element("span")
        parent.appendChild(child)
        self.assertEqual(h.parseLineNumber(parent), 12)
        self.assertIsNone(h.parseLineNumber(child))
        self.assertEqual(h.contentLineOffset(parent), 11)
        self.assertIsNone(h.contentLineOffset(child))
        dedented = Element(
            "pre",
            {"bs-line-number": "10", "bs-line-number-content-adjustment": "2", "bs-parse-context": "inc.bs"},
        )
        self.assertEqual(h.contentLineOffset(dedented), 11)
        self.assertEqual(h.approximateLineNumber(child), "~12:4")
        self.assertEqual(child.lineNumber, "~12:4")
        self.assertEqual(_sortableLineNumber("~12:4"), _SortableLineNumber(12, 4))
        self.assertEqual(_sortableLineNumber("bad"), _SortableLineNumber(0, 0))
        self.assertEqual(_sortableLineNumber(None), _SortableLineNumber(0, 0))

        # hashContents normalizes whitespace
        e1 = E.p("hello   \n world")
        e2 = E.p("hello world")
        self.assertEqual(h.hashContents(e1), h.hashContents(e2))
        self.assertEqual(len(h.hashContents(e1)), 8)


class TestLinkTextsMacrosSectionsAndIds(unittest.TestCase):
    def test_linkTextsFromElement(self) -> None:
        self.assertEqual(h.linkTextsFromElement(E.dfn("  foo \n bar  ")), ["foo bar"])
        self.assertEqual(h.linkTextsFromElement(E.dfn({"data-lt": "a | b | "}, "ignored")), ["a", "b"])
        self.assertEqual(h.linkTextsFromElement(E.dfn({"data-lt": "||"}, "ignored")), ["||"])
        self.assertEqual(h.linkTextsFromElement(E.dfn({"data-lt": ""}, "ignored")), [])
        self.assertEqual(
            h.linkTextsFromElement(E.dfn({"data-lt": "a", "data-local-lt": "b|c"})),
            ["a", "b", "c"],
        )

        # Heading uses `.content` child if present
        h2 = E.h2(E.span({"class": "secno"}, "1. "), E.span({"class": "content"}, "Intro"))
        self.assertEqual(h.linkTextsFromElement(h2), ["Intro"])

        # Duplicate between lt and local-lt raises DuplicatedLinkText; firstLinkTextFromElement recovers
        dup = Element("dfn", {"data-lt": "dup", "data-local-lt": "dup"})
        with self.assertRaises(DuplicatedLinkText):
            h.linkTextsFromElement(dup)
        self.assertEqual(h.firstLinkTextFromElement(dup), "dup")

    def test_replaceMacrosTextly(self) -> None:
        macros = {"FOO": "BAR", "YEAR": "2026"}
        self.assertEqual(h.replaceMacrosTextly("Hello [FOO] [YEAR]!", macros, "ctx"), "Hello BAR 2026!")
        self.assertEqual(h.replaceMacrosTextly("Opt:[MISSING?]:end", macros, "ctx"), "Opt::end")
        self.assertEqual(
            h.replaceMacrosTextly(r"Escaped \[FOO] and [[FOO]]", macros, "ctx"),
            "Escaped [FOO] and [[FOO]]",
        )

        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            out = h.replaceMacrosTextly("line 1\n  [UNKNOWN]", macros, "ctx")
        self.assertEqual(out, "line 1\n  [UNKNOWN]")
        self.assertIn("LINE 2:3 of ctx: Found unmatched text macro [UNKNOWN].", buf.getvalue())

    def test_hashContents_uses_normalized_utf8_source_slice(self) -> None:
        cfg = h.ParseConfig(css=True, markdownBlock=True, markdownInline=True)
        src = """<div class=example>
  don't &amp;  'color' café
</div>

<div class=example>don't &amp; 'color' café</div>

<xmp class=example>
  <span>raw</span>
</xmp>

  Issue: check  don't
  across lines

Issue(w3c/csswg-drafts#1234): remote  text

<p class=example>implicit  'width'

Following paragraph.
"""
        _, _, body = h.buildDocument(h.initialDocumentParse(src, cfg))
        examples = h.findByClass(body, "example")
        issues = h.findByClass(body, "issue")
        expectedDiv = h.parser.hashSourceText("don't &amp; 'color' café")
        self.assertEqual(h.hashContents(examples[0]), expectedDiv)
        self.assertEqual(h.hashContents(examples[1]), expectedDiv)
        self.assertEqual(h.hashContents(examples[2]), h.parser.hashSourceText("<span>raw</span>"))
        self.assertEqual(h.hashContents(examples[3]), h.parser.hashSourceText("implicit 'width'"))
        self.assertEqual(h.hashContents(issues[0]), h.parser.hashSourceText("check don't across lines"))
        self.assertEqual(h.hashContents(issues[1]), h.parser.hashSourceText("remote text"))

        # Mutating parsed DOM children does not change the precomputed source-slice hash.
        examples[0].appendChild("injected marker")
        self.assertEqual(h.hashContents(examples[0]), expectedDiv)

        # Synthetic elements without a source span fall back to ASCII-whitespace + UTF-8 textContent.
        synth = E.div({}, "  a\t\nb\xa0café  ")
        self.assertEqual(h.hashContents(synth), h.parser.hashSourceText("a b\xa0café"))

    def test_collectLinksWithSectionNames(self) -> None:
        spec = makeSpec(
            """
            <a id="a0">before heading</a>
            <h2 id="h1" data-level="1">Section  One</h2>
            <div><a id="a1">in sec 1<a id="a1-nested">nested</a></a></div>
            <h3 id="h1-1" data-level="1.1">Sub Section</h3>
            <p><a id="a2">in sub</a></p>
            <h2 id="h2" class="no-ref">Unreferenced</h2>
            <p><a id="a3">in no-ref</a></p>
            """,
        )
        a0 = find("#a0", spec)  # type: ignore[arg-type]
        a1 = find("#a1", spec)  # type: ignore[arg-type]
        a1Nested = find("#a1-nested", spec)  # type: ignore[arg-type]
        a2 = find("#a2", spec)  # type: ignore[arg-type]
        a3 = find("#a3", spec)  # type: ignore[arg-type]
        assert a0 and a1 and a1Nested and a2 and a3

        # headingLevelOfElement & relevantHeadings
        self.assertEqual(h.headingLevelOfElement(a2), "1.1")
        self.assertEqual(h.headingLevelOfElement(a0), None)
        rel = list(h.relevantHeadings(a2))
        self.assertEqual([e.get("id") for e in rel], ["h1-1", "h1"])

        # collectLinksWithSectionNames default skips nested <a>
        collected = h.collectLinksWithSectionNames(spec)  # type: ignore[arg-type]
        self.assertEqual(collected[a0], "Unnamed section")
        self.assertEqual(collected[a1], "Section One")
        self.assertNotIn(a1Nested, collected)
        self.assertEqual(collected[a2], "Sub Section")
        self.assertIsNone(collected[a3])

        # With includeNestedLinks=True & collapseWhitespace=False
        collectedAll = h.collectLinksWithSectionNames(
            spec,  # type: ignore[arg-type]
            collapseWhitespace=False,
            includeNestedLinks=True,
        )
        self.assertEqual(collectedAll[a1], "Section  One")
        self.assertEqual(collectedAll[a1Nested], "Section  One")

    def test_fixupIDs_addOldIDs_and_dedupIDs(self) -> None:
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                spec = makeSpec(
                    """
                    <p id="dup" bs-line-number="1" bs-oldids="legacy1, legacy2">one</p>
                    <p id="dup" bs-line-number="2" bs-alternate-id="alt-dup">two</p>
                    <p id="dup" bs-line-number="3">three</p>
                    <p id="dup" bs-line-number="4" bs-silently-dedup="">four</p>
                    <p id="ref-for-x">r1</p>
                    <p id="ref-for-x">r2</p>
                    """,
                    indexed=indexed,
                )
                buf = io.StringIO()
                with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
                    h.fixupIDs(spec, h.findByTag(spec, "p"))  # type: ignore[arg-type]
                ps = h.findByTag(spec, "p")  # type: ignore[arg-type]
                self.assertEqual(
                    [p.get("id") for p in ps],
                    ["dup", "alt-dup", "dup①", "dup②", "ref-for-x", "ref-for-x①"],
                )
                # Old ID spans were prepended and bs-oldids removed (idempotent on second pass)
                self.assertFalse(ps[0].hasAttr("bs-oldids"))
                oldSpans = h.findByClass(ps[0], "bs-old-id")
                self.assertEqual([s.get("id") for s in oldSpans], ["legacy2", "legacy1"])
                # Warning mentions 'dup' for elements 1 & 3, NOT alt-dup, silently-dedup, or ref-for-x
                output = buf.getvalue()
                self.assertIn("'dup'", output)
                self.assertNotIn("ref-for-x", output)
                self.assertNotIn("line 4", output)

            with self.subTest(indexed=indexed, case="keeper_prefers_no_distinct_alt"):
                spec = makeSpec(
                    """
                    <dfn id="dom-foo-foo" bs-line-number="1" bs-alternate-id="dom-foo-foo-bar">bar</dfn>
                    <dfn id="dom-foo-foo" bs-line-number="2" bs-alternate-id="dom-foo-foo">noarg</dfn>
                    """,
                    indexed=indexed,
                )
                buf = io.StringIO()
                with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
                    h.dedupIDs(spec)  # type: ignore[arg-type]
                dfns = h.findByTag(spec, "dfn")  # type: ignore[arg-type]
                self.assertEqual([d.get("id") for d in dfns], ["dom-foo-foo-bar", "dom-foo-foo"])
                self.assertEqual(buf.getvalue(), "")

    def test_element_creation_helper_E(self) -> None:
        self.assertEqual(E.inline("hi").tag, "bs-inline")
        self.assertEqual(E.block("hi").tag, "bs-block")
        div = E.div({"id": "d", "class": "c"}, "hello ", E.span("world"), None)
        self.assertEqual(h.outerHTML(div), '<div class="c" id="d">hello <span>world</span></div>')
        p = E.p(None, "only")
        self.assertEqual(p.children, ["only"])


if __name__ == "__main__":
    unittest.main()
