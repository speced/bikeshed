from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from bikeshed import InputSource, Spec, datablocks, h, retrieve
from bikeshed import messages as m
from bikeshed.highlight.grammarmanager import (
    LANGUAGE_ALIASES,
    HighlightGrammarManager,
    parseGrammarText,
)
from tests.unit.dom_selectors import find, findAll

BASE_METADATA = """<pre class=metadata>
Title: Feature Unit Test
Group: test
Shortname: feat-test
Level: 1
Status: LS
ED: http://example.com/feat-test
Abstract: Testing IDL, CDDL, highlighting, and pre blocks.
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


class TestIdlProcessing(unittest.TestCase):
    """Covers idl002 through idl012."""

    def test_idl_highlight_only_vs_example_vs_script_type_idl(self) -> None:
        # Covers idl002
        body = """
<pre id=p1 highlight=idl>
interface Foo {
\t<b>readonly</b> attribute DOMString bar;
};
</pre>

<pre id=p2 class=lang-idl>
interface Foo {
\t<b>readonly</b> attribute DOMString bar;
};
</pre>

<div class=example>
\t<pre id=p3 class="idl">
\tinterface Foo {
\t\t<b>readonly</b> attribute DOMString bar;
\t};
\t</pre>
</div>

<script type=idl>
[Exposed=Window]
interface Foo {
\treadonly attribute Promise<DOMString> bar;
\tlong baz((short or boolean) qux1, DOMString? qux2, optional boolean qux3);
};
</script>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            for pid in ("p1", "p2", "p3"):
                pre = find(f"#{pid}", doc)
                assert pre is not None
                self.assertEqual(pre.get("data-language"), "webidl")
                # Highlight-only and example blocks do NOT create <dfn> elements
                self.assertEqual(h.findByTag(pre, "dfn"), [])
            # <script type=idl> turns into a <pre class="def highlight idl"> with real dfns
            dfns = h.findByTag(doc, "dfn")
            dfnNames = {d.textContent() for d in dfns}
            self.assertTrue({"Foo", "bar", "baz", "qux1", "qux2", "qux3"} <= dfnNames)

    def test_script_type_idl_dedents_identically_to_xmp(self) -> None:
        # Regression test for #2385: indented `<script type=idl>` must dedent and expand tabs
        # identically to `<xmp class=idl>`, preserve exact error line numbers across leading blank lines,
        # and leave ordinary `<script>` elements untouched.
        body = """
\t<xmp id=xmp-idl class=idl>
\t\t[Exposed=Window]
\t\tinterface FromXmp {
\t\t\tPromise<any> doThing(optional long count = 0);
\t\t};

\t\tcallback XmpCb = Promise<any> ();
\t</xmp>

\t<script id=script-idl type=idl>
\t\t[Exposed=Window]
\t\tinterface FromScript {
\t\t\tPromise<any> doThing(optional long count = 0);
\t\t};

\t\tcallback ScriptCb = Promise<any> ();
\t</script>

<div class=example>
\t<script id=example-script-idl type=idl>
\t\tinterface ExampleOnly {
\t\t\treadonly attribute DOMString label;
\t\t};
\t</script>
</div>

<script id=plain-script type="text/javascript">
\t\tconst x = 1;
</script>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            xmpPre = find("#xmp-idl", doc)
            scriptPre = find("#script-idl", doc)
            examplePre = find("#example-script-idl", doc)
            plainScript = find("#plain-script", doc)
            assert xmpPre is not None and scriptPre is not None and examplePre is not None and plainScript is not None

            self.assertEqual(scriptPre.tag, "pre")
            self.assertIsNone(scriptPre.get("type"))
            self.assertEqual(
                scriptPre.textContent().replace("FromScript", "FromXmp").replace("ScriptCb", "XmpCb"),
                xmpPre.textContent(),
            )
            self.assertNotIn("\t", scriptPre.textContent())
            self.assertEqual(
                examplePre.textContent(),
                "interface ExampleOnly {\n  readonly attribute DOMString label;\n};\n",
            )
            self.assertEqual(h.findByTag(examplePre, "dfn"), [])
            # Ordinary `<script>` stays raw and un-dedented.
            self.assertEqual(plainScript.tag, "script")
            self.assertIn("\t\tconst x = 1;", plainScript.textContent())

        # Leading blank lines stripped by dedenting still report exact source line numbers on errors.
        errBody = """
\t<script id=err-script type=idl>

\t\tinterface ErrIface {
\t\t\tattribute MissingType42 bad;
\t\t};
\t</script>
"""
        docErr, consoleErr = _preprocessSpec(errBody)
        with docErr:
            errPre = find("#err-script", docErr)
            assert errPre is not None
            base = h.parseLineNumber(errPre)
            assert base is not None
            self.assertIn(f"LINE {base + 3}: No 'idl-name' refs found for 'MissingType42'.", consoleErr)

    def test_script_type_cddl_and_datablock_conflict_error(self) -> None:
        # `<script type=cddl>` rewrites to `<pre class=cddl>` and dedents identically to `<xmp class=cddl>`.
        body = """
\t<xmp id=xmp-cddl class=cddl>
\t\txmp-item = {
\t\t\tfield: text,
\t\t}
\t</xmp>

\t<script id=script-cddl type=cddl>
\t\tscript-item = {
\t\t\tfield: text,
\t\t}
\t</script>

<div class=example>
\t<script id=example-cddl type=cddl>
\t\texample-item = {
\t\t\tname: text,
\t\t}
\t</script>
</div>

<p id=links>{^script-item^} and {^script-item/field^}</p>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            xmpPre = find("#xmp-cddl", doc)
            scriptPre = find("#script-cddl", doc)
            examplePre = find("#example-cddl", doc)
            assert xmpPre is not None and scriptPre is not None and examplePre is not None

            self.assertEqual(scriptPre.tag, "pre")
            self.assertIsNone(scriptPre.get("type"))
            self.assertEqual(
                scriptPre.textContent().replace("script-item", "xmp-item"),
                xmpPre.textContent(),
            )
            self.assertNotIn("\t", scriptPre.textContent())
            self.assertEqual(examplePre.textContent(), "example-item = {\n  name: text,\n}\n")
            self.assertEqual(h.findByTag(examplePre, "dfn"), [])

            pLinks = find("#links", doc)
            assert pLinks is not None
            self.assertEqual(
                [a.get("href") for a in h.findByTag(pLinks, "a")],
                ["#cddl-type-script-item", "#cddl-key-script-item-field"],
            )

        # Combining `type=idl` or `type=cddl` with a datablock class on `<script>` is a fatal error.
        conflictBody = """
<script type=idl class=anchors>
interface Bad {};
</script>
<script type=cddl class=propdef>
bad-item = text
</script>
"""
        _, conflictConsole = _preprocessSpec(conflictBody)
        self.assertIn("Found both type='idl' and datablock class 'anchors' on <script>", conflictConsole)
        self.assertIn("Found both type='cddl' and datablock class 'propdef' on <script>", conflictConsole)

    def test_xmp_idl_unknown_type_and_namespace_case_sensitivity(self) -> None:
        # Covers idl003
        body = """
<xmp class=idl>
enum BarEnum { "", "bar" };
interface Foo {
\tattribute DOMString foo;
\tattribute BarEnum bar;
\tattribute DOMString _or;
\tPromise<any> get(int a);
};
</xmp>
<pre class="argumentdef" for="Foo/get(a)">
  a: An argument.
</pre>

<p id=links>{{Foo}}, {{foo}}, {{or}}, {{_or}}</p>

<xmp class=idl>
namespace FooNamespace {};
</xmp>

<p id=ns>{{FooNamespace}}, {{foonamespace}}</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pLinks = find("#links", doc)
            assert pLinks is not None
            hrefs = [a.get("href") for a in h.findByTag(pLinks, "a")]
            self.assertEqual(hrefs, ["#foo", "#dom-foo-foo", "#dom-foo-or", "#dom-foo-or"])
            pNs = find("#ns", doc)
            assert pNs is not None
            nsLinks = h.findByTag(pNs, "a")
            self.assertEqual(len(nsLinks), 1)
            self.assertEqual(nsLinks[0].get("href"), "#namespacedef-foonamespace")
            self.assertEqual(len(h.findByClass(pNs, "link-error")), 1)
        self.assertIn("No 'idl-name' refs found for 'int'.", console)
        self.assertIn("No 'idl' refs found for 'foonamespace'.", console)

    def test_idl_code_wrapping_rules(self) -> None:
        # Covers idl004
        body = """
<h2 interface id=h-iface>this shouldn't have a code</h2>

<dfn interface id=d1>this should have one code</dfn>

<dfn interface id=d2><code>this one already has a code</code></dfn>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: unmatched-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            hIface = find("#h-iface", doc)
            d1 = find("#d1", doc)
            d2 = find("#d2", doc)
            assert hIface is not None and d1 is not None and d2 is not None
            self.assertEqual(h.findByTag(hIface, "code"), [])
            self.assertEqual(len(h.findByTag(d1, "code")), 1)
            self.assertEqual(len(h.findByTag(d2, "code")), 1)

    def test_idl_constructors_and_ambiguous_baz(self) -> None:
        # Covers idl005
        body = """
<pre class=idl>
interface Foo {
\tconstructor(long bar, optional DOMString baz);
\tboolean method(long bar, optional DOMString baz);
\tattribute short baz;
};
</pre>

<p id=ctors>{{Foo()}}, {{Foo/Foo()}}, {{constructor()}}, {{Foo/constructor()}}</p>
<p id=ctorarg>{{Foo()/baz}}</p>
<p id=ambig>{{baz}}</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pCtors = find("#ctors", doc)
            assert pCtors is not None
            ctorLinks = h.findByTag(pCtors, "a")
            self.assertEqual([a.get("href") for a in ctorLinks], ["#dom-foo-foo"] * 4)
            pCtorArg = find("#ctorarg", doc)
            assert pCtorArg is not None
            self.assertEqual([a.get("href") for a in h.findByTag(pCtorArg, "a")], ["#dom-foo-foo-bar-baz-baz"])
        self.assertNotIn("No 'idl' refs found for 'baz'.", console)
        self.assertIn("Multiple possible 'idl' local refs for 'baz'.", console)

    def test_idl_multiple_constructors_and_overloads_with_manual_dfns(self) -> None:
        # Regression test for issue #99: no-arg / all-optional constructors and methods must not
        # link to another overload's manual <dfn>, and dedupIDs must keep local Ref URLs in sync
        # while preferring distinct bs-alternate-ids over circled-digit suffixes.
        body = """
<pre class=idl>
[Exposed=Window]
interface Foo {
  constructor();
  constructor(DOMString bar);
  constructor(long baz);
};

[Exposed=Window]
interface MultiManual {
  constructor();
  constructor(DOMString a);
  constructor(long b);
};

[Exposed=Window]
interface NoArgManual {
  constructor();
  constructor(DOMString a);
  constructor(long b);
};

[Exposed=Window]
interface ReversedCtors {
  constructor(DOMString a);
  constructor();
};

[Exposed=Window]
interface OptOverload {
  constructor(optional DOMString a);
  constructor(long x, long y);
};

[Exposed=Window]
interface OverloadedMethod {
  undefined act();
  undefined act(DOMString bar);
  undefined act(long baz);
};

[Exposed=Window,
 LegacyFactoryFunction=Make(),
 LegacyFactoryFunction=Make(long w),
 LegacyFactoryFunction=Make(long w, long h)]
interface FactoryHost {};
</pre>

<pre class=idl>
[Exposed=Window]
interface IndirectCtor {
  <span>constructor</span>();
  constructor(DOMString bar);
  constructor(long baz);
};
</pre>

