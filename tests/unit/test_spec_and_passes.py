from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import os
import tempfile
import textwrap
import unittest

import widlparser

from bikeshed import InputSource, Spec, config, dfns, h, railroadparser, retrieve, test
from bikeshed import messages as m
from bikeshed.h.dom import E
from bikeshed.h.tree import DocumentIndex, Element
from bikeshed.idl.methods import find_webidl_methods
from bikeshed.lint.accidental2119 import accidental2119

MINIMAL_SPEC = """<pre class='metadata'>
Title: Unit Test Spec
Shortname: unit-test-spec
Level: 1
Status: DREAM
ED: https://example.com/unit-test-spec/
Editor: Test Author
Abstract: Minimal spec for unit tests.
Boilerplate: omit feedback-header, omit generator, omit document-revision
Date: 1970-01-01
</pre>

# Section One # {#sec1}

A <dfn>sample term</dfn> and a link to [=sample term=].
"""


class TestSpecContextManagerLifecycle(unittest.TestCase):
    def _makeSpec(self) -> Spec:
        return Spec(
            inputSource=InputSource.StringInputSource(MINIMAL_SPEC, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
        )

    def test_normal_exit_disposes_dom_and_close_is_idempotent(self) -> None:
        with self._makeSpec() as doc:
            self.assertTrue(doc.valid)
            doc.preprocess()
            self.assertTrue(doc.document.children)
            self.assertIsNotNone(doc.document.index)
            serialized = doc.serialize()
            assert serialized is not None
            self.assertIn("sample term", serialized)
            # Manual close inside with-block + __exit__ close must be idempotent
            doc.close()
        self.assertEqual(doc.document.children, [])
        self.assertIsNone(doc.document.index)
        self.assertEqual(doc.nodes, [])

    def test_exception_still_closes_and_propagates(self) -> None:
        with self.assertRaises(RuntimeError), self._makeSpec() as doc:
            doc.preprocess()
            self.assertTrue(doc.document.children)
            msg = "boom"
            raise RuntimeError(msg)
        self.assertEqual(doc.document.children, [])
        self.assertIsNone(doc.document.index)

    def test_invalid_and_partially_initialized_spec_exits_cleanly(self) -> None:
        with m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"):
            with Spec(inputFilename="/nonexistent/does-not-exist.bs", testing=True) as doc:
                self.assertFalse(doc.valid)

            # No inputFilename and no .bs in cwd triggers early return in Spec.__init__
            origCwd = os.getcwd()
            with tempfile.TemporaryDirectory() as tmpdir:
                try:
                    os.chdir(tmpdir)
                    with Spec(inputFilename=None, testing=True) as doc2:
                        self.assertFalse(doc2.valid)
                finally:
                    os.chdir(origCwd)


class TestTestRunnerHelpers(unittest.TestCase):
    def test_test_metadata_kdl_and_network_matching(self) -> None:
        md = test.TestMetadata.fromKdlStr(
            """
            network-tests {
                - "manual/inline-issue001"
                "github/w3c/net-spec/"
            }
            """,
        )
        self.assertTrue(md.isNetworkTest("manual/inline-issue001"))
        self.assertTrue(md.isNetworkTest("manual/inline-issue001/foo.bs"))
        self.assertTrue(md.isNetworkTest("github/w3c/net-spec/index.bs"))
        self.assertFalse(md.isNetworkTest("manual/inline-issue0010/foo.bs"))
        self.assertFalse(md.isNetworkTest("manual/basic001/basic001.bs"))

    def test_test_filter_from_options_modes(self) -> None:
        def makeOpts(**overrides: object) -> argparse.Namespace:
            defaults: dict[str, object] = {
                "groups": test.TestGroup.NONE,
                "filters": None,
                "rebase": False,
                "testDir": None,
            }
            defaults.update(overrides)
            return argparse.Namespace(**defaults)

        # Default `bikeshed test`: unit + manual
        fDefault = test.TestFilter.fromOptions(makeOpts())
        self.assertEqual(fDefault.groups, test.TestGroup.UNIT | test.TestGroup.MANUAL)

        # `--all`: unit + manual + integration
        fAll = test.TestFilter.fromOptions(makeOpts(groups=test.TestGroup.ALL))
        self.assertEqual(fAll.groups, test.TestGroup.ALL)

        # Individual and combined groups
        self.assertEqual(test.TestFilter.fromOptions(makeOpts(groups=test.TestGroup.UNIT)).groups, test.TestGroup.UNIT)
        self.assertEqual(
            test.TestFilter.fromOptions(makeOpts(groups=test.TestGroup.MANUAL)).groups,
            test.TestGroup.MANUAL,
        )
        self.assertEqual(
            test.TestFilter.fromOptions(makeOpts(groups=test.TestGroup.INTEGRATION)).groups,
            test.TestGroup.INTEGRATION,
        )
        combined = test.TestGroup.UNIT | test.TestGroup.INTEGRATION
        self.assertEqual(test.TestFilter.fromOptions(makeOpts(groups=combined)).groups, combined)

        # `--filter foo`: defaults to ALL groups
        fFilter = test.TestFilter.fromOptions(makeOpts(filters=["basic"]))
        self.assertEqual(fFilter.groups, test.TestGroup.ALL)
        self.assertEqual(fFilter.patterns, ["basic"])

        # Explicit group + `--filter`: respects explicit group
        fManualFilter = test.TestFilter.fromOptions(makeOpts(groups=test.TestGroup.MANUAL, filters=["basic"]))
        self.assertEqual(fManualFilter.groups, test.TestGroup.MANUAL)

        # `--rebase`: defaults to SPECS (manual + integration)
        fRebase = test.TestFilter.fromOptions(makeOpts(rebase=True))
        self.assertEqual(fRebase.groups, test.TestGroup.SPECS)

    def test_allowedPath_filter_matching_and_sortTests(self) -> None:
        fManual = test.TestFilter(groups=test.TestGroup.MANUAL)
        self.assertTrue(test.allowedPath("manual/basic001/basic001.bs", fManual))
        self.assertFalse(test.allowedPath("manual/basic001/basic001.html", fManual))
        self.assertFalse(test.allowedPath("manual/inc001-files/extra.bs", fManual))
        self.assertFalse(test.allowedPath("github/w3c/spec/index.bs", fManual))
        self.assertFalse(test.allowedPath("unit/test_h_tree.py", fManual))

        fIntegration = test.TestFilter(groups=test.TestGroup.INTEGRATION)
        self.assertFalse(test.allowedPath("manual/basic001/basic001.bs", fIntegration))
        self.assertTrue(test.allowedPath("github/w3c/spec/index.bs", fIntegration))

        fUnitOnly = test.TestFilter(groups=test.TestGroup.UNIT)
        self.assertFalse(test.allowedPath("manual/basic001/basic001.bs", fUnitOnly))
        self.assertFalse(test.allowedPath("github/w3c/spec/index.bs", fUnitOnly))

        # Case-insensitive substring matching across folder and file names
        fFiltered = test.TestFilter(groups=test.TestGroup.ALL, patterns=["W3C", "basic001"])
        self.assertTrue(test.allowedPath("github/w3c/spec/index.bs", fFiltered))
        self.assertTrue(test.allowedPath("manual/basic001/basic001.bs", fFiltered))
        self.assertFalse(test.allowedPath("github/whatwg/spec/index.bs", fFiltered))

        # Unit test discovery matches module filename, class name, and test name
        testDir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        byClass = test.discoverUnitTests(test.TestFilter(patterns=["TestBoolSet"], testDir=testDir))
        assert byClass is not None
        self.assertGreaterEqual(len(byClass), 2)
        self.assertTrue(all("TestBoolSet" in tc.id() for tc in byClass))

        byFile = test.discoverUnitTests(test.TestFilter(patterns=["test_h_serializer.py"], testDir=testDir))
        assert byFile is not None
        self.assertGreaterEqual(len(byFile), 1)
        self.assertTrue(all(tc.id().startswith("test_h_serializer.") for tc in byFile))

        ordered = list(
            test.sortTests(
                ["/t/github/a.bs", "/t/manual/b.bs", "/t/manual/a.bs"],
                testDir="/t",
            ),
        )
        self.assertEqual(ordered, ["/t/manual/a.bs", "/t/manual/b.bs", "/t/github/a.bs"])


class TestAccidental2119Lint(unittest.TestCase):
    def _runLint(self, htmlBody: str, *, bodyClass: str | None = None, enabled: bool = True) -> str:
        root = Element("html")
        DocumentIndex(root, building=False)
        body = Element("body", {"class": bodyClass} if bodyClass else None)
        root.appendChild(Element("head"), body)
        body.appendChild(*h.parseRawHTML(htmlBody, context="test"), allowEmpty=True)

        @dataclasses.dataclass
        class _Md:
            complainAbout: config.BoolSet

        @dataclasses.dataclass
        class _Doc:
            document: Element
            body: Element
            md: _Md
            informativeClassSet: frozenset[str] = frozenset({"note", "example", "non-normative", "informative"})

        doc = _Doc(
            document=root,
            body=body,
            md=_Md(complainAbout=config.BoolSet({"accidental-2119": enabled}, default=False)),
        )
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            accidental2119(doc)  # type: ignore[arg-type]
        return buf.getvalue()

    def test_detects_2119_in_informative_and_respects_overrides(self) -> None:
        out = self._runLint(
            """
            <p>Normative text must be allowed.</p>
            <div class="note">
                <p>This note must be flagged.</p>
                <p class="normative">Normative override must be allowed.</p>
                <p class="allow-2119">Direct allow-2119 must pass, <span>but child should still fail</span>.</p>
            </div>
            """,
        )
        self.assertEqual(out.count("RFC2119 keyword"), 2)
        self.assertIn("This note must be flagged.", out)
        self.assertIn("but child should still fail", out)
        self.assertNotIn("Normative text", out)
        self.assertNotIn("Normative override", out)

    def test_nested_note_inside_informative_body_is_not_double_reported(self) -> None:
        # Regression test: `<div class="note">` inside `<body class="informative">` must be linted once, not twice.
        out = self._runLint('<div class="note"><p>This must warn once.</p></div>', bodyClass="informative")
        self.assertEqual(out.count("RFC2119 keyword"), 1)

    def test_disabled_complain_about_produces_no_output(self) -> None:
        out = self._runLint('<div class="note"><p>This must not warn.</p></div>', enabled=False)
        self.assertEqual(out, "")


class TestRailroadParser(unittest.TestCase):
    def test_valid_railroad_diagram_dsl(self) -> None:
        dsl = textwrap.dedent(
            """
            Sequence:
                Terminal: foo
                Choice: 1
                    NonTerminal: bar
                    Optional: skip
                        OneOrMore:
                            Terminal: baz
                            Comment: repeat
                    Skip:
            """,
        ).strip()
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            diagram = railroadparser.parse(dsl)
        self.assertEqual(buf.getvalue(), "")
        assert diagram is not None
        svgBuf = io.StringIO()
        diagram.writeSvg(svgBuf.write)
        svg = svgBuf.getvalue()
        self.assertIn("<svg", svg)
        self.assertIn("foo", svg)
        self.assertIn("bar", svg)
        self.assertIn("baz", svg)

    def test_railroad_parser_errors(self) -> None:
        cases = [
            ("UnknownCmd: foo", "valid railroad-diagram command"),
            ("Sequence:\n\tTerminal: a\n\t\t\tTerminal: jumped two levels", "jumps more than 1 indent level"),
            ("Sequence:\n\tTerminal: ok\n\tTerminal: a\n\t\tTerminal: child", "cannot have children"),
            ("Sequence:\n\tTerminal: ok\n\tSkip: no text allowed", "cannot have text"),
            ("Sequence:\n\tTerminal: ok\n\tOptional:\n\t\tTerminal: a\n\t\tTerminal: b", "exactly one child"),
        ]
        for bad, expectedMsg in cases:
            with self.subTest(dsl=bad):
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    contextlib.suppress(IndexError),
                ):
                    # rr.Diagram() with zero items can raise IndexError after logging m.die()
                    railroadparser.parse(bad)
                self.assertIn(expectedMsg, buf.getvalue())


