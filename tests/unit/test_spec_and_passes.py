from __future__ import annotations

import argparse
import dataclasses
import io
import os
import sys
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock

from bikeshed import (
    InputSource,
    Spec,
    config,
    constants,
    dfns,
    h,
    publish,
    retrieve,
    stylescript,
    test,
    translate,
)
from bikeshed import messages as m
from bikeshed.h.dom import E
from bikeshed.h.index import DocumentIndex
from bikeshed.h.tree import Element
from bikeshed.idl.queries import IDLParser
from bikeshed.lint.accidental2119 import accidental2119
from bikeshed.refs import Ref
from bikeshed.Spec import BuildOptions
from bikeshed.translate import _t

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

    def test_build_options_are_scoped_per_spec(self) -> None:
        self.assertFalse(hasattr(constants, "dryRun"))
        self.assertFalse(hasattr(constants, "chroot"))
        self.assertFalse(hasattr(constants, "executeCode"))

        cliOpts = BuildOptions.fromCliOptions(
            argparse.Namespace(dryRun=True, allowNonlocalFiles=True),
        )
        self.assertEqual(cliOpts, BuildOptions(dryRun=True, chroot=False))

        baseOpts = BuildOptions(dryRun=False, chroot=True)
        with Spec(
            inputSource=InputSource.StringInputSource(MINIMAL_SPEC, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
            lineNumbers=True,
            buildOptions=baseOpts,
        ) as lineDoc:
            # lineNumbers forces dryRun on this Spec without mutating the caller's BuildOptions or later Specs
            self.assertTrue(lineDoc.buildOptions.dryRun)
            self.assertFalse(baseOpts.dryRun)

        with tempfile.TemporaryDirectory() as tmpdir:
            srcPath = os.path.join(tmpdir, "spec.bs")
            dryOut = os.path.join(tmpdir, "dry.html")
            realOut = os.path.join(tmpdir, "real.html")
            with open(srcPath, "w", encoding="utf-8") as fh:
                fh.write(MINIMAL_SPEC)

            with (
                m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
                Spec(
                    inputFilename=srcPath,
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                    buildOptions=BuildOptions(dryRun=True, chroot=False),
                ) as dryDoc,
            ):
                self.assertIsInstance(dryDoc.inputSource, InputSource.FileInputSource)
                assert isinstance(dryDoc.inputSource, InputSource.FileInputSource)
                self.assertIsNone(dryDoc.inputSource.chrootPath)
                dryDoc.preprocess()
                dryDoc.finish(outputFilename=dryOut)
            self.assertFalse(os.path.exists(dryOut))

            with (
                m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
                Spec(
                    inputFilename=srcPath,
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                    buildOptions=BuildOptions(dryRun=False, chroot=True),
                ) as realDoc,
            ):
                assert isinstance(realDoc.inputSource, InputSource.FileInputSource)
                self.assertEqual(realDoc.inputSource.chrootPath, os.path.abspath(tmpdir))
                realDoc.preprocess()
                realDoc.finish(outputFilename=realOut)
            self.assertTrue(os.path.isfile(realOut))

    def test_publish_file_metadata_rewrites_links_and_bundles_tar(self) -> None:
        with tempfile.TemporaryDirectory() as rootDir:
            specDir = os.path.join(rootDir, "spec")
            os.makedirs(specDir)
            sharedDir = os.path.join(rootDir, "shared styles")
            os.makedirs(sharedDir)
            sharedCss = os.path.join(sharedDir, "default.css")
            extraAsset = os.path.join(specDir, "my diagram.svg")
            specPath = os.path.join(specDir, "Overview.bs")
            with open(sharedCss, "w", encoding="utf-8") as fh:
                fh.write("body { color: black; }\n")
            with open(extraAsset, "w", encoding="utf-8") as fh:
                fh.write("<svg/>\n")
            with open(specPath, "w", encoding="utf-8") as fh:
                fh.write(
                    "\n".join(
                        [
                            "<pre class='metadata'>",
                            "Title: Publish File Test",
                            "Shortname: publish-file-test",
                            "Level: 1",
                            "Status: LS",
                            "Group: test",
                            "URL: https://example.com/publish-file-test/",
                            "Editor: Test Editor",
                            "Abstract: Testing Publish File.",
                            "Prepare For TR: yes",
                            'Publish File: "../shared styles/default.css" default.css',
                            "Publish File: 'my diagram.svg'",
                            "Publish File: ../missing-dest.css",
                            "Publish File: foo.css /abs.css",
                            "Publish File: a b c",
                            'Publish File: "unclosed.css',
                            'Publish File: "bad"trailing.css',
                            'Publish File: "" dest.css',
                            "</pre>",
                            "<link rel='stylesheet' href='../shared styles/default.css'>",
                            "<link rel='stylesheet' href='other.css'>",
                            "",
                        ],
                    ),
                )

            buf = io.StringIO()
            additionalDirs = ["images"]
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"),
                Spec(
                    inputFilename=specPath,
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                    buildOptions=BuildOptions(chroot=False),
                ) as doc,
            ):
                doc.preprocess()
                tarBytes = publish.prepareTar(doc, additionalDirectories=additionalDirs)
                hrefs = [el.get("href") for el in h.findByTag(doc, "link")]

            self.assertEqual(additionalDirs, ["images"])
            self.assertIn("default.css", hrefs)
            self.assertNotIn("../shared styles/default.css", hrefs)
            self.assertIn("other.css", hrefs)
            console = buf.getvalue()
            self.assertIn("destination path must be a relative path within the publish bundle", console)
            self.assertIn("Got '../missing-dest.css'", console)
            self.assertIn("Got '/abs.css'", console)
            self.assertIn("Got 'a b c'", console)
            self.assertIn('unclosed " quote', console)
            self.assertIn('expected whitespace after closing " quote', console)
            self.assertIn("source path must not be empty", console)
            with tarfile.open(fileobj=io.BytesIO(tarBytes), mode="r") as tar:
                names = set(tar.getnames())
            self.assertEqual(names, {"Overview.html", "default.css", "my diagram.svg"})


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

        # `--binary`: defaults to SPECS even when `--filter` is supplied
        self.assertEqual(test.TestFilter.fromOptions(makeOpts(binary="/bin/bs")).groups, test.TestGroup.SPECS)
        self.assertEqual(
            test.TestFilter.fromOptions(makeOpts(binary="/bin/bs", filters=["basic"])).groups,
            test.TestGroup.SPECS,
        )

    def test_processTestBinary_contract_and_failures(self) -> None:
        recordedCmds: list[list[str]] = []

        def fakeOk(cmd: list[str], **_kwargs: object) -> mock.Mock:
            recordedCmds.append(cmd)
            with open(cmd[-1], "w", encoding="utf-8", newline="\n") as fh:
                fh.write("<html>ok</html>\n")
            return mock.Mock(returncode=0, stdout=b"WARNING: hi\n", stderr=b"")

        with mock.patch("bikeshed.test.subprocess.run", side_effect=fakeOk):
            html, console = test.processTestBinary("/path/to/bs", "spec.bs", ["--md-status=ED"])
        self.assertEqual(html, "<html>ok</html>\n")
        self.assertEqual(console, "WARNING: hi\n")
        self.assertEqual(
            recordedCmds[0][:-1],
            ["/path/to/bs", "--no-update", "--print=plain", "spec", "--testing", "--md-status=ED", "spec.bs"],
        )

        buf = io.StringIO()
        with (
            m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
            mock.patch(
                "bikeshed.test.subprocess.run",
                return_value=mock.Mock(returncode=2, stdout=b"", stderr=b"boom\n"),
            ),
        ):
            self.assertEqual(test.processTestBinary("/path/to/bs", "spec.bs"), (None, ""))
        self.assertIn("Binary exited with status 2", buf.getvalue())
        self.assertIn("boom", buf.getvalue())

        bufMissing = io.StringIO()
        with (
            m.newMessageState(fh=bufMissing, printMode="plain", dieOn="nothing"),
            mock.patch(
                "bikeshed.test.subprocess.run",
                return_value=mock.Mock(returncode=0, stdout=b"", stderr=b""),
            ),
        ):
            self.assertEqual(test.processTestBinary("/path/to/bs", "spec.bs"), (None, ""))
        self.assertIn("Binary did not write output file", bufMissing.getvalue())

    def test_handleTest_binary_flag_validation(self) -> None:
        from bikeshed import cli  # noqa: PLC0415

        for argv, expected in (
            (["bikeshed", "test", "--binary", "bs", "--rebase"], "--binary cannot be used with --rebase."),
            (["bikeshed", "test", "--binary", "bs", "--unit"], "--binary cannot be used with only --unit."),
            (
                ["bikeshed", "test", "--binary", "/nonexistent/bikeshed-bin"],
                "Could not find executable '/nonexistent/bikeshed-bin'.",
            ),
        ):
            with self.subTest(argv=argv):
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    mock.patch.object(sys, "argv", argv),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    cli.main()
                self.assertEqual(ctx.exception.code, 1)
                self.assertIn(expected, buf.getvalue())

    def test_handleTest_missing_testsuite_message(self) -> None:
        from bikeshed import cli  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            missingTestsDir = os.path.join(tmpdir, "tests")
            for argv in (["bikeshed", "test"], ["bikeshed", "test", "--unit"], ["bikeshed", "test", "--rebase"]):
                with self.subTest(argv=argv):
                    buf = io.StringIO()
                    with (
                        m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                        mock.patch.object(test, "defaultTestDir", return_value=missingTestsDir),
                        mock.patch.object(sys, "argv", argv),
                        self.assertRaises(SystemExit) as ctx,
                    ):
                        cli.main()
                    self.assertEqual(ctx.exception.code, 1)
                    out = buf.getvalue()
                    self.assertIn("PyPI", out)
                    self.assertIn("CONTRIBUTING.md", out)

            bufExplicit = io.StringIO()
            with (
                m.newMessageState(fh=bufExplicit, printMode="plain", dieOn="nothing"),
                mock.patch.object(sys, "argv", ["bikeshed", "test", "--test-dir", missingTestsDir]),
                self.assertRaises(SystemExit) as ctx,
            ):
                cli.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn(f"Could not find a Bikeshed test suite at '{missingTestsDir}'.", bufExplicit.getvalue())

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

        testRoot = os.path.join(os.sep, "t")
        ghA = os.path.join(testRoot, "github", "a.bs")
        manB = os.path.join(testRoot, "manual", "b.bs")
        manA = os.path.join(testRoot, "manual", "a.bs")
        ordered = list(test.sortTests([ghA, manB, manA], testDir=testRoot))
        self.assertEqual(ordered, [manA, manB, ghA])

        # Mixed/forward-slash paths also normalize consistently against testDir
        orderedSlash = list(
            test.sortTests(
                ["/t/github/a.bs", "/t/manual/b.bs", "/t/manual/a.bs"],
                testDir="/t",
            ),
        )
        self.assertEqual(orderedSlash, ["/t/manual/a.bs", "/t/manual/b.bs", "/t/github/a.bs"])

    def test_progress_test_runner_callbacks_and_timings(self) -> None:
        class _MiniCase(unittest.TestCase):
            def test_one(self) -> None:
                self.assertEqual(2 + 2, 4)

            def test_two(self) -> None:
                self.assertEqual(1 + 1, 2)

        started: list[str] = []
        stopped: list[str] = []
        suite = unittest.TestSuite([_MiniCase("test_one"), _MiniCase("test_two")])
        runner = test.ProgressTestRunner(
            stream=io.StringIO(),
            verbosity=1,
            onStart=lambda tc: started.append(tc.id()),
            onStop=lambda tc: stopped.append(tc.id()),
        )
        result = runner.run(suite)
        self.assertTrue(result.wasSuccessful())
        self.assertEqual(len(started), 2)
        self.assertEqual(started, stopped)
        self.assertIsInstance(result, test.TimingTestResult)
        assert isinstance(result, test.TimingTestResult)
        self.assertEqual(len(result.times), 2)

    def test_run_progress_uses_ascii_theme_on_cp1252_and_propagates_errors(self) -> None:
        self.assertEqual(m.progressTheme(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")), "smooth")
        self.assertEqual(m.progressTheme(io.StringIO()), "smooth")
        self.assertEqual(m.progressTheme(io.TextIOWrapper(io.BytesIO(), encoding="cp1252")), "classic")
        self.assertEqual(m.progressTheme(io.TextIOWrapper(io.BytesIO(), encoding="ascii")), "classic")
        with m.newMessageState(fh=io.StringIO(), asciiOnly=True):
            self.assertEqual(m.progressTheme(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")), "classic")

        class _FakeDoc:
            def __init__(self, output: str) -> None:
                self._output = output

            def __enter__(self) -> object:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def serialize(self) -> str:
                return self._output

        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "metadata.kdl"), "w", encoding="utf-8") as fh:
                fh.write("")
            manDir = os.path.join(tmpdir, "manual", "case")
            os.makedirs(manDir)
            paths: list[str] = []
            for name in ("a", "b"):
                bsPath = os.path.join(manDir, f"{name}.bs")
                with open(bsPath, "w", encoding="utf-8") as fh:
                    fh.write("x")
                with open(os.path.join(manDir, f"{name}.html"), "w", encoding="utf-8") as fh:
                    fh.write(f"<html>{name}</html>")
                with open(os.path.join(manDir, f"{name}.console.txt"), "w", encoding="utf-8") as fh:
                    fh.write("")
                paths.append(bsPath)

            processed: list[str] = []

            def fakeProcessTest(path: str, _md: object) -> _FakeDoc:
                processed.append(path)
                stem = os.path.splitext(os.path.basename(path))[0]
                return _FakeDoc(f"<html>{stem}</html>")

            filters = test.TestFilter(groups=test.TestGroup.MANUAL, testDir=tmpdir)

            # End-to-end with the real alive_bar on a Windows-like cp1252 stdout:
            # progressTheme() selects the ASCII "classic" theme so alive_bar never raises UnicodeEncodeError.
            cp1252Raw = io.BytesIO()
            cp1252Out = io.TextIOWrapper(cp1252Raw, encoding="cp1252")
            with (
                mock.patch.object(sys, "stdout", cp1252Out),
                mock.patch.object(test, "processTest", side_effect=fakeProcessTest),
                m.newMessageState(fh=io.StringIO(), printMode="plain", silent="infinity"),
            ):
                ok = test.run(filters)
            cp1252Out.flush()
            self.assertTrue(ok)
            self.assertEqual(processed, paths)
            self.assertIn("[====================] 2/2 [100%]", cp1252Raw.getvalue().decode("cp1252"))

            # A UnicodeEncodeError raised by the test itself must propagate, not be silently swallowed.
            def raisingProcessTest(_path: str, _md: object) -> _FakeDoc:
                enc = "utf-8"
                raise UnicodeEncodeError(enc, "bad", 0, 1, "boom")

            with (
                mock.patch.object(sys, "stdout", io.StringIO()),
                mock.patch.object(test, "processTest", side_effect=raisingProcessTest),
                m.newMessageState(fh=io.StringIO(), printMode="plain", silent="infinity"),
                self.assertRaises(UnicodeEncodeError),
            ):
                test.run(filters)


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
        from bikeshed.datablocks.info import transformRailroad  # noqa: PLC0415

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
        with (
            m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
            Spec(
                inputSource=InputSource.StringInputSource(MINIMAL_SPEC, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            ) as doc,
        ):
            result = transformRailroad(dsl, E.pre({"class": "railroad"}), doc)
        self.assertEqual(buf.getvalue(), "")
        assert result is not None
        svg = h.outerHTML(result)
        self.assertIn("<svg", svg)
        self.assertIn("foo", svg)
        self.assertIn("bar", svg)
        self.assertIn("baz", svg)

        kdlDiagram = 'sequence {\n    terminal "alpha"\n    non-terminal "beta"\n}'
        kdlBuf = io.StringIO()
        with (
            m.newMessageState(fh=kdlBuf, printMode="plain", dieOn="nothing"),
            Spec(
                inputSource=InputSource.StringInputSource(MINIMAL_SPEC, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            ) as doc,
        ):
            kdlResult = transformRailroad(kdlDiagram, E.pre({"class": "railroad"}), doc)
        self.assertEqual(kdlBuf.getvalue(), "")
        assert kdlResult is not None
        kdlSvg = h.outerHTML(kdlResult)
        self.assertIn("<svg", kdlSvg)
        self.assertIn("alpha", kdlSvg)
        self.assertIn("beta", kdlSvg)

    def test_railroad_parser_errors(self) -> None:
        from bikeshed.datablocks.info import transformRailroad  # noqa: PLC0415

        cases = [
            ("UnknownCmd: foo", "Unknown command 'UnknownCmd'"),
            ("Sequence:\n\tTerminal: a\n\t\t\tTerminal: jumped two levels", "jumps more than 1 indent level"),
            ("Sequence:\n\tTerminal: ok\n\tTerminal: a\n\t\tTerminal: child", "cannot have children"),
            ("Sequence:\n\tTerminal: ok\n\tSkip: no text allowed", "cannot have text"),
            ("Sequence:\n\tTerminal: ok\n\tOptional:\n\t\tTerminal: a\n\t\tTerminal: b", "exactly one child"),
        ]
        with Spec(
            inputSource=InputSource.StringInputSource(MINIMAL_SPEC, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
        ) as doc:
            for bad, expectedMsg in cases:
                with self.subTest(dsl=bad):
                    buf = io.StringIO()
                    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
                        self.assertIsNone(transformRailroad(bad, E.pre({"class": "railroad"}), doc))
                    self.assertIn(expectedMsg, buf.getvalue())


class TestWebIdlMethods(unittest.TestCase):
    def test_find_webidl_methods(self) -> None:
        parser = IDLParser()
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
        m1 = parser.findMethods("Foo/bar(a, b)")
        self.assertEqual(len(m1), 1)
        self.assertEqual(m1[0].name, "bar")

        # Empty parens on method with only non-empty overload falls back to all overloads of that method
        mBaz = parser.findMethods("Foo/baz()")
        self.assertEqual(len(mBaz), 1)
        self.assertEqual(mBaz[0].name, "baz")

        # Unqualified method matches across interfaces
        mAllBaz = parser.findMethods("baz()")
        self.assertEqual(len(mAllBaz), 2)

        # Unknown interface / method returns empty
        self.assertEqual(parser.findMethods("Missing/bar()"), [])
        self.assertEqual(parser.findMethods("doesNotExist()"), [])


class TestDetermineDfnType(unittest.TestCase):
    """Covers dfn-inference001, dfn-inference002, and IDL class precedence."""

    def test_explicit_id_ancestor_and_idl_precedence(self) -> None:
        # 1. Explicit data-dfn-type wins over ID prefix, ancestor type, and ancestor class
        dfnExplicit = E.dfn({"data-dfn-type": "property", "id": "interfacedef-foo"}, "property wins")
        E.span({"data-dfn-type": "element", "class": "funcdef"}, dfnExplicit)
        self.assertEqual(dfns.determineDfnType(dfnExplicit), "property")

        # 2. ID prefix wins over ancestor type and ancestor class
        dfnId = E.dfn({"id": "interfacedef-bar"}, "interface wins")
        E.span({"data-dfn-type": "element", "class": "funcdef"}, dfnId)
        self.assertEqual(dfns.determineDfnType(dfnId), "interface")

        # 3. Ancestor explicit type vs ancestor class precedence:
        #    - Class on the <dfn> itself does NOT trigger inference
        self.assertEqual(dfns.determineDfnType(E.dfn({"class": "propdef"}, "x")), "dfn")
        #    - Parent and grandparent explicit data-dfn-type / class work
        dfnGrandparentAttr = E.dfn("a")
        E.span({"data-dfn-type": "property"}, E.span(dfnGrandparentAttr))
        self.assertEqual(dfns.determineDfnType(dfnGrandparentAttr), "property")
        dfnGrandparentCls = E.dfn("b")
        E.span({"class": "propdef"}, E.span(dfnGrandparentCls))
        self.assertEqual(dfns.determineDfnType(dfnGrandparentCls), "property")
        #    - Explicit type on ancestor beats class on the SAME ancestor
        dfnSameAnc = E.dfn("element wins")
        E.span({"data-dfn-type": "element", "class": "funcdef"}, dfnSameAnc)
        self.assertEqual(dfns.determineDfnType(dfnSameAnc), "element")
        #    - Class on CLOSER ancestor beats explicit type on FURTHER ancestor
        dfnCloserCls = E.dfn("function-wins()")
        E.span({"data-dfn-type": "element"}, E.span({"class": "funcdef"}, dfnCloserCls))
        self.assertEqual(dfns.determineDfnType(dfnCloserCls), "function")

        # 4. Ancestor class from dfnClassToType must beat `idl` fallback regardless of dict key order
        dfnMethod = E.dfn("foo()")
        E.div({"class": "idl methoddef"}, dfnMethod)
        self.assertEqual(dfns.determineDfnType(dfnMethod), "method")

        dfnDict = E.dfn("MyDict")
        E.div({"class": "idl dictdef"}, dfnDict)
        self.assertEqual(dfns.determineDfnType(dfnDict), "dictionary")

        # Pure `idl` ancestor falls back to "interface"; `idl extract` does not
        dfnIface = E.dfn("MyIface")
        E.pre({"class": "idl"}, dfnIface)
        self.assertEqual(dfns.determineDfnType(dfnIface), "interface")

        dfnExtract = E.dfn("Extracted")
        E.pre({"class": "idl extract"}, dfnExtract)
        self.assertEqual(dfns.determineDfnType(dfnExtract), "dfn")

        # 5. CSS text introspection: off by default, enabled with inferCSS=True, loses to explicit/id/ancestor
        for txt in ("@media", "calc()", ":hover", "<length>"):
            self.assertEqual(dfns.determineDfnType(E.dfn(txt), inferCSS=False), "dfn")
        self.assertEqual(dfns.determineDfnType(E.dfn("@media"), inferCSS=True), "at-rule")
        self.assertEqual(dfns.determineDfnType(E.dfn("<length>"), inferCSS=True), "type")
        self.assertEqual(dfns.determineDfnType(E.dfn("<integer [0, 10]>"), inferCSS=True), "value")
        self.assertEqual(dfns.determineDfnType(E.dfn(":hover"), inferCSS=True), "selector")
        self.assertEqual(dfns.determineDfnType(E.dfn("calc()"), inferCSS=True), "function")
        self.assertEqual(
            dfns.determineDfnType(E.dfn({"id": "dom-foo"}, "foo()"), inferCSS=True),
            "dfn",
        )
        # CSS inference loses to explicit type, ID prefix, ancestor class, and ancestor explicit type
        self.assertEqual(
            dfns.determineDfnType(E.dfn({"data-dfn-type": "property"}, "@p1"), inferCSS=True),
            "property",
        )
        self.assertEqual(
            dfns.determineDfnType(E.dfn({"id": "propdef-bar"}, "@p2"), inferCSS=True),
            "property",
        )
        dP3 = E.dfn("@p3")
        E.span({"class": "propdef"}, dP3)
        self.assertEqual(dfns.determineDfnType(dP3, inferCSS=True), "property")
        dP4 = E.dfn("@p4")
        E.span({"data-dfn-type": "property"}, dP4)
        self.assertEqual(dfns.determineDfnType(dP4, inferCSS=True), "property")

    def test_infer_css_dfns_end_to_end_and_bad_grammar_errors(self) -> None:
        bsText = """<pre class=metadata>
Title: Dfn Inference CSS
Group: test
Shortname: dfn-infer-css
Level: 1
Status: LS
ED: http://example.com/dfn-infer-css
Abstract: Testing Infer CSS Dfns including bad grammar dfns.
Editor: Example Editor
Date: 1970-01-01
Infer CSS Dfns: yes
</pre>

* <dfn>@at-rule</dfn>
* <dfn>function()</dfn>
* <dfn>function-with-args(one, two)</dfn>
* <dfn>:selector</dfn>
* <dfn for=foo>''value''</dfn>
* <dfn><<my-type>></dfn>
* <dfn><<@bad-at-rule>></dfn>
* <dfn><<bad-function()>></dfn>
* <dfn><<'bad-property'>></dfn>
* <dfn><<''bad-value''>></dfn>
"""
        buf = io.StringIO()
        with (
            m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"),
            Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            ) as doc,
        ):
            doc.preprocess()
            types = [el.get("data-dfn-type") for el in h.findByTag(doc, "dfn")]
            fnArgs = [el for el in h.findByTag(doc, "dfn") if "function-with-args" in el.textContent()]
            self.assertEqual(len(fnArgs), 1)
            self.assertEqual(fnArgs[0].get("data-lt"), "function-with-args()")
        self.assertEqual(
            types,
            ["at-rule", "function", "function", "selector", "value", "type", "type", "type", "type", "type"],
        )
        console = buf.getvalue()
        self.assertIn("CSS at-rules must be defined in prose, with <dfn>@foo</dfn>.", console)
        self.assertIn("CSS functions must be defined in prose, with <dfn>foo(args)</dfn>.", console)
        self.assertIn("CSS properties must be defined in prose", console)
        self.assertIn("CSS values must be defined in prose, with <dfn value>foo</dfn>.", console)


class TestDiagnosticLineNumbers(unittest.TestCase):
    def test_element_diagnostics_report_line_numbers_without_outerhtml(self) -> None:
        bsText = MINIMAL_SPEC + """
<a link-status="bogus">bad status</a>
<dfn data-dfn-type="bogus">bad dfn</dfn>
<div algorithm="dup">one</div>
<div algorithm="dup">two</div>
<pre class=anchors>
type: dfn; text: local; url: #local
</pre>
<pre class=railroad>
UnknownCmd: foo
</pre>
"""
        buf = io.StringIO()
        with (
            m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"),
            Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            ) as doc,
        ):
            doc.preprocess()
        console = buf.getvalue()
        self.assertRegex(console, r"LINE \d+:\d+: Unknown link status 'bogus'\.")
        self.assertEqual(console.count("Unknown link status 'bogus'."), 1)
        self.assertNotIn("bad status</a>", console)
        self.assertRegex(console, r"LINE \d+:\d+: Unknown dfn type 'bogus'\.")
        self.assertNotIn("bad dfn</dfn>", console)
        self.assertRegex(console, r"LINE \d+:\d+: Multiple declarations of the 'dup' algorithm\.")
        self.assertRegex(console, r"LINE \d+: <pre class=anchors> anchor was defined with a local link '#local'\.")
        self.assertRegex(console, r"LINE \d+:\d+: Line 1 - Unknown command 'UnknownCmd'\.")


class TestTypedScriptData(unittest.TestCase):
    def test_insertable_and_serialization(self) -> None:
        allowAll = config.BoolSet(default=True)
        jc = stylescript.JCManager()

        jc.addSyntaxHighlighting(grammars={})
        self.assertFalse(jc.scripts["microlighter"].insertable(allowAll))
        jc.addSyntaxHighlighting(grammars={"demo": {"scopeName": "source.demo"}})
        self.assertTrue(jc.scripts["microlighter"].insertable(allowAll))
        self.assertIn(
            'let highlightGrammars = {\n"demo": {"scopeName":"source.demo"},\n};',
            jc.scripts["microlighter"].toElement().textContent(),
        )

        refsMap = jc.addRefHints()
        self.assertFalse(jc.scripts["ref-hints"].insertable(allowAll))
        refsMap["#foo"] = Ref("foo", type="dfn", spec="s", shortname="s", level="", status="local", url="#foo")
        self.assertTrue(jc.scripts["ref-hints"].insertable(allowAll))
        self.assertIn(
            '"#foo": {"displayText":"foo","export":true,"for_":[],"level":"","normative":true,"shortname":"s","spec":"s","status":"local","text":"foo","type":"dfn","url":"#foo"},',
            jc.scripts["ref-hints"].toElement().textContent(),
        )

        titles = jc.addLinkTitles()
        self.assertFalse(jc.scripts["link-titles"].insertable(allowAll))
        titles["#b"] = "Expands to: </script>"
        titles["#a"] = "Expands to: alpha"
        self.assertTrue(jc.scripts["link-titles"].insertable(allowAll))
        self.assertIn(
            'let linkTitleData = {\n"#a": "Expands to: alpha",\n"#b": "Expands to: \\u003c/script>",\n};',
            jc.scripts["link-titles"].toElement().textContent(),
        )

        jc.addWpt([])
        self.assertFalse(jc.scripts["wpt"].insertable(allowAll))
        jc.addWpt(["b.html", "a.html", "a.html"])
        self.assertTrue(jc.scripts["wpt"].insertable(allowAll))
        self.assertIn('let wptData = {\n"paths": ["a.html","b.html"],\n};', jc.scripts["wpt"].toElement().textContent())

        panels = jc.addDfnPanels()
        self.assertFalse(jc.scripts["dfn-panel"].insertable(allowAll))
        panels["foo"] = stylescript.DfnPanel(
            dfnID="foo",
            url="#foo",
            dfnText="foo",
            refSections=[stylescript.DfnPanelSection(title="1. Intro", refs=[stylescript.DfnPanelRef(id="ref-1")])],
            external=False,
        )
        self.assertTrue(jc.scripts["dfn-panel"].insertable(allowAll))
        self.assertIn(
            '"foo": {"dfnID":"foo","dfnText":"foo","external":false,"refSections":[{"refs":[{"id":"ref-1"}],"title":"1. Intro"}],"url":"#foo"},',
            jc.scripts["dfn-panel"].toElement().textContent(),
        )


class TestTranslations(unittest.TestCase):
    def test_language_tag_normalization_and_candidates(self) -> None:
        self.assertEqual(translate.normalizeLanguageTag(" zh-Hans "), "zh_Hans")
        self.assertEqual(translate.languageCandidates("zh-Hans-CN"), ["zh_Hans_CN", "zh_Hans", "zh"])
        self.assertEqual(translate.languageCandidates("en"), ["en"])
        self.assertEqual(translate.languageCandidates("   "), [])
        self.assertEqual(_t("Index"), "Index")

    def test_gettext_tools_and_spec_rendering_round_trip(self) -> None:
        import shutil  # noqa: PLC0415

        from bikeshed.translate import tools  # noqa: PLC0415
        from tests.unit.dom_selectors import find, findAll  # noqa: PLC0415

        if any(shutil.which(binName) is None for binName in ("xgettext", "msginit", "msgmerge", "msgfmt")):
            self.skipTest("GNU gettext CLI tools not installed")

        with tempfile.TemporaryDirectory() as tmpDir:
            potPath = os.path.join(tmpDir, "messages.pot")
            localesDir = os.path.join(tmpDir, "locales")
            buf = io.StringIO()
            with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
                self.assertTrue(tools.run(extract=True, initLang="xx", potPath=potPath, localesDir=localesDir))
                poPath = os.path.join(localesDir, "xx", "LC_MESSAGES", "bikeshed.po")
                self.assertTrue(os.path.isfile(potPath))
                self.assertTrue(os.path.isfile(poPath))
                self.assertFalse(tools.initLocale("../evil", potPath=potPath, localesDir=localesDir))
                self.assertFalse(tools.initLocale("xx", potPath=potPath, localesDir=localesDir))

            poContent = textwrap.dedent(
                """\
                msgid ""
                msgstr ""
                "Language: xx\\n"
                "MIME-Version: 1.0\\n"
                "Content-Type: text/plain; charset=UTF-8\\n"
                "Content-Transfer-Encoding: 8bit\\n"

                msgid "Index"
                msgstr "XX-Index"

                msgid "Property Index"
                msgstr "XX-PropIndex"

                msgid "Editor"
                msgstr "XX-Editor"

                msgid "Name"
                msgstr "XX-Name"

                msgid "Value"
                msgstr "XX-Value"

                msgid "Initial"
                msgstr "XX-Initial"

                msgid "Inherited"
                msgstr "XX-Inherited"

                msgid "Inh."
                msgstr "XX-Inh"

                msgid "Animation type"
                msgstr "XX-Anim"

                msgid "Anim\xadation type"
                msgstr "XX-AnimCol"

                msgid "all elements"
                msgstr "XX-all"

                msgid "(This is a tracking vector.)"
                msgstr "XX-tv-alt"

                msgid "There is a tracking vector here."
                msgstr "XX-tv-title"
                """,
            )
            with open(poPath, "w", encoding="utf-8") as fh:
                fh.write(poContent)

            with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
                self.assertTrue(tools.run(merge=True, compileMo=True, potPath=potPath, localesDir=localesDir))
            self.assertTrue(os.path.isfile(os.path.join(localesDir, "xx", "LC_MESSAGES", "bikeshed.mo")))

            with translate.usingLanguage("xx-Region", localesDir=localesDir):
                self.assertEqual(_t("Index"), "XX-Index")
                self.assertEqual(_t("Untranslated string"), "Untranslated string")
            # Active translation resets once the context exits.
            self.assertEqual(_t("Index"), "Index")

            bsText = """<pre class=metadata>
Title: Translated Spec
Shortname: tr-spec
Group: test
Status: LS
ED: https://example.com/tr-spec
Editor: Jane Doe
Abstract: Testing translations.
Language: xx-Region
</pre>

<pre class=propdef>
Name: foo-prop
Value: auto | none
Initial: auto
Inherited: no
Animation type: discrete
</pre>

<p tracking-vector>Tracks users.</p>
"""
            with (
                mock.patch.object(translate.translate, "LOCALES_DIR", localesDir),
                mock.patch.dict(
                    translate.translate._CATALOG_CACHE,  # pylint: disable=protected-access
                    {},
                    clear=True,
                ),
                m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
                Spec(
                    inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                ) as doc,
            ):
                doc.applyTestMetadata()
                doc.preprocess()
                indexHeading = find("#index .content", doc)
                assert indexHeading is not None
                self.assertEqual(indexHeading.textContent(), "XX-Index")
                propIndexHeading = find("#property-index .content", doc)
                assert propIndexHeading is not None
                self.assertEqual(propIndexHeading.textContent(), "XX-PropIndex")
                propIndexHeaders = [th.textContent() for th in findAll("table.index thead th", doc)]
                self.assertIn("XX-Name", propIndexHeaders)
                self.assertIn("XX-Inh", propIndexHeaders)
                self.assertIn("XX-AnimCol", propIndexHeaders)
                propDefHeaders = [th.textContent() for th in findAll("table.propdef th", doc)]
                self.assertIn("XX-Name:", propDefHeaders)
                self.assertIn("XX-Value:", propDefHeaders)
                editorDt = find("dt.editor", doc)
                assert editorDt is not None
                self.assertEqual(editorDt.textContent(), "XX-Editor:")
                tvSvg = find("a.tracking-vector svg", doc)
                assert tvSvg is not None
                self.assertEqual(tvSvg.get("aria-label"), "XX-tv-alt")
            self.assertEqual(_t("Index"), "Index")


if __name__ == "__main__":
    unittest.main()
