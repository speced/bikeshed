from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from bikeshed import InputSource, Spec, h, retrieve
from bikeshed import messages as m
from bikeshed.cli import createParser, handleSource
from bikeshed.datablocks import replaceDomTreesInText
from bikeshed.datablocks.domtree import parseDomTree, serializeDomTree
from tests.unit.dom_selectors import find, findAll

BASE_METADATA = """<pre class=metadata>
Title: DOM Tree Unit Test
Group: test
Shortname: dom-tree-test
Level: 1
Status: LS
ED: http://example.com/dom-tree-test
Abstract: Testing dom-tree datablocks.
Editor: Example Editor
Date: 1970-01-01
{extra}
</pre>
"""


def _preprocessSpec(body: str, *, extraMeta: str = "") -> tuple[Spec, str]:
    bsText = BASE_METADATA.format(extra=extraMeta) + "\n" + body
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        doc = Spec(
            inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
        )
        doc.preprocess()
    return doc, buf.getvalue()


def _formatWithMessages(text: str) -> tuple[str, str]:
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        out = replaceDomTreesInText(text)
    return out, buf.getvalue()


CANONICAL_TREE = """#document (quirks mode)
└── html
    ├── head
    └── body
        ├── p class="note"
        │   ├── #text: Hello world
        │   └── #comment: x
        ├── #text: ⏎␣␣
        ├── template
        │   └── #document-fragment (template contents)
        │       └── b
        └── (svg) svg viewBox="0 0 1 1"
            └── (svg) a (xlink) href="#"
"""

ASCII_TREE = r"""#document (quirks mode)
\-- html
    \-- head
    \-- body
        \-- p class="note"
        |   |-- #text: Hello world
        |   \-- #comment: x
        +-- #text: \n\s\s
        \── template
        │   ├─- #document-fragment (template contents)
        |       \-- b
        \-- (svg) svg viewBox="0 0 1 1"
            \-- (svg) a (xlink) href="#"
"""


