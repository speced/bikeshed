# pylint: disable=protected-access
from __future__ import annotations

import io
import unittest

from bikeshed import h, t
from bikeshed import messages as m
from bikeshed.h.parser.main import nodesFromHtml
from bikeshed.h.parser.nodes import (
    Comment,
    Doctype,
    EndTag,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
)
from bikeshed.h.parser.stream import ParseConfig, Stream
from bikeshed.h.parser.treebuilder import (
    TreeBuilder,
    _elementFromNode,
    buildDocument,
    buildFragment,
    consumeNodes,
    unescapeHtml,
)


def _buildHtml(rawHtml: str, *, rawMode: bool = True) -> tuple[h.Element, h.Element, h.Element]:
    cfg = ParseConfig(rawHtml=rawMode)
    with m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"):
        nodes = list(nodesFromHtml(rawHtml, cfg, closeElements=True))
        return buildDocument(nodes)


class TestUnescapeAndElementFromNode(unittest.TestCase):
    def test_unescapeHtml_basic_and_numeric(self) -> None:
        self.assertEqual(unescapeHtml("plain text"), "plain text")
        self.assertEqual(unescapeHtml("&lt;&amp;&apos;&quot;"), "<&'\"")
        self.assertEqual(unescapeHtml("&#65;&#x42;&#x1f600;"), "AB😀")
        # Unknown named entity is left intact
        self.assertEqual(unescapeHtml("&nbsp;"), "&nbsp;")

        # Malformed numeric escape emits m.die and preserves raw token
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            out = unescapeHtml("&#xZZZZ;")
        self.assertEqual(out, "&#xZZZZ;")
        self.assertIn("Couldn't parse the HTML escape", buf.getvalue())

    def test_elementFromNode_namespace_stripping_entities_and_line_info(self) -> None:
        cfg = ParseConfig(rawHtml=False, context="sample.bs")
        s = Stream("<div>", config=cfg, startLine=10)
        node = StartTag(
            s=s,
            start=0,
            end=5,
            tag="a",
            attrs={
                "xlink:href": t.SafeAttrStr("https://example.com?a=1&amp;b=2"),
                "class": t.SafeAttrStr("foo bar"),
                "bs-lt": t.SafeAttrStr("my &lt;term&apos;"),
                "bs-custom": t.SafeAttrStr("v&quot;1"),
            },
        )
        el = _elementFromNode(node)
        self.assertEqual(el.get("href"), "https://example.com?a=1&b=2")
        self.assertEqual(el.classes, {"foo", "bar"})
        self.assertEqual(el.bsLt, "my <term'")
        self.assertEqual(el.rareBs, {"bs-custom": 'v"1'})
        self.assertEqual(el.lineNumber, "10:1 of sample.bs")
        self.assertEqual(el.parseContext, "sample.bs")

    def test_elementFromNode_rawHtml_omits_line_and_context(self) -> None:
        cfg = ParseConfig(rawHtml=True, context="ignored")
        s = Stream("<p>", config=cfg, startLine=5)
        node = StartTag(s=s, start=0, end=3, tag="p")
        el = _elementFromNode(node)
        self.assertIsNone(el.lineNumber)
        self.assertIsNone(el.parseContext)


