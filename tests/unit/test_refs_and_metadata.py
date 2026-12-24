from __future__ import annotations

import datetime
import io
import json
import os
import tarfile
import tempfile
import unittest
from collections import defaultdict

from bikeshed import config, doctypes, h, metadata, retrieve, t
from bikeshed import messages as m
from bikeshed.idl.builders import NewIdlDfn
from bikeshed.metadata import joins, parsers
from bikeshed.refs import Ref, ReferenceManager
from bikeshed.refs import index as refIndex
from bikeshed.refs import source as refSource
from bikeshed.refs import utils as refUtils
from bikeshed.refs.utils import LinkFailure
from bikeshed.stringEnum import StringEnum
from bikeshed.unset import UNSET


class TestRefAndRefUtils(unittest.TestCase):
    def test_ref_normalization_equality_and_json(self) -> None:
        r1 = Ref(
            "foo",
            type=" property ",
            spec=" css-foo-1 ",
            shortname=" css-foo ",
            level=" 1 ",
            status=" current ",
            url=" https://example.com/#foo ",
            for_=[" bar ", " baz"],
        )
        r2 = Ref(
            "foo",
            type="property",
            spec="css-foo-1",
            shortname="css-foo",
            level="1",
            status="current",
            url="https://example.com/#foo",
            for_=["bar", "baz"],
        )
        self.assertEqual(r1, r2)
        self.assertEqual(hash(r1), hash(r2))
        self.assertEqual(r1.refKey(), "https://example.com/#foo")
        r3 = Ref("foo", type="dfn", url="https://example.com/#foo", uniquifier="u1")
        self.assertEqual(r3.refKey(), "u1")
        self.assertEqual(r1.__json__()["for_"], ["bar", "baz"])

    def test_linkTextVariations_dfn_and_idl(self) -> None:
        def varsFor(text: str, linkType: str | None) -> set[str]:
            return set(refUtils.linkTextVariations(text, linkType))

        self.assertEqual(list(refUtils.linkTextVariations("", "dfn")), [""])
        self.assertEqual(list(refUtils.linkTextVariations("foo", None)), ["foo"])

        # Plurals & -y/-ies/-ied
        self.assertIn("berry", varsFor("berries", "dfn"))
        self.assertIn("berries", varsFor("berry", "dfn"))
        self.assertIn("blockify", varsFor("blockified", "dfn"))
        self.assertIn("blockified", varsFor("blockify", "dfn"))
        self.assertIn("zero", varsFor("zeroes", "dfn"))
        self.assertIn("bikeshed", varsFor("bikeshed's", "dfn"))
        self.assertIn("bikeshed", varsFor("bikeshed’s", "dfn"))
        self.assertIn("bikeshed", varsFor("bikeshed(s)", "dfn"))

        # Doubled consonants & -ing/-ed
        self.assertIn("snap", varsFor("snapped", "dfn"))
        self.assertIn("snapped", varsFor("snap", "dfn"))
        self.assertIn("snap", varsFor("snapping", "dfn"))
        self.assertIn("snapping", varsFor("snap", "dfn"))
        self.assertIn("navigate", varsFor("navigating", "dfn"))
        self.assertIn("navigating", varsFor("navigate", "dfn"))

        # Adverbs & irregulars
        self.assertIn("insensitive", varsFor("insensitively", "dfn"))
        self.assertIn("thrown", varsFor("throw", "dfn"))
        self.assertIn("throw", varsFor("thrown", "dfn"))

        # Multi-word phrases conjugate the first word too
        self.assertIn("blockify a box", varsFor("blockified a box", "dfn"))

        # IDL variations: leading _, (), quotes
        idlVars = varsFor("foo", "idl")
        self.assertIn("_foo", idlVars)
        self.assertIn("foo()", idlVars)
        self.assertIn('"foo"', idlVars)
        self.assertIn("or", varsFor("_or", "idl"))
        self.assertIn("auto", varsFor('"auto"', "enum-value"))

    def test_filterObsoletes_and_filterOldVersions(self) -> None:
        rOld = Ref("x", type="dfn", spec="old-spec-1", shortname="old-spec", level="1", status="current", url="#1")
        rNew = Ref("x", type="dfn", spec="new-spec-1", shortname="new-spec", level="1", status="current", url="#2")
        rIgn = Ref("x", type="dfn", spec="ignored-1", shortname="ignored", level="1", status="current", url="#3")
        rLocalSameShort = Ref(
            "x",
            type="dfn",
            spec="my-spec-1",
            shortname="my-spec",
            level="1",
            status="current",
            url="#4",
        )
        rLocal = Ref("x", type="dfn", spec="my-spec-1", shortname="my-spec", level="1", status="local", url="#5")

        filtered = refUtils.filterObsoletes(
            [rOld, rNew, rIgn, rLocalSameShort, rLocal],
            replacedSpecs={("old-spec-1", "new-spec-1")},
            ignoredSpecs={"ignored-1"},
            localShortname="my-spec",
        )
        self.assertEqual(filtered, [rNew, rLocal])

        # filterOldVersions picks highest level, preferring snapshot when status=="snapshot"
        l1Snap = Ref("p", type="property", spec="foo-1", shortname="foo", level="1", status="snapshot", url="#s1")
        l2Snap = Ref("p", type="property", spec="foo-2", shortname="foo", level="2", status="snapshot", url="#s2")
        l3Curr = Ref("p", type="property", spec="foo-3", shortname="foo", level="3", status="current", url="#c3")
        self.assertEqual(refUtils.filterOldVersions([l1Snap, l2Snap, l3Curr], status="current"), [l3Curr])
        self.assertEqual(refUtils.filterOldVersions([l1Snap, l2Snap, l3Curr], status="snapshot"), [l2Snap])
        # Falls back to latest current if no snapshot exists
        l1Curr = Ref("p", type="property", spec="bar-1", shortname="bar", level="1", status="current", url="#b1")
        l2Curr = Ref("p", type="property", spec="bar-2", shortname="bar", level="2", status="current", url="#b2")
        self.assertEqual(refUtils.filterOldVersions([l1Curr, l2Curr], status="snapshot"), [l2Curr])

    def test_stripLineBreaks(self) -> None:
        data: dict[str, object] = {"a": "line\n\n", "b": ["x\n", {"c": "y\n"}]}
        refUtils.stripLineBreaks(data)
        self.assertEqual(data, {"a": "line", "b": ["x", {"c": "y"}]})