<dfn constructor for=Foo>Foo(bar)</dfn>
<dfn constructor for=MultiManual>MultiManual(a)</dfn>
<dfn constructor for=MultiManual>MultiManual(b)</dfn>
<dfn constructor for=NoArgManual>NoArgManual()</dfn>
<dfn constructor for=OptOverload>OptOverload(x, y)</dfn>
<dfn method for=OverloadedMethod>act(bar)</dfn>
<dfn constructor for=FactoryHost>Make(w)</dfn>
<dfn constructor for=IndirectCtor>IndirectCtor(bar)</dfn>

<p id=foo-links>{{Foo()}}, {{Foo(bar)}}, {{Foo(baz)}}, {{Foo/constructor()}}, {{Foo/constructor(bar)}}, {{Foo/constructor(baz)}}</p>
<p id=multi-links>{{MultiManual()}}, {{MultiManual(a)}}, {{MultiManual(b)}}</p>
<p id=noarg-links>{{NoArgManual()}}, {{NoArgManual(a)}}, {{NoArgManual(b)}}</p>
<p id=rev-links>{{ReversedCtors()}}, {{ReversedCtors(a)}}</p>
<p id=opt-links>{{OptOverload()}}, {{OptOverload(a)}}, {{OptOverload(x, y)}}</p>
<p id=meth-links>{{OverloadedMethod/act()}}, {{OverloadedMethod/act(bar)}}, {{OverloadedMethod/act(baz)}}</p>
<p id=factory-links>{{Make()}}, {{Make(w)}}, {{Make(w, h)}}</p>
<p id=indirect-links>{{IndirectCtor()}}, {{IndirectCtor(bar)}}, {{IndirectCtor(baz)}}</p>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            expectedLinks = {
                "#foo-links": [
                    "#dom-foo-foo",
                    "#dom-foo-foo-bar",
                    "#dom-foo-foo-baz",
                    "#dom-foo-foo",
                    "#dom-foo-foo-bar",
                    "#dom-foo-foo-baz",
                ],
                "#multi-links": [
                    "#dom-multimanual-multimanual",
                    "#dom-multimanual-multimanual-a",
                    "#dom-multimanual-multimanual-b",
                ],
                "#noarg-links": [
                    "#dom-noargmanual-noargmanual",
                    "#dom-noargmanual-noargmanual-a",
                    "#dom-noargmanual-noargmanual-b",
                ],
                "#rev-links": ["#dom-reversedctors-reversedctors", "#dom-reversedctors-reversedctors-a"],
                "#opt-links": [
                    "#dom-optoverload-optoverload",
                    "#dom-optoverload-optoverload",
                    "#dom-optoverload-optoverload-x-y",
                ],
                "#meth-links": [
                    "#dom-overloadedmethod-act",
                    "#dom-overloadedmethod-act-bar",
                    "#dom-overloadedmethod-act-baz",
                ],
                "#factory-links": [
                    "#dom-factoryhost-make",
                    "#dom-factoryhost-make-w",
                    "#dom-factoryhost-make-w-h",
                ],
                "#indirect-links": [
                    "#dom-indirectctor-indirectctor",
                    "#dom-indirectctor-indirectctor-bar",
                    "#dom-indirectctor-indirectctor-baz",
                ],
            }
            for selector, expectedHrefs in expectedLinks.items():
                para = find(selector, doc)
                assert para is not None
                hrefs = [a.get("href") for a in h.findByTag(para, "a")]
                self.assertEqual(hrefs, expectedHrefs, selector)

            # In the IDL blocks, the matched manual overloads link to the post-dedup manual dfn IDs
            # while unmatched overloads (including no-arg constructors) remain <dfn>s themselves.
            idlPres = [pre for pre in h.findByTag(doc, "pre") if pre.hasClass("idl") and not pre.hasClass("index")]
            firstIdlLinks = {a.get("href") for a in h.findByTag(idlPres[0], "a")}
            for expectedHref in (
                "#dom-foo-foo-bar",
                "#dom-multimanual-multimanual-a",
                "#dom-multimanual-multimanual-b",
                "#dom-noargmanual-noargmanual",
                "#dom-optoverload-optoverload-x-y",
                "#dom-overloadedmethod-act-bar",
                "#dom-factoryhost-make-w",
            ):
                self.assertIn(expectedHref, firstIdlLinks)

            indirectLinks = {a.get("href") for a in h.findByTag(idlPres[1], "a")}
            self.assertIn("#dom-indirectctor-indirectctor-bar", indirectLinks)
            self.assertIsNotNone(find("dfn#dom-indirectctor-indirectctor", idlPres[1]))
            self.assertIsNotNone(find("dfn#dom-foo-foo", idlPres[0]))
            self.assertIsNotNone(find("dfn#dom-multimanual-multimanual", idlPres[0]))
            self.assertIsNotNone(find("dfn#dom-optoverload-optoverload", idlPres[0]))
            self.assertIsNotNone(find("dfn#dom-overloadedmethod-act", idlPres[0]))
            self.assertIsNotNone(find("dfn#dom-factoryhost-make", idlPres[0]))

            # Manual argful dfns must NOT have absorbed the no-arg linking text from sibling overloads.
            fooBarDfn = find("#dom-foo-foo-bar", doc)
            assert fooBarDfn is not None
            self.assertEqual(fooBarDfn.get("data-lt"), "Foo(bar)|constructor(bar)")
            optXyDfn = find("#dom-optoverload-optoverload-x-y", doc)
            assert optXyDfn is not None
            self.assertEqual(optXyDfn.get("data-lt"), "OptOverload(x, y)|constructor(x, y)")

    def test_idl_required_argument_after_optional(self) -> None:
        # WebIDL allows required arguments after optional ones, so only *trailing*
        # optional arguments can be omitted from the linking texts.
        body = """
<pre class=idl>
[Exposed=Window]
interface Foo {
  constructor(optional DOMString a, long b, optional long c);
  constructor(optional DOMString a, optional boolean c);
  undefined bar(optional DOMString a, long b);
};
</pre>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        self.assertEqual(
            [
                dfn.get("data-lt")
                for dfn in findAll("pre.idl dfn", doc)
                if dfn.get("data-dfn-type") in ("constructor", "method")
            ],
            [
                "Foo(a, b, c)|constructor(a, b, c)|Foo(a, b)|constructor(a, b)",
                "Foo(a, c)|constructor(a, c)|Foo(a)|constructor(a)|Foo()|constructor()",
                "bar(a, b)",
            ],
        )

    def test_idl_constructor_new_syntax_and_inferred_for(self) -> None:
        # Regression test for issue #1667: `<dfn constructor>` supports WebIDL's
        # `new Example(arg)` syntax (with or without explicit `<code>`, `for`, or `lt`).
        body = """
<pre class=idl>
[Exposed=Window]
interface URLSearchParams {
  constructor(optional USVString init = "");
};

[Exposed=Window]
interface PlainNoCode {
  constructor(DOMString a, long b);
};

[Exposed=Window]
interface MultiNew {
  constructor();
  constructor(DOMString x);
};

[Exposed=Window, LegacyFactoryFunction=MakeWidget(optional DOMString label)]
interface Widget {
  constructor();
};

[Exposed=Window, LegacyFactoryFunction=MakeExplicit(DOMString name)]
interface ExplicitHost {};
</pre>

<p id=with-code>The <dfn constructor><code>new URLSearchParams(<var ignore>init</var>)</code></dfn> constructor steps are:</p>
<p id=without-code>The <dfn constructor>new PlainNoCode(|a|, |b|)</dfn> constructor steps are (using |a| and |b|):</p>
<p id=no-new>The <dfn constructor>NoIdlCtor(|arg|)</dfn> constructor (using |arg|):</p>
<p id=multi-zero>The <dfn constructor><code>new MultiNew()</code></dfn> constructor steps are:</p>
<p id=multi-one>The <dfn constructor>new MultiNew(<var ignore>x</var>)</dfn> constructor steps are:</p>
<p id=lff-inferred>The <dfn constructor><code>new MakeWidget(<var ignore>label</var>)</code></dfn> steps are:</p>
<p id=lff-explicit>The <dfn constructor for=ExplicitHost><code>new MakeExplicit(<var ignore>name</var>)</code></dfn> steps are:</p>
<p id=typed-args>The <dfn constructor>new TypedCtor(optional DOMString |val| = "")</dfn> (using |val|).</p>
<p id=explicit-lt>The <dfn constructor lt="ExplicitLt(arg)"><code>new ExplicitLt(<var ignore>arg</var>)</code></dfn> steps are:</p>
<div dfn-for=InheritedHost><p id=inherited-for>The <dfn constructor>new InheritedCtor()</dfn> steps are:</p></div>

<p id=links>{{URLSearchParams(init)}}, {{URLSearchParams()}}, {{URLSearchParams/constructor(init)}},
{{PlainNoCode(a, b)}}, {{NoIdlCtor(arg)}}, {{MultiNew()}}, {{MultiNew(x)}},
{{MakeWidget(label)}}, {{MakeWidget()}}, {{MakeExplicit(name)}}, {{TypedCtor(val)}}, {{TypedCtor()}},
{{ExplicitLt(arg)}}, {{InheritedHost/InheritedCtor()}}</p>
"""
        doc, console = _preprocessSpec(
            body,
            extraMeta="Ignored IDL Dfns: NoIdlCtor, TypedCtor, ExplicitLt, InheritedHost/InheritedCtor()",
        )
        self.assertEqual(console, "")
        with doc:
            # With explicit <code>: preserves single <code>, infers for=URLSearchParams, strips `new `, merges IDL lts
            uspDfn = find("#with-code dfn", doc)
            assert uspDfn is not None
            self.assertEqual(uspDfn.get("id"), "dom-urlsearchparams-urlsearchparams")
            self.assertEqual(uspDfn.get("data-dfn-for"), "URLSearchParams")
            self.assertEqual(
                uspDfn.get("data-lt"),
                "URLSearchParams(init)|constructor(init)|URLSearchParams()|constructor()",
            )
            self.assertEqual(h.innerHTML(uspDfn), "<code>new URLSearchParams(<var>init</var>)</code>")

            # Without <code>: auto-wraps contents in <code> while inferring `for` and stripping `new `
            plainDfn = find("#without-code dfn", doc)
            assert plainDfn is not None
            self.assertEqual(plainDfn.get("id"), "dom-plainnocode-plainnocode")
            self.assertEqual(plainDfn.get("data-dfn-for"), "PlainNoCode")
            self.assertEqual(plainDfn.get("data-lt"), "PlainNoCode(a, b)|constructor(a, b)")
            self.assertEqual(
                h.innerHTML(plainDfn),
                "<code>new PlainNoCode(<var>a</var>, <var>b</var>)</code>",
            )

            # Without `new ` and without `for` (and without IDL): still infers `for`
            noNewDfn = find("#no-new dfn", doc)
            assert noNewDfn is not None
            self.assertEqual(noNewDfn.get("id"), "dom-noidlctor-noidlctor")
            self.assertEqual(noNewDfn.get("data-dfn-for"), "NoIdlCtor")
            self.assertEqual(h.linkTextsFromElement(noNewDfn), ["NoIdlCtor(arg)"])
            self.assertEqual(h.innerHTML(noNewDfn), "<code>NoIdlCtor(<var>arg</var>)</code>")

            # Overloaded constructors using `new ` syntax link distinctly in IDL and prose
            multiZeroDfn = find("#multi-zero dfn", doc)
            multiOneDfn = find("#multi-one dfn", doc)
            assert multiZeroDfn is not None and multiOneDfn is not None
            self.assertEqual(multiZeroDfn.get("id"), "dom-multinew-multinew")
            self.assertEqual(multiOneDfn.get("id"), "dom-multinew-multinew-x")

            # LegacyFactoryFunction: infers owning interface when `for` is omitted, respects explicit `for`
            lffInferred = find("#lff-inferred dfn", doc)
            lffExplicit = find("#lff-explicit dfn", doc)
            assert lffInferred is not None and lffExplicit is not None
            self.assertEqual(lffInferred.get("data-dfn-for"), "Widget")
            self.assertEqual(lffInferred.get("id"), "dom-widget-makewidget")
            self.assertEqual(lffInferred.get("data-lt"), "MakeWidget(label)|MakeWidget()")
            self.assertEqual(lffExplicit.get("data-dfn-for"), "ExplicitHost")
            self.assertEqual(lffExplicit.get("id"), "dom-explicithost-makeexplicit")
            self.assertEqual(lffExplicit.get("data-lt"), "MakeExplicit(name)")

            # Typed WebIDL arglist after `new ` normalizes optional arguments
            typedDfn = find("#typed-args dfn", doc)
            assert typedDfn is not None
            self.assertEqual(typedDfn.get("data-dfn-for"), "TypedCtor")
            self.assertEqual(typedDfn.get("data-lt"), "TypedCtor(val)|TypedCtor()")

            # Explicit `lt` with omitted `for` infers `for`; inherited `dfn-for` is preserved
            explicitLtDfn = find("#explicit-lt dfn", doc)
            inheritedForDfn = find("#inherited-for dfn", doc)
            assert explicitLtDfn is not None and inheritedForDfn is not None
            self.assertEqual(explicitLtDfn.get("data-dfn-for"), "ExplicitLt")
            self.assertEqual(inheritedForDfn.get("data-dfn-for"), "InheritedHost")
            self.assertEqual(inheritedForDfn.get("data-lt"), "InheritedCtor()")

            # IDL block linked to every manual constructor dfn
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            idlLinks = {a.get("href") for a in h.findByTag(idlPre, "a")}
            for expectedHref in (
                "#dom-urlsearchparams-urlsearchparams",
                "#dom-plainnocode-plainnocode",
                "#dom-multinew-multinew",
                "#dom-multinew-multinew-x",
                "#dom-widget-makewidget",
                "#dom-explicithost-makeexplicit",
            ):
                self.assertIn(expectedHref, idlLinks)

            # Prose autolinks all resolved cleanly
            linksP = find("#links", doc)
            assert linksP is not None
            self.assertEqual(len(h.findByTag(linksP, "a")), 14)

        # Invalid forms still diagnose properly (do not infer `for="constructor"` or accept missing parens)
        badBody = """
