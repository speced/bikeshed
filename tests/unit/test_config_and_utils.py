from __future__ import annotations

import contextvars
import dataclasses
import io
import json
import ntpath
import os
import posixpath
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from result import Err, Ok

from bikeshed import bsresult, conditional, config, doctypes, h, metadata, repository, retrieve, t
from bikeshed import messages as m
from bikeshed.config.BoolSet import BoolSet
from bikeshed.h.dom import E
from bikeshed.h.index import DocumentIndex
from bikeshed.h.parser import DEFAULT_PARSE_CONFIG, Stream
from bikeshed.h.parser import css as parserCss
from bikeshed.h.parser import html as parserHtml
from bikeshed.h.tree import Element
from bikeshed.stringEnum import StringEnum
from tests.unit.dom_selectors import find


class TestBoolSet(unittest.TestCase):
    def test_defaults_explicit_overrides_and_mapping_ops(self) -> None:
        bs = BoolSet(["a", "b"], default=False)
        self.assertTrue("a" in bs)
        self.assertTrue(bs["b"])
        self.assertFalse("c" in bs)
        self.assertTrue(bs.hasExplicit("a"))
        self.assertTrue(bs.explicitTrue("a"))
        self.assertFalse(bs.explicitFalse("a"))
        self.assertFalse(bs.hasExplicit("c"))

        bs["a"] = False
        self.assertFalse("a" in bs)
        self.assertTrue(bs.hasExplicit("a"))
        self.assertTrue(bs.explicitFalse("a"))
        self.assertFalse(bs.explicitTrue("a"))

        del bs["a"]
        self.assertFalse(bs.hasExplicit("a"))
        self.assertEqual(len(bs), 1)
        self.assertEqual(list(bs), ["b"])
        self.assertIn("default=False", repr(bs))

    def test_default_true_and_update_propagation(self) -> None:
        bs = BoolSet({"off": False, "on": True}, default=True)
        self.assertTrue("anything" in bs)
        self.assertFalse("off" in bs)
        self.assertIn("default=True", repr(bs))

        target = BoolSet(["x"], default=False)
        target.update(bs, extra=False)
        # Updating with a default=True BoolSet upgrades target.default to True
        self.assertTrue(target.default)
        self.assertTrue("unmentioned" in target)
        self.assertFalse("off" in target)
        self.assertFalse("extra" in target)
        self.assertTrue("x" in target)


class TestStringEnumAndResult(unittest.TestCase):
    def test_string_enum(self) -> None:
        colors = StringEnum("red", "green", "blue")
        self.assertEqual(colors.red, "red")
        self.assertEqual(colors["green"], "green")
        self.assertIn("blue", colors)
        self.assertNotIn("yellow", colors)
        self.assertEqual(len(colors), 3)
        self.assertEqual(list(colors), ["red", "green", "blue"])
        with self.assertRaises(IndexError):
            _ = colors.missing

    def test_bsresult_guards(self) -> None:
        self.assertTrue(bsresult.isOk(Ok(42)))
        self.assertFalse(bsresult.isErr(Ok(42)))
        self.assertTrue(bsresult.isErr(Err("nope")))
        self.assertFalse(bsresult.isOk(Err("nope")))


class TestConfigHelpers(unittest.TestCase):
    def test_englishFromList(self) -> None:
        self.assertEqual(config.englishFromList(["a"]), "a")
        self.assertEqual(config.englishFromList(["a", "b"]), "a or b")
        self.assertEqual(config.englishFromList(["a", "b"], "and"), "a and b")
        self.assertEqual(config.englishFromList(["a", "b", "c"]), "a, b, or c")
        self.assertEqual(config.englishFromList(["a", "b", "c"], "and"), "a, b, and c")

    def test_intersperse_and_flatIntersperse(self) -> None:
        self.assertEqual(list(config.intersperse([], ",")), [])
        self.assertEqual(list(config.intersperse(["a"], ",")), ["a"])
        self.assertEqual(list(config.intersperse(["a", "b", "c"], ",")), ["a", ",", "b", ",", "c"])
        self.assertEqual(
            list(config.flatIntersperse([[1, 2], [3], [4, 5]], [0])),
            [1, 2, 0, 3, 0, 4, 5],
        )

    def test_uniqueList(self) -> None:
        self.assertEqual(config.uniqueList([]), [])
        self.assertEqual(config.uniqueList(["b", "a", "b", "c", "a"]), ["b", "a", "c"])
        self.assertEqual(config.uniqueList((x % 3 for x in range(7))), [0, 1, 2])

    def test_reSubObject_and_processTextNodes(self) -> None:
        pat = re.compile(r"\d+")
        pieces = config.reSubObject(pat, "a1b22c", lambda match: int(match.group(0)))
        self.assertEqual(pieces, ["a", 1, "b", 22, "c"])

        el = Element("span")
        nodes = config.processTextNodes(["x1y", el, "z2"], pat, lambda match: E.b(match.group(0)))
        self.assertEqual(nodes[0], "x")
        self.assertIsInstance(nodes[1], Element)
        self.assertEqual(nodes[1].textContent(), "1")  # type: ignore[union-attr]
        self.assertEqual(nodes[2], "y")
        self.assertIs(nodes[3], el)
        self.assertEqual(nodes[4], "z")
        self.assertEqual(nodes[5].textContent(), "2")  # type: ignore[union-attr]
        self.assertEqual(nodes[6], "")

    def test_simplifyText_and_splitForValues(self) -> None:
        self.assertEqual(config.simplifyText("  Foo Bar()  "), "foo-bar")
        self.assertEqual(config.simplifyText("foo(bar, baz)"), "foo-bar-baz")
        self.assertEqual(config.simplifyText("CSS/Color: Level 4!"), "css-color-level-4")

        self.assertIsNone(config.splitForValues(None))
        self.assertEqual(config.splitForValues("   "), [])
        self.assertEqual(config.splitForValues("Window"), ["Window"])
        self.assertEqual(config.splitForValues("Window, Worker ,  Document"), ["Window", "Worker", "Document"])
        # Commas inside function parentheses must NOT split!
        self.assertEqual(
            config.splitForValues("foo(a, b), bar(c, d), baz"),
            ["foo(a, b)", "bar(c, d)", "baz"],
        )

    def test_safeIndex_and_chrootPath(self) -> None:
        self.assertEqual(config.safeIndex(["a", "b", "c"], "b"), 1)
        self.assertIsNone(config.safeIndex(["a", "b"], "z"))
        self.assertEqual(config.safeIndex(["a", "b"], "z", -1), -1)

        with tempfile.TemporaryDirectory() as tmpdir:
            inside = os.path.join(tmpdir, "sub", "file.bs")
            self.assertEqual(config.chrootPath(tmpdir, inside), os.path.abspath(inside))
            outside = os.path.abspath(os.path.join(tmpdir, "..", "escape.bs"))
            buf = io.StringIO()
            with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"), self.assertRaises(Exception):
                config.chrootPath(tmpdir, outside)
            self.assertIn("outside the source document's directory", buf.getvalue())


class TestDfnTypes(unittest.TestCase):
    def test_type_sets_and_linkTypeIn(self) -> None:
        self.assertTrue(config.typesUsingFor.isdisjoint(config.typesNotUsingFor))
        for dfnType in config.dfnClassToType.values():
            self.assertIn(dfnType, config.linkTypeToDfnType)
            self.assertTrue(config.linkTypeIn(dfnType, "all"))
        self.assertTrue(config.linkTypeIn("property", "propdesc"))
        self.assertTrue(config.linkTypeIn("method", "functionish"))
        self.assertTrue(config.linkTypeIn("interface", "idl"))
        self.assertTrue(config.linkTypeIn("interface", "idl-name"))
        self.assertFalse(config.linkTypeIn("method", "idl-name"))
        self.assertFalse(config.linkTypeIn("property", "idl"))
        self.assertFalse(config.linkTypeIn("cddl-parameter", "cddl"))
        self.assertTrue(config.linkTypeIn("cddl-type", "cddl"))

    def test_adjustKey_casing_heuristics(self) -> None:
        # Case-sensitive types preserve exact casing
        self.assertEqual(config.adjustKey("HTMLElement", "interface"), ("HTMLElement", "HTMLElement"))
        self.assertEqual(config.adjustKey("Foo", "method"), ("Foo", "Foo"))

        # Lowercase types lowercase sentence-initial simple words, keep camelCase/acronyms/non-trivial
        self.assertEqual(config.adjustKey("Color", "dfn"), ("color", "color"))
        self.assertEqual(config.adjustKey("Block container", "dfn"), ("block container", "block container"))
        self.assertEqual(config.adjustKey("CSS", "dfn"), ("css", "CSS"))
        self.assertEqual(config.adjustKey("camelCase", "dfn"), ("camelcase", "camelCase"))
        self.assertEqual(config.adjustKey("Foo/bar", "dfn"), ("foo/bar", "Foo/bar"))
        self.assertEqual(config.adjustKey("already lower", "dfn"), ("already lower", "already lower"))

    def test_typeRe_patterns(self) -> None:
        self.assertIsNotNone(config.typeRe["property"].match("border-top-width"))
        self.assertIsNone(config.typeRe["property"].match("not a prop"))
        self.assertIsNotNone(config.typeRe["at-rule"].match("@media"))
        self.assertIsNone(config.typeRe["at-rule"].match("media"))
        self.assertIsNotNone(config.typeRe["type"].match("<length>"))
        self.assertIsNone(config.typeRe["type"].match("length"))
        self.assertIsNotNone(config.typeRe["function"].match("calc(1px + 2px)"))
        self.assertIsNotNone(config.typeRe["selector"].match(":hover"))
        self.assertIsNotNone(config.typeRe["selector"].match("::before"))


