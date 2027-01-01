from __future__ import annotations

import io
import unittest

from bikeshed import config
from bikeshed import messages as m
from bikeshed.h.parser import html as parserHtml
from bikeshed.h.parser.indents import IndentChecker, consumeIndentAt, scanLineIndent
from bikeshed.h.parser.inline import _INLINE_MODE_TABLE, _getInlineMode
from bikeshed.h.parser.main import initialDocumentParse, parseText, parseTitle, strFromNodes
from bikeshed.h.parser.metadata import extractMetadata
from bikeshed.h.parser.nodes import (
    EndTag,
    RawText,
    SafeText,
    StartTag,
    buildElementFromRawAttrs,
    sortAttrs,
)
from bikeshed.h.parser.parser import closeOpenElements, parseInlineNodes
from bikeshed.h.parser.shortcuts import _NON_SHORTCUT_ATTRS, ATTR_SHORTCUTS, canonicalizeShortcuts
from bikeshed.h.parser.stream import ParseConfig, Stream
from bikeshed.h.parser.tagstack import TagStack, TagStackEntry
from bikeshed.h.parser.treebuilder import buildDocument


class TestStreamAndTagStack(unittest.TestCase):
    def test_stream_line_col_and_slicing(self) -> None:
        cfg = ParseConfig(context="doc.bs")
        s = Stream("abc\ndef\nghi", config=cfg, startLine=5)
        self.assertEqual(len(s), 11)
        self.assertEqual(s[0], "a")
        self.assertEqual(s[-1], "")
        self.assertEqual(s[99], "")
        self.assertEqual(s.slice(-5, 3), "abc")
        self.assertEqual(s.slice(4, 7), "def")
        self.assertTrue(s.eof(11))
        self.assertFalse(s.eof(10))

        # Newline terminates the line it sits on; next index begins next line.
        self.assertEqual((s.line(0), s.col(0)), (5, 1))
        self.assertEqual((s.line(3), s.col(3)), (5, 4))
        self.assertEqual((s.line(4), s.col(4)), (6, 1))
        self.assertEqual((s.line(8), s.col(8)), (7, 1))
        self.assertEqual(s.loc(4), "6:1 of doc.bs")
        sNoCtx = Stream("abc\ndef", config=ParseConfig(), startLine=5)
        self.assertEqual(sNoCtx.loc(4), "6:1")

        # Per-line column offsets (e.g., stripped blockquote prefix)
        sOff = Stream("a\nb", config=cfg, startLine=1, colOffsets=[2, 4])
        self.assertEqual(sOff.col(0), 3)
        self.assertEqual(sOff.col(2), 5)

        # Depth limit guards against infinite recursion
        with self.assertRaises(RecursionError):
            Stream("x", config=cfg, depth=11)

    def test_rawText_curlifyApostrophes_and_sortAttrs(self) -> None:
        t1 = RawText(text="don't stop")
        t1.curlifyApostrophes(None)
        self.assertEqual(t1.text, "don’t stop")

        # After </var>, possessive apostrophe before space or newline becomes curly
        s = Stream("'\n", config=ParseConfig())
        t2 = RawText(s=s, start=0, end=1, text="'")
        t2.curlifyApostrophes(EndTag(tag="var"))
        self.assertEqual(t2.text, "’")

        # Leading quote before word after EndTag becomes curly
        t3 = RawText(text="'s value")
        t3.curlifyApostrophes(EndTag(tag="code"))
        self.assertEqual(t3.text, "’s value")

        # SafeText escapes < and & using numeric character references
        self.assertEqual(str(SafeText(text="a < b & c")), "a &#60; b &#38; c")

        # sortAttrs orders bs-line-number first, class last, others alphabetical
        tag = StartTag.fromElement(
            buildElementFromRawAttrs(
                "div",
                {
                    "z": "1",
                    "a": "2",
                    "bs-line-number": "7",
                    "class": "b a",
                },
            ),
        )
        self.assertEqual(
            list(sortAttrs(tag)),
            [("bs-line-number", "7"), ("a", "2"), ("z", "1"), ("class", "a b")],
        )

    def test_tagStack_opacity_prod_and_direct_parent_checks(self) -> None:
        stack = TagStack(opaqueTags={"my-opaque"})
        self.assertFalse(stack.inOpaqueElement())
        self.assertFalse(stack.inProdElement())

        preTag = StartTag(tag="pre")
        preTag.addClass("prod")
        stack.pushEntry(TagStackEntry(preTag, stack.opaqueTags))
        self.assertTrue(stack.inOpaqueElement())
        self.assertTrue(stack.inProdElement())
        stack.popEntry()

        stack.pushEntry(TagStackEntry(StartTag(tag="my-opaque"), stack.opaqueTags))
        self.assertTrue(stack.inOpaqueElement())
        stack.popEntry()

        stack.pushEntry(TagStackEntry(StartTag(tag="ul"), stack.opaqueTags))
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            stack.verifyDirectParent("div", "1:1")
            stack.verifyDirectParent("li", "2:1")
        self.assertIn("direct child of a <ul>", buf.getvalue())
        self.assertNotIn("<li>", buf.getvalue())

    def test_tagStack_pairId_scoping_barrier(self) -> None:
        s = Stream("<div><a><span></div></a>", config=ParseConfig())
        stack = TagStack()

        divStart = StartTag(s=s, start=0, end=5, tag="div")
        aStart = StartTag(s=s, start=5, end=8, tag="a")
        spanStart = StartTag(s=s, start=8, end=14, tag="span")
        aEnd = EndTag.fromStream(s, 20, 24, aStart)
        strayDivEnd = EndTag.fromParts(s, 14, 20, "div")

        self.assertEqual(divStart.pairId, 0)
        self.assertEqual(strayDivEnd.pairId, 0)
        self.assertGreater(aStart.pairId, 0)
        self.assertEqual(aStart.pairId, aEnd.pairId)

        stack.update(divStart)
        stack.update(aStart)
        stack.update(spanStart)

        # Stray </div> inside paired <a> closes the unpaired inner <span>, then stops at paired <a>.
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            stack.update(strayDivEnd)
        self.assertIn("unclosed elements remaining", buf.getvalue())
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div", "a"])

        # The matching paired </a> closes <a> cleanly, leaving outer <div> open.
        stack.update(aEnd)
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div"])

        # Stray same-tag unpaired </a> cannot pop a paired <a> directly or via virtualCloseUntil().
        pairedA2 = StartTag(s=s, start=5, end=8, tag="a")
        pairedA2End = EndTag.fromStream(s, 20, 24, pairedA2)
        strayAEnd = EndTag.fromParts(s, 14, 18, "a")
        stack.update(pairedA2)
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            stack.update(strayAEnd)
        self.assertIn("no open element corresponding", buf.getvalue())
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div", "a"])
        stack.update(pairedA2End)
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div"])

        # Same-tag stray </a> inside a shorthand opener must not pop the shorthand entry.
        outerA = StartTag(s=s, start=0, end=3, tag="a")
        shorthandA = StartTag(s=s, start=5, end=8, tag="a")
        stack.update(outerA)
        stack.updateShorthandOpen(shorthandA, ("[=", "=]"))
        stack.update(StartTag(s=s, start=8, end=14, tag="span"))
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            stack.update(strayAEnd)
            closed = list(stack.updateShorthandClose(s, 20, shorthandA, ("[=", "=]")))
        self.assertNotIn("PROGRAMMING ERROR", buf.getvalue())
        self.assertEqual(closed, [])
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div", "a"])
        stack.popEntry()

        # Synthetic block containers (e.g. mixed HTML/Markdown <ul>) block both outer and same-tag virtual closes.
        outerUl = StartTag(s=s, start=0, end=4, tag="ul")
        synthUl = StartTag(s=s, start=5, end=9, tag="ul")
        stack.update(outerUl)
        synthEntry = stack.pushSynthetic(synthUl)
        stack.update(StartTag(s=s, start=9, end=13, tag="li"))
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            stack.update(EndTag.fromParts(s, 14, 20, "div"))
            stack.update(EndTag.fromParts(s, 14, 19, "ul"))
        self.assertIn("unclosed elements remaining", buf.getvalue())
        self.assertIs(stack.tags[-1], synthEntry)
        stack.popSynthetic(synthEntry)
        self.assertEqual([e.startTag.tag for e in stack.tags], ["div", "ul"])