<p><dfn constructor>constructor()</dfn></p>
<p><dfn constructor>new constructor()</dfn></p>
<p><dfn constructor for=BadCtor>new BadCtor</dfn></p>
"""
        _, badConsole = _preprocessSpec(badBody)
        self.assertEqual(badConsole.count("'constructor' definitions need to specify what they're for."), 2)
        self.assertIn(
            "Function/methods must end with a () arglist in their linking text. Got 'new BadCtor'.",
            badConsole,
        )

    def test_higher_kinded_dict_members_and_complex_argumentdef(self) -> None:
        # Covers idl006 and idl007
        body = """
<xmp class=idl>
dictionary test {
\tsequence<long> member1;
\tsequence<(long or boolean)> member2;
\tPromise<long> member3;
\tPromise<(long or boolean)> member4;
\trecord<DOMString, long> member5;
\trecord<DOMString, (long or boolean)> member6;
};

enum BarEnum { "", "bar" };
[Exposed=Window]
interface Foo {
\tundefined foo(
\t\tPromise<(boolean or unsigned long or BarEnum)?> a,
\t\tany b,
\t\t([Clamp] unsigned long? or sequence<record<DOMString, [Exposed=(Window, Worker)] short>>) c
\t);
};
</xmp>

<div id=dict-defs dfn-type="dict-member" dfn-for="test">
\t: <dfn>member1</dfn>
\t: <dfn>member2</dfn>
\t: <dfn>member3</dfn>
\t: <dfn>member4</dfn>
\t: <dfn>member5</dfn>
\t: <dfn>member6</dfn>
\t::  test
</div>

<pre class="argumentdef" for="Foo/foo()">
\ta: A complex promise
\tb: A nullable any
\tc: Unions and HKTs and extended attributes, oh my!
</pre>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            dictDefs = find("#dict-defs", doc)
            assert dictDefs is not None
            dts = h.findByTag(dictDefs, "dt")
            self.assertEqual(len(dts), 6)
            # Simple HKTs link their inner type(s); union HKTs render without crashing or link errors
            self.assertEqual(len(h.findByTag(dts[0], "a")), 1)  # sequence<long>
            self.assertEqual(len(h.findByTag(dts[2], "a")), 1)  # Promise<long>
            self.assertEqual(len(h.findByTag(dts[4], "a")), 2)  # record<DOMString, long>
            self.assertEqual(h.findByClass(doc, "link-error"), [])

            argTable = find("table.argumentdef", doc)
            assert argTable is not None
            rows = findAll("tbody tr", argTable)
            self.assertEqual(len(rows), 3)
            # Argless for="Foo/foo()" matches the IDL block instead of creating duplicate <dfn>s
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            self.assertEqual([d for d in h.findByTag(idlPre, "dfn") if d.get("data-dfn-type") == "argument"], [])
            self.assertEqual(
                [d.get("data-dfn-for") for d in h.findByTag(argTable, "dfn")],
                ["Foo/foo(a, b, c)"] * 3,
            )
            # Argument `c` linked Clamp, unsigned long, sequence, record, DOMString, Exposed, Window, Worker, short
            cLinks = [a.textContent() for a in h.findByTag(rows[2], "a")]
            for expected in (
                "Clamp",
                "unsigned long",
                "sequence",
                "record",
                "DOMString",
                "Exposed",
                "Window",
                "Worker",
                "short",
            ):
                self.assertIn(expected, cLinks)

    def test_idl_member_bs_type_with_extended_attrs_and_legacy_factory_function(self) -> None:
        # Covers idl008 and idl009
        body = """
<pre class=idl>
[Exposed=Window]
interface ExtAttrs {
    attribute [EnforceRange] long bar;
    attribute [EnforceRange] long? baz;
};
dictionary ExtDict {
    required [EnforceRange] short member1;
};

[Exposed=Window, LegacyFactoryFunction=MakeFoo(long arg1, long arg2)]
interface Foo {
  constructor();
};

[Exposed=Window, LegacyFactoryFunction=MakeBar(long arg1, long arg2)]
interface Bar {
  constructor();
};
</pre>

<dfn constructor for=Foo>MakeFoo(arg1, arg2)</dfn>
<dfn constructor for=Bar>Bar()</dfn>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            barDfn = find("#dom-extattrs-bar", doc)
            bazDfn = find("#dom-extattrs-baz", doc)
            memDfn = find("#dom-extdict-member1", doc)
            assert barDfn is not None and bazDfn is not None and memDfn is not None
            # Underlying AST types must strip the [EnforceRange] prefix for attribute-info/dict-member-info
            barMember = doc.widl.findTypedMembers("attribute", "bar", "ExtAttrs")[0]
            bazMember = doc.widl.findTypedMembers("attribute", "baz", "ExtAttrs")[0]
            memMember = doc.widl.findTypedMembers("dict-member", "member1", "ExtDict")[0]
            self.assertEqual(barMember.type.unattributedText, "long")
            self.assertEqual(bazMember.type.unattributedText, "long?")
            self.assertTrue(bazMember.type.nullable)
            self.assertEqual(memMember.type.unattributedText, "short")

            # MakeFoo is defined externally so IDL links to #dom-foo-makefoo; MakeBar is defined inline in IDL
            makeFooLink = find('a[href="#dom-foo-makefoo"]', doc)
            assert makeFooLink is not None
            self.assertEqual(makeFooLink.get("data-link-type"), "constructor")
            makeBarDfn = find("#dom-bar-makebar", doc)
            assert makeBarDfn is not None
            self.assertEqual(makeBarDfn.get("data-dfn-type"), "constructor")
            self.assertEqual(makeBarDfn.get("data-dfn-for"), "Bar")

    def test_iterable_maplike_setlike_special_ops_and_includes_argumentdef(self) -> None:
        # Covers idl010, idl011, idl012
        body = """
<xmp class=idl>
[Exposed=Window]
interface FooIterable {
\titerable<DOMString>;
};
[Exposed=Window]
interface FooMap {
\treadonly maplike<DOMString, long>;
};
[Exposed=Window]
interface FooSet {
\treadonly setlike<DOMString>;
};

[Exposed=Window]
interface FooDefined {
\tgetter DOMString (unsigned long index);
\tsetter undefined (unsigned long index, DOMString value);
\tdeleter undefined (DOMString name);
};
[Exposed=Window]
interface FooUndefined {
\tgetter DOMString (unsigned long index);
\tsetter undefined (unsigned long index, DOMString value);
};
[Exposed=Window]
interface FooNamed {
\tgetter DOMString item(unsigned long index);
};

IncFoo includes IncBar;
interface IncFoo {
    undefined fooMethod(DOMString fooArg);
};
IncFoo includes IncBaz;
interface IncBar {};
interface IncBaz {};
</xmp>

The <dfn method for=FooDefined lt="__getter__(index)">indexed property getter</dfn> uses |index|.
The <dfn method for=FooDefined lt="__setter__(index, value)">indexed property setter</dfn> uses |index| and |value|.
The <dfn method for=FooDefined lt="__deleter__(name)">named property deleter</dfn> uses |name|.
The <dfn method for=FooNamed>item(index)</dfn> uses |index|.

