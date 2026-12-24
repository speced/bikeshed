from __future__ import annotations

import io
import unittest

from bikeshed import InputSource, Spec, h, retrieve
from bikeshed import messages as m
from tests.unit.dom_selectors import find, findAll

BASE_METADATA = """<pre class=metadata>
Title: Linking Unit Test
Group: test
Shortname: link-test
Level: 1
Status: LS
ED: http://example.com/link-test
Abstract: Testing autolinks, biblio, and section links.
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


class TestLinkingAndAutolinks(unittest.TestCase):
    """Covers links001, 003, 004, 005, 006, 008, 009, 010, 011."""

    def test_local_vs_foreign_type_separation_and_dashes(self) -> None:
        # Covers links001 and links003
        body = """
<dfn property>flex container</dfn>
<p id=p1><a>flex container</a></p>

<dfn>link with dashes</dfn>
<dfn>link-with-dashes</dfn>
<dfn property>property-with-dashes</dfn>
<p id=p2><a>link with dashes</a> <a>link-with-dashes</a> <a property>property-with-dashes</a></p>

<pre class="anchors">
urlPrefix: https://example.com/spec/
    type: dfn
        text: anchor with dashes
        text: anchor-with-dashes
    type: property
        text: anchor-property-with-dashes
</pre>
<p id=p3><a>anchor with dashes</a> <a>anchor-with-dashes</a> <a property>anchor-property-with-dashes</a></p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            # links001: local property "flex container" does NOT shadow foreign dfn "flex container"
            p1 = find("#p1", doc)
            assert p1 is not None
            a1 = h.findFirstByTag(p1, "a")
            assert a1 is not None
            self.assertEqual(a1.get("data-link-type"), "dfn")
            self.assertTrue((a1.get("href") or "").startswith("https://"))

            # links003: "link with dashes" != "link-with-dashes" (two distinct targets)
            p2 = find("#p2", doc)
            assert p2 is not None
            hrefs2 = [a.get("href") for a in h.findByTag(p2, "a")]
            self.assertEqual(hrefs2, ["#link-with-dashes", "#link-with-dashes①", "#propdef-property-with-dashes"])

            p3 = find("#p3", doc)
            assert p3 is not None
            links3 = h.findByTag(p3, "a")
            self.assertEqual(len(links3), 3)
            self.assertEqual(links3[0].get("href"), "https://example.com/spec/#anchor-with-dashes")
            self.assertIsNotNone(links3[1].get("data-refhint-key"))
            self.assertEqual(links3[2].get("href"), "https://example.com/spec/#anchor-property-with-dashes")
        self.assertIn("'link-with-dashes'", console)

    def test_explicit_empty_for_and_link_text_inflections(self) -> None:
        # Covers links004, links005, links006
        body = """
<dfn>foo</dfn>
<dfn id="foo-bar" for=bar>foo</dfn>
<p id=for-test><a for="/">foo</a> <a for="bar">foo</a></p>

<dfn>berry</dfn> <dfn>blockify</dfn> <dfn>zero</dfn> <dfn>bikeshed</dfn>
<dfn>foos</dfn> <dfn>snap</dfn> <dfn>generate</dfn> <dfn>foo the bar</dfn>
<dfn interface>Interf</dfn> <dfn attribute for=Interf>_attr</dfn>
<dfn abstract-op>baze the qux</dfn>

<p id=inflect>
<a>berries</a> <a>blockified</a> <a>zeroes</a> <a>zeroed</a> <a>zeroing</a>
<a>bikeshed's</a> <a>bikeshed’s</a> <a>bikesheds</a> <a>foos’</a>
<a>snapped</a> <a>snapping</a> <a>generated</a> <a>generating</a>
{{attr}} <a>foos the bar</a> <a>fooing the bar</a> <a>foo the bars</a>
</p>
<p id=no-cross-type><a>bazing the qux</a></p>

<dfn>encode</dfn> <dfn>encoding</dfn> <dfn>define</dfn> <dfn>transcoding</dfn>
<p id=exact-vs-stem>
<a>encode</a> <a>encoding</a> <a>define</a> <a>defining</a> <a>transcode</a> <a>transcoding</a>
</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pFor = find("#for-test", doc)
            assert pFor is not None
            self.assertEqual([a.get("href") for a in h.findByTag(pFor, "a")], ["#foo", "#foo-bar"])

            pInflect = find("#inflect", doc)
            assert pInflect is not None
            self.assertEqual(h.findByClass(pInflect, "link-error"), [])
            self.assertEqual(
                [a.get("href") for a in h.findByTag(pInflect, "a")],
                [
                    "#berry",
                    "#blockify",
                    "#zero",
                    "#zero",
                    "#zero",
                    "#bikeshed",
                    "#bikeshed",
                    "#bikeshed",
                    "#foos",
                    "#snap",
                    "#snap",
                    "#generate",
                    "#generate",
                    "#dom-interf-_attr",
                    "#foo-the-bar",
                    "#foo-the-bar",
                    "#foo-the-bar",
                ],
            )
            pNoCross = find("#no-cross-type", doc)
            assert pNoCross is not None
            self.assertEqual(len(h.findByClass(pNoCross, "link-error")), 1)

            # Exact matches beat inflected stems (encode vs encoding); reverse stemming works (transcode -> transcoding)
            pStem = find("#exact-vs-stem", doc)
            assert pStem is not None
            self.assertEqual(
                [a.get("href") for a in h.findByTag(pStem, "a")],
                ["#encode", "#encoding", "#define", "#define", "#transcoding", "#transcoding"],
            )
        self.assertIn("No 'dfn' refs found for 'bazing the qux'.", console)

    def test_link_defaults_canonicalization_bad_nesting_escaped_biblio_and_refhints(self) -> None:
        # Covers links008, links009, links010, links011
        body = r"""
<pre class=link-defaults>
spec: cssom-view-1; type: dfn; text: CSS layout box
spec: cssom-view-2; type: dfn; text: css grid
</pre>
<p id=ld>[=CSS layout box=] [=css layout box=] [=CSS grid=] [=css grid=]</p>

<p id=nest><a href="http://example.com">[=missing1=]</a> [=missing2|[=missing3=] nested=]</p>