class TestMetadataExtractionAndIndents(unittest.TestCase):
    def test_extractMetadata_skips_comments_fences_and_raw_blocks(self) -> None:
        doc = """<!--
<pre class='metadata'>
Title: Ignored In Comment
</pre>
-->
```html
<pre class='metadata'>
Title: Ignored In Fence
</pre>
```
<script>
<pre class='metadata'>Title: Ignored In Script</pre>
</script>
<h1>Fallback Title</h1>
<pre class='metadata'>
Title: Real Spec
Shortname: real-spec
</pre>
<p>Body text.</p>
"""
        extracted = extractMetadata(doc)
        self.assertEqual(len(extracted.blocks), 1)
        self.assertIn("Title: Real Spec", extracted.blocks[0].data)
        self.assertEqual(extracted.h1Title, "Fallback Title")
        self.assertEqual(len(extracted.spans), 1)
        start, end = next(iter(extracted.spans.items()))
        self.assertTrue(doc[start:end].startswith("<pre class='metadata'>"))
        self.assertTrue(doc[start:end].endswith("</pre>"))

    def test_extractMetadata_respects_scan_limit(self) -> None:
        doc = ("a" * 200) + "\n<pre class=metadata>\nTitle: Too Far\n</pre>\n"
        extracted = extractMetadata(doc, config=ParseConfig(metadataScanLimit=50))
        self.assertEqual(extracted.blocks, [])

    def test_indent_helpers_and_checker(self) -> None:
        s = Stream("    \tfoo\n\t  bar\n", config=ParseConfig())
        self.assertEqual(scanLineIndent(s.chars, 0, len(s.chars), indent=4), (5, 2))
        self.assertEqual(consumeIndentAt(s, 0, indent=4, numIndents=2), 5)
        self.assertIsNone(consumeIndentAt(s, 0, indent=4, numIndents=3))

        checker = IndentChecker(indentChar=" ", opaqueTags=frozenset({"pre"}))
        checker.checkLine(s, 0)  # spaces then tab -> mixed indent issue
        checker.checkLine(s, 0)  # deduplicated on same stream/offset
        checker.checkLine(s, 9)  # starts with tab in space-indented doc
        self.assertEqual(len(checker.issues), 2)
        self.assertTrue(any("tabs after spaces" in msg for _, msg in checker.issues))
        self.assertTrue(any("starts with tabs" in msg for _, msg in checker.issues))

        # Opaque elements (both tag-based and `bs-opaque` attribute) are skipped by checkNodes;
        # DEFAULT_OPAQUE_ELEMENTS are automatically included even when custom opaqueTags are passed.
        checker2 = IndentChecker(indentChar=" ", opaqueTags=frozenset({"my-opaque"}))
        opaqueDiv = StartTag(tag="div")
        opaqueDiv.setAttr("bs-opaque", "")
        opaqueP = StartTag(tag="p")
        opaqueP.setAttr("bs-opaque", "")
        checker2.checkNodes(
            [
                StartTag(tag="pre"),
                RawText(text="\tignored inside pre\n"),
                EndTag(tag="pre"),
                StartTag(tag="my-opaque"),
                RawText(text="\tignored inside custom opaque\n"),
                EndTag(tag="my-opaque"),
                RawText(text="\n\tflagged outside pre\n"),
                opaqueDiv,
                RawText(text="\n\tignored inside bs-opaque\n"),
                StartTag(tag="div"),
                RawText(text="\n\tignored inside nested same-tag div\n"),
                EndTag(tag="div"),
                RawText(text="\n\tstill ignored inside outer bs-opaque\n"),
                StartTag(tag="p"),
                RawText(text="\n\tignored inside unclosed p\n"),
                EndTag(tag="div"),
                RawText(text="\n\tflagged after bs-opaque closes\n"),
                opaqueP,
                RawText(text="\n\tignored inside bs-opaque p\n"),
                StartTag(tag="div"),
                RawText(text="\n\tflagged after div auto-closes bs-opaque p\n"),
                EndTag(tag="div"),
            ],
        )
        self.assertEqual(len(checker2.issues), 3)