<pre class=argumentdef for="IncFoo/fooMethod(fooArg)">
\tfooArg: Description of the {{IncFoo}} to create.
</pre>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            # idl010: iterable, maplike, setlike link to WebIDL dfns
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            linkMap = {a.textContent(): a.get("href") for a in h.findByTag(idlPre, "a")}
            self.assertIn("iterable", linkMap)
            self.assertIn("maplike", linkMap)
            self.assertIn("setlike", linkMap)
            # idl011: unnamed getter/setter/deleter on FooDefined link to local method dfns;
            # FooUndefined and named getter on FooNamed do NOT error or link the keyword
            self.assertEqual(linkMap.get("getter"), "#dom-foodefined-__getter__")
            self.assertEqual(linkMap.get("setter"), "#dom-foodefined-__setter__")
            self.assertEqual(linkMap.get("deleter"), "#dom-foodefined-__deleter__")
            getterLinks = [a for a in h.findByTag(idlPre, "a") if a.textContent() == "getter"]
            self.assertEqual(len(getterLinks), 1)
            self.assertEqual(h.findByClass(doc, "link-error"), [])
            # idl012: argumentdef resolves IncFoo/fooMethod(fooArg) despite `IncFoo includes ...`
            argDfn = find("#dom-incfoo-foomethod-fooarg-fooarg", doc)
            assert argDfn is not None
            self.assertEqual(argDfn.get("data-dfn-type"), "argument")
        self.assertNotIn("LINK ERROR", console)
        self.assertNotIn("Can't find method", console)

    def test_argumentdef_and_argument_dfn_flexible_for_matching(self) -> None:
        # Covers issue #1121 (and argless Foo/bar()/arg autolink fallback)
        body = """
<xmp class=idl>
[Exposed=Window]
interface Widget {
\tconstructor(DOMString opts);
\tundefined reqArgs(long x, long y);
\tundefined withOpt(long a, optional long b);
\tundefined keepPartial(long a, optional long b);
\tundefined noParens(long v);
\tundefined solo(long s);
\tundefined _or(boolean flag);
\tundefined typed(long n, DOMString s);
\tundefined spaced(long p, long q);
\tundefined variadic(long first, DOMString... rest);
\tundefined standalone(long k, optional long extra);
\tundefined standaloneNoParens(long m);
\tundefined standaloneSolo(long z);
};
[Exposed=Window]
interface CtorKeep {
\tconstructor(optional DOMString opts);
};
[Exposed=Window]
interface SoloCtor {
\tconstructor(long init);
};
</xmp>

<pre class=argumentdef for="Widget/Widget()">
\topts: ctor opts
</pre>
<pre class=argumentdef for="Widget/reqArgs()">
\tx: first
\ty: second
</pre>
<pre class=argumentdef for="Widget/withOpt()">
\ta: req
\tb: opt
</pre>
<pre class=argumentdef for="Widget/keepPartial(a)">
\ta: req
\tb: opt
</pre>
<pre class=argumentdef for="Widget/noParens">
\tv: val
</pre>
<pre class=argumentdef for="solo()">
\ts: solo arg
</pre>
<pre class=argumentdef for="Widget/_or">
\tflag: escaped
</pre>
<pre class=argumentdef for="Widget/typed(long n, DOMString s)">
\tn: num
\ts: str
</pre>
<pre class=argumentdef for="Widget / spaced(p,q)">
\tp: p
\tq: q
</pre>
<pre class=argumentdef for="Widget/variadic(first, rest)">
\tfirst: first
\trest: rest
</pre>
<pre class=argumentdef for="CtorKeep/constructor(opts)">
\topts: kept ctor id
</pre>
<pre class=argumentdef for="SoloCtor()">
\tinit: init val
</pre>

Standalone:
<dfn argument for="Widget/standalone()">k</dfn>,
<dfn argument for="Widget/standalone()">extra</dfn>,
<dfn argument for="Widget/standaloneNoParens">m</dfn>,
<dfn argument for="standaloneSolo()">z</dfn>,
<dfn argument for="Widget/[[Internal]](arg)">arg</dfn>.

<p id=arg-links>
{{Widget/reqArgs()/x}}
{{Widget/reqArgs(x, y)/x}}
{{Widget/withOpt()/b}}
{{Widget/constructor()/opts}}
{{Widget/Widget()/opts}}
{{Widget/variadic()/rest}}
{{Widget/_or()/flag}}
{{solo()/s}}
{{Widget/standalone()/k}}
{{FontFaceSet/load()/font}}
</p>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            # Every single IDL argument matched its prose/argumentdef <dfn>
            self.assertEqual([d for d in h.findByTag(idlPre, "dfn") if d.get("data-dfn-type") == "argument"], [])
            self.assertEqual(h.findByClass(doc, "link-error"), [])

            expectedDfns = {
                "dom-widget-widget-opts-opts": "Widget/Widget(opts), Widget/constructor(opts)",
                "dom-widget-reqargs-x-y-x": "Widget/reqArgs(x, y)",
                "dom-widget-withopt-a-b-a": "Widget/withOpt(a, b), Widget/withOpt(a)",
                "dom-widget-keeppartial-a-a": "Widget/keepPartial(a), Widget/keepPartial(a, b)",
                "dom-widget-noparens-v-v": "Widget/noParens(v)",
                "dom-widget-solo-s-s": "Widget/solo(s)",
                "dom-widget-or-flag-flag": "Widget/or(flag)",
                "dom-widget-typed-n-s-n": "Widget/typed(n, s)",
                "dom-widget-spaced-p-q-p": "Widget/spaced(p, q)",
                "dom-widget-variadic-first-rest-rest": "Widget/variadic(first, ...rest), Widget/variadic(first)",
                "dom-ctorkeep-constructor-opts-opts": (
                    "CtorKeep/constructor(opts), CtorKeep/CtorKeep(opts), CtorKeep/CtorKeep(), CtorKeep/constructor()"
                ),
                "dom-soloctor-soloctor-init-init": "SoloCtor/SoloCtor(init), SoloCtor/constructor(init)",
                "dom-widget-standalone-k-extra-k": "Widget/standalone(k, extra), Widget/standalone(k)",
                "dom-widget-standalonenoparens-m-m": "Widget/standaloneNoParens(m)",
                "dom-widget-standalonesolo-z-z": "Widget/standaloneSolo(z)",
                "dom-widget-internal-arg-arg": "Widget/[[Internal]](arg)",
            }
            for dfnId, expectedFor in expectedDfns.items():
                dfn = find(f"#{dfnId}", doc)
                self.assertIsNotNone(dfn, dfnId)
                assert dfn is not None
                self.assertEqual(dfn.get("data-dfn-for"), expectedFor, dfnId)

            captions = [a.textContent() for a in findAll("table.argumentdef caption a", doc)]
            self.assertIn("Widget.solo()", captions)
            self.assertIn("SoloCtor()", captions)

            linksP = find("#arg-links", doc)
            assert linksP is not None
            hrefs = [a.get("href") for a in h.findByTag(linksP, "a")]
            self.assertEqual(
                hrefs[:9],
                [
                    "#dom-widget-reqargs-x-y-x",
                    "#dom-widget-reqargs-x-y-x",
                    "#dom-widget-withopt-a-b-b",
                    "#dom-widget-widget-opts-opts",
                    "#dom-widget-widget-opts-opts",
                    "#dom-widget-variadic-first-rest-rest",
                    "#dom-widget-or-flag-flag",
                    "#dom-widget-solo-s-s",
                    "#dom-widget-standalone-k-extra-k",
                ],
            )
            self.assertEqual(len(hrefs), 10)
            assert hrefs[9] is not None
            self.assertIn("dom-fontfaceset-load-font-text-font", hrefs[9])

        badBody = """
<xmp class=idl>
[Exposed=Window]
interface Over {
\tconstructor(long c);
\tundefined dup(long a);
\tundefined dup(long a, long onlySecond);
\tundefined shared(long x);
\tundefined solo(long s);
};
[Exposed=Window]
interface Other {
\tundefined shared(long x);
};
</xmp>

<pre class=argumentdef for="Over/dup()">
\ta: one
\tonlySecond: two
</pre>
<pre class=argumentdef for="shared()">
\tx: shared
</pre>
<pre class=argumentdef for="solo(wrong)">
\ts: wrong
</pre>
<pre class=argumentdef for="Over">
\tc: bare interface
</pre>
<pre class=argumentdef for="">
\ta: empty
</pre>
<pre class=argumentdef for="Over/">
\ta: missing method
</pre>
<pre class=argumentdef for="/dup()">
\ta: missing interface
</pre>
<dfn argument for="shared()">x</dfn>
"""
        badDoc, badConsole = _preprocessSpec(badBody)
        badDoc.close()
        # Ambiguous argumentdef reports once for the table, not once per row
        self.assertEqual(badConsole.count("Multiple methods matching the argument signature 'Over/dup()'"), 1)
        # Once for the argumentdef table, once for the standalone <dfn argument>
        self.assertEqual(badConsole.count("Multiple methods matching the argument signature 'shared()'"), 2)
        self.assertIn("Can't find method 'solo(wrong)'.", badConsole)
        self.assertIn("Can't find method 'Over'.", badConsole)
        self.assertIn("Argumentdef blocks need a non-empty for='interface/method()' attribute.", badConsole)
        self.assertIn("Got 'Over/'.", badConsole)
        self.assertIn("Got '/dup()'.", badConsole)

        overloadLinkBody = """
<xmp class=idl>
[Exposed=Window]
interface Over {
\tundefined dup(long a);
\tundefined dup(long a, long onlySecond);
};
</xmp>
<p id=over-links>{{Over/dup()/a}} {{Over/dup()/onlySecond}}</p>
"""
        olDoc, olConsole = _preprocessSpec(overloadLinkBody)
        with olDoc:
            overP = find("#over-links", olDoc)
            assert overP is not None
            self.assertEqual(
                [a.get("href") for a in h.findByTag(overP, "a")],
                ["#dom-over-dup-a-onlysecond-onlysecond"],
            )
            self.assertEqual(len(h.findByClass(overP, "link-error")), 1)
        self.assertIn("too many possible overloads to disambiguate", olConsole)

    def test_manual_method_and_constructor_dfn_normalization(self) -> None:
        body = """
<xmp class=idl>
[Exposed=Window, LegacyFactoryFunction=MakeBox(long size)]
interface Box {
\tconstructor(long w, optional long h);
\tundefined reqArgs(long x, long y);
\tundefined reqArgs2(long k);
\tundefined withOpt(long a, optional long b);
\tundefined spaced(long p, long q);
\tundefined typed(long n, optional DOMString s);
\tundefined variadic(long first, DOMString... rest);
\tundefined aliased(long v);
\tundefined _or(boolean flag);
\tundefined multi(long m);
};
[Exposed=Window]
interface EmptySub : Box {};
[Exposed=Window]
interface ArglessCtor {
\tconstructor(long v);
};
[Exposed=Window]
interface KeepCtor {
\tconstructor(long v, optional long extra);
};
[Exposed=Window]
interface DualCtor {
\tconstructor(DOMString x);
\tconstructor(long a, optional long b);
};
</xmp>

<dfn constructor for=Box>Box()</dfn>
<dfn constructor for=Box>MakeBox()</dfn>
<dfn method for=Box>reqArgs()</dfn>
<dfn method for=Box lt="reqArgs2(k)|reqArgs2()">reqArgs2(k)</dfn>
<dfn method for=Box>withOpt()</dfn>
<dfn method for=Box lt="spaced(p,q)">spaced</dfn>
<dfn method for=Box lt="typed(long n, DOMString s)">typed</dfn>
<dfn method for=Box lt="variadic(first, rest)">variadic</dfn>
<dfn method for=Box lt="aliased(v)|aliased">aliased(v)</dfn>
<dfn method for=Box>_or()</dfn>
<dfn method for="EmptySub, Box">multi()</dfn>
<dfn constructor for=ArglessCtor>constructor()</dfn>
<dfn constructor for=KeepCtor>constructor(v)</dfn>
<dfn constructor for=DualCtor>DualCtor(x)</dfn>
<dfn constructor for=DualCtor>DualCtor(a)</dfn>