class TestTreeBuilderDocumentAndFragment(unittest.TestCase):
    def test_head_body_placement_and_deferred_root_attrs(self) -> None:
        htmlEl, head, body = _buildHtml(
            """<!doctype html>
            <html lang="en" class="a">
            <head data-h="1"><meta charset="utf-8"><title>Spec</title><style>body{}</style></head>
            <body class="b1" data-b="yes"><p>Hello</p></body>
            <body class="b2">
            </html>""",
        )
        self.assertEqual(htmlEl.tag, "html")
        self.assertEqual(htmlEl.get("lang"), "en")
        self.assertEqual(htmlEl.classes, {"a"})
        self.assertEqual(head.get("data-h"), "1")
        self.assertEqual([c.tag for c in head.elementChildren()], ["meta", "title", "style"])
        self.assertEqual(body.get("data-b"), "yes")
        self.assertEqual(body.classes, {"b1", "b2"})
        self.assertEqual([c.tag for c in body.elementChildren()], ["p"])
        # DocumentIndex is finalized (building=False) and tracks deferred root attributes
        idx = htmlEl.index
        assert idx is not None
        self.assertFalse(idx.building)
        self.assertIn(htmlEl, idx.byClass["a"])
        self.assertIn(body, idx.byClass["b1"])
        self.assertIn(body, idx.byClass["b2"])

    def test_non_whitespace_text_transitions_from_head_to_body(self) -> None:
        # Pure whitespace text stays in <head>; non-whitespace transitions to <body>.
        _, head, body = buildDocument(
            [
                SelfClosedTag(tag="meta", attrs={"charset": t.SafeAttrStr("utf-8")}),
                RawText(text="   \n  "),
                RawText(text="Hello world"),
            ],
        )
        self.assertEqual([c.tag for c in head.elementChildren()], ["meta"])
        self.assertEqual(head.textContent(), "   \n  ")
        self.assertEqual(body.textContent(), "Hello world")

    def test_auto_closing_p_li_dt_dd_and_table(self) -> None:
        _, _, body = _buildHtml(
            "<p>One<div>Two</div><p>Three<ul><li>a<li>b</ul><dl><dt>k1<dd>v1<dt>k2<dd>v2</dl>"
            + "<table><tr><td>c1<td>c2<tr><th>c3</table>",
        )
        topTags = [el.tag for el in body.elementChildren()]
        self.assertEqual(topTags, ["p", "div", "p", "ul", "dl", "table"])

        ul = body.elementChildren()[3]
        self.assertEqual([li.textContent() for li in ul.elementChildren()], ["a", "b"])

        dl = body.elementChildren()[4]
        self.assertEqual(
            [(c.tag, c.textContent()) for c in dl.elementChildren()],
            [("dt", "k1"), ("dd", "v1"), ("dt", "k2"), ("dd", "v2")],
        )

        table = body.elementChildren()[5]
        # Implicit <tbody> inserted between <table> and <tr>
        self.assertEqual([c.tag for c in table.elementChildren()], ["tbody"])
        tbody = table.firstChildElement()
        assert tbody is not None
        rows = tbody.elementChildren()
        self.assertEqual(len(rows), 2)
        self.assertEqual([(c.tag, c.textContent()) for c in rows[0].elementChildren()], [("td", "c1"), ("td", "c2")])
        self.assertEqual([(c.tag, c.textContent()) for c in rows[1].elementChildren()], [("th", "c3")])

    def test_scoped_end_tags_and_mismatched_headings(self) -> None:
        # </li> inside nested <ul> cannot close outer <li> prematurely; mismatched <h2>...</h3> closes <h2>.
        _, _, body = _buildHtml("<h2>Title</h3><ul><li>outer<ul><li>inner</li></ul>after</li></ul>")
        children = body.elementChildren()
        self.assertEqual(len(children), 2)
        h2, ul = children[0], children[1]
        self.assertEqual(h2.tag, "h2")
        self.assertEqual(h2.textContent(), "Title")
        outerLi = ul.firstChildElement()
        assert outerLi is not None
        self.assertEqual(outerLi.tag, "li")
        self.assertIn("after", outerLi.textContent())

    def test_consumeNodes_all_node_types_and_unknown_type_raises(self) -> None:
        nodes = [
            Doctype(data="<!doctype html>"),
            Comment(data="ignored"),
            StartTag(tag="p"),
            RawText(text="a &lt; b "),
            SafeText(text="c < d"),
            SelfClosedTag(tag="br"),
            RawElement(tag="script", startTag=StartTag(tag="script"), data="x < y"),
            SafeElement(tag="code", startTag=StartTag(tag="code"), data="z"),
            EndTag(tag="p"),
        ]
        frag = buildFragment(nodes)
        self.assertEqual(frag.tag, "bs-fragment-container")
        self.assertIsNone(frag.index)
        p = frag.firstChildElement()
        assert p is not None
        self.assertEqual(p.children[0], "a < b c < d")
        self.assertEqual([c.tag for c in p.elementChildren()], ["br", "script", "code"])
        self.assertEqual(p.elementChildren()[1].textContent(), "x < y")

        builder = TreeBuilder(indexed=False, fragment=True)
        with self.assertRaises(TypeError):
            consumeNodes(["not-a-node"], builder)  # type: ignore[list-item]


if __name__ == "__main__":
    unittest.main()