class TestRefSourceAndAnchorGroup(unittest.TestCase):
    def test_ref_source_query_filtering_and_failures(self) -> None:
        rs = refSource.RefSource(
            source="local",
            specs={
                "spec-a-1": {"current_url": "https://example.com/a", "snapshot_url": "https://example.com/a-tr"},
                "spec-b-1": {"snapshot_url": "https://example.com/b"},
            },
        )
        rFoo = Ref(
            "foo",
            type="dfn",
            spec="spec-a-1",
            shortname="spec-a",
            level="1",
            status="current",
            url="https://example.com/a#foo",
            export=True,
            for_=["Bar"],
        )
        rFooNoFor = Ref(
            "foo",
            type="dfn",
            spec="spec-b-1",
            shortname="spec-b",
            level="1",
            status="snapshot",
            url="https://example.com/b#foo",
            export=False,
            for_=[],
        )
        rProp = Ref(
            "color",
            type="property",
            spec="css-color-4",
            shortname="css-color",
            level="4",
            status="current",
            url="https://example.com/color#prop",
            export=True,
        )
        rFooSnapSameSpec = Ref(
            "foo",
            type="dfn",
            spec="spec-a-1",
            shortname="spec-a",
            level="1",
            status="snapshot",
            url="https://example.com/a-tr#foo",
            export=True,
            for_=["Bar"],
        )
        rPrivate = Ref(
            "secret",
            type="dfn",
            spec="spec-b-1",
            shortname="spec-b",
            level="1",
            status="current",
            url="https://example.com/b#secret",
            export=False,
        )
        rs.refs["foo"].extend([rFoo, rFooNoFor, rFooSnapSameSpec])
        rs.refs["color"].append(rProp)
        rs.refs["secret"].append(rPrivate)

        # Exact match + conjugation fallback ("foos" -> "foo")
        res, fail, _ = rs.queryRefs(text="foo", linkType="dfn", export=True, status="current")
        self.assertIsNone(fail)
        self.assertEqual(res, [rFoo])

        resConj, failConj, _ = rs.queryRefs(text="foos", linkType="dfn", export=True, status="current")
        self.assertIsNone(failConj)
        self.assertEqual(resConj, [rFoo])

        # linkType expansion ("propdesc" matches "property")
        resProp, failProp, _ = rs.queryRefs(text="color", linkType="propdesc")
        self.assertIsNone(failProp)
        self.assertEqual(resProp, [rProp])

        # Specific LinkFailure diagnostics
        _, failText, _ = rs.queryRefs(text="nonexistent", linkType="dfn")
        self.assertEqual(failText, LinkFailure.Text)

        _, failType, _ = rs.queryRefs(text="color", linkType="idl")
        self.assertEqual(failType, LinkFailure.Type)

        _, failFor, _ = rs.queryRefs(text="foo", linkType="dfn", linkFor="Other")
        self.assertEqual(failFor, LinkFailure.For)

        _, failSpec, _ = rs.queryRefs(text="foo", linkType="dfn", spec="other-spec")
        self.assertEqual(failSpec, LinkFailure.Spec)

        # linkFor="/" matches forless refs only
        resForless, failForless, _ = rs.queryRefs(text="foo", linkType="dfn", linkFor="/")
        self.assertIsNone(failForless)
        self.assertEqual(resForless, [rFooNoFor])

        # export=True fails with LinkFailure.Export when only non-exported refs exist
        _, failExport, _ = rs.queryRefs(text="secret", linkType="dfn", export=True)
        self.assertEqual(failExport, LinkFailure.Export)

        # statusHint="snapshot" prefers the snapshot ref over the current ref of the same spec
        resSnap, failSnap, _ = rs.queryRefs(text="foo", linkType="dfn", export=True, statusHint="snapshot")
        self.assertIsNone(failSnap)
        self.assertEqual(resSnap, [rFooSnapSameSpec])

        # groupFromKey normalizes keys to 2 safe alphanumeric chars padded with '_'
        self.assertEqual(refSource.groupFromKey("display"), "di")
        self.assertEqual(refSource.groupFromKey("@media"), "me")
        self.assertEqual(refSource.groupFromKey("A"), "a_")
        self.assertEqual(refSource.groupFromKey("---"), "__")

    def test_anchor_group_raw_vs_indexed_and_decodeAnchors_parity(self) -> None:
        raw = "\n".join(
            [
                "alpha",
                "Alpha",
                "dfn",
                "spec-1",
                "spec",
                "1",
                "current",
                "https://example.com/#alpha",
                "1",
                "1",
                "Ctx",
                "-",
                "alpha",
                "alpha",
                "property",
                "spec-2",
                "spec2",
                "2",
                "snapshot",
                "https://example.com/#alpha2",
                "1",
                "",
                "-",
                "beta",
                "beta",
                "interface",
                "spec-1",
                "spec",
                "1",
                "current",
                "https://example.com/#beta",
                "1",
                "1",
                "-",
                "",
            ],
        )
        bulk = refIndex.decodeAnchors(raw)
        self.assertEqual(len(bulk["alpha"]), 2)
        self.assertEqual(len(bulk["beta"]), 1)
        self.assertEqual(bulk["alpha"][0].for_, ["Ctx"])
        self.assertTrue(bulk["alpha"][0].normative)
        self.assertFalse(bulk["alpha"][1].normative)

        group = refSource.AnchorGroup(raw)
        # First query uses raw scan; repeated queries cross QUERY_INDEX_SWITCHOVER into indexed mode.
        rawAlpha = group.decodeRefs("alpha")
        self.assertEqual(rawAlpha, bulk["alpha"])
        for _ in range(refSource.QUERY_INDEX_SWITCHOVER + 2):
            group.decodeRefs("beta")
        indexedAlpha = group.decodeRefs("alpha")
        self.assertEqual(indexedAlpha, rawAlpha)
        self.assertEqual(group.decodeRefs("missing"), [])

    def test_indexed_anchor_store_merge_lookup_empty_and_refsource(self) -> None:
        rawAl = "\n".join(
            [
                "alpha",
                "Alpha",
                "dfn",
                "spec-1",
                "spec",
                "1",
                "current",
                "https://example.com/#alpha",
                "1",
                "1",
                "Ctx",
                "-",
                "alpha",
                "alpha",
                "property",
                "spec-2",
                "spec2",
                "2",
                "snapshot",
                "https://example.com/#alpha2",
                "1",
                "",
                "-",
                "",
            ],
        )
        rawSpecial = "\n".join(
            [
                "",
                "",
                "enum-value",
                "spec-3",
                "spec3",
                "1",
                "current",
                "https://example.com/#empty",
                "1",
                "1",
                "-",
                "café",
                "Café",
                "dfn",
                "spec-3",
                "spec3",
                "1",
                "current",
                "https://example.com/#cafe",
                "1",
                "1",
                "-",
                "",
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            anchorsDir = os.path.join(tmpdir, "anchors")
            os.makedirs(anchorsDir)
            with open(os.path.join(anchorsDir, "anchors-al.data"), "w", encoding="utf-8") as fh:
                fh.write(rawAl)
            with open(os.path.join(anchorsDir, "anchors-__.data"), "w", encoding="utf-8") as fh:
                fh.write(rawSpecial)

            dataPath = os.path.join(tmpdir, "anchors.data")
            idxPath = os.path.join(tmpdir, "anchors.data.idx")
            numKeys, numEntries = refIndex.mergeAnchorDirToIndexed(anchorsDir, dataPath, idxPath)
            self.assertEqual((numKeys, numEntries), (3, 4))

            store = refIndex.IndexedAnchorStore(dataPath, idxPath)
            try:
                alphas = store.decodeRefs("alpha")
                self.assertEqual(len(alphas), 2)
                self.assertEqual(alphas[0].for_, ["Ctx"])
                self.assertEqual(alphas[1].status, "snapshot")
                self.assertEqual(len(store.decodeRefs("")), 1)
                self.assertEqual(store.decodeRefs("café")[0].url, "https://example.com/#cafe")
                self.assertEqual(store.decodeRefs("missing"), [])
                allRefs = store.decodeAll()
                self.assertEqual(set(allRefs.keys()), {"alpha", "", "café"})
                self.assertEqual(allRefs["alpha"], alphas)
            finally:
                store.close()
                store.close()  # Idempotent

            # Empty store must not fail on 0-byte anchors.data
            emptyData = os.path.join(tmpdir, "empty.data")
            emptyIdx = os.path.join(tmpdir, "empty.idx")
            self.assertEqual(refIndex.writeIndexedAnchors({}, emptyData, emptyIdx), (0, 0))
            emptyStore = refIndex.IndexedAnchorStore(emptyData, emptyIdx)
            try:
                self.assertEqual(emptyStore.decodeRefs("alpha"), [])
                self.assertEqual(dict(emptyStore.decodeAll()), {})
            finally:
                emptyStore.close()

        # Verify RefSource works end-to-end against readonly anchors.data + anchors.data.idx
        roReq = retrieve.DataFileRequester(fileType="readonly")
        rs = refSource.RefSource("foreign", fileRequester=roReq)
        try:
            displayRefs = rs.fetchRefs("display")
            self.assertTrue(displayRefs)
            self.assertEqual(rs.fetchRefs("definitely-not-a-real-anchor-xyz"), [])
            self.assertIsNotNone(rs._anchorStore)  # pylint: disable=protected-access
        finally:
            rs.close()

    def test_indexed_json_store_fors_methods_and_fallback(self) -> None:
        class DirRequester(retrieve.DataFileRequester):
            def __init__(self, rootDir: str, fallback: retrieve.DataFileRequester | None = None) -> None:
                super().__init__(fileType="readonly", fallback=fallback)
                self._rootDir = rootDir

            def _buildPath(self, segs: t.Sequence[str], fileType: str | None = None) -> str:
                del fileType
                return os.path.join(self._rootDir, *segs)

        with tempfile.TemporaryDirectory() as tmpdir:
            # Pretty-printed JSON with non-ASCII keys, escaped quotes, and empty value
            forsPath = os.path.join(tmpdir, "fors.json")
            forsIdx = f"{forsPath}.idx"
            forsData = {
                "Document": ["createElement", "body"],
                "café": ["espresso"],
                'quote"key': ["val"],
                "/": [],
            }
            with open(forsPath, "w", encoding="utf-8") as fh:
                json.dump(forsData, fh, indent=2, ensure_ascii=False)
            self.assertEqual(refIndex.buildJsonObjectIndex(forsPath, forsIdx), 4)

            store = refIndex.IndexedJsonStore(forsPath, forsIdx)
            try:
                for k, v in forsData.items():
                    self.assertEqual(store.get(k), v)
                self.assertIsNone(store.get("missing"))
            finally:
                store.close()
                store.close()  # Idempotent

            # Empty JSON object
            emptyJson = os.path.join(tmpdir, "empty.json")
            emptyIdx = os.path.join(tmpdir, "empty.idx")
            with open(emptyJson, "w", encoding="utf-8") as fh:
                fh.write("{}")
            self.assertEqual(refIndex.buildJsonObjectIndex(emptyJson, emptyIdx), 0)
            emptyStore = refIndex.IndexedJsonStore(emptyJson, emptyIdx)
            try:
                self.assertIsNone(emptyStore.get("anything"))
            finally:
                emptyStore.close()

            # Duplicate key matches json.loads last-wins behavior
            dupJson = os.path.join(tmpdir, "dup.json")
            dupIdx = os.path.join(tmpdir, "dup.idx")
            with open(dupJson, "w", encoding="utf-8") as fh:
                fh.write('{"a": [1], "a": [2]}')
            self.assertEqual(refIndex.buildJsonObjectIndex(dupJson, dupIdx), 1)
            dupStore = refIndex.IndexedJsonStore(dupJson, dupIdx)
            try:
                self.assertEqual(dupStore.get("a"), [2])
            finally:
                dupStore.close()

            # Stale index (size mismatch after editing JSON) auto-rebuilds in place in RefSource
            methodsPath = os.path.join(tmpdir, "methods.json")
            methodsIdx = f"{methodsPath}.idx"
            methodsData = {
                "foo()": {
                    "foo(bar)": {"args": ["bar"], "for": ["Interface"], "shortname": "spec"},
                },
            }
            with open(methodsPath, "w", encoding="utf-8") as fh:
                json.dump(methodsData, fh, indent=2)
            self.assertEqual(refIndex.buildJsonObjectIndex(methodsPath, methodsIdx), 1)

            # Mutate JSON files to invalidate the cached dataSize in *.idx
            forsData["Document"] = ["updatedTerm"]
            with open(forsPath, "w", encoding="utf-8") as fh:
                json.dump(forsData, fh, indent=2, ensure_ascii=False)
            methodsData["foo()"]["foo(bar, baz)"] = {"args": ["bar", "baz"], "for": ["Interface"], "shortname": "spec"}
            with open(methodsPath, "w", encoding="utf-8") as fh:
                json.dump(methodsData, fh, indent=2)

            with self.assertRaises(ValueError):
                refIndex.IndexedJsonStore(forsPath, forsIdx)

            staleRs = refSource.RefSource("foreign", fileRequester=DirRequester(tmpdir))
            try:
                self.assertTrue(staleRs.initIndexedFors())
                self.assertTrue(staleRs.initIndexedMethods())
                self.assertEqual(staleRs.fetchFors("Document"), ["updatedTerm"])
                mv = staleRs.fetchMethod("foo()")
                self.assertIsNotNone(mv)
                assert mv is not None
                self.assertEqual(sorted(mv.variants.keys()), ["foo(bar)", "foo(bar, baz)"])
                # Both stores were rebuilt in place rather than falling back to eager JSON loading
                self.assertIsNotNone(staleRs._forsStore)  # pylint: disable=protected-access
                self.assertIsNotNone(staleRs._methodsStore)  # pylint: disable=protected-access
            finally:
                staleRs.close()

            # Same-size edit with newer mtime raises StaleIndexMtimeError and triggers auto-rebuild
            sameSizePath = os.path.join(tmpdir, "same.json")
            sameSizeIdx = os.path.join(tmpdir, "same.idx")
            with open(sameSizePath, "w", encoding="utf-8") as fh:
                fh.write('{"k": ["aaa"]}')
            self.assertEqual(refIndex.buildJsonObjectIndex(sameSizePath, sameSizeIdx), 1)
            with open(sameSizePath, "w", encoding="utf-8") as fh:
                fh.write('{"k": ["bbb"]}')
            # Ensure data file mtime is strictly newer than the index file
            idxMtime = os.stat(sameSizeIdx).st_mtime_ns
            os.utime(sameSizePath, ns=(idxMtime + 10_000_000_000, idxMtime + 10_000_000_000))
            with self.assertRaises(refIndex.StaleIndexMtimeError):
                refIndex.IndexedJsonStore(sameSizePath, sameSizeIdx)
            # Rebuilding handles future source mtimes cleanly so reopening succeeds
            self.assertEqual(refIndex.buildJsonObjectIndex(sameSizePath, sameSizeIdx), 1)
            rebuiltSame = refIndex.IndexedJsonStore(sameSizePath, sameSizeIdx)
            try:
                self.assertEqual(rebuiltSame.get("k"), ["bbb"])
            finally:
                rebuiltSame.close()

            # Higher-priority directory without *.idx auto-builds local *.idx and must not fall through to fallback
            overrideDir = os.path.join(tmpdir, "override")
            os.makedirs(overrideDir)
            overrideFors = os.path.join(overrideDir, "fors.json")
            overrideForsIdx = f"{overrideFors}.idx"
            overrideMethods = os.path.join(overrideDir, "methods.json")
            overrideMethodsIdx = f"{overrideMethods}.idx"
            with open(overrideFors, "w", encoding="utf-8") as fh:
                fh.write('{"Override": ["x"]}')
            with open(overrideMethods, "w", encoding="utf-8") as fh:
                fh.write("{}")
            roReq = retrieve.DataFileRequester(fileType="readonly")
            shadowRs = refSource.RefSource("foreign", fileRequester=DirRequester(overrideDir, fallback=roReq))
            try:
                self.assertTrue(shadowRs.initIndexedFors())
                self.assertTrue(shadowRs.initIndexedMethods())
                # Lazy: *.idx files are not built until first lookup
                self.assertFalse(os.path.exists(overrideForsIdx))
                self.assertFalse(os.path.exists(overrideMethodsIdx))
                self.assertEqual(shadowRs.fetchFors("Override"), ["x"])
                self.assertEqual(shadowRs.fetchFors("Document"), [])
                self.assertIsNone(shadowRs.fetchMethod("appendChild()"))
                self.assertTrue(os.path.isfile(overrideForsIdx))
                self.assertTrue(os.path.isfile(overrideMethodsIdx))
            finally:
                shadowRs.close()

            # Unwritable directory: missing *.idx falls back to full JSON; readonly mtime-only mismatch still uses mmap
            from unittest import mock  # noqa: PLC0415

            os.remove(overrideForsIdx)
            fallbackRs = refSource.RefSource("foreign", fileRequester=DirRequester(overrideDir, fallback=roReq))
            try:
                self.assertTrue(fallbackRs.initIndexedFors())
                with mock.patch.object(refSource, "buildJsonObjectIndex", side_effect=PermissionError("ro")):
                    self.assertEqual(fallbackRs.fetchFors("Override"), ["x"])
                self.assertIsNone(fallbackRs._forsStore)  # pylint: disable=protected-access
            finally:
                fallbackRs.close()

            # Rebuild overrideForsIdx, then make its mtime older than overrideFors (same size)
            self.assertEqual(refIndex.buildJsonObjectIndex(overrideFors, overrideForsIdx), 1)
            dataMtime = os.stat(overrideFors).st_mtime_ns
            os.utime(overrideForsIdx, ns=(dataMtime - 10_000_000_000, dataMtime - 10_000_000_000))
            roMtimeRs = refSource.RefSource("foreign", fileRequester=DirRequester(overrideDir))
            try:
                self.assertTrue(roMtimeRs.initIndexedFors())
                with mock.patch.object(refSource, "buildJsonObjectIndex", side_effect=PermissionError("ro")):
                    self.assertEqual(roMtimeRs.fetchFors("Override"), ["x"])
                # Under readonly requester, valid size+header index is retained despite mtime drift
                self.assertIsNotNone(roMtimeRs._forsStore)  # pylint: disable=protected-access
            finally:
                roMtimeRs.close()

        # Verify RefSource works end-to-end against readonly fors.json.idx and methods.json.idx
        roReq = retrieve.DataFileRequester(fileType="readonly")
        rs = refSource.RefSource("foreign", fileRequester=roReq)
        try:
            self.assertTrue(rs.initIndexedFors())
            self.assertTrue(rs.initIndexedMethods())
            # Lazy: mmap stores remain unopened until first lookup
            self.assertIsNone(rs._forsStore)  # pylint: disable=protected-access
            self.assertIsNone(rs._methodsStore)  # pylint: disable=protected-access
            self.assertTrue(rs.fetchFors("Document"))
            self.assertEqual(rs.fetchFors("definitely-not-a-real-for-xyz"), [])
            self.assertIsNotNone(rs._forsStore)  # pylint: disable=protected-access
            variants = refSource.getArgfulMethodVariants("appendChild()", rs)
            self.assertTrue(variants)
            self.assertIsNone(rs.fetchMethod("definitelyNotAMethod()"))
            self.assertIsNotNone(rs._methodsStore)  # pylint: disable=protected-access
        finally:
            rs.close()

    def test_build_anchor_index_and_update_pipeline(self) -> None:
        from unittest import mock  # noqa: PLC0415

        from bikeshed.update import main as updateMain  # noqa: PLC0415
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateCrossRefs, updateManifest  # noqa: PLC0415
        from bikeshed.update.mode import UpdateMode  # noqa: PLC0415

        class DirRequester(retrieve.DataFileRequester):
            def __init__(self, rootDir: str, fallback: retrieve.DataFileRequester | None = None) -> None:
                super().__init__(fileType="readonly", fallback=fallback)
                self._rootDir = rootDir

            def _buildPath(self, segs: t.Sequence[str], fileType: str | None = None) -> str:
                del fileType
                return os.path.join(self._rootDir, *segs)

        with tempfile.TemporaryDirectory() as tmpdir:
            # writeAnchorsFile groups entries by adjusted refKey (lowercasing dfn keys, preserving interface case)
            # and handles literal "-" keys/displayText cleanly.
            sampleAnchors: t.Any = defaultdict(
                list,
                {
                    "FooBar": [
                        {
                            "status": "current",
                            "type": "dfn",
                            "spec": "spec-1",
                            "shortname": "spec",
                            "level": 1,
                            "export": True,
                            "normative": True,
                            "url": "https://example.com/#foobar-dfn",
                            "for": ["Ctx"],
                        },
                        {
                            "status": "current",
                            "type": "interface",
                            "spec": "spec-1",
                            "shortname": "spec",
                            "level": 1,
                            "export": True,
                            "normative": True,
                            "url": "https://example.com/#FooBar-iface",
                            "for": [],
                        },
                    ],
                    "foobar": [
                        {
                            "status": "snapshot",
                            "type": "dfn",
                            "spec": "spec-1",
                            "shortname": "spec",
                            "level": 1,
                            "export": True,
                            "normative": False,
                            "url": "https://example.com/#foobar-snap",
                            "for": [],
                        },
                    ],
                    "-": [
                        {
                            "status": "current",
                            "type": "dfn",
                            "spec": "spec-1",
                            "shortname": "spec",
                            "level": 1,
                            "export": True,
                            "normative": True,
                            "url": "https://example.com/#dash",
                            "for": [],
                        },
                    ],
                },
            )
            written = updateCrossRefs.writeAnchorsFile(sampleAnchors, tmpdir)
            dataPath = os.path.join(tmpdir, "anchors.data")
            idxPath = os.path.join(tmpdir, "anchors.data.idx")
            self.assertEqual(written, {dataPath, idxPath})

            # Rebuilding anchors.data.idx from anchors.data produces byte-identical output
            with open(idxPath, "rb") as fh:
                origIdxBytes = fh.read()
            rebuiltIdxPath = os.path.join(tmpdir, "rebuilt.idx")
            self.assertEqual(refIndex.buildAnchorIndex(dataPath, rebuiltIdxPath), (3, 4))
            with open(rebuiltIdxPath, "rb") as fh:
                self.assertEqual(fh.read(), origIdxBytes)
            os.remove(rebuiltIdxPath)

            store = refIndex.IndexedAnchorStore(dataPath, idxPath)
            try:
                fooRefs = store.decodeRefs("foobar")
                self.assertEqual(len(fooRefs), 2)
                self.assertEqual({r.displayText for r in fooRefs}, {"FooBar", "foobar"})
                self.assertEqual(len(store.decodeRefs("FooBar")), 1)
                self.assertEqual(store.decodeRefs("-")[0].url, "https://example.com/#dash")
            finally:
                store.close()

            # Non-contiguous keys are rejected by buildAnchorIndex
            badAnchors = os.path.join(tmpdir, "bad.data")
            with open(badAnchors, "w", encoding="utf-8") as fh:
                fh.write("a\na\ndfn\ns\ns\n1\ncurrent\nu1\n1\n1\n-\n")
                fh.write("b\nb\ndfn\ns\ns\n1\ncurrent\nu2\n1\n1\n-\n")
                fh.write("a\na\ndfn\ns\ns\n1\ncurrent\nu3\n1\n1\n-\n")
            with self.assertRaisesRegex(ValueError, "Non-contiguous"):
                refIndex.buildAnchorIndex(badAnchors, os.path.join(tmpdir, "bad.idx"))
            os.remove(badAnchors)

            # Missing anchors.data.idx next to anchors.data is rebuilt transparently by RefSource
            os.remove(idxPath)
            autoRs = refSource.RefSource("foreign", fileRequester=DirRequester(tmpdir))
            try:
                self.assertEqual(len(autoRs.fetchRefs("foobar")), 2)
                self.assertTrue(os.path.isfile(idxPath))
            finally:
                autoRs.close()

            # createManifest tracks anchors.data/fors.json/methods.json and excludes binary *.idx & legacy anchors/
            forsPath = os.path.join(tmpdir, "fors.json")
            methodsPath = os.path.join(tmpdir, "methods.json")
            with open(forsPath, "w", encoding="utf-8") as fh:
                json.dump({"Ctx": ["foo"]}, fh)
            with open(methodsPath, "w", encoding="utf-8") as fh:
                json.dump({}, fh)
            legacyDir = os.path.join(tmpdir, "anchors")
            os.makedirs(legacyDir)
            legacyFile = os.path.join(legacyDir, "anchors-fo.data")
            with open(legacyFile, "w", encoding="utf-8") as fh:
                fh.write("legacy\n")

            updateManifest.ensureLocalIndices(tmpdir, updatedRelPaths={"fors.json", "methods.json"})
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "fors.json.idx")))
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "methods.json.idx")))

            mf = updateManifest.createManifest(tmpdir)
            self.assertEqual(set(mf.entries.keys()), {"anchors.data", "fors.json", "methods.json"})

            # cleanupFiles removes legacy anchors/ files and empty anchors/ directory while preserving indexed files
            touched: dict[str, set[str] | None] = {
                "anchors": {
                    dataPath,
                    idxPath,
                    forsPath,
                    os.path.join(tmpdir, "fors.json.idx"),
                    methodsPath,
                    os.path.join(tmpdir, "methods.json.idx"),
                },
                "biblio": None,
                "caniuse": None,
                "mdn": None,
                "boilerplate": None,
            }
            updateMain.cleanupFiles(tmpdir, touchedPaths=touched)
            self.assertFalse(os.path.exists(legacyFile))
            self.assertFalse(os.path.exists(legacyDir))
            self.assertTrue(os.path.isfile(idxPath))
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "fors.json.idx")))
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "methods.json.idx")))

            # updateByManifest migrates from legacy anchors/ to anchors.data and builds local *.idx files
            migDir = os.path.join(tmpdir, "migrate")
            os.makedirs(os.path.join(migDir, "anchors"))
            oldAnchorFile = os.path.join(migDir, "anchors", "anchors-fo.data")
            with open(oldAnchorFile, "w", encoding="utf-8") as fh:
                fh.write("old\n")
            with open(dataPath, encoding="utf-8") as fh:
                anchorsText = fh.read()

            remoteDir = os.path.join(tmpdir, "remote")
            os.makedirs(remoteDir)
            remotePayloads = {
                "anchors.data": anchorsText,
                "fors.json": '{"Ctx": ["foo"]}',
                "methods.json": '{"bar()": {"bar(x)": {"args": ["x"], "for": ["Ctx"], "shortname": "spec"}}}',
            }
            for rel, content in remotePayloads.items():
                with open(os.path.join(remoteDir, rel), "w", encoding="utf-8") as fh:
                    fh.write(content)
            remoteManifest = manifestMod.Manifest.fromPath(
                remoteDir,
                allowedFiles=updateManifest.KNOWN_FILES,
                allowedFolders=updateManifest.KNOWN_FOLDERS,
            )

            archiveBuf = io.BytesIO()
            with tarfile.open(fileobj=archiveBuf, mode="w:gz") as tar:
                for rel, content in remotePayloads.items():
                    data = content.encode("utf-8")
                    info = tarfile.TarInfo(name=rel)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            archiveBytes = archiveBuf.getvalue()

            def fakeGet(url: str, **_kwargs: t.Any) -> mock.Mock:
                resp = mock.Mock(status_code=200)
                if url.endswith(manifestMod.MANIFEST_FILENAME):
                    resp.text = str(remoteManifest)
                    return resp
                assert url.endswith(updateManifest.ARCHIVE_FILENAME)
                resp.iter_content.return_value = [archiveBytes]
                resp.__enter__ = mock.Mock(return_value=resp)
                resp.__exit__ = mock.Mock(return_value=False)
                return resp

            with mock.patch.object(updateManifest.requests, "get", side_effect=fakeGet):
                resManifest = updateManifest.updateByManifest(migDir, updateMode=UpdateMode.MANIFEST | UpdateMode.FORCE)
            self.assertIsNotNone(resManifest)
            self.assertFalse(os.path.exists(oldAnchorFile))
            self.assertFalse(os.path.exists(os.path.join(migDir, "anchors")))
            self.assertTrue(os.path.isfile(os.path.join(migDir, "anchors.data.idx")))
            self.assertTrue(os.path.isfile(os.path.join(migDir, "fors.json.idx")))
            self.assertTrue(os.path.isfile(os.path.join(migDir, "methods.json.idx")))

            migRs = refSource.RefSource("foreign", fileRequester=DirRequester(migDir))
            try:
                self.assertTrue(migRs.initIndexedFors())
                self.assertTrue(migRs.initIndexedMethods())
                self.assertEqual(len(migRs.fetchRefs("foobar")), 2)
                self.assertEqual(migRs.fetchFors("Ctx"), ["foo"])
                self.assertEqual(refSource.getArgfulMethodVariants("bar()", migRs), ["bar(x)"])
            finally:
                migRs.close()

    def test_build_anchor_index_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dataPath = os.path.join(tmpdir, "anchors.data")
            idxPath = os.path.join(tmpdir, "anchors.data.idx")
            crlfPayload = "".join(
                [
                    "foobar\r\nFooBar\r\ndfn\r\nspec-1\r\nspec\r\n1\r\ncurrent\r\nhttps://example.com/#1\r\n1\r\n1\r\nCtx\r\n-\r\n",
                    "foobar\r\nfoobar\r\ndfn\r\nspec-1\r\nspec\r\n1\r\nsnapshot\r\nhttps://example.com/#2\r\n1\r\n\r\n-\r\n",
                    "-\r\n-\r\ndfn\r\nspec-1\r\nspec\r\n1\r\ncurrent\r\nhttps://example.com/#dash\r\n1\r\n1\r\n-\r\n",
                ],
            )
            with open(dataPath, "wb") as fh:
                fh.write(crlfPayload.encode("utf-8"))

            self.assertEqual(refIndex.buildAnchorIndex(dataPath, idxPath), (2, 3))
            store = refIndex.IndexedAnchorStore(dataPath, idxPath)
            try:
                fooRefs = store.decodeRefs("foobar")
                self.assertEqual(len(fooRefs), 2)
                self.assertEqual(fooRefs[0].displayText, "FooBar")
                self.assertEqual(fooRefs[0].url, "https://example.com/#1")
                self.assertEqual(fooRefs[0].for_, ["Ctx"])
                self.assertEqual(fooRefs[1].normative, False)
                self.assertEqual(fooRefs[1].for_, [])
                self.assertEqual(store.decodeRefs("-")[0].url, "https://example.com/#dash")

                allRefs = store.decodeAll()
                self.assertEqual(set(allRefs.keys()), {"foobar", "-"})
                self.assertEqual(allRefs["foobar"][0].for_, ["Ctx"])
            finally:
                store.close()

    def test_update_paths_normalize_windows_separators(self) -> None:
        from unittest import mock  # noqa: PLC0415

        from bikeshed.update import main as updateMain  # noqa: PLC0415
        from bikeshed.update import manifest as manifestMod  # noqa: PLC0415
        from bikeshed.update import updateManifest  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            legacyDir = os.path.join(tmpdir, "anchors")
            biblioDir = os.path.join(tmpdir, "biblio")
            os.makedirs(legacyDir)
            os.makedirs(biblioDir)
            legacyFile = os.path.join(legacyDir, "anchors-fo.data")
            biblioFile = os.path.join(biblioDir, "biblio-aa.data")
            for p, text in [(legacyFile, "legacy\n"), (biblioFile, "biblio\n")]:
                with open(p, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)

            origRelpath = os.path.relpath

            def winRelpath(path: str, start: str | None = None) -> str:
                rel = origRelpath(path, start) if start is not None else origRelpath(path)
                return rel.replace("/", "\\")

            with (
                mock.patch.object(os, "sep", "\\"),
                mock.patch.object(os.path, "relpath", side_effect=winRelpath),
            ):
                mf = manifestMod.Manifest.fromPath(
                    tmpdir,
                    allowedFiles=updateManifest.KNOWN_FILES,
                    allowedFolders=[*updateManifest.KNOWN_FOLDERS, "anchors"],
                )
                self.assertEqual(set(mf.entries.keys()), {"anchors/anchors-fo.data", "biblio/biblio-aa.data"})

                touched: dict[str, set[str] | None] = {
                    "anchors": set(),
                    "biblio": None,
                    "caniuse": None,
                    "mdn": None,
                    "boilerplate": None,
                }
                updateMain.cleanupFiles(tmpdir, touchedPaths=touched)

            self.assertFalse(os.path.exists(legacyFile))
            self.assertFalse(os.path.exists(legacyDir))
            self.assertTrue(os.path.isfile(biblioFile))


