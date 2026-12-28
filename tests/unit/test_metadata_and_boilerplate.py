from __future__ import annotations

import datetime
import io
import unittest
from collections import defaultdict
from unittest import mock

from bikeshed import InputSource, Spec, boilerplate, doctypes, fingerprinting, h, metadata, repository, retrieve, t
from bikeshed import messages as m
from bikeshed.boilerplate import core as boilerplateCore
from bikeshed.h.dom import E
from bikeshed.h.index import DocumentIndex
from bikeshed.h.tree import Element
from bikeshed.metadata import keys, parsers
from bikeshed.unset import UNSET
from tests.unit.dom_selectors import find, findAll


def _preprocessSpec(bsText: str) -> tuple[Spec, str]:
    """Preprocess an in-memory Bikeshed spec and return `(doc, consoleOutput)`. Caller must close `doc`."""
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


class TestParseEditor(unittest.TestCase):
    """Covers editor metadata parsing permutations (formerly manual tests metadata001-011, metadata013)."""

    def test_editor_permutations(self) -> None:
        cases: list[tuple[str, parsers.Editor]] = [
            ("Example Editor", parsers.Editor(name="Example Editor")),
            ("Example Editor, Company", parsers.Editor(name="Example Editor", org="Company")),
            ("Example Editor, http://example.com", parsers.Editor(name="Example Editor", link="http://example.com")),
            ("Example Editor, foo@example.com", parsers.Editor(name="Example Editor", email="foo@example.com")),
            (
                "Example Editor, http://example.com, foo@example.com",
                parsers.Editor(name="Example Editor", link="http://example.com", email="foo@example.com"),
            ),
            (
                "Example Editor, foo@example.com, http://example.com",
                parsers.Editor(name="Example Editor", link="http://example.com", email="foo@example.com"),
            ),
            (
                "Example Editor, Company, http://example.com",
                parsers.Editor(name="Example Editor", org="Company", link="http://example.com"),
            ),
            (
                "Example Editor, Company, foo@example.com",
                parsers.Editor(name="Example Editor", org="Company", email="foo@example.com"),
            ),
            (
                "Example Editor, Company, http://example.com, foo@example.com",
                parsers.Editor(
                    name="Example Editor",
                    org="Company",
                    link="http://example.com",
                    email="foo@example.com",
                ),
            ),
            (
                "Example Editor, Company, foo@example.com, http://example.com",
                parsers.Editor(
                    name="Example Editor",
                    org="Company",
                    link="http://example.com",
                    email="foo@example.com",
                ),
            ),
            (
                "Example Editor, Company http://example.com/company",
                parsers.Editor(name="Example Editor", org="Company", orglink="http://example.com/company"),
            ),
            (
                'Example Editor, <a href="http://example.com/company">Company</a>',
                parsers.Editor(name="Example Editor", org='<a href="http://example.com/company">Company</a>'),
            ),
            (
                "Example Editor 12345, Megacorp, test@example.test",
                parsers.Editor(name="Example Editor", w3cid="12345", org="Megacorp", email="test@example.test"),
            ),
            (
                "Example Editor, Megacorp, w3cid 67890",
                parsers.Editor(name="Example Editor", w3cid="67890", org="Megacorp"),
            ),
        ]
        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        for raw, expected in cases:
            with self.subTest(editor=raw):
                self.assertEqual(parsers.parseEditor("Editor", raw, 1, reporter=rep), [expected])

    def test_invalid_editor_logs_error(self) -> None:
        buf = io.StringIO()
        rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing")
        res = parsers.parseEditor("Editor", "Name, Org1, Org2, Org3", 1, reporter=rep)
        self.assertEqual(res, [])
        self.assertIn("'Editor' format is", buf.getvalue())

    def test_typed_translation_editor_term_previous_version_and_toc_depth(self) -> None:
        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        self.assertEqual(
            parsers.parseTranslation(
                "Translation",
                "ja https://example.jp, name Japanese, native-name 日本語",
                1,
                reporter=rep,
            ),
            [parsers.Translation(langCode="ja", url="https://example.jp", name="Japanese", nativeName="日本語")],
        )
        self.assertEqual(
            parsers.parseEditorTerm("Editor Term", "Author, Authors", 1, reporter=rep),
            parsers.EditorTerm(singular="Author", plural="Authors"),
        )
        self.assertEqual(
            parsers.parsePreviousVersion("Previous Version", "https://example.com/v1", 1, reporter=rep),
            [parsers.PreviousVersionUrl("https://example.com/v1")],
        )
        self.assertEqual(
            parsers.parsePreviousVersion("Previous Version", "from biblio", 1, reporter=rep),
            [parsers.PreviousVersionBiblio(None)],
        )
        self.assertEqual(
            parsers.parsePreviousVersion("Previous Version", "from biblio foo-1", 1, reporter=rep),
            [parsers.PreviousVersionBiblio("foo-1")],
        )
        self.assertIsNone(metadata.MetadataManager().maxToCDepth)
        self.assertIsNone(parsers.parseMaxToCDepth("Max ToC Depth", "none", 1, reporter=rep))
        self.assertEqual(parsers.parseMaxToCDepth("Max ToC Depth", "3", 1, reporter=rep), 3)
        buf = io.StringIO()
        errRep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing")
        self.assertIs(parsers.parseMaxToCDepth("Max ToC Depth", "9", 1, reporter=errRep), UNSET)
        self.assertIn("Max ToC Depth", buf.getvalue())

    def test_editor_rendering_in_metadata_section(self) -> None:
        bs = """<h1>Foo</h1>
<pre class=metadata>
Group: test
Shortname: foo
Level: 1
Status: LS
ED: http://example.com/foo
Abstract: Test
Editor: Editor One 12345, Megacorp http://example.com/co, http://example.com/ed, ed@example.com
Editor: Editor Two, <a href="http://example.com/company">Company</a>
</pre>
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            dds = findAll("div[data-fill-with=spec-metadata] dd.editor", doc)
            self.assertEqual(len(dds), 2)
            self.assertEqual(dds[0].get("data-editor-id"), "12345")
            html0 = h.innerHTML(dds[0])
            self.assertIn('href="http://example.com/ed"', html0)
            self.assertIn('href="http://example.com/co"', html0)
            self.assertIn('href="mailto:ed@example.com"', html0)
            # HTML in org is escaped rather than injected as raw HTML
            html1 = h.innerHTML(dds[1])
            self.assertIn('&lt;a href="http://example.com/company"&gt;Company&lt;/a&gt;', html1)


class TestMetadataParsingAndRendering(unittest.TestCase):
    """Covers metadata012, 014-020, metadata-order001, merge-metadata001."""

    def test_multiline_metadata_paragraphs(self) -> None:
        text = """<pre class=metadata>
Title: Foo
Shortname: foo
Group: test
Status: LS
ED: http://example.com/foo
Editor: Example Editor
Abstract: Test multi-line metadatas.
 Second line of the paragraph.

 Second paragraph in the abstract.
 And second line in the second paragraph.
</pre>
"""
        md = metadata.resolve(metadata.parse(text))
        self.assertEqual(
            md.abstract,
            [
                "Test multi-line metadatas.",
                "Second line of the paragraph.",
                "",
                "Second paragraph in the abstract.",
                "And second line in the second paragraph.",
            ],
        )
        doc, console = _preprocessSpec(text)
        with doc:
            self.assertEqual(console, "")
            absPs = findAll("div[data-fill-with=abstract] p", doc)
            self.assertEqual(len(absPs), 2)
            self.assertIn("Second line of the paragraph.", absPs[0].textContent())
            self.assertIn("And second line in the second paragraph.", absPs[1].textContent())

    def test_known_keys_lowercase_lookup_and_display_names(self) -> None:
        for normKey, mdSpec in keys.KNOWN_KEYS.items():
            self.assertEqual(normKey, normKey.lower())
            self.assertEqual(normKey, mdSpec.humanName.lower())

        # Case-insensitive parsing (including acronyms, HTML tags, and lowercase multiline keys)
        text = """<pre class=metadata>
title: Case Insensitive Keys
shortname: case-test
group: test
status: LS
ed: https://example.com/ed
canonical url: https://example.com/canon
USE <I> AUTOLINKS: yes
wpt display: closed
inline github issues: title
prepare for tr: yes
max toc depth: 3
editor: Example Editor
abstract: First paragraph.

  Second paragraph.