class TestDomTreeDatablock(unittest.TestCase):
    def test_unicode_and_ascii_render_identically(self) -> None:
        docUnicode, msgsUnicode = _preprocessSpec(f"```dom-tree\n{CANONICAL_TREE}```\n")
        docAscii, msgsAscii = _preprocessSpec(f"```dom-tree\n{ASCII_TREE}```\n")
        self.assertEqual(msgsUnicode, "")
        self.assertEqual(msgsAscii, "")
        treeUnicode = find("div.dom-tree", docUnicode.body)
        treeAscii = find("div.dom-tree", docAscii.body)
        self.assertIsNotNone(treeUnicode)
        self.assertIsNotNone(treeAscii)
        assert treeUnicode is not None
        assert treeAscii is not None
        self.assertEqual(h.outerHTML(treeUnicode), h.outerHTML(treeAscii))
        serialized = docUnicode.serialize() or ""
        start = serialized.index('<ul class="domTree">')
        end = serialized.index("</div>", start)
        self.assertNotIn("\n", serialized[start:end].rstrip())

    def test_all_node_types_and_namespaces(self) -> None:
        body = """```dom-tree
#document (application/xml)
├── DOCTYPE: html
├── #processing-instruction xml-stylesheet: href="a.css"
├── #processing-instruction empty:
├── #text:
├── (null) root (urn:a b\\)c) attr="v\\"1"
│   ├── #cdata-section: x<y&z
│   ├── #comment: note
│   └── x-foo data-custom="ok"
│       └── #shadow-root (open)
│           └── #document-fragment
└── (math) math
    └── (math) mi
        └── #text: x
```
"""
        doc, msgs = _preprocessSpec(body)
        self.assertEqual(msgs, "")
        tree = find("div.dom-tree", doc.body)
        assert tree is not None
        rootP = find("p.domTreeRoot", tree)
        assert rootP is not None
        self.assertEqual(h.outerHTML(rootP), '<p class="domTreeRoot"><code>#document</code> (application/xml)</p>')
        self.assertIsNotNone(find("ul.domTree", tree))

        doctypeLi = find("li.t10", tree)
        assert doctypeLi is not None
        self.assertEqual(h.outerHTML(doctypeLi), '<li class="t10">DOCTYPE: <code>html</code></li>')

        piItems = findAll("li.t7", tree)
        self.assertEqual(
            [h.outerHTML(el) for el in piItems],
            [
                '<li class="t7"><code>#processing-instruction</code>: <span>xml-stylesheet href="a.css"</span></li>',
                '<li class="t7"><code>#processing-instruction</code>: <span>empty </span></li>',
            ],
        )

        cdataLi = find("li.t4", tree)
        assert cdataLi is not None
        self.assertEqual(
            h.outerHTML(cdataLi),
            '<li class="t4"><code>#cdata-section</code>: <span>x&lt;y&amp;z</span></li>',
        )

        commentLi = find("li.t8", tree)
        assert commentLi is not None
        self.assertEqual(h.outerHTML(commentLi), '<li class="t8"><code>#comment</code>: <span>note</span></li>')

        textItems = findAll("li.t3", tree)
        self.assertEqual(h.outerHTML(textItems[0]), '<li class="t3"><code>#text</code>: <span></span></li>')

        fragItems = findAll("li.t11", tree)
        self.assertEqual(
            h.outerHTML(fragItems[0]),
            '<li class="t11"><code>#shadow-root</code> (open)<ul><li class="t11"><code>#document-fragment</code></li></ul></li>',
        )

        # (null) element and namespaced attribute stay plain <code> (no autolink).
        nsSpans = findAll("span.ns", tree)
        self.assertEqual(
            [el.textContent() for el in nsSpans],
            ["(null)", r"(urn:a b\)c)", "(math)", "(math)"],
        )
        rootElLi = nsSpans[0].parent
        assert rootElLi is not None
        attrNameEl = find("span.t2 code.attribute.name", rootElLi)
        attrValEl = find("span.t2 code.attribute.value", rootElLi)
        assert attrNameEl is not None
        assert attrValEl is not None
        self.assertEqual(attrNameEl.textContent(), "attr")
        self.assertEqual(attrValEl.textContent(), r"v\"1")
        self.assertIsNone(find("span.t2 a", rootElLi))

    def test_autolinks_known_and_unwraps_unknown(self) -> None:
        body = """```dom-tree
#document
└── html
    └── body
        ├── a href="demo.html"
        ├── (svg) a (xlink) href="#"
        ├── (null) a
        └── x-foo data-bar="1"
```
"""
        doc, msgs = _preprocessSpec(body)
        self.assertEqual(msgs, "")
        tree = find("div.dom-tree", doc.body)
        assert tree is not None
        linked = {(a.get("data-link-type"), a.textContent()) for a in findAll("a[href]", tree)}
        self.assertIn(("element", "html"), linked)
        self.assertIn(("element", "body"), linked)
        self.assertIn(("element", "a"), linked)
        self.assertIn(("element-attr", "href"), linked)
        # Failed autolinks are unwrapped rather than left as bare <a> tags.
        self.assertEqual(findAll("a:not([href])", tree), [])
        # (null) a and (xlink) href are not autolinked.
        for li in findAll("li.t1", tree):
            first = li.children[0]
            if h.isElement(first) and first.hasClass("ns") and first.textContent() == "(null)":
                self.assertEqual(h.outerHTML(li), '<li class="t1"><span class="ns">(null)</span> <code>a</code></li>')

    def test_ascii_escapes_and_ellipsis_boundaries(self) -> None:
        body = r"""```dom-tree
#document
└── div title="a\nb\s\t\f\r\0[...]\\n"
    ├── #text: \s\n\t\f\r\0[...]
    ├── #text: \\n\\s\[...]\\[...]
    └── #text: \␣\\
```
"""
        doc, msgs = _preprocessSpec(body)
        self.assertEqual(msgs, "")
        tree = find("div.dom-tree", doc.body)
        assert tree is not None
        attrVal = find("code.attribute.value", tree)
        assert attrVal is not None
        self.assertEqual(attrVal.textContent(), r"a⏎b␣␉␌␍␀[...]\\n")
        texts = [span.textContent() for span in findAll("li.t3 > span", tree)]
        self.assertEqual(
            texts,
            [
                "␣⏎␉␌␍␀[…]",
                r"\\n\\s\[...]\\[…]",
                r"\␣\\",
            ],
        )

    def test_pre_attributes_dedent_and_xmp(self) -> None:
        body = """<pre class="dom-tree custom" id="fig-tree">
    #document-fragment
    \\-- p
</pre>

<xmp class="dom-tree">
#document
\\-- #text: <b>raw</b>
</xmp>
"""
        doc, msgs = _preprocessSpec(body)
        self.assertEqual(msgs, "")
        trees = findAll("div.dom-tree", doc.body)
        self.assertEqual(len(trees), 2)
        self.assertEqual(trees[0].get("id"), "fig-tree")
        self.assertTrue(trees[0].hasClass("custom"))
        firstRoot = find("p.domTreeRoot", trees[0])
        secondText = find("li.t3 > span", trees[1])
        assert firstRoot is not None
        assert secondText is not None
        self.assertEqual(firstRoot.textContent(), "#document-fragment")
        self.assertEqual(secondText.textContent(), "<b>raw</b>")

    def test_empty_children_and_plain_root(self) -> None:
        body = """```dom-tree
#document
```

```dom-tree
custom root
```
"""
        doc, msgs = _preprocessSpec(body)
        self.assertEqual(msgs, "")
        trees = findAll("div.dom-tree", doc.body)
        self.assertEqual(
            h.outerHTML(trees[0]),
            '<div class="dom-tree"><p class="domTreeRoot"><code>#document</code></p><ul class="domTree"></ul></div>',
        )
        self.assertEqual(
            h.outerHTML(trees[1]),
            '<div class="dom-tree"><p class="domTreeRoot">custom root</p><ul class="domTree"></ul></div>',
        )

    def test_stylesheet_boilerplate_toggle(self) -> None:
        docWith, _ = _preprocessSpec(
            "```dom-tree\n#document\n└── p\n```\n",
            extraMeta="Default Highlight: html",
        )
        self.assertEqual(findAll("div.dom-tree code.highlight", docWith.body), [])
        docWithout, _ = _preprocessSpec("Plain paragraph.\n")
        docOptOut, _ = _preprocessSpec(
            "```dom-tree\n#document\n```\n",
            extraMeta="Boilerplate: style-dom-tree off",
        )
        self.assertIn("dom-tree", docWith.extraJC.styles)
        self.assertNotIn("dom-tree", docWithout.extraJC.styles)
        self.assertNotIn("style-dom-tree", docOptOut.serialize() or "")
        self.assertIn("style-dom-tree", docWith.serialize() or "")

    def test_diagnostics_for_invalid_input(self) -> None:
        _, emptyMsgs = _preprocessSpec("```dom-tree\n\n```\n")
        self.assertIn("Empty dom-tree datablock.", emptyMsgs)

        badBody = """```dom-tree
#document
bad line
└── html
        └── too-deep
    ├── svg
    ├── div broken
    └── #unknown
```
"""
        _, msgs = _preprocessSpec(badBody)
        self.assertIn('Can\'t parse dom-tree line "bad line".', msgs)
        self.assertIn("Unexpected indentation", msgs)
        self.assertIn('did you mean "(svg) svg"?', msgs)
        self.assertIn("Can't parse the attributes", msgs)
        self.assertIn('Can\'t parse dom-tree label "#unknown".', msgs)