class TestConditionals(unittest.TestCase):
    def test_parseConditions(self) -> None:
        conds = list(conditional.parseConditions("W3C/WD, ED, text macro: FOO, boilerplate: header, "))
        self.assertEqual(
            conds,
            [
                conditional.Condition("status", "W3C/WD"),
                conditional.Condition("status", "ED"),
                conditional.Condition("text macro", "FOO"),
                conditional.Condition("boilerplate", "header"),
            ],
        )

        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            bad = list(conditional.parseConditions("not a valid condition!"))
        self.assertEqual(bad, [])
        self.assertIn("Unknown include/exclude-if condition", buf.getvalue())

    def test_processConditionals_include_exclude_and_if_wrapper(self) -> None:
        # Covers conditional001, conditional002, conditional003
        mgr = doctypes.DoctypeManager.fromKdlStr(
            """
            org "W3C" {
                group "CSSWG"
                status "ED" "Editor's Draft"
                status "WD" "Working Draft"
                status "CR" "Candidate Recommendation"
            }
            """,
        )
        dt = mgr.getDoctype("W3C", "CSSWG", "ED")

        root = Element("html")
        DocumentIndex(root, building=False)
        body = Element("body")
        root.appendChild(Element("head"), body)
        body.appendChild(
            E.div({"bs-boilerplate": "logo"}),
            # conditional001: bare status, org/status, wrong org, wrong status, OR lists, inline spans
            E.p({"id": "keep-bare", "bs-include-if": "ED"}, "a"),
            E.p({"id": "keep-org", "bs-include-if": "W3C/ED"}, "b"),
            E.p({"id": "drop-org", "bs-include-if": "OTHER/ED"}, "c"),
            E.p({"id": "drop-status", "bs-include-if": "WD"}, "d"),
            E.p({"id": "drop-ex-bare", "bs-exclude-if": "ED"}, "e"),
            E.p({"id": "drop-ex-org", "bs-exclude-if": "W3C/ED"}, "f"),
            E.p({"id": "keep-ex-org", "bs-exclude-if": "OTHER/ED"}, "g"),
            E.p({"id": "keep-ex-status", "bs-exclude-if": "WD"}, "h"),
            E.p({"id": "keep-or", "bs-include-if": "CR, ED"}, "i"),
            E.p({"id": "drop-or", "bs-include-if": "CR, WD"}, "j"),
            E.p({"id": "keep-ex-or", "bs-exclude-if": "CR, WD"}, "k"),
            E.p({"id": "drop-ex-or", "bs-exclude-if": "CR, ED"}, "l"),
            E.p(
                E.span({"id": "keep-inline", "bs-include-if": "ED"}, "yes"),
                E.span({"id": "drop-inline", "bs-exclude-if": "ED"}, "no"),
            ),
            # conditional003: text macros (case-insensitive prefix, case-sensitive name) & boilerplates
            E.p({"id": "keep-macro", "bs-include-if": "text macro: MYMACRO"}, "m1"),
            E.p({"id": "keep-macro-upper", "bs-include-if": "TEXT MACRO: MYMACRO"}, "m2"),
            E.p({"id": "drop-macro-ex", "bs-exclude-if": "text macro: MYMACRO"}, "m3"),
            E.p({"id": "drop-macro-case", "bs-include-if": "text macro: mymacro"}, "m4"),
            E.p({"id": "drop-macro-missing", "bs-include-if": "text macro: NOPE"}, "m5"),
            E.p({"id": "keep-bp", "bs-include-if": "boilerplate: logo"}, "b1"),
            E.p({"id": "drop-bp-case", "bs-include-if": "boilerplate: LOGO"}, "b2"),
            E.p({"id": "drop-bp-missing", "bs-include-if": "boilerplate: missing"}, "b3"),
            # conditional002: single, inside element, stacked, interleaved, excluded, and no-attr <if-wrapper>
            h.createElement("if-wrapper", {"bs-include-if": "ED"}, E.span({"id": "unwrapped"}, "kept")),
            E.div(h.createElement("if-wrapper", {"bs-include-if": "ED"}, E.span({"id": "inside-div"}, "kept"))),
            h.createElement(
                "if-wrapper",
                {"bs-include-if": "ED"},
                h.createElement("if-wrapper", {"bs-include-if": "ED"}, E.span({"id": "stacked"}, "kept")),
            ),
            h.createElement(
                "if-wrapper",
                {"bs-include-if": "ED"},
                E.div(
                    {"id": "outer-between"},
                    h.createElement("if-wrapper", {"bs-include-if": "ED"}, E.span({"id": "inner-between"}, "kept")),
                ),
            ),
            h.createElement("if-wrapper", {"bs-exclude-if": "ED"}, E.span({"id": "dropped"}, "gone")),
            h.createElement("if-wrapper", {}, E.span({"id": "bad-wrapper"}, "err")),
        )

        @dataclasses.dataclass
        class _Doc:
            document: Element
            doctype: doctypes.Doctype
            macros: dict[str, str]

        doc = _Doc(document=root, doctype=dt, macros={"MYMACRO": "yes"})
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            conditional.processConditionals(doc)  # type: ignore[arg-type]

        ids = [el.get("id") for el in h.findByAttr(body, "id")]
        self.assertEqual(
            ids,
            [
                "keep-bare",
                "keep-org",
                "keep-ex-org",
                "keep-ex-status",
                "keep-or",
                "keep-ex-or",
                "keep-inline",
                "keep-macro",
                "keep-macro-upper",
                "keep-bp",
                "unwrapped",
                "inside-div",
                "stacked",
                "outer-between",
                "inner-between",
            ],
        )
        # No <if-wrapper> elements remain in the tree, and conditional bs-* attrs are stripped
        self.assertEqual(h.findByTag(body, "if-wrapper"), [])
        kept = find("#keep-bare", body)
        assert kept is not None
        self.assertFalse(kept.hasAttr("bs-include-if"))
        # Missing attributes on <if-wrapper> logged an error
        self.assertIn("<if-wrapper>", buf.getvalue())


class TestLazyImportsAndManifestHeader(unittest.TestCase):
    def test_manifest_header_fast_path_and_fallback(self) -> None:
        from bikeshed.update.manifest import CURRENT_VERSION, Manifest, ManifestHeader  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            intPath = os.path.join(tmpdir, "int.txt")
            with open(intPath, "w", encoding="utf-8") as fh:
                fh.write(
                    f'manifest updated=(date-time)"2026-11-30T01:40:22.451755+00:00" version={CURRENT_VERSION} {{\n',
                )
                fh.write('\tfile hash="abc" path=foo.json\n}\n')
            mInt = ManifestHeader.fromFile(intPath)
            assert mInt is not None
            self.assertIsInstance(mInt, ManifestHeader)
            self.assertEqual(mInt.version, CURRENT_VERSION)
            self.assertEqual(mInt.dt, datetime(2026, 11, 30, 1, 40, 22, 451755, tzinfo=timezone.utc))

            floatPath = os.path.join(tmpdir, "float.txt")
            with open(floatPath, "w", encoding="utf-8") as fh:
                fh.write(
                    f'manifest updated=(date-time)"2026-06-09T21:26:36.177360+00:00" version={CURRENT_VERSION}.0 {{\n}}\n',
                )
            mFloat = ManifestHeader.fromFile(floatPath)
            assert mFloat is not None
            self.assertEqual(mFloat.version, CURRENT_VERSION)
            self.assertIs(type(mFloat.version), int)

            reorderedPath = os.path.join(tmpdir, "reordered.txt")
            with open(reorderedPath, "w", encoding="utf-8") as fh:
                fh.write(
                    f'manifest version={CURRENT_VERSION} updated=(date-time)"2026-06-09T21:26:36+00:00" {{\n',
                )
                fh.write('\tfile hash="abc" path=foo.json\n}\n')
            mReordered = ManifestHeader.fromFile(reorderedPath)
            assert mReordered is not None
            self.assertEqual(mReordered.version, CURRENT_VERSION)
            self.assertEqual(mReordered.dt, datetime(2026, 6, 9, 21, 26, 36, tzinfo=timezone.utc))

            fallbackPath = os.path.join(tmpdir, "fallback.txt")
            with open(fallbackPath, "w", encoding="utf-8") as fh:
                fh.write("// leading KDL comment forces full parser fallback\n")
                fh.write(
                    f'manifest version={CURRENT_VERSION}.0 updated=(date-time)"2026-06-09T21:26:36+00:00" {{\n',
                )
                fh.write('\tfile hash="abc" path=foo.json\n}\n')
            mFallback = ManifestHeader.fromFile(fallbackPath)
            assert mFallback is not None
            self.assertIsInstance(mFallback, ManifestHeader)
            self.assertEqual(mFallback.version, CURRENT_VERSION)
            self.assertIs(type(mFallback.version), int)
            self.assertEqual(mFallback.dt, datetime(2026, 6, 9, 21, 26, 36, tzinfo=timezone.utc))

            # Version is extracted and checked first: a higher-than-expected version bails
            # immediately without looking for `updated` or falling back to KDL.
            futureVer = CURRENT_VERSION + 1
            futureFastPath = os.path.join(tmpdir, "future_fast.txt")
            with open(futureFastPath, "w", encoding="utf-8") as fh:
                fh.write(f'manifest version={futureVer} new-schema="v2" {{\n}}\n')
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(Manifest, "fromString", side_effect=AssertionError("should not fall back")),
            ):
                self.assertIsNone(ManifestHeader.fromFile(futureFastPath))
            self.assertIn(f"Manifest version {futureVer}", buf.getvalue())

            # Full KDL path also checks version before reading `updated` or file entries.
            futureKdlPath = os.path.join(tmpdir, "future_kdl.txt")
            with open(futureKdlPath, "w", encoding="utf-8") as fh:
                fh.write(f'// comment\nmanifest version={futureVer} new-schema="v2" {{\n}}\n')
            buf2 = io.StringIO()
            with m.newMessageState(fh=buf2, printMode="plain", dieOn="nothing"):
                self.assertIsNone(ManifestHeader.fromFile(futureKdlPath))
            self.assertIn(f"Manifest version {futureVer}", buf2.getvalue())

    def test_cli_and_spec_imports_stay_lazy(self) -> None:
        # Subprocess ensures a clean sys.modules without earlier test imports.
        code = """
import sys
import bikeshed
import bikeshed.cli

cli_forbidden = {
    "requests", "aiohttp", "aiofiles", "kdl", "PIL",
    "cddlparser", "isodate", "tenacity", "alive_progress",
    "attr", "bikeshed.Spec", "bikeshed.test", "bikeshed.idl.parser", "bikeshed.idl.queries",
}
leaked_cli = sorted(m for m in cli_forbidden if m in sys.modules)
assert not leaked_cli, f"CLI leaked eager imports: {leaked_cli}"

from bikeshed.Spec import Spec as SpecFromSubmod
from bikeshed import Spec as SpecFromPkg
assert SpecFromSubmod is SpecFromPkg, "bikeshed.Spec should resolve to the Spec class"
assert bikeshed.Spec is SpecFromPkg

spec_forbidden = {
    "requests", "aiohttp", "aiofiles", "kdl", "PIL",
    "cddlparser", "isodate", "tenacity", "alive_progress",
    "attr", "bikeshed.update.updateManifest", "bikeshed.test", "bikeshed.idl.parser", "bikeshed.idl.queries",
}
leaked_spec = sorted(m for m in spec_forbidden if m in sys.modules)
assert not leaked_spec, f"Spec leaked eager imports: {leaked_spec}"

from bikeshed import retrieve
from bikeshed.Spec import fetchDoctypes
mgr = fetchDoctypes(retrieve.DataFileRequester(fileType="readonly"))
assert "W3C" in mgr.orgs
assert "kdl" not in sys.modules, "fetchDoctypes should use cached doctypes.json without importing kdl"
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)  # noqa: S603
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_doctypes_json_cache_and_invalidation(self) -> None:
        from bikeshed.Spec import fetchDoctypes  # noqa: PLC0415

        class DirRequester(retrieve.DataFileRequester):
            def __init__(self, rootDir: str, fallback: retrieve.DataFileRequester | None = None) -> None:
                super().__init__(fileType="readonly", fallback=fallback)
                self._rootDir = rootDir

            def _buildPath(self, segs: t.Sequence[str], fileType: str | None = None) -> str:
                del fileType
                return os.path.join(self._rootDir, *segs)

        with tempfile.TemporaryDirectory() as tmpdir:
            bpDir = os.path.join(tmpdir, "boilerplate")
            os.makedirs(bpDir)
            kdlPath = os.path.join(bpDir, "doctypes.kdl")
            cachePath = os.path.join(tmpdir, "doctypes.json")

            kdlV1 = """