<p id=links>
{{Box()}} {{Box(w, h)}} {{MakeBox()}} {{Box/reqArgs()}} {{Box/reqArgs(x, y)}}
{{Box/reqArgs2()}} {{Box/withOpt()}} {{Box/spaced(p, q)}} {{Box/typed(n)}}
{{Box/variadic(first, ...rest)}} {{Box/aliased}} {{Box/or()}} {{Box/multi()}}
{{ArglessCtor()}} {{KeepCtor()}} {{DualCtor(a, b)}}
</p>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            self.assertEqual(
                [d for d in h.findByTag(idlPre, "dfn") if d.get("data-dfn-type") in ("method", "constructor")],
                [],
            )
            self.assertEqual(h.findByClass(doc, "link-error"), [])

            expectedLts = {
                "dom-box-box": ["Box(w, h)", "constructor(w, h)", "Box(w)", "constructor(w)"],
                "dom-box-makebox": ["MakeBox(size)"],
                "dom-box-reqargs": ["reqArgs(x, y)"],
                "dom-box-reqargs2": ["reqArgs2(k)"],
                "dom-box-withopt": ["withOpt(a, b)", "withOpt(a)"],
                "dom-box-spaced": ["spaced(p, q)"],
                "dom-box-typed": ["typed(n, s)", "typed(n)"],
                "dom-box-variadic": ["variadic(first, ...rest)", "variadic(first)"],
                "dom-box-aliased": ["aliased(v)", "aliased"],
                "dom-box-or": ["or(flag)"],
                "dom-emptysub-multi": ["multi(m)"],
                "dom-arglessctor-arglessctor": ["ArglessCtor(v)", "constructor(v)"],
                "dom-keepctor-constructor": [
                    "KeepCtor(v, extra)",
                    "constructor(v, extra)",
                    "KeepCtor(v)",
                    "constructor(v)",
                ],
                "dom-dualctor-dualctor": ["DualCtor(x)", "constructor(x)"],
                "dom-dualctor-dualctor-a-b": [
                    "DualCtor(a, b)",
                    "constructor(a, b)",
                    "DualCtor(a)",
                    "constructor(a)",
                ],
            }
            for dfnId, lts in expectedLts.items():
                dfn = find(f"#{dfnId}", doc)
                self.assertIsNotNone(dfn, dfnId)
                assert dfn is not None
                self.assertEqual(h.linkTextsFromElement(dfn), lts, dfnId)

        badBody = """
<xmp class=idl>
[Exposed=Window]
interface Split {
\tundefined dup(long a);
};
partial interface Split {
\tundefined dup(DOMString b);
};
[Exposed=Window]
interface Mistyped {
\tconstructor(long x);
};
</xmp>
<dfn method for=Split>dup()</dfn>
<dfn method for=Mistyped>Mistyped(x)</dfn>
"""
        badDoc, badConsole = _preprocessSpec(badBody)
        with badDoc:
            mistyped = find("#dom-mistyped-mistyped-x", badDoc)
            assert mistyped is not None
            self.assertEqual(h.linkTextsFromElement(mistyped), ["Mistyped(x)"])
        self.assertIn("Multiple methods on 'Split' match 'dup()'", badConsole)

    def test_static_idl_aliases_and_clashes(self) -> None:
        """Static methods and attributes always get `static ` aliases and shift to `!static` IDs on clash."""
        body = """
<xmp class=idl>
[Exposed=Window]
interface Solo {
\tstatic USVString onlyStatic(DOMString a, optional long b);
\tstatic readonly attribute unsigned long count;
\tstatic undefined pair(long x);
\tstatic undefined pair(DOMString y);
\tstatic undefined proseOnly(long v);
\tstatic readonly attribute boolean proseAttr;
};

interface mixin BodyMix {
\tundefined json();
};
[Exposed=Window]
interface Resp {
\tstatic undefined json(any data);
};
Resp includes BodyMix;

[Exposed=Window]
interface Decoder {
\tstatic USVString decode(optional DOMString input, optional DOMString options);
\tUSVString decode(optional DOMString input, optional DOMString options);
\tstatic undefined ping();
\tundefined ping();
\tstatic undefined parse(DOMString raw);
\tundefined parse(long code);
\tstatic undefined multi(long a);
\tstatic undefined multi(DOMString b);
\tundefined multi(long a);
\tstatic readonly attribute unsigned long label;
\tattribute DOMString label;
\tstatic undefined mixed();
\tattribute long mixed;
\tstatic undefined _or(long x);
\tundefined _or(long x);
};

[Exposed=Window]
interface SplitA {
\tstatic undefined hop();
};
[Exposed=Window]
interface SplitB {
\tattribute long tag;
};

[Exposed=Window]
interface Prose {
\tstatic undefined run(boolean x);
\tundefined run(DOMString x);
\tstatic undefined go(long y);
\tundefined go(long y);
\tstatic undefined half();
\tundefined half();
\tstatic readonly attribute unsigned long mode;
\tattribute DOMString mode;
};
</xmp>

<xmp class=idl>
partial interface SplitA {
\tundefined hop();
};
partial interface SplitB {
\tstatic readonly attribute DOMString tag;
};
</xmp>

<pre class=idl>
[Exposed=Window]
interface Merged {
\tstatic undefined flip(long n);
\tundefined flip(long n);
\tstatic readonly attribute long flag;
\tattribute long flag;
\t// <span class=note-marker>keep merged path</span>
};
</pre>

The <dfn method for=Solo>static proseOnly(|v|)</dfn> method takes <dfn argument for="Solo/static proseOnly(v)">v</dfn> (|v|),
and <dfn attribute for=Solo>static proseAttr</dfn> is static.

The <dfn method for=Prose>run(|x|)</dfn> and static <dfn method for=Prose lt="static run(x)">run(|x|)</dfn> methods,
plus <dfn method for=Prose>static go(|y|)</dfn>, <dfn method for=Prose>go(|y|)</dfn>,
and only regular <dfn method for=Prose>half()</dfn>.

<dl id=prose-attrs dfn-type=attribute dfn-for=Prose>
\t<dt><dfn>mode</dfn></dt>
\t<dd>Regular mode.</dd>
\t<dt><dfn lt="static mode">mode</dfn></dt>
\t<dd>Static mode.</dd>
</dl>

<pre class=argumentdef id=prose-run-args for="Prose/static run()">
x: Static flag.
</pre>

<p id=links>
{{Solo/onlyStatic()}}
{{Solo/static onlyStatic()}}
{{Solo/static count}}
{{Solo/static onlyStatic()/a}}
{{Decoder/decode()}}
{{Decoder/static decode()}}
{{Decoder/static decode()|Decoder.decode()}}
{{Decoder/static decode()!!method}}
{{Decoder/decode()/input}}
{{Decoder/static decode()/input}}
{{Decoder/parse()}}
{{Decoder/static parse()}}
{{Decoder/static parse()/raw}}
{{Decoder/label}}
{{Decoder/static label}}
{{Decoder/static label!!attribute}}
{{Decoder/static _or()}}
{{Decoder/static _or()/x}}
{{static ping()}}
</p>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            dfnsById = {el.get("id"): el for el in h.findDfns(doc) if el.get("id")}
            expectedLts = {
                # Non-clashing static members keep default IDs and append `static ` aliases.
                "dom-solo-onlystatic": [
                    "onlyStatic(a, b)",
                    "onlyStatic(a)",
                    "static onlyStatic(a, b)",
                    "static onlyStatic(a)",
                ],
                "dom-solo-count": ["count", "static count"],
                "dom-solo-pair": ["pair(x)", "static pair(x)"],
                "dom-solo-pair-y": ["pair(y)", "static pair(y)"],
                "dom-solo-proseonly": ["proseOnly(v)", "static proseOnly(v)"],
                "dom-solo-proseattr": ["proseAttr", "static proseAttr"],
                # Mixin `includes` is not a clash.
                "dom-resp-json": ["json(data)", "static json(data)"],
                "dom-bodymix-json": ["json()"],
                # Clashing static members shift to `!static` IDs and drop bare linking texts.
                "dom-decoder-decode": ["decode(input, options)", "decode(input)", "decode()"],
                "dom-decoder-!static-decode": [
                    "static decode(input, options)",
                    "static decode(input)",
                    "static decode()",
                ],
                "dom-decoder-ping": ["ping()"],
                "dom-decoder-!static-ping": ["static ping()"],
                "dom-decoder-parse": ["parse(code)"],
                "dom-decoder-!static-parse": ["static parse(raw)"],
                "dom-decoder-multi": ["multi(a)"],
                "dom-decoder-!static-multi": ["static multi(a)"],
                "dom-decoder-!static-multi-b": ["static multi(b)"],
                "dom-decoder-label": ["label"],
                "dom-decoder-!static-label": ["static label"],
                "dom-decoder-mixed": ["mixed"],
                "dom-decoder-!static-mixed": ["static mixed()"],
                "dom-decoder-or": ["or(x)"],
                "dom-decoder-!static-or": ["static or(x)"],
                # Clashes across `partial interface` blocks in either order.
                "dom-splita-hop": ["hop()"],
                "dom-splita-!static-hop": ["static hop()"],
                "dom-splitb-tag": ["tag"],
                "dom-splitb-!static-tag": ["static tag"],
                # Prose dfns (including single regular `half()` leaving static `half()` defined in IDL).
                "dom-prose-run": ["run(x)"],
                "dom-prose-!static-run": ["static run(x)"],
                "dom-prose-go": ["go(y)"],
                "dom-prose-!static-go": ["static go(y)"],
                "dom-prose-half": ["half()"],
                "dom-prose-!static-half": ["static half()"],
                "dom-prose-mode": ["mode"],
                "dom-prose-!static-mode": ["static mode"],
                # Merged IDL block path.
                "dom-merged-flip": ["flip(n)"],
                "dom-merged-!static-flip": ["static flip(n)"],
                "dom-merged-flag": ["flag"],
                "dom-merged-!static-flag": ["static flag"],
            }
            for dfnId, lts in expectedLts.items():
                self.assertIn(dfnId, dfnsById)
                self.assertEqual(h.linkTextsFromElement(dfnsById[dfnId]), lts, dfnId)

            # Argument IDs and `data-dfn-for` values.
            self.assertEqual(
                dfnsById["dom-solo-onlystatic-a-b-a"].get("data-dfn-for"),
                "Solo/onlyStatic(a, b), Solo/onlyStatic(a), Solo/static onlyStatic(a, b), Solo/static onlyStatic(a)",
            )
            self.assertEqual(
                dfnsById["dom-solo-proseonly-v-v"].get("data-dfn-for"),
                "Solo/proseOnly(v), Solo/static proseOnly(v)",
            )
            self.assertEqual(
                dfnsById["dom-decoder-decode-input-options-input"].get("data-dfn-for"),
                "Decoder/decode(input, options), Decoder/decode(input), Decoder/decode()",
            )
            self.assertEqual(
                dfnsById["dom-decoder-!static-decode-input-options-input"].get("data-dfn-for"),
                "Decoder/static decode(input, options), Decoder/static decode(input), Decoder/static decode()",
            )
            self.assertIn("dom-decoder-!static-decode-input-options-options", dfnsById)
            self.assertIn("dom-merged-!static-flip-n-n", dfnsById)
            self.assertEqual(dfnsById["dom-prose-!static-run-x-x"].get("data-dfn-for"), "Prose/static run(x)")

            # `attribute-info` distinguishes regular and static attributes.
            attrDl = find("#prose-attrs", doc)
            assert attrDl is not None
            dts = [dt.textContent() for dt in h.findByTag(attrDl, "dt")]
            self.assertEqual(dts, ["mode,  of type DOMString", "mode,  of type unsigned long, readonly"])

            # `argumentdef` caption strips `static`, links to the static method, and uses its parameter type.
            argTable = find("#prose-run-args", doc)
            assert argTable is not None
            captionLink = find("caption a", argTable)
            assert captionLink is not None
            self.assertEqual(captionLink.textContent(), "Prose.run()")
            self.assertEqual(captionLink.get("href"), "#dom-prose-!static-run")
            tds = h.findByTag(argTable, "td")
            self.assertEqual(tds[1].textContent().strip(), "boolean")

            # Autolinks resolve to the right target and omit `static ` from default visible text.
            linksP = find("#links", doc)
            assert linksP is not None
            gotLinks = [(a.textContent(), a.get("href")) for a in h.findByTag(linksP, "a")]
            self.assertEqual(
                gotLinks,
                [
                    ("onlyStatic()", "#dom-solo-onlystatic"),
                    ("onlyStatic()", "#dom-solo-onlystatic"),
                    ("count", "#dom-solo-count"),
                    ("a", "#dom-solo-onlystatic-a-b-a"),
                    ("decode()", "#dom-decoder-decode"),
                    ("decode()", "#dom-decoder-!static-decode"),
                    ("Decoder.decode()", "#dom-decoder-!static-decode"),
                    ("decode()", "#dom-decoder-!static-decode"),
                    ("input", "#dom-decoder-decode-input-options-input"),
                    ("input", "#dom-decoder-!static-decode-input-options-input"),
                    ("parse()", "#dom-decoder-parse"),
                    ("parse()", "#dom-decoder-!static-parse"),
                    ("raw", "#dom-decoder-!static-parse-raw-raw"),
                    ("label", "#dom-decoder-label"),
                    ("label", "#dom-decoder-!static-label"),
                    ("label", "#dom-decoder-!static-label"),
                    ("_or()", "#dom-decoder-!static-or"),
                    ("x", "#dom-decoder-!static-or-x-x"),
                    ("ping()", "#dom-decoder-!static-ping"),
                ],
            )

        badBody = """