class TestMetadataParsersJoinsAndIndent(unittest.TestCase):
    def test_scalar_parsers(self) -> None:
        self.assertIs(parsers.boolish("yes"), True)
        self.assertIs(parsers.boolish("ON"), True)
        self.assertIs(parsers.boolish("no"), False)
        self.assertIs(parsers.boolish("OFF"), False)
        self.assertIsNone(parsers.boolish("maybe"))

        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        self.assertEqual(parsers.parseLiteralOrNone("K", "none", 1, reporter=rep), None)
        self.assertEqual(parsers.parseLiteralOrNone("K", "value", 1, reporter=rep), "value")
        self.assertEqual(parsers.parseLevel("Level", "none", 1, reporter=rep), "")
        self.assertEqual(parsers.parseLevel("Level", " 2 ", 1, reporter=rep), "2")
        self.assertEqual(parsers.parseSoftBoolean("K", "if needed", 1, reporter=rep), "maybe")
        self.assertEqual(parsers.parseDate("Date", "2026-05-10", 1, reporter=rep), datetime.date(2026, 5, 10))
        self.assertEqual(parsers.parseDateOrDuration("Expires", "P7D", 1, reporter=rep), datetime.timedelta(days=7))
        self.assertIsNone(parsers.parseDateOrDuration("Expires", "never", 1, reporter=rep))
        self.assertEqual(parsers.parseFixedList("K", "FOO", ["foo", "bar"], 1, reporter=rep), "foo")
        self.assertEqual(
            parsers.parseStringEnum("K", "  RED ", StringEnum("red", "blue"), 1, reporter=rep),
            "red",
        )

        # parseWarning variants
        self.assertEqual(parsers.parseWarning("W", "obsolete", 1, reporter=rep), ("warning-obsolete",))
        self.assertEqual(
            parsers.parseWarning("W", "Replaced By https://x", 1, reporter=rep),
            ("warning-replaced-by", "https://x"),
        )
        self.assertEqual(
            parsers.parseWarning("W", "Commit abc123 https://old replaced by https://new", 1, reporter=rep),
            ("warning-commit", "https://new", "abc123", "https://old"),
        )

        # Invalid values log errors and return UNSET
        buf = io.StringIO()
        errRep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing")
        self.assertIs(parsers.parseBoolean("K", "wat", 1, reporter=errRep), UNSET)
        self.assertIs(parsers.parseDate("Date", "not-a-date", 1, reporter=errRep), UNSET)
        self.assertIs(parsers.parseFixedList("K", "baz", ["foo", "bar"], 1, reporter=errRep), UNSET)
        self.assertIn("true/false", buf.getvalue())
        self.assertIn("YYYY-MM-DD", buf.getvalue())

    def test_parseBoolishList(self) -> None:
        rep = m.MessagesState(fh=io.StringIO(), printMode="plain", dieOn="nothing")
        flags = parsers.parseBoolishList(
            "Boilerplate",
            "header yes, footer omit",
            validLabels={"header", "footer"},
            extraValues={"omit": False},
            lineNum=1,
            reporter=rep,
        )
        self.assertEqual(flags, {"header": True, "footer": False})

    def test_parseIdList_empty_entries(self) -> None:
        buf = io.StringIO()
        rep = m.MessagesState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything")
        # A single trailing comma is ignored silently.
        self.assertEqual(parsers.parseIdList("Required IDs", "a, b, ", 1, reporter=rep), ["a", "b"])
        self.assertEqual(parsers.parseIdList("Required IDs", "", 1, reporter=rep), [])
        self.assertEqual(buf.getvalue(), "")
        # Leading or mid-list empty entries are dropped with a warning.
        self.assertEqual(parsers.parseIdList("Required IDs", ", a, , b, ", 4, reporter=rep), ["a", "b"])
        self.assertEqual(rep.categoryCounts["warning"], 2)
        self.assertIn("LINE 4:", buf.getvalue())

    def test_joins(self) -> None:
        ms = joins.MergeStrategy
        self.assertEqual(ms.VALUE.combine(1, 2), 2)
        self.assertEqual(ms.LIST.combine([1, 2], [3]), [1, 2, 3])
        self.assertEqual(ms.DICT.combine({"a": 1, "b": 2}, {"b": 20, "c": 3}), {"a": 1, "b": 20, "c": 3})

        mergedBs = ms.BOOL_SET.apply(config.BoolSet(["a", "b"], default=True), {"a": False})
        self.assertTrue(mergedBs.default)
        self.assertFalse("a" in mergedBs)
        self.assertTrue("b" in mergedBs)

        ddA: defaultdict[str, list[int]] = defaultdict(list, {"k": [1]})
        ddB: defaultdict[str, list[int]] = defaultdict(list, {"k": [2], "m": [3]})
        self.assertEqual(dict(ms.DD_LIST.combine(ddA, ddB)), {"k": [1, 2], "m": [3]})

    def test_inferIndent(self) -> None:
        # Short doc -> None
        shortInfo = metadata.inferIndent("  a\n  b\n")
        self.assertIsNone(shortInfo.char)
        self.assertIsNone(shortInfo.size)

        # 60 lines of 2-space indentation
        twoSpaceDoc = "\n".join("  " * ((i % 3) + 1) + f"line {i}" for i in range(60))
        info2 = metadata.inferIndent(twoSpaceDoc)
        self.assertEqual(info2.char, " ")
        self.assertEqual(info2.size, 2)

        # 60 lines of 4-space indentation
        fourSpaceDoc = "\n".join("    " * ((i % 2) + 1) + f"line {i}" for i in range(60))
        info4 = metadata.inferIndent(fourSpaceDoc)
        self.assertEqual(info4.char, " ")
        self.assertEqual(info4.size, 4)

        # Tab indentation + excludeSpans ignoring a space-indented metadata block
        metaBlock = "<pre class=metadata>\n" + ("    key: val\n" * 40) + "</pre>\n"
        tabBody = "\n".join("\tline" for _ in range(25))
        full = metaBlock + tabBody
        infoTab = metadata.inferIndent(full, excludeSpans={0: len(metaBlock)})
        self.assertEqual(infoTab.char, "\t")
        self.assertIsNone(infoTab.size)

        # 1-space indentation (WHATWG style), even alongside a larger 2-space <pre>, fence, comment, and blank lines
        oneSpaceDoc = (
            "<ol>\n"
            + (" <li><p>step\n  <ol>\n   <li><p>sub\n  </ol>\n" * 8)
            + "</ol>\n"
            + "<pre class=idl>\n"
            + ("  attribute long x;\n" * 60)
            + "</pre>\n"
            + "```js\n"
            + ("  const x = 1;\n" * 40)
            + "```\n"
            + "<!--\n"
            + ("    comment\n" * 40)
            + "-->\n"
            + ("   \n" * 50)
        )
        info1 = metadata.inferIndent(oneSpaceDoc)
        self.assertEqual(info1.char, " ")
        self.assertEqual(info1.size, 1)

        # Opaque blocks (and single-line <pre> / inline `<pre>`) don't override tab-indented prose
        tabWithOpaque = (
            "<pre>inline</pre>\n"
            + "Use a `<pre>` element.\n"
            + "<xmp>\n"
            + ("  code\n" * 60)
            + "</xmp>\n"
            + "~~~\n"
            + ("  code\n" * 40)
            + "~~~\n"
            + ("\t<p>prose\n" * 25)
        )
        infoTabOpaque = metadata.inferIndent(tabWithOpaque)
        self.assertEqual(infoTabOpaque.char, "\t")
        self.assertIsNone(infoTabOpaque.size)

        # Deeply nested 4-space doc with a few 2-space lines still infers 4 (not 2)
        deepFour = (
            "<div>\n"
            + ("    <div>\n" * 5)
            + ("        <p>deep\n" * 30)
            + ("            <span>deeper\n" * 10)
            + "</div>\n"
            + ("  <p>two\n" * 15)
        )
        self.assertEqual(metadata.inferIndent(deepFour).size, 4)

        # 3-space hanging continuations under `1. ` and `:: ` don't skew a 2-space doc to 3,
        # while a genuine 3-space doc (or pure hanging-continuation doc) still infers 3,
        # and `1.  ` padded to 4 spaces still counts as 4.
        twoWithHang = ("1. Step\n   cont 1\n   cont 2\n  1. Sub\n" * 15) + (": Term\n:: Def\n   cont\n" * 10)
        self.assertEqual(metadata.inferIndent(twoWithHang).size, 2)
        self.assertEqual(metadata.inferIndent("<div>\n" + ("   <p>x\n" * 25)).size, 3)
        self.assertEqual(metadata.inferIndent("1. Step\n   cont\n" * 25).size, 3)
        fourPadded = ("1.  Step\n    cont\n" * 20) + ("  <p>two\n" * 5)
        self.assertEqual(metadata.inferIndent(fourPadded).size, 4)

        # Non-list line at the same indent clears the hanging-marker expectation.
        clearedHang = "1. Step\n  1. Sub\n  plain\n" + ("     three\n" * 25)
        self.assertEqual(metadata.inferIndent(clearedHang).size, 3)

        # Exact ties break toward the smaller step.
        tied = "a\n" + ("  x\n" * 15) + "b\n" + ("    y\n" * 15)
        self.assertEqual(metadata.inferIndent(tied).size, 2)