status "LS" "Living Standard"
org "W3C" {
    group "CSSWG" priv-sec=#true type="wg" {
        requires "ED"
    }
    status "ED" "Editor's Draft" {
        group-types "wg"
    }
}
"""
            with open(kdlPath, "w", encoding="utf-8") as fh:
                fh.write(kdlV1)

            req = DirRequester(tmpdir, fallback=retrieve.DataFileRequester(fileType="readonly"))
            mgr1 = fetchDoctypes(req)
            self.assertTrue(os.path.isfile(cachePath))
            self.assertIn("LS", mgr1.genericStatuses)
            self.assertIsNone(mgr1.genericStatuses["LS"].orgName)
            self.assertEqual(mgr1.orgs["W3C"].groups["CSSWG"].orgName, "W3C")
            self.assertEqual(mgr1.orgs["W3C"].groups["CSSWG"].type, "wg")

            # Second load must use the JSON cache without invoking KDL parsing
            with mock.patch.object(
                doctypes.DoctypeManager,
                "fromKdlStr",
                side_effect=AssertionError("should have used doctypes.json cache"),
            ):
                mgrCached = fetchDoctypes(req)
            self.assertEqual(mgrCached.toJsonDict(), mgr1.toJsonDict())

            # Modifying doctypes.kdl with the SAME byte length and SAME mtime still invalidates via sourceHash
            st = os.stat(kdlPath)
            kdlV2 = kdlV1.replace('"CSSWG"', '"SVGWG"')
            self.assertEqual(len(kdlV2), len(kdlV1))
            with open(kdlPath, "w", encoding="utf-8") as fh:
                fh.write(kdlV2)
            os.utime(kdlPath, (st.st_atime, st.st_mtime))

            mgr2 = fetchDoctypes(req)
            self.assertIn("SVGWG", mgr2.orgs["W3C"].groups)
            self.assertNotIn("CSSWG", mgr2.orgs["W3C"].groups)

            # Corrupt JSON or mismatched cache version triggers clean recomputation
            with open(cachePath, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            mgr3 = fetchDoctypes(req)
            self.assertIn("SVGWG", mgr3.orgs["W3C"].groups)

            with open(cachePath, encoding="utf-8") as fh:
                badVer = json.loads(fh.read())
            badVer["version"] = 999
            with open(cachePath, "w", encoding="utf-8") as fh:
                json.dump(badVer, fh)
            mgr4 = fetchDoctypes(req)
            self.assertIn("SVGWG", mgr4.orgs["W3C"].groups)
            with open(cachePath, encoding="utf-8") as fh:
                self.assertEqual(json.loads(fh.read())["version"], 1)

        # Readonly doctypes.json matches readonly doctypes.kdl
        roReq = retrieve.DataFileRequester(fileType="readonly")
        roKdl = roReq.fetch("boilerplate", "doctypes.kdl", str=True)
        self.assertEqual(fetchDoctypes(roReq).toJsonDict(), doctypes.DoctypeManager.fromKdlStr(roKdl).toJsonDict())

    def test_repo_kdl_files_are_strict_kdl2_and_doctypes_tolerates_kdl1(self) -> None:
        import kdl  # noqa: PLC0415

        from bikeshed.fonts.fonts import Font  # noqa: PLC0415

        repoRoot = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        strictKdl2 = kdl.ParseConfig(version=2)
        for relPath in (
            "bikeshed/fonts/smallblocks.bsfont",
            "bikeshed/fonts/bigblocks.bsfont",
            "bikeshed/spec-data/readonly/boilerplate/doctypes.kdl",
            "bikeshed/spec-data/readonly/manifest.kdl",
            "tests/metadata.kdl",
        ):
            fullPath = os.path.join(repoRoot, relPath)
            with open(fullPath, encoding="utf-8") as fh:
                doc = kdl.parse(fh.read(), strictKdl2)
            self.assertGreater(len(doc.nodes), 0, relPath)

        for fontName in ("smallblocks.bsfont", "bigblocks.bsfont"):
            font = Font.fromPath(config.scriptPath("fonts", fontName))
            self.assertEqual(font.md.height, 7)
            for ch in ("A", "z", "#", "&", "~", '"', "\\", " "):
                self.assertIn(ch, font.glyphs)
            rendered = font.write('Hi #&~"\\')
            self.assertEqual(len(rendered), font.md.height)

        # DoctypeManager.fromKdlStr() tolerantly parses KDL1 files from older external data.
        legacyMgr = doctypes.DoctypeManager.fromKdlStr(
            'org "W3C" {\n    group "W3T" type=null priv-sec=false\n    group "CSSWG" priv-sec=true\n}\n',
        )
        self.assertIsNone(legacyMgr.orgs["W3C"].groups["W3T"].type)
        self.assertFalse(legacyMgr.orgs["W3C"].groups["W3T"].privSec)
        self.assertTrue(legacyMgr.orgs["W3C"].groups["CSSWG"].privSec)


class TestVcsHelpers(unittest.TestCase):
    def test_non_repo_skips_subprocesses(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch("subprocess.check_output", side_effect=AssertionError("should not spawn subprocess")),
        ):
            self.assertIsNone(repository.findGitDirs(tmpdir))
            self.assertIsNone(repository.findHgDir(tmpdir))
            self.assertIsNone(repository.getVcsRevision(tmpdir))
            self.assertIsNone(repository.getGithubRepositoryFromGitDir(tmpdir))

    def test_git_loose_packed_detached_and_remotes_without_subprocess(self) -> None:
        sha1 = "a" * 40
        sha2 = "b" * 40
        sha3 = "c" * 40
        with tempfile.TemporaryDirectory() as tmpdir:
            gitDir = os.path.join(tmpdir, ".git")
            os.makedirs(os.path.join(gitDir, "refs", "heads"))
            nested = os.path.join(tmpdir, "sub", "dir")
            os.makedirs(nested)

            with open(os.path.join(gitDir, "HEAD"), "w", encoding="utf-8") as fh:
                fh.write("ref: refs/heads/main\n")
            with open(os.path.join(gitDir, "refs", "heads", "main"), "w", encoding="utf-8") as fh:
                fh.write(sha1 + "\n")
            with open(os.path.join(gitDir, "config"), "w", encoding="utf-8") as fh:
                fh.write('[core]\n\tbare = false\n[remote "origin"]\n\turl = git@github.com:speced/bikeshed.git\n')

            with mock.patch("subprocess.check_output", side_effect=AssertionError("should not spawn subprocess")):
                # Loose ref from nested subdir
                self.assertEqual(repository.getVcsRevision(nested), sha1)
                repo = repository.getGithubRepositoryFromGitDir(nested)
                self.assertIsNotNone(repo)
                assert repo is not None
                self.assertEqual(repo.name, "speced/bikeshed")

                # Packed ref when loose ref is absent
                os.remove(os.path.join(gitDir, "refs", "heads", "main"))
                with open(os.path.join(gitDir, "packed-refs"), "w", encoding="utf-8") as fh:
                    fh.write(f"# pack-refs with: peeled\n{sha2} refs/heads/main\n")
                self.assertEqual(repository.getVcsRevision(nested), sha2)

                # Detached HEAD
                with open(os.path.join(gitDir, "HEAD"), "w", encoding="utf-8") as fh:
                    fh.write(sha3 + "\n")
                self.assertEqual(repository.getVcsRevision(nested), sha3)

    def test_git_worktree_pointer_and_commondir(self) -> None:
        sha = "d" * 40
        with tempfile.TemporaryDirectory() as tmpdir:
            commonDir = os.path.join(tmpdir, "main-git")
            wtGitDir = os.path.join(commonDir, "worktrees", "wt1")
            wtWorkDir = os.path.join(tmpdir, "wt1")
            os.makedirs(os.path.join(commonDir, "refs", "heads"))
            os.makedirs(wtGitDir)
            os.makedirs(wtWorkDir)

            with open(os.path.join(wtWorkDir, ".git"), "w", encoding="utf-8") as fh:
                fh.write(f"gitdir: {wtGitDir}\n")
            with open(os.path.join(wtGitDir, "commondir"), "w", encoding="utf-8") as fh:
                fh.write("../..\n")
            with open(os.path.join(wtGitDir, "HEAD"), "w", encoding="utf-8") as fh:
                fh.write("ref: refs/heads/feat\n")
            with open(os.path.join(commonDir, "refs", "heads", "feat"), "w", encoding="utf-8") as fh:
                fh.write(sha + "\n")
            with open(os.path.join(commonDir, "config"), "w", encoding="utf-8") as fh:
                fh.write('[remote "origin"]\n\turl = https://github.com/w3c/csswg-drafts\n')

            with mock.patch("subprocess.check_output", side_effect=AssertionError("should not spawn subprocess")):
                self.assertEqual(repository.getVcsRevision(wtWorkDir), sha)
                repo = repository.getGithubRepositoryFromGitDir(wtWorkDir)
                assert repo is not None
                self.assertEqual(repo.name, "w3c/csswg-drafts")

    def test_nearest_vcs_wins_for_nested_git_and_hg(self) -> None:
        outerSha = "a" * 40
        innerSha = "b" * 40
        hgRev = "1234567890abcdef"
        with tempfile.TemporaryDirectory() as tmpdir:
            # Outer .git with inner .hg -> inner .hg must win
            outerGit = os.path.join(tmpdir, ".git")
            os.makedirs(outerGit)
            with open(os.path.join(outerGit, "HEAD"), "w", encoding="utf-8") as fh:
                fh.write(outerSha + "\n")

            innerHgRoot = os.path.join(tmpdir, "hg-child")
            os.makedirs(os.path.join(innerHgRoot, ".hg"))
            hgSubdir = os.path.join(innerHgRoot, "sub")
            os.makedirs(hgSubdir)

            with mock.patch("subprocess.check_output", return_value=f"{hgRev}\n".encode()) as mocked:
                self.assertEqual(repository.getVcsRevision(hgSubdir), hgRev)
                mocked.assert_called_once()
                self.assertEqual(mocked.call_args.args[0][0], "hg")

            # Nested .git inside that .hg -> innermost .git must win without calling hg
            innerGitRoot = os.path.join(hgSubdir, "git-grandchild")
            os.makedirs(os.path.join(innerGitRoot, ".git"))
            with open(os.path.join(innerGitRoot, ".git", "HEAD"), "w", encoding="utf-8") as fh:
                fh.write(innerSha + "\n")
            with mock.patch("subprocess.check_output", side_effect=AssertionError("should not spawn subprocess")):
                self.assertEqual(repository.getVcsRevision(innerGitRoot), innerSha)

    def test_github_dotted_repo_names(self) -> None:
        for url, expectedName in (
            ("git@github.com:w3c/w3c.github.io.git", "w3c/w3c.github.io"),
            ("git@github.com:w3c/w3c.github.io", "w3c/w3c.github.io"),
            ("https://github.com/w3c/w3c.github.io", "w3c/w3c.github.io"),
            ("https://github.com/w3c/w3c.github.io/", "w3c/w3c.github.io"),
            ("https://github.com/w3c/spec.bs.git", "w3c/spec.bs"),
            ("https://github.com/w3c/spec.bs", "w3c/spec.bs"),
        ):
            repo = repository.parseGithubRepositoryUrl(url)
            self.assertIsNotNone(repo, msg=url)
            assert repo is not None
            self.assertEqual(repo.name, expectedName)

        self.assertIsNone(repository.parseGithubRepositoryUrl("https://github.com/w3c/."))
        self.assertIsNone(repository.parseGithubRepositoryUrl("https://github.com/w3c/.."))

        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        parsedShorthand = metadata.parsers.parseRepository("Repository", "w3c/w3c.github.io", None, reporter=rep)
        self.assertIsInstance(parsedShorthand, repository.GithubRepository)
        assert isinstance(parsedShorthand, repository.GithubRepository)
        self.assertEqual(parsedShorthand.name, "w3c/w3c.github.io")

    def test_repository_formatIssueUrl_and_abc(self) -> None:
        ghRepo = repository.GithubRepository("com", "w3c", "w3c.github.io")
        self.assertEqual(ghRepo.formatIssueUrl(), "https://github.com/w3c/w3c.github.io/issues/")
        self.assertEqual(ghRepo.formatIssueUrl("42"), "https://github.com/w3c/w3c.github.io/issues/42")

        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        parsedUnknown = metadata.parsers.parseRepository(
            "Repository",
            "https://code.example.com/spec",
            None,
            reporter=rep,
        )
        self.assertIsInstance(parsedUnknown, repository.UnknownRepository)
        assert isinstance(parsedUnknown, repository.UnknownRepository)
        self.assertEqual(parsedUnknown.formatIssueUrl(), "https://code.example.com/spec")
        self.assertEqual(parsedUnknown.formatIssueUrl("42"), "https://code.example.com/spec")

        with self.assertRaises(TypeError):
            # pylint: disable=abstract-class-instantiated
            repository.Repository(url="https://code.example.com/spec")  # type: ignore[abstract]


class TestFatalBuildError(unittest.TestCase):
    def test_early_and_late_die_raise_fatal_build_error(self) -> None:
        bufEarly = io.StringIO()
        with m.newMessageState(fh=bufEarly, printMode="plain", dieOn="fatal", dieWhen="early"):
            with self.assertRaises(m.FatalBuildError) as ctx:
                m.die("boom")
            self.assertEqual(ctx.exception.exitCode, 2)
        self.assertIn("FATAL ERROR: boom", bufEarly.getvalue())
        self.assertIn("Did not generate", bufEarly.getvalue())

        bufLate = io.StringIO()
        with m.newMessageState(fh=bufLate, printMode="plain", dieOn="warning", dieWhen="late"):
            m.warn("heads up")
            with self.assertRaises(m.FatalBuildError) as ctx2:
                m.retroactivelyCheckErrorLevel(timing="late")
            self.assertEqual(ctx2.exception.exitCode, 2)
        self.assertIn("WARNING: heads up", bufLate.getvalue())
        self.assertIn("Did not generate", bufLate.getvalue())

    def test_metadata_addData_does_not_swallow_fatal_build_error(self) -> None:
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="fatal", dieWhen="early"):
            md = metadata.MetadataLayer()
            with self.assertRaises(m.FatalBuildError):
                md.addData("Date", "not-a-valid-date")
        self.assertNotIn("Error while parsing", buf.getvalue())

    def test_cli_main_translates_fatal_build_error_to_exit_code_2(self) -> None:
        from bikeshed import cli  # noqa: PLC0415

        buf = io.StringIO()
        with (
            m.newMessageState(fh=buf, printMode="plain"),
            mock.patch.object(
                sys,
                "argv",
                ["bikeshed", "--no-update", "--die-on=fatal", "--die-when=early", "--print=plain", "spec"],
            ),
            mock.patch.object(cli, "handleSpec", side_effect=lambda *_a: m.die("cli boom")),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("cli boom", buf.getvalue())

    def test_context_scoped_message_state_isolation(self) -> None:
        outerBuf = io.StringIO()
        innerBuf = io.StringIO()
        ctx = contextvars.copy_context()

        def emitInCopiedContext() -> None:
            with m.newMessageState(fh=innerBuf, printMode="plain", dieOn="nothing"):
                m.warn("from copy")

        with m.newMessageState(fh=outerBuf, printMode="plain", dieOn="nothing"):
            ctx.run(emitInCopiedContext)
            m.warn("from outer")
            self.assertEqual(m.getState().categoryCounts["warning"], 1)

        self.assertIn("from outer", outerBuf.getvalue())
        self.assertNotIn("from copy", outerBuf.getvalue())
        self.assertIn("from copy", innerBuf.getvalue())
        self.assertNotIn("from outer", innerBuf.getvalue())

    def test_newMessageState_kwargs_only_and_optional_fh(self) -> None:
        outerBuf = io.StringIO()
        with m.newMessageState(fh=outerBuf, printMode="plain", dieOn="fatal", printOn="everything"):
            outerState = m.getState()
            # Omitting fh inherits the active stream without closing it, and overrides only given fields.
            with m.newMessageState(dieOn="nothing", printOn="warning") as prev:
                self.assertIs(prev, outerState)
                self.assertIs(m.getState().fh, outerBuf)
                self.assertEqual(m.getState().dieOn, "nothing")
                self.assertEqual(m.getState().printMode, "plain")
                m.lint("hidden lint")
                m.warn("visible warning")
                self.assertEqual(m.getState().categoryCounts["warning"], 1)
            self.assertIs(m.getState(), outerState)
            self.assertFalse(outerBuf.closed)
            self.assertEqual(outerState.categoryCounts["warning"], 0)

            # Explicitly passing categoryCounts/warnedUnicode overrides the default reset.
            with m.newMessageState(dieOn="nothing", categoryCounts=outerState.categoryCounts, warnedUnicode=True):
                self.assertTrue(m.getState().warnedUnicode)
                m.warn("shared warning")
            self.assertEqual(outerState.categoryCounts["warning"], 1)
            self.assertFalse(outerState.warnedUnicode)

            # Passing a file path still opens it for the block and closes it on exit.
            with tempfile.TemporaryDirectory() as tmpdir:
                logPath = os.path.join(tmpdir, "out.txt")
                with m.newMessageState(fh=logPath, dieOn="nothing"):
                    openedFh = m.getState().fh
                    m.warn("in file")
                self.assertTrue(openedFh.closed)
                self.assertIs(m.getState(), outerState)
                with open(logPath, encoding="utf-8") as fh:
                    self.assertIn("in file", fh.read())

        self.assertFalse(outerBuf.closed)
        self.assertIn("visible warning", outerBuf.getvalue())
        self.assertNotIn("hidden lint", outerBuf.getvalue())
        self.assertNotIn("in file", outerBuf.getvalue())

        # Positional arguments are rejected.
        with self.assertRaises(TypeError):
            t.cast("t.Any", m.newMessageState)(io.StringIO())  # pylint: disable=too-many-function-args

    def test_spec_context_isolates_dieOn_and_propagates_closed(self) -> None:
        from bikeshed import InputSource  # noqa: PLC0415
        from bikeshed.Spec import Spec  # noqa: PLC0415

        bsText = """<pre class=metadata>
