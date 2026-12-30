from __future__ import annotations

import io
import pathlib
import tempfile
import textwrap
import unittest

from bikeshed import InputSource, Spec, datablocks, h, retrieve
from bikeshed import messages as m
from bikeshed.h.parser import macros as parserMacros
from bikeshed.h.parser.main import initialDocumentParse
from bikeshed.h.parser.stream import ParseConfig, Stream
from bikeshed.h.parser.treebuilder import buildDocument
from bikeshed.h.tree import Element
from tests.unit.dom_selectors import find, findAll


def _parseDoc(
    src: str,
    *,
    markdownBlock: bool = True,
    markdownBlockquotes: bool = True,
    markdownInline: bool = True,
    markdownEscapes: bool = True,
    macrosInAutolinks: bool = False,
    macros: dict[str, str] | None = None,
    css: bool = True,
    dfn: bool = True,
    idl: bool = True,
    biblio: bool = True,
    indent: int = 4,
    opaqueElements: set[str] | None = None,
) -> tuple[Element, str]:
    cfg = ParseConfig(
        biblio=biblio,
        css=css,
        dfn=dfn,
        idl=idl,
        macrosInAutolinks=macrosInAutolinks,
        markdownBlock=markdownBlock,
        markdownBlockquotes=markdownBlockquotes,
        markdownBlockquotesExplicit=markdownBlockquotes,
        markdownInline=markdownInline,
        markdownEscapes=markdownEscapes,
        indent=indent,
        macros=macros or {},
        opaqueElements=opaqueElements or set(),
    )
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        nodes = initialDocumentParse(src, cfg)
        _, _, body = buildDocument(nodes)
    return body, buf.getvalue()


def _preprocessSpec(bsText: str) -> tuple[Spec, str]:
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        doc = Spec(
            inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
        )
        assert doc.mdBaseline is not None
        doc.mdBaseline.addData("Boilerplate", "omit feedback-header, omit generator, omit document-revision")
        doc.mdBaseline.addData("Repository", "test/test")
        doc.mdBaseline.addData("Date", "1970-01-01")
        doc.preprocess()
    return doc, buf.getvalue()


class TestCharacterEscapes(unittest.TestCase):
    """Covers escapes001."""

    def test_valid_and_invalid_character_references(self) -> None:
        src = textwrap.dedent(
            """\
            Named: &lt;&gt;

            Numeric: &#91;&#93; &#x5b;&#x5d;

            Bikeshed: &bs[;&bs]; &bs<<;a&bs->;b&bs>>;

            BadStd: &#invalid; &#xinvalid; &unknown;
            BadSemi: &#1234 &#x1234 &copy
            BadBs: &bs; &bsfoo; &bs[ unclosed
            """,
        )
        body, console = _parseDoc(src, css=False)
        ps = [p.textContent().strip() for p in h.findByTag(body, "p")]
        self.assertEqual(ps[0], "Named: <>")
        self.assertEqual(ps[1], "Numeric: [] []")
        self.assertEqual(ps[2], "Bikeshed: [] «a→b»")

        for expected in [
            "no decimal digits follow it",
            "no hex digits follow it",
            "'&unknown;' isn't a valid character reference",
            "Char ref '&#1234' didn't end in ;",
            "Char ref '&#x1234' didn't end in ;",
            "Character reference '&copy' didn't end in ;",
            "&bs; isn't a valid Bikeshed character reference",
            "&bsfoo; isn't a valid Bikeshed character reference",
        ]:
            self.assertIn(expected, console)