class TestDoctypesManager(unittest.TestCase):
    def setUp(self) -> None:
        self.mgr = doctypes.DoctypeManager.fromKdlStr(
            """
            status "DREAM" "A Collection of Interesting Ideas"
            org "W3C" {
                group "CSSWG" type="wg" priv-sec=#true
                group "SHARED"
                status "ED" "Editor's Draft"
                status "WD" "Working Draft"
            }
            org "WHATWG" {
                group "SHARED"
                status "LS" "Living Standard"
            }
            """,
        )

    def test_lookups_and_canonicalization(self) -> None:
        # Generic status lookup
        dream = self.mgr.getStatus(None, "DREAM")
        assert dream is not None
        self.assertEqual(dream.name, "DREAM")
        self.assertIsNone(self.mgr.getStatus("W3C", "DREAM", allowGeneric=False))
        self.assertIs(self.mgr.getStatus("W3C", "DREAM", allowGeneric=True), dream)

        # Unique group resolves org automatically; ambiguous group requires org
        dt = self.mgr.getDoctype(None, "csswg", "ed")
        assert dt.org is not None and dt.group is not None and dt.status is not None
        self.assertEqual(dt.org.name, "W3C")
        self.assertEqual(dt.group.fullName(), "W3C/CSSWG")
        self.assertTrue(dt.group.privSec)
        self.assertEqual(dt.status.fullName(), "W3C/ED")

        # Missing fields resolve to None (no NIL_* sentinels)
        emptyDt = self.mgr.getDoctype(None, None, None)
        self.assertIsNone(emptyDt.org)
        self.assertIsNone(emptyDt.group)
        self.assertIsNone(emptyDt.status)
        self.assertEqual(str(emptyDt), "Doctype<org=(not provided), group=(not provided), status=(not provided)>")

        # Generic status specified with an org prefix reports generic-status error (fixed by orgName=None)
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            self.mgr.getDoctype(None, None, "W3C/DREAM")
        self.assertIn("Your Status 'DREAM' is a generic status", buf.getvalue())

        self.assertIsNone(self.mgr.getGroup(None, "SHARED"))
        self.assertIsNotNone(self.mgr.getGroup("WHATWG", "SHARED"))

        # Status.looselyMatch
        self.assertTrue(dt.status.looselyMatch("ED"))
        self.assertTrue(dt.status.looselyMatch("w3c/ed"))
        self.assertTrue(dt.status.looselyMatch("W3C/"))
        self.assertFalse(dt.status.looselyMatch("WHATWG/ED"))
        self.assertFalse(dt.status.looselyMatch("WD"))
        self.assertTrue(dream.looselyMatch("DREAM"))
        self.assertFalse(dream.looselyMatch("W3C/DREAM"))


