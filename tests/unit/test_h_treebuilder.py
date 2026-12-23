# pylint: disable=protected-access
from __future__ import annotations

import io
import unittest

from bikeshed import h
from bikeshed import messages as m
from bikeshed.h.parser.main import initialDocumentParse, nodesFromHtml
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
    buildElementFromRawAttrs,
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
        node = StartTag.fromElement(
            buildElementFromRawAttrs(
                "a",
                {
                    "xlink:href": "https://example.com?a=1&amp;b=2",
                    "class": "foo bar",
                    "bs-lt": "my &lt;term&apos;",
                    "bs-custom": "v&quot;1",
                },
            ),
            s=s,
            start=0,
            end=5,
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

    def test_prebuilt_element_reuse_and_sortAttrs_parity(self) -> None:
        from bikeshed.h.parser.nodes import sortAttrs  # noqa: PLC0415

        cfg = ParseConfig(rawHtml=False, context="reuse.bs", dfn=True)
        nodes = list(nodesFromHtml('<div id="x" class="b a" data-z="1&amp;2">[=term=]</div>', cfg, closeElements=True))
        divNode = nodes[0]
        self.assertIsInstance(divNode, StartTag)
        assert isinstance(divNode, StartTag)
        self.assertIsNotNone(divNode._el)
        self.assertEqual(
            list(sortAttrs(divNode)),
            [
                ("bs-line-number", "1:1 of reuse.bs"),
                ("bs-parse-context", "reuse.bs"),
                ("data-z", "1&2"),
                ("id", "x"),
                ("class", "a b"),
            ],
        )
        self.assertEqual(
            str(divNode),
            '<div bs-line-number="1:1 of reuse.bs" bs-parse-context="reuse.bs" data-z="1&#38;2" id="x" class="a b">',
        )

        # Building two independent documents from the same parsed node list must clone attached pre-built Elements.
        _, _, body1 = buildDocument(nodes)
        _, _, body2 = buildDocument(nodes)
        div1 = body1.firstChildElement()
        div2 = body2.firstChildElement()
        assert div1 is not None and div2 is not None
        self.assertIsNot(div1, div2)
        self.assertEqual(div1.get("id"), "x")
        self.assertEqual(div2.get("id"), "x")
        self.assertEqual(div1.get("data-z"), "1&2")
        self.assertEqual(div2.get("data-z"), "1&2")
        self.assertEqual(div1.classes, {"a", "b"})
        self.assertEqual(div2.classes, {"a", "b"})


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
                SelfClosedTag.fromElement(h.Element("meta", {"charset": "utf-8"})),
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

    def test_open_p_tracking_and_inline_loc_matches_stream_loc(self) -> None:
        # Exercise same-line, next-line, blank-line (+2), big forward jump, and nested <p> auto-closing.
        src = (
            "<p><span>a</span><span>b</span>\n"
            + "<em>c</em>\n"
            + "\n"
            + "<div>d</div>\n"
            + "\n\n\n\n"
            + "<p><span>e<hr>f<p>g</p><div>h</div>\n"
        )
        cfg = ParseConfig(rawHtml=False)
        s = Stream(src, config=cfg)
        with m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"):
            nodes = list(nodesFromHtml(src, cfg, closeElements=True))
        _, _, body = buildDocument(nodes)

        self.assertEqual([c.tag for c in body.elementChildren()], ["p", "div", "p", "hr", "p", "div"])
        # Every element's lineNumber from consumeNodes' inline loc cache must match s.loc(node.start) exactly.
        tagNodes = [n for n in nodes if isinstance(n, (StartTag, SelfClosedTag))]
        builtEls = list(body.iterElements())[1:]  # exclude <body> itself
        self.assertEqual(len(builtEls), len(tagNodes))
        for el, node in zip(builtEls, tagNodes, strict=True):
            assert node.s is not None
            self.assertEqual(el.lineNumber, node.s.loc(node.start))

        # Also exercise Stream.loc() on forward jumps, backward jumps, colOffsets, and empty streams.
        self.assertEqual(s.loc(0), "1:1")
        self.assertEqual(s.loc(src.index("<div>")), "4:1")
        self.assertEqual(s.loc(src.index("<hr>")), "9:11")
        self.assertEqual(s.loc(src.index("<em>")), "2:1")

        sOff = Stream("ab\ncd\n\nef", config=cfg, colOffsets=[2, 4, 0, 1])
        self.assertEqual(sOff.loc(0), "1:3")
        self.assertEqual(sOff.loc(3), "2:5")
        self.assertEqual(sOff.loc(7), "4:2")
        self.assertEqual(sOff.loc(1), "1:4")

        sEmpty = Stream("", config=cfg)
        self.assertEqual(sEmpty.loc(0), "1:1")

    def test_scoped_p_auto_close_in_lists_and_tables(self) -> None:
        _, _, body = _buildHtml(
            "<ul><p>lead<li>item</ul>"
            + "<dl><p>lead<dt>term<dd>def</dl>"
            + "<table><p>lead<tr><td>cell</table>"
            + "<table><p>lead<col></table>",
        )
        children = body.elementChildren()
        self.assertEqual([el.tag for el in children], ["ul", "dl", "table", "table"])
        self.assertEqual([c.tag for c in children[0].elementChildren()], ["p", "li"])
        self.assertEqual([c.tag for c in children[1].elementChildren()], ["p", "dt", "dd"])
        self.assertEqual([c.tag for c in children[2].elementChildren()], ["p", "tbody"])
        self.assertEqual([c.tag for c in children[3].elementChildren()], ["p", "col"])

    def test_wpt_auto_closes_p_and_is_block_element(self) -> None:
        # Regression test for #1288: <wpt> and <wpt-rest> are block elements that implicitly close <p>.
        _, _, body = _buildHtml(
            "<p>Para 1\n<wpt>a.html</wpt>\n<p>Para 2\n<wpt-rest></wpt-rest>\n<wpt><p>inner</wpt>",
            rawMode=False,
        )
        self.assertEqual([el.tag for el in body.elementChildren()], ["p", "wpt", "p", "wpt-rest", "wpt"])
        self.assertEqual(body.elementChildren()[0].textContent().strip(), "Para 1")
        self.assertEqual(body.elementChildren()[1].textContent().strip(), "a.html")
        self.assertEqual(body.elementChildren()[2].textContent().strip(), "Para 2")
        self.assertEqual([el.tag for el in body.elementChildren()[4].elementChildren()], ["p"])

        # In Markdown mode, neither <wpt> nor <wpt-rest> is wrapped in <p>, and both close an open HTML <p>.
        mdSrc = "<p>Open HTML para\n<wpt>\na.html\n</wpt>\n\nMarkdown para\n<wpt-rest></wpt-rest>\n"
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            nodes = initialDocumentParse(mdSrc, ParseConfig(markdownBlock=True))
            _, _, mdBody = buildDocument(nodes)
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual([el.tag for el in mdBody.elementChildren()], ["p", "wpt", "p", "wpt-rest"])


if __name__ == "__main__":
    unittest.main()
