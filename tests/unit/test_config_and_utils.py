from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import subprocess
import sys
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
            "bikeshed/spec-data/readonly/manifest.txt",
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

        parsedShorthand = metadata.parsers.parseRepository("Repository", "w3c/w3c.github.io", None)
        self.assertIsInstance(parsedShorthand, repository.GithubRepository)
        assert isinstance(parsedShorthand, repository.GithubRepository)
        self.assertEqual(parsedShorthand.name, "w3c/w3c.github.io")

    def test_repository_formatIssueUrl_and_abc(self) -> None:
        ghRepo = repository.GithubRepository("com", "w3c", "w3c.github.io")
        self.assertEqual(ghRepo.formatIssueUrl(), "https://github.com/w3c/w3c.github.io/issues/")
        self.assertEqual(ghRepo.formatIssueUrl("42"), "https://github.com/w3c/w3c.github.io/issues/42")

        parsedUnknown = metadata.parsers.parseRepository("Repository", "https://code.example.com/spec", None)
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
                ["bikeshed", "--die-on=fatal", "--die-when=early", "--print=plain", "spec", "--skip-update"],
            ),
            mock.patch.object(cli, "handleSpec", side_effect=lambda *_a: m.die("cli boom")),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("cli boom", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