class TestReferenceManagerLocalDfns(unittest.TestCase):
    def _makeManager(self) -> ReferenceManager:
        mgr = ReferenceManager()
        mgr.vshortname = "test-spec-1"
        mgr.shortname = "test-spec"
        mgr.specLevel = "1"
        return mgr

    def test_adjustKey_displayText_and_indexing_across_local_dfn_paths(self) -> None:
        mgr = self._makeManager()
        dfnCss = h.E.dfn({"id": "dfn-css", "data-dfn-type": "dfn"}, "CSS")
        dfnColor = h.E.dfn({"id": "dfn-color", "data-dfn-type": "dfn"}, "Color")
        dfnCamel = h.E.dfn({"id": "dfn-camel", "data-dfn-type": "dfn"}, "camelCase")
        dfnDesc1 = h.E.dfn({"id": "val-foo", "data-dfn-type": "value", "data-dfn-for": "@foo/bar"}, "Auto")
        dfnDesc2 = h.E.dfn({"id": "val-baz", "data-dfn-type": "value", "data-dfn-for": "@baz/bar"}, "Auto")
        dfnIdlMethod = h.E.dfn({"id": "dom-widget-run", "data-dfn-type": "method", "data-dfn-for": "Widget"}, "run(x)")
        dfnIdlPerm = h.E.dfn({"id": "perm-gps", "data-dfn-type": "permission"}, "GPS")

        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            mgr.addLocalDfns([dfnCss, dfnColor, dfnCamel, dfnDesc1, dfnDesc2])
            mgr.addIdlLocalDfns(
                [
                    NewIdlDfn(dfnIdlMethod, "method", ["run(x)", "run()"], ["Widget"]),
                    NewIdlDfn(dfnIdlPerm, "permission", ["GPS"], []),
                ],
            )
            # Re-registering an existing alias for the same element is a no-op; a new alias is added.
            mgr.addLocalDfnTexts(dfnIdlMethod, ["run(x)", "run(x, y)"])
            self.assertEqual(m.getState().categoryCounts["fatal"], 0)
        self.assertEqual(buf.getvalue(), "")

        # Duplicate lowercase-key dfn on a different element reports a fatal error with refKey.
        dfnDupCss = h.E.dfn({"id": "dfn-css-2", "data-dfn-type": "dfn"}, "css")
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing"):
            mgr.addLocalDfns([dfnDupCss])
            self.assertEqual(m.getState().categoryCounts["fatal"], 1)
        self.assertIn("Multiple local 'dfn' <dfn>s have the same linking text 'css'.", buf.getvalue())

        # Lowercase types are indexed under refKey (lowercased) while preserving adjustKey displayText.
        self.assertEqual(mgr.localRefs.refs["css"][0].text, "css")
        self.assertEqual(mgr.localRefs.refs["css"][0].displayText, "CSS")
        self.assertEqual(mgr.localRefs.refs["color"][0].text, "color")
        self.assertEqual(mgr.localRefs.refs["color"][0].displayText, "color")
        self.assertEqual(mgr.localRefs.refs["camelcase"][0].text, "camelcase")
        self.assertEqual(mgr.localRefs.refs["camelcase"][0].displayText, "camelCase")
        self.assertEqual(mgr.localRefs.refs["gps"][0].text, "gps")
        self.assertEqual(mgr.localRefs.refs["gps"][0].displayText, "GPS")

        # Descriptor @foo/bar and @baz/bar don't falsely collide on expanded bare `bar`,
        # and both register under their full descriptor and bare descriptor in fors.
        self.assertEqual(len(mgr.localRefs.refs["auto"]), 2)
        self.assertEqual(mgr.localRefs.refs["auto"][0].for_, ["@foo/bar", "bar"])
        self.assertEqual(mgr.localRefs.refs["auto"][1].for_, ["@baz/bar", "bar"])
        self.assertEqual(mgr.localRefs.fors["bar"], ["auto", "auto"])

        # Same-element alias wasn't duplicated; new alias was registered and added to method variants.
        self.assertEqual(len(mgr.localRefs.refs["run(x)"]), 1)
        self.assertEqual(len(mgr.localRefs.refs["run(x, y)"]), 1)
        self.assertIn("run(x, y)", mgr.localRefs.methods["run()"].variants)


if __name__ == "__main__":
    unittest.main()