<xmp class=idl>
[Exposed=Window]
interface Amb {
\tstatic undefined multi(long a);
\tstatic undefined multi(DOMString b);
\tundefined multi();
\tundefined _static(long k);
};
</xmp>
<dfn method for=Amb>static multi()</dfn>
<dfn argument for="Amb/static multi()">z</dfn>
<dfn constructor for=Amb>static Amb()</dfn>
<dfn method for=Amb>static (k)</dfn>
"""
        badDoc, badConsole = _preprocessSpec(badBody)
        with badDoc:
            badDfns = {el.get("id"): el for el in h.findDfns(badDoc) if el.get("id")}
            self.assertIn("dom-amb-static", badDfns)
            self.assertEqual(h.linkTextsFromElement(badDfns["dom-amb-static"]), ["static(k)"])
        self.assertIn("Multiple methods on 'Amb' match 'static multi()'", badConsole)
        self.assertIn("  static multi(a)", badConsole)
        self.assertIn("  static multi(b)", badConsole)
        self.assertIn("  Amb/static multi(a)", badConsole)
        self.assertIn("  Amb/static multi(b)", badConsole)
        self.assertIn("Got 'static Amb()'", badConsole)

    def test_static_idl_unambiguous_bare_dfn_fallback(self) -> None:
        """Bare prose dfns and argument refs link to a clashing static member when no regular one matches."""
        body = """
<xmp class=idl>
[Exposed=Window]
interface Infer {
\tstatic undefined parse(DOMString raw, optional boolean strict);
\tundefined parse(long code);
\tstatic undefined json(any data);
\tundefined json();
\tstatic undefined open(DOMString url, optional boolean force);
\tundefined open(DOMString url, optional long timeout);
\tstatic undefined load();
\tundefined load(long id);
\tstatic undefined _or(DOMString left);
\tundefined _or(long right);
\tstatic undefined opOnly(long n);
\tattribute long opOnly;
\tstatic readonly attribute unsigned long attrOnly;
\tundefined attrOnly();
\tstatic readonly attribute long both;
\tattribute DOMString both;
};
</xmp>

<dfn method for=Infer>parse(raw)</dfn> takes <dfn argument for="Infer/parse(raw)">raw</dfn>.
<dfn method for=Infer>parse(code)</dfn>.
<dfn method for=Infer>json(data)</dfn> and <dfn method for=Infer>json()</dfn>.
<dfn method for=Infer>open(url, force)</dfn> and <dfn method for=Infer>open(url)</dfn>.
<dfn method for=Infer>load()</dfn>.
<dfn method for=Infer>_or(left)</dfn>.
<dfn method for=Infer>opOnly()</dfn>.
<dfn attribute for=Infer>both</dfn>.

<dl id=infer-attrs dfn-type=attribute dfn-for=Infer>
\t<dt><dfn>attrOnly</dfn></dt>
\t<dd>Static attribute clashing only with a regular method.</dd>
</dl>
<p id=manual-attr-info><span attribute-info for="Infer/attrOnly"></span></p>

<pre class=argumentdef id=infer-json-args for="Infer/json(data)">
data: Payload.
</pre>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            dfnsById = {el.get("id"): el for el in h.findDfns(doc) if el.get("id")}
            expectedLts = {
                "dom-infer-!static-parse": ["static parse(raw, strict)", "static parse(raw)"],
                "dom-infer-parse": ["parse(code)"],
                "dom-infer-!static-json": ["static json(data)"],
                "dom-infer-json": ["json()"],
                "dom-infer-!static-open": ["static open(url, force)", "static open(url)"],
                "dom-infer-open": ["open(url, timeout)", "open(url)"],
                # `load()` is valid argless shorthand for regular `load(id)`, so it stays regular.
                "dom-infer-load": ["load(id)"],
                "dom-infer-!static-load": ["static load()"],
                "dom-infer-!static-or": ["static or(left)"],
                "dom-infer-or": ["or(right)"],
                # Cross-kind clashes match unambiguously by dfn type.
                "dom-infer-!static-oponly": ["static opOnly(n)"],
                "dom-infer-oponly": ["opOnly"],
                "dom-infer-!static-attronly": ["static attrOnly"],
                "dom-infer-attronly": ["attrOnly()"],
                # Same-kind attribute clash keeps bare `both` on the regular attribute.
                "dom-infer-both": ["both"],
                "dom-infer-!static-both": ["static both"],
            }
            for dfnId, lts in expectedLts.items():
                self.assertIn(dfnId, dfnsById)
                self.assertEqual(h.linkTextsFromElement(dfnsById[dfnId]), lts, dfnId)

            # Confirm the prose dfns won (not auto-emitted inside the IDL block) and IDL linked to them.
            idlPre = find("pre.idl", doc)
            assert idlPre is not None
            idlHrefs = {a.get("href") for a in h.findByTag(idlPre, "a")}
            for proseId in (
                "dom-infer-!static-parse",
                "dom-infer-!static-json",
                "dom-infer-!static-open",
                "dom-infer-!static-or",
                "dom-infer-!static-oponly",
                "dom-infer-!static-attronly",
                "dom-infer-!static-parse-raw-strict-raw",
                "dom-infer-!static-json-data-data",
            ):
                self.assertFalse(dfnsById[proseId].hasAncestorTag("pre"), proseId)
                self.assertIn(f"#{proseId}", idlHrefs)
            self.assertTrue(dfnsById["dom-infer-!static-load"].hasAncestorTag("pre"))
            self.assertTrue(dfnsById["dom-infer-!static-both"].hasAncestorTag("pre"))

            self.assertEqual(
                dfnsById["dom-infer-!static-parse-raw-strict-raw"].get("data-dfn-for"),
                "Infer/static parse(raw, strict), Infer/static parse(raw)",
            )
            dt = find("#infer-attrs > dt", doc)
            assert dt is not None
            self.assertEqual(dt.textContent(), "attrOnly,  of type unsigned long, readonly")
            manualSpan = find("#manual-attr-info > span", doc)
            assert manualSpan is not None
            self.assertEqual(manualSpan.textContent(), " of type unsigned long, readonly")

            captionLink = find("#infer-json-args caption a", doc)
            assert captionLink is not None
            self.assertEqual(captionLink.textContent(), "Infer.json(data)")
            self.assertEqual(captionLink.get("href"), "#dom-infer-!static-json")

        badBody = """
<xmp class=idl>
[Exposed=Window]
interface Amb2 {
\tstatic undefined multi(long a);
\tundefined multi(DOMString b);
\tundefined multi(boolean c);
\tstatic undefined dup(long a);
\tundefined dup(long a);
};
</xmp>
<dfn method for=Amb2>multi()</dfn>
<dfn method for=Amb2>dup(a)</dfn>
<dfn method for=Amb2>dup(a)</dfn>
"""
        badDoc, badConsole = _preprocessSpec(badBody)
        with badDoc:
            # Ambiguous regular overloads must not fall back to the static method, even unqualified.
            self.assertEqual(badDoc.widl.normalizedMethodNames("multi()", dfnType="method"), ["multi()"])
            self.assertEqual(badDoc.widl.normalizedMethodNames("multi(a)", dfnType="method"), ["static multi(a)"])
            # Explicit `static ` never falls back to a regular method.
            self.assertEqual(
                badDoc.widl.normalizedMethodNames("static multi(b)", "Amb2", dfnType="method"),
                ["static multi(b)"],
            )
            self.assertEqual(badDoc.widl.findMethods("Amb2/static multi(b)"), [])
        self.assertIn("Multiple methods on 'Amb2' match 'multi()'", badConsole)
        self.assertIn("  multi(b)", badConsole)
        self.assertIn("  multi(c)", badConsole)
        self.assertNotIn("  static multi(a)", badConsole)
        self.assertIn("Multiple local 'method' <dfn>s for 'Amb2' have the same linking text 'dup(a)'.", badConsole)


class TestCddlProcessing(unittest.TestCase):
    """Covers cddl002, cddl003, cddl004, cddl005."""

    def test_cddl_builder_covers_all_cddlparser_ast_subclasses(self) -> None:
        import ast as pyAst  # noqa: PLC0415
        import inspect  # noqa: PLC0415
        import textwrap  # noqa: PLC0415

        import cddlparser  # noqa: PLC0415

        from bikeshed.cddl import CDDLBuilder  # noqa: PLC0415

        # Extract the exact `cddlparser.ast.<Class>` types matched in `CDDLBuilder._visit`.
        tree = pyAst.parse(textwrap.dedent(inspect.getsource(CDDLBuilder._visit)))  # pylint: disable=protected-access
        matchedTypes: list[type[cddlparser.ast.CDDLNode]] = []
        for stmt in pyAst.walk(tree):
            if isinstance(stmt, pyAst.Match):
                for case in stmt.cases:
                    if isinstance(case.pattern, pyAst.MatchClass) and isinstance(case.pattern.cls, pyAst.Attribute):
                        clsObj = getattr(cddlparser.ast, case.pattern.cls.attr)
                        matchedTypes.append(clsObj)
        self.assertTrue(matchedTypes)

        # Every concrete `CDDLNode` subclass must be handled by one of the `match` cases.
        abstractBases = {cddlparser.ast.CDDLNode, cddlparser.ast.WrappedNode, cddlparser.ast.TokenNode}
        allSubclasses: list[type[cddlparser.ast.CDDLNode]] = []
        stack = list(cddlparser.ast.CDDLNode.__subclasses__())
        while stack:
            sub = stack.pop()
            allSubclasses.append(sub)
            stack.extend(sub.__subclasses__())

        handledTuple = tuple(matchedTypes)
        unhandled = [
            sub.__name__ for sub in allSubclasses if sub not in abstractBases and not issubclass(sub, handledTuple)
        ]
        self.assertEqual(unhandled, [], f"Unhandled cddlparser.ast.CDDLNode subclasses: {unhandled}")

    def test_cddl_integer_keys_modules_paths_and_warnings(self) -> None:
        # Covers cddl002 and cddl003
        body = """
- <dfn cddl-module>local end</dfn>
- <dfn cddl-module>remote end</dfn>

<xmp class=cddl data-cddl-module="all">
all = agent-info / webExtension.ExtensionBase64Encoded
</xmp>

<xmp class=cddl data-cddl-module="local end">
agent-info = {
  0: text ; display-name
  1: text ; model-name
  2: [* agent-capability] ; capabilities
}
agent-capability = &(
  receive-audio: 1
  receive-video: 2
)
</xmp>

<xmp class=cddl data-cddl-module="remote end">
webExtension.ExtensionBase64Encoded = {
  type: "base64",
  value: text,
}
</xmp>

<xmp class=cddl>
barewords = {
  bare: [+ float],
  "word": int,
}
anon1 = [("v1" / "v2")]
anon2 = {
  key: "v1" / "v2" / "unique"
}
nested = {
  key1: {
    key2: "nested"
  }
}
warn = [ (dupl: "val"), "dupl" ]
</xmp>

<p id=good>
{^local end^}
{^agent-capability/receive-audio^}
{^agent-capability/receive-video|Alt video^}
{^bare^} {^"bare"^} {^word^} {^"word"^}
{^"unique"^}
{^anon1/"v1"^} {^anon2/key/"v2"^} {^nested/key1/key2/"nested"^}
<a cddl-key for=warn>dupl</a> <a cddl-value for=warn>dupl</a>
</p>

<p id=bad>{^key/"unique"^} {^key2/"nested"^}</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pGood = find("#good", doc)
            assert pGood is not None
            self.assertEqual(h.findByClass(pGood, "link-error"), [])
            links = h.findByTag(pGood, "a")
            self.assertEqual(links[0].get("href"), "#cddl-module-local-end")
            self.assertEqual(links[2].textContent(), "Alt video")
            # bare and "bare" resolve to the same target; word and "word" resolve to the same target
            self.assertEqual(links[3].get("href"), links[4].get("href"))
            self.assertEqual(links[5].get("href"), links[6].get("href"))
            # Explicit cddl-key vs cddl-value disambiguate warn/dupl
            self.assertEqual(links[-2].get("href"), "#cddl-key-warn-dupl")
            self.assertEqual(links[-1].get("href"), "#cddl-value-warn-dupl")

            pBad = find("#bad", doc)
            assert pBad is not None
            self.assertEqual(len(h.findByClass(pBad, "link-error")), 2)

            # `all` module definition must NOT appear in the generated CDDL index
            cddlIndex = find("#cddl-index", doc)
            assert cddlIndex is not None
            self.assertNotIn("all =", cddlIndex.textContent())

            # External tools (e.g. Reffy) read module membership from the published spec
            self.assertIn('data-cddl-module="local end"', doc.serialize() or "")

        self.assertRegex(
            console,
            r'LINE \d+:\d+: CDDL value dupl defined in type "warn" creates a duplicate with a CDDL key\.',
        )
        self.assertIn("No 'cddl' refs found for '\"unique\"'.", console)
        self.assertIn("No 'cddl' refs found for '\"nested\"'.", console)

    def test_cddl_generic_parameters_and_duplicate_value_fatal(self) -> None:
        # Covers cddl004 and cddl005
        body = """