</pre>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            layer = metadata.parse(text)
        self.assertEqual(buf.getvalue(), "")
        md = metadata.resolve(layer)
        self.assertEqual(md.ED, "https://example.com/ed")
        self.assertEqual(md.canonicalURL, "https://example.com/canon")
        self.assertTrue(md.useIAutolinks)
        self.assertEqual(md.wptDisplay, "closed")
        self.assertEqual(md.inlineGithubIssues, "title")
        self.assertTrue(md.prepTR)
        self.assertEqual(md.maxToCDepth, 3)
        self.assertEqual(md.abstract, ["First paragraph.", "", "Second paragraph."])
        # allData stores canonical humanName; values/explicitAttrs store canonical attrNames
        self.assertEqual(layer.allData["Use <i> Autolinks"], ["yes"])
        self.assertEqual(layer.allData["WPT Display"], ["closed"])
        self.assertEqual(layer.allData["Canonical URL"], ["https://example.com/canon"])
        self.assertIn("useIAutolinks", layer.values)
        self.assertIn("inlineGithubIssues", layer.values)
        self.assertIn("useIAutolinks", md.explicitAttrs)

        # CLI --md-* overrides work for lowercase acronyms and multi-word keys
        cliMd = metadata.fromCommandLine(
            [
                "--md-ed=https://example.com/cli-ed",
                "--md-url=https://example.com/cli-url",
                "--md-wpt-display=open",
                "--md-max-toc-depth=2",
            ],
        )
        self.assertEqual(cliMd.values["ED"], "https://example.com/cli-url")
        self.assertEqual(cliMd.values["wptDisplay"], "open")
        self.assertEqual(cliMd.values["maxToCDepth"], 2)
        merged = metadata.resolve(layer, cliMd)
        self.assertEqual(merged.ED, "https://example.com/cli-url")
        self.assertEqual(merged.wptDisplay, "open")
        self.assertEqual(merged.maxToCDepth, 2)

    def test_metadata_error_messages_preserve_display_text(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.MetadataLayer()
            md.addData("wpt display", "bogus")
            md.addData("use <i> autolinks", "bogus")
            md.addData("cg maturity", "bogus")
            md.addData("indent", "not-an-int")
            md.addData("<!-- WPT Path Prefix", "/foo/")
            md.addData("myCustomKey", "val")
        out = buf.getvalue()
        self.assertIn("WPT Display metadata only accepts", out)
        self.assertIn("The Use <i> Autolinks field must be", out)
        self.assertIn("CG Maturity metadata only accepts", out)
        self.assertIn("Error while parsing 'Indent' metadata value:", out)
        self.assertIn('Unknown metadata key "<!-- WPT Path Prefix".', out)
        self.assertIn('Unknown metadata key "myCustomKey".', out)

    def test_html_comments_in_metadata_blocks(self) -> None:
        text = "\n".join(
            [
                "<pre class=metadata>",
                "<!-- Top-level comment -->",
                "<!---->",
                "Title: Comment Test",
                "<!-- Single-line comment with colon: and trailing spaces -->   ",
                "Shortname: comment-test",
                "<!--",
                "Status: IGNORED",
                "Group: ignored",
                "  <!-- nested-looking start is ignored until next end -->",
                "Status: LS",
                "Group: test",
                "ED: https://example.com/comment-test",
                "Editor: Example Editor",
                "Abstract: <!-- inline comment --> First line.",
                "<!-- Unindented comment inside multiline continuation is stripped -->",
                "  <!-- Indented comment is kept as part of the continuation value -->",
                "  Second line <!-- kept literal --> here.",
                "!Link: https://example.com/?resolution=--->open",
                "</pre>",
                "",
            ],
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(metadata.parse(text))
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual(md.title, "Comment Test")
        self.assertEqual(md.rawStatus, "LS")
        self.assertEqual(md.rawGroup, "test")
        self.assertEqual(
            md.abstract,
            [
                "<!-- inline comment --> First line.",
                "<!-- Indented comment is kept as part of the continuation value -->",
                "Second line <!-- kept literal --> here.",
            ],
        )
        self.assertEqual(md.otherMetadata["Link"], ["https://example.com/?resolution=--->open"])

    def test_html_comments_in_metadata_strict_errors_and_edges(self) -> None:
        # 1. `<!--` not at column 0 (either inline or indented) is literal, not a metadata comment
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            metadata.parse("<pre class=metadata>\nFoo <!--: bar baz -->\n</pre>\n")
        self.assertIn('Unknown metadata key "Foo <!--".', buf.getvalue())

        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            metadata.parse("<pre class=metadata>\n  <!-- indented comment at top -->\n</pre>\n")
        self.assertIn("Incorrectly formatted metadata line:", buf.getvalue())

        # 2. Single-line comment with trailing text after first `-->` errors and closes the comment
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(
                metadata.parse(
                    "\n".join(
                        [
                            "<pre class=metadata>",
                            "<!-- a --> Title: Not Parsed",
                            "<!-- one --> <!-- two -->",
                            "Shortname: after-errors",
                            "</pre>",
                            "",
                        ],
                    ),
                ),
            )
        out = buf.getvalue()
        self.assertEqual(out.count("Significant text isn't allowed after '-->'"), 2)
        self.assertIn("LINE 2:", out)
        self.assertIn("LINE 3:", out)
        self.assertIsNone(md.title)
        self.assertEqual(md.displayShortname, "after-errors")

        # 3. Multi-line comment with trailing text on closing line errors and closes the comment
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(
                metadata.parse(
                    "\n".join(
                        [
                            "<pre class=metadata>",
                            "<!--",
                            "body --> trailing",
                            "Title: Still Parsed",
                            "</pre>",
                            "",
                        ],
                    ),
                ),
            )
        out = buf.getvalue()
        self.assertIn("LINE 3: Significant text isn't allowed after '-->'", out)
        self.assertEqual(md.title, "Still Parsed")

        # 4. `<!-->` and `<!--->` do not overlap/self-close; they wait for a real `-->`
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(
                metadata.parse(
                    "\n".join(
                        [
                            "<pre class=metadata>",
                            "<!-->",
                            "Title: Inside Comment",
                            "-->",
                            "<!--->",
                            "Shortname: Inside Comment",
                            "-->",
                            "Group: real-group",
                            "</pre>",
                            "",
                        ],
                    ),
                ),
            )
        self.assertEqual(buf.getvalue(), "")
        self.assertIsNone(md.title)
        self.assertIsNone(md.displayShortname)
        self.assertEqual(md.rawGroup, "real-group")

        # 5. Unclosed comment reports the opening line and does not bleed into a later block
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(
                metadata.parse(
                    "\n".join(
                        [
                            "<pre class=metadata>",
                            "Title: Block 1",
                            "<!-- unclosed",
                            "Shortname: swallowed",
                            "</pre>",
                            "<pre class=metadata>",
                            "Group: block2",
                            "</pre>",
                            "",
                        ],
                    ),
                ),
            )
        out = buf.getvalue()
        self.assertIn("LINE 3: Unclosed HTML comment in metadata block.", out)
        self.assertEqual(md.title, "Block 1")
        self.assertIsNone(md.displayShortname)
        self.assertEqual(md.rawGroup, "block2")

    def test_sparse_metadata_layers_and_reset_metadata(self) -> None:
        # 0. Built-in seeded flags are populated by resolve() without marking them as explicitAttrs.
        bareDefaults = metadata.resolve()
        self.assertTrue("css" in bareDefaults.markupShorthands)
        self.assertTrue("mixed-indents" in bareDefaults.complainAbout)
        self.assertTrue("missing-exposed" in bareDefaults.complainAbout)
        self.assertTrue("missing-manual-idl-dfns" in bareDefaults.complainAbout)
        self.assertTrue("unmatched-idl-dfns" in bareDefaults.complainAbout)
        self.assertEqual(bareDefaults.explicitAttrs, set())

        # 1. Pre-seeded BoolSet defaults in _DEFAULT_LAYER do not clobber lower layers.
        defaults = metadata.fromJson(
            '{"Markup Shorthands": "css no, dfn no", "Complain About": "mixed-indents no, missing-exposed no, missing-manual-idl-dfns no, unmatched-idl-dfns no", "Boilerplate": "footer off"}',
            source="defaults",
        )
        docLayer = metadata.MetadataLayer()
        docLayer.addData("Markup Shorthands", "markdown yes")
        docLayer.addData("Complain About", "broken-links yes")
        resolved = metadata.resolve(defaults, docLayer)
        self.assertFalse("css" in resolved.markupShorthands)
        self.assertFalse("dfn" in resolved.markupShorthands)
        self.assertTrue("biblio" in resolved.markupShorthands)
        self.assertTrue("markdown-inline" in resolved.markupShorthands)
        self.assertFalse("mixed-indents" in resolved.complainAbout)
        self.assertFalse("missing-exposed" in resolved.complainAbout)
        self.assertFalse("missing-manual-idl-dfns" in resolved.complainAbout)
        self.assertFalse("unmatched-idl-dfns" in resolved.complainAbout)
        self.assertTrue("broken-links" in resolved.complainAbout)
        self.assertFalse("footer" in resolved.boilerplate)
        self.assertTrue("header" in resolved.boilerplate)

        # 2. Reset Metadata resets BoolSets to bare empty (dropping built-in seeded entries, keeping default polarity).
        resetLayer = metadata.MetadataLayer()
        resetLayer.addData("Markup Shorthands", "markdown yes")
        resetLayer.addData("Complain About", "broken-links yes")
        resetLayer.addData("Reset Metadata", "Markup Shorthands, Complain About, Boilerplate")
        resetResolved = metadata.resolve(defaults, resetLayer)
        self.assertEqual(
            {k for k, v in resetResolved.markupShorthands.items() if v},
            {"markdown-inline"},
        )
        self.assertFalse("biblio" in resetResolved.markupShorthands)
        self.assertEqual(
            {k for k, v in resetResolved.complainAbout.items() if v},
            {"broken-links"},
        )
        self.assertFalse("mixed-indents" in resetResolved.complainAbout)
        self.assertFalse("missing-exposed" in resetResolved.complainAbout)
        self.assertFalse("missing-manual-idl-dfns" in resetResolved.complainAbout)
        self.assertFalse("unmatched-idl-dfns" in resetResolved.complainAbout)
        self.assertTrue(resetResolved.boilerplate.default)
        self.assertTrue("footer" in resetResolved.boilerplate)

        # 3. Reset Metadata clears prior layers for lists, dicts, Link Defaults, custom !keys, and scalars (incl. synonyms),
        #    while preserving all entries written within the resetting layer regardless of line order.
        base = metadata.MetadataLayer()
        base.addData("Editor", "Base Editor")
        base.addData("Text Macro", "FOO base")
        base.addData("Highlight Grammar", "foo base.json")
        base.addData("Translate IDs", "old-a new-a")
        base.addData("Link Defaults", "spec-a (dfn) widget")
        base.addData("!Participate", "https://example.com/old")
        base.addData("!Keep", "still-here")
        base.addData("Indent", "2")
        base.addData("ED", "https://example.com/ed")

        override = metadata.MetadataLayer()
        override.addData("Editor", "New Editor One")
        override.addData("Reset Metadata", "Editor, Text Macro, Highlight Grammar, Translate IDs")
        override.addData("Reset Metadata", "Link Defaults, !Participate, Indent, URL")
        override.addData("Editor", "New Editor Two")
        override.addData("!Participate", "https://example.com/new")

        afterReset = metadata.resolve(base, override)
        self.assertEqual(
            afterReset.editors,
            [parsers.Editor(name="New Editor One"), parsers.Editor(name="New Editor Two")],
        )
        self.assertEqual(afterReset.customTextMacros, [])
        self.assertEqual(afterReset.highlightGrammars, {})
        self.assertEqual(afterReset.translateIDs, {})
        self.assertEqual(dict(afterReset.linkDefaults), {})
        self.assertEqual(afterReset.otherMetadata, {"Keep": ["still-here"], "Participate": ["https://example.com/new"]})
        self.assertEqual(afterReset.indent, 4)
        self.assertNotIn("indent", afterReset.explicitAttrs)
        self.assertIsNone(afterReset.ED)

        # 4. merge() is associative when an intermediate layer resets Markup Shorthands.
        cli = metadata.fromCommandLine(["--md-markup-shorthands=css yes"])
        left = metadata.resolve(metadata.merge(defaults, resetLayer), cli)
        right = metadata.resolve(defaults, metadata.merge(resetLayer, cli))
        self.assertEqual(dict(left.markupShorthands), dict(right.markupShorthands))
        self.assertEqual(
            {k for k, v in left.markupShorthands.items() if v},
            {"markdown-inline", "css"},
        )

        # 5. Link Defaults appends per-key entries without aliasing source layers; Translate IDs merges flat dicts.
        extraLinks = metadata.MetadataLayer()
        extraLinks.addData("Link Defaults", "spec-b (dfn) widget")
        extraLinks.addData("Translate IDs", "old-b new-b")
        mergedLinks = metadata.resolve(base, extraLinks)
        self.assertEqual(
            mergedLinks.linkDefaults["widget"],
            [("spec-a", "dfn", None, None), ("spec-b", "dfn", None, None)],
        )
        self.assertEqual(base.values["linkDefaults"]["widget"], [("spec-a", "dfn", None, None)])
        self.assertEqual(mergedLinks.translateIDs, {"old-a": "new-a", "old-b": "new-b"})

        # 6. Invalid scalar values do not clobber lower layers, while explicit None values do.
        validBase = metadata.MetadataLayer()
        validBase.addData("Max ToC Depth", "3")
        validBase.addData("Dark Mode", "no")
        validBase.addData("Tracking Vector Image", "https://example.com/pixel.png")

        badOverride = metadata.MetadataLayer()
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            badOverride.addData("Max ToC Depth", "99")
            badOverride.addData("Dark Mode", "maybe-not")
        kept = metadata.resolve(validBase, badOverride)
        self.assertEqual(kept.maxToCDepth, 3)
        self.assertFalse(kept.darkMode)

        explicitNone = metadata.MetadataLayer()
        explicitNone.addData("Max ToC Depth", "none")
        explicitNone.addData("Tracking Vector Image", "none")
        cleared = metadata.resolve(validBase, explicitNone)
        self.assertIsNone(cleared.maxToCDepth)
        self.assertIsNone(cleared.trackingVectorImage)

        # 7. Reset Metadata validates empty, bare `!`, self-reset, and unknown key names.
        errBuf = io.StringIO()
        with m.newMessageState(fh=errBuf, printMode="plain", dieOn="nothing", printOn="everything"):
            badReset = metadata.MetadataLayer()
            badReset.addData("Reset Metadata", "  , ")
            badReset.addData("Reset Metadata", "!, Reset Metadata, Bogus Key")
        errOut = errBuf.getvalue()
        self.assertIn("Reset Metadata requires at least one metadata key name.", errOut)
        self.assertIn('Empty custom metadata key "!" in Reset Metadata.', errOut)
        self.assertIn("'Reset Metadata' cannot reset itself.", errOut)
        self.assertIn('Unknown metadata key "Bogus Key" in Reset Metadata.', errOut)

    def test_custom_admonition_classes_from_metadata(self) -> None:
        text = """<pre class=metadata>
Title: Admonition Classes Test
Shortname: admonitions
Group: test
Status: LS
ED: http://example.com/admonitions
Editor: Example Editor
Abstract: Custom admonition classes.
Boilerplate: feedback-header yes
Note Class: my-note
Issue Class: XXX
Assertion Class: my-assert
Advisement Class: my-adv
</pre>

Note: A custom note.

<div class=my-note id=custom-note-box heading="Note Title">Body.</div>

Issue: A custom issue.

Issue(99): A remote issue.

<div class=XXX heading="Issue Title">Body.</div>

Assert: A custom assertion.

Advisement: A custom advisement.
"""
        doc, console = _preprocessSpec(text)
        with doc:
            self.assertEqual(console, "")
            notes = h.findByClass(doc, "my-note")
            self.assertEqual(len(notes), 2)
            # Custom note with id gets a self-link, and heading="" gets NOTE: prefix.
            self.assertIsNotNone(h.findFirstByClass(notes[1], "self-link"))
            noteMarker = h.findFirstByClass(notes[1], "marker")
            assert noteMarker is not None
            self.assertEqual(noteMarker.textContent(), "NOTE: Note Title")

            # Custom issues get auto-generated IDs, self-links, remote issue links,
            # ISSUE: heading markers, and populate the Issues Index + metadata link.
            self.assertIn(("Inline In Spec", "#issues-index"), doc.md.issues)
            issuesHeading = find("#issues-index", doc)
            assert issuesHeading is not None
            issuesIndexDiv = issuesHeading.nextSiblingElement()
            assert issuesIndexDiv is not None
            self.assertEqual(len(h.findByClass(issuesIndexDiv, "XXX")), 3)
            mainIssues = [el for el in h.findByClass(doc, "XXX") if not el.hasAncestor(lambda a: a is issuesIndexDiv)]
            self.assertEqual(len(mainIssues), 3)
            for issueEl in mainIssues:
                issueId = issueEl.get("id")
                assert issueId is not None
                self.assertTrue(issueId.startswith("issue-"))
                self.assertIsNotNone(h.findFirstByClass(issueEl, "self-link"))
            self.assertIn("https://github.com/test/test/issues/99", h.innerHTML(mainIssues[1]))
            issueMarker = h.findFirstByClass(mainIssues[2], "marker")
            assert issueMarker is not None
            self.assertEqual(issueMarker.textContent(), "ISSUE: Issue Title")

            self.assertEqual(len(h.findByClass(doc, "my-assert")), 1)
            self.assertEqual(len(h.findByClass(doc, "my-adv")), 1)

    def test_admonition_class_metadata_validation(self) -> None:
        # Leading/trailing whitespace is stripped; valid HTML class tokens pass.
        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing", printOn="everything")
        self.assertEqual(parsers.parseHtmlClass("Issue Class", "  XXX  ", None, reporter=rep), "XXX")
        self.assertEqual(parsers.parseHtmlClass("Note Class", "my_note:2", None, reporter=rep), "my_note:2")

        # Empty, multi-token, control-char, and noncharacter values fail and return UNSET.
        for badVal in ("", "   ", "two classes", "tab\there", "ctrl\x07char", "nonchar\ufdd0"):
            with self.subTest(badVal=repr(badVal)):
                buf = io.StringIO()
                errRep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
                parsed = parsers.parseHtmlClass("Issue Class", badVal, lineNum=5, reporter=errRep)
                self.assertIs(parsed, UNSET)
                self.assertEqual(errRep.categoryCounts["fatal"], 1)
                self.assertIn("must be a single valid HTML class name", buf.getvalue())

        # End-to-end metadata parsing rejects invalid admonition class values and keeps defaults.
        badMeta = "\n".join(
            [
                "<pre class=metadata>",
                "Note Class:",
                "Issue Class: foo bar",
                "Assertion Class: ok-assert",
                "Advisement Class:   ok-adv  ",
                "</pre>",
            ],
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            md = metadata.resolve(metadata.parse(badMeta))
            fatalCount = m.getState().categoryCounts["fatal"]
        self.assertEqual(md.noteClass, "note")
        self.assertEqual(md.issueClass, "issue")
        self.assertEqual(md.assertionClass, "ok-assert")
        self.assertEqual(md.advisementClass, "ok-adv")
        self.assertEqual(fatalCount, 2)

    def test_custom_metadata_order_and_merging_and_level_macros(self) -> None:
        bs = """<h1>Foo</h1>
<pre class=metadata>
Group: test
Shortname: foo
Level: 2.1
Status: LS
ED: http://example.com/foo
Abstract: Test
Editor: Example Editor
!This version: extra-version
!Foo: Foo
!Bar: Bar
!Baz: Baz
!Aaa: Aaa
!Aaa: Bbb
!Zzz: Zzz
</pre>

<p id=macros>[VSHORTNAME] / [LEVEL]</p>
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            p = find("#macros", doc)
            assert p is not None
            self.assertEqual(p.textContent(), "foo-2.1 / 2.1")

            metaDl = find("div[data-fill-with=spec-metadata] dl", doc)
            assert metaDl is not None
            dtTexts = [dt.textContent().rstrip(":") for dt in h.findByTag(metaDl, "dt")]
            self.assertEqual(dtTexts, ["This version", "Editor", "Foo", "Bar", "Baz", "Aaa", "Zzz"])
            # !This version merged as a second <dd> under "This version"
            children = metaDl.elementChildren()
            self.assertEqual(children[0].tag, "dt")
            self.assertEqual(children[1].tag, "dd")
            self.assertEqual(children[2].tag, "dd")
            self.assertEqual(children[2].textContent(), "extra-version")
            # Repeated !Aaa produces two <dd> entries
            aaaIdx = [el.textContent() for el in children].index("Aaa:")
            self.assertEqual(children[aaaIdx + 1].textContent(), "Aaa")
            self.assertEqual(children[aaaIdx + 2].textContent(), "Bbb")

    def test_metadata_order_and_include_and_inline_html(self) -> None:
        bs = """<pre class='metadata'>
Title: Test
Shortname: your-spec
Level: 1
Status: LS
Group: test
URL: http://example.com/url-this-spec-will-live-at
Editor: Your Name
Abstract: Test
Version History: http://example.com/foo
!Foo: some foo
!Bar: link to [[#intro]] <b>bold</b> bar <b>more bold</b> more bar
!Bar2: link to [[#intro]] <b>bold</b> bar <b>more bold</b> more bar
!Baz: some baz
!Version History: foo <b>bold</b> bar <b>more bold</b> baz
Metadata Include: Foo no, Editor no, Baz yes
Metadata Order: Version History, Bar, *, !*
</pre>

Introduction {#intro}
=====================
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            metaDl = find("div[data-fill-with=spec-metadata] dl", doc)
            assert metaDl is not None
            dtTexts = [dt.textContent().rstrip(":") for dt in h.findByTag(metaDl, "dt")]
            self.assertEqual(dtTexts, ["Version History", "Bar", "This version", "Bar2", "Baz"])
            # Check mixed inline elements and section link in Bar
            barDd = metaDl.elementChildren()[4]
            self.assertEqual(barDd.tag, "dd")
            inlines = findAll("a, b", barDd)
            self.assertEqual([c.tag for c in inlines], ["a", "b", "b"])
            self.assertEqual(inlines[0].get("href"), "#intro")

    def test_tr_ed_and_canonical_url_variants(self) -> None:
        # ED with TR link -> canonical defaults to TR
        bsEd = """<h1>Foo</h1>
<pre class=metadata>
Group: test
Shortname: foo
Level: 1
Status: LS
ED: http://example.com/foo
TR: https://example.com/TR/foo
Abstract: Test TR link from ED.
Editor: Example Editor
</pre>
"""
        doc, console = _preprocessSpec(bsEd)
        with doc:
            self.assertEqual(console, "")
            canon = find("link[rel=canonical]", doc)
            assert canon is not None
            self.assertEqual(canon.get("href"), "https://example.com/TR/foo")
            self.assertIn("Latest published version:", find("div[data-fill-with=spec-metadata]", doc).textContent())  # type: ignore[union-attr]

        # WD with Canonical URL: ED
        bsWd = """<pre class=metadata>
Title: Foo
Group: csswg
Shortname: foo
Level: 1
Status: WD
Work Status: testing
ED: http://example.com/foo
TR: https://example.com/TR/foo
Canonical URL: ED
Abstract: Test ED link from WD.
Editor: Example Editor
</pre>
"""
        docWd, _ = _preprocessSpec(bsWd)
        with docWd:
            canon = find("link[rel=canonical]", docWd)
            assert canon is not None
            self.assertEqual(canon.get("href"), "http://example.com/foo")
            metaText = find("div[data-fill-with=spec-metadata]", docWd).textContent()  # type: ignore[union-attr]
            self.assertIn("Editor's Draft:", metaText)
            self.assertIn("https://www.w3.org/TR/1970/WD-foo-1-19700101/", metaText)

        # Unleveled WD with explicit Canonical URL
        bsUnleveled = """<pre class=metadata>
Title: Foo
Group: csswg
Shortname: foo
Level: None
Status: WD
Work Status: testing
ED: http://example.com/foo
TR: https://example.com/TR/foo
Canonical URL: http://example.com/
Abstract: Test unleveled WD.
Editor: Example Editor
</pre>
"""
        docUn, _ = _preprocessSpec(bsUnleveled)
        with docUn:
            canon = find("link[rel=canonical]", docUn)
            assert canon is not None
            self.assertEqual(canon.get("href"), "http://example.com/")
            metaText = find("div[data-fill-with=spec-metadata]", docUn).textContent()  # type: ignore[union-attr]
            self.assertIn("https://www.w3.org/TR/1970/WD-foo-19700101/", metaText)

    def test_multiple_metadata_blocks_and_late_metadata_error(self) -> None:
        bsMulti = """<!--
<pre class=metadata>
Title: Commented-out metadata
</pre>
<h1>Commented-out heading</h1>
-->
<h1>Fallback Heading</h1>
<pre class=metadata>
Group: test
Shortname: multi
Level: 1
Status: LS
ED: http://example.com/multi
Abstract: Test
Editor: Example Editor
</pre>
<pre class=metadata>
Title: Overridden Title
</pre>
<xmp><pre class=metadata>Title: Inside XMP</pre></xmp>
```html
<pre class=metadata>Title: Inside Fence</pre>
```
<style>/* <pre class=metadata>Title: Inside Style</pre> */</style>
<script>/* <pre class=metadata>Title: Inside Script</pre> */</script>
"""
        doc, console = _preprocessSpec(bsMulti)
        with doc:
            self.assertEqual(console, "")
            self.assertEqual(doc.md.title, "Overridden Title")

        # Late metadata block past the 16 KB front-of-document scan limit emits a fatal error,
        # while a late <xmp> containing a metadata example does not.
        filler = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor.\n") * 250
        bsLate = (
            """<pre class=metadata>
Title: Late Metadata Test
Group: test
Shortname: late
Level: 1
Status: LS
ED: http://example.com/late
Abstract: Test
Editor: Example Editor
</pre>
"""
            + filler
            + "\n<xmp>\n<pre class=metadata>\nTitle: Inside Late XMP\n</pre>\n</xmp>\n"
            + "\n<pre class=metadata>\nTitle: Too Late Title\n</pre>\n"
        )
        docLate, consoleLate = _preprocessSpec(bsLate)
        with docLate:
            self.assertEqual(docLate.md.title, "Late Metadata Test")
            self.assertIn("Found a metadata block too far down in the document", consoleLate)
            self.assertEqual(consoleLate.count("too far down"), 1)


class TestExpiryNotice(unittest.TestCase):
    """Covers metadata-expires001-006 deterministically without depending on wall-clock year."""

    def _checkExpiry(self, expiresVal: str, *, fakeToday: datetime.date) -> tuple[bool, bool]:
        bs = f"""<pre class=metadata>
Title: test
Group: test
Shortname: test
Status: LS
Editor: Someone
Abstract: Test
Date: 1970-01-01
Expires: {expiresVal}
</pre>
Body text.
"""

        class _FixedDatetime(datetime.datetime):
            @classmethod
            def utcnow(cls) -> t.Self:
                return cls(fakeToday.year, fakeToday.month, fakeToday.day)

        with mock.patch.object(boilerplateCore, "datetime", _FixedDatetime):
            doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            return doc.body.hasClass("warning-expired"), doc.body.hasClass("warning-expires")

    def test_expiry_modes(self) -> None:
        today = datetime.date(2025, 6, 1)
        # Expired on publication date
        self.assertEqual(self._checkExpiry("1970-01-01", fakeToday=today), (True, False))
        # Expires in the future
        self.assertEqual(self._checkExpiry("2030-01-01", fakeToday=today), (False, True))
        # Short ISO duration (1970-01-01 + 1 week < today)
        self.assertEqual(self._checkExpiry("P1W", fakeToday=today), (True, False))
        # Long ISO duration (1970-01-01 + 60 years > today)
        self.assertEqual(self._checkExpiry("P60Y", fakeToday=today), (False, True))
        # Never expires
        self.assertEqual(self._checkExpiry("never", fakeToday=today), (False, False))
        # Expired before publication date
        self.assertEqual(self._checkExpiry("1960-01-01", fakeToday=today), (True, False))


class TestPreviousVersions(unittest.TestCase):
    """Covers previous-versions-001 through previous-versions-007."""

    BIBLIO_BLOCK = """
<pre class=biblio>
{
    "foo-bar-1": {
        "href": "http://www.w3.org/TR/foo-bar-1/",
        "title": "Foo Bar Level 1"
    },
    "foo-bar-1-20100102": {
        "href": "http://www.w3.org/TR/CR-foo-bar-1-20100102/",
        "title": "Foo Bar Level 1"
    },
    "foo-bar-1-20200202": {
        "href": "http://www.w3.org/TR/CR-foo-bar-1-20200202/",
        "title": "Foo Bar Level 1"
    },
    "foo-bar-2": {
        "href": "http://www.w3.org/TR/foo-bar-2/",
        "title": "Foo Bar Level 2"
    },
    "foo-bar-2-20100102": {
        "href": "http://www.w3.org/TR/CR-foo-bar-2-20100102/",
        "title": "Foo Bar Level 2"
    }
}
</pre>
"""

    def _runPrevVersion(self, shortname: str, level: str, prevLines: str) -> tuple[list[str], str]:
        bs = f"""<pre class=metadata>
Title: Foo
Group: test
Shortname: {shortname}
Level: {level}
Status: LS
ED: http://example.com/foo
Abstract: Test
Editor: Example Editor
{prevLines}
</pre>
""" + self.BIBLIO_BLOCK
        doc, console = _preprocessSpec(bs)
        with doc:
            prevLinks = [a.get("href") or "" for a in findAll("div[data-fill-with=spec-metadata] a[rel=prev]", doc)]
        return prevLinks, console

    def test_previous_version_biblio_resolution(self) -> None:
        # 001: unleveled 'foo-bar' has no dated biblio entry -> fatal error, no prev link
        links, console = self._runPrevVersion("foo", "1", "Previous Version: from biblio foo-bar")
        self.assertEqual(links, [])
        self.assertIn("couldn't find a dated biblio reference for foo-bar", console)

        # 002: explicit leveled 'foo-bar-1' picks latest date (20200202)
        links, console = self._runPrevVersion("foo", "1", "Previous Version: from biblio foo-bar-1")
        self.assertEqual(links, ["http://www.w3.org/TR/CR-foo-bar-1-20200202/"])
        self.assertNotIn("FATAL ERROR", console)

        # 003: explicit leveled 'foo-bar-2' picks level 2 dated entry
        links, _ = self._runPrevVersion("foo", "1", "Previous Version: from biblio foo-bar-2")
        self.assertEqual(links, ["http://www.w3.org/TR/CR-foo-bar-2-20100102/"])

        # 004: implicit 'from biblio' uses spec's vshortname ('foo-bar-1')
        links, _ = self._runPrevVersion("foo-bar", "1", "Previous Version: from biblio")
        self.assertEqual(links, ["http://www.w3.org/TR/CR-foo-bar-1-20200202/"])

        # 005: implicit 'from biblio' when spec has no matching dated entry -> fatal error
        links, console = self._runPrevVersion("foo-bar", "3", "Previous Version: from biblio")
        self.assertEqual(links, [])
        self.assertIn("couldn't find a dated biblio reference for foo-bar-3", console)

        # 006: without Previous Version metadata, nothing is generated even if biblio matches
        links, _ = self._runPrevVersion("foo-bar", "1", "")
        self.assertEqual(links, [])

        # 007: manual URLs and 'from biblio' can be mixed in order
        mixed = (
            "Previous Version: https://example.com/first\n"
            + "Previous Version: from biblio\n"
            + "Previous Version: https://example.com/third"
        )
        links, _ = self._runPrevVersion("foo-bar", "1", mixed)
        self.assertEqual(
            links,
            [
                "https://example.com/first",
                "http://www.w3.org/TR/CR-foo-bar-1-20200202/",
                "https://example.com/third",
            ],
        )


class TestTrackingVector(unittest.TestCase):
    """Covers fingerprinting metadata options (formerly fingerprint001-006)."""

    def _runFingerprint(self, **mdOverrides: object) -> Element:
        root = Element("html")
        DocumentIndex(root, building=False)
        body = Element("body")
        root.appendChild(Element("head"), body)
        p = E.p({"bs-tracking-vector": ""}, "Some tracking text.")
        body.appendChild(p)

        md = metadata.MetadataManager()
        md.trackingVectorClass = "fingerprinting-vector"
        md.trackingVectorImage = None
        md.trackingVectorImageWidth = "46"
        md.trackingVectorImageHeight = "64"
        md.trackingVectorAltText = "(This is a tracking vector.)"
        md.trackingVectorTitle = "There is a tracking vector here."
        for k, v in mdOverrides.items():
            setattr(md, k, v)

        class _Doc:
            def __init__(self) -> None:
                self.document = root
                self.body = body
                self.md = md

        fingerprinting.addTrackingVector(_Doc())  # type: ignore[arg-type]
        return body

    def test_tracking_vector_options(self) -> None:
        # Default SVG sprite + <use>
        body = self._runFingerprint()
        self.assertIsNotNone(find("svg defs path#b732b3fe", body))
        link = find("p > a.fingerprinting-vector", body)
        assert link is not None
        useEl = find("svg > use", link)
        assert useEl is not None
        self.assertEqual(useEl.get("href"), "#b732b3fe")

        # Tracking Vector Class: none disables injection entirely
        bodyOff = self._runFingerprint(trackingVectorClass=None)
        self.assertIsNone(find("a", bodyOff))
        self.assertIsNone(find("svg", bodyOff))

        # Custom class name
        bodyCls = self._runFingerprint(trackingVectorClass="foo")
        self.assertIsNotNone(find("p > a.foo", bodyCls))

        # Custom image URL + dimensions + alt text -> <img> and no hidden SVG sprite
        bodyImg = self._runFingerprint(
            trackingVectorImage="https://xanthir.com/pony",
            trackingVectorImageWidth="100",
            trackingVectorImageHeight="100",
            trackingVectorAltText="You're welcome!",
        )
        self.assertIsNone(find("svg", bodyImg))
        img = find("p > a > img", bodyImg)
        assert img is not None
        self.assertEqual(img.get("src"), "https://xanthir.com/pony")
        self.assertEqual(img.get("width"), "100")
        self.assertEqual(img.get("height"), "100")
        self.assertEqual(img.get("alt"), "You're welcome!")

        # Custom title with HTML/script is safely serialized as escaped text in <title>
        bodyTitle = self._runFingerprint(trackingVectorTitle='Custom <script>alert("xss")</script>.')
        titleEl = find("p > a > svg > title", bodyTitle)
        assert titleEl is not None
        self.assertEqual(titleEl.textContent(), 'Custom <script>alert("xss")</script>.')
        self.assertIn("&lt;script&gt;", h.innerHTML(titleEl))


class TestCGRedesign(unittest.TestCase):
    """Covers W3C Community Group spec redesign (CG-LIVING / CG-SNAPSHOT) behavior."""

    def _makeDoc(
        self,
        statusName: str = "CG-LIVING",
        groupName: str = "WICG",
        extra: t.Sequence[tuple[str, str]] = (),
    ) -> tuple[object, Element, Element]:
        org = doctypes.Org("W3C")
        group = doctypes.Group(groupName, privSec=False, orgName=org.name, type="cg")
        status = doctypes.Status(statusName, statusName, orgName=org.name)
        dt = doctypes.Doctype(org=org, group=group, status=status)

        root = Element("html")
        DocumentIndex(root, building=False)
        head = Element("head")
        body = Element("body")
        root.appendChild(head, body)

        layer = metadata.MetadataLayer()
        layer.hasMetadata = True
        layer.addData("Title", "Test CG Spec")
        layer.addData("Shortname", "test-cg")
        layer.addData("Status", statusName)
        layer.addData("Editor", "Current Editor")
        layer.addData("Abstract", "Test abstract.")
        layer.addData("Date", "2026-12-04")
        for k, v in extra:
            layer.addData(k, v)
        md = metadata.resolve(layer)

        class _Doc:
            def __init__(self) -> None:
                self.document = root
                self.head = head
                self.body = body
                self.doctype = dt
                self.md = md
                self.macros: t.DefaultDict[str, str] = defaultdict(str)
                self.nodeMacros: dict[str, list[h.ParserNode]] = {}
                self.fillContainers: t.FillContainersT = defaultdict(list)
                self.indentInfo = None
                self.inputSource = InputSource.StringInputSource("", sourceName="<unit-test>")

        return _Doc(), head, body

    def test_add_cg_assets(self) -> None:
        for statusName in ("CG-LIVING", "CG-SNAPSHOT"):
            doc, head, body = self._makeDoc(statusName)
            boilerplate.addCGAssets(doc)  # type: ignore[arg-type]

            links = list(head.iterElements("link"))
            self.assertEqual(
                [el.get("href") for el in links],
                [
                    "https://incubation.w3.org/assets/specs-2026/css/base.css",
                    "https://incubation.w3.org/assets/specs-2026/css/cg-spec.css",
                    "https://incubation.w3.org/assets/specs-2026/css/dark.css",
                ],
            )
            self.assertEqual(links[2].get("class"), "dark-mode")
            self.assertEqual(links[2].get("media"), "(prefers-color-scheme: dark)")

            scripts = list(head.iterElements("script"))
            self.assertEqual(
                [(el.get("src"), el.get("defer")) for el in scripts],
                [
                    ("https://incubation.w3.org/assets/specs-2026/js/cg-fixup.js", ""),
                    ("https://incubation.w3.org/assets/specs-2026/js/dark.js", ""),
                    ("https://incubation.w3.org/assets/specs-2026/js/cg-metadata.js", ""),
                ],
            )
            self.assertEqual(list(body.iterElements("script")), [])

        nonCgDoc, head, body = self._makeDoc("CG-DRAFT")
        boilerplate.addCGAssets(nonCgDoc)  # type: ignore[arg-type]
        self.assertEqual(list(head.iterElements("link")), [])
        self.assertEqual(list(head.iterElements("script")), [])
        self.assertEqual(list(body.iterElements("script")), [])

    def test_metadata_order_default_and_explicit_override(self) -> None:
        # Default for CG-LIVING and CG-SNAPSHOT restricts to Editor / Former Editor.
        for statusName in ("CG-LIVING", "CG-SNAPSHOT"):
            doc, _, _ = self._makeDoc(statusName)
            doc.md.computeImplicitMetadata(doc)  # type: ignore[attr-defined]
            self.assertEqual(doc.md.metadataOrder, ["Editor", "Former Editor"])  # type: ignore[attr-defined]

        # Explicit `Metadata Order: *, !*` must not be clobbered by the default.
        docExplicit, _, _ = self._makeDoc("CG-LIVING", extra=[("Metadata Order", "*, !*")])
        docExplicit.md.computeImplicitMetadata(docExplicit)  # type: ignore[attr-defined]
        self.assertEqual(docExplicit.md.metadataOrder, ["*", "!*"])  # type: ignore[attr-defined]

        # Non-CG status keeps the standard default.
        docEd, _, _ = self._makeDoc("ED")
        docEd.md.computeImplicitMetadata(docEd)  # type: ignore[attr-defined]
        self.assertEqual(docEd.md.metadataOrder, ["*", "!*"])  # type: ignore[attr-defined]

    def test_html_from_md_grid_class_and_former_editors(self) -> None:
        doc, _, _ = self._makeDoc("CG-LIVING")
        doc.md.computeImplicitMetadata(doc)  # type: ignore[attr-defined]
        mdEntries: dict[str, list[t.NodeT | None]] = {
            "This version": [E.a({"href": "https://example.com"}, "https://example.com")],
            "Editor": [E.dd({}, "Current Editor")],
            "Former Editor": [E.dd({}, "Past Editor")],
        }
        dl = boilerplate.htmlFromMd(mdEntries, {}, doc)  # type: ignore[arg-type]
        self.assertTrue(dl.hasClass("grid"))
        self.assertEqual([dt.textContent() for dt in dl.iterElements("dt")], ["Editor:", "Former Editor:"])

        docEd, _, _ = self._makeDoc("ED")
        docEd.md.computeImplicitMetadata(docEd)  # type: ignore[attr-defined]
        dlEd = boilerplate.htmlFromMd(mdEntries, {}, docEd)  # type: ignore[arg-type]
        self.assertFalse(dlEd.hasClass("grid"))

    def test_cg_macros_and_issues_url_validation(self) -> None:
        # 1. Explicit Issue Tracking wins over Repository.
        doc1, _, _ = self._makeDoc(
            "CG-LIVING",
            extra=[
                ("Repository", "w3c/test-cg"),
                ("Issue Tracking", "Tracker https://bugs.example.com/test-cg"),
            ],
        )
        doc1.md.computeImplicitMetadata(doc1)  # type: ignore[attr-defined]
        doc1.md.fillTextMacros(doc1.macros, doc1)  # type: ignore[attr-defined]
        self.assertEqual(doc1.macros["CG-SNAPSHOTS-INDEX"], "https://incubation.w3.org/specs/test-cg/snapshots/")  # type: ignore[attr-defined]
        self.assertEqual(doc1.macros["CG-SNAPSHOT-ADDRESS"], "https://incubation.w3.org/specs/test-cg-20261204/")  # type: ignore[attr-defined]
        self.assertEqual(doc1.macros["CG-ISSUES-URL"], "https://bugs.example.com/test-cg")  # type: ignore[attr-defined]

        # 2. GitHub Repository auto-populates Issue Tracking URL.
        doc2, _, _ = self._makeDoc("CG-LIVING", extra=[("Repository", "w3c/test-cg")])
        doc2.md.computeImplicitMetadata(doc2)  # type: ignore[attr-defined]
        doc2.md.fillTextMacros(doc2.macros, doc2)  # type: ignore[attr-defined]
        self.assertEqual(doc2.macros["CG-ISSUES-URL"], "https://github.com/w3c/test-cg/issues/")  # type: ignore[attr-defined]

        # 3. Non-GitHub Repository (or disabled repository-issue-tracking) falls back to repository.url.
        doc3, _, _ = self._makeDoc("CG-SNAPSHOT")
        doc3.md.repository = repository.UnknownRepository(url="https://code.example.com/test-cg")  # type: ignore[attr-defined]
        doc3.md.computeImplicitMetadata(doc3)  # type: ignore[attr-defined]
        doc3.md.fillTextMacros(doc3.macros, doc3)  # type: ignore[attr-defined]
        self.assertEqual(doc3.macros["CG-ISSUES-URL"], "https://code.example.com/test-cg")  # type: ignore[attr-defined]

        # 4. Missing both Issue Tracking and Repository leaves macro unset and warns on draft/snapshot.
        doc4, _, _ = self._makeDoc("CG-LIVING")
        doc4.md.computeImplicitMetadata(doc4)  # type: ignore[attr-defined]
        doc4.md.fillTextMacros(doc4.macros, doc4)  # type: ignore[attr-defined]
        self.assertNotIn("CG-ISSUES-URL", doc4.macros)  # type: ignore[attr-defined]
        buf4 = io.StringIO()
        with m.newMessageState(fh=buf4, printMode="plain", dieOn="nothing", printOn="everything"):
            doc4.md.validate(doc4)  # type: ignore[attr-defined]
        self.assertIn("CG-ISSUES-URL", buf4.getvalue())

        # 5. Unmaintained CG-LIVING and `Boilerplate: cg-foot off` do not warn when CG-ISSUES-URL is absent.
        for extraKey, extraVal in (("CG Maturity", "unmaintained"), ("Boilerplate", "cg-foot off")):
            docOk, _, _ = self._makeDoc("CG-LIVING", extra=[(extraKey, extraVal)])
            docOk.md.computeImplicitMetadata(docOk)  # type: ignore[attr-defined]
            docOk.md.fillTextMacros(docOk.macros, docOk)  # type: ignore[attr-defined]
            bufOk = io.StringIO()
            with m.newMessageState(fh=bufOk, printMode="plain", dieOn="nothing", printOn="everything"):
                docOk.md.validate(docOk)  # type: ignore[attr-defined]
            self.assertEqual(bufOk.getvalue(), "")

    def test_cg_fill_containers_single_rebuild_fills_status_and_join(self) -> None:
        doc, _, body = self._makeDoc("CG-LIVING")
        body.appendChild(
            E.div({"data-fill-with": "cg-header"}),
            E.dl({"bs-boilerplate": "cg-join"}, E.dd({}, "Join WICG")),
            E.div({"data-fill-with": "cg-foot"}),
        )
        doc.fillContainers = boilerplate.locateFillContainers(doc)  # type: ignore[attr-defined,arg-type]

        fakeIncludes = {
            "cg-header-CG-LIVING": '<div data-fill-with="cg-status-blocks"></div>',
            "cg-foot-draft": '<div data-fill-with="cg-join"></div>',
            "cg-status-blocks-draft": "<p>Living spec notice</p>",
        }
        with mock.patch.object(
            retrieve,
            "retrieveBoilerplateFile",
            side_effect=lambda _doc, name: fakeIncludes[name],
        ):
            boilerplate.addCGHeader(doc)  # type: ignore[arg-type]
            boilerplate.addCGFoot(doc)  # type: ignore[arg-type]
            doc.fillContainers = boilerplate.locateFillContainers(doc)  # type: ignore[attr-defined,arg-type]
            boilerplate.addCGStatusBlocks(doc)  # type: ignore[arg-type]
        boilerplate.addCustomBoilerplate(doc)  # type: ignore[arg-type]

        statusBox = find('[data-fill-with="cg-status-blocks"]', body)
        joinBox = find('[data-fill-with="cg-join"]', body)
        assert statusBox is not None
        assert joinBox is not None
        self.assertIn("Living spec notice", statusBox.textContent())
        self.assertIn("Join WICG", joinBox.textContent())


class TestDataReplaceWith(unittest.TestCase):
    """Covers `data-replace-with` boilerplate containers that unwrap after filling."""

    def test_custom_boilerplate_inside_dl_unwraps_cleanly(self) -> None:
        bs = """<pre class='metadata'>
Title: Replace With Test
Shortname: replace-test
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<dl boilerplate="cg-join">
  <dd><a href="https://example.com/about">Learn</a></dd>
  <dd><a href="https://example.com/join">Join</a></dd>
</dl>
<section id="get-involved">
<dl id="involved-list">
  <dt>Feedback</dt>
  <dd><a href="https://example.com/issues">GitHub</a></dd>
  <dt>Join the group</dt>
  <div data-replace-with="cg-join"></div>
</dl>
</section>
<div id="empty-wrap"><div data-replace-with="never-filled"></div></div>
<div id="fallback-wrap"><div data-replace-with="kept-fallback"><p>Default text</p></div></div>
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            dl = find("#involved-list", doc)
            assert dl is not None
            childTags = [el.tag for el in dl.iterChildElements()]
            self.assertEqual(childTags, ["dt", "dd", "dt", "dd", "dd"])
            self.assertIsNone(find("[data-replace-with]", doc))

            # Empty unfilled `data-replace-with` wrapper is removed entirely.
            emptyWrap = find("#empty-wrap", doc)
            assert emptyWrap is not None
            self.assertEqual(list(emptyWrap.iterChildElements()), [])

            # Unfilled wrapper with fallback content unwraps to leave only the fallback children.
            fallbackWrap = find("#fallback-wrap", doc)
            assert fallbackWrap is not None
            self.assertEqual([el.tag for el in fallbackWrap.iterChildElements()], ["p"])
            self.assertEqual(fallbackWrap.textContent().strip(), "Default text")

    def test_suppressed_boilerplate_and_slim_build_artifact(self) -> None:
        bs = """<pre class='metadata'>
Title: Replace With Options
Shortname: replace-opts
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
Boilerplate: suppressed-box off
Slim Build Artifact: yes
</pre>
<div boilerplate="suppressed-box"><p>Should be removed</p></div>
<div boilerplate="kept-box"><p>Should remain</p></div>
<div id="host">
  <div data-replace-with="suppressed-box"><p>Fallback</p></div>
  <div data-replace-with="kept-box"></div>
</div>
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            self.assertEqual(console, "")
            host = find("#host", doc)
            assert host is not None
            # Suppressed container and its content are gone; kept container unwrapped even with slim build artifact.
            self.assertEqual([el.tag for el in host.iterChildElements()], ["p"])
            self.assertEqual(host.textContent().strip(), "Should remain")

    def test_nested_replace_with_document_order_and_conflict_warning(self) -> None:
        bs = """<pre class='metadata'>
Title: Replace With Edge Cases
Shortname: replace-edge
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<div boilerplate="nested-outer"><div data-replace-with="nested-inner"></div></div>
<div boilerplate="nested-inner"><p>Inner content</p></div>
<div id="nested-host"><div data-replace-with="nested-outer"></div></div>
<div boilerplate="ordered-slot"><p>First wins</p></div>
<div id="order-host">
  <div data-replace-with="ordered-slot"></div>
  <div data-fill-with="ordered-slot"></div>
</div>
<div id="conflict-host">
  <div data-fill-with="both-slot" data-replace-with="other-slot"></div>
</div>
<div boilerplate="both-slot"><p>Kept wrapper</p></div>
"""
        doc, console = _preprocessSpec(bs)
        with doc:
            # Conflict warns and ignores data-replace-with (keeping the data-fill-with wrapper).
            self.assertIn("both data-fill-with and data-replace-with", console)
            conflictHost = find("#conflict-host", doc)
            assert conflictHost is not None
            fillEl = find('[data-fill-with="both-slot"]', conflictHost)
            assert fillEl is not None
            self.assertIsNone(fillEl.get("data-replace-with"))
            self.assertEqual(fillEl.textContent().strip(), "Kept wrapper")

            # Nested `data-replace-with` containers both unwrap cleanly.
            nestedHost = find("#nested-host", doc)
            assert nestedHost is not None
            self.assertEqual([el.tag for el in nestedHost.iterChildElements()], ["p"])
            self.assertEqual(nestedHost.textContent().strip(), "Inner content")

            # Document order is preserved across `data-replace-with` and `data-fill-with`:
            # `ordered-slot` fills the earlier `data-replace-with` container, which then unwraps.
            orderHost = find("#order-host", doc)
            assert orderHost is not None
            orderChildren = list(orderHost.iterChildElements())
            self.assertEqual([el.tag for el in orderChildren], ["p", "div"])
            self.assertEqual(orderChildren[0].textContent().strip(), "First wins")
            self.assertEqual(orderChildren[1].get("data-fill-with"), "ordered-slot")
            self.assertEqual(orderChildren[1].textContent().strip(), "")

    def test_custom_boilerplate_skips_default_fill_and_avoids_duplicate_ids(self) -> None:
        # Regression test for issue #1503: `<div boilerplate=status>` reusing an ID from default
        # `status.include` (like `w3c_process_revision`) must not trigger duplicate-ID warnings or
        # rename the surviving custom boilerplate element's ID.
        bs = """<pre class='metadata'>
Title: Custom Status ID Reuse
Group: csswg
Shortname: custom-status-id
Level: 1
Status: ED
Work Status: exploring
ED: https://example.com/custom-status-id
Abstract: Test overriding default boilerplate without duplicate IDs.
Editor: Example Editor
Date: 1970-01-01
</pre>
<div boilerplate=status>
  <p>Governed by the <a id="w3c_process_revision" href="https://example.com/process">Custom Process</a>.</p>
</div>
<div boilerplate=table-of-contents>
  <p id="custom-toc">Custom TOC</p>
</div>
<div boilerplate=references>
  <p id="custom-refs">Custom References</p>
</div>
<h2 id="intro">Introduction</h2>
<p>Body referencing [[RFC2119]].</p>
<h2 id="privacy">Privacy Considerations</h2>
<h2 id="security">Security Considerations</h2>
<div data-fill-with="references"></div>
"""
        doc, console = _preprocessSpec(bs)
        self.assertEqual(console, "")
        with doc:
            procLinks = [
                el for el in h.findByAttr(doc, "id") if (el.get("id") or "").startswith("w3c_process_revision")
            ]
            self.assertEqual(len(procLinks), 1)
            self.assertEqual(procLinks[0].get("id"), "w3c_process_revision")
            self.assertEqual(procLinks[0].textContent(), "Custom Process")

            # Custom TOC and References replace their slots without default content being appended.
            tocEl = find('[data-fill-with="table-of-contents"]', doc)
            refsEl = find('[data-fill-with="references"]', doc)
            assert tocEl is not None and refsEl is not None
            self.assertEqual(tocEl.textContent().strip(), "Custom TOC")
            self.assertIsNone(find("ol.toc", tocEl))
            self.assertEqual(refsEl.textContent().strip(), "Custom References")
            self.assertIsNone(find("#normative", refsEl))

        # Conditional custom boilerplate excluded by `include-if` still loads default status.include.
        bsCond = """<pre class='metadata'>
Title: Conditional Custom Status
Group: csswg
Shortname: cond-status
Level: 1
Status: ED
Work Status: exploring
ED: https://example.com/cond-status
Abstract: Test conditional custom boilerplate fallback.
Editor: Example Editor
Date: 1970-01-01
</pre>
<div boilerplate=status include-if="WD">
  <p>WD-only custom status.</p>
</div>
<h2 id="privacy">Privacy Considerations</h2>
<h2 id="security">Security Considerations</h2>
"""
        docCond, consoleCond = _preprocessSpec(bsCond)
        self.assertEqual(consoleCond, "")
        with docCond:
            statusEl = find('[data-fill-with="status"]', docCond)
            assert statusEl is not None
            self.assertIsNotNone(find("#w3c_process_revision", statusEl))
            self.assertNotIn("WD-only custom status", statusEl.textContent())

        # Genuine duplicate IDs between custom boilerplate and the spec body still warn and dedup.
        bsRealDupe = """<pre class='metadata'>
Title: Real Custom Boilerplate Duplicate ID
Group: csswg
Shortname: real-dupe-bp
Level: 1
Status: ED
Work Status: exploring
ED: https://example.com/real-dupe-bp
Abstract: Test genuine ID collisions still warn.
Editor: Example Editor
Date: 1970-01-01
</pre>
<div boilerplate=status>
  <p><a id="shared-id" href="https://example.com/">In status</a></p>
</div>
<p><span id="shared-id">In body</span></p>
<h2 id="privacy">Privacy Considerations</h2>
<h2 id="security">Security Considerations</h2>
"""
        _, consoleDupe = _preprocessSpec(bsRealDupe)
        self.assertIn("Multiple elements have the same id", consoleDupe)
        self.assertIn("'shared-id'", consoleDupe)

    def test_explicit_index_invalid_types_property_index_misc_descriptors_and_toc_jump(self) -> None:
        # 1. Unknown <index type=...> entries report errors cleanly without mutating the set during iteration.
        bsIdx = """<pre class='metadata'>
Title: Explicit Index Invalid Types
Shortname: idx-invalid
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<p><dfn>local term</dfn></p>
<index type="zeta-bogus, dfn, alpha-bogus"></index>
"""
        docIdx, consoleIdx = _preprocessSpec(bsIdx)
        with docIdx:
            self.assertIn("Unknown type value 'alpha-bogus'", consoleIdx)
            self.assertIn("Unknown type value 'zeta-bogus'", consoleIdx)
            self.assertLess(consoleIdx.index("alpha-bogus"), consoleIdx.index("zeta-bogus"))

        # 2. A descdef without a For: value groups under plain "Miscellaneous Descriptors" without a broken at-rule link.
        bsDesc = """<pre class='metadata'>
Title: Misc Descriptors
Shortname: misc-desc
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<table class="def descdef">
  <tbody>
    <tr><th>Name:</th><td><dfn descriptor>orphan-desc</dfn></td></tr>
    <tr><th>Value:</th><td>auto</td></tr>
    <tr><th>Initial:</th><td>auto</td></tr>
  </tbody>
</table>
"""
        docDesc, consoleDesc = _preprocessSpec(bsDesc)
        with docDesc:
            self.assertNotIn("No 'at-rule' refs found for 'Miscellaneous'", consoleDesc)
            self.assertNotIn("Miscellaneous", consoleDesc)
            h3 = find("#miscellaneous-descriptor-table", docDesc)
            assert h3 is not None
            self.assertEqual(h3.textContent().strip(), "Miscellaneous Descriptors")
            self.assertEqual(findAll("a", h3), [])
            tblDiv = h3.nextSiblingElement()
            assert tblDiv is not None
            descTh = find("tbody th", tblDiv)
            assert descTh is not None
            self.assertEqual(descTh.textContent().strip(), "orphan-desc")

        # 3. Jumping heading levels reports a clean heading-jump error in TOC generation.
        bsToc = """<pre class='metadata'>
Title: Skipped Heading Level
Shortname: skipped-heading
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<h2 id=intro>Intro</h2>
<h4 id=skipped>Skipped h3</h4>
"""
        docToc, consoleToc = _preprocessSpec(bsToc)
        with docToc:
            self.assertIn("Heading level jumps more than one level, from h2 to h4", consoleToc)

    def test_addBikeshedVersion_uses_dynamic_version(self) -> None:
        from bikeshed import config  # noqa: PLC0415

        class _Md:
            def __init__(self, bp: set[str]) -> None:
                self.boilerplate = bp

        class _Doc:
            def __init__(self, bp: set[str]) -> None:
                self.md = _Md(bp)
                self.head = E.head({})

        docWithVer = _Doc({"generator"})
        with mock.patch.object(config, "bikeshedVersion", return_value="9.1.1"):
            boilerplate.addBikeshedVersion(t.cast("t.SpecT", docWithVer))
        meta = find("meta[name=generator]", docWithVer.head)
        assert meta is not None
        self.assertEqual(meta.get("content"), "Bikeshed version 9.1.1")

        docNoVer = _Doc({"generator"})
        with mock.patch.object(config, "bikeshedVersion", return_value=None):
            boilerplate.addBikeshedVersion(t.cast("t.SpecT", docNoVer))
        metaNoVer = find("meta[name=generator]", docNoVer.head)
        assert metaNoVer is not None
        self.assertEqual(metaNoVer.get("content"), "Bikeshed")

        docOmitted = _Doc(set())
        with mock.patch.object(config, "bikeshedVersion", return_value="9.1.1"):
            boilerplate.addBikeshedVersion(t.cast("t.SpecT", docOmitted))
        self.assertIsNone(find("meta[name=generator]", docOmitted.head))

    def test_explicit_index_export_and_attributes(self) -> None:
        # 1. `export` (boolish or bare boolean) and `noexport` filter terms and clean up attributes on `<index>`.
        bs = """<pre class='metadata'>
Title: Explicit Index Export Filter
Shortname: idx-export
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<p><dfn export>local exported term</dfn> and <dfn noexport>local private term</dfn>.</p>
<index id="idx-all" spec="css-values-3" type="dfn"></index>
<index id="idx-yes" spec="css-values-3" type="dfn" export="yes"></index>
<index id="idx-bare" spec="css-values-3" type="dfn" export></index>
<index id="idx-no" spec="css-values-3" type="dfn" export="no"></index>
<index id="idx-noexport" spec="css-values-3" type="dfn" noexport></index>
<index id="idx-local-yes" type="dfn" export="true"></index>
<index id="idx-local-no" type="dfn" export="false"></index>
"""
        doc, console = _preprocessSpec(bs)
        self.assertEqual(console, "")
        with doc:
            idxAll = find("#idx-all", doc)
            idxYes = find("#idx-yes", doc)
            idxBare = find("#idx-bare", doc)
            idxNo = find("#idx-no", doc)
            idxNoexport = find("#idx-noexport", doc)
            assert idxAll is not None and idxYes is not None and idxBare is not None
            assert idxNo is not None and idxNoexport is not None

            allTerms = {a.textContent() for a in findAll("ul.index > li > a", idxAll)}
            yesTerms = {a.textContent() for a in findAll("ul.index > li > a", idxYes)}
            bareTerms = {a.textContent() for a in findAll("ul.index > li > a", idxBare)}
            noTerms = {a.textContent() for a in findAll("ul.index > li > a", idxNo)}
            noexportTerms = {a.textContent() for a in findAll("ul.index > li > a", idxNoexport)}

            self.assertTrue(yesTerms)
            self.assertTrue(noTerms)
            self.assertEqual(yesTerms, bareTerms)
            self.assertEqual(noTerms, noexportTerms)
            self.assertTrue(yesTerms.isdisjoint(noTerms))
            self.assertEqual(yesTerms | noTerms, allTerms)

            # None of the `<index>` control attributes leak onto the converted `<div>`.
            for idxEl in (idxAll, idxYes, idxBare, idxNo, idxNoexport):
                self.assertEqual(idxEl.tag, "div")
                for attr in ("export", "noexport", "data-export", "data-noexport", "for", "spec", "status", "type"):
                    self.assertIsNone(idxEl.get(attr))

            # Local `<dfn export>` vs `<dfn noexport>` are filtered accurately as well.
            idxLocalYes = find("#idx-local-yes", doc)
            idxLocalNo = find("#idx-local-no", doc)
            assert idxLocalYes is not None and idxLocalNo is not None
            localYesHrefs = {a.get("href") for a in findAll("a", idxLocalYes)}
            localNoHrefs = {a.get("href") for a in findAll("a", idxLocalNo)}
            self.assertIn("#local-exported-term", localYesHrefs)
            self.assertNotIn("#local-private-term", localYesHrefs)
            self.assertIn("#local-private-term", localNoHrefs)
            self.assertNotIn("#local-exported-term", localNoHrefs)

        # 2. Invalid `export`, `noexport`, conflicting `export`+`noexport`, and invalid `status` report errors.
        bsInvalid = """<pre class='metadata'>
Title: Explicit Index Invalid Attributes
Shortname: idx-invalid-attrs
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<index spec="css-values-3" type="dfn" export="bogus"></index>
<index spec="css-values-3" type="dfn" noexport="bogus"></index>
<index spec="css-values-3" type="dfn" export="yes" noexport></index>
<index spec="css-values-3" type="dfn" status="bogus"></index>
"""
        docInv, consoleInv = _preprocessSpec(bsInvalid)
        with docInv:
            self.assertIn("Unknown export value 'bogus' (should be boolish) on <index>.", consoleInv)
            self.assertIn("Unknown noexport value 'bogus'", consoleInv)
            self.assertIn("Can't specify both 'export' and 'noexport' on <index>.", consoleInv)
            self.assertIn("<index> has unknown value 'bogus' for status.", consoleInv)

    def test_link_defaults_canonicalizes_casing(self) -> None:
        # 1. `<pre class=link-defaults>` lowercases text for lowercase types (e.g. `dfn`, `property`)
        #    and spec/type names, while preserving case for case-sensitive types (e.g. `interface`).
        bsPre = """<pre class='metadata'>
Title: Link Defaults Casing (Block)
Shortname: ld-casing-block
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
</pre>
<pre class='link-defaults'>
spec: HTML; type: DFN; text: %EvalError.prototype%
spec: DOM; type: interface; text: EventTarget
</pre>
<p id="target">[=%EvalError.prototype%=] and {{EventTarget}}.</p>
"""
        docPre, consolePre = _preprocessSpec(bsPre)
        self.assertEqual(consolePre, "")
        with docPre:
            self.assertIn("%evalerror.prototype%", docPre.md.linkDefaults)
            self.assertNotIn("%EvalError.prototype%", docPre.md.linkDefaults)
            self.assertIn("EventTarget", docPre.md.linkDefaults)
            self.assertNotIn("eventtarget", docPre.md.linkDefaults)
            self.assertEqual(docPre.md.linkDefaults["%evalerror.prototype%"][-1], ("html", "dfn", None, None))
            links = findAll("#target a", docPre)
            self.assertEqual(len(links), 2)
            self.assertIn("html.spec.whatwg.org", links[0].get("href") or "")
            self.assertIn("dom.spec.whatwg.org", links[1].get("href") or "")

        # 2. `Link Defaults:` metadata canonicalizes casing the same way.
        bsMd = """<pre class='metadata'>
Title: Link Defaults Casing (Metadata)
Shortname: ld-casing-md
Level: 1
Status: DREAM
Abstract: Test
Editor: Example Editor
Link Defaults: HTML (dfn) %EvalError.prototype%, DOM (interface) EventTarget
</pre>
<p id="target">[=%EvalError.prototype%=] and {{EventTarget}}.</p>
"""
        docMd, consoleMd = _preprocessSpec(bsMd)
        self.assertEqual(consoleMd, "")
        with docMd:
            self.assertIn("%evalerror.prototype%", docMd.md.linkDefaults)
            self.assertNotIn("%EvalError.prototype%", docMd.md.linkDefaults)
            self.assertIn("EventTarget", docMd.md.linkDefaults)
            links = findAll("#target a", docMd)
            self.assertEqual(len(links), 2)
            self.assertIn("html.spec.whatwg.org", links[0].get("href") or "")
            self.assertIn("dom.spec.whatwg.org", links[1].get("href") or "")

        # 3. Curly typography in link-defaults text is normalized just like in `getRef()`.
        parsed = parsers.parseLinkDefaults(
            "Link Defaults",
            "html (dfn) User’s Agent",
            1,
            reporter=m.getState(),
        )
        self.assertIn("user's agent", parsed)


if __name__ == "__main__":
    unittest.main()