<dfn>x</dfn>
<dfn>\[[foo]]</dfn>
<dfn>[[bar]]</dfn>
<p id=esc>
[=[[foo]]=] [=\[[foo]]=] [=x|[[foo]]=] [=x|\[[foo]]=]
[=[[bar]]=] [=\[[bar]]=] [=x|[[bar]]=] [=x|\[[bar]]=]
</p>

<pre class=anchors>
url: https://www.example.com/; spec: EXAMPLE; type: dfn;
    text: anchor-foo
    text: anchor-bar
</pre>
<dfn lt="local-foo|local-bar">foo</dfn>
<p id=hints>[=anchor-foo=] [=anchor-bar=] [=local-foo=] [=local-bar=]</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            # links008: all 4 link-default lookups fail cleanly because specs are pinned to cssom-view-1/2
            pLd = find("#ld", doc)
            assert pLd is not None
            self.assertEqual(len(h.findByClass(pLd, "link-error")), 4)

            # links010: escaped and unescaped [[foo]] / [[bar]] inside dfn/autolinks all resolve cleanly
            pEsc = find("#esc", doc)
            assert pEsc is not None
            self.assertEqual(
                [a.get("href") for a in h.findByTag(pEsc, "a")],
                ["#foo", "#foo", "#x", "#x", "#bar", "#bar", "#x", "#x"],
            )
            self.assertEqual([a.textContent() for a in h.findByTag(pEsc, "a")], ["[[foo]]"] * 4 + ["[[bar]]"] * 4)

            # links011: anchor-block terms sharing a URL get distinct refhint-key; local dfn aliases share target
            pHints = find("#hints", doc)
            assert pHints is not None
            hintLinks = h.findByTag(pHints, "a")
            self.assertEqual(
                [a.get("href") for a in hintLinks],
                ["https://www.example.com/", "https://www.example.com/", "#local-foo", "#local-foo"],
            )
            self.assertIsNone(hintLinks[0].get("data-refhint-key"))
            self.assertIsNotNone(hintLinks[1].get("data-refhint-key"))
            self.assertIsNone(hintLinks[2].get("data-refhint-key"))
            self.assertIsNone(hintLinks[3].get("data-refhint-key"))

        self.assertIn("No 'dfn' refs found for 'css layout box'.", console)
        self.assertIn("No 'dfn' refs found for 'css grid'.", console)
        self.assertEqual(console.count("Parsed a dfn autolink ([=...=]) inside of an <a>."), 2)

    def test_link_defaults_permission(self) -> None:
        # Regression test for #2250 / PR #2393.
        competing = """
<pre class="anchors">
urlPrefix: https://example.com/alpha/
    spec: alpha-spec; type: permission
        text: "demo-perm"
urlPrefix: https://example.com/beta/
    spec: beta-spec; type: permission
        text: "demo-perm"
</pre>
<p id=perms><a permission>"demo-perm"</a> <a permission>demo-perm</a> <a data-link-type=permission>"demo-perm"</a> {{"demo-perm"!!permission}}</p>
"""
        _, ambiguousConsole = _preprocessSpec(competing)
        self.assertIn("Multiple possible '\"demo-perm\"' permission refs.", ambiguousConsole)

        datablock = """
<pre class="link-defaults">
spec: beta-spec
    type: permission
        text: "demo-perm"
</pre>
"""
        for label, extraBody, extraMeta in (
            ("datablock", datablock, ""),
            ("metadata", "", "Link Defaults: beta-spec (permission) demo-perm"),
        ):
            with self.subTest(source=label):
                doc, console = _preprocessSpec(competing + extraBody, extraMeta=extraMeta)
                self.assertEqual(console, "")
                with doc:
                    p = find("#perms", doc)
                    assert p is not None
                    links = h.findByTag(p, "a")
                    self.assertEqual([a.get("href") for a in links], ["https://example.com/beta/#demo-perm"] * 4)
                    self.assertEqual([a.get("data-link-type") for a in links], ["permission"] * 4)

        foreignBody = """
<pre class="anchors">
url: https://example.com/other/#perm-bluetooth; spec: other-spec; type: permission; text: "bluetooth"
</pre>
<pre class="link-defaults">
spec:web-bluetooth
    type: permission
        text: "bluetooth"
</pre>
<p id=bt><a permission>"bluetooth"</a></p>
"""
        doc, console = _preprocessSpec(foreignBody)
        self.assertEqual(console, "")
        with doc:
            a = find("#bt a", doc)
            assert a is not None
            self.assertEqual(a.get("data-link-type"), "permission")
            self.assertEqual(a.get("href"), "https://webbluetoothcg.github.io/web-bluetooth/#permissiondef-bluetooth")

    def test_export_link_failure_guidance(self) -> None:
        # Regression test for #1332: export failures diagnose the underlying cause and suggest
        # copy-pasteable `<pre class=link-defaults>` lines instead of only naming specs.
        # 1. Unexported foreign definitions (single target, multi-`for`, and latestOnly dedup).
        _, console = _preprocessSpec(
            "<p>[=process response=] [=fetch group=] [=relative length=]</p>",
        )
        self.assertIn("https://speced.github.io/bikeshed/#link-unexported", console)
        self.assertIn("spec:fetch; type:dfn; text:process response", console)
        self.assertIn("spec:fetch; type:dfn; for:/; text:fetch group", console)
        self.assertIn("spec:fetch; type:dfn; for:environment settings object; text:fetch group", console)
        self.assertIn("spec:css-values-4; type:dfn; text:relative length", console)
        self.assertNotIn("spec:css-values-3; type:dfn; text:relative length", console)

        # Pasting the suggested link-defaults line actually resolves the unexported ref.
        docResolved, resolvedConsole = _preprocessSpec(
            """
<pre class=link-defaults>
spec:fetch; type:dfn; text:process response
</pre>
<p id=ok>[=process response=]</p>
""",
        )
        self.assertEqual(resolvedConsole, "")
        with docResolved:
            a = find("#ok a", docResolved)
            assert a is not None
            self.assertIn("fetch.spec.whatwg.org", a.get("href") or "")

        # 2. Same spec family, different level (e.g. web-animations-2 referencing web-animations-1).
        wa2Spec = """<pre class=metadata>
Title: Web Animations 2 Test
Group: test
Shortname: web-animations
Level: 2
Status: ED
ED: https://drafts.csswg.org/web-animations-2/
Abstract: Test
Editor: Example Editor
Date: 1970-01-01
</pre>
<p>[=apply any pending playback rate=]</p>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            docWa2 = Spec(
                inputSource=InputSource.StringInputSource(wa2Spec, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            docWa2.preprocess()
        wa2Console = buf.getvalue()
        self.assertIn("Bikeshed doesn't automatically link to other levels of the same spec", wa2Console)
        self.assertIn("spec:web-animations-1; type:dfn; text:apply any pending playback rate", wa2Console)

        # 3. Term only exists in a previously published copy of the current spec itself.
        typedOmSpec = """<pre class=metadata>
