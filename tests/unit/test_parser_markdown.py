from __future__ import annotations

import io
import textwrap
import unittest

from bikeshed import InputSource, Spec, h, metadata, retrieve
from bikeshed import messages as m
from bikeshed.h.parser.indents import IndentChecker
from bikeshed.h.parser.main import initialDocumentParse, nodesFromHtml, strFromNodes
from bikeshed.h.parser.stream import ParseConfig
from bikeshed.h.parser.treebuilder import buildDocument
from bikeshed.h.tree import Element
from tests.unit.dom_selectors import find


def _parseMd(
    src: str,
    *,
    indent: int = 4,
    blockquotes: bool = True,
    blockquotesExplicit: bool = True,
    escapes: bool = True,
    biblio: bool = True,
    css: bool = False,
    dfn: bool = True,
    markup: bool = True,
    algorithm: bool = True,
    macros: dict[str, str] | None = None,
    indentChecker: IndentChecker | None = None,
) -> tuple[Element, str]:
    cfg = ParseConfig(
        algorithm=algorithm,
        biblio=biblio,
        css=css,
        dfn=dfn,
        markup=markup,
        markdownBlock=True,
        markdownBlockquotes=blockquotes,
        markdownBlockquotesExplicit=blockquotesExplicit,
        markdownInline=True,
        markdownEscapes=escapes,
        indent=indent,
        macros=macros or {},
    )
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        nodes = initialDocumentParse(src, cfg, indentChecker=indentChecker)
        if indentChecker is not None:
            indentChecker.emit()
        _, _, body = buildDocument(nodes)
    return body, buf.getvalue()


