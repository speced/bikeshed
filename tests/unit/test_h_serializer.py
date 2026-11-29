from __future__ import annotations

import collections.abc
import unittest

from bikeshed.h.dom import E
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
        # but emit </dd> before a non-dt/dd block sibling (like <div>).
        dl = E.dl(E.dt("Term"), E.dd("Def 1"), E.div(E.p("Extra")), E.dt("Term 2"), E.dd("Def 2"))
        out = _serialize([dl])
        self.assertNotIn("</dt>", out)
        self.assertIn("<dd>Def 1</dd>", out)
        self.assertTrue(out.endswith("<dd>Def 2\n  </dl>"))

    def test_math_inline_vs_block(self) -> None:
        out = _serialize(
            [
                E.p("x = ", E.math(E.mi("a")), " inline"),
                E.div(E.math({"display": "block"}, E.mi("b"))),
            ],
        )
        self.assertIn("<p>x = <math><mi>a</mi></math> inline</p>", out)
        self.assertIn('<math display="block">', out)

    def test_opaque_elements_preserve_whitespace_and_escape_text(self) -> None:
        pre = E.pre("  line 1 <tag>\n    line 2 & more  ", E.span("hi"))
        custom = E.customopaque("  keep   spaces  ")
        out = _serialize([pre, custom], opaqueElements=["customopaque"])
        self.assertIn("<pre>  line 1 &lt;tag>\n    line 2 &amp; more  <span>hi</span></pre>", out)
        self.assertIn("<customopaque>  keep   spaces  </customopaque>", out)

    def test_mixed_inline_and_block_children_layout(self) -> None:
        div = E.div("lead ", E.em("inline"), E.p("block"), "trailing text")
        out = _serialize([div])
        self.assertIn("<div>\n   lead <em>inline</em>\n   <p>block</p>\n   trailing text\n  </div>", out)


if __name__ == "__main__":
    unittest.main()