<xmp class=cddl>
one-or-more<T> = T / [ 2* T ]
two-or-more<T> = [ 2* T ]
generic = "generic"
scoped<generic> = generic
usage = scoped<generic>
T<T> = {
  T: T
}
error = [ "dupl", "dupl" ]
</xmp>

<p id=gen>{^one-or-more^} {^T/T^} <a cddl-parameter for=T>T</a></p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pGen = find("#gen", doc)
            assert pGen is not None
            links = h.findByTag(pGen, "a")
            self.assertEqual(
                [a.get("href") for a in links],
                ["#cddl-type-one-or-more", "#cddl-key-t-t", "#cddl-parameter-t-t"],
            )
            # Duplicate "dupl" in `error` creates only one dfn
            duplDfns = [d for d in h.findByTag(doc, "dfn") if d.get("data-dfn-for") == "error"]
            self.assertEqual(len(duplDfns), 1)
        self.assertRegex(
            console,
            r'LINE \d+:\d+: CDDL value dupl defined in type "error" creates a duplicate and cannot be referenced\.',
        )

    def test_cddl_invalid_blocks_report_distinct_line_numbers(self) -> None:
        body = """
<pre class=cddl>
EmptyResult
</pre>

<pre class=cddl>
EmptyResult
</pre>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pass
        self.assertEqual(console.count("Invalid CDDL block"), 2)
        self.assertEqual(
            len([line for line in console.splitlines() if "CDDL syntax error" in line and line.startswith("LINE ")]),
            2,
        )


class TestSyntaxHighlighting(unittest.TestCase):
    """Covers highlight001, highlight002, highlight004, highlight005, highlight006, and lexer001."""

    def test_grammar_manager_all_builtins_aliases_and_parseGrammarText(self) -> None:
        mgr = HighlightGrammarManager()
        self.assertGreater(len(mgr.builtins), 100)
        # Every built-in grammar JSON must load cleanly and declare a scopeName
        for lang in sorted(mgr.builtins):
            grammar = mgr.getGrammar(lang)
            self.assertIsNotNone(grammar, f"Built-in grammar {lang!r} failed to load")
            assert grammar is not None
            self.assertIsInstance(grammar.get("scopeName"), str, f"Grammar {lang!r} missing scopeName")
        # Every alias must resolve to a valid built-in grammar
        for alias in sorted(LANGUAGE_ALIASES):
            self.assertTrue(mgr.hasGrammar(alias), f"Alias {alias!r} has no grammar")

        # Selective dependency loading doesn't include unrelated grammars
        subset = mgr.getGrammarsForLanguages(["python", "rust", "css"])
        self.assertTrue({"python", "rust", "css"} <= set(subset))
        self.assertNotIn("webidl", subset)

        # parseGrammarText requires a strict JSON object and reports clear errors otherwise
        self.assertEqual(parseGrammarText('{"scopeName": "source.x"}')["scopeName"], "source.x")
        with self.assertRaisesRegex(ValueError, "must be valid JSON"):
            parseGrammarText('// comment\nexport default {"scopeName": "source.y"};')
        with self.assertRaisesRegex(ValueError, "must be valid JSON"):
            parseGrammarText("{'scopeName': 'source.z', 'flag': true}")
        with self.assertRaisesRegex(ValueError, "must be a JSON object"):
            parseGrammarText('["not", "an", "object"]')
        with self.assertRaisesRegex(ValueError, "must be valid JSON"):
            parseGrammarText("not valid grammar")

    def test_highlight_features_custom_grammar_precedence_markup_and_unknown_lang(self) -> None:
        # Covers highlight001, 002, 004, 005, 006, and lexer001
        body = """
<pre class=highlight-grammar for=mytest>
{
  "scopeName": "source.mytest",
  "patterns": [{"match": "\\\\bfoo\\\\b", "name": "keyword.control"}]
}
</pre>

<pre id=p-custom highlight=mytest>foo bar</pre>

<pre id=p-css highlight=css>
element { property: -10e-20%; property: 1.0e2.0ex; }
</pre>

<p><code id=c-html highlight="html"> &lt;ruby><wbr>&lt;rb>&#x200b;旧&lt;/ruby></code></p>

<pre id=p-cddl highlight=cddl>person = { name: tstr, count: 42 }</pre>

<pre id=p-markup highlight=js>
func<span>ti</span>on f() {
    <a href="https://example.com/const">const</a> x = "hel<span>lo</span>";
    /* <em>cross</em> */
}
</pre>

<div highlight=js>
    <pre id=p-inherit>const x = 1;</pre>
    <pre id=p-nohl nohighlight>const y = 2;</pre>
</div>

<pre id=p-lang-py class="lang-py">def foo(): pass</pre>
<pre id=p-override class="lang-py" highlight=rust>fn main() {}</pre>
<pre id=p-lang-nohl class="lang-py" nohighlight>def bar(): pass</pre>
<pre id=p-inner-nohl highlight=js><code id=c-inner-nohl nohighlight>const z = 3;</code></pre>
<pre id=p-unknown highlight=ada>X := 42;</pre>
"""
        doc, console = _preprocessSpec(body)
        self.assertIn("'ada' isn't a known syntax-highlighting language.", console)
        with doc:
            expectedLangs = {
                "p-custom": "mytest",
                "p-css": "css",
                "c-html": "html",
                "p-cddl": "cddl",
                "p-markup": "javascript",
                "p-inherit": "javascript",
                "p-lang-py": "python",
                "p-override": "rust",
            }
            for eid, lang in expectedLangs.items():
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"), f"#{eid} missing highlight class")
                self.assertEqual(el.get("data-language"), lang, f"#{eid} wrong data-language")
                self.assertFalse(el.hasAttr("highlight"))

            # nohighlight blocks must NOT get highlighted; once an outer <pre> is activated,
            # a nested <code nohighlight> cannot override it.
            for eid in ("p-nohl", "p-lang-nohl"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertFalse(el.hasClass("highlight"))
                self.assertFalse(el.hasAttr("nohighlight"))
            pInner = find("#p-inner-nohl", doc)
            cInner = find("#c-inner-nohl", doc)
            assert pInner is not None and cInner is not None
            self.assertEqual(pInner.get("data-language"), "javascript")
            self.assertIsNone(cInner.get("data-language"))

            # HTML highlighting preserved <wbr>, leading space, and zero-width space
            cHtml = find("#c-html", doc)
            assert cHtml is not None
            self.assertIsNotNone(h.findFirstByTag(cHtml, "wbr"))
            self.assertTrue(cHtml.textContent().startswith(" <ruby>"))
            self.assertIn("\u200b", cHtml.textContent())

            # Inline markup inside highlighted code is preserved intact
            pMarkup = find("#p-markup", doc)
            assert pMarkup is not None
            self.assertEqual(len(h.findByTag(pMarkup, "span")), 2)
            self.assertEqual(len(h.findByTag(pMarkup, "a")), 1)
            self.assertEqual(len(h.findByTag(pMarkup, "em")), 1)

            # Unknown highlight languages emit an error and are left unhighlighted
            pUnknown = find("#p-unknown", doc)
            assert pUnknown is not None
            self.assertFalse(pUnknown.hasClass("highlight"))
            self.assertIsNone(pUnknown.get("data-language"))
            self.assertEqual(h.findByTag(pUnknown, "c-"), [])

            # Custom grammar `mytest` is inlined into the highlighter script payload
            scripts = "\n".join(s.textContent() for s in h.findByTag(doc, "script"))
            self.assertIn("source.mytest", scripts)

        # File-backed Highlight Grammar metadata loads relative to doc.inputSource without caching doc on the manager
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpPath = Path(tmpdir)
            (tmpPath / "custom.json").write_text('{"scopeName": "source.fromfile", "patterns": []}', encoding="utf-8")
            specPath = tmpPath / "spec.bs"
            specPath.write_text(
                BASE_METADATA.format(extra="Highlight Grammar: fromfile custom.json")
                + "\n<pre id=p-file highlight=fromfile>hello</pre>\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with (
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"),
                Spec(
                    inputFilename=str(specPath),
                    fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                    testing=True,
                ) as fileDoc,
            ):
                fileDoc.preprocess()
                scripts = "\n".join(s.textContent() for s in h.findByTag(fileDoc, "script"))
                self.assertIn("source.fromfile", scripts)
            self.assertEqual(buf.getvalue(), "")

    def test_bikeshed_builtin_grammar_and_alias(self) -> None:
        mgr = HighlightGrammarManager()
        self.assertEqual(mgr.normalizeLanguage("bikeshed"), "bikeshed")
        self.assertEqual(mgr.normalizeLanguage("bs"), "bikeshed")
        self.assertTrue(mgr.hasGrammar("bikeshed"))
        self.assertTrue(mgr.hasGrammar("bs"))

        subset = mgr.getGrammarsForLanguages(["bs"])
        self.assertEqual(set(subset.keys()), {"bikeshed"})
        self.assertEqual(subset["bikeshed"]["scopeName"], "source.bikeshed")

        body = """
<xmp id=p-bs highlight=bs>
<pre class=metadata>
Title: Example
</pre>
See [=foo=] and ''color: <<length>>''.
</xmp>