class TestInlineAndBlockParsing(unittest.TestCase):
    def test_shorthands_macros_and_parseTitle(self) -> None:
        cfg = ParseConfig(
            algorithm=True,
            biblio=True,
            css=True,
            dfn=True,
            header=True,
            idl=True,
            markup=True,
            markdownInline=True,
            markdownEscapes=True,
            macros={"SPEC": "MySpec"},
        )
        rendered = parseText(
            "See [=concept=], {{Foo}}, 'display', ''flex'', <<length>>, [[HTML]], [:Accept:], <{div}>, |x|, `code`, [SPEC].",
            cfg,
            context="test",
        )
        self.assertIn('data-link-type="dfn"', rendered)
        self.assertIn('data-link-type="idl"', rendered)
        self.assertIn('data-link-type="property"', rendered)
        self.assertIn('data-link-type="maybe"', rendered)
        self.assertIn('data-link-type="type"', rendered)
        self.assertIn('data-link-type="biblio"', rendered)
        self.assertIn('data-link-type="http-header"', rendered)
        self.assertIn('data-link-type="element"', rendered)
        self.assertIn("<var", rendered)
        self.assertIn(">x</var>", rendered)
        self.assertIn(">code</code>", rendered)
        self.assertIn("MySpec", rendered)

        # parseTitle strips HTML tags and keeps text only
        title = parseTitle("The `foo` *bar* Spec", cfg)
        self.assertEqual(title, "The foo bar Spec")

    def test_block_markdown_headings_lists_paragraphs_and_emphasis(self) -> None:
        cfg = ParseConfig(markdownBlock=True, markdownInline=True, markdownEscapes=True)
        src = "# Top Heading # {#top}\n\nA *bold-ish* **strong** paragraph.\n\n* item 1\n* item 2\n"
        nodes = initialDocumentParse(src, cfg)
        _, _, body = buildDocument(nodes)
        tags = [el.tag for el in body.elementChildren()]
        self.assertEqual(tags, ["h2", "p", "ul"])
        h2 = body.elementChildren()[0]
        self.assertEqual(h2.get("id"), "top")
        self.assertEqual(h2.textContent(), "Top Heading")
        p = body.elementChildren()[1]
        self.assertEqual([c.tag for c in p.elementChildren()], ["em", "strong"])
        ul = body.elementChildren()[2]
        self.assertEqual([li.textContent().strip() for li in ul.elementChildren()], ["item 1", "item 2"])
        self.assertIn(">strong</strong>", strFromNodes(nodes))

    def test_unmatched_paragraph_diagnostic_tracks_markdown_autoclose(self) -> None:
        cases = [
            ("<p>One.\n\nTwo.\n</p>\n", True, True),
            ("<p>One.\n\nTwo.\n</p>\n", False, False),
            ("</p>\n", True, False),
            ("<p>One.\n<div>Two.</div>\n</p>\n", True, False),
            ("<p>One.\n\nTwo.\n<p>Three.</p>\n</p>\n", True, False),
            ("<p>One.\n\nTwo.\n</i>\n</p>\n</p>\n", True, True),
        ]
        for source, markdownBlock, expectHint in cases:
            with self.subTest(source=source, markdownBlock=markdownBlock):
                buf = io.StringIO()
                with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
                    initialDocumentParse(source, ParseConfig(markdownBlock=markdownBlock))
                diagnostic = "implicitly closed at 3:1 when a Markdown block started"
                if expectHint:
                    self.assertIn("The last <p>, opened at 1:1, was " + diagnostic, buf.getvalue())
                    self.assertEqual(buf.getvalue().count(diagnostic), 1)
                else:
                    self.assertNotIn(diagnostic, buf.getvalue())

    def test_markdown_emphasis_fences_links_and_blockquotes(self) -> None:
        cfg = ParseConfig(
            markdownBlock=True,
            markdownInline=True,
            markdownEscapes=True,
            markdownBlockquotes=True,
            markdownBlockquotesExplicit=True,
        )
        src = (
            "Text with *em*, **strong**, ***both***, \\*escaped\\*, and [a link](https://example.com).\n\n"
            + "> Quoted line\n\n"
            + "```js\nconst x = 1 < 2;\n```\n\n"
            + "1. first\n2. second\n"
        )
        nodes = initialDocumentParse(src, cfg)
        _, _, body = buildDocument(nodes)
        tags = [el.tag for el in body.elementChildren()]
        self.assertEqual(tags, ["p", "blockquote", "pre", "ol"])

        p = body.elementChildren()[0]
        self.assertEqual([c.tag for c in p.elementChildren()], ["em", "strong", "em", "a"])
        self.assertIn("*escaped*", p.textContent())
        link = p.elementChildren()[-1]
        self.assertEqual(link.get("href"), "https://example.com")
        self.assertEqual(link.textContent(), "a link")

        bq = body.elementChildren()[1]
        self.assertIn("Quoted line", bq.textContent())

        pre = body.elementChildren()[2]
        self.assertTrue(pre.hasClass("language-js"))
        self.assertEqual(pre.get("bs-infostring"), "js")
        self.assertIn("const x = 1 < 2;", pre.textContent())

        ol = body.elementChildren()[3]
        self.assertEqual([li.textContent().strip() for li in ol.elementChildren()], ["first", "second"])

    def test_inline_mode_table_guard(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            for key, expected in _INLINE_MODE_TABLE.items():
                self.assertEqual(_getInlineMode(*key), expected)
        self.assertEqual(buf.getvalue(), "")

        s = Stream("abc\ndef", config=ParseConfig())
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            fallbackSet, fallbackRe = _getInlineMode(True, False, True, True, s=s, pos=4)
            self.assertEqual(m.getState().categoryCounts["fatal"], 1)
        self.assertIn("PROGRAMMING ERROR:", buf.getvalue())
        self.assertIn("LINE 2:1:", buf.getvalue())
        self.assertIsInstance(fallbackSet, frozenset)
        self.assertIsNotNone(fallbackRe.search("\n"))

    def test_line_stop_emdash_scanLineIndent_and_tagstack_counters(self) -> None:
        # Exercise `--\n` backtracking under stopAtNewline=True (including non-matching `--\n\n`,
        # triple dashes `---\n`, failed `[` before `--\n`, and start-of-line `--\n`).
        cfg = ParseConfig(markdownInline=True)
        for src, expected in [
            ("foo--\nbar\n", "foo —"),
            ("foo --\nbar\n", "foo —"),
            ("foo\t--\nbar\n", "foo\t—"),
            ("foo—\nbar\n", "foo—"),
            ("foo---\nbar\n", "foo---"),
            ("foo--\n   \n", "foo--"),
            ("foo--\n\nbar\n", "foo —"),
            ("[foo--\nbar\n", "[foo —"),
            ("--\nbar\n", "—"),
        ]:
            s = Stream(src, config=cfg)
            nodes, _ = parseInlineNodes(s, 0, stopAtNewline=True)
            self.assertEqual("".join(str(n) for n in nodes), expected, src)

        # Without stopAtNewline, the newline and following indentation stay untouched.
        sMulti = Stream("foo--\n\tbar\nfoo --\nbar\nfoo\n--\nbar\n", config=cfg)
        nodesMulti, _ = parseInlineNodes(sMulti, 0, stopAtNewline=False)
        self.assertEqual("".join(str(n) for n in nodesMulti), "foo —\n\tbar\nfoo —\nbar\nfoo\n—\nbar\n")

        # Regression test for issue #2568: `--\n` must NOT convert to em-dash inside code/opaque
        # blocks (`<pre>`, inline code spans, `data-opaque`, `<pre class=prod>`).
        for codeSrc, expectedSubstr in [
            ("<pre>\n--foo--\nbar\n</pre>\n", "\n--foo--\nbar\n"),
            ("<pre class=lang-html>\n&lt;!--\nfoo\n</pre>\n", "\n&#60;!--\nfoo\n"),
            ("<pre class=prod>\na--\nb\n</pre>\n", "\na--\nb\n"),
            ("<div data-opaque>\n--foo--\nbar\n</div>\n", "\n--foo--\nbar\n"),
            ("<code data-opaque>--foo--\nbar</code>\n", ">--foo--\nbar</code>"),
            ("`--foo--\nbar`\n", ">--foo-- bar</code>"),
        ]:
            sCode = Stream(codeSrc, config=cfg)
            codeNodes, _ = parseInlineNodes(sCode, 0, stopAtNewline=False)
            rendered = strFromNodes(codeNodes)
            self.assertNotIn("—", rendered, codeSrc)
            self.assertIn(expectedSubstr, rendered, codeSrc)

        # Also verify fenced code blocks (backtick and tilde, including indented) through full
        # block+inline parsing, and confirm prose outside the code block still converts `--\n`.
        blockSrc = (
            "Prose--\ncontinues.\n\n"
            + "```\n--tick--\n```\n\n"
            + "~~~\n--tilde--\n~~~\n\n"
            + "    ```\n    --foo--\n    ```\n\n"
            + "<pre>\n--bar--\nbaz\n</pre>\n"
        )
        blockRendered = strFromNodes(
            initialDocumentParse(blockSrc, ParseConfig(markdownBlock=True, markdownInline=True)),
        )
        self.assertIn("Prose —\ncontinues.", blockRendered)
        self.assertIn("--tick--\n", blockRendered)
        self.assertIn("--tilde--\n", blockRendered)
        self.assertIn("--foo--\n", blockRendered)
        self.assertIn("\n--bar--\nbaz\n", blockRendered)

        # Verify scanLineIndent across pure-space, pure-tab, and mixed lines.
        samples = [
            ("plain", 0, 0),
            ("    one", 4, 1),
            ("      one-plus-two", 6, 1),
            ("\t\ttwo-tabs", 2, 2),
            ("\t    tab-then-four", 5, 2),
            ("  \tshort-space-then-tab", 3, 0),
            ("    \t\tfour-then-two-tabs", 6, 3),
            ("\t  \ttab-space-tab", 4, 1),
            ("   ", 3, 0),
        ]
        for line, expectedCStart, expectedCount in samples:
            self.assertEqual(scanLineIndent(line, 0, len(line), 4), (expectedCStart, expectedCount), line)

        # Verify IndentChecker.checkLine flags wrong indent char and tab-after-space without false positives.
        checker = IndentChecker(indentChar=" ", opaqueTags=frozenset({"pre"}))
        sInd = Stream("    ok\n\tbadtab\n  \tmixed\n\t \tboth\n", config=cfg)
        for pos in (0, 7, 15, 24):
            checker.checkLine(sInd, pos)
        self.assertEqual(
            checker.issues,
            [
                (2, "Line starts with tabs, but document is space-indented"),
                (3, "Line's indent contains tabs after spaces."),
                (4, "Line starts with tabs, but document is space-indented"),
                (4, "Line's indent contains tabs after spaces."),
            ],
        )

        # Verify fast-path <tag>/</tag>/|var| keeps TagStack counters and hasEmphDelim exact.
        # pylint: disable=protected-access
        sPlain = Stream(
            "<div><p>|x| and <span>ok</span></p></div>",
            config=ParseConfig(algorithm=True, markdownInline=True),
        )
        nodes, _ = parseInlineNodes(sPlain, 0, stopAtNewline=True)
        self.assertEqual(sPlain.openEls.tags, [])
        self.assertEqual(sPlain.openEls._containerCount, 0)
        self.assertEqual(sPlain.openEls._pCount, 0)
        self.assertFalse(sPlain.openEls.hasEmphDelim)
        self.assertIn('<var bs-line-number="1:9" bs-autolink-syntax="|x|">x</var>', strFromNodes(nodes))

        sEmph = Stream("hello *world*", config=ParseConfig(markdownInline=True))
        parseInlineNodes(sEmph, 0, stopAtNewline=True)
        self.assertTrue(sEmph.openEls.hasEmphDelim)

    def test_canonicalizeShortcuts_invariants_and_ordering(self) -> None:
        # Invariant: `_NON_SHORTCUT_ATTRS` fast path must stay disjoint from all shortcut/contextual attrs.
        contextualAttrs = frozenset({"for", "lt", "data-lt", "link-type", "data-link-type", "type"})
        self.assertTrue(_NON_SHORTCUT_ATTRS.isdisjoint(ATTR_SHORTCUTS))
        self.assertTrue(_NON_SHORTCUT_ATTRS.isdisjoint(config.dfnTypes))
        self.assertTrue(_NON_SHORTCUT_ATTRS.isdisjoint(config.linkTypes))
        self.assertTrue(_NON_SHORTCUT_ATTRS.isdisjoint(contextualAttrs))

        # Ordering: `ATTR_SHORTCUTS` renames and `dfnTypes` expansion must precede contextual `for` checks.
        s = Stream("", config=ParseConfig())
        cases: list[tuple[str, dict[str, str], dict[str, str]]] = [
            # `ignore` -> `bs-ignore` prevents `for` from becoming `data-dfn-for` on `<dfn>`.
            ("dfn", {"ignore": "", "for": "foo"}, {"bs-ignore": "", "for": "foo"}),
            ("dfn", {"for": "foo"}, {"data-dfn-for": "foo"}),
            # Boolean dfn type or `dfn-type` shortcut sets `data-dfn-type` so heading `for` becomes `data-dfn-for`.
            ("h2", {"dfn": "", "for": "foo"}, {"data-dfn-type": "dfn", "data-dfn-for": "foo"}),
            ("h2", {"dfn-type": "property", "for": "foo"}, {"data-dfn-type": "property", "data-dfn-for": "foo"}),
            ("h2", {"for": "foo"}, {"for": "foo"}),
            # `attribute-info` / `dict-member-info` -> `bs-*-info` so `<span>` `for` becomes `bs-for`.
            ("span", {"attribute-info": "", "for": "Foo/bar"}, {"bs-attribute-info": "", "bs-for": "Foo/bar"}),
            ("span", {"dict-member-info": "", "for": "Foo/bar"}, {"bs-dict-member-info": "", "bs-for": "Foo/bar"}),
            ("span", {"for": "Foo/bar"}, {"for": "Foo/bar"}),
            # `<index>` owns `export`/`noexport`/`spec`/`status` while still rewriting other shortcuts like `include-if`.
            (
                "index",
                {"export": "yes", "spec": "css-values-3", "status": "TR", "for": "env()", "include-if": "ED"},
                {"export": "yes", "spec": "css-values-3", "status": "TR", "for": "env()", "bs-include-if": "ED"},
            ),
            ("index", {"noexport": ""}, {"noexport": ""}),
            (
                "div",
                {"export": "", "spec": "css-values-3", "status": "TR"},
                {"data-export": "", "bs-link-spec": "css-values-3", "bs-link-status": "TR"},
            ),
        ]
        for tag, rawAttrs, expected in cases:
            with self.subTest(tag=tag, rawAttrs=rawAttrs):
                attrs = dict(rawAttrs)
                canonicalizeShortcuts(tag, attrs, s, 0)
                self.assertEqual(attrs, expected)

    def test_l_element_merges_classes_with_autolink(self) -> None:
        src = '<l class="extra another"><<length>></l> <l class="extra">\'color\'</l> <l class="extra" data-x="1">[=bar=]</l>'
        nodes = initialDocumentParse(src, ParseConfig())
        _, _, body = buildDocument(nodes)
        links = list(body.iterElements("a"))
        self.assertEqual(len(links), 3)
        self.assertEqual(links[0].classes, {"production", "extra", "another"})
        self.assertEqual(links[1].classes, {"property", "extra"})
        self.assertEqual(links[2].classes, {"extra"})
        self.assertEqual(links[2].get("data-x"), "1")

    def test_closeOpenElements_stopper_scope(self) -> None:
        # Stopper <p> with nothing above it must not be popped or reported as unclosed.
        s1 = Stream("<section><p>", config=ParseConfig())
        outer = StartTag(s=s1, start=0, end=9, tag="section")
        stopperP = StartTag(s=s1, start=9, end=12, tag="p")
        s1.openEls.pushEntry(TagStackEntry(outer, s1.openEls.opaqueTags))
        s1.openEls.pushEntry(TagStackEntry(stopperP, s1.openEls.opaqueTags))
        buf1 = io.StringIO()
        with m.newMessageState(fh=buf1, printMode="plain", dieOn="nothing"):
            endNodes1 = closeOpenElements(s1, context=stopperP)
        self.assertEqual(endNodes1, [])
        self.assertEqual(buf1.getvalue(), "")
        self.assertEqual([e.startTag for e in s1.openEls.tags], [outer, stopperP])

        # Trailing <p> above stopper is closed silently without touching stopper or below.
        s2 = Stream("<section><div><p>", config=ParseConfig())
        outer2 = StartTag(s=s2, start=0, end=9, tag="section")
        stopperDiv = StartTag(s=s2, start=9, end=14, tag="div")
        innerP = StartTag(s=s2, start=14, end=17, tag="p")
        for st in (outer2, stopperDiv, innerP):
            s2.openEls.pushEntry(TagStackEntry(st, s2.openEls.opaqueTags))
        buf2 = io.StringIO()
        with m.newMessageState(fh=buf2, printMode="plain", dieOn="nothing"):
            endNodes2 = closeOpenElements(s2, context=stopperDiv)
        self.assertEqual([n.tag for n in endNodes2], ["p"])
        self.assertEqual(buf2.getvalue(), "")
        self.assertEqual([e.startTag for e in s2.openEls.tags], [outer2, stopperDiv])

        # Single unclosed element above stopper reports only that element.
        s3 = Stream("<section><div><span>", config=ParseConfig())
        outer3 = StartTag(s=s3, start=0, end=9, tag="section")
        stopper3 = StartTag(s=s3, start=9, end=14, tag="div")
        span3 = StartTag(s=s3, start=14, end=20, tag="span")
        for st in (outer3, stopper3, span3):
            s3.openEls.pushEntry(TagStackEntry(st, s3.openEls.opaqueTags))
        buf3 = io.StringIO()
        with m.newMessageState(fh=buf3, printMode="plain", dieOn="nothing"):
            endNodes3 = closeOpenElements(s3, context=stopper3)
        self.assertEqual([n.tag for n in endNodes3], ["span"])
        self.assertIn("<span> element was still open at the end of the <div> (at 1:10)", buf3.getvalue())
        self.assertNotIn("<section>", buf3.getvalue())
        self.assertEqual([e.startTag for e in s3.openEls.tags], [outer3, stopper3])

        # Multiple unclosed elements above stopper report only those above stopper.
        s4 = Stream("<section><div><b><i>", config=ParseConfig())
        outer4 = StartTag(s=s4, start=0, end=9, tag="section")
        stopper4 = StartTag(s=s4, start=9, end=14, tag="div")
        b4 = StartTag(s=s4, start=14, end=17, tag="b")
        i4 = StartTag(s=s4, start=17, end=20, tag="i")
        for st in (outer4, stopper4, b4, i4):
            s4.openEls.pushEntry(TagStackEntry(st, s4.openEls.opaqueTags))
        buf4 = io.StringIO()
        with m.newMessageState(fh=buf4, printMode="plain", dieOn="nothing"):
            endNodes4 = closeOpenElements(s4, context=stopper4)
        self.assertEqual([n.tag for n in endNodes4], ["i", "b"])
        self.assertIn("2 elements were still open at the end of the <div> (at 1:10)", buf4.getvalue())
        self.assertIn("Open tags: <b> at 1:15, <i> at 1:18", buf4.getvalue())
        self.assertNotIn("<section>", buf4.getvalue())
        self.assertEqual([e.startTag for e in s4.openEls.tags], [outer4, stopper4])

    def test_no_typography_elements(self) -> None:
        # Regression test for issue #2609: curly apostrophes and EOL em-dashes are suppressed
        # inside `<code>`, `<kbd>`, and `<samp>`, while shorthands/markup inside them and prose
        # typography outside them still work normally.
        cfg = ParseConfig(
            algorithm=True,
            dfn=True,
            markdownBlock=True,
            markdownInline=True,
            macros={"SNIP": "can't--\nstop"},
        )
        for tag in ("code", "kbd", "samp"):
            src = (
                "Prose can't--\nstop. "
                + f"<{tag}>Didn't finish--\nnow</{tag}>'s "
                + f"<{tag}><span>won't--\nchange</span></{tag}> "
                + f"<{tag}>[SNIP]</{tag}> "
                + "[SNIP]\n"
            )
            rendered = strFromNodes(initialDocumentParse(src, cfg))
            self.assertIn("Prose can’t —\nstop.", rendered, tag)
            self.assertIn(f">Didn't finish--\nnow</{tag}>’s", rendered, tag)
            self.assertIn(f">won't--\nchange</span></{tag}>", rendered, tag)
            self.assertIn(f">can't--\nstop</{tag}>", rendered, tag)
            self.assertIn(" can’t —\nstop", rendered, tag)

        # Inline shorthands and markup still parse inside `<code>` (it is NOT opaque).
        codeWithShorthands = strFromNodes(
            initialDocumentParse("<code>|x|'s [=foo=]</code>\n", cfg),
        )
        self.assertIn(">x</var>'s <a", codeWithShorthands)
        self.assertNotIn("’", codeWithShorthands)

    def test_html_parse_error_diagnostics(self) -> None:
        # Each malformed HTML construct should emit a single specific, non-cascading error (issue #2637).
        cases = [
            # Attribute values
            ('<div class="foo', "Quoted value for attribute 'class' (opened with \") was never closed."),
            ("<div bar='baz\">", "mismatched quotes?"),
            ("<div class=>", "Missing value after 'class=' (saw '>')."),
            ("<div class=", "Hit EOF while expecting a value for attribute 'class'."),
            ('<p id=rlig-unaffected">', 'missing opening " quote'),
            ('<div title=foo"bar>', "Quote the attribute value"),
            ("<div class=foo<p>", "Unexpected '<' in unquoted value for attribute 'class'"),
            ("<div class=`foo`>", "not backticks"),
            ("<div class=foo`bar>", "Unexpected '`' in unquoted value for attribute 'class'"),
            ("<div class=\u201cfoo\u201d>", "Unexpected curly quote"),
            # Immediately after an attribute
            ('<div class="foo"">', 'extra quote, or an unescaped "'),
            (
                '<div class="foo"bar="baz">',
                "Expected whitespace between attributes (after 'class', before 'bar=\"baz\"').",
            ),
            ('<div class="foo bar="baz">', "missing closing \" on 'class'"),
            ('<div class="foo><p id="bar">', "missing closing \" on 'class'"),
            ('<div class=foo bar">', 'missing opening " quote earlier in the tag'),
            ('<div class"foo">', "missing '=' before \""),
            ("<div class\u201cfoo\u201d>", "Unexpected curly quote"),
            ('<div class="foo"<p>', "Unexpected '<' after attribute 'class'"),
            ('<div class="foo"<!-- c -->>', "HTML comments aren't allowed inside tags"),
            ('<div class="a", id="b">', "separated by whitespace, not ','"),
            ('<div class="a"; id="b">', "separated by whitespace, not ';'"),
            ('<div class="a"\u00a0id="b">', "U+00A0 (NO-BREAK SPACE)"),
            ("<div foo\u200b=bar>", "U+200B (ZERO WIDTH SPACE)"),
            ("<div foo\\=bar>", "Invalid character '\\' in attribute name 'foo'"),
            ('<div class="a")>', "Unexpected character ')' after attribute 'class'"),
            # Start tag / before attribute name
            ("<https://example.com>", "angle-bracketed URL ('<https://example.com>')"),
            ("<mailto:a@example.com>", "angle-bracketed URL ('<mailto:a@example.com>')"),
            ("<div:foo>", "Unexpected ':' in tag name '<div:foo'"),
            ("<foo@bar.com>", "angle-bracketed email address ('<foo@bar.com>')"),
            ("<div /", "Tag <div> wasn't closed at end of file."),
            ("<div / >", "Unexpected '/' followed by whitespace in <div> start tag"),
            ("<img / >", "Unexpected '/' followed by whitespace in <img> start tag"),
            ("<div foo/bar>", "Unexpected '/' in <div> start tag (at '/bar')"),
            ('<div id="b"//>', "Unexpected '/' in <div> start tag (at '//')"),
            ('<div class "foo">', "missing '=' before \""),
            ('<div class="a" ">', "stray quote, or a missing matching quote earlier"),
            ('<div class=foo "bar">', "stray quote, or a missing matching quote earlier"),
            ('<div class=a/b "bar">', "stray quote, or a missing matching quote earlier"),
            ("<div \u201cfoo\u201d>", "Saw curly quote"),
            ("<div =bar>", "Saw '=' in <div> start tag when expecting an attribute name"),
            ("<div <p>", "missing '>' to close <div> (opened at 1:1)"),
            ("<div <!-- c -->>", "HTML comments aren't allowed inside tags"),
            ("<a [notmacro]>", "isn't a valid attribute-list [MACRO]"),
            ("<div\u00a0class=foo>", "U+00A0 (NO-BREAK SPACE)"),
            ("<a\u200b>", "U+200B (ZERO WIDTH SPACE)"),
            ("<div (foo)>", "Unexpected character '(' in <div> start tag (at '(foo)')"),
            # Self-closing `for/>` hint
            ("<a for/>", "(Did you mean for=/?)"),
            # End tags
            ("</ div>", "Unexpected whitespace after '</' in end tag (got '</ div>')"),
            ("</::shadow>", "Invalid end tag name starting with ':' (got '</::shadow>')"),
            ("</div >", "Unexpected whitespace before '>' in end tag </div>."),
            ("</div/>", "End tags can't use self-closing syntax."),
            ("</div />", "End tags can't use self-closing syntax."),
            ("</div<p>", "missing '>' to close </div>"),
            ("</div <p>", "missing '>' to close </div>"),
            ("</var.\n", "before the end of the line. (Did you type '.' instead of '>'?)"),
            ("</div\n<p>", "End tag '</div' wasn't closed with '>' before the end of the line."),
            ('</div class="foo">', "End tag </div> can't have attributes (saw 'class=\"foo\"')."),
            ("</div some text <p>", "End tag '</div' wasn't closed with '>'"),
            ("</div:foo>", "Unexpected character ':' after tag name in end tag '</div'"),
            # Comments
            ("<![CDATA[<p>]]>", "CDATA sections ('<![CDATA[...]]>') aren't supported in HTML"),
            ("<!- foo ->", "with two hyphens"),
            ("<!foo>", "Unexpected '<!' markup declaration '<!foo>'"),
            ("<!-->", "Abruptly closed empty HTML comment ('<!-->')"),
            ("<!--->", "Abruptly closed empty HTML comment ('<!--->')"),
        ]
        cfg = ParseConfig()
        for src, expected in cases:
            buf = io.StringIO()
            rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
            s = Stream(src, cfg)
            node: object
            if src.startswith("</"):
                node, _, _ = parserHtml.parseEndTag(s, 0, reporter=rep)
            elif src.startswith("<!"):
                node, _, _ = parserHtml.parseComment(s, 0, reporter=rep)
            else:
                node, _, _ = parserHtml.parseStartTag(s, 0, reporter=rep)
            out = buf.getvalue().strip()
            self.assertEqual(rep.categoryCounts["fatal"], 1, f"{src!r} emitted:\n{out}")
            self.assertIn(expected, out, f"{src!r} emitted:\n{out}")
            self.assertNotIn("Garbage", out, src)
            self.assertNotIn("unparseable stuff", out, src)
            if src != "<a for/>":
                self.assertIsNone(node, src)

        # `=` in unquoted attribute values remains allowed, and `<for/>` / `<a before/>` don't get the `for=/?` hint.
        for src in ("<a href=https://example.com?a=b>", "<a for=/>"):
            buf = io.StringIO()
            rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
            node, _, _ = parserHtml.parseStartTag(Stream(src, cfg), 0, reporter=rep)
            self.assertIsNotNone(node, src)
            self.assertEqual(rep.categoryCounts["fatal"], 0, buf.getvalue())
        for src in ("<for/>", "<a before/>"):
            buf = io.StringIO()
            rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
            parserHtml.parseStartTag(Stream(src, cfg), 0, reporter=rep)
            self.assertNotIn("for=/?", buf.getvalue(), src)

        # `rawHtml` mode still permits curly quotes in unquoted attribute values.
        buf = io.StringIO()
        rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
        node, _, _ = parserHtml.parseStartTag(
            Stream("<div class=\u201cfoo\u201d>", ParseConfig(rawHtml=True)),
            0,
            reporter=rep,
        )
        self.assertIsNotNone(node)
        self.assertEqual(rep.categoryCounts["fatal"], 0, buf.getvalue())


if __name__ == "__main__":
    unittest.main()