class TestMarkdownHeadingsListsAndIndents(unittest.TestCase):
    """Covers markdown001-004, 007, 008, 010, 015-018."""

    def test_headings_lists_and_dls_across_indent_styles(self) -> None:
        template = textwrap.dedent(
            """\
            Double-Underline {#a}
            ================

            Single-Underline {#b}
            ----------------

            # One # {#c}
            ## Two ## {#d}
            ### Three ### {#e}
            #### Four #### {#f}
            ##### Five ##### {#g}

            ###### Six Not A Heading ###### {#h}

            * one
            <<I>>one

            <<I>>second para
            * two

            Next list:

            * parent
            <<I>>* nested one
            <<I>>* nested two
            * * inline nested
            <<I>>* second inline nested

            1. numbered one
            <<I>>* sub bullet
            2. numbered two

            : term1
            :: def1
            : term2
            ::
            <<I>>multiline def
            <<I>>line two
            : term3
            :: : nested term
            <<I>>:: nested def
            """,
        )
        for indentStr, indentSize in [("\t", 4), ("    ", 4), ("          ", 10)]:
            with self.subTest(indent=repr(indentStr)):
                body, console = _parseMd(template.replace("<<I>>", indentStr), indent=indentSize)
                self.assertEqual(console, "")
                # Setext and ATX headings h2..h6; 6 hashes stays a <p>
                headings = [
                    (el.tag, el.get("id"), el.textContent()) for el in h.findByTag(body, "h2", "h3", "h4", "h5", "h6")
                ]
                self.assertEqual(
                    headings,
                    [
                        ("h2", "a", "Double-Underline"),
                        ("h3", "b", "Single-Underline"),
                        ("h2", "c", "One"),
                        ("h3", "d", "Two"),
                        ("h4", "e", "Three"),
                        ("h5", "f", "Four"),
                        ("h6", "g", "Five"),
                    ],
                )
                self.assertTrue(any("###### Six Not A Heading" in p.textContent() for p in h.findByTag(body, "p")))

                # Multi-paragraph list item produces two <p> children
                uls = [el for el in body.elementChildren() if el.tag == "ul"]
                self.assertEqual(len(uls), 2)
                firstLi = uls[0].firstChildElement()
                assert firstLi is not None
                self.assertEqual(len(h.findByTag(firstLi, "p")), 2)

                # Nested lists (both indented and inline `* *`)
                nestedUls = [u for u in h.findByTag(uls[1], "ul") if u is not uls[1]]
                self.assertEqual(len(nestedUls), 2)
                self.assertEqual(
                    [li.textContent().strip() for li in nestedUls[1].elementChildren()],
                    ["inline nested", "second inline nested"],
                )

                # Ordered list with nested bullet list
                ol = h.findFirstByTag(body, "ol")
                assert ol is not None
                self.assertIsNotNone(h.findFirstByTag(ol, "ul"))

                # Definition list including nested <dl>
                dl = next(el for el in body.elementChildren() if el.tag == "dl")
                self.assertEqual(len([d for d in h.findByTag(dl, "dl") if d is not dl]), 1)

    def test_atx_heading_ids_and_closing_hashes(self) -> None:
        validSrc = textwrap.dedent(
            """\
            # No Closing Hashes {#no-close}
            ## Matching No Id ##
            ### No Space Closing### {#no-space}
            ## C# {#csharp}
            ## C#
            ## <code>C</code># {#code-csharp}
            ### <code>Foo</code>### {#code-match}
            ## Escaped \\#\\# {#esc}
            """,
        )
        body, console = _parseMd(validSrc)
        self.assertEqual(console, "")
        self.assertEqual(
            [(el.tag, el.get("id"), el.textContent()) for el in h.findByTag(body, "h2", "h3", "h4", "h5", "h6")],
            [
                ("h2", "no-close", "No Closing Hashes"),
                ("h3", None, "Matching No Id"),
                ("h4", "no-space", "No Space Closing"),
                ("h3", "csharp", "C#"),
                ("h3", None, "C#"),
                ("h3", "code-csharp", "C#"),
                ("h4", "code-match", "Foo"),
                ("h3", "esc", "Escaped ##"),
            ],
        )

        mismatchedSrc = textwrap.dedent(
            """\
            ### Too Few ## {#few}
            ## Too Many ###
            ### <code>Inline</code> ## {#inline}
            """,
        )
        buf = io.StringIO()
        cfg = ParseConfig(markdownBlock=True, markdownInline=True, markdownEscapes=True)
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            nodes = initialDocumentParse(mismatchedSrc, cfg)
            _, _, mismatchedBody = buildDocument(nodes)
            fatalCount = m.getState().categoryCounts["fatal"]
        self.assertEqual(
            [
                (el.tag, el.get("id"), el.textContent())
                for el in h.findByTag(mismatchedBody, "h2", "h3", "h4", "h5", "h6")
            ],
            [
                ("h4", "few", "Too Few"),
                ("h3", None, "Too Many"),
                ("h4", "inline", "Inline"),
            ],
        )
        self.assertEqual(fatalCount, 3)
        self.assertEqual(
            buf.getvalue().splitlines(),
            [
                "LINE 1: Markdown heading started with '###', but ended with '##'.",
                "LINE 2: Markdown heading started with '##', but ended with '###'.",
                "LINE 3: Markdown heading started with '###', but ended with '##'.",
            ],
        )

    def test_admonition_paragraph_classes(self) -> None:
        src = textwrap.dedent(
            """\
            Note: First note.

            Note, second note.

            Issue: Plain issue.

            Issue(42): Remote issue.

            Assert: Assertion text.

            Advisement: Advisement text.
            """,
        )
        # Default classes come directly from ParseConfig without placeholder classes.
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        ps = [el for el in body.elementChildren() if el.tag == "p"]
        self.assertEqual(len(ps), 6)
        self.assertEqual(ps[0].classes, {"note"})
        self.assertEqual(ps[1].classes, {"note"})
        self.assertEqual(ps[2].classes, {"issue"})
        self.assertEqual(ps[3].classes, {"issue"})
        self.assertEqual(ps[3].get("bs-remote-issue-id"), "42")
        self.assertEqual(ps[4].classes, {"assertion"})
        self.assertIsNone(ps[5].classes)
        strong = ps[5].firstChildElement()
        assert strong is not None
        self.assertEqual(strong.tag, "strong")
        self.assertEqual(strong.classes, {"advisement"})

        # Custom classes from ParseConfig.
        customCfg = ParseConfig(
            markdownBlock=True,
            markdownInline=True,
            noteClass="custom-note",
            issueClass="XXX",
            assertionClass="custom-assert",
            advisementClass="warn-adv",
        )
        _, _, customBody = buildDocument(initialDocumentParse(src, customCfg))
        customPs = [el for el in customBody.elementChildren() if el.tag == "p"]
        self.assertEqual(customPs[0].classes, {"custom-note"})
        self.assertEqual(customPs[1].classes, {"custom-note"})
        self.assertEqual(customPs[2].classes, {"XXX"})
        self.assertEqual(customPs[3].classes, {"XXX"})
        self.assertEqual(customPs[3].get("bs-remote-issue-id"), "42")
        self.assertEqual(customPs[4].classes, {"custom-assert"})
        customStrong = customPs[5].firstChildElement()
        assert customStrong is not None
        self.assertEqual(customStrong.classes, {"warn-adv"})

    def test_lists_inside_html_containers_do_not_overclaim(self) -> None:
        src = textwrap.dedent(
            """\
            <section>
            \t: dt one
            \t:: dd one

            \t: dt two
            \t:: dd two
            \t\tdd two line 2
            </section>

            <section>
            \t* one

            \t* two
            \t\ttwo line 2
            </section>
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        sections = body.elementChildren()
        self.assertEqual([s.tag for s in sections], ["section", "section"])
        self.assertEqual([c.tag for c in sections[0].elementChildren()], ["dl"])
        self.assertEqual([c.tag for c in sections[1].elementChildren()], ["ul"])

    def test_ordered_list_start_values(self) -> None:
        src = "1. one\n2. two\n\nfoo\n\n2. two\n3. three\n\nbar\n\n-1. neg\n0. zero\n1. one\n"
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        ols = h.findByTag(body, "ol")
        self.assertEqual(len(ols), 3)
        self.assertIsNone(ols[0].get("start"))
        self.assertEqual(ols[1].get("start"), "2")
        self.assertEqual(ols[2].get("start"), "-1")

    def test_horizontal_rules_vs_setext_and_dash_bullets(self) -> None:
        src = textwrap.dedent(
            """\
            Heading 1 {#h1}
            ===

            Heading 2 {#h2}
            ---

            * item 1
            * - - -
            * item 3

            para 1
            ***
            para 2

            ***

            ---

            ___

            *    **

            --   -

            - --dash-prefixed bullet
            - normal dash bullet

            ***Bold and italic*** paragraph, not a rule.

            --- text after dashes is not a rule.

            ___ text after underscores is not a rule.
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        self.assertEqual([(el.tag, el.get("id")) for el in h.findByTag(body, "h2", "h3")], [("h2", "h1"), ("h3", "h2")])
        # 1 inside list + 1 between paras + 5 standalone = 7 <hr> elements
        self.assertEqual(len(h.findByTag(body, "hr")), 7)
        uls = h.findByTag(body, "ul")
        self.assertEqual(
            [li.textContent().strip() for li in uls[1].elementChildren()],
            ["--dash-prefixed bullet", "normal dash bullet"],
        )
        pTexts = [p.textContent().strip() for p in body.elementChildren() if p.tag == "p"]
        self.assertIn("Bold and italic paragraph, not a rule.", pTexts)
        self.assertIn("--- text after dashes is not a rule.", pTexts)
        self.assertIn("___ text after underscores is not a rule.", pTexts)

    def test_column0_opaque_blocks_and_inline_only_config(self) -> None:
        src = textwrap.dedent(
            """\
            * Item with col-0 pre:
            \t<pre>
            function foo() {
              return 1;
            }
            \t</pre>
            * Item with col-0 fence:
            \t```
            function bar() {
              return 2;
            }
            \t```
            * Third item
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        ul = body.firstChildElement()
        assert ul is not None
        self.assertEqual(ul.tag, "ul")
        lis = ul.elementChildren()
        self.assertEqual(len(lis), 3)
        self.assertIn("return 1;", h.findFirstByTag(lis[0], "pre").textContent())  # type: ignore[union-attr]
        self.assertIn("return 2;", h.findFirstByTag(lis[1], "pre").textContent())  # type: ignore[union-attr]

        # Inline-only ParseConfig callers must NOT trigger block headings, blockquotes, or fenced code blocks
        inlineCfg = ParseConfig(markdownBlock=False, markdownBlockquotes=True, markdownInline=True)
        out = strFromNodes(
            nodesFromHtml("# not a heading\n> not a blockquote\n```\nnot fenced\n```\n~~~\nnot tilde\n~~~", inlineCfg),
        )
        self.assertNotIn("<h2", out)
        self.assertNotIn("<blockquote", out)
        self.assertNotIn("<pre", out)

    def test_fenced_code_on_list_opener_and_multi_blank_continuation(self) -> None:
        src = textwrap.dedent(
            """\
            * ```js
            \tconst x = 1;
            \t```
            * ```inline```
            * First paragraph


            \t<!-- comment between blank lines -->

            \tSecond paragraph in same item.

            1. ~~~
            \ttilde fenced
            \t~~~
            2. Next

            : Term
            :: ```
            \tfenced on dd
            \t```
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        children = body.elementChildren()
        self.assertEqual(len(children), 3)
        ul, ol, dl = children[0], children[1], children[2]
        ulLis = ul.elementChildren()
        self.assertEqual(len(ulLis), 3)
        pre0 = h.findFirstByTag(ulLis[0], "pre")
        assert pre0 is not None
        self.assertTrue(pre0.hasClass("language-js"))
        self.assertIn("const x = 1;", pre0.textContent())
        # Inline triple backtick stays <code>, not <pre>
        self.assertIsNone(h.findFirstByTag(ulLis[1], "pre"))
        self.assertEqual(h.findFirstByTag(ulLis[1], "code").textContent(), "inline")  # type: ignore[union-attr]
        # Multi-blank + comment keeps both paragraphs in item 3
        self.assertEqual(len(h.findByTag(ulLis[2], "p")), 2)
        self.assertIn("tilde fenced", h.findFirstByTag(ol, "pre").textContent())  # type: ignore[union-attr]
        self.assertIn("fenced on dd", h.findFirstByTag(dl, "pre").textContent())  # type: ignore[union-attr]

    def test_explicit_html_list_wrappers_mixed_items_and_direct_parent_errors(self) -> None:
        validSrc = textwrap.dedent(
            """\
            <ul class="wrap-ul">
            \t* indented one
            \t* indented two
            </ul>

            <ol class="wrap-ol" start="5">
            \t1. step five
            \t2. step six
            </ol>

            <dl class="wrap-dl">
            \t: term 1
            \t:: def 1
            \t<div class="group">
            \t\t: grouped term
            \t\t:: grouped def
            \t</div>
            </dl>

            <ul class="mixed-ul">
            \t<li id="first">html first</li>
            \t* md second
            \t<li id="unclosed">unclosed third
            \t* md fourth
            </ul>
            """,
        )
        body, console = _parseMd(validSrc)
        self.assertEqual(console, "")
        wrapUl = find("ul.wrap-ul", body)
        assert wrapUl is not None
        self.assertEqual(len(wrapUl.elementChildren()), 2)
        wrapOl = find("ol.wrap-ol", body)
        assert wrapOl is not None
        self.assertEqual(wrapOl.get("start"), "5")
        self.assertEqual(len(wrapOl.elementChildren()), 2)
        wrapDl = find("dl.wrap-dl", body)
        assert wrapDl is not None
        self.assertEqual([c.tag for c in wrapDl.elementChildren()], ["dt", "dd", "div"])
        mixedUl = find("ul.mixed-ul", body)
        assert mixedUl is not None
        self.assertEqual(len(mixedUl.elementChildren()), 4)

        # Direct-parent validation errors (markdown010 & markdown018)
        badSrc = textwrap.dedent(
            """\
            <ul>
            \t> blockquote in ul
            </ul>
            <ul>
            \t1. ol in ul
            </ul>
            <ol>
            \t* ul in ol
            </ol>
            <ul>
            \t<div>div in ul</div>
            </ul>
            <dl>
            \t* ul in dl
            </dl>
            <ul>
            \t: dl in ul
            \t:: def
            </ul>
            <dl><div>
            \t* ul in dl div
            </div></dl>
            """,
        )
        _, badConsole = _parseMd(badSrc)
        for expected in [
            "Saw a <blockquote> that's a direct child of a <ul>",
            "Saw a <ol> that's a direct child of a <ul>",
            "Saw a <ul> that's a direct child of a <ol>",
            "Saw a <div> that's a direct child of a <ul>",
            "Saw a <ul> that's a direct child of a <dl>",
            "Saw a <dl> that's a direct child of a <ul>",
            "Saw a <ul> that's a direct child of a <dl>'s <div>",
        ]:
            self.assertIn(expected, badConsole)

    def test_mixed_html_list_item_same_line_close_and_trailing_content(self) -> None:
        src = textwrap.dedent(
            """\
            * a1
            <li>b1</li><div id=d1>
            after line 1
            </div>

            * a2
            <li>b2
            </li><div id=d2>
            after line 2
            </div>

            <section id=s1>
            * a3
            <li>b3</li></section>

            <section id=s2>
            * a4
            <li>b4
            </li></section>

            * a5
            <li>b5</li><li>c5</li>
            * d5

            ---

            * a6
            <li>b6</li> <!-- mid --> <li>c6</li><!-- eol -->
            * d6

            : t1
            :: dd1
            <dt>t2</dt><dd>
            dd2
            </dd>
            : t3
            :: dd3

            * outer 1
                * inner 1
                <li>inner 2</li><div id=d3>
                after inner
                </div>
            * outer 2

            ---

            * a7
            <li>b7</li> trailing
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")

        # Non-item <div> after </li> closes the synthetic <ul> first (both line-1 and line-2 closes).
        for divId, expectedText in (("d1", "after line 1"), ("d2", "after line 2")):
            div = find(f"#{divId}", body)
            assert div is not None
            self.assertIs(div.parent, body)
            self.assertEqual(div.textContent().strip(), expectedText)

        # Enclosing </section> on the same line as </li> closes <ul> inside <section> cleanly.
        for secId in ("s1", "s2"):
            sec = find(f"#{secId}", body)
            assert sec is not None
            secKids = sec.elementChildren()
            self.assertEqual([el.tag for el in secKids], ["ul"])
            self.assertEqual(len(h.findByTag(secKids[0], "li")), 2)

        # Same-line sibling HTML items and comments stay in the same synthetic list.
        topUls = [el for el in body.elementChildren() if el.tag == "ul"]
        # topUls: [a1/b1, a2/b2, a5..d5, a6..d6, outer1/outer2, a7/b7]
        self.assertEqual(len(topUls), 6)
        self.assertEqual([li.textContent().strip() for li in topUls[2].elementChildren()], ["a5", "b5", "c5", "d5"])
        self.assertEqual([li.textContent().strip() for li in topUls[3].elementChildren()], ["a6", "b6", "c6", "d6"])

        dl = h.findFirstByTag(body, "dl")
        assert dl is not None
        self.assertEqual(
            [(el.tag, el.textContent().strip()) for el in dl.elementChildren()],
            [("dt", "t1"), ("dd", "dd1"), ("dt", "t2"), ("dd", "dd2"), ("dt", "t3"), ("dd", "dd3")],
        )

        # Nested list: <div id=d3> exits inner <ul> and stays a direct child of outer <li>.
        d3 = find("#d3", body)
        assert d3 is not None
        assert d3.parent is not None
        self.assertEqual(d3.parent.tag, "li")
        self.assertEqual([el.tag for el in d3.parent.elementChildren()], ["p", "ul", "div"])
        self.assertEqual(d3.textContent().strip(), "after inner")

        # Trailing text after </li> lands outside <ul> rather than leaking inside it.
        self.assertEqual([li.textContent().strip() for li in topUls[5].elementChildren()], ["a7", "b7"])
        self.assertIn("trailing", body.textContent())
        self.assertNotIn("trailing", topUls[5].textContent())

    def test_unclosed_list_item_auto_closable_children(self) -> None:
        src = textwrap.dedent(
            """\
            * <table><tbody><td>cell
            * <table><caption>title
            * <ul><li>nested
            * <table><div><td>misnested
            """,
        )
        _, console = _parseMd(src)
        lines = [line for line in console.splitlines() if "still open at the end of the markdown" in line]
        self.assertEqual(len(lines), 4)
        self.assertIn("LINE 1:3: <table> element was still open", lines[0])
        self.assertIn("LINE 2:3: <table> element was still open", lines[1])
        self.assertIn("LINE 3:3: <ul> element was still open", lines[2])
        self.assertIn("LINE 4:3: 3 elements were still open", lines[3])

    def test_list_item_ids(self) -> None:
        # Regression test for #1405: `* {#id} text` sets `id` on Markdown list items (`li`, `dt`, `dd`).
        src = textwrap.dedent(
            """\
            * {#bullet-1} First bullet
            * {#bullet-2}
                First paragraph

                Second paragraph
            * Plain bullet
            * \\{#escaped-id} Escaped stays literal
            * &#123;#num-escaped} Numeric HTML escape stays literal
            * &lbrace;#named-escaped} Named HTML escape stays literal
            * {#has space} Space in id stays literal
            * {#} Empty id stays literal
            * {#nospace}attached stays literal

            1. {#step-1} Outer step
                1. {#step-1a} Inner step
            2. {#step-2} Second step

            <ol class="algo">
                1. {#html-wrap-1} Inside explicit HTML ol
                2. {#html-wrap-2} Second wrapped item
            </ol>

            : {#term-1} Term one
            :: {#def-1} Definition one
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")

        ul = h.findFirstByTag(body, "ul")
        assert ul is not None
        ulItems = ul.elementChildren()
        self.assertEqual(
            [(li.get("id"), li.textContent().strip()) for li in ulItems],
            [
                ("bullet-1", "First bullet"),
                ("bullet-2", "First paragraph\n\nSecond paragraph"),
                (None, "Plain bullet"),
                (None, "{#escaped-id} Escaped stays literal"),
                (None, "{#num-escaped} Numeric HTML escape stays literal"),
                (None, "{#named-escaped} Named HTML escape stays literal"),
                (None, "{#has space} Space in id stays literal"),
                (None, "{#} Empty id stays literal"),
                (None, "{#nospace}attached stays literal"),
            ],
        )
        self.assertEqual(len(h.findByTag(ulItems[1], "p")), 2)

        step1 = find("#step-1", body)
        step1a = find("#step-1a", body)
        step2 = find("#step-2", body)
        assert step1 is not None and step1a is not None and step2 is not None
        self.assertEqual(step1.tag, "li")
        self.assertEqual(step1a.tag, "li")
        self.assertEqual(step2.tag, "li")
        self.assertIn("Inner step", step1a.textContent())
        self.assertEqual(step2.textContent().strip(), "Second step")

        wrap1 = find("#html-wrap-1", body)
        wrap2 = find("#html-wrap-2", body)
        assert wrap1 is not None and wrap2 is not None
        self.assertEqual(wrap1.tag, "li")
        self.assertEqual(wrap2.tag, "li")

        dl = h.findFirstByTag(body, "dl")
        assert dl is not None
        self.assertEqual(
            [(el.tag, el.get("id"), el.textContent().strip()) for el in dl.elementChildren()],
            [("dt", "term-1", "Term one"), ("dd", "def-1", "Definition one")],
        )

        # End-to-end: intra-document link to a Markdown list item ID resolves without error.
        specSrc = textwrap.dedent(
            """\
            <pre class=metadata>
            Title: List Item ID Test
            Group: test
            Shortname: list-id-test
            Level: 1
            Status: LS
            ED: http://example.com/list-id-test
            Abstract: Test
            Editor: Example Editor
            Date: 1970-01-01
            </pre>

            1. {#step-alpha} Do the thing.
            2. Return to <a href="#step-alpha">the first step</a>.
            """,
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(specSrc, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            doc.preprocess()
        self.assertEqual(buf.getvalue(), "")
        with doc:
            li = find("#step-alpha", doc)
            assert li is not None
            self.assertEqual(li.tag, "li")

    def test_empty_list_item_does_not_interrupt_paragraph(self) -> None:
        # CommonMark §5.2 (issue #1176): a bare bullet or number marker cannot interrupt a paragraph.
        for marker in ("*", "+", "-", "1.", "0.", "80.", "-1.", "1.   \t", "*  "):
            with self.subTest(marker=marker):
                body, console = _parseMd(f"foo\n{marker}\n")
                self.assertEqual(console, "")
                self.assertEqual(h.findByTag(body, "ul", "ol"), [])
                ps = h.findByTag(body, "p")
                self.assertEqual(len(ps), 1)
                self.assertEqual(ps[0].textContent(), f"foo\n{marker.rstrip()}")

        # Also holds at EOF without trailing newline, after a comment, and when more paragraph text follows.
        body, console = _parseMd("foo\n1.")
        self.assertEqual(console, "")
        self.assertEqual(h.findByTag(body, "ol"), [])
        self.assertEqual(h.findByTag(body, "p")[0].textContent(), "foo\n1.")

        body, console = _parseMd("foo\n<!-- c -->\n1.\nbar\n")
        self.assertEqual(console, "")
        self.assertEqual(h.findByTag(body, "ol"), [])
        self.assertEqual(h.findByTag(body, "p")[0].textContent(), "foo\n1.\nbar")

        # Indented continuation inside a Markdown list item stays in the item's paragraph.
        body, console = _parseMd("1. Set x to\n    1.\n")
        self.assertEqual(console, "")
        self.assertEqual(len(h.findByTag(body, "ol")), 1)
        self.assertEqual(len(h.findByTag(body, "li")), 1)
        self.assertEqual(h.findByTag(body, "p")[0].textContent(), "Set x to\n1.")

        # Open HTML `<p>`, HTML `<li><p>`, bare text after a block tag, and mixed HTML `<li>`.
        for src in (
            "<p>Set <var>x</var> to\n1.\n",
            "<p>Set <var>x</var> to\n1.\n</p>\n",
            "<p>\n1.\n</p>\n",
            "<div class=note>\n    Fixed to\n        80.\n</div>\n",
            "<dl><dt>x</dt><dd>Return\n1.\n</dd></dl>\n",
        ):
            with self.subTest(src=src):
                body, console = _parseMd(src)
                self.assertEqual(console, "")
                self.assertEqual(h.findByTag(body, "ul", "ol"), [])

        body, console = _parseMd("<ol>\n <li><p>Set <var>x</var> to\n 1.\n</ol>\n")
        self.assertEqual(console, "")
        self.assertEqual(len(h.findByTag(body, "ol")), 1)
        self.assertEqual(len(h.findByTag(body, "li")), 1)
        self.assertIn("1.", h.findByTag(body, "p")[0].textContent())

        body, console = _parseMd("* first\n<li>Set x to\n    1.\n")
        self.assertEqual(console, "")
        self.assertEqual(h.findByTag(body, "ol"), [])
        self.assertEqual(len(h.findByTag(body, "li")), 2)

        # Blockquote (quoted and lazy continuation) keeps the bare marker in the paragraph.
        for src in ("> foo\n> 1.\n", "> foo\n1.\n"):
            with self.subTest(src=src):
                body, console = _parseMd(src)
                self.assertEqual(console, "")
                self.assertEqual(h.findByTag(body, "ol"), [])
                self.assertEqual(h.findByTag(body, "p")[0].textContent(), "foo\n1.")

        # Empty markers STILL start a list/item after a blank line, at block start, after a closed block,
        # as a sibling of an existing list, or when followed by content / `{#id}`.
        for src, expectedLis in (
            ("foo\n\n1.\n", 1),
            ("foo\n\n*\n", 1),
            ("<p>foo\n\n1.\n", 1),
            ("<p>foo</p>\n1.\n", 1),
            ("<div>\n    1.\n</div>\n", 1),
            ("<ol>\n1.\n</ol>\n", 1),
            ("<ol>\n<li>a</li>\n2.\n</ol>\n", 2),
            ("1. first\n2.\n    body\n", 2),
            ("1. first\n2.\n", 2),
            ("1. > quote\n2.\n", 2),
            ("* *\n", 2),
            ("foo\n1. bar\n", 1),
            ("foo\n1. {#step}\n", 1),
            ("foo\n* bar\n", 1),
        ):
            with self.subTest(src=src):
                body, console = _parseMd(src)
                self.assertEqual(console, "")
                self.assertEqual(len(h.findByTag(body, "li")), expectedLis)

        # Other block constructs still interrupt a paragraph as normal.
        body, console = _parseMd("foo\n* * *\n\nbar\n# Heading\n\nbaz\n>\n\nqux\n::\n")
        self.assertEqual(console, "")
        self.assertEqual(len(h.findByTag(body, "hr")), 1)
        self.assertEqual(len(h.findByTag(body, "h2")), 1)
        self.assertEqual(len(h.findByTag(body, "blockquote")), 1)
        self.assertEqual(len(h.findByTag(body, "dd")), 1)

    def test_partial_list_indent_warning(self) -> None:
        # Issue #3219: substep indented further than its list, but less than one full `Indent`.
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            _, _, body = buildDocument(
                initialDocumentParse("1. Outer:\n  1. Substep\n  1. Substep 2\n", ParseConfig(markdownBlock=True)),
            )
            self.assertEqual(m.getState().categoryCounts["warning"], 2)
        console = buf.getvalue()
        self.assertEqual(len(h.findByTag(body, "ol")), 1)
        self.assertEqual(len(console.splitlines()), 2)
        self.assertIn(
            "LINE 2: This list item is indented more than its list (2 spaces vs. 0 spaces on line 1)",
            console,
        )
        self.assertIn(
            "LINE 3: This list item is indented more than its list (2 spaces vs. 0 spaces on line 1)",
            console,
        )
        self.assertIn("treated as a sibling item", console)

        # Also fires with Indent: 2 (3 spaces vs. 2 spaces) and after a blank line.
        _, console = _parseMd("1. Top:\n  1. Mid:\n\n   1. Almost nested\n", indent=2)
        self.assertEqual(len(console.splitlines()), 1)
        self.assertIn("3 spaces vs. 2 spaces on line 2", console)
        self.assertIn("needs 2 indents: 2 tabs or 4 spaces", console)

        # Tab + stray spaces on a sibling item.
        _, console = _parseMd("\t1. Outer:\n\t  1. Almost nested\n", indent=4)
        self.assertEqual(len(console.splitlines()), 1)
        self.assertIn("1 tab and 2 spaces vs. 1 tab on line 1", console)

        # Line after a blank line (and optional comment) that silently closes the list,
        # including when an inner list closes on the same blank line (warns only once).
        _, console = _parseMd("1. Outer:\n\n<!-- c -->\n  * Almost nested\n", indent=4)
        self.assertEqual(len(console.splitlines()), 1)
        self.assertIn("so it closes the list", console)

        _, console = _parseMd("1. Outer:\n    1. Inner\n\n  Paragraph\n", indent=4)
        self.assertEqual(len(console.splitlines()), 1)
        self.assertIn("2 spaces vs. 0 spaces on line 1", console)
        self.assertIn("so it closes the list", console)

        # Mid-line list opener (`:: 1.`) does not false-positive on its aligned sibling,
        # but later siblings indented past the first line-start sibling still warn.
        _, console = _parseMd(": Term\n:: 1. First\n   1. Second\n", indent=2)
        self.assertEqual(console, "")
        _, console = _parseMd(": Term\n:: 1. First\n    1. Second\n      1. Almost nested\n", indent=4)
        self.assertEqual(len(console.splitlines()), 1)
        self.assertIn("6 spaces vs. 4 spaces on line 3", console)

        # No warning for consistent off-grid lists, properly nested lists, Indent: 1,
        # closing HTML tags, or mixed-tab/space siblings at the same indent level.
        for src, ind in (
            (" * One\n * Two\n", 4),
            ("  1. One\n  2. Two\n    1. Nested\n", 4),
            ("1. One\n 1. Nested\n", 1),
            ("<div>\n* One\n\n  </div>\n", 4),
            ("    1. One\n\t2. Two\n", 4),
            ("1. One\n\n  <!-- comment only -->\nNext\n", 4),
        ):
            with self.subTest(src=src, indent=ind):
                _, console = _parseMd(src, indent=ind)
                self.assertEqual(console, "")


class TestMarkdownCodeCommentsAndEscapes(unittest.TestCase):
    """Covers markdown005, 006, 009."""

    def test_escaping_shorthands(self) -> None:
        body, console = _parseMd("foo [[MEDIAQ]] \\[[MEDIAQ]]")
        self.assertEqual(console, "")
        links = h.findByTag(body, "a")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].get("data-link-type"), "biblio")
        self.assertIn("[[MEDIAQ]]", body.textContent())

    def test_inline_code_spans_and_fenced_blocks(self) -> None:
        src = textwrap.dedent(
            """\
            `code1` and `three   spaces` and <a href="#">in `code link`</a> and \\`literal\\`

            ``delimited ``` by two `s``

            This`` ` ``snug and ``  `   ``trimmed and ``  ``kept

            `line1
            line2` and This``
            `
            ``snug2

            ```
            simple fence
            ```

            ~~~
            tilde fence with ``` inside
            ~~~

            ````
            four-tick fence with ``` inside
            ````
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        codes = [el.textContent() for el in h.findByTag(body, "code")]
        self.assertEqual(
            codes,
            [
                "code1",
                "three   spaces",
                "code link",
                "delimited ``` by two `s",
                "`",
                " `  ",
                "  ",
                "line1 line2",
                "`",
            ],
        )
        self.assertIn("`literal`", body.textContent())
        pres = [el.textContent().strip() for el in h.findByTag(body, "pre")]
        self.assertEqual(
            pres,
            [
                "simple fence",
                "tilde fence with ``` inside",
                "four-tick fence with ``` inside",
            ],
        )

    def test_closing_fence_rejects_trailing_text_per_commonmark(self) -> None:
        src = textwrap.dedent(
            """\
            ```
            ```foo
            ````bar
            ```   \t

            ~~~
            ~~~baz
            ~~~\x20\x20

            > ```
            > ```not-closing
            > ``` \t

            After paragraph.
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        pres = [el.textContent().strip() for el in h.findByTag(body, "pre")]
        self.assertEqual(
            pres,
            [
                "```foo\n````bar",
                "~~~baz",
                "```not-closing",
            ],
        )
        bq = h.findFirstByTag(body, "blockquote")
        assert bq is not None
        bqPres = h.findByTag(bq, "pre")
        self.assertEqual(len(bqPres), 1)
        self.assertEqual(bqPres[0].textContent().strip(), "```not-closing")
        ps = [p.textContent().strip() for p in h.findByTag(body, "p")]
        self.assertEqual(ps, ["After paragraph."])

    def test_inline_code_spans_and_prod_preserve_opacity(self) -> None:
        src = textwrap.dedent(
            """\
            `it's` and ``don't`` and `foo`'s and <<it's>>

            [`it's`](https://example.com) and [`foo`'s](https://example.com)

            [=foo|`it's`=] and [=foo|`foo`'s=]

            * `list's` and `item`'s

            <pre class=prod><<it's>> and 'don't'</pre>

            <xmp class=prod><'it's'> | 'don't'</xmp>

            ```prod
            <'it's'> | 'don't'
            ```
            """,
        )
        body, console = _parseMd(src, css=True)
        self.assertEqual(console, "")
        codes = [el.textContent() for el in h.findByTag(body, "code")]
        self.assertEqual(codes, ["it's", "don't", "foo", "it's", "foo", "it's", "foo", "list's", "item"])
        ps = [p.textContent().strip() for p in h.findByTag(body, "p")]
        self.assertEqual(
            ps,
            [
                "it's and don't and foo’s and <it's>",
                "it's and foo’s",
                "it's and foo’s",
                "list's and item’s",
            ],
        )
        pres = [el.textContent().strip() for el in h.findByTag(body, "pre")]
        self.assertEqual(pres, ["<it's> and 'don't'", "<'it's'> | 'don't'", "<'it's'> | 'don't'"])

    def test_html_comments_stripped_without_breaking_paragraphs(self) -> None:
        src = textwrap.dedent(
            """\
            <!--foo

            bar-->

            <!-- <style> -->

            one
            <!-- mid -->
            one

            two <!-- inline --> two

            six<!-- tail -->

            <!-- lead -->seven
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        self.assertNotIn("bar", body.textContent())
        self.assertNotIn("mid", body.textContent())
        self.assertNotIn("inline", body.textContent())
        ps = [p.textContent().strip() for p in h.findByTag(body, "p")]
        self.assertEqual(ps, ["one\none", "two  two", "six", "seven"])

    def test_backticks_fences_and_escapes_ignored_in_opaque_elements(self) -> None:
        # Regression test for #1038: backtick code spans, fenced code blocks, and \` escapes
        # must not be parsed inside opaque elements (`<pre>`, `bs-opaque`).
        src = textwrap.dedent(
            """\
            Outside `code` and \\`literal\\`.

            <pre id=p1>
            let s = `foo${bar}`;
            let e = \\`escaped\\`;
            ```js
            not a nested fence
            ```
            ~~~
            not a tilde fence
            ~~~
            </pre>

            <div id=d1 bs-opaque>
            `not code` and \\`escaped\\`
            ```
            not a fence
            ```
            </div>
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")

        # Outside opaque elements, code spans and \` escapes still work normally.
        pOut = h.findByTag(body, "p")[0]
        self.assertEqual([el.textContent() for el in h.findByTag(pOut, "code")], ["code"])
        self.assertEqual(pOut.textContent().strip(), "Outside code and `literal`.")

        # Inside `<pre>` and `bs-opaque`, backticks, \` escapes, and fences stay literal text.
        pre1 = next(el for el in h.findByTag(body, "pre") if el.get("id") == "p1")
        self.assertEqual(h.findByTag(pre1, "code"), [])
        self.assertEqual(h.findByTag(pre1, "pre"), [pre1])
        self.assertIn("let s = `foo${bar}`;", pre1.textContent())
        self.assertIn("let e = \\`escaped\\`;", pre1.textContent())
        self.assertIn("```js\nnot a nested fence\n```", pre1.textContent())
        self.assertIn("~~~\nnot a tilde fence\n~~~", pre1.textContent())

        div1 = next(el for el in h.findByTag(body, "div") if el.get("id") == "d1")
        self.assertEqual(h.findByTag(div1, "code"), [])
        self.assertEqual(h.findByTag(div1, "pre"), [])
        self.assertIn("`not code` and \\`escaped\\`", div1.textContent())
        self.assertIn("```\nnot a fence\n```", div1.textContent())


class TestMarkdownEmphasis(unittest.TestCase):
    """Covers markdown011 and markdown019 CommonMark emphasis rules."""

    def test_basic_nested_and_escaped_emphasis(self) -> None:
        src = textwrap.dedent(
            """\
            Text is *italics* and **bold** as well.

            Escaped *stars inside\\* italics* and **double inside\\*\\* bold**.

            Single-escaped **double inside\\** bold** only escapes first.

            Nesting: ***both***, ****four****, ***strong** then em*, *em then **strong***.
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        ps = h.findByTag(body, "p")
        self.assertEqual(h.innerHTML(ps[0]), "Text is <em>italics</em> and <strong>bold</strong> as well.")
        self.assertEqual(
            h.innerHTML(ps[1]),
            "Escaped <em>stars inside* italics</em> and <strong>double inside** bold</strong>.",
        )
        self.assertEqual(
            h.innerHTML(ps[2]),
            "Single-escaped <em><em>double inside*</em> bold</em>* only escapes first.",
        )
        self.assertEqual(
            h.innerHTML(ps[3]),
            "Nesting: <em><strong>both</strong></em>, <strong><strong>four</strong></strong>, <em><strong>strong</strong> then em</em>, <em>em then <strong>strong</strong></em>.",
        )

    def test_commonmark_rules_flanking_boundaries_and_integrations(self) -> None:
        src = textwrap.dedent(
            """\
            Rule9a: foo*bar**baz*qux

            Rule9b: *a****b*

            Rule9c: a***b***c

            Punct: *"quoted"*, (*parens*), *word*., —*end note*.

            Possessives: *object*'s, **bold**'s.

            InlineHTML: *before <span>inside</span> after*

            NoMisnest: <span>*opened in span</span> closed outside*.

            <p>Unclosed *star in first p.
            <p>Unclosed *star in second p.

            Opaque: <span bs-opaque>*opaque*</span>

            Macro: [EMPH-MACRO] and *[PLAIN-MACRO]*

            Links: [link *em*](https://example.com) and *[=term=]*
            """,
        )
        body, console = _parseMd(
            src,
            macros={"EMPH-MACRO": "*from macro*", "PLAIN-MACRO": "plain"},
        )
        self.assertEqual(console, "")
        byLabel = {}
        for p in h.findByTag(body, "p"):
            txt = p.textContent()
            if ":" in txt:
                byLabel[txt.split(":", 1)[0]] = h.innerHTML(p)

        self.assertEqual(byLabel["Rule9a"], "Rule9a: foo<em>bar**baz</em>qux")
        self.assertEqual(byLabel["Rule9b"], "Rule9b: <em>a</em>**<em>b</em>")
        self.assertEqual(byLabel["Rule9c"], "Rule9c: a<em><strong>b</strong></em>c")
        self.assertEqual(
            byLabel["Punct"],
            'Punct: <em>"quoted"</em>, (<em>parens</em>), <em>word</em>., —<em>end note</em>.',
        )
        self.assertEqual(byLabel["Possessives"], "Possessives: <em>object</em>’s, <strong>bold</strong>’s.")
        self.assertEqual(byLabel["InlineHTML"], "InlineHTML: <em>before <span>inside</span> after</em>")
        # Emphasis cannot cross HTML tag boundaries
        self.assertNotIn("<em>", byLabel["NoMisnest"])
        # Unclosed stars in separate <p> elements do NOT pair across paragraph boundaries
        unclosedPs = [p for p in h.findByTag(body, "p") if "Unclosed *star" in p.textContent()]
        self.assertEqual(len(unclosedPs), 2)
        for p in unclosedPs:
            self.assertNotIn("<em>", h.innerHTML(p))
        self.assertEqual(byLabel["Opaque"], "Opaque: <span>*opaque*</span>")
        self.assertIn("<em>from macro</em>", byLabel["Macro"])
        self.assertIn("<em>plain</em>", byLabel["Macro"])
        self.assertIn('<a href="https://example.com">link <em>em</em></a>', byLabel["Links"])
        self.assertIn('<em><a data-link-type="dfn">term</a></em>', byLabel["Links"])


class TestMarkdownLinks(unittest.TestCase):
    """Covers markdown012 and markdown014."""

    def test_valid_markdown_links_and_titles(self) -> None:
        src = textwrap.dedent(
            """\
            * [a]()
            * [b](/uri)
            * [c](/url "title")
            * [d]("title only")
            * [e](/url 'single')
            * [f](/url (parens))
            * [g](https://example.com/a_(b)_(c))
            * [h](<spaces and ) and "ok">)
            * [i](   /uri  "spaced"  )
            * [j](
                /url
                "line 1
                line 2"
                )
            * [can use <em>markup</em> and `code`](/html)
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        links = h.findByTag(body, "a")
        self.assertEqual(len(links), 11)
        self.assertEqual(links[0].get("href"), "")
        self.assertEqual(links[1].get("href"), "/uri")
        self.assertEqual((links[2].get("href"), links[2].get("title")), ("/url", "title"))
        self.assertEqual((links[3].get("href"), links[3].get("title")), ("", "title only"))
        self.assertEqual(links[4].get("title"), "single")
        self.assertEqual(links[5].get("title"), "parens")
        self.assertEqual(links[6].get("href"), "https://example.com/a_(b)_(c)")
        self.assertEqual(links[7].get("href"), 'spaces and ) and "ok"')
        self.assertEqual((links[8].get("href"), links[8].get("title")), ("/uri", "spaced"))
        self.assertEqual(links[9].get("href"), "/url")
        self.assertIn("line 1", links[9].get("title") or "")
        self.assertEqual([c.tag for c in links[10].elementChildren()], ["em", "code"])

    def test_markdown_link_escapes_enabled_vs_disabled(self) -> None:
        src = textwrap.dedent(
            r"""
            * [a](foo\bar)
            * [b](foo\\bar)
            * [c](\"foo)
            * [d]("foo\"")
            * [e](https://example.com/a_\(b\))
            * [f](/url\.html "foo\.bar")
            * [g](<url\>\<>)
            """.strip(),
        )
        bodyEsc, consoleEsc = _parseMd(src, escapes=True)
        self.assertEqual(consoleEsc, "")
        linksEsc = h.findByTag(bodyEsc, "a")
        self.assertEqual(len(linksEsc), 7)
        self.assertEqual(linksEsc[0].get("href"), r"foo\bar")
        self.assertEqual(linksEsc[1].get("href"), r"foo\bar")
        self.assertEqual(linksEsc[2].get("href"), '"foo')
        self.assertEqual(linksEsc[3].get("title"), 'foo"')
        self.assertEqual(linksEsc[4].get("href"), "https://example.com/a_(b)")
        self.assertEqual((linksEsc[5].get("href"), linksEsc[5].get("title")), ("/url.html", "foo.bar"))
        self.assertEqual(linksEsc[6].get("href"), "url><")

        # Without markdown-escapes, escaped quotes/angle-brackets fail to parse cleanly
        _, consoleNoEsc = _parseMd('* [d]("foo\\"")\n* [g](<url\\>\\<>)\n', escapes=False)
        self.assertIn("unexpected characters", consoleNoEsc)

    def test_markdown_link_errors(self) -> None:
        src = textwrap.dedent(
            """\
            * [not a link] (/uri)
            * [unbalanced](https://example.com/((foo))
            * [no space](/url"title")
            * [bare title](/url title)
            * [nl in angle](<foo
              bar>)
            * [blank in dest](

              /url "title")
            * [lt in angle](<url<>)
            * [unclosed <em>tag](/url)
            """,
        )
        body, console = _parseMd(src)
        # First item (space between ] and () is plain text, not an <a>
        firstUl = body.firstChildElement()
        assert firstUl is not None
        firstLi = firstUl.firstChildElement()
        assert firstLi is not None
        self.assertEqual(h.findByTag(firstLi, "a"), [])
        self.assertIn("unexpected characters", console)
        self.assertIn("can't contain a newline", console)
        self.assertIn("can't contain a blank line", console)
        self.assertIn("can't contain further unescaped <", console)
        self.assertIn("still open elements inside of it", console)

    def test_markdown_autolinks_valid(self) -> None:
        scheme32 = "a" + "b" * 31
        validUris = [
            "http://foo.bar.baz",
            "https://foo.bar.baz/test?q=hello&id=22&boolean",
            "irc://foo.bar:2233/baz",
            "MAILTO:FOO@BAR.BAZ",
            "a+b+c:d",
            "made-up-scheme://foo,bar",
            "https://..",
            "http://foo.bar",
            "localhost:5001/foo",
            "ab:c",
            f"{scheme32}:x",
            "foo:",
            "https://example.com/\\[\\",
            "https://example.com?a=&amp;b&copy=1",
            "https://example.com/it's",
            "https://example.com/it's?a=&amp;b",
            "https://example.com/a*b",
            'https://example.com/q="1"',
            "https://example.com/[FOO]",
        ]
        for uri in validUris:
            with self.subTest(uri=uri):
                body, console = _parseMd(f"<{uri}>\n", escapes=True, macros={"FOO": "BAR"})
                self.assertEqual(console, "")
                links = h.findByTag(body, "a")
                self.assertEqual(len(links), 1)
                self.assertEqual(links[0].get("href"), uri)
                self.assertEqual(links[0].textContent(), uri)
                self.assertEqual(links[0].bsAutolinkSyntax, f"<{uri}>")
                assert links[0].parent is not None
                self.assertEqual(links[0].parent.tag, "p")

        label63 = "a" + "b" * 61 + "c"
        validEmails = [
            "foo@bar.example.com",
            "foo+special@Bar.baz-bar0.com",
            "foo@bar",
            "o'brien@example.com",
            "123@example.com",
            "+foo@example.com",
            "#foo@example.com",
            "{foo}@example.com",
            "!foo@bar.com",
            "!-foo@bar.com",
            "?foo@bar.com",
            "/foo@bar.com",
            "/@bar.com",
            "/br@bar.com",
            "/div@bar.com",
            "foo/bar@example.com",
            "div/bar@example.com",
            "foo/bar#123@example.com",
            f"user@{label63}.com",
        ]
        for email in validEmails:
            with self.subTest(email=email):
                body, console = _parseMd(f"<{email}>\n", escapes=True)
                self.assertEqual(console, "")
                links = h.findByTag(body, "a")
                self.assertEqual(len(links), 1)
                self.assertEqual(links[0].get("href"), f"mailto:{email}")
                self.assertEqual(links[0].textContent(), email)
                self.assertEqual(links[0].bsAutolinkSyntax, f"<{email}>")
                assert links[0].parent is not None
                self.assertEqual(links[0].parent.tag, "p")

        # Line-start `<div/bar@example.com>` stays inline in a blockquote lazy continuation and paragraph.
        body, console = _parseMd("> hello\n<div/bar@example.com>\n")
        self.assertEqual(console, "")
        self.assertEqual(len(h.findByTag(body, "blockquote")), 1)
        self.assertEqual(len(h.findByTag(body, "p")), 1)
        self.assertEqual(h.findByTag(body, "a")[0].get("href"), "mailto:div/bar@example.com")

        # Precedence with emphasis and code spans matches CommonMark (first opener wins).
        body, console = _parseMd("*<https://example.com/a*b>* and <https://example.com/`foo>`\n")
        self.assertEqual(console, "")
        self.assertEqual(
            [a.get("href") for a in h.findByTag(body, "a")],
            ["https://example.com/a*b", "https://example.com/`foo"],
        )
        self.assertEqual(len(h.findByTag(body, "em")), 1)
        self.assertEqual(h.findByTag(body, "code"), [])

        # HTML comment and escaped autolink (with markdown-escapes) are preserved.
        body, console = _parseMd("<!--@--> \\<https://example.com>\n", escapes=True)
        self.assertEqual(console, "")
        self.assertEqual(h.findByTag(body, "a"), [])
        self.assertIn("<https://example.com>", body.textContent())

        # Existing Bikeshed `<`-prefixed shorthands remain unaffected.
        cfg = ParseConfig(
            css=True,
            markup=True,
            repositoryLinks=True,
            markdownBlock=True,
            markdownInline=True,
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            _, _, body = buildDocument(
                initialDocumentParse(
                    "<#123> <org/repo#456> <<length>> <{div}> <{a|x@y}> <#123@example.com> <org/repo#456@example.com>\n",
                    cfg,
                ),
            )
        self.assertEqual(buf.getvalue(), "")
        links = h.findByTag(body, "a")
        self.assertEqual(
            [a.get("href") for a in links],
            [None, None, None, None, None, "mailto:#123@example.com", "mailto:org/repo#456@example.com"],
        )

    def test_markdown_autolinks_invalid_and_disabled(self) -> None:
        scheme33 = "a" + "b" * 32
        label64 = "a" + "b" * 62 + "c"
        invalid = [
            "<>",
            "< https://foo.bar >",
            "<https://foo.bar/baz bim>",
            "<https://example.com/a\nb>",
            "<https://example.com/a\x00b>",
            "<https://example.com/a\tb>",
            "<https://example.com/a\x7fb>",
            "<https://example.com/a<b>",
            "<https://example.com",
            "<a:b>",
            f"<{scheme33}:x>",
            "<foo_bar:baz>",
            "<1a:b>",
            r"<foo\+@bar.example.com>",
            "<foo@bar.>",
            "<foo@-bar>",
            "<foo@bar->",
            "<foo@bar..baz>",
            f"<user@{label64}.com>",
            "m@m.com",
            "<foo.bar.baz>",
            "foo://bar",
        ]
        for src in invalid:
            with self.subTest(src=src):
                body, _ = _parseMd(f"{src}\n", escapes=True)
                self.assertEqual(h.findByTag(body, "a"), [])

        # Disabled inside code spans, <pre>, and bs-opaque elements.
        body, console = _parseMd("`<https://example.com>` `<foo@bar.com>`\n")
        self.assertEqual(console, "")
        self.assertEqual(h.findByTag(body, "a"), [])

        body, console = _parseMd("<pre><https://example.com> <123@bar.com></pre>\n<div bs-opaque><foo@bar.com></div>\n")
        self.assertEqual(h.findByTag(body, "a"), [])
        self.assertIn("disabled inside opaque elements", console)

        # Invalid autolink error with markdown-inline on does not tell the user to enable it.
        _, console = _parseMd("<https://example.com/a b> <foo@bar.>\n")
        self.assertIn("isn't a valid Markdown autolink", console)
        self.assertIn("isn't a valid Markdown email autolink", console)
        self.assertNotIn("markdown-inline yes", console)

        # Disabled when markdownInline=False (suggests enabling it) and when rawHtml=True.
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            _, _, body = buildDocument(
                initialDocumentParse(
                    "<https://example.com> <foo@bar.com> <123@bar.com>\n",
                    ParseConfig(markdownBlock=True, markdownInline=False),
                ),
            )
        self.assertEqual(h.findByTag(body, "a"), [])
        self.assertIn("Markup Shorthands: markdown-inline yes", buf.getvalue())

        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            _, _, body = buildDocument(
                nodesFromHtml(
                    "<https://example.com> <foo@bar.com> <123@bar.com>",
                    ParseConfig(markdownInline=True, rawHtml=True),
                ),
            )
        self.assertEqual(h.findByTag(body, "a"), [])
        self.assertNotIn("markdown-inline yes", buf.getvalue())


class TestMarkdownBlockquotes(unittest.TestCase):
    """Covers markdown013 and md-blockquotes001-011."""

    def test_unset_blockquote_warning_and_multiline_tag_exemption(self) -> None:
        # Lone > ending multiline HTML tag or inside multiline autolink must NOT warn
        safeSrc = "<div foo=bar\n></div>\n\n[=an autolink\n> with a > in it=]\n"
        _, safeConsole = _parseMd(safeSrc, blockquotes=True, blockquotesExplicit=False)
        self.assertEqual(safeConsole, "")

        # Real blockquote with unset flag DOES warn
        warnSrc = "> this is a blockquote\n> second line\n"
        _, warnConsole = _parseMd(warnSrc, blockquotes=True, blockquotesExplicit=False)
        self.assertIn("looks like the start of a markdown blockquote", warnConsole)

    def test_nested_blockquotes_lazy_lines_and_multiline_constructs(self) -> None:
        src = textwrap.dedent(
            """\
            > level one
            >> level two
            > lazy level two
            >>> level three
            > lazy level three

            1. > list blockquote line 1
            \t> line 2
            \tlazy line 3
            2. second item

            > <div
            > > multiline tag inside blockquote</div>

            > link [=foo
            > bar=] across lines
            """,
        )
        body, console = _parseMd(src)
        self.assertEqual(console, "")
        topBq = body.firstChildElement()
        assert topBq is not None
        self.assertEqual(topBq.tag, "blockquote")
        # Nested 3 levels deep
        lvl2 = h.findFirstByTag(topBq, "blockquote")
        assert lvl2 is not None
        lvl3 = h.findFirstByTag(lvl2, "blockquote")
        assert lvl3 is not None
        self.assertIn("lazy level three", lvl3.textContent())

        # Blockquote inside list item
        ol = h.findFirstByTag(body, "ol")
        assert ol is not None
        listBq = h.findFirstByTag(ol, "blockquote")
        assert listBq is not None
        self.assertIn("lazy line 3", listBq.textContent())

        # Multiline tag & autolink inside blockquotes parsed cleanly
        self.assertIn("multiline tag inside blockquote", h.findFirstByTag(body, "div").textContent())  # type: ignore[union-attr]
        a = h.findFirstByTag(body, "a")
        assert a is not None
        self.assertEqual(a.bsLt, "foo bar")

    def test_opaque_elements_outside_and_inside_blockquotes(self) -> None:
        # Outside blockquotes: > inside pre/xmp/fence/script/style is literal, no <blockquote>
        outside = textwrap.dedent(
            """\
            <pre>
            > not a bq
            </pre>
            <xmp>
            > not a bq
            </xmp>
            ```
            > not a bq
            ```
            <script>
            > not a bq
            </script>
            <style>
            > not a bq
            </style>
            """,
        )
        bodyOut, consoleOut = _parseMd(outside)
        self.assertEqual(consoleOut, "")
        self.assertEqual(h.findByTag(bodyOut, "blockquote"), [])

        # Inside blockquotes: outer `>` stripped while inner `>` stays literal in opaque elements
        inside = textwrap.dedent(
            """\
            > <pre>
            > > literal in pre
            > </pre>
            >
            > ```
            > > literal in fence
            > ```
            """,
        )
        bodyIn, consoleIn = _parseMd(inside)
        self.assertEqual(consoleIn, "")
        bq = bodyIn.firstChildElement()
        assert bq is not None
        self.assertEqual(bq.tag, "blockquote")
        pres = h.findByTag(bq, "pre")
        self.assertEqual(len(pres), 2)
        self.assertEqual(pres[0].textContent().strip(), "> literal in pre")
        self.assertEqual(pres[1].textContent().strip(), "> literal in fence")

    def test_blockquote_exact_column_errors_and_lazy_boundaries(self) -> None:
        # Exact column reporting inside nested blockquotes (md-blockquotes009)
        errSrc = "> > <span class=a class=a>dup</span>\n> > <b>ok</b> </i>\n"
        _, errConsole = _parseMd(errSrc)
        self.assertIn("LINE 1:19: Attribute 'class' appears twice", errConsole)
        self.assertIn("LINE 2:15: Saw an end tag </i>", errConsole)

        # Lazy continuation boundaries (md-blockquotes010)
        edgeSrc = textwrap.dedent(
            """\
            > <!doctype html>
            > after doctype

            > |foo|'

            > lazy before inline math
            <math data-display="block"><mi>x</mi></math>

            > ends before block math
            <math display="block"><mi>y</mi></math>

            > para before blank
            >
            not lazy after blank

            > > nested para
            > >
            > exits inner, stays in outer

            > ## Heading In Bq ## {#bq-h}
            not lazy after heading

            > ```
            > fenced
            > ```
            not lazy after fence
            """,
        )
        body, console = _parseMd(edgeSrc)
        self.assertIn("Bikeshed markup does not use a doctype", console)
        # Trailing apostrophe after |foo| curlified inside blockquote
        self.assertIn("foo’", body.textContent())
        # Inline math stays inside blockquote, block math sits outside
        bqs = [el for el in body.elementChildren() if el.tag == "blockquote"]
        self.assertIsNotNone(h.findFirstByTag(bqs[2], "math"))
        self.assertIsNone(h.findFirstByTag(bqs[3], "math"))
        # Blank > line broke lazy continuation
        self.assertNotIn("not lazy after blank", bqs[4].textContent())
        # Nested >> exited to outer >
        self.assertIn("exits inner, stays in outer", bqs[5].textContent())
        innerBq = next(c for c in bqs[5].elementChildren() if c.tag == "blockquote")
        self.assertNotIn("exits inner", innerBq.textContent())
        # Heading and fence broke lazy continuation
        self.assertNotIn("not lazy after heading", bqs[6].textContent())
        self.assertNotIn("not lazy after fence", bqs[7].textContent())

    def test_blockquote_mixed_indent_linting_skips_opaque_inner_tabs(self) -> None:
        # Covers md-blockquotes011
        spaceLines = "\n".join(f"    <p>Line {i}</p>" for i in range(20))
        src = (
            f"<div>\n{spaceLines}\n</div>\n\n"
            + "* Item 1:\n"
            + "    > <pre>\n"
            + "\t> tab before > inside pre (lint)\n"
            + "    > \ttab inside pre after > (do NOT lint)\n"
            + "\t> </pre>\n\n"
            + "* Item 2:\n"
            + "    > ```\n"
            + "\t> tab before > inside fence (lint)\n"
            + "    > \ttab inside fence after > (do NOT lint)\n"
            + "\t> ```\n"
        )
        indentInfo = metadata.inferIndent(src)
        self.assertEqual(indentInfo.char, " ")
        checker = IndentChecker(indentChar=" ", opaqueTags=h.DEFAULT_OPAQUE_ELEMENTS)
        _, console = _parseMd(src, indentChecker=checker)
        # Exactly 4 outer-tab lines flagged; the 2 inner-tab lines inside <pre>/fence are ignored
        self.assertEqual(console.count("Line starts with tabs, but document is space-indented"), 4)


if __name__ == "__main__":
    unittest.main()