<pre id=p-bikeshed class="lang-bikeshed">
# Heading {#id}
</pre>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            for eid in ("p-bs", "p-bikeshed"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"))
                self.assertEqual(el.get("data-language"), "bikeshed")
            scripts = "\n".join(s.textContent() for s in h.findByTag(doc, "script"))
            self.assertIn("source.bikeshed", scripts)

    def test_explicit_highlight_and_nohighlight_precedence_with_default_highlight(self) -> None:
        body = """
<div nohighlight>
    <pre id=p-def-nohl>const a = 1;</pre>
    <pre id=p-def-explicit highlight=css>body { color: red; }</pre>
    <pre id=p-def-nohl-code><code id=c-opt-in-inherited highlight=css>a {}</code></pre>
    <pre id=p-def-idl class="idl">
    [Exposed=Window]
    interface NoHlIface {};
    </pre>
    <pre id=p-def-idl-explicit class="idl" highlight="idl">
    [Exposed=Window]
    interface HlIface {};
    </pre>
</div>

<pre id=p-explicit-nohl nohighlight><code id=c-opt-in-explicit highlight=css>b {}</code></pre>
<pre id=p-activated-default><code id=c-bound-default highlight=css>body { margin: 0; }</code></pre>
<pre id=p-activated-pre highlight=js><code id=c-bound-pre highlight=css>body { padding: 0; }</code></pre>
<pre id=p-activated-nohl highlight=js><code id=c-bound-nohl nohighlight>plain</code></pre>
<pre id=p-activated-nested highlight=js><code nohighlight><code id=c-bound-deep highlight=css>c {}</code></code></pre>
<p><code id=c-outer-hl highlight=js><code id=c-inner-bound highlight=css>d {}</code></code></p>
<p><code id=c-outer-nohl nohighlight><code id=c-inner-opt-in highlight=css>e {}</code></code></p>
"""
        doc, console = _preprocessSpec(body, extraMeta="Default Highlight: js")
        self.assertEqual(console, "")
        with doc:
            pDefNohl = find("#p-def-nohl", doc)
            pDefExplicit = find("#p-def-explicit", doc)
            pDefIdl = find("#p-def-idl", doc)
            pDefIdlExplicit = find("#p-def-idl-explicit", doc)
            assert (
                pDefNohl is not None
                and pDefExplicit is not None
                and pDefIdl is not None
                and pDefIdlExplicit is not None
            )
            self.assertFalse(pDefNohl.hasClass("highlight"))
            self.assertEqual(pDefNohl.get("data-language"), "none")

            self.assertTrue(pDefExplicit.hasClass("highlight"))
            self.assertEqual(pDefExplicit.get("data-language"), "css")

            # `<pre class="idl">` keeps its `.highlight` styling hook from markupIDL, but
            # `<div nohighlight>` suppresses highlighting via `data-language="none"` on both `<pre>` and its `<code>`.
            self.assertEqual(pDefIdl.get("data-language"), "none")
            idlCodes = h.findByTag(pDefIdl, "code")
            self.assertTrue(idlCodes)
            for code in idlCodes:
                self.assertEqual(code.get("data-language"), "none")

            self.assertTrue(pDefIdlExplicit.hasClass("highlight"))
            self.assertEqual(pDefIdlExplicit.get("data-language"), "webidl")
            for code in h.findByTag(pDefIdlExplicit, "code"):
                self.assertIsNone(code.get("data-language"))

            # Children of non-activated highlightables (inherited or explicit nohighlight) can opt into highlighting.
            for eid in ("c-opt-in-inherited", "c-opt-in-explicit", "c-inner-opt-in"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"), eid)
                self.assertEqual(el.get("data-language"), "css", eid)

            # Once an ancestor highlightable activates (from Default Highlight or explicit highlight),
            # descendants cannot override its language or turn off highlighting.
            for eid in (
                "p-activated-default",
                "p-activated-pre",
                "p-activated-nohl",
                "p-activated-nested",
                "c-outer-hl",
            ):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"), eid)
                self.assertEqual(el.get("data-language"), "javascript", eid)
            for eid in ("c-bound-default", "c-bound-pre", "c-bound-nohl", "c-bound-deep", "c-inner-bound"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertFalse(el.hasClass("highlight"), eid)
                self.assertIsNone(el.get("data-language"), eid)

        # Without Default Highlight, a plain <pre> is default no-highlight so a child <code highlight=css> opts in.
        docDefaultOff, consoleDefaultOff = _preprocessSpec(
            "<pre id=p-plain><code id=c-opt-in-default highlight=css>body {}</code></pre>",
        )
        self.assertEqual(consoleDefaultOff, "")
        with docDefaultOff:
            pPlain = find("#p-plain", docDefaultOff)
            cOptIn = find("#c-opt-in-default", docDefaultOff)
            assert pPlain is not None and cOptIn is not None
            self.assertFalse(pPlain.hasClass("highlight"))
            self.assertIsNone(pPlain.get("data-language"))
            self.assertTrue(cOptIn.hasClass("highlight"))
            self.assertEqual(cOptIn.get("data-language"), "css")


class TestPreAndSimpledef(unittest.TestCase):
    """Covers pre001, pre002, pre004."""

    def test_pre_indent_stripping(self) -> None:
        # Covers pre001
        body = (
            "<pre id=p1>\nfoo\nbar\n\ttab-indented\n    four-space indented\nbaz\n</pre>\n\n"
            + "\t<pre id=p2>\n\tIndented element,\n\tcontent at same level.\n\t\tFurther.\n\tBack.\n\t</pre>\n\n"
            + "\t<pre id=p3>\n\t\tIndented past element.\n\t\t\tFurther.\n\t\tBack.\n\t</pre>\n\n"
            + "\t<pre id=p4>\n\t\tFirst line deeper.\n\tNormal line.\n\t</pre>\n\n"
            + "\t<pre id=p5>\n\t\tTwice.\n\tOnce.\nZero.\n\t</pre>\n"
        )
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            p1 = find("#p1", doc)
            p2 = find("#p2", doc)
            p3 = find("#p3", doc)
            p4 = find("#p4", doc)
            p5 = find("#p5", doc)
            assert p1 is not None and p2 is not None and p3 is not None and p4 is not None and p5 is not None
            self.assertEqual(p1.textContent(), "foo\nbar\n  tab-indented\n    four-space indented\nbaz\n")
            self.assertEqual(p2.textContent(), "Indented element,\ncontent at same level.\n  Further.\nBack.\n")
            self.assertEqual(p3.textContent(), "Indented past element.\n  Further.\nBack.\n")
            self.assertEqual(p4.textContent(), "  First line deeper.\nNormal line.\n")
            self.assertEqual(p5.textContent(), "    Twice.\n  Once.\nZero.\n")

    def test_bs_opaque_block_dedent_and_inline_preservation(self) -> None:
        body = (
            "<div id=op-block bs-opaque>\n    line 1\n      line 2\n</div>\n\n"
            + "<pre id=outer-pre>\n  outer 1\n  <div id=inner-op bs-opaque>\n      inner 1\n      inner 2\n  </div>\n  outer 2\n</pre>\n\n"
            + "<p id=inline-p>` ` and `  spaced` and <span id=op-span bs-opaque>  keep  </span></p>\n"
        )
        doc, console = _preprocessSpec(body, extraMeta="Markup Shorthands: markdown yes")
        self.assertEqual(console, "")
        with doc:
            opBlock = find("#op-block", doc)
            outerPre = find("#outer-pre", doc)
            innerOp = find("#inner-op", doc)
            inlineP = find("#inline-p", doc)
            opSpan = find("#op-span", doc)
            assert (
                opBlock is not None
                and outerPre is not None
                and innerOp is not None
                and inlineP is not None
                and opSpan is not None
            )
            self.assertEqual(opBlock.textContent(), "\nline 1\n  line 2\n")
            self.assertEqual(innerOp.textContent(), "\ninner 1\ninner 2\n")
            self.assertEqual(outerPre.children[0], "outer 1\n")
            self.assertEqual(outerPre.children[-1], "\nouter 2\n")
            codes = h.findByTag(inlineP, "code")
            self.assertEqual([c.textContent() for c in codes], [" ", "  spaced"])
            self.assertEqual(opSpan.textContent(), "  keep  ")

    def test_xmp_works_for_metadata_plain_idl_and_propdef(self) -> None:
        # Covers pre002
        bsText = """<h1>Foo</h1>

<xmp class=metadata>
Group: test
Shortname: xmp-test
Level: 1
Status: LS
ED: http://example.com/xmp
Abstract: Testing xmp blocks.
Editor: Example Editor
Date: 1970-01-01
</xmp>

<xmp id=x-plain>
foo
\ttab-indented
</xmp>

<xmp class=idl unmatched-idl-dfn>
[Exposed=Window]
namespace Foo {
    // <length>
    sequence<Foo> foo(DOMString foo);
};
</xmp>

<xmp class=propdef>
\tName: justify-self
\tValue: auto | normal | stretch
\tInitial: auto
\tApplies to: block-level boxes
\tInherited: no
\tPercentages: n/a
\tComputed value: specified value
\tAnimation type: discrete
</xmp>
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
            self.assertEqual(doc.md.shortname, "xmp-test")
            xPlain = find("#x-plain", doc)
            assert xPlain is not None
            self.assertEqual(xPlain.tag, "pre")
            self.assertEqual(xPlain.textContent(), "foo\n  tab-indented\n")
            self.assertIsNotNone(find("#namespacedef-foo", doc))
            self.assertIsNotNone(find("#propdef-justify-self", doc))
        self.assertEqual(buf.getvalue(), "")

    def test_simpledef_merging_colon_splitting_html_and_escaping(self) -> None:
        # Covers pre004
        body = """
<pre class=simpledef>
key1: val1
key1: val2
key2: val1
key1: val3 merges with the others
key3:: first : splits the key from val
f&amp;o: HTML entities allowed
<code>foo</code>: HTML code allowed
<code>foo:</code>: But no HTML parsing - first literal : splits key from val.
<code>foo&#x3a;</code>: Escaping works, tho.
</pre>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            tbl = find("table.simpledef", doc)
            assert tbl is not None
            rows = [(h.findFirstByTag(tr, "th"), h.findFirstByTag(tr, "td")) for tr in h.findByTag(tbl, "tr")]
            pairs = [(th.textContent(), td.textContent()) for th, td in rows if th is not None and td is not None]
            self.assertEqual(
                pairs,
                [
                    ("key1:", "val1\nval2\nval3 merges with the others"),
                    ("key2:", "val1"),
                    ("key3:", ": first : splits the key from val"),
                    ("f&o:", "HTML entities allowed"),
                    ("foo:", "HTML code allowed"),
                    ("foo:", ": But no HTML parsing - first literal : splits key from val."),
                    ("foo::", "Escaping works, tho."),
                ],
            )
        self.assertIn("<code> element was still open", console)
        self.assertIn("Saw an end tag </code>", console)

    def test_propdef_and_descdef_attrs_are_stored_raw_without_double_escaping(self) -> None:
        doc, _ = _preprocessSpec("<p>placeholder</p>")
        with doc:
            propTable = datablocks.transformPropdef(
                'Name: foo&amp;"bar"\nValue: auto\nInitial: auto\nInherited: no\nAnimation type: discrete\n',
                h.E.pre(),
                doc,
            )
            assert propTable is not None
            self.assertEqual(propTable.get("bs-link-for-hint"), 'foo&"bar"')

            descTable = datablocks.transformDescdef(
                'Name: baz\nFor: @rule&amp;"x"\'y\nValue: auto\nInitial: auto\n',
                h.E.pre(),
                doc,
            )
            assert descTable is not None
            self.assertEqual(descTable.get("data-dfn-for"), '@rule&"x"\'y')
            serialized = h.outerHTML(descTable)
            self.assertIn('data-dfn-for="@rule&amp;&quot;x&quot;\'y"', serialized)
            self.assertNotIn("&amp;amp;", serialized)
            self.assertNotIn("&amp;quot;", serialized)
            self.assertNotIn("&amp;apos;", serialized)
            doc.body.appendChild(descTable)
            fullHtml = doc.serialize()
            assert fullHtml is not None
            self.assertIn('data-dfn-for="@rule&amp;&quot;x&quot;&apos;y"', fullHtml)


if __name__ == "__main__":
    unittest.main()