class TestDomTreeSourceFormatting(unittest.TestCase):
    def test_formats_fenced_pre_and_xmp_and_is_idempotent(self) -> None:
        src = (
            'See <https://example.com> and `<pre class="dom-tree">\\-- ignored</pre>`.\n\n'
            + f"```dom-tree\n{ASCII_TREE}```\n\n"
            + "~~~dom-tree\n#document\n|-- a\n+-- b\n~~~\n\n"
            + "    ```dom-tree\n    #document\n    \\-- div\n        \\-- #text: hi\\s\n    ```\n\n"
            + '<pre class="dom-tree">\n\t#document\n\t\\-- p\n</pre>\n\n'
            + '<xmp class="dom-tree">#document\n\\-- #text: a\\nb[...]</xmp>\n'
        )
        expected = (
            'See <https://example.com> and `<pre class="dom-tree">\\-- ignored</pre>`.\n\n'
            + f"```dom-tree\n{CANONICAL_TREE}```\n\n"
            + "~~~dom-tree\n#document\n├── a\n└── b\n~~~\n\n"
            + "    ```dom-tree\n    #document\n    └── div\n        └── #text: hi␣\n    ```\n\n"
            + '<pre class="dom-tree">\n\t#document\n\t└── p\n</pre>\n\n'
            + '<xmp class="dom-tree">#document\n└── #text: a⏎b[…]</xmp>\n'
        )
        out, msgs = _formatWithMessages(src)
        self.assertEqual(msgs, "")
        self.assertEqual(out, expected)
        out2, msgs2 = _formatWithMessages(out)
        self.assertEqual(msgs2, "")
        self.assertEqual(out2, expected)

    def test_skips_comments_and_other_blocks(self) -> None:
        src = (
            "<!--\n```dom-tree\n#document\n\\-- p\n```\n-->\n"
            + "````markdown\n```dom-tree\n#document\n\\-- p\n```\n````\n"
            + "<pre>\n#document\n\\-- p\n</pre>\n"
            + "<script>\nconst s = '<pre class=\"dom-tree\">#document\\n\\\\-- p</pre>';\n</script>\n"
        )
        out, msgs = _formatWithMessages(src)
        self.assertEqual(msgs, "")
        self.assertEqual(out, src)

    def test_leaves_malformed_block_unchanged_while_formatting_valid_block(self) -> None:
        src = "```dom-tree\n#document\nnot-a-branch\n```\n\n```dom-tree\n#document\n\\-- p\n```\n"
        expected = "```dom-tree\n#document\nnot-a-branch\n```\n\n```dom-tree\n#document\n└── p\n```\n"
        out, msgs = _formatWithMessages(src)
        self.assertIn('Can\'t parse dom-tree line "not-a-branch".', msgs)
        self.assertEqual(out, expected)

    def test_cli_source_flag_combinations(self) -> None:
        parser = createParser()
        sample = "<!-- Big Text: hi -->\n\n```dom-tree\n#document\n\\-- p\n```\n"
        with tempfile.TemporaryDirectory() as tmp:
            inPath = Path(tmp) / "in.bs"
            inPath.write_text(sample, encoding="utf-8")

            domOnlyOut = Path(tmp) / "dom-only.bs"
            handleSource(parser.parse_args(["source", "--dom-tree", str(inPath), str(domOnlyOut)]))
            domOnlyText = domOnlyOut.read_text(encoding="utf-8")
            self.assertIn("<!-- Big Text: hi -->", domOnlyText)
            self.assertIn("└── p", domOnlyText)

            bigOnlyOut = Path(tmp) / "big-only.bs"
            handleSource(parser.parse_args(["source", "--big-text", str(inPath), str(bigOnlyOut)]))
            bigOnlyText = bigOnlyOut.read_text(encoding="utf-8")
            self.assertNotIn("<!-- Big Text: hi -->", bigOnlyText)
            self.assertIn("\\-- p", bigOnlyText)

            defaultOut = Path(tmp) / "default.bs"
            handleSource(parser.parse_args(["source", str(inPath), str(defaultOut)]))
            defaultText = defaultOut.read_text(encoding="utf-8")
            self.assertNotIn("<!-- Big Text: hi -->", defaultText)
            self.assertIn("└── p", defaultText)