Title: Isolation Check
Group: test
Shortname: iso
Level: 1
Status: LS
ED: https://example.com/iso
Abstract: Test.
Editor: Example
Die On: nothing
</pre>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="json", dieOn="fatal", dieWhen="late"):
            m.printOpener()
            with Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            ) as doc:
                doc.preprocess()
                self.assertEqual(m.getState().dieOn, "nothing")
                m.success("done")
            self.assertEqual(m.getState().dieOn, "fatal")
            self.assertTrue(m.getState().closed)
            m.printCloser()
        parsed = json.loads(buf.getvalue())
        self.assertEqual([entry["messageType"] for entry in parsed], ["success"])

    def test_parser_leaves_emit_to_explicit_reporter(self) -> None:
        ambientBuf = io.StringIO()
        explicitBuf = io.StringIO()
        explicit = m.MessagesState(fh=explicitBuf, printMode="plain", dieOn="nothing", printOn="everything")
        with m.newMessageState(fh=ambientBuf, printMode="plain", dieOn="nothing", printOn="everything"):
            parserHtml.parseStartTag(Stream("<div", DEFAULT_PARSE_CONFIG), 0, reporter=explicit)
            parserCss.parseCSSProduction(Stream("<<unclosed", DEFAULT_PARSE_CONFIG), 0, reporter=explicit)
            metadata.parsers.parseBoolean("Dark Mode", "nope", lineNum=1, reporter=explicit)
            doctypes.utils.reconcileOrgs("W3C", "WHATWG", None, reporter=explicit)
            self.assertEqual(m.getState().categoryCounts["fatal"], 0)
        self.assertEqual(ambientBuf.getvalue(), "")
        self.assertEqual(explicit.categoryCounts["fatal"], 4)

    def test_speculative_markdown_link_does_not_duplicate_errors(self) -> None:
        cfg = h.ParseConfig(markdownInline=True)
        abortedBuf = io.StringIO()
        with m.newMessageState(fh=abortedBuf, printMode="plain", dieOn="nothing"):
            h.parseText("[note &bad text]", cfg, context=None)
        self.assertEqual(abortedBuf.getvalue().count("&bad"), 1)

        committedBuf = io.StringIO()
        with m.newMessageState(fh=committedBuf, printMode="plain", dieOn="nothing"):
            h.parseText("[link &bad text](https://example.com)", cfg, context=None)
        self.assertEqual(committedBuf.getvalue().count("&bad"), 1)