class TestCommentsDoctypesAttrsAndLines(unittest.TestCase):
    """Covers comments001, parsing001, parsing-links001, doctype001, line-count-001."""

    def test_comments_stripped_in_all_positions(self) -> None:
        src = textwrap.dedent(
            """\
            (before) <!-- (in) --> (after) <b>(el)</b>

            foo
            <!--
            multi
            -->
            bar

            foo<!--
            inline-multi
            -->baz
            """,
        )
        body, console = _parseDoc(src, css=False)
        self.assertEqual(console, "")
        text = body.textContent()
        self.assertIn("(before)  (after) (el)", text)
        self.assertNotIn("(in)", text)
        self.assertNotIn("multi", text)
        self.assertIn("foobaz", text)

    def test_multiline_attributes_and_link_ampersand_escaping(self) -> None:
        # parsing001: multiline attributes on normal, pre-nested, and void elements
        attrSrc = '<p title="one\n\n\t* two\n\n\t">foo</p>\n\n<input title="a\n\n* b\n\nc">\n'
        body, console = _parseDoc(attrSrc, css=False)
        self.assertEqual(console, "")
        p = h.findFirstByTag(body, "p")
        inp = h.findFirstByTag(body, "input")
        assert p is not None and inp is not None
        self.assertIn("* two", p.get("title") or "")
        self.assertIn("* b", inp.get("title") or "")

        # parsing-links001: all escaping styles yield identical URL query string
        linkSrc = textwrap.dedent(
            r"""
            [a](https://example.com/?arg1=foo&amp;arg2=bar)

            [b](https://example.com/?arg1=foo&bs&;arg2=bar)

            [c](https://example.com/?arg1=foo\&arg2=bar)

            [d](https://example.com/?arg1=foo&arg2=bar)

            <a href="https://example.com/?arg1=foo&amp;arg2=bar">e</a>

            <a href="https://example.com/?arg1=foo&bs&;arg2=bar">f</a>

            <a href="https://example.com/?arg1=foo&arg2=bar">g</a>
            """.strip(),
        )
        linkBody, linkConsole = _parseDoc(linkSrc, css=False)
        self.assertEqual(linkConsole, "")
        hrefs = [a.get("href") for a in h.findByTag(linkBody, "a")]
        self.assertEqual(hrefs, ["https://example.com/?arg1=foo&arg2=bar"] * 7)

    def test_raw_svg_cdata_is_literal_text(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            nodes = h.parseRawHTML(
                "<svg><text>before <![CDATA[<g>&amp;\n]]> after</text><circle/></svg>",
                context="included SVG",
            )
        self.assertEqual(buf.getvalue(), "")
        svg = nodes[0]
        assert isinstance(svg, Element)
        text = h.findFirstByTag(svg, "text")
        assert text is not None
        self.assertEqual(text.children, ["before <g>&amp;\n after"])
        self.assertIsNotNone(h.findFirstByTag(svg, "circle"))

    def test_inline_svg_cdata_after_html_integration_point(self) -> None:
        body, console = _parseDoc(
            "<svg><foreignObject><svg><desc><![CDATA[<g>]]></desc></svg></foreignObject></svg>",
            markdownBlock=False,
        )
        self.assertEqual(console, "")
        desc = h.findFirstByTag(body, "desc")
        assert desc is not None
        self.assertEqual(desc.children, ["<g>"])

    def test_cdata_in_html_is_rejected(self) -> None:
        for source in (
            "<div><![CDATA[plain]]></div>",
            "<svg><foreignObject><div><![CDATA[plain]]></div></foreignObject></svg>",
        ):
            with self.subTest(source=source):
                _, console = _parseDoc(source, markdownBlock=False)
                self.assertIn("CDATA sections ('<![CDATA[...]]>') aren't supported in HTML", console)

    def test_unterminated_svg_cdata_reports_its_location(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            h.parseRawHTML("<svg>\n<![CDATA[<g>&abc;", context="included SVG", startLine=7)
        self.assertIn("LINE 8:1 of included SVG: Hit EOF in the middle of a CDATA section.", buf.getvalue())

    def test_doctypes_and_processing_instructions_with_line_tracking(self) -> None:
        src = textwrap.dedent(
            """\
            <!doctype html>

            <!DOCTYPE HTML>

            <!doctype>

            <?xml version="1.0"?>
            <!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">
            <svg width="10" height="10"></svg>

            <!DOCTYPE html
              PUBLIC "-//W3C//DTD HTML 4.01//EN"
              "http://www.w3.org/TR/html4/strict.dtd">

            After multiline doctype: <?pi?>
            """,
        )
        body, console = _parseDoc(src, css=False)
        self.assertIsNotNone(h.findFirstByTag(body, "svg"))
        # Leading <!doctype html> at start of document is allowed; the 3 later HTML doctypes error.
        self.assertEqual(console.count("Bikeshed markup does not use a doctype."), 3)
        self.assertIn("Inline SVG fragments must not include a doctype", console)
        self.assertIn("LINE 7:1: XML Processing Instructions are invalid in HTML.", console)
        self.assertIn("LINE 15:26: XML Processing Instructions are invalid in HTML.", console)

    def test_source_line_numbers_across_multiline_tags_and_emdashes(self) -> None:
        src = (
            "<div\n"
            + ("\n" * 6)
            + "\t></div>\n\n"
            + "'foo'\n\n"
            + "a--\nb--\nc--\n\n"
            + "'baz'\n\n"
            + "Heading {#h}\n=======\n"
            + "'qux'\n"
        )
        body, console = _parseDoc(src)
        self.assertEqual(console, "")
        links = h.findByTag(body, "a")
        self.assertEqual([a.bsLt for a in links], ["foo", "baz", "qux"])
        self.assertEqual([a.lineNumber for a in links], ["10:1", "16:1", "20:1"])


class TestIndentInferenceAndInfoTree(unittest.TestCase):
    """Covers indent001, indent002, indent003."""

    def test_parseInfoTree_indent_detection_and_errors(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            t4 = datablocks.parseInfoTree(
                ["urlPrefix: https://a/", "    type: dfn", "        text: x"],
            )
            t2 = datablocks.parseInfoTree(
                ["urlPrefix: https://b/", "  type: dfn", "    text: y"],
            )
            tTab = datablocks.parseInfoTree(
                ["urlPrefix: https://c/", "\ttype: dfn", "\t\ttext: z"],
            )
            tBase = datablocks.parseInfoTree(
                ["  urlPrefix: https://d/", "      type: dfn", "          text: w"],
            )
            datablocks.parseInfoTree(
                ["urlPrefix: https://bad/", "    type: dfn", "      text: bad4"],
                lineNum=40,
            )
        self.assertEqual(len(t4), 1)
        self.assertEqual(len(t2), 1)
        self.assertEqual(len(tTab), 1)
        self.assertEqual(len(tBase), 1)
        self.assertIn("inconsistent indentation; use tabs or 4 spaces", buf.getvalue())

    def test_spec_indent_inference_space_tab_and_explicit(self) -> None:
        # Space-indented doc (indent001): infers 2-space indent and reports space counts on under-indent
        many2Space = "\n".join(f"  <span>{i}</span>" for i in range(60))
        bsSpace = """<pre class=metadata>
Title: Space Indent
Group: test
Shortname: s-ind
Level: 1
Status: LS
ED: http://example.com/s
Abstract: Test
Editor: Example Editor
Markup Shorthands: markdown yes
</pre>

* under-indented level 1
 one space

* outer
  * under-indented level 2
   three spaces

<div>
""" + many2Space + "\n</div>\n"
        doc, console = _preprocessSpec(bsSpace)
        with doc:
            self.assertEqual(doc.indentInfo.char if doc.indentInfo else None, " ")
            self.assertEqual(doc.indentInfo.size if doc.indentInfo else None, 2)
            self.assertIn("needs 1 indent: 2 spaces", console)
            self.assertIn("needs 2 indents: 4 spaces", console)

        # Tab-indented doc with embedded 2-space <pre> (indent002)
        preLines = "\n".join(f"  line {i}" for i in range(55))
        tabLines = "\n".join(f"\t<span>{i}</span>" for i in range(60))
        bsTab = """<pre class=metadata>
Title: Tab Indent
Group: test
Shortname: t-ind
Level: 1
Status: LS
ED: http://example.com/t
Abstract: Test
Editor: Example Editor
Markup Shorthands: markdown yes
</pre>

* under-indented level 1
  two spaces
* outer
\t* under-indented level 2
\t  tab plus two spaces

<pre>
""" + preLines + "\n</pre>\n<div>\n" + tabLines + "\n</div>\n"
        docTab, consoleTab = _preprocessSpec(bsTab)
        with docTab:
            self.assertEqual(docTab.indentInfo.char if docTab.indentInfo else None, "\t")
            self.assertIn("needs 1 indent: 1 tab", consoleTab)
            self.assertIn("needs 2 indents: 2 tabs", consoleTab)

        # Short doc with explicit Indent: 3 and space-indented metadata (indent003)
        bsShort = """<pre class=metadata>
Title: Short Indent
Group: test
Shortname: short-ind
Level: 1
Status: LS
ED: http://example.com/short
Abstract: Line 1
  Line 2
  Line 3
  Line 4
  Line 5
  Line 6
  Line 7
  Line 8
  Line 9
  Line 10
Editor: Example Editor
Indent: 3
Markup Shorthands: markdown yes
</pre>

* under-indented level 1
  two spaces
* outer
   * under-indented level 2
     five spaces
"""
        docShort, consoleShort = _preprocessSpec(bsShort)
        with docShort:
            self.assertIsNone(docShort.indentInfo.char if docShort.indentInfo else None)
            self.assertIn("needs 1 indent: 1 tab or 3 spaces", consoleShort)
            self.assertIn("needs 2 indents: 2 tabs or 6 spaces", consoleShort)


class TestMacros(unittest.TestCase):
    """Covers macros001, macros002, macros003."""

    def test_text_macros_in_content_and_attributes(self) -> None:
        macros = {
            "FOO": "bar",
            "FOO-BAR": "dashed",
            "-FOOBAR-": "dashed",
            "RFC2119": "(macro)",
            "NESTED": "[FOO]",
            "ESCAPED1": r"\[FOO]",
            "ESCAPED2": "&#x5b;FOO]",
            "HALF1": "[F",
            "HALF2": "OO]",
            "RECUR": "[RECUR]",
            "MUTUAL1": "[MUTUAL2]",
            "MUTUAL2": "[MUTUAL1]",
            "MARKUP": "<em>hi</em>",
            "MARKDOWN": "*foo* `bar`",
            "SPECIALCHARS": "\"'<>",
            "ATTRLIST": 'foo="foo" bar=bar baz',
            "ATTRLISTWITHJUNK": 'foo="foo" <em>bar</em>',
            "NESTEDATTRLIST": '[ATTRLIST] qux="qux"',
        }
        src = textwrap.dedent(
            """\
            <p id=p1 title="[FOO] [Foo] \\[FOO] [FOO?] [NOPE?] [012] [-012] [FOO-BAR] [-FOOBAR-] [RFC2119] [[RFC2119]] [NESTED] [ESCAPED1] [ESCAPED2] [HALF1][HALF2]">[FOO] [Foo] \\[FOO] [FOO?] [NOPE?] [012] [-012] [FOO-BAR] [-FOOBAR-] [RFC2119] [[RFC2119]] [NESTED] [ESCAPED1] [ESCAPED2] [HALF1][HALF2]</p>

            <p id=p2 title="[MARKUP] [MARKDOWN]">[MARKUP] [MARKDOWN]</p>

            <p id=p3 title="[SPECIALCHARS]">[SPECIALCHARS]</p>

            <p id=p4 [ATTRLIST]>attrs</p>

            <p id=p5 [NESTEDATTRLIST]>nested attrs</p>

            <p id=p6 [ATTRLISTWITHJUNK]>junk</p>

            <p id=p7 foo="original" [ATTRLIST]>dup1</p>

            <p id=p8 [ATTRLIST] foo="original">dup2</p>

            <p id=p9 [ATTRLIST] [ATTRLIST]>dup3</p>

            <p id=p10>[UNMATCHED] [RECUR] [MUTUAL1]</p>
            """,
        )
        body, console = _parseDoc(src, macros=macros, css=False)
        p1 = find("#p1", body)
        assert p1 is not None
        # In content, [[RFC2119]] parses into a biblio link whose textContent is "[RFC2119]"
        self.assertEqual(
            p1.textContent(),
            "bar [Foo] [FOO] bar  [012] [-012] dashed dashed (macro) [RFC2119] bar [FOO] [FOO] [FOO]",
        )
        # In attributes, [[RFC2119]] stays literal because markdown/biblio shorthands don't run inside attrs
        self.assertEqual(
            p1.get("title"),
            "bar [Foo] [FOO] bar  [012] [-012] dashed dashed (macro) [[RFC2119]] bar [FOO] [FOO] [FOO]",
        )
        bib = h.findFirstByTag(p1, "a")
        assert bib is not None
        self.assertEqual(bib.get("data-link-type"), "biblio")

        p2 = find("#p2", body)
        assert p2 is not None
        self.assertEqual(h.innerHTML(p2), "<em>hi</em> <em>foo</em> <code>bar</code>")
        self.assertEqual(p2.get("title"), "<em>hi</em> *foo* `bar`")

        p3 = find("#p3", body)
        assert p3 is not None
        self.assertEqual(p3.get("title"), "\"'<>")
        self.assertEqual(p3.textContent(), "\"'<>")

        p4 = find("#p4", body)
        assert p4 is not None
        self.assertEqual((p4.get("foo"), p4.get("bar"), p4.get("baz")), ("foo", "bar", ""))

        p5 = find("#p5", body)
        assert p5 is not None
        self.assertEqual(p5.get("qux"), "qux")
        self.assertEqual(p5.get("foo"), "foo")

        p7 = find("#p7", body)
        assert p7 is not None
        self.assertEqual(p7.get("foo"), "original")

        self.assertIn("Found unmatched text macro [UNMATCHED]", console)
        self.assertIn("recursed more than 10 levels deep", console)
        self.assertIn("found non-attribute content: <em>bar", console)
        self.assertIn("Attribute 'foo', coming from the [ATTRLIST] macro, already exists on the element.", console)
        self.assertIn("Attribute 'foo' appears twice in the tag.", console)

        # Metadata rejects non-all-caps custom macro names
        bsBadMacro = """<pre class=metadata>
Title: Bad Macro
Group: test
Shortname: bad-macro
Level: 1
Status: LS
ED: http://example.com/bad
Abstract: Test
Editor: Example Editor
Text Macro: Foobar invalid
</pre>
"""
        docBad, consoleBad = _preprocessSpec(bsBadMacro)
        with docBad:
            self.assertIn("Text Macro names must be all-caps and alphanumeric. Got 'Foobar'", consoleBad)

    def test_macros_in_opaque_blocks_with_and_without_bs_macros(self) -> None:
        macros = {"REPLACEME": "REPLACED", "NOTAMACRO": "WRONG"}
        src = textwrap.dedent(
            """\
            <pre id=pre1>[NOTAMACRO]</pre>
            <pre id=pre2 bs-macros>[REPLACEME]</pre>
            <script id=s1>var a = [NOTAMACRO];</script>
            <script id=s2 bs-macros>var a = [REPLACEME];</script>
            <style id=st1>.a { content: "[NOTAMACRO]"; }</style>
            <style id=st2 bs-macros>.b { content: "[REPLACEME]"; }</style>
            <xmp id=x1><em>[NOTAMACRO]</em></xmp>
            <xmp id=x2 bs-macros><em>[REPLACEME]</em></xmp>
            """,
        )
        body, console = _parseDoc(src, macros=macros, css=False)
        self.assertEqual(console, "")
        for rawId in ("s1", "st1", "x1"):
            el = find(f"#{rawId}", body)
            assert el is not None
            self.assertIn("[NOTAMACRO]", el.textContent())
        for expId in ("pre2", "s2", "st2", "x2"):
            el = find(f"#{expId}", body)
            assert el is not None
            self.assertIn("REPLACED", el.textContent())

    def test_block_macros_fallbacks_optional_and_recursion(self) -> None:
        macros = {
            "PARA": "A paragraph from block macro.",
            "HEADING": "## Gen Sub ## {#gen-sub}",
            "BULLET": "* Bullet from macro",
            "QUOTE": "> Quote from macro",
            "RULE": "---",
            "NESTED": '<bs-macro name="BULLET"></bs-macro>',
            "RECUR": '<bs-macro name="RECUR"></bs-macro>',
            "EMPTY": "",
        }
        src = textwrap.dedent(
            """\
            [BULLET]

            <bs-macro name="PARA"></bs-macro>

            <bs-macro name="para"></bs-macro>

            <bs-macro name="HEADING"></bs-macro>

            <bs-macro name="BULLET"></bs-macro>

            <bs-macro name="QUOTE"></bs-macro>

            <bs-macro name="RULE"></bs-macro>

            <bs-macro name="NESTED"></bs-macro>

            Para before macro.
            <bs-macro name="BULLET"></bs-macro>

            <bs-macro name="PARA">
            \t<!-- </bs-macro> inside comment -->
            \t</unparsed-ignored>
            </bs-macro>

            <bs-macro name="MISSING_WITH_FALLBACK">
            \tFallback paragraph.

            \t* Fallback item
            </bs-macro>

            <bs-macro name="EMPTY">
            \tFallback for empty string.
            </bs-macro>

            <bs-macro name="MISSING_OPT" optional></bs-macro>

            <bs-macro name="RECUR"></bs-macro>
            """,
        )
        body, console = _parseDoc(src, macros=macros, css=False)
        # Inline [BULLET] is literal `* Bullet from macro` in a <p>, not a <ul>
        self.assertEqual(h.findFirstByTag(body, "p").textContent(), "* Bullet from macro")  # type: ignore[union-attr]
        # Block macros generated h3, blockquote, hr, and multiple uls (BULLET, NESTED, interrupted, fallback)
        h3 = find("#gen-sub", body)
        assert h3 is not None
        self.assertEqual(h3.tag, "h3")
        self.assertIsNotNone(h.findFirstByTag(body, "blockquote"))
        self.assertIsNotNone(h.findFirstByTag(body, "hr"))
        self.assertIn("Fallback paragraph.", body.textContent())
        self.assertIn("Fallback item", body.textContent())
        self.assertIn("Fallback for empty string.", body.textContent())
        # Ignored fallback didn't trigger unparsed-end-tag error; recursive macro DID error
        self.assertNotIn("unparsed-ignored", console)
        self.assertNotIn("MISSING_OPT", console)
        self.assertIn("recursed", console)

    def test_bs_macro_skips_custom_and_attr_opaque_elements(self) -> None:
        src = textwrap.dedent(
            """\
            <bs-macro name="OK">
            <my-opaque></bs-macro></my-opaque>
            </bs-macro>

            <bs-macro name="OK">
            <div bs-opaque><div>nested</div></bs-macro></div>
            </bs-macro>

            <bs-macro name="OK">
            <div data-opaque></bs-macro></div>
            </bs-macro>

            <bs-macro name="OK">
            <div title="bs-opaque">ok</div>
            <br bs-opaque>
            </bs-macro>
            """,
        )
        body, console = _parseDoc(src, macros={"OK": "expanded"}, opaqueElements={"my-opaque"}, css=False)
        self.assertEqual(console, "")
        self.assertEqual([p.textContent().strip() for p in h.findByTag(body, "p")], ["expanded"] * 4)

    def test_macro_expanded_opaque_elements_preserve_opacity(self) -> None:
        macros = {
            "PRE": "<pre id=m-pre>it's *not* bold</pre>",
            "OPAQUE": "<div id=m-op bs-opaque>don't *not* bold</div>",
            "CUSTOM": "<my-opaque id=m-custom>can't</my-opaque>",
            "CODE": "`won't`",
            "OPENPRE": "<pre id=m-open>open's",
            "MULTIPRE": "<pre id=m-multi>line1\n    it's</pre>",
        }
        src = textwrap.dedent(
            """\
            Before it's [PRE] and after it's.

            Inline <bs-macro name="PRE"></bs-macro> then it's.

            [OPAQUE] and [CUSTOM] and [CODE] and it's.

            Start [OPENPRE] still's</pre> done it's.

            Fallback <bs-macro name="MISSING"><pre id=m-fb>fallback's</pre></bs-macro> after it's.

            * [MULTIPRE]

            {{Foo|it's}}
            """,
        )
        body, console = _parseDoc(src, macros=macros, css=False, opaqueElements={"my-opaque"})
        self.assertEqual(console, "")
        pres = findAll("#m-pre", body)
        self.assertEqual([el.textContent() for el in pres], ["it's *not* bold", "it's *not* bold"])
        for el in pres:
            self.assertEqual(h.findByTag(el, "em"), [])
        op = find("#m-op", body)
        assert op is not None
        self.assertEqual(op.textContent(), "don't *not* bold")
        self.assertEqual(h.findByTag(op, "em"), [])
        custom = find("#m-custom", body)
        assert custom is not None
        self.assertEqual(custom.textContent(), "can't")
        code = h.findFirstByTag(body, "code")
        assert code is not None
        self.assertEqual(code.textContent(), "won't")
        openPre = find("#m-open", body)
        assert openPre is not None
        self.assertEqual(openPre.textContent(), "open's still's")
        fb = find("#m-fb", body)
        assert fb is not None
        self.assertEqual(fb.textContent(), "fallback's")
        multi = find("#m-multi", body)
        assert multi is not None
        self.assertEqual(multi.textContent(), "line1\n    it's")
        # Surrounding prose outside opaque regions still curlifies.
        text = body.textContent()
        self.assertIn("Before it’s", text)
        self.assertIn("and after it’s.", text)
        self.assertIn("then it’s.", text)
        self.assertIn("done it’s.", text)
        self.assertIn("after it’s.", text)

        # Custom `opaqueElements={"code"}` also protects 5-node `<code><a>...</a></code>` fast path.
        bodyCodeOp, consoleCodeOp = _parseDoc("{{Foo|it's}} and it's", css=False, opaqueElements={"code"})
        self.assertEqual(consoleCodeOp, "")
        idlCode = h.findFirstByTag(bodyCodeOp, "code")
        assert idlCode is not None
        self.assertEqual(idlCode.textContent(), "it's")
        self.assertIn("and it’s", bodyCodeOp.textContent())

    def test_macros_inside_opaque_elements_inherit_opacity(self) -> None:
        macros = {
            "PLAIN": "it's *bold* [=dfn=] {{IDL}} 'prop' [text](https://example.com) \\*",
            "NESTED": "[PLAIN]",
            "WITHTAGS": "<b>it's</b> <pre>inner's</pre> still's *raw*",
            "PROD": "<<foo>> | 'it's'",
            "BSM": '<bs-macro name="PLAIN"></bs-macro>',
        }
        src = textwrap.dedent(
            """\
            <pre id=p1>[PLAIN]</pre>

            <pre id=p2>[NESTED]</pre>

            <div id=d1 bs-opaque>[PLAIN]</div>

            <my-opaque id=c1>[PLAIN]</my-opaque>

            <pre id=p3>[WITHTAGS]</pre>

            <pre id=p4 class=prod>[PROD]</pre>

            <pre id=p5>[BSM]</pre>

            Outside [PLAIN]
            """,
        )
        body, console = _parseDoc(src, macros=macros, css=True, opaqueElements={"my-opaque"})
        self.assertEqual(console, "")
        expectedPlain = "it's *bold* [=dfn=] {{IDL}} 'prop' [text](https://example.com) \\*"
        for elId in ("p1", "p2", "d1", "c1"):
            el = find(f"#{elId}", body)
            assert el is not None
            self.assertEqual(el.textContent(), expectedPlain)
            self.assertEqual(h.findByTag(el, "a"), [])
            self.assertEqual(h.findByTag(el, "em"), [])
            self.assertEqual(h.findByTag(el, "code"), [])

        p3 = find("#p3", body)
        assert p3 is not None
        self.assertEqual(p3.textContent(), "it's inner's still's *raw*")
        self.assertEqual(len(h.findByTag(p3, "b")), 1)
        self.assertEqual(h.findByTag(p3, "em"), [])

        p4 = find("#p4", body)
        assert p4 is not None
        self.assertEqual(p4.textContent(), "<foo> | 'it's'")
        p4Links = [(a.get("data-link-type"), a.textContent()) for a in h.findByTag(p4, "a")]
        self.assertEqual(p4Links, [("type", "<foo>"), ("grammar", "|")])

        p5 = find("#p5", body)
        assert p5 is not None
        self.assertEqual(len(h.findByTag(p5, "bs-macro")), 1)
        self.assertEqual(p5.textContent(), "")

        # Outside opaque elements, the same macro still parses inline markup and curlifies normally.
        outsideP = h.findByTag(body, "p")[-1]
        self.assertIn("Outside it’s", outsideP.textContent())
        self.assertEqual(len(h.findByTag(outsideP, "em")), 1)
        self.assertGreaterEqual(len(h.findByTag(outsideP, "a")), 3)

    def test_isMacroStart_and_uppercase_macro_storage(self) -> None:
        for ch in ("A", "Z", "0", "9", "-"):
            self.assertTrue(parserMacros.isMacroStart(Stream(ch, ParseConfig()), 0), ch)
        for ch in ("a", "z", "É", "é", "\u0660", "=", "[", ""):
            self.assertFalse(parserMacros.isMacroStart(Stream(ch, ParseConfig()), 0), ch)

        # In opaque blocks, `\[LOWER]` doesn't trigger macro-escape stripping, while `\[UPPER]` does.
        body, console = _parseDoc(r"<pre id=p>\[foo] \[FOO]</pre>", macros={"FOO": "bar"}, css=False)
        self.assertEqual(console, "")
        p = find("#p", body)
        assert p is not None
        self.assertEqual(p.textContent(), r"\[foo] [FOO]")

        # Spec metadata canonicalizes all built-in and custom macro keys to uppercase.
        bsText = """<pre class=metadata>
Title: Macro Case
Group: test
Shortname: macro-case
Level: 1
Status: LS
ED: http://example.com/macro-case
Abstract: Test
Editor: Example Editor
Text Macro: CUSTOM-1 value1
</pre>

<p id=out>[TITLE] / [SHORTNAME] / [CUSTOM-1]</p>
"""
        doc, specConsole = _preprocessSpec(bsText)
        self.assertEqual(specConsole, "")
        with doc:
            self.assertTrue(all(k == k.upper() for k in doc.macros))
            self.assertEqual(doc.macros["TITLE"], "Macro Case")
            self.assertEqual(doc.macros["SHORTNAME"], "macro-case")
            self.assertEqual(doc.macros["CUSTOM-1"], "value1")
            out = find("#out", doc)
            assert out is not None
            self.assertEqual(out.textContent(), "Macro Case / macro-case / value1")

    def test_replaceMacrosInText_does_not_leak_entities_in_raw_or_autolink_contexts(self) -> None:
        src = textwrap.dedent(
            r"""
            <div>
            <script id=s bs-macros>const a = "\[FOO] [[RFC2119]] [FOO] [NOPE]";</script>
            <style id=st bs-macros>.a[data-x="\[FOO] [FOO]"] {}</style>
            <xmp id=x bs-macros>\[FOO] [[RFC2119]] [FOO]</xmp>
            <div id=d data-val="\[FOO] [[RFC2119]] [FOO] [NOPE]"></div>
            <p id=al>[=\[FOO]=] [=[FOO]=] [[RFC2119]]</p>
            </div>
            """,
        )
        body, console = _parseDoc(src, macros={"FOO": "bar"}, macrosInAutolinks=True, css=False)
        self.assertIn("Found unmatched text macro [NOPE]", console)
        serialized = h.outerHTML(body)
        self.assertNotIn("&#91;", serialized)
        self.assertNotIn("&#93;", serialized)

        script = find("#s", body)
        style = find("#st", body)
        xmp = find("#x", body)
        div = find("#d", body)
        p = find("#al", body)
        assert script is not None and style is not None and xmp is not None and div is not None and p is not None

        self.assertEqual(script.textContent(), 'const a = "[FOO] [[RFC2119]] bar [NOPE]";')
        self.assertEqual(style.textContent(), '.a[data-x="[FOO] bar"] {}')
        self.assertEqual(xmp.textContent(), "[FOO] [[RFC2119]] bar")
        self.assertEqual(div.get("data-val"), "[FOO] [[RFC2119]] bar [NOPE]")
        links = findAll("a", p)
        self.assertEqual([a.bsLt for a in links], ["[FOO]", "bar", "RFC2119"])
        self.assertEqual(links[2].textContent(), "[RFC2119]")

        # Verify biblio parser emits literal `[SPEC]` text rather than `&#91;SPEC]`.
        biblioNodes = list(h.nodesFromHtml("[[RFC2119]]", ParseConfig(biblio=True)))
        self.assertNotIn("&#91;", h.strFromNodes(biblioNodes))
        self.assertIn("[RFC2119]", h.strFromNodes(biblioNodes))

    def test_metadata_nodeMacros_single_parse_fallback_and_cloning(self) -> None:
        bsText = textwrap.dedent(
            """\
            <pre class=metadata>
            Title: Two's <code>volatile</code> \\[SPEC]
            Group: test
            Shortname: node-macros
            Level: 1
            Status: LS
            ED: http://example.com/node-macros
            Editor: Example Editor
            Text Macro: EXTRA expanded
            Abstract:
                Intro with [[RFC2119]] and [EXTRA] and <em>emph</em>.
            Status Text:
                Status citing [[RFC2119]] with [EXTRA].
            Warning: Custom
            Custom Warning Title: Custom <code>Warn</code>
            Custom Warning Text:
                Warning body with [[RFC2119]] and [EXTRA].
            </pre>

            <p id=t1>[TITLE]</p>
            <p id=t2>[SPECTITLE]</p>
            <p id=t3>[SPECTITLE]</p>
            <p id=attr data-title="[TITLE]"></p>
            <div id=a1>[ABSTRACT]</div>
            <div id=a2><bs-macro name="ABSTRACT"></bs-macro></div>
            """,
        )
        doc, console = _preprocessSpec(bsText)
        self.assertEqual(console, "")
        with doc:
            # TITLE eagerly stores tag-stripped text with curlified apostrophe; other HTML-bearing
            # metadata macros keep their original raw text as fallback in `doc.macros`.
            self.assertEqual(doc.macros["TITLE"], "Two’s volatile [SPEC]")
            self.assertEqual(doc.macros["SPECTITLE"], r"Two's <code>volatile</code> \[SPEC]")
            self.assertIn("[[RFC2119]]", doc.macros["ABSTRACT"])
            self.assertIn("[[RFC2119]]", doc.macros["STATUSTEXT"])
            self.assertEqual(doc.macros["CUSTOMWARNINGTITLE"], "Custom <code>Warn</code>")
            self.assertIn("[[RFC2119]]", doc.macros["CUSTOMWARNINGTEXT"])

            # Pre-parsed nodeMacros exist for all HTML-bearing metadata fields.
            for name in ("TITLE", "SPECTITLE", "ABSTRACT", "STATUSTEXT", "CUSTOMWARNINGTITLE", "CUSTOMWARNINGTEXT"):
                self.assertIn(name, doc.nodeMacros)

            titleEl = find("title", doc)
            h1El = find("h1#title", doc)
            t1 = find("#t1", doc)
            t2 = find("#t2", doc)
            t3 = find("#t3", doc)
            attrP = find("#attr", doc)
            a1 = find("#a1", doc)
            a2 = find("#a2", doc)
            assert (
                titleEl is not None
                and h1El is not None
                and t1 is not None
                and t2 is not None
                and t3 is not None
                and attrP is not None
                and a1 is not None
                and a2 is not None
            )
            self.assertEqual(titleEl.get("bs-title-contents"), "Two’s volatile [SPEC]")
            serializedDoc = doc.serialize()
            assert serializedDoc is not None
            self.assertIn("<title>Two’s volatile [SPEC]</title>", serializedDoc)
            self.assertEqual(h1El.textContent(), "Two’s volatile [SPEC]")
            self.assertEqual(t1.textContent(), "Two’s volatile [SPEC]")
            self.assertEqual(attrP.get("data-title"), "Two’s volatile [SPEC]")
            # Repeated injection of SPECTITLE / ABSTRACT clones distinct Element instances.
            self.assertEqual(len(h.findByTag(t2, "code")), 1)
            self.assertEqual(len(h.findByTag(t3, "code")), 1)
            self.assertIsNot(h.findByTag(t2, "code")[0], h.findByTag(t3, "code")[0])
            self.assertEqual(a1.textContent().strip(), "Intro with [RFC2119] and expanded and emph.")
            self.assertEqual(a2.textContent().strip(), "Intro with [RFC2119] and expanded and emph.")
            self.assertIsNot(h.findByTag(a1, "em")[0], h.findByTag(a2, "em")[0])

    def test_metadata_nodeMacros_report_errors_once_and_respect_overrides(self) -> None:
        bsErrText = textwrap.dedent(
            """\
            <pre class=metadata>
            Title: Error Once
            Group: test
            Shortname: error-once
            Level: 1
            Status: LS
            ED: http://example.com/error-once
            Editor: Example Editor
            Abstract: Broken </a> and [MISSING]
            Status Text: <strong>Unclosed strong
            </pre>

            <p>Body [ABSTRACT]
            """,
        )
        doc, console = _preprocessSpec(bsErrText)
        with doc:
            self.assertEqual(console.count("Saw an end tag </a>"), 1, console)
            self.assertEqual(console.count("Found unmatched text macro [MISSING]"), 1, console)
            self.assertEqual(console.count("<strong> element was still open"), 1, console)

        # Custom `Text Macro: ABSTRACT` overrides built-in `nodeMacros["ABSTRACT"]`.
        bsCustomOverride = textwrap.dedent(
            """\
            <pre class=metadata>
            Title: Override Test
            Group: test
            Shortname: override-test
            Level: 1
            Status: LS
            ED: http://example.com/override-test
            Editor: Example Editor
            Abstract: Original abstract
            Text Macro: ABSTRACT Custom abstract
            </pre>

            <p id=out>[ABSTRACT]</p>
            """,
        )
        doc2, console2 = _preprocessSpec(bsCustomOverride)
        self.assertEqual(console2, "")
        with doc2:
            self.assertNotIn("ABSTRACT", doc2.nodeMacros)
            out = find("#out", doc2)
            assert out is not None
            self.assertEqual(out.textContent(), "Custom abstract")

        # Local `<pre class=include>` macro override shadows `nodeMacros["TITLE"]`.
        with tempfile.TemporaryDirectory() as tmpdir:
            incPath = pathlib.Path(tmpdir) / "inc.bs"
            incPath.write_text("<p id=inc-out>[TITLE]</p>\n", encoding="utf-8")
            bsPath = pathlib.Path(tmpdir) / "spec.bs"
            bsPath.write_text(
                textwrap.dedent(
                    """\
                    <pre class=metadata>
                    Title: Outer Spec
                    Group: test
                    Shortname: inc-override
                    Level: 1
                    Status: LS
                    ED: http://example.com/inc-override
                    Editor: Example Editor
                    Abstract: Test
                    </pre>

                    <pre class=include>
                    path: inc.bs
                    macros:
                        TITLE: Local Include Title
                    </pre>
                    """,
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
                doc3 = Spec(
                    inputFilename=str(bsPath),
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                )
                doc3.preprocess()
            self.assertEqual(buf.getvalue(), "")
            with doc3:
                incOut = find("#inc-out", doc3)
                assert incOut is not None
                self.assertEqual(incOut.textContent(), "Local Include Title")

    def test_bs_no_macros_disables_macros_in_subtree(self) -> None:
        # Regression test for #2931: `bs-no-macros` / `data-no-macros` disables macro expansion
        # across a subtree (including `<pre>`, LaTeX `\[...\]`, `<bs-macro>`, attributes,
        # `macros-in-autolinks`, blockquotes, and `<pre class=include>`), while `bs-macros` on a
        # descendant re-enables macros.
        macros = {"FOO": "expanded", "ATTRS": 'data-x="1"'}
        src = textwrap.dedent(
            """\
            <p id=before>[FOO]</p>
            <div id=nomac bs-no-macros>
                <p id=p-text>[FOO] [UNKNOWN] [FOO?]</p>
                <span id=p-attr title="[FOO]">attr</span>
                <p id=p-auto>[=[FOO]=] '[FOO]' ''bar/[FOO]''</p>
                <bs-macro name="FOO">raw-fallback</bs-macro>
                <span id=re-on bs-macros title="[FOO]">[FOO] <em id=re-off bs-no-macros title="[FOO]">[FOO]</em></span>
            </div>
            <span id=self-nomac title="[FOO]" bs-no-macros>[FOO]</span>
            <img id=void-nomac bs-no-macros alt="[FOO]">
            <div id=opaque-nomac bs-opaque bs-no-macros>[FOO] \\[FOO\\] [UNKNOWN]</div>
            <div id=data-nomac data-no-macros>[FOO]</div>
            <pre id=pre-plain>[FOO]</pre>
            <pre id=pre-nomac bs-no-macros>[FOO] \\[FOO\\] [UNKNOWN]</pre>
            <div id=bq-nomac bs-no-macros>
            > [FOO]
            </div>
            <p id=after>[FOO]</p>
            """,
        )
        body, console = _parseDoc(
            src,
            macros=macros,
            macrosInAutolinks=True,
        )
        self.assertEqual(console, "")

        before = find("#before", body)
        after = find("#after", body)
        assert before is not None and after is not None
        self.assertEqual(before.textContent(), "expanded")
        self.assertEqual(after.textContent(), "expanded")

        pText = find("#p-text", body)
        assert pText is not None
        self.assertEqual(pText.textContent(), "[FOO] [UNKNOWN] [FOO?]")

        opaqueNomac = find("#opaque-nomac", body)
        assert opaqueNomac is not None
        self.assertEqual(opaqueNomac.textContent(), "[FOO] \\[FOO\\] [UNKNOWN]")

        pAttr = find("#p-attr", body)
        assert pAttr is not None
        self.assertEqual(pAttr.get("title"), "[FOO]")

        pAuto = find("#p-auto", body)
        assert pAuto is not None
        self.assertEqual([el.bsLt for el in findAll("a, bs-link", pAuto)], ["[FOO]", "[FOO]", "[FOO]"])

        # `<bs-macro>` was left unexpanded inside `bs-no-macros`.
        bsMacro = find("#nomac bs-macro", body)
        assert bsMacro is not None
        self.assertEqual(bsMacro.textContent(), "raw-fallback")

        # Nested `bs-macros` re-enables macros, and nested `bs-no-macros` turns them off again
        # (including on the element's own attributes and on void elements).
        reOn = find("#re-on", body)
        reOff = find("#re-off", body)
        selfNomac = find("#self-nomac", body)
        voidNomac = find("#void-nomac", body)
        assert reOn is not None and reOff is not None and selfNomac is not None and voidNomac is not None
        self.assertEqual(reOn.textContent(), "expanded [FOO]")
        self.assertEqual(reOn.get("title"), "expanded")
        self.assertEqual(reOff.textContent(), "[FOO]")
        self.assertEqual(reOff.get("title"), "[FOO]")
        self.assertEqual(selfNomac.textContent(), "[FOO]")
        self.assertEqual(selfNomac.get("title"), "[FOO]")
        self.assertEqual(voidNomac.get("alt"), "[FOO]")

        dataNomac = find("#data-nomac", body)
        assert dataNomac is not None
        self.assertEqual(dataNomac.textContent(), "[FOO]")

        prePlain = find("#pre-plain", body)
        preNomac = find("#pre-nomac", body)
        assert prePlain is not None and preNomac is not None
        self.assertEqual(prePlain.textContent(), "expanded")
        self.assertEqual(preNomac.textContent(), "[FOO] \\[FOO\\] [UNKNOWN]")

        bqNomac = find("#bq-nomac blockquote", body)
        assert bqNomac is not None
        self.assertEqual(bqNomac.textContent().strip(), "[FOO]")

        # `bs-no-macros` and `data-no-macros` are internal bs-* attrs and never serialized to HTML.
        serialized = h.outerHTML(body)
        self.assertNotIn("bs-no-macros", serialized)
        self.assertNotIn("data-no-macros", serialized)

        # `<pre class=include>` honors `bs-no-macros` on itself or an ancestor, propagating to nested includes
        # while respecting descendant `bs-macros` overrides.
        with tempfile.TemporaryDirectory() as tmpdir:
            nestedPath = pathlib.Path(tmpdir) / "nested.bs"
            nestedPath.write_text("<p class=nested-inc>[TITLE]</p>\n", encoding="utf-8")
            incPath = pathlib.Path(tmpdir) / "inc.bs"
            incPath.write_text(
                "<p id=outer-inc>[TITLE] \\[A\\]</p>\n"
                + "<pre class=include>\npath: nested.bs\n</pre>\n"
                + "<div id=nested-re-on bs-macros>\n<pre class=include>\npath: nested.bs\n</pre>\n</div>\n",
                encoding="utf-8",
            )
            bsPath = pathlib.Path(tmpdir) / "spec.bs"
            bsPath.write_text(
                textwrap.dedent(
                    """\
                    <pre class=metadata>
                    Title: Include No-Macros Spec
                    Group: test
                    Shortname: inc-nomac
                    Level: 1
                    Status: LS
                    ED: http://example.com/inc-nomac
                    Editor: Example Editor
                    Abstract: Test
                    </pre>

                    <pre class=include bs-no-macros>
                    path: inc.bs
                    </pre>
                    """,
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
                docInc = Spec(
                    inputFilename=str(bsPath),
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                )
                docInc.preprocess()
            self.assertEqual(buf.getvalue(), "")
            with docInc:
                outerInc = find("#outer-inc", docInc)
                nestedEls = findAll(".nested-inc", docInc)
                assert outerInc is not None
                self.assertEqual(outerInc.textContent(), "[TITLE] \\[A\\]")
                self.assertEqual([el.textContent() for el in nestedEls], ["[TITLE]", "Include No-Macros Spec"])


class TestLinkShorthands(unittest.TestCase):
    """Covers link-shorthands002, 003, 004."""

    def test_macros_in_autolinks_enabled_vs_disabled(self) -> None:
        src = "[=[MACRO]=] '[MACRO]' ''foo/[MACRO]'' {{[MACRO]}}"
        bodyOn, consoleOn = _parseDoc(src, macros={"MACRO": "test"}, macrosInAutolinks=True)
        self.assertEqual(consoleOn, "")
        onLts = [el.bsLt for el in findAll("a, bs-link", bodyOn)]
        self.assertEqual(onLts, ["test", "test", "test", "test"])

        bodyOff, consoleOff = _parseDoc(src, macros={"MACRO": "test"}, macrosInAutolinks=False)
        self.assertEqual(consoleOff, "")
        offLts = [el.bsLt for el in findAll("a, bs-link", bodyOff)]
        self.assertEqual(offLts, ["[MACRO]", "[MACRO]", "[MACRO]", "[MACRO]"])

    def test_autolink_literal_data_vs_display_html_and_escaped_lt_warning(self) -> None:
        src = textwrap.dedent(
            """\
            [=foo a <bar>=]

            [=foo a <bar>|foo a <i>&lt;bar></i>=]

            {{iterable<Foo>}}

            {{iterable<Foo>|iterable&lt;<i>Foo</i>>}}

            ''foo <bar>!!value''

            ''foo/foo <bar>''

            ''foo/foo &lt;bar>''
            """,
        )
        body, console = _parseDoc(src)
        links = findAll("a, bs-link", body)
        self.assertEqual(links[0].bsLt, "foo a <bar>")
        self.assertEqual(links[0].textContent(), "foo a <bar>")
        self.assertEqual(links[1].bsLt, "foo a <bar>")
        self.assertEqual(h.innerHTML(links[1]), "foo a <i>&lt;bar&gt;</i>")
        self.assertEqual(links[2].bsLt, "iterable<Foo>")
        self.assertEqual(links[3].bsLt, "iterable<Foo>")
        self.assertEqual(h.innerHTML(links[3]), "iterable&lt;<i>Foo</i>&gt;")
        self.assertEqual(links[4].bsLt, "foo <bar>")
        self.assertEqual(links[5].bsLt, "foo <bar>")
        self.assertIn("is using an escaped < or > in its value", console)


if __name__ == "__main__":
    unittest.main()
