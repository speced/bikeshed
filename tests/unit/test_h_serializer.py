from __future__ import annotations

import collections.abc
import io
import textwrap
import unittest

from bikeshed import messages as m
from bikeshed.h.dom import E
from bikeshed.h.parser.main import initialDocumentParse
from bikeshed.h.parser.stream import ParseConfig
from bikeshed.h.parser.treebuilder import buildDocument
from bikeshed.h.serializer import Serializer
from bikeshed.h.tree import Element


def _serialize(
    bodyChildren: collections.abc.Sequence[Element | str],
    *,
    headChildren: collections.abc.Sequence[Element | str] | None = None,
    opaqueElements: list[str] | None = None,
    blockElements: list[str] | None = None,
) -> str:
    root = Element("html")
    head = Element("head")
    body = Element("body")
    if headChildren:
        head.appendChild(*headChildren, allowEmpty=True)
    body.appendChild(*bodyChildren, allowEmpty=True)
    root.appendChild(head, body)
    return Serializer(opaqueElements or [], blockElements or []).serialize(root)


class TestSerializer(unittest.TestCase):
    def test_basic_document_doctype_and_omitted_end_tags(self) -> None:
        out = _serialize([E.p("Hello, world!")], headChildren=[E.meta({"charset": "utf-8"})])
        self.assertTrue(out.startswith("<!doctype html><html>"))
        self.assertIn('<meta charset="utf-8">', out)
        self.assertIn("<p>Hello, world!</p>", out)
        # <html>, <head>, <body> omit closing tags
        self.assertNotIn("</body>", out)
        self.assertNotIn("</html>", out)
        self.assertNotIn("</head>", out)

    def test_attr_sorting_escaping_boolean_and_bs_omission(self) -> None:
        # 0 attrs, 1 attr (+ class before/after), 2 attrs, 3+ attrs (+ class), boolean attr, bs-* omitted
        els = [
            E.div({"a": "1", "class": "b a"}),
            E.div({"z": "1", "class": "only"}),
            E.div({"b": "2", "a": "1"}),
            E.div(
                {"z": "3", "a": "1", "m": "2", "class": "c2 c1", "disabled": "", "bs-lt": "secret", "bs-custom": "x"},
            ),
            E.div({"class": "", "data-q": """a&b'c"d"""}),
        ]
        out = _serialize(els)
        self.assertIn('<div a="1" class="a b"></div>', out)
        self.assertIn('<div class="only" z="1"></div>', out)
        self.assertIn('<div a="1" b="2"></div>', out)
        self.assertIn('<div a="1" class="c1 c2" disabled m="2" z="3"></div>', out)
        self.assertIn('<div class data-q="a&amp;b&apos;c&quot;d"></div>', out)
        self.assertNotIn("bs-lt", out)
        self.assertNotIn("bs-custom", out)

    def test_svg_case_preservation(self) -> None:
        svg = E.svg({"viewbox": "0 0 10 10", "clippath": "url(#c)"}, E.clippath({"id": "c"}))
        out = _serialize([svg])
        self.assertIn('<svg clipPath="url(#c)" viewBox="0 0 10 10">', out)
        self.assertIn('<clipPath id="c"></clipPath>', out)

    def test_bs_wrapper_elements_omit_tags(self) -> None:
        out = _serialize(
            [
                E.p("before ", E.inline("in-", E.em("line")), " after"),
                E.block(E.p("inside block")),
            ],
        )
        self.assertNotIn("bs-inline", out)
        self.assertNotIn("bs-block", out)
        self.assertIn("<p>before in-<em>line</em> after</p>", out)
        self.assertIn("<p>inside block</p>", out)

    def test_raw_elements_and_title_contents(self) -> None:
        out = _serialize(
            [
                E.script("if (a < b && c > d) {}"),
                E.script({"src": "app.js"}, "ignored?"),
                E.style("a > b { content: '&'; }"),
            ],
            headChildren=[
                E.title({"bs-title-contents": "Raw &amp; <em>Title</em>"}, "ignored"),
            ],
        )
        self.assertIn("<script>if (a < b && c > d) {}</script>", out)
        self.assertIn('<script src="app.js"></script>', out)
        self.assertIn("<style>a > b { content: '&'; }</style>", out)
        self.assertIn("<title>Raw &amp; <em>Title</em></title>", out)

        # Element child inside a CDATA raw element raises an exception
        badScript = E.script(E.span("bad"))
        with self.assertRaises(Exception):
            _serialize([badScript])

    def test_dt_dd_conditional_end_tag_omission(self) -> None:
        # <dt>/<dd> omit end tag before another <dt>/<dd> or end of parent,
        # emit </dd> before a non-dt/dd block sibling (like <div>),
        # and emit </dt> / </dd> before inline elements or trailing text.
        dl1 = E.dl(E.dt("Term"), E.dd("Def 1"), E.div(E.p("Extra")), E.dt("Term 2"), E.dd(E.p("Block def")))
        out1 = _serialize([dl1])
        self.assertNotIn("</dt>", out1)
        self.assertIn("<dd>Def 1</dd>", out1)
        self.assertIn("<p>Block def</p>\n  </dl>", out1)

        dl2 = E.dl(E.dt("before inline"), E.span("inline"), E.dd("before text"), "trailing text")
        out2 = _serialize([dl2])
        self.assertIn("<dt>before inline</dt>", out2)
        self.assertIn("<dd>before text</dd>", out2)

    def test_comments_stripped_and_custom_block_elements(self) -> None:
        src = textwrap.dedent(
            """\
            <div><!-- comment only -->   </div>
            <p>before <!-- c1 --><b>bold</b><!-- c2 --> after</p>
            <dl>
             <dt>term</dt><!-- comment between dt and dd -->
             <dd>def</dd>
            </dl>
            <p>Has <custom-inline>inline</custom-inline> here.</p>
            <custom-block>Block with <span>inline</span></custom-block>
            <custom-opaque>
              keep   spaces
              <span>and &amp; &lt;tags></span>
            </custom-opaque>
            <xmp>raw <b>xmp</b> & text</xmp>
            """,
        )
        cfg = ParseConfig(
            opaqueElements={"custom-opaque"},
            blockElements={"custom-block"},
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            nodes = initialDocumentParse(src, cfg)
            _, _, body = buildDocument(nodes)
        out = _serialize(body.children, opaqueElements=["custom-opaque"], blockElements=["custom-block"])
        self.assertIn("<div></div>", out)
        self.assertIn("<p>before <b>bold</b> after</p>", out)
        self.assertNotIn("</dt>", out)
        self.assertIn("<p>Has <custom-inline>inline</custom-inline> here.</p>", out)
        self.assertIn("\n  <custom-block>Block with <span>inline</span></custom-block>", out)
        self.assertIn("<custom-opaque>\n  keep   spaces\n  <span>and &amp; &lt;tags></span>\n</custom-opaque>", out)
        self.assertIn("<pre>raw &lt;b>xmp&lt;/b> &amp; text</pre>", out)

    def test_math_inline_vs_block(self) -> None:
        # Covers math001: parser classification + serializer formatting
        src = textwrap.dedent(
            """\
            <math><mi>x</mi><mo>=</mo><mn>1</mn></math> starts a paragraph by default.

            Paragraph continued by
            <math><mi>y</mi></math> on the next line.

            <math display=inline><mi>a</mi><mo>+</mo><mi>b</mi></math> starts a paragraph when inline.

            <math display=block><mi>E</mi><mo>=</mo><mi>m</mi><msup><mi>c</mi><mn>2</mn></msup></math>

            Paragraph interrupted by block math:
            <math display=block><mi>k</mi></math>

            <div>Inline container with <math><mi>x</mi></math> and <math display=inline><mi>y</mi></math> stays inline.</div>

            <div>Mixed container with <math display=block><mi>z</mi></math> splits into blocks.</div>
            """,
        )
        cfg = ParseConfig(markdownBlock=True, markdownInline=True)
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            nodes = initialDocumentParse(src, cfg)
            _, _, body = buildDocument(nodes)
        self.assertEqual(buf.getvalue(), "")
        out = _serialize(body.children)
        self.assertIn("<p><math><mi>x</mi><mo>=</mo><mn>1</mn></math> starts a paragraph by default.</p>", out)
        self.assertIn("<p>Paragraph continued by\n<math><mi>y</mi></math> on the next line.</p>", out)
        self.assertIn('<p><math display="inline"><mi>a</mi><mo>+</mo><mi>b</mi></math> starts a paragraph', out)
        self.assertIn('<math display="block">\n   <mi>E</mi>\n   <mo>=</mo>', out)
        self.assertIn(
            '<p>Paragraph interrupted by block math:</p>\n  <math display="block">\n   <mi>k</mi>\n  </math>',
            out,
        )
        self.assertIn(
            '<div>Inline container with <math><mi>x</mi></math> and <math display="inline"><mi>y</mi></math> stays inline.</div>',
            out,
        )
        self.assertIn(
            '<div>\n   Mixed container with \n   <math display="block">\n    <mi>z</mi>\n   </math>\n    splits into blocks.\n  </div>',
            out,
        )

    def test_opaque_elements_preserve_whitespace_and_escape_text(self) -> None:
        pre = E.pre("  line 1 <tag>\n    line 2 & more  ", E.span("hi"))
        custom = E.customopaque("  keep   spaces  ")
        bsOpaqueDiv = E.div({"bs-opaque": ""}, "\n  keep   block\n  ", E.p("inline child"), "\n")
        nestedVoidPre = E.div(
            E.div(
                E.pre("line 1", E.br(), E.span("line 2", E.wbr(), "end"), E.script({"src": "x.js"})),
            ),
        )
        out = _serialize([pre, custom, bsOpaqueDiv, nestedVoidPre], opaqueElements=["customopaque"])
        self.assertIn("<pre>  line 1 &lt;tag>\n    line 2 &amp; more  <span>hi</span></pre>", out)
        self.assertIn("<customopaque>  keep   spaces  </customopaque>", out)
        self.assertIn("<div>\n  keep   block\n  <p>inline child</p>\n</div>", out)
        # Void and raw descendants inside nested <pre> must not inherit outer block indentation.
        self.assertIn('<pre>line 1<br><span>line 2<wbr>end</span><script src="x.js"></script></pre>', out)

    def test_mixed_inline_and_block_children_layout(self) -> None:
        div1 = E.div("lead ", E.em("inline"), E.p("block"), "trailing text")
        div2 = E.div(E.span("inline first"), E.p("then block"))
        div3 = E.div("lead only", E.p("mid"), "trail only")
        out = _serialize([div1, div2, div3])
        self.assertIn("<div>\n   lead <em>inline</em>\n   <p>block</p>\n   trailing text\n  </div>", out)
        self.assertIn("<div>\n   <span>inline first</span>\n   <p>then block</p>\n  </div>", out)
        self.assertIn("<div>\n   lead only\n   <p>mid</p>\n   trail only\n  </div>", out)

    def test_ins_del_inline_vs_block(self) -> None:
        delEl = getattr(E, "del")
        # Inline-like <ins>/<del> (containing only text/inline elements) must not insert surrounding newlines/spaces.
        bqInline = E.blockquote(
            "the user",
            delEl(" and"),
            E.ins(","),
            " the browsing context",
            E.ins(", and ", E.i("flag"), " set to true"),
            ".",
        )
        # Empty and nested inline-like <ins>/<del> stay inline.
        pNestedInline = E.p("a", E.ins(delEl("b")), E.ins(), "c")
        # Block-like <ins>/<del> (direct block child, nested transparent block child, or block <math>) format as blocks.
        divBlock = E.div(E.ins(E.p("added paragraph")), delEl(E.p("removed paragraph")))
        divNestedBlock = E.div(E.ins(delEl(E.p("nested block"))))
        divMathBlock = E.div("before", E.ins(E.math({"display": "block"}, E.mi("x"))), "after")
        pMathInline = E.p("before", E.ins(E.math(E.mi("x"))), "after")
        # Mixed text + block inside <ins> formats as a block.
        divMixed = E.div("lead ", E.ins("head ", E.p("body")), " trail")
        # Explicit Block Elements override forces block formatting even for inline-only <ins>.
        pOverride = E.p("a", E.ins("b"), "c")

        out = _serialize([bqInline, pNestedInline, divBlock, divNestedBlock, divMathBlock, pMathInline, divMixed])
        self.assertIn(
            "<blockquote>the user<del> and</del><ins>,</ins> the browsing context<ins>, and <i>flag</i> set to true</ins>.</blockquote>",
            out,
        )
        self.assertIn("<p>a<ins><del>b</del></ins><ins></ins>c</p>", out)
        self.assertIn(
            "<div>\n   <ins>\n    <p>added paragraph</p>\n   </ins>\n   <del>\n    <p>removed paragraph</p>\n   </del>\n  </div>",
            out,
        )
        self.assertIn("<div>\n   <ins>\n    <del>\n     <p>nested block</p>\n    </del>\n   </ins>\n  </div>", out)
        self.assertIn(
            '<div>\n   before\n   <ins>\n    <math display="block">\n     <mi>x</mi>\n    </math>\n   </ins>\n   after\n  </div>',
            out,
        )
        self.assertIn("<p>before<ins><math><mi>x</mi></math></ins>after</p>", out)
        self.assertIn("<div>\n   lead \n   <ins>\n    head \n    <p>body</p>\n   </ins>\n    trail\n  </div>", out)

        outOverride = _serialize([pOverride], blockElements=["ins"])
        self.assertIn("<p>\n   a\n   <ins>b</ins>\n   c\n  </p>", outOverride)


if __name__ == "__main__":
    unittest.main()