class TestPlatformPathsAndReadonly(unittest.TestCase):
    def test_platform_data_and_cache_defaults(self) -> None:
        ver = f"v{config.DATA_FORMAT_VERSION}"
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(os, "path", posixpath),
            mock.patch.object(posixpath, "expanduser", return_value="/home/alice"),
        ):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    config.dataPath("manifest.kdl"),
                    f"/home/alice/.local/share/bikeshed/spec-data/{ver}/manifest.kdl",
                )
                self.assertEqual(
                    config.cachePath("github-issues.json"),
                    "/home/alice/.cache/bikeshed/github-issues.json",
                )
                self.assertEqual(config.configPath("biblio.json"), "/home/alice/.config/bikeshed/biblio.json")
            with mock.patch.dict(
                os.environ,
                {"XDG_DATA_HOME": "/srv/data", "XDG_CACHE_HOME": "/srv/cache", "XDG_CONFIG_HOME": "/srv/config"},
                clear=True,
            ):
                self.assertEqual(config.dataPath(), f"/srv/data/bikeshed/spec-data/{ver}")
                self.assertEqual(config.cachePath(), "/srv/cache/bikeshed")
                self.assertEqual(config.configPath(), "/srv/config/bikeshed")
            # Relative XDG paths must be ignored per the XDG Base Directory Specification.
            with mock.patch.dict(
                os.environ,
                {"XDG_DATA_HOME": "rel/data", "XDG_CACHE_HOME": "rel/cache", "XDG_CONFIG_HOME": "rel/config"},
                clear=True,
            ):
                self.assertEqual(config.dataPath(), f"/home/alice/.local/share/bikeshed/spec-data/{ver}")
                self.assertEqual(config.cachePath(), "/home/alice/.cache/bikeshed")
                self.assertEqual(config.configPath(), "/home/alice/.config/bikeshed")

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(os, "path", posixpath),
            mock.patch.object(posixpath, "expanduser", return_value="/Users/alice"),
            mock.patch.dict(
                os.environ,
                {"XDG_DATA_HOME": "/ignored", "XDG_CACHE_HOME": "/ignored", "XDG_CONFIG_HOME": "/ignored"},
                clear=True,
            ),
        ):
            self.assertEqual(config.dataPath(), f"/Users/alice/Library/Application Support/bikeshed/spec-data/{ver}")
            self.assertEqual(config.cachePath(), "/Users/alice/Library/Caches/bikeshed")
            self.assertEqual(config.configPath(), "/Users/alice/Library/Application Support/bikeshed")

        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(os, "path", ntpath),
            mock.patch.object(ntpath, "expanduser", return_value=r"C:\Users\alice"),
        ):
            with mock.patch.dict(
                os.environ,
                {"LOCALAPPDATA": r"D:\LocalAppData", "APPDATA": r"D:\RoamingAppData"},
                clear=True,
            ):
                self.assertEqual(config.dataPath(), rf"D:\LocalAppData\bikeshed\spec-data\{ver}")
                self.assertEqual(config.cachePath(), r"D:\LocalAppData\bikeshed\Cache")
                self.assertEqual(config.configPath(), r"D:\RoamingAppData\bikeshed")
            with mock.patch.dict(
                os.environ,
                {"LOCALAPPDATA": r"\drive-relative", "APPDATA": r"\drive-relative"},
                clear=True,
            ):
                self.assertEqual(config.dataPath(), rf"C:\Users\alice\AppData\Local\bikeshed\spec-data\{ver}")
                self.assertEqual(config.cachePath(), r"C:\Users\alice\AppData\Local\bikeshed\Cache")
                self.assertEqual(config.configPath(), r"C:\Users\alice\AppData\Roaming\bikeshed")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(config.dataPath(), rf"C:\Users\alice\AppData\Local\bikeshed\spec-data\{ver}")
                self.assertEqual(config.cachePath(), r"C:\Users\alice\AppData\Local\bikeshed\Cache")
                self.assertEqual(config.configPath(), r"C:\Users\alice\AppData\Roaming\bikeshed")

    def test_env_overrides_and_requester_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            customData = os.path.join(tmpdir, "my-data")
            customCache = os.path.join(tmpdir, "my-cache")
            with mock.patch.dict(
                os.environ,
                {"BIKESHED_DATA_DIR": customData, "BIKESHED_CACHE_DIR": customCache},
                clear=False,
            ):
                self.assertEqual(config.dataPath("anchors.data"), os.path.join(customData, "anchors.data"))
                self.assertEqual(
                    config.cachePath("github-issues.json"),
                    os.path.join(customCache, "github-issues.json"),
                )
                self.assertEqual(
                    retrieve.DataFileRequester(fileType="latest").path("manifest.kdl"),
                    os.path.join(customData, "manifest.kdl"),
                )
                self.assertEqual(
                    retrieve.DataFileRequester(fileType="readonly").path("manifest.kdl"),
                    config.readonlyDataPath("manifest.kdl"),
                )

    def test_boilerplate_retrieval_falls_back_to_readonly_when_data_dir_empty(self) -> None:
        from bikeshed import InputSource, Spec  # noqa: PLC0415

        bsText = """<pre class=metadata>
Title: Fallback Check
Group: test
Shortname: fallback-check
Level: 1
Status: LS
ED: https://example.com/fallback-check
Abstract: Testing readonly boilerplate fallback.
Editor: Example Editor
Date: 1970-01-01
</pre>
A [=string=] per [[!INFRA]].
"""
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.dict(
                os.environ,
                {
                    "BIKESHED_DATA_DIR": os.path.join(tmpdir, "nonexistent-data"),
                    "BIKESHED_CACHE_DIR": os.path.join(tmpdir, "nonexistent-cache"),
                },
                clear=False,
            ),
            m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
            Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                fileRequester=retrieve.defaultRequester,
            ) as doc,
        ):
            doc.preprocess()
            self.assertIn("Fallback Check", doc.serialize() or "")

    def test_copyanything_restores_write_permissions_from_readonly_source(self) -> None:
        from bikeshed.update.main import copyanything  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            srcDir = os.path.join(tmpdir, "src")
            nestedDir = os.path.join(srcDir, "sub")
            os.makedirs(nestedDir)
            srcFile = os.path.join(nestedDir, "data.txt")
            with open(srcFile, "w", encoding="utf-8") as fh:
                fh.write("hello")
            os.chmod(srcFile, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            if sys.platform != "win32":
                os.chmod(nestedDir, stat.S_IRUSR | stat.S_IXUSR)
                os.chmod(srcDir, stat.S_IRUSR | stat.S_IXUSR)
            dstDir = os.path.join(tmpdir, "dst")
            try:
                copyanything(srcDir, dstDir)
                copiedFile = os.path.join(dstDir, "sub", "data.txt")
                self.assertTrue(os.access(dstDir, os.W_OK))
                self.assertTrue(os.access(os.path.join(dstDir, "sub"), os.W_OK))
                self.assertTrue(os.access(copiedFile, os.W_OK))
                # Overwriting a previously read-only destination also succeeds.
                os.chmod(copiedFile, stat.S_IRUSR)
                if sys.platform != "win32":
                    os.chmod(os.path.join(dstDir, "sub"), stat.S_IRUSR | stat.S_IXUSR)
                copyanything(srcDir, dstDir)
                self.assertTrue(os.access(copiedFile, os.W_OK))
            finally:
                if sys.platform != "win32":
                    os.chmod(srcDir, stat.S_IRWXU)
                    os.chmod(nestedDir, stat.S_IRWXU)
                os.chmod(srcFile, stat.S_IRUSR | stat.S_IWUSR)

    def test_github_issues_cache_uses_cache_dir(self) -> None:
        import requests  # noqa: PLC0415

        from bikeshed import InputSource, Spec, admonitions  # noqa: PLC0415

        fakeResponse = mock.Mock()
        fakeResponse.status_code = 200
        fakeResponse.headers = {"ETag": '"etag-1"'}
        fakeResponse.json.return_value = {"number": 42, "title": "Cached Title", "body_html": "<p>Body</p>"}

        bsText = """<pre class=metadata>
Title: Issue Cache Check
Group: test
Shortname: issue-cache
Level: 1
Status: LS
ED: https://example.com/issue-cache
Abstract: Test.
Editor: Example Editor
Repository: example/repo
Inline GitHub Issues: title
</pre>
<p class=issue data-remote-issue-id='example/repo#42'>Issue</p>
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            cacheDir = os.path.join(tmpdir, "cache-root")
            with (
                mock.patch.dict(
                    os.environ,
                    {"BIKESHED_DATA_DIR": os.path.join(tmpdir, "empty-data"), "BIKESHED_CACHE_DIR": cacheDir},
                    clear=False,
                ),
                mock.patch.object(requests, "get", return_value=fakeResponse),
                m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
                Spec(
                    inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
                    fileRequester=retrieve.defaultRequester,
                ) as doc,
            ):
                doc.assembleDocument()
                admonitions.processIssuesAndExamples(doc)
                admonitions.inlineRemoteIssues(doc)
            cacheFile = os.path.join(cacheDir, "github-issues.json")
            self.assertTrue(os.path.isfile(cacheFile))
            with open(cacheFile, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["example/repo/42"]["title"], "Cached Title")

    def test_manifest_sunset_and_channel_incompatibility_skip_manual_fallback(self) -> None:
        from bikeshed.update import main as updateMain  # noqa: PLC0415
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateBoilerplates, updateCrossRefs, updateManifest  # noqa: PLC0415
        from bikeshed.update.mode import UpdateMode  # noqa: PLC0415

        ver = manifestMod.CURRENT_VERSION
        self.assertEqual(
            updateManifest.ghPrefix,
            f"https://github.com/speced/bikeshed-data/releases/download/data-v{ver}/",
        )
        with self.assertRaises(manifestMod.UnsupportedManifestVersionError):
            manifestMod.Manifest.fromString(f"manifest version={ver + 1} {{\n}}\n")

        sunsetManifest = manifestMod.Manifest(version=ver, sunset="Upgrade to next major.")
        reparsed = manifestMod.Manifest.fromString(str(sunsetManifest))
        self.assertIsNotNone(reparsed)
        assert reparsed is not None
        self.assertEqual(reparsed.sunset, "Upgrade to next major.")

        stubParsed = manifestMod.Manifest.fromString(f'manifest version={ver} sunset="Retired." {{\n}}\n')
        self.assertIsNotNone(stubParsed)
        assert stubParsed is not None
        self.assertEqual(stubParsed.sunset, "Retired.")

        cases = [
            (404, "Not Found", "HTTP 404"),
            (410, "Gone", "HTTP 410"),
            (200, f'manifest version={ver} sunset="Please upgrade." {{\n}}\n', "Please upgrade."),
            (200, f"manifest version={ver + 1} {{\n}}\n", f"Manifest version {ver + 1}"),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for statusCode, body, expectedMsg in cases:
                fakeResp = mock.Mock(status_code=statusCode, text=body)
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    mock.patch.object(updateManifest.requests, "get", return_value=fakeResp),
                    mock.patch.object(
                        updateCrossRefs,
                        "update",
                        side_effect=AssertionError("must not fall back to manual update"),
                    ),
                ):
                    self.assertIsNone(updateMain.update(path=tmpdir, updateMode=UpdateMode.BOTH))
                self.assertIn(expectedMsg, buf.getvalue())
                self.assertNotIn("Falling back to a manual update", buf.getvalue())

            bpVer = updateBoilerplates.BOILERPLATE_VERSION
            bpCases = [
                (410, "Gone", "HTTP 410"),
                (200, f'manifest version={bpVer} sunset="Use v2." {{\n}}\n', "Use v2."),
                (200, f"manifest version={bpVer + 1} {{\n}}\n", f"Manifest version {bpVer + 1}"),
            ]
            for statusCode, body, expectedMsg in bpCases:
                fakeResp = mock.Mock(status_code=statusCode, text=body)
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    mock.patch.object(updateBoilerplates.requests, "get", return_value=fakeResp),
                ):
                    self.assertIsNone(updateBoilerplates.update(tmpdir))
                self.assertIn(expectedMsg, buf.getvalue())
                self.assertNotIn("Error parsing the boilerplate manifest", buf.getvalue())

            # Matching timestamp does not skip updating when local manifest version differs.
            sameDt = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
            oldLocal = manifestMod.Manifest(dt=sameDt, version=ver - 1, entries={"specs.json": "abc"})
            newRemote = manifestMod.Manifest(dt=sameDt, version=ver, entries={"specs.json": "def"})
            oldLocal.save(tmpdir)
            with open(os.path.join(tmpdir, "specs.json"), "w", encoding="utf-8") as fh:
                fh.write("{}")
            fakeResp = mock.Mock(status_code=200, text=str(newRemote))
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(updateManifest.requests, "get", return_value=fakeResp),
            ):
                updateManifest.updateByManifest(tmpdir, dryRun=True, updateMode=UpdateMode.MANIFEST)
            self.assertNotIn("already up-to-date", buf.getvalue())

    def test_manifest_release_archive_update_and_validation(self) -> None:
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateManifest  # noqa: PLC0415
        from bikeshed.update.mode import UpdateMode  # noqa: PLC0415

        def makeTarBytes(
            files: dict[str, bytes],
            *,
            extraMembers: t.Sequence[tarfile.TarInfo] = (),
        ) -> bytes:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for name, data in files.items():
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                for extra in extraMembers:
                    tar.addfile(extra)
            return buf.getvalue()

        def makeFakeGet(manifestText: str, archiveBytes: bytes, calls: list[str]) -> t.Callable[..., mock.Mock]:
            def fakeGet(url: str, **_kwargs: t.Any) -> mock.Mock:
                calls.append(url)
                resp = mock.Mock(status_code=200)
                if url == updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME:
                    resp.text = manifestText
                    return resp
                self.assertEqual(url, updateManifest.ghPrefix + updateManifest.ARCHIVE_FILENAME)
                resp.iter_content.return_value = [archiveBytes]
                resp.__enter__ = mock.Mock(return_value=resp)
                resp.__exit__ = mock.Mock(return_value=False)
                return resp

            return fakeGet

        with tempfile.TemporaryDirectory() as tmpdir:
            remoteDir = os.path.join(tmpdir, "remote")
            localDir = os.path.join(tmpdir, "local")
            os.makedirs(os.path.join(remoteDir, "biblio"))
            os.makedirs(localDir)

            remoteFiles = {
                "specs.json": b'{"new": true}\n',
                "languages.json": b'{"en": {}}\n',
                "biblio/biblio-a.data": b"entry\n",
            }
            for rel, data in remoteFiles.items():
                with open(os.path.join(remoteDir, *rel.split("/")), "wb") as fh:
                    fh.write(data)
            remoteManifest = manifestMod.Manifest.fromPath(
                remoteDir,
                allowedFiles=updateManifest.KNOWN_FILES,
                allowedFolders=updateManifest.KNOWN_FOLDERS,
            )
            remoteManifest.dt = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
            manifestText = str(remoteManifest)

            # Seed one obsolete file and one already-matching file locally.
            obsoletePath = os.path.join(localDir, "wpt-tests.txt")
            with open(obsoletePath, "wb") as fh:
                fh.write(b"old\n")
            with open(os.path.join(localDir, "languages.json"), "wb") as fh:
                fh.write(remoteFiles["languages.json"])

            symlinkInfo = tarfile.TarInfo(name="biblio/link.data")
            symlinkInfo.type = tarfile.SYMTYPE
            symlinkInfo.linkname = "/etc/passwd"
            badArchives = [
                makeTarBytes({**remoteFiles, "../evil.txt": b"nope"}),
                makeTarBytes({**remoteFiles, "unexpected.txt": b"nope"}),
                makeTarBytes(remoteFiles, extraMembers=[symlinkInfo]),
                makeTarBytes({"specs.json": remoteFiles["specs.json"]}),
            ]
            for badBytes in badArchives:
                calls: list[str] = []
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    mock.patch.object(
                        updateManifest.requests,
                        "get",
                        side_effect=makeFakeGet(manifestText, badBytes, calls),
                    ),
                ):
                    result = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
                self.assertIsNone(result)
                self.assertTrue(os.path.isfile(obsoletePath))
                self.assertFalse(os.path.exists(os.path.join(tmpdir, "evil.txt")))

            # Valid archive (including embedded manifest.kdl) updates files, removes obsolete file, and saves manifest.
            goodBytes = makeTarBytes({**remoteFiles, manifestMod.MANIFEST_FILENAME: manifestText.encode("utf-8")})
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                result = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(result)
            self.assertEqual(len(calls), 2)
            self.assertFalse(os.path.exists(obsoletePath))
            with open(os.path.join(localDir, "specs.json"), "rb") as fh:
                self.assertEqual(fh.read(), remoteFiles["specs.json"])
            with open(os.path.join(localDir, "biblio", "biblio-a.data"), "rb") as fh:
                self.assertEqual(fh.read(), remoteFiles["biblio/biblio-a.data"])
            self.assertTrue(os.path.isfile(os.path.join(localDir, manifestMod.MANIFEST_FILENAME)))

            # Newer manifest timestamp with identical file hashes skips downloading the tarball.
            remoteManifest.dt = datetime(2026, 12, 10, 12, 15, tzinfo=timezone.utc)
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(str(remoteManifest), goodBytes, calls),
                ),
            ):
                result = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(result)
            self.assertEqual(calls, [updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME])

    def test_readonly_manifest_matches_actual_datafiles(self) -> None:
        # Regression guard for issue #1825: bundled readonly/manifest.kdl must stay in sync
        # with the actual files committed under bikeshed/spec-data/readonly/.
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateManifest  # noqa: PLC0415

        readonlyDir = config.readonlyDataPath()
        manifestPath = os.path.join(readonlyDir, manifestMod.MANIFEST_FILENAME)
        with open(manifestPath, encoding="utf-8") as fh:
            saved = manifestMod.Manifest.fromString(fh.read())
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertFalse(saved.hasError())
        self.assertEqual(saved.version, manifestMod.CURRENT_VERSION)

        actualDirs = {entry for entry in os.listdir(readonlyDir) if os.path.isdir(os.path.join(readonlyDir, entry))}
        unknownDirs = sorted(actualDirs - set(updateManifest.KNOWN_FOLDERS))
        self.assertEqual(unknownDirs, [], f"Unexpected folders in readonly/: {unknownDirs}")

        fresh = manifestMod.Manifest.fromPath(
            readonlyDir,
            allowedFiles=updateManifest.KNOWN_FILES,
            allowedFolders=updateManifest.KNOWN_FOLDERS,
        )
        missingOnDisk = sorted(set(saved.entries) - set(fresh.entries))
        extraOnDisk = sorted(set(fresh.entries) - set(saved.entries))
        hashMismatches = sorted(
            rel for rel in set(saved.entries) & set(fresh.entries) if saved.entries[rel] != fresh.entries[rel]
        )
        self.assertEqual(
            (missingOnDisk, extraOnDisk, hashMismatches),
            ([], [], []),
            "readonly/manifest.kdl disagrees with readonly/ files: "
            + f"missing={missingOnDisk[:10]} ({len(missingOnDisk)}), "
            + f"extra={extraOnDisk[:10]} ({len(extraOnDisk)}), "
            + f"mismatched={hashMismatches[:10]} ({len(hashMismatches)})",
        )

    def test_manifest_update_repairs_mismatched_local_files_and_verifies_archive_hashes(self) -> None:
        # Regression test for issue #1825: missing, corrupted, or extraneous local files must be
        # repaired even when the saved manifest timestamp is equal to or newer than remote, and
        # remote archive entries must match their declared manifest hashes.
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateManifest  # noqa: PLC0415
        from bikeshed.update.mode import UpdateMode  # noqa: PLC0415

        def makeTarBytes(files: dict[str, bytes]) -> bytes:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for name, data in files.items():
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            return buf.getvalue()

        def makeFakeGet(manifestText: str, archiveBytes: bytes, calls: list[str]) -> t.Callable[..., mock.Mock]:
            def fakeGet(url: str, **_kwargs: t.Any) -> mock.Mock:
                calls.append(url)
                resp = mock.Mock(status_code=200)
                if url == updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME:
                    resp.text = manifestText
                    return resp
                self.assertEqual(url, updateManifest.ghPrefix + updateManifest.ARCHIVE_FILENAME)
                resp.iter_content.return_value = [archiveBytes]
                resp.__enter__ = mock.Mock(return_value=resp)
                resp.__exit__ = mock.Mock(return_value=False)
                return resp

            return fakeGet

        with tempfile.TemporaryDirectory() as tmpdir:
            remoteDir = os.path.join(tmpdir, "remote")
            localDir = os.path.join(tmpdir, "local")
            os.makedirs(os.path.join(remoteDir, "mdn"))
            os.makedirs(os.path.join(localDir, "mdn"))

            remoteFiles = {
                "specs.json": b'{"ok": true}\n',
                "mdn/css.json": b'{"prop": "val"}\n',
            }
            for rel, data in remoteFiles.items():
                for base in (remoteDir, localDir):
                    with open(os.path.join(base, *rel.split("/")), "wb") as fh:
                        fh.write(data)

            remoteDt = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
            remoteManifest = manifestMod.Manifest.fromPath(
                remoteDir,
                allowedFiles=updateManifest.KNOWN_FILES,
                allowedFolders=updateManifest.KNOWN_FOLDERS,
            )
            remoteManifest.dt = remoteDt
            remoteManifest.save(localDir)
            manifestText = str(remoteManifest)
            goodBytes = makeTarBytes(remoteFiles)

            # 1. Intact up-to-date local data skips downloading the archive.
            calls: list[str] = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(res)
            self.assertEqual(calls, [updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME])
            self.assertIn("already up-to-date", buf.getvalue())

            # 2. Missing local file with identical timestamp triggers re-sync and restores the file.
            os.remove(os.path.join(localDir, "mdn", "css.json"))
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(res)
            self.assertEqual(len(calls), 2)
            self.assertIn("Local datafiles don't match the local manifest", buf.getvalue())
            with open(os.path.join(localDir, "mdn", "css.json"), "rb") as fh:
                self.assertEqual(fh.read(), remoteFiles["mdn/css.json"])

            # 3. Extraneous local file with identical timestamp is pruned without downloading the archive.
            extraPath = os.path.join(localDir, "wpt-tests.txt")
            with open(extraPath, "wb") as fh:
                fh.write(b"stale\n")
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(res)
            self.assertEqual(calls, [updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME])
            self.assertFalse(os.path.exists(extraPath))

            # 4. Intact fresher local data still skips updating.
            fresherManifest = manifestMod.Manifest.fromPath(
                localDir,
                allowedFiles=updateManifest.KNOWN_FILES,
                allowedFolders=updateManifest.KNOWN_FOLDERS,
            )
            fresherManifest.dt = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
            fresherManifest.save(localDir)
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(res)
            self.assertEqual(calls, [updateManifest.ghPrefix + manifestMod.MANIFEST_FILENAME])
            self.assertIn("Local data is fresher", buf.getvalue())

            # 5. Corrupted local file even with a fresher manifest timestamp triggers repair.
            with open(os.path.join(localDir, "specs.json"), "wb") as fh:
                fh.write(b"CORRUPTED\n")
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, goodBytes, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNotNone(res)
            self.assertEqual(len(calls), 2)
            with open(os.path.join(localDir, "specs.json"), "rb") as fh:
                self.assertEqual(fh.read(), remoteFiles["specs.json"])

            # 6. Corrupted archive entry whose hash disagrees with remote manifest is rejected.
            os.remove(os.path.join(localDir, "mdn", "css.json"))
            badHashArchive = makeTarBytes({**remoteFiles, "mdn/css.json": b'{"tampered": true}\n'})
            calls = []
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                mock.patch.object(
                    updateManifest.requests,
                    "get",
                    side_effect=makeFakeGet(manifestText, badHashArchive, calls),
                ),
            ):
                res = updateManifest.updateByManifest(localDir, updateMode=UpdateMode.MANIFEST)
            self.assertIsNone(res)
            self.assertIn("Hash mismatch", buf.getvalue())
            self.assertFalse(os.path.exists(os.path.join(localDir, "mdn", "css.json")))

    def test_update_readonly_data_files_prunes_stale_and_regenerates_manifest(self) -> None:
        from bikeshed.update import main as updateMain  # noqa: PLC0415
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateManifest  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            liveDir = os.path.join(tmpdir, "live")
            roDir = os.path.join(tmpdir, "readonly")
            os.makedirs(os.path.join(liveDir, "mdn"))
            os.makedirs(os.path.join(roDir, "caniuse"))

            with open(os.path.join(liveDir, "specs.json"), "w", encoding="utf-8") as fh:
                fh.write('{"café": true}\n')
            with open(os.path.join(liveDir, "mdn", "a.json"), "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            # Intentionally write a stale hash in live manifest to verify readonly regenerates hashes from disk.
            liveDt = datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc)
            manifestMod.Manifest(dt=liveDt, entries={"specs.json": "stalehash"}).save(liveDir)

            # Seed stale file and folder in readonly that no longer exist in live.
            with open(os.path.join(roDir, "wpt-tests.txt"), "w", encoding="utf-8") as fh:
                fh.write("stale\n")
            with open(os.path.join(roDir, "caniuse", "old.json"), "w", encoding="utf-8") as fh:
                fh.write("{}\n")

            with (
                mock.patch.object(updateMain, "livePath", side_effect=lambda *segs: os.path.join(liveDir, *segs)),
                mock.patch.object(updateMain, "readonlyPath", side_effect=lambda *segs: os.path.join(roDir, *segs)),
            ):
                updateMain.updateReadonlyDataFiles()

            self.assertFalse(os.path.exists(os.path.join(roDir, "wpt-tests.txt")))
            self.assertFalse(os.path.exists(os.path.join(roDir, "caniuse")))
            with open(os.path.join(roDir, manifestMod.MANIFEST_FILENAME), encoding="utf-8") as fh:
                saved = manifestMod.Manifest.fromString(fh.read())
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved.dt, liveDt)
            fresh = manifestMod.Manifest.fromPath(
                roDir,
                allowedFiles=updateManifest.KNOWN_FILES,
                allowedFolders=updateManifest.KNOWN_FOLDERS,
            )
            self.assertEqual(saved.entries, fresh.entries)

    def test_user_config_directory_loading_precedence_and_opt_out(self) -> None:
        from bikeshed import Spec  # noqa: PLC0415
        from bikeshed.cli.parser import createParser  # noqa: PLC0415
        from bikeshed.Spec import BuildOptions  # noqa: PLC0415

        cliOpts = createParser().parse_args(["--no-config", "spec"])
        self.assertFalse(BuildOptions.fromCliOptions(cliOpts).useConfig)
        defaultCliOpts = createParser().parse_args(["spec"])
        self.assertTrue(BuildOptions.fromCliOptions(defaultCliOpts).useConfig)

        with tempfile.TemporaryDirectory() as tmpdir:
            cfgDir = os.path.join(tmpdir, "config")
            specDir = os.path.join(tmpdir, "spec")
            bpDir = os.path.join(cfgDir, "boilerplate", "org-mycorp", "docs")
            gramDir = os.path.join(cfgDir, "grammars")
            os.makedirs(bpDir)
            os.makedirs(gramDir)
            os.makedirs(specDir)

            with open(os.path.join(cfgDir, "boilerplate", "doctypes.kdl"), "w", encoding="utf-8") as fh:
                fh.write('org "MYCORP" {\n    group "DOCS"\n    status "DRAFT" "MyCorp Draft"\n}\n')
            with open(os.path.join(bpDir, "copyright.include"), "w", encoding="utf-8") as fh:
                fh.write("<p class=copyright>Custom MyCorp Copyright</p>\n")
            with open(os.path.join(cfgDir, "biblio.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "CFG-ONLY": {"title": "Config Only Ref", "href": "https://example.test/cfg"},
                        "SHARED-REF": {"title": "From Config", "href": "https://example.test/shared-cfg"},
                    },
                    fh,
                )
            with open(os.path.join(specDir, "biblio.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {"SHARED-REF": {"title": "From Spec Dir", "href": "https://example.test/shared-spec"}},
                    fh,
                )
            with open(os.path.join(cfgDir, "anchors.bsdata"), "w", encoding="utf-8") as fh:
                fh.write(
                    """spec: cfg-spec-1; urlPrefix: https://example.test/cfg-spec/; type: dfn
\ttext: cfg widget; url: #cfg-widget
\ttext: shared widget; url: #shared-widget-1
spec: cfg-spec-2; urlPrefix: https://example.test/cfg-spec-2/; type: dfn
\ttext: shared widget; url: #shared-widget-2
""",
                )
            with open(os.path.join(cfgDir, "link-defaults.infotree"), "w", encoding="utf-8") as fh:
                fh.write("info: link-defaults\n\ttype: dfn; spec: cfg-spec-2; text: shared widget\n")
            with open(os.path.join(gramDir, "mycustomlang.json"), "w", encoding="utf-8") as fh:
                json.dump({"scopeName": "source.mycustomlang", "name": "mycustomlang", "patterns": []}, fh)
            with open(os.path.join(gramDir, "python.json"), "w", encoding="utf-8") as fh:
                json.dump({"scopeName": "source.python.custom", "name": "python", "patterns": []}, fh)

            specFile = os.path.join(specDir, "index.bs")
            with open(specFile, "w", encoding="utf-8") as fh:
                fh.write(
                    """<pre class=metadata>
Title: Config Dir Spec
Org: mycorp
Group: docs
Shortname: cfg-dir-spec
Level: 1
Status: DRAFT
ED: https://example.test/cfg-dir-spec
Abstract: Verifies user configuration loading.
Editor: Example Editor
Date: 1970-01-01
</pre>

See [[CFG-ONLY]], [[SHARED-REF]], [=cfg widget=], and [=shared widget=].

<pre highlight=mycustomlang>hello</pre>
""",
                )

            env = {
                "BIKESHED_CONFIG_DIR": cfgDir,
                "BIKESHED_DATA_DIR": os.path.join(tmpdir, "empty-data"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                buf = io.StringIO()
                with (
                    m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"),
                    Spec(inputFilename=specFile) as doc,
                ):
                    self.assertIsNotNone(doc.doctypes.getOrg("W3C"))
                    self.assertIsNotNone(doc.doctypes.getOrg("MYCORP"))
                    self.assertTrue(doc.highlightGrammars.hasGrammar("mycustomlang"))
                    pyGrammar = doc.highlightGrammars.getGrammar("python")
                    assert pyGrammar is not None
                    self.assertEqual(pyGrammar["scopeName"], "source.python.custom")
                    doc.highlightGrammars.addGrammar("python", {"scopeName": "source.python.spec", "patterns": []})
                    specPyGrammar = doc.highlightGrammars.getGrammar("python")
                    assert specPyGrammar is not None
                    self.assertEqual(specPyGrammar["scopeName"], "source.python.spec")
                    doc.preprocess()
                    html = doc.serialize() or ""
                self.assertIn("Custom MyCorp Copyright", html)
                self.assertIn("Config Only Ref", html)
                self.assertIn("From Spec Dir", html)
                self.assertNotIn("From Config", html)
                self.assertIn("https://example.test/cfg-spec/#cfg-widget", html)
                self.assertIn("https://example.test/cfg-spec-2/#shared-widget-2", html)
                self.assertNotIn("isn't a known syntax-highlighting language", buf.getvalue())

                # Both --no-config (useConfig=False) and testing=True ignore BIKESHED_CONFIG_DIR.
                for useConfig, testing in ((False, False), (True, True)):
                    with (
                        m.newMessageState(fh=io.StringIO(), printMode="plain", dieOn="nothing"),
                        Spec(
                            inputFilename=specFile,
                            buildOptions=BuildOptions(useConfig=useConfig),
                            testing=testing,
                        ) as disabledDoc,
                    ):
                        self.assertIsNone(disabledDoc.doctypes.getOrg("MYCORP"))
                        self.assertFalse(disabledDoc.highlightGrammars.hasGrammar("mycustomlang"))
                        defaultPy = disabledDoc.highlightGrammars.getGrammar("python")
                        assert defaultPy is not None
                        self.assertEqual(defaultPy["scopeName"], "source.python")

    def test_bikeshedVersion_pep610_detection(self) -> None:
        import importlib.metadata  # noqa: PLC0415

        from bikeshed.cli.parser import createParser  # noqa: PLC0415
        from bikeshed.config import main as configMain  # noqa: PLC0415

        class FakeDist:
            def __init__(self, version: str, directUrl: str | None) -> None:
                self.version = version
                self._directUrl = directUrl

            def read_text(self, filename: str) -> str | None:
                return self._directUrl if filename == "direct_url.json" else None

        with mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", None)):
            self.assertEqual(config.bikeshedVersion(), "9.0.0")
            parser = createParser()
            self.assertEqual(parser.description, "Bikeshed v9.0.0: Processes spec source files into valid HTML.")

        editableJson = json.dumps({"url": "file:///repo", "dir_info": {"editable": True}})
        with tempfile.TemporaryDirectory() as tmpdir:
            pkgDir = os.path.join(tmpdir, "bikeshed")
            os.makedirs(pkgDir)

            # Without pyproject.toml, editable install falls back to dist.version.
            with (
                mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", editableJson)),
                mock.patch.object(configMain, "scriptPath", return_value=pkgDir),
                mock.patch.object(repository, "getGitHeadRevision", return_value="1234567890abcdef"),
            ):
                self.assertEqual(config.bikeshedVersion(), "9.0.0-dev+1234567")

            # With pyproject.toml present, editable install prefers the live version over stale dist metadata.
            with open(os.path.join(tmpdir, "pyproject.toml"), "w", encoding="utf-8") as fh:
                fh.write('[project]\nname = "bikeshed"\nversion = "9.1.0"\n')
            with (
                mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", editableJson)),
                mock.patch.object(configMain, "scriptPath", return_value=pkgDir),
                mock.patch.object(repository, "getGitHeadRevision", return_value="1234567890abcdef"),
            ):
                self.assertEqual(config.bikeshedVersion(), "9.1.0-dev+1234567")

            with (
                mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", editableJson)),
                mock.patch.object(configMain, "scriptPath", return_value=pkgDir),
                mock.patch.object(repository, "getGitHeadRevision", return_value=None),
            ):
                self.assertEqual(config.bikeshedVersion(), "9.1.0-dev")

        vcsJson = json.dumps({"url": "https://github.com/speced/bikeshed.git", "vcs_info": {"commit_id": "abcdef1234"}})
        with mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", vcsJson)):
            self.assertEqual(config.bikeshedVersion(), "9.0.0+git.abcdef1")

        with mock.patch.object(importlib.metadata, "distribution", return_value=FakeDist("9.0.0", "not-json")):
            self.assertEqual(config.bikeshedVersion(), "9.0.0")

        with mock.patch.object(
            importlib.metadata,
            "distribution",
            side_effect=importlib.metadata.PackageNotFoundError("bikeshed"),
        ):
            self.assertIsNone(config.bikeshedVersion())
            parser = createParser()
            self.assertEqual(parser.description, "Processes spec source files into valid HTML.")


if __name__ == "__main__":
    unittest.main()