Title: Typed OM Test
Group: test
Shortname: css-typed-om
Level: 1
Status: ED
ED: https://drafts.css-houdini.org/css-typed-om-1/
Abstract: Test
Editor: Example Editor
Date: 1970-01-01
</pre>
<p>[=reify a color value=]</p>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            docTypedOm = Spec(
                inputSource=InputSource.StringInputSource(typedOmSpec, sourceName="<unit-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            docTypedOm.preprocess()
        typedOmConsole = buf.getvalue()
        self.assertIn("previously published version of this spec defined it", typedOmConsole)
        self.assertNotIn("spec:css-typed-om-1", typedOmConsole)

        # 4. Unexported refs exist for the term, but none match the requested `for`.
        _, badForConsole = _preprocessSpec("<p>[=body/wait=]</p>")
        self.assertIn("No 'dfn' refs found for 'wait' with for='['body']'.", badForConsole)
        self.assertNotIn("background-sync", badForConsole)

    def test_anchors_block_rejects_invalid_and_supertype_types(self) -> None:
        # Regression test for #2068: `<pre class=anchors>` only accepts valid dfn types,
        # and suggests specific dfn subtypes when a linking supertype like `idl` is used.
        body = """
<pre class=anchors>
urlPrefix: https://example.com/spec/
    type: idl
        text: BadIdl
    type: propdesc
        text: bad-propdesc
    type: biblio
        text: BAD-BIBLIO
    type: nonsense
        text: bad-nonsense
    type: interface
        text: GoodInterface
</pre>
<p id=good>{{GoodInterface}}</p>
<p id=bad>{{BadIdl}}</p>
"""
        doc, console = _preprocessSpec(body)
        self.assertIn("Anchor type 'idl' is a linking type, not a valid dfn type.", console)
        self.assertIn("interface", console)
        self.assertIn("Anchor type 'propdesc' is a linking type, not a valid dfn type.", console)
        self.assertIn("descriptor or property", console)
        self.assertIn("Anchor type 'biblio' is a linking type, not a valid dfn type.", console)
        self.assertIn("Unknown anchor type 'nonsense'. Anchor types must be a valid dfn type.", console)
        with doc:
            a = find("#good a", doc)
            assert a is not None
            self.assertEqual(a.get("href"), "https://example.com/spec/#goodinterface")
            # Invalid anchor was not registered, so {{BadIdl}} fails to link.
            self.assertIsNone(find("#bad a", doc))

    def test_remove_multiple_links_preserves_all_opaque_elements(self) -> None:
        body = """
<dfn>widget</dfn>

<p id=normal>[=widget=] and [=widget=].</p>

<pre id=in-pre><a data-link-type=dfn>widget</a> and <a data-link-type=dfn>widget</a></pre>

<my-opaque id=in-custom><a data-link-type=dfn>widget</a> and <a data-link-type=dfn>widget</a></my-opaque>

<div id=in-attr bs-opaque><a data-link-type=dfn>widget</a> and <a data-link-type=dfn>widget</a></div>
"""
        doc, console = _preprocessSpec(
            body,
            extraMeta="Remove Multiple Links: yes\nOpaque Elements: my-opaque",
        )
        self.assertEqual(console, "")
        with doc:
            pNormal = find("#normal", doc)
            inPre = find("#in-pre", doc)
            inCustom = find("#in-custom", doc)
            inAttr = find("#in-attr", doc)
            assert pNormal is not None and inPre is not None and inCustom is not None and inAttr is not None
            self.assertEqual(len(h.findByTag(pNormal, "a")), 1)
            self.assertEqual(len(h.findByTag(inPre, "a")), 2)
            self.assertEqual(len(h.findByTag(inCustom, "a")), 2)
            self.assertEqual(len(h.findByTag(inAttr, "a")), 2)


class TestBiblio(unittest.TestCase):
    """Covers biblio002 through biblio007."""

    def test_biblio_display_modes_and_default_overrides(self) -> None:
        # Covers biblio002, biblio003, biblio004, biblio005
        body = """
<p id=b1>[[RFC2119]]</p>
<p id=b2>[[RFC2119 inline]]</p>
<p id=b3>[[RFC2119 index]]</p>
<p id=b4>[[RFC2119 direct]]</p>
"""
        rfcUrl = "https://datatracker.ietf.org/doc/html/rfc2119"
        rfcTitle = "Key words for use in RFCs to Indicate Requirement Levels"
        cases = [
            ("", ("#biblio-rfc2119", "[RFC2119]")),
            ("Default Biblio Display: index", ("#biblio-rfc2119", "[RFC2119]")),
            ("Default Biblio Display: inline", (rfcUrl, rfcTitle)),
            ("Default Biblio Display: direct", (rfcUrl, "[RFC2119]")),
        ]
        for extraMeta, expectedDefault in cases:
            with self.subTest(default=extraMeta or "implicit"):
                doc, console = _preprocessSpec(body, extraMeta=extraMeta)
                self.assertEqual(console, "")
                with doc:
                    links = [find(f"#b{i} a", doc) for i in (1, 2, 3, 4)]
                    assert all(a is not None for a in links)
                    a1, a2, a3, a4 = links
                    assert a1 is not None and a2 is not None and a3 is not None and a4 is not None
                    self.assertEqual((a1.get("href"), a1.textContent()), expectedDefault)
                    self.assertEqual((a2.get("href"), a2.textContent()), (rfcUrl, rfcTitle))
                    self.assertIsNotNone(h.findFirstByTag(a2, "cite"))
                    self.assertEqual((a3.get("href"), a3.textContent()), ("#biblio-rfc2119", "[RFC2119]"))
                    self.assertEqual((a4.get("href"), a4.textContent()), (rfcUrl, "[RFC2119]"))

    def test_obsolete_biblio_and_inline_variations(self) -> None:
        # Covers biblio006 and biblio007
        body = """
<p id=obs1>[[dom-level-2-style]]</p>
<p id=obs2>[[dom-level-2-style obsolete]]</p>
<p id=obs3>[[dom-level-2-style]]</p>
<p id=nourl>[[JIS4051 inline]]</p>
<p id=custom-url>[[RFC2119 inline|custom text here]]</p>
<p id=custom-nourl>[[JIS4051 inline|custom text no url]]</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            aObs1 = find("#obs1 a", doc)
            aObs2 = find("#obs2 a", doc)
            aObs3 = find("#obs3 a", doc)
            aNoUrl = find("#nourl a", doc)
            aCustomUrl = find("#custom-url a", doc)
            aCustomNoUrl = find("#custom-nourl a", doc)
            assert (
                aObs1 is not None
                and aObs2 is not None
                and aObs3 is not None
                and aNoUrl is not None
                and aCustomUrl is not None
                and aCustomNoUrl is not None
            )
            # Non-obsolete ref resolves to replacement (DOM Standard); explicit obsolete keeps Level 2 Style
            self.assertEqual(aObs1.get("title"), "DOM Standard")
            self.assertIn("Level 2 Style", aObs2.get("title") or "")
            self.assertEqual(aObs3.get("title"), "DOM Standard")
            # Inline ref without URL falls back to #biblio-... anchor without crashing
            self.assertEqual(aNoUrl.get("href"), "#biblio-jis4051")
            self.assertIsNotNone(h.findFirstByTag(aNoUrl, "cite"))
            self.assertEqual(aCustomUrl.get("href"), "https://datatracker.ietf.org/doc/html/rfc2119")
            self.assertEqual(aCustomUrl.textContent(), "custom text here")
            self.assertEqual(aCustomNoUrl.get("href"), "#biblio-jis4051")
            self.assertEqual(aCustomNoUrl.textContent(), "custom text no url")
        self.assertEqual(console.count("Obsolete biblio ref: [DOM-Level-2-Style] is replaced by [DOM]."), 2)
        self.assertEqual(console.count("Obsolete biblio ref:"), 2)

    def test_biblio_alias_canonicalization(self) -> None:
        # Alias cited before base name: must record originalLinkText, report the conflict
        # on the base citation, avoid a 2-cycle in preferredBiblioNames, and stay stable
        # across repeated getBiblioRef() calls (including autolinks).
        body = """
<p id=b1>[[CSS21]]</p>
<p id=b2>[[CSS2]]</p>
<p id=b3>[[CSS21]]</p>
<p id=refs><a property spec=css2>z-index</a> <a property spec=css2>float</a></p>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(doc.refs.preferredBiblioNames, {"CSS2": "CSS21"})
        self.assertEqual(
            console.count(
                "The biblio refs [[CSS2]] and [[CSS21]] are both aliases of the same base reference [[CSS2]]. Please choose one name and use it consistently.",
            ),
            1,
        )
        self.assertNotIn("Multiple elements have the same id", console)
        with doc:
            for sel in ("#b1 a", "#b2 a", "#b3 a"):
                a = find(sel, doc)
                assert a is not None
                self.assertEqual(a.get("href"), "#biblio-css21")
            self.assertEqual(len(findAll("dt[id^=biblio-css2]", doc)), 1)
            self.assertIsNotNone(find("#biblio-css21", doc))
            self.assertIsNone(find("#biblio-css2", doc))
            self.assertEqual(
                [el.textContent() for el in findAll("ul.index a[data-link-type=biblio]", doc)],
                ["[CSS21]"],
            )
            self.assertEqual(
                [el.textContent() for el in findAll("ul.index ul li", doc)],
                ["float", "z-index"],
            )
            for _ in range(3):
                for key in ("css2", "css21"):
                    ref = doc.refs.getBiblioRef(key, quiet=True)
                    assert ref is not None
                    self.assertEqual(ref.linkText, "CSS21")
                    self.assertEqual(ref.originalLinkText, "CSS2")

        # Same alias cited repeatedly: zero errors, single bibliography entry.
        docSame, consoleSame = _preprocessSpec("<p id=b1>[[CSS21]]</p><p id=b2>[[CSS21]]</p>")
        self.assertEqual(consoleSame, "")
        self.assertEqual(docSame.refs.preferredBiblioNames, {"CSS2": "CSS21"})
        with docSame:
            self.assertEqual(len(findAll("dt[id^=biblio-css2]", docSame)), 1)
            for sel in ("#b1 a", "#b2 a"):
                a = find(sel, docSame)
                assert a is not None
                self.assertEqual(a.get("href"), "#biblio-css21")

        # Base name cited before alias: reports conflict with true base reference.
        docBaseFirst, consoleBaseFirst = _preprocessSpec("<p id=b1>[[CSS2]]</p><p id=b2>[[CSS21]]</p>")
        self.assertEqual(docBaseFirst.refs.preferredBiblioNames, {"CSS2": "CSS2"})
        self.assertEqual(
            consoleBaseFirst.count(
                "The biblio refs [[CSS21]] and [[CSS2]] are both aliases of the same base reference [[CSS2]]. Please choose one name and use it consistently.",
            ),
            1,
        )
        with docBaseFirst:
            self.assertEqual(len(findAll("dt[id^=biblio-css2]", docBaseFirst)), 1)
            self.assertIsNotNone(find("#biblio-css2", docBaseFirst))
            for sel in ("#b1 a", "#b2 a"):
                a = find(sel, docBaseFirst)
                assert a is not None
                self.assertEqual(a.get("href"), "#biblio-css2")

        # Two distinct aliases of the same base ref: reports the true base ref (not the first alias).
        bodyTwoAliases = """
<pre class=biblio>
{
    "HTTP-AUTH": { "aliasOf": "rfc9110" },
    "HTTP-SEMANTICS": { "aliasOf": "rfc9110" }
}
</pre>
<p id=b1>[[HTTP-AUTH]]</p>
<p id=b2>[[HTTP-SEMANTICS]]</p>
"""
        docTwo, consoleTwo = _preprocessSpec(bodyTwoAliases)
        self.assertEqual(docTwo.refs.preferredBiblioNames, {"rfc9110": "HTTP-AUTH"})
        self.assertEqual(
            consoleTwo.count(
                "The biblio refs [[HTTP-SEMANTICS]] and [[HTTP-AUTH]] are both aliases of the same base reference [[rfc9110]]. Please choose one name and use it consistently.",
            ),
            1,
        )
        self.assertNotIn("Multiple elements have the same id", consoleTwo)
        with docTwo:
            self.assertEqual(len(findAll("dt[id^=biblio-http]", docTwo)), 1)
            self.assertIsNotNone(find("#biblio-http-auth", docTwo))
            for sel in ("#b1 a", "#b2 a"):
                a = find(sel, docTwo)
                assert a is not None
                self.assertEqual(a.get("href"), "#biblio-http-auth")


class TestSectionLinks(unittest.TestCase):
    """Covers section-links002 and section-links003."""

    def test_section_links_with_nested_dfn_multiline_title_and_cross_spec(self) -> None:
        body = """
<h2 id="a">Section <dfn export>dfn</dfn></h2>

<p id=p1><a section href="#b"></a> [[#b]]</p>

<h2 id="b">Section B</h2>

<p id=p2><a section href="#a"></a> [[#a]]</p>

<h2 id="c">
  Longer titles look nicer like this
</h2>

<p id=p3><a section href="#c"></a> [[#c]] Inside a sentence, [[#c]] works.</p>

<p id=cross>[[css-flexbox-1#intro]] [[css-flexbox-1#contents]]</p>

<p id=bad-cross>[[RFC6265#section-5.4]]</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            p1 = find("#p1", doc)
            p2 = find("#p2", doc)
            p3 = find("#p3", doc)
            pCross = find("#cross", doc)
            assert p1 is not None and p2 is not None and p3 is not None and pCross is not None
            self.assertEqual([a.textContent() for a in h.findByTag(p1, "a")], ["§\u202f2 Section B"] * 2)
            # Heading containing <dfn> produces plain text without cloning the <dfn> element
            p2Links = h.findByTag(p2, "a")
            self.assertEqual([a.textContent() for a in p2Links], ["§\u202f1 Section dfn"] * 2)
            self.assertEqual(h.findByTag(p2, "dfn"), [])
            # Multiline heading title is whitespace-normalized
            self.assertEqual(
                [a.textContent() for a in h.findByTag(p3, "a")],
                ["§\u202f3 Longer titles look nicer like this"] * 3,
            )
            # Cross-spec section link + alternateId (#contents -> #toc)
            crossLinks = h.findByTag(pCross, "a")
            self.assertEqual(
                [a.get("href") for a in crossLinks],
                ["https://drafts.csswg.org/css-flexbox-1/#intro", "https://drafts.csswg.org/css-flexbox-1/#toc"],
            )
            self.assertIn("Introduction", crossLinks[0].textContent())
            self.assertIn("Table of Contents", crossLinks[1].textContent())
        self.assertIn("Couldn't find section '#section-5.4' in spec 'rfc6265'", console)

    def test_cross_spec_section_links_resolve_specref_aliases_via_webref(self) -> None:
        # Regression test for issue #671: SpecRef aliases (e.g. SELECTORS4 -> selectors-4)
        # must resolve through WebRef heading data so section links get validated, titled,
        # and fall back to ED when an anchor is absent from the TR snapshot.
        bodyCurrent = """
<p id=alias>[[SELECTORS4#data-model]]</p>
<p id=missing>[[SELECTORS4#nonexistent-section]]</p>
<p id=dated>[[SELECTORS4-20130502#data-model]]</p>
<p id=nourl>[[JIS4051#sec]]</p>
"""
        doc, console = _preprocessSpec(bodyCurrent)
        with doc:
            aAlias = find("#alias a", doc)
            assert aAlias is not None
            self.assertEqual(aAlias.get("href"), "https://drafts.csswg.org/selectors-4/#data-model")
            self.assertEqual(aAlias.textContent(), "Selectors 4 §\u202f3.2 Data Model")
            self.assertIsNotNone(h.findFirstByTag(aAlias, "cite"))
            self.assertIsNone(find("#missing a", doc))
            # Dated snapshots stay on SpecRef rather than jumping to the undated WebRef spec.
            aDated = find("#dated a", doc)
            assert aDated is not None
            self.assertEqual(aDated.get("href"), "https://www.w3.org/TR/2013/WD-selectors4-20130502/#data-model")
            self.assertIsNone(find("#nourl a", doc))
        self.assertIn("Couldn't find section '#nonexistent-section' in spec 'selectors-4'.", console)
        self.assertIn(
            "Can't generate a cross-spec section ref for 'jis4051', because the biblio entry has no url.",
            console,
        )

        # In snapshot (TR) mode, an alias referencing an ED-only heading must fall back to the ED
        # URL (via WebRef) rather than producing a broken TR link — even when the alias was
        # already cited as a biblio link (mutating `bib.linkText` and setting `bib.originalLinkText`).
        bodySnapshot = """
<p id=bib>[[SELECTORS4]]</p>
<p id=both>[[SELECTORS4#data-model]]</p>
<p id=edonly>[[SELECTORS4#synthetic-ed-only]]</p>
"""
        snapBuf = io.StringIO()
        with (
            m.newMessageState(fh=snapBuf, printMode="plain", dieOn="nothing", printOn="everything"),
            Spec(
                inputSource=InputSource.StringInputSource(
                    BASE_METADATA.format(extra="Default Ref Status: snapshot") + "\n" + bodySnapshot,
                    sourceName="<unit-test>",
                ),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            ) as docSnap,
        ):
            docSnap.assembleDocument()
            docSnap.refs.fetchHeadings("selectors-4").data["#synthetic-ed-only"] = {
                "current": {
                    "number": "99",
                    "spec": "Selectors 4",
                    "text": "ED Only",
                    "url": "https://drafts.csswg.org/selectors-4/#synthetic-ed-only",
                },
            }
            docSnap.processDocument()
            self.assertEqual(snapBuf.getvalue(), "")
            aBoth = find("#both a", docSnap)
            aEdOnly = find("#edonly a", docSnap)
            assert aBoth is not None and aEdOnly is not None
            self.assertEqual(aBoth.get("href"), "https://www.w3.org/TR/selectors-4/#data-model")
            self.assertEqual(aEdOnly.get("href"), "https://drafts.csswg.org/selectors-4/#synthetic-ed-only")
            self.assertEqual(aEdOnly.textContent(), "Selectors 4 §\u202f99 ED Only")
            self.assertIsNotNone(h.findFirstByTag(aEdOnly, "cite"))
            # Single bibliography entry using the author's chosen alias key.
            self.assertEqual(len(findAll("dt[id^=biblio-selectors]", docSnap)), 1)
            self.assertIsNotNone(find("#biblio-selectors4", docSnap))

        # Obsolete biblio refs used in section links emit the obsoletion warning once (not twice)
        # and resolve through WebRef when the replacement spec is in WebRef.
        bodyObs = """
<pre class=biblio>
{
    "OLD-DOM": { "title": "Old DOM", "href": "https://example.com/old-dom/", "obsoletedBy": ["dom"] },
    "OLD-RFC": { "title": "Old RFC", "href": "https://example.com/old-rfc/", "obsoletedBy": ["rfc2119"] }
}
</pre>
<p id=obs-dom>[[OLD-DOM#nodes]]</p>
<p id=obs-rfc>[[OLD-RFC#section-1]]</p>
"""
        docObs, consoleObs = _preprocessSpec(bodyObs)
        with docObs:
            aObsDom = find("#obs-dom a", docObs)
            aObsRfc = find("#obs-rfc a", docObs)
            assert aObsDom is not None and aObsRfc is not None
            self.assertEqual(aObsDom.get("href"), "https://dom.spec.whatwg.org/#nodes")
            self.assertEqual(aObsDom.textContent(), "DOM §\u202f4 Nodes")
            self.assertEqual(aObsRfc.get("href"), "https://datatracker.ietf.org/doc/html/rfc2119#section-1")
        self.assertEqual(consoleObs.count("Obsolete biblio ref: [OLD-DOM] is replaced by [DOM]."), 1)
        self.assertEqual(consoleObs.count("Obsolete biblio ref: [OLD-RFC] is replaced by [rfc2119]."), 1)

    def test_section_link_accepts_bang_prefix(self) -> None:
        # Regression test for #1165: `[[!spec#section]]` (and multipage forms) silently accept
        # the leading `!` prefix just like `[[spec#section]]`.
        body = """
<h2 id="local-sec">Local Section</h2>
<p id=norm>[[!css-flexbox-1#intro]] and [[!css-flexbox-1#intro|custom text]]</p>
<p id=multi>[[!html/browsers#browsers]]</p>
<div class=note><p id=inform>[[!css-flexbox-1#intro]]</p></div>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            normLinks = findAll("#norm a", doc)
            self.assertEqual(
                [a.get("href") for a in normLinks],
                ["https://drafts.csswg.org/css-flexbox-1/#intro"] * 2,
            )
            self.assertIn("Introduction", normLinks[0].textContent())
            self.assertEqual(normLinks[1].textContent(), "custom text")

            multiLink = find("#multi a", doc)
            assert multiLink is not None
            self.assertTrue((multiLink.get("href") or "").endswith("/browsers.html#browsers"))

            informLink = find("#inform a", doc)
            assert informLink is not None
            self.assertEqual(informLink.get("href"), "https://drafts.csswg.org/css-flexbox-1/#intro")

        # Page-only multipage form `[[!spec/page]]` also parses with the `!` prefix stripped.
        pageEl = h.buildFragment(h.initialDocumentParse("[[!html/browsers]]", h.ParseConfig(biblio=True)))
        span = h.findFirstByTag(pageEl, "span")
        assert span is not None
        self.assertEqual(span.get("bs-link-spec"), "html")
        self.assertEqual(span.get("bs-spec-section"), "/browsers#")

        # `!` without a spec name (`[[!#local-sec]]`) is not a valid section link.
        _, badConsole = _preprocessSpec("<h2 id=local-sec>Local</h2>\n<p>[[!#local-sec]]</p>")
        self.assertIn("Saw a [[ opening a biblio or section autolink", badConsole)

    def test_section_link_display_modifiers(self) -> None:
        # Regression test for #2570: `section` and `title` modifiers on local and cross-spec section links.
        body = """
<h2 id="local-sec">Local Section</h2>
<h2 id="unnum" class="no-num">Unnumbered Heading</h2>

<p id=local>
[[#local-sec]]
[[#local-sec section]]
[[#local-sec title]]
<a section data-section-display="title" href="#local-sec"></a>
[[#local-sec title|custom local]]
</p>
<p id=local-unnum>[[#unnum]] [[#unnum section]] [[#unnum title]]</p>
<p id=webref>
[[css-flexbox-1#intro]]
[[css-flexbox-1#intro section]]
[[css-flexbox-1#intro title]]
[[!css-flexbox-1#intro title]]
[[css-flexbox-1#intro title|custom text]]
</p>
<p id=webref-unnum>[[css-flexbox-1#contents section]] [[css-flexbox-1#contents title]]</p>
<p id=specref>
[[SELECTORS4-20130502#data-model]]
[[SELECTORS4-20130502#data-model section]]
[[SELECTORS4-20130502#data-model title]]
</p>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            localLinks = findAll("#local a", doc)
            self.assertEqual(
                [a.textContent() for a in localLinks],
                [
                    "§\u202f1 Local Section",
                    "§\u202f1 Local Section",
                    "Local Section",
                    "Local Section",
                    "custom local",
                ],
            )
            self.assertEqual(
                [a.textContent() for a in findAll("#local-unnum a", doc)],
                ["Unnumbered Heading"] * 3,
            )

            webrefLinks = findAll("#webref a", doc)
            self.assertEqual(
                [a.get("href") for a in webrefLinks],
                ["https://drafts.csswg.org/css-flexbox-1/#intro"] * 5,
            )
            self.assertEqual(
                [a.textContent() for a in webrefLinks],
                [
                    "CSS Flexbox 1 §\u202f1 Introduction",
                    "§\u202f1 Introduction",
                    "Introduction",
                    "Introduction",
                    "custom text",
                ],
            )
            self.assertIsNotNone(h.findFirstByTag(webrefLinks[0], "cite"))
            self.assertIsNone(h.findFirstByTag(webrefLinks[1], "cite"))
            self.assertIsNone(h.findFirstByTag(webrefLinks[2], "cite"))

            webrefUnnumLinks = findAll("#webref-unnum a", doc)
            self.assertEqual(
                [a.textContent() for a in webrefUnnumLinks],
                ["§\u202fTable of Contents", "Table of Contents"],
            )

            specrefLinks = findAll("#specref a", doc)
            self.assertEqual(
                [a.get("href") for a in specrefLinks],
                ["https://www.w3.org/TR/2013/WD-selectors4-20130502/#data-model"] * 3,
            )
            self.assertEqual(
                [a.textContent() for a in specrefLinks],
                [
                    "Selectors Level 4 §\u202fdata-model",
                    "§\u202fdata-model",
                    "§\u202fdata-model",
                ],
            )

        # Page-only multipage form preserves the display modifier.
        pageEl = h.buildFragment(h.initialDocumentParse("[[html/browsers title]]", h.ParseConfig(biblio=True)))
        span = h.findFirstByTag(pageEl, "span")
        assert span is not None
        self.assertEqual(span.get("bs-link-spec"), "html")
        self.assertEqual(span.get("bs-spec-section"), "/browsers#")
        self.assertEqual(span.get("bs-section-display"), "title")

        # Duplicate modifiers fail cleanly without a duplicate generic parse error.
        _, dupConsole = _preprocessSpec(
            "<h2 id=local-sec>Local</h2>\n<p>[[css-flexbox-1#intro section title]] [[#local-sec title title]]</p>",
        )
        self.assertIn("contains multiple section/title keywords", dupConsole)
        self.assertNotIn("Saw a [[ opening a biblio or section autolink", dupConsole)

        # Unknown modifiers emit a specific fatal error without a duplicate generic parse error.
        _, unknownConsole = _preprocessSpec(
            "<h2 id=local-sec>Local</h2>\n<p>[[css-flexbox-1#intro bogus]] [[#local-sec no-spec]]</p>",
        )
        self.assertIn(
            "Section shorthand [[css-flexbox-1#intro bogus]] contains unknown modifier 'bogus'.",
            unknownConsole,
        )
        self.assertIn(
            "Section shorthand [[#local-sec no-spec]] contains unknown modifier 'no-spec'.",
            unknownConsole,
        )
        self.assertNotIn("Saw a [[ opening a biblio or section autolink", unknownConsole)

    def test_local_section_links_extended_targets(self) -> None:
        # Issue #796: local section links to list items, examples, issues, figures, and figure.table tables.
        body = """
<div data-fill-with="issues-index"></div>

<div algorithm="first-algo">
  <ol start="5">
    <li id="s5">five</li>
    <li>six
      <ol>
        <li>a</li>
        <li value="3" id="s6-3">b</li>
        <li id="s6-4">c</li>
      </ol>
      <dl class="switch">
        <dt>case</dt>
        <dd><ol><li id="s6-1">d</li></ol></dd>
      </dl>
    </li>
  </ol>
  <ol reversed>
    <li id="r3">three</li>
    <li value="10" id="r10">ten</li>
    <li id="r9">nine</li>
  </ol>
</div>

<h2 id="algo-h" algorithm>Heading Algo</h2>
<ol>
  <li id="hs1">one</li>
</ol>

<h2 id="plain-h">Plain Section</h2>
<ol>
  <li id="i1">one</li>
  <li>two
    <ol><li id="i2-1">sub</li></ol>
    <div algorithm="nested-div-algo"><ol><li id="nd1">inner</li></ol></div>
    <ol algorithm="nested-ol-algo"><li id="no1">inner</li></ol>
  </li>
</ol>

1. {#md-item} Markdown item

<ul><li id="ul-li">bullet</li></ul>

<div class="example" id="ex1">one</div>
<div class="example" id="ex-heading" heading="Custom">two (no-marker)</div>
<div class="example" id="ex-ignored" ignore>three (ignored)</div>
<div class="invalid example" id="ex4">four</div>
<figure class="example" id="ex5">five (no figcaption)</figure>

<div class="issue" id="iss1">one</div>
<div class="issue no-marker" id="iss-nm">two</div>
<div class="issue" id="iss3">three</div>

<figure id="fig-nocap"><p>no caption</p></figure>
<figure id="fig1"><p>img</p><figcaption>First
  figure   caption</figcaption></figure>
<div class="figure"><p class="caption">legacy</p></div>
<figure class="table" id="tbl-fig1">
  <table id="tbl1"><tr><td>a</td></tr></table>
  <figcaption id="tbl-cap1">First table</figcaption>
</figure>
<figure><p>img</p><figcaption id="fig-cap3">Third figure</figcaption></figure>
<figure id="fig-nm"><figcaption class="no-marker">Unmarked caption</figcaption></figure>
<figure id="fig5"><figcaption>Fifth figure</figcaption></figure>

<p id="steps">
[[#s5]] [[#s6-3]] [[#s6-4]] [[#s6-1]] [[#r3]] [[#r10]] [[#r9]]
[[#hs1]] [[#i1]] [[#i2-1]] [[#nd1]] [[#no1]] [[#md-item]] [[#s5 section]]
</p>
<p id="boxes">
[[#ex1]] <a section href="#ex4"></a> <a href="#ex5"></a>
[[#iss1]] [[#iss3]]
</p>
<p id="figs">
[[#fig1]] [[#fig1 title]] [[#tbl-fig1]] [[#tbl1]] [[#tbl-cap1]] [[#tbl1 title]]
[[#fig-cap3]] [[#fig-nm title]] [[#fig5]]
</p>
<p id="custom">
[[#ul-li|that bullet]] [[#fig-nocap|that picture]] [[#ex-heading|custom ex]] [[#iss-nm|custom issue]]
</p>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            self.assertEqual(
                [a.textContent() for a in findAll("#steps a", doc)],
                [
                    "step 5",
                    "step 6.3",
                    "step 6.4",
                    "step 6.1",
                    "step 3",
                    "step 10",
                    "step 9",
                    "step 1",
                    "item 1",
                    "item 2.1",
                    "step 1",
                    "step 1",
                    "item 1",
                    "step 5",
                ],
            )
            self.assertEqual(
                [a.textContent() for a in findAll("#boxes a", doc)],
                ["Example 1", "Example 4", "Example 5", "Issue 1", "Issue 3"],
            )
            self.assertEqual(
                [a.textContent() for a in findAll("#figs a", doc)],
                [
                    "Figure 1",
                    "First figure caption",
                    "Table 1",
                    "Table 1",
                    "Table 1",
                    "First table",
                    "Figure 3",
                    "Unmarked caption",
                    "Figure 5",
                ],
            )
            self.assertEqual(
                [a.textContent() for a in findAll("#custom a", doc)],
                ["that bullet", "that picture", "custom ex", "custom issue"],
            )
            self.assertNotIn("bs-issues-index", h.outerHTML(doc.body, literal=True))

        # Custom Issue Class is respected.
        customDoc, customConsole = _preprocessSpec(
            '<div class="todo" id="t1">x</div>\n<p id="r">[[#t1]]</p>',
            extraMeta="Issue Class: todo",
        )
        self.assertEqual(customConsole, "")
        with customDoc:
            self.assertEqual([a.textContent() for a in findAll("#r a", customDoc)], ["Issue 1"])

        # List items starting with <b> or <strong> (directly or in a leading <p>) support `title`.
        titledBody = """
<div algorithm="flex-like">
  <ol>
    <li id="t-b"><b>Remove irrelevant boxes:</b> details</li>
    <li id="t-strong">
      <strong>Determine the <dfn export>available
        space</dfn>.</strong> For each dimension...
    </li>
    <li id="t-plain"><strong>Determine the used flex factor</strong>.</li>
    <li id="t-ellipsis"><b>Wait...</b> more</li>
    <li id="t-p"><p><b>In paragraph :</b> body</p></li>
  </ol>
</div>

1. {#t-md} **Markdown title.** body

<ul><li id="t-ul"><b>Bullet title:</b> body</li></ul>

<p id="titles">
[[#t-b]] [[#t-b title]] [[#t-strong title]] [[#t-plain title]]
[[#t-ellipsis title]] [[#t-p title]] [[#t-md title]] [[#t-ul title]]
</p>
"""
        titledDoc, titledConsole = _preprocessSpec(titledBody, extraMeta="Markup Shorthands: markdown yes")
        self.assertEqual(titledConsole, "")
        with titledDoc:
            self.assertEqual(
                [a.textContent() for a in findAll("#titles a", titledDoc)],
                [
                    "step 1",
                    "Remove irrelevant boxes",
                    "Determine the available space",
                    "Determine the used flex factor",
                    "Wait...",
                    "In paragraph",
                    "Markdown title",
                    "Bullet title",
                ],
            )

    def test_local_section_links_extended_errors(self) -> None:
        body = """
<ol>
  <li id="li1">one</li>
  <li id="li-late">intro <b>late</b></li>
  <li id="li-p-late"><p>intro <b>late</b></p></li>
  <li id="li-span"><span>x</span><b>late</b></li>
  <li id="li-empty-b"><b>:</b></li>
</ol>
<ul><li id="ul-li">bullet</li></ul>
<div class="example" id="ex1">one</div>
<div class="example" id="ex-heading" heading="Custom">two</div>
<div class="example" id="ex-ignored" ignore>three</div>
<div class="issue" id="iss1">one</div>
<div class="issue no-marker" id="iss-nm">two</div>
<div class="note" id="note1">note</div>
<div id="plain">plain</div>
<table id="bare-tbl"><tr><td>a</td></tr></table>
<figure id="fig-nocap"><figure><figcaption>inner</figcaption></figure></figure>
<figure class="table"><table id="tbl-nocap"><tr><td>a</td></tr></table></figure>
<figure id="fig-nm"><figcaption class="no-marker">cap</figcaption></figure>
<figure id="fig-empty"><figcaption>   </figcaption></figure>

<p>
[[#ul-li]]
[[#fig-nocap]]
[[#tbl-nocap]]
[[#fig-nm]]
[[#fig-empty title]]
[[#ex-heading]]
[[#iss-nm]]
[[#li1 title]]
[[#li-late title]]
[[#li-p-late title]]
[[#li-span title]]
[[#li-empty-b title]]
[[#ex1 title]]
[[#iss1 title]]
[[#note1]]
[[#bare-tbl]]
[[#plain]]
[[#ex-ignored]]
<a href="#plain"></a>
</p>
"""
        _, console = _preprocessSpec(body)
        for expected in (
            "#ul-li, but the <li> isn't in an <ol>",
            "#fig-nocap, but the <figure> has no <figcaption>",
            "#tbl-nocap, but its enclosing <figure class=table> has no <figcaption>",
            "#fig-nm, but its <figcaption> has 'no-marker'",
            "#fig-empty used the 'title' modifier, but its <figcaption> is empty",
            "#ex-heading, but it has 'no-marker'",
            "#iss-nm, but it has 'no-marker'",
            "#li1 used the 'title' modifier, but the <li> doesn't start with a non-empty <b> or <strong>.",
            "#li-late used the 'title' modifier, but the <li> doesn't start with a non-empty <b> or <strong>.",
            "#li-p-late used the 'title' modifier, but the <li> doesn't start with a non-empty <b> or <strong>.",
            "#li-span used the 'title' modifier, but the <li> doesn't start with a non-empty <b> or <strong>.",
            "#li-empty-b used the 'title' modifier, but the <li> doesn't start with a non-empty <b> or <strong>.",
            "#ex1 used the 'title' modifier, but examples don't have a title",
            "#iss1 used the 'title' modifier, but issues don't have a title",
            "Couldn't find target document section note1.",
            "Couldn't find target document section bare-tbl.",
            "Couldn't find target document section plain.",
            "Couldn't find target document section ex-ignored.",
            "target isn't a heading, ordered list item, example, issue, figure, or table.",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, console)


if __name__ == "__main__":
    unittest.main()