KDL_TREE = r"""!document "quirks mode" {
    html {
        head
        body {
            p class=note {
                - "Hello world"
                ! "x"
            }
            - "\n  "
            template {
                !document-fragment "template contents" {
                    b
                }
            }
            svg:svg viewBox="0 0 1 1" {
                svg:a xlink:href="#"
            }
        }
    }
}
"""


class TestDomTreeKdl(unittest.TestCase):
    def test_kdl_matches_canonical_unicode_render_and_source_leaves_unchanged(self) -> None:
        docUnicode, msgsUnicode = _preprocessSpec(f"```dom-tree\n{CANONICAL_TREE}```\n")
        kdlFence = f"```dom-tree\n{KDL_TREE}```\n"
        docKdl, msgsKdl = _preprocessSpec(kdlFence)
        self.assertEqual(msgsUnicode, "")
        self.assertEqual(msgsKdl, "")
        treeUnicode = find("div.dom-tree", docUnicode.body)
        treeKdl = find("div.dom-tree", docKdl.body)
        assert treeUnicode is not None
        assert treeKdl is not None
        self.assertEqual(h.outerHTML(treeUnicode), h.outerHTML(treeKdl))

        formatted, fmtMsgs = _formatWithMessages(kdlFence)
        self.assertEqual(fmtMsgs, "")
        self.assertEqual(formatted, kdlFence)

    def test_xik_node_types_inline_text_and_encoding(self) -> None:
        kdlBody = """// leading comment triggers KDL auto-detection too
!document "quirks mode" "application/xml" {
    !doctype html
    ?xml-stylesheet href="a.css" type="text/css"
    ?php "echo 1 "
    ?empty
    - ""
    null:root x:q="v\\"1" {
        ! " c "
        a href="https://example.com" "click"
        span {
            - "some "
            b bold
            - " text"
        }
        - " Hello  world\\t\\u{0000}\\u{007f} "
        - #"a\\nb[...]a[…]b␣"#
        x-foo {
            !shadow-root closed {
                !document-fragment
            }
        }
    }
}"""
        root, hadError = parseDomTree(kdlBody.splitlines())
        self.assertFalse(hadError)
        self.assertEqual(
            "\n".join(serializeDomTree(root)),
            "#document (quirks mode, application/xml)\n"
            + "├── DOCTYPE: html\n"
            + '├── #processing-instruction xml-stylesheet: href="a.css" type="text/css"\n'
            + "├── #processing-instruction php: echo 1␣\n"
            + "├── #processing-instruction empty:\n"
            + "├── #text:\n"
            + '└── (null) root (x) q="v\\"1"\n'
            + "    ├── #comment: ␣c␣\n"
            + '    ├── a href="https://example.com"\n'
            + "    │   └── #text: click\n"
            + "    ├── span\n"
            + "    │   ├── #text: some␣\n"
            + "    │   ├── b\n"
            + "    │   │   └── #text: bold\n"
            + "    │   └── #text: ␣text\n"
            + "    ├── #text: ␣Hello␣␣world␉␀␡␣\n"
            + "    ├── #text: a\\\\nb[...]a\\[…]b\\␣\n"
            + "    └── x-foo\n"
            + "        └── #shadow-root (closed)\n"
            + "            └── #document-fragment",
        )
        doc, renderMsgs = _preprocessSpec(f"```dom-tree\n{kdlBody}\n```\n")
        self.assertEqual(renderMsgs, "")
        texts = [span.textContent() for span in findAll("li.t3 > span", doc.body)]
        self.assertEqual(
            texts,
            ["", "click", "some␣", "bold", "␣text", "␣Hello␣␣world␉␀␡␣", r"a\\nb[...]a\[…]b\␣"],
        )

    def test_xik_implicit_document_element_root_and_pi_detection(self) -> None:
        docBody = '!doctype html\nhtml lang=en {\n    title "Hi"\n}'
        root, hadError = parseDomTree(docBody.splitlines())
        self.assertFalse(hadError)
        self.assertEqual(
            serializeDomTree(root),
            ["#document", "├── DOCTYPE: html", '└── html lang="en"', "    └── title", "        └── #text: Hi"],
        )

        piRoot, piErr = parseDomTree(['?xml version="1.0"', "root"])
        self.assertFalse(piErr)
        self.assertEqual(
            serializeDomTree(piRoot),
            ["#document", '├── #processing-instruction xml: version="1.0"', "└── root"],
        )

        elRoot, elErr = parseDomTree(["div id=root {", "    p", "}"])
        self.assertFalse(elErr)
        self.assertEqual(serializeDomTree(elRoot), ['div id="root"', "└── p"])

        singleRoot, singleErr = parseDomTree(["div { p; }"])
        self.assertFalse(singleErr)
        self.assertEqual(serializeDomTree(singleRoot), ["div", "└── p"])

        doc, docMsgs = _preprocessSpec("```dom-tree\n!document\n```\n")
        self.assertEqual(docMsgs, "")
        tree = find("div.dom-tree", doc.body)
        assert tree is not None
        self.assertEqual(
            h.outerHTML(tree),
            '<div class="dom-tree"><p class="domTreeRoot"><code>#document</code></p><ul class="domTree"></ul></div>',
        )

    def test_kdl_diagnostics_and_source_preservation(self) -> None:
        badSyntax = '```dom-tree\n!document {\n    div class="unclosed\n}\n```\n'
        doc, msgs = _preprocessSpec(badSyntax)
        self.assertIn("Error parsing KDL dom-tree:", msgs)
        self.assertIsNone(find("div.dom-tree", doc.body))
        formatted, fmtMsgs = _formatWithMessages(badSyntax)
        self.assertEqual(fmtMsgs, "")
        self.assertEqual(formatted, badSyntax)

        _, multiRootMsgs = _preprocessSpec("```dom-tree\n!document\n!document\n```\n")
        self.assertIn("cannot appear alongside sibling root nodes", multiRootMsgs)

        _, multiElMsgs = _preprocessSpec("```dom-tree\n!doctype html\na\nb\n```\n")
        self.assertIn("at most one root element", multiElMsgs)

        semanticBlock = (
            "```dom-tree\n"
            + "!document {\n"
            + "    !bogus\n"
            + '    - "a" "b"\n'
            + '    ! "a" { p; }\n'
            + '    ?pi a="1" "raw"\n'
            + '    span "text" { b "child"; }\n'
            + '    (svg)a href=(xlink)"#"\n'
            + "    div count=3\n"
            + "}\n"
            + "```\n"
        )
        badDoc, semanticMsgs = _preprocessSpec(semanticBlock)
        self.assertIsNone(find("div.dom-tree", badDoc.body))
        self.assertIn('Unknown KDL dom-tree node "!bogus".', semanticMsgs)
        self.assertIn('XiK text node "-" requires a single string argument.', semanticMsgs)
        self.assertIn('KDL dom-tree node "!" cannot have child nodes.', semanticMsgs)
        self.assertIn("cannot mix a string argument with properties", semanticMsgs)
        self.assertIn("cannot have both a text argument and child nodes", semanticMsgs)
        self.assertIn('use XML prefix syntax "svg:a"', semanticMsgs)
        self.assertIn('use XML prefix syntax "xlink:href"', semanticMsgs)
        self.assertIn("must have a string or #null value", semanticMsgs)

    def test_kdl_null_boolean_attributes(self) -> None:
        kdlBody = """!document {
    a download=#null empty=""
    svg:a xlink:flag=#null
    div class="x" hidden=#null title="y"
}"""
        root, hadError = parseDomTree(kdlBody.splitlines())
        self.assertFalse(hadError)
        self.assertEqual(
            serializeDomTree(root),
            [
                "#document",
                '├── a download empty=""',
                "├── (svg) a (xlink) flag",
                '└── div class="x" hidden title="y"',
            ],
        )
        doc, msgs = _preprocessSpec(f"```dom-tree\n{kdlBody}\n```\n")
        self.assertEqual(msgs, "")
        items = findAll("ul.domTree > li.t1", doc.body)
        aAttrs = findAll("span.t2", items[0])
        self.assertEqual(aAttrs[0].textContent(), "download")
        self.assertIsNone(find("code.attribute.value", aAttrs[0]))
        self.assertIsNotNone(find("a[href]", aAttrs[0]))
        self.assertEqual(aAttrs[1].textContent(), 'empty=""')

        svgAttrs = findAll("span.t2", items[1])
        self.assertEqual(
            h.outerHTML(svgAttrs[0]),
            '<span class="t2"><span class="ns">(xlink)</span> <code class="attribute name">flag</code></span>',
        )

        divAttrs = [span.textContent() for span in findAll("span.t2", items[2])]
        self.assertEqual(divAttrs, ['class="x"', "hidden", 'title="y"'])