class TestWebIdlMethods(unittest.TestCase):
    def test_find_webidl_methods(self) -> None:
        parser = widlparser.Parser()
        parser.parse(
            """
            interface Foo {
                undefined bar();
                undefined bar(long a, DOMString b);
                undefined baz(boolean flag);
            };
            interface Other {
                undefined baz(long x);
            };
            """,
        )
        # Qualified interface + exact arg names
        m1 = find_webidl_methods(parser, "Foo/bar(a, b)")
        self.assertEqual(len(m1), 1)
        self.assertEqual(m1[0].name, "bar")

        # Empty parens on method with only non-empty overload falls back to all overloads of that method
        mBaz = find_webidl_methods(parser, "Foo/baz()")
        self.assertEqual(len(mBaz), 1)
        self.assertEqual(mBaz[0].name, "baz")

        # Unqualified method matches across interfaces
        mAllBaz = find_webidl_methods(parser, "baz()")
        self.assertEqual(len(mAllBaz), 2)

        # Unknown interface / method returns empty
        self.assertEqual(find_webidl_methods(parser, "Missing/bar()"), [])
        self.assertEqual(find_webidl_methods(parser, "doesNotExist()"), [])


class TestDetermineDfnType(unittest.TestCase):
    def test_explicit_id_ancestor_and_idl_precedence(self) -> None:
        dummyDoc: object = None
        # 1. Explicit data-dfn-type wins
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn({"data-dfn-type": "value"}, "x")), "value")  # type: ignore[arg-type]

        # 2. ID prefix
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn({"id": "propdef-color"}, "color")), "property")  # type: ignore[arg-type]

        # 3. Ancestor class from dfnClassToType must beat `idl` fallback regardless of dict key order
        dfnMethod = E.dfn("foo()")
        E.div({"class": "idl methoddef"}, dfnMethod)
        self.assertEqual(dfns.determineDfnType(dummyDoc, dfnMethod), "method")  # type: ignore[arg-type]

        dfnDict = E.dfn("MyDict")
        E.div({"class": "idl dictdef"}, dfnDict)
        self.assertEqual(dfns.determineDfnType(dummyDoc, dfnDict), "dictionary")  # type: ignore[arg-type]

        # Pure `idl` ancestor falls back to "interface"; `idl extract` does not
        dfnIface = E.dfn("MyIface")
        E.pre({"class": "idl"}, dfnIface)
        self.assertEqual(dfns.determineDfnType(dummyDoc, dfnIface), "interface")  # type: ignore[arg-type]

        dfnExtract = E.dfn("Extracted")
        E.pre({"class": "idl extract"}, dfnExtract)
        self.assertEqual(dfns.determineDfnType(dummyDoc, dfnExtract), "dfn")  # type: ignore[arg-type]

        # 4. CSS text introspection
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn("@media"), inferCSS=True), "at-rule")  # type: ignore[arg-type]
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn("<length>"), inferCSS=True), "type")  # type: ignore[arg-type]
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn("<integer [0, 10]>"), inferCSS=True), "value")  # type: ignore[arg-type]
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn(":hover"), inferCSS=True), "selector")  # type: ignore[arg-type]
        self.assertEqual(dfns.determineDfnType(dummyDoc, E.dfn("calc()"), inferCSS=True), "function")  # type: ignore[arg-type]
        self.assertEqual(
            dfns.determineDfnType(dummyDoc, E.dfn({"id": "dom-foo"}, "foo()"), inferCSS=True),  # type: ignore[arg-type]
            "dfn",
        )


if __name__ == "__main__":
    unittest.main()
