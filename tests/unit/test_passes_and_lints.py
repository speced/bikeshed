from __future__ import annotations

import io
import unittest
from unittest import mock

import requests

from bikeshed import InputSource, Spec, h, outline, retrieve
from bikeshed import messages as m
from bikeshed.lint.brokenLinks import brokenLinks
from tests.unit.dom_selectors import find, findAll

BASE_METADATA = """<pre class=metadata>
Title: Pass Unit Test
Group: test
Shortname: pass-test
Level: 1
Status: LS
ED: http://example.com/pass-test
Abstract: Testing passes and lints.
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


class TestVarsAndAlgorithms(unittest.TestCase):
    """Covers var001, var002, algorithm001."""

    def test_var_shorthand_grammar_pipes_multiline_and_single_use_warnings(self) -> None:
        body = """
Let |var| be a string.
Reverse |var| and return the result.

Here's |a|, a single char.
Here's |ab|, two chars.
Here's |abc|, three chars.

Here's some grammar: foo | bar | baz | qux
Here's some more: foo || bar || baz || qux

Here's |foo bar|, multi word.
Here's |foo-bar|, dashed.
Here's a "real" <var>foo bar</var>.

Here's one with a linebreak: <var>foo
bar with a linebreak</var>.
This one has no linebreak: |foo bar with a linebreak|.
"""
        doc, console = _preprocessSpec(body)
        with doc:
            main = h.findFirstByTag(doc, "main")
            assert main is not None
            varTexts = [v.textContent() for v in h.findByTag(main, "var")]
            self.assertEqual(
                varTexts,
                [
                    "var",
                    "var",
                    "a",
                    "ab",
                    "abc",
                    "foo bar",
                    "foo-bar",
                    "foo bar",
                    "foo\nbar with a linebreak",
                    "foo bar with a linebreak",
                ],
            )
            self.assertIn("foo | bar | baz | qux", main.textContent())
            self.assertIn("foo || bar || baz || qux", main.textContent())
        for single in ("'a'", "'ab'", "'abc'", "'foo-bar'"):
            self.assertIn(f"The var {single} (in global scope) is only used once.", console)
        self.assertNotIn("The var 'var'", console)
        self.assertNotIn("The var 'foo bar'", console)
        self.assertNotIn("foo bar with a linebreak", console)

    def test_algorithm_heading_and_container_auto_naming_and_scoping(self) -> None:
        body = """
<h2 id=alg1 algorithm="Make a string.">
  String creation
</h2>

Let |var| be a string.

<h2 id=alg2 algorithm>
  Make a non-string.
</h2>

Let |var| be anything.

<h3 id=sub>Subheading</h3>

<var>subvar</var>

<h2 id=more>More Stuff</h2>

<div algorithm>
\t<dfn>find more foo</dfn>
\t<var>foo</var>
</div>

<div algorithm>
\t<var>empty1</var>
</div>

<div algorithm>
\t<dfn>find even more foo</dfn>
\tbut also <dfn>find some bar</dfn>
\t<var>ambig</var>
</div>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            hAlg1 = find("#alg1", doc)
            hAlg2 = find("#alg2", doc)
            assert hAlg1 is not None and hAlg2 is not None
            self.assertEqual(hAlg1.get("data-algorithm"), "Make a string.")
            self.assertEqual(hAlg2.get("data-algorithm"), "Make a non-string.")
            divAlgs = [el for el in h.findByTag(doc, "div") if el.hasAttr("data-algorithm")]
            self.assertEqual([d.get("data-algorithm") for d in divAlgs], ["find more foo", "", ""])
        self.assertIn("The var 'var' (in algorithm 'Make a string.') is only used once.", console)
        self.assertIn("The var 'var' (in algorithm 'Make a non-string.') is only used once.", console)
        self.assertIn("The var 'subvar' (in global scope) is only used once.", console)
        self.assertIn("The var 'foo' (in algorithm 'find more foo') is only used once.", console)
        self.assertIn("Algorithm container has no name, and there is no <dfn> to infer one from.", console)
        self.assertIn("Algorithm container has no name, and there are too many <dfn>s", console)
        self.assertIn("Multiple declarations of the '' algorithm.", console)


class TestLints(unittest.TestCase):
    """Covers lint001, lint002, lint003."""

    def test_example_ids_missing_exposed_and_2119_lints(self) -> None:
        body = """
Note: You must warn about this.

Note: You <span class=allow-2119>must</span> silently allow this.

<div class=example>foo</div>
<div class=example id=bar>bar</div>

<xmp class=idl>
namespace Bad1 {};
[Exposed=Window] namespace Good1 {};
partial namespace Good1 {};

interface Bad2 {};
[Exposed=Window] interface Good2 {};
[NoInterfaceObject] interface Good3 {};
[LegacyNoInterfaceObject] interface GoodLegacy {};
partial interface Good2 {};
interface mixin GoodMixin {};

callback GoodCallbackFn = undefined ();
callback interface GoodCallbackNoConst {
    undefined handle();
};
[Exposed=Window]
callback interface GoodCallbackConst {
    const unsigned short OK = 1;
    undefined handle();
};
callback interface BadCallbackConst {
    const unsigned short NOPE = 1;
    undefined handle();
};
</xmp>
"""
        # `missing-exposed` is on by default at the `lint` level.
        doc, console = _preprocessSpec(
            body,
            extraMeta="Complain About: accidental-2119 yes, missing-example-ids yes",
        )
        with doc:
            pass
        self.assertIn("RFC2119 keyword in non-normative section", console)
        self.assertEqual(console.count("RFC2119 keyword in non-normative section"), 1)
        self.assertIn("Example is missing an ID.", console)
        self.assertEqual(console.count("Example is missing an ID."), 1)
        self.assertIn("The 'Bad1' namespace is missing an [Exposed] extended attribute.", console)
        self.assertIn("The 'Bad2' interface is missing an [Exposed] extended attribute.", console)
        self.assertIn("The 'BadCallbackConst' callback interface has constants, so it needs an [Exposed]", console)
        # Missing-exposed lints must report exact source lines
        self.assertRegex(console, r"LINE \d+: The 'Bad1' namespace is missing an \[Exposed\]")
        self.assertRegex(console, r"LINE \d+: The 'Bad2' interface is missing an \[Exposed\]")
        self.assertRegex(console, r"LINE \d+: The 'BadCallbackConst' callback interface has constants")
        for okName in (
            "Good1",
            "Good2",
            "Good3",
            "GoodLegacy",
            "GoodMixin",
            "GoodCallbackFn",
            "GoodCallbackNoConst",
            "GoodCallbackConst",
        ):
            self.assertNotIn(okName, console)

        # Verify `missing-exposed` logs at the `lint` level by default and can be opted out.
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="lint"):
            docLint = Spec(
                inputSource=InputSource.StringInputSource(
                    BASE_METADATA.format(extra="") + "\n" + body,
                    sourceName="<missing-exposed-lint>",
                ),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with docLint:
                docLint.preprocess()
                self.assertEqual(m.getState().categoryCounts["lint"], 3)
                self.assertEqual(m.getState().categoryCounts["warning"], 0)
        self.assertIn("Bad1", buf.getvalue())

        _, silencedConsole = _preprocessSpec(
            body,
            extraMeta="Complain About: missing-exposed no",
        )
        self.assertEqual(silencedConsole, "")

    def test_unmatched_idl_dfns_lint(self) -> None:
        """`unmatched-idl-dfns` is on by default at lint level and honors exclusions and `Ignored IDL Dfns`."""
        cleanBody = """
<xmp class=idl>
[Exposed=Window]
interface Widget {
\tconstructor(long seed);
\treadonly attribute long value;
\tundefined doThing(DOMString right);
\tgetter DOMString (unsigned long index);
};
dictionary WidgetInit {
\tboolean fast = false;
};
enum WidgetMode { "on", "off" };
</xmp>

<pre class=idl>
[Exposed=Window]
interface MergedWidget {
\tconst unsigned short <dfn const for=MergedWidget>KIND</dfn> = 1;
\treadonly attribute long <a href="#manual-linked">linked</a>;
\treadonly attribute long mergedAttr;
};
</pre>

<dfn interface>Widget</dfn>
<dfn constructor for=Widget>Widget(seed)</dfn>
<dfn attribute for="Widget, SubWidget">value</dfn>
<dfn method for=Widget>doThing(right)</dfn>
<dfn argument for="Widget/doThing(right)">right</dfn>
<dfn method for=Widget lt="__getter__(index)">indexed getter</dfn>
<dfn dict-member for=WidgetInit>fast</dfn>
<dfn enum-value for=WidgetMode>"on"</dfn>
<dfn attribute for=MergedWidget id=manual-linked>linked</dfn>
<dfn attribute for=MergedWidget>mergedAttr</dfn>

<dfn event for=Widget>change</dfn>
<dfn permission>"widgets"</dfn>
<dfn exception>WidgetError</dfn>
<dfn extended-attribute>WidgetAttr</dfn>
<dfn serializer for=Widget>toJSON</dfn>
<dfn iterator for=Widget>iter</dfn>
<dfn maplike for=Widget>entries</dfn>
<dfn setlike for=Widget>items</dfn>
<dfn attribute for=Widget>\\[[state]]</dfn>
<dfn method for=Widget>\\[[Run]](x)</dfn>
<dfn argument for="Widget/[[Run]](x)">x</dfn>
<dfn interface class=no-ref>NoRefIface</dfn>
<dfn interface ignore>IgnoredIface</dfn>
<dfn interface id=opt-out-self unmatched-idl-dfn>SelfOptOut</dfn>
<dfn interface bs-unmatched-idl-dfn>DirectBsOptOut</dfn>
<section id=opt-out-section unmatched-idl-dfn>
\t<ul dfn-type=interface>
\t\t<li><dfn>HistoricalIface</dfn></li>
\t</ul>
\t<p><dfn attribute for=Widget>historicalAttr</dfn></p>
</section>
"""
        cleanDoc, cleanConsole = _preprocessSpec(cleanBody)
        self.assertEqual(cleanConsole, "")
        with cleanDoc:
            optOutSelf = find("#opt-out-self", cleanDoc)
            optOutSection = find("#opt-out-section", cleanDoc)
            assert optOutSelf is not None and optOutSection is not None
            self.assertTrue(optOutSelf.hasAttr("bs-unmatched-idl-dfn"))
            self.assertFalse(optOutSelf.hasAttr("unmatched-idl-dfn"))
            self.assertTrue(optOutSection.hasAttr("bs-unmatched-idl-dfn"))
            self.assertFalse(optOutSection.hasAttr("unmatched-idl-dfn"))
            self.assertIn("SelfOptOut", cleanDoc.refs.localRefs.refs)
            self.assertIn("HistoricalIface", cleanDoc.refs.localRefs.refs)
            self.assertNotIn("unmatched-idl-dfn", h.outerHTML(cleanDoc.document))

        badBody = """
<xmp class=idl>
[Exposed=Window]
interface Widget {
\treadonly attribute long value;
\tundefined doThing(RefOnly right);
};
partial interface PartialOnly {
\treadonly attribute long extra;
};
</xmp>

<dfn method for=Widget>doThing(wrong)</dfn>
<dfn attribute for=Other>value</dfn>
<dfn interface>Ghost</dfn>
<dfn interface>PartialOnly</dfn>
<dfn interface>RefOnly</dfn>
<dfn enum-value for=ExtEnum>"alpha"</dfn>
<dfn enum-value for=ExtEnum>beta</dfn>
<dfn method for=ExtSheet>insertRule(rule, index)</dfn>
<dfn attribute for=ExtIface>prop</dfn>
<dfn argument for="ExtIface/run(a, b)">a</dfn>
"""
        expectedLabels = [
            "Widget/doThing(wrong)",
            "Other/value",
            "Ghost",
            "PartialOnly",
            "RefOnly",
            'ExtEnum/"alpha"',
            "ExtEnum/beta",
            "ExtSheet/insertRule(rule, index)",
            "ExtIface/prop",
            "ExtIface/run(a, b)/a",
        ]
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="lint"):
            docLint = Spec(
                inputSource=InputSource.StringInputSource(
                    BASE_METADATA.format(extra="Complain About: missing-manual-idl-dfns no") + "\n" + badBody,
                    sourceName="<unmatched-idl-lint>",
                ),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with docLint:
                docLint.preprocess()
                self.assertEqual(m.getState().categoryCounts["lint"], len(expectedLabels))
                self.assertEqual(m.getState().categoryCounts["warning"], 0)
        out = buf.getvalue()
        for label in expectedLabels:
            self.assertIn(f"Ignored IDL Dfns: {label}", out)

        # `Ignored IDL Dfns` is case-sensitive, preserves commas inside parens, allows quoted/unquoted
        # enum values, supports ignoring a whole owner (including its arguments), and ignores bare member names.
        _, partialConsole = _preprocessSpec(
            badBody,
            extraMeta=(
                'Ignored IDL Dfns: ghost, value, ExtSheet/insertRule(rule, index), ExtEnum/alpha, ExtEnum/"beta"\n'
                + "Ignored IDL Dfns: ExtIface, PartialOnly, RefOnly"
            ),
        )
        for suppressed in (
            "ExtSheet/insertRule(rule, index)",
            'ExtEnum/"alpha"',
            "ExtEnum/beta",
            "ExtIface/prop",
            "ExtIface/run(a, b)/a",
            "PartialOnly",
            "RefOnly",
        ):
            self.assertNotIn(f"Ignored IDL Dfns: {suppressed}", partialConsole)
        for remaining in ("Widget/doThing(wrong)", "Other/value", "Ghost"):
            self.assertIn(f"Ignored IDL Dfns: {remaining}", partialConsole)

        _, exactGhostConsole = _preprocessSpec(
            badBody,
            extraMeta="Ignored IDL Dfns: Ghost",
        )
        self.assertNotIn("Ignored IDL Dfns: Ghost", exactGhostConsole)

        _, disabledConsole = _preprocessSpec(
            badBody,
            extraMeta="Complain About: unmatched-idl-dfns no, missing-manual-idl-dfns no",
        )
        self.assertEqual(disabledConsole, "")

        # Also fires in specs without any IDL block at all.
        _, noIdlConsole = _preprocessSpec('<dfn attribute for="not an interface">name</dfn>')
        self.assertIn("Ignored IDL Dfns: not an interface/name", noIdlConsole)

        # Does not double-report duplicates or `for`-capitalization mismatches.
        dedupBody = """
<xmp class=idl>
[Exposed=Window]
interface CaseBox {
\treadonly attribute long size;
\treadonly attribute long dup;
};
</xmp>
<dfn attribute for=Casebox>size</dfn>
<dfn attribute for=CaseBox>dup</dfn>
<dfn attribute for=CaseBox>dup</dfn>
"""
        _, dedupConsole = _preprocessSpec(dedupBody)
        self.assertIn("differs only in capitalization", dedupConsole)
        self.assertIn("Multiple local 'attribute' <dfn>s", dedupConsole)
        self.assertNotIn("doesn't match any term in a local IDL block", dedupConsole)

    def test_missing_manual_idl_dfns_lint(self) -> None:
        """`missing-manual-idl-dfns` is on by default at lint level and honors exclusions and opt-outs."""
        cleanBody = """
<xmp class=idl>
typedef long WidgetId;
callback WidgetCallback = undefined (long code);
callback interface WidgetListener {
\tundefined handleWidget(long code);
};
dictionary WidgetInit {
\tboolean fast = false;
};
enum WidgetMode { "on", "off" };

[Exposed=Window]
interface Widget {
\tconstructor(long seed);
\tconst unsigned short READY = 1;
\treadonly attribute long value;
\tstringifier attribute DOMString label;
\tundefined doThing(DOMString right);
\tgetter DOMString (unsigned long index);
\t[Default] object toJSON();
\t[Exposed=Window,
\t Default] object altJSON();
\t[CEReactions, Reflect] attribute DOMString refPlain;
\t[CEReactions, Reflect="data-x"] attribute DOMString refNamed;
\t[CEReactions, ReflectURL] attribute USVString refUrl;
\t[CEReactions, ReflectNonNegative] attribute long refNonNeg;
\t[CEReactions, ReflectPositive] attribute unsigned long refPos;
\t[CEReactions, ReflectPositiveWithFallback] attribute unsigned long refPosFb;
};
</xmp>

<pre class=idl>
[Exposed=Window]
interface MergedClean {
\treadonly attribute long <dfn attribute for=MergedClean>inlineManual</dfn>;
\treadonly attribute long <a href="#manual-linked">linked</a>;
\treadonly attribute long matched;
\t[Default] object toJSON();
};
</pre>

<div class=example>
<xmp class=idl>
[Exposed=Window]
interface ExampleOnly {
\treadonly attribute long ignoredExample;
};
</xmp>
</div>

<pre class=idl data-no-idl>
[Exposed=Window]
interface NoIdlOnly {
\treadonly attribute long ignoredNoIdl;
};
</pre>

<div ignore>
<xmp class=idl>
[Exposed=Window]
interface IgnoredSubtree {
\treadonly attribute long ignoredAttr;
};
</xmp>
</div>

<pre class=idl unmatched-idl-dfn>
[Exposed=Window]
interface PreOptOut {
\treadonly attribute long preAttr;
\tundefined preMethod();
};
</pre>

<xmp class=idl unmatched-idl-dfn>
[Exposed=Window]
interface XmpOptOut {
\treadonly attribute long xmpAttr;
};
</xmp>

<script type=idl unmatched-idl-dfn>
[Exposed=Window]
interface ScriptOptOut {
\treadonly attribute long scriptAttr;
};
</script>

<section unmatched-idl-dfn>
<xmp class=idl>
[Exposed=Window]
interface SectionOptOut {
\treadonly attribute long sectionAttr;
};
</xmp>
</section>

<dfn attribute for=Widget>value</dfn>
<dfn attribute for=Widget>label</dfn>
<dfn method for=Widget>doThing(right)</dfn>
<dfn attribute for=MergedClean id=manual-linked>linked</dfn>
<dfn attribute for=MergedClean>matched</dfn>
"""
        cleanDoc, cleanConsole = _preprocessSpec(cleanBody)
        self.assertEqual(cleanConsole, "")
        with cleanDoc:
            self.assertIn("preAttr", cleanDoc.refs.localRefs.refs)
            self.assertIn("xmpAttr", cleanDoc.refs.localRefs.refs)
            self.assertIn("scriptAttr", cleanDoc.refs.localRefs.refs)
            self.assertIn("sectionAttr", cleanDoc.refs.localRefs.refs)
            self.assertNotIn("unmatched-idl-dfn", h.outerHTML(cleanDoc.document))
            self.assertNotIn("bs-idl-needs-manual-dfn", h.outerHTML(cleanDoc.document))

        # Place a merged IDL block before a plain-text block to verify document order.
        badBody = """
<pre class=idl>
[Exposed=Window]
interface FirstMerged {
\tconst unsigned short <dfn const for=FirstMerged>K</dfn> = 1;
\treadonly attribute long firstMissing;
};
</pre>

<xmp class=idl>
[Exposed=Window]
interface Base {
\treadonly attribute long value;
\t[ReflectSetter] attribute DOMString setterOnly;
\tattribute EventHandler onchange;
\tundefined run(long a, optional long b);
\tundefined overload(long x);
\tundefined overload(DOMString y);
\tundefined parse(DOMString s);
\tstatic undefined parse(DOMString s);
};
[Exposed=Window]
interface Sub : Base {
\tinherit attribute long value;
};
partial interface Base {
\treadonly attribute long extra;
};
interface mixin Mix {
\tundefined mixed();
};
[Exposed=Window]
namespace Tools {
\tundefined helper();
};
</xmp>

<dfn method for=Base>overload(x)</dfn>
"""
        expectedLabels = [
            "FirstMerged/firstMissing",
            "Base/value",
            "Base/setterOnly",
            "Base/onchange",
            "Base/run(a, b)",
            "Base/overload(y)",
            "Base/parse(s)",
            "Base/static parse(s)",
            "Sub/value",
            "Base/extra",
            "Mix/mixed()",
            "Tools/helper()",
        ]
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="lint"):
            docLint = Spec(
                inputSource=InputSource.StringInputSource(
                    BASE_METADATA.format(extra="") + "\n" + badBody,
                    sourceName="<missing-manual-idl-lint>",
                ),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with docLint:
                docLint.preprocess()
                self.assertEqual(m.getState().categoryCounts["lint"], len(expectedLabels))
                self.assertEqual(m.getState().categoryCounts["warning"], 0)
        outLines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(outLines), len(expectedLabels))
        for line, label in zip(outLines, expectedLabels, strict=True):
            self.assertIn(f"Ignored IDL Dfns: {label}", line)

        # `Ignored IDL Dfns` supports owners, exact members, optional-arg aliases, and clashing static
        # names, while staying case-sensitive and ignoring bare member names.
        _, partialConsole = _preprocessSpec(
            badBody,
            extraMeta=(
                "Ignored IDL Dfns: value, base, FirstMerged, Base/run(a), Base/static parse(s)\n"
                + "Ignored IDL Dfns: Base/setterOnly, Tools"
            ),
        )
        for suppressed in (
            "FirstMerged/firstMissing",
            "Base/run(a, b)",
            "Base/static parse(s)",
            "Base/setterOnly",
            "Tools/helper()",
        ):
            self.assertNotIn(f"Ignored IDL Dfns: {suppressed}", partialConsole)
        for remaining in (
            "Base/value",
            "Base/onchange",
            "Base/overload(y)",
            "Base/parse(s)",
            "Sub/value",
            "Base/extra",
            "Mix/mixed()",
        ):
            self.assertIn(f"Ignored IDL Dfns: {remaining}", partialConsole)

        _, disabledConsole = _preprocessSpec(
            badBody,
            extraMeta="Complain About: missing-manual-idl-dfns no",
        )
        self.assertEqual(disabledConsole, "")

        # Does not double-report `for`-capitalization mismatches in plain or merged IDL blocks,
        # unless the case warning itself is silenced via `Ignored IDL Case`.
        dedupBody = """
<xmp class=idl>
[Exposed=Window]
interface CaseBox {
\treadonly attribute long size;
};
</xmp>
<pre class=idl>
[Exposed=Window]
interface MergedCase {
\tconst unsigned short <dfn const for=MergedCase>K</dfn> = 1;
\treadonly attribute long width;
};
</pre>
<dfn attribute for=Casebox>size</dfn>
<dfn attribute for=Mergedcase>width</dfn>
"""
        _, dedupConsole = _preprocessSpec(dedupBody)
        self.assertEqual(dedupConsole.count("differs only in capitalization"), 2)
        self.assertNotIn("doesn't have a matching manual <dfn>", dedupConsole)

        _, ignoredCaseConsole = _preprocessSpec(
            dedupBody,
            extraMeta="Ignored IDL Case: CaseBox/size",
        )
        self.assertIn("Ignored IDL Dfns: CaseBox/size", ignoredCaseConsole)
        self.assertNotIn("Ignored IDL Dfns: MergedCase/width", ignoredCaseConsole)

    def test_mixed_indent_lint_ignores_opaque_and_metadata_blocks(self) -> None:
        tabLines = "\n".join("\tf" for _ in range(60))
        body = """
<pre class="link-defaults">
    spec:css-values-5; type:function; text:if()
</pre>

<pre>
  foo
</pre>

<script>
  "foo"
</script>

<style>
  .foo {}
</style>

\tThe following lines are all tab-indented.
""" + tabLines
        doc, console = _preprocessSpec(
            body,
            extraMeta="Abstract: Space-indented abstract\n        continuation line.",
        )
        with doc:
            pass
        self.assertEqual(console, "")

    def test_mixed_indent_lint_ignores_bs_opaque_in_non_markdown_and_macros(self) -> None:
        tabLines = "\n".join("\tf" for _ in range(60))
        body = """
<div bs-opaque>
  ignored inside bs-opaque
  <div>
    ignored inside nested div
  </div>
  still ignored after inner div
</div>

<div data-opaque>
  ignored inside data-opaque
</div>

  flagged outside opaque

""" + tabLines
        # Both block-markdown (checkLine) and non-block-markdown (checkNodes) ignore bs-opaque/data-opaque.
        for extraMeta in ("", "Markup Shorthands: markdown no"):
            doc, console = _preprocessSpec(body, extraMeta=extraMeta)
            with doc:
                pass
            self.assertEqual(console.count("Line starts with spaces, but document is tab-indented"), 1, extraMeta)

        # Multi-line macro expansion also routes through IndentChecker.checkNodes().
        macroVal = "\n".join(
            [
                "<div bs-opaque>",
                "  ignored in macro",
                "  <div>",
                "    nested",
                "  </div>",
                "  still ignored",
                "</div>",
                "  flagged in macro",
            ],
        )
        checker = h.IndentChecker(indentChar="\t", opaqueTags=h.DEFAULT_OPAQUE_ELEMENTS)
        cfg = h.ParseConfig(
            markdownBlock=True,
            markdownInline=True,
            macros={"OPAQUE-MACRO": macroVal},
        )
        h.initialDocumentParse("[OPAQUE-MACRO]\n", cfg, indentChecker=checker)
        self.assertEqual(len(checker.issues), 1)
        self.assertIn("Line starts with spaces", checker.issues[0].message)

    def test_broken_links_lint_with_mocked_http(self) -> None:
        body = """
<pre class=anchors>
url: https://bar.invalid; type: dfn; text: another invalid url
</pre>

<a href="http://foo.invalid">invalid url</a>
<a href="http://example.com">valid url</a>
<a href="http://slow.invalid">slow url</a>
<a href="mailto:test@example.com">email</a>
<a href="#local">local</a>
[=another invalid url=]
"""
        # Run preprocess without broken-links first, then invoke brokenLinks() directly under a mock.
        doc, _ = _preprocessSpec(
            body,
            extraMeta="Complain About: broken-links no\nLink Checker Timeout: 1 10",
        )
        with doc:
            doc.md.complainAbout["broken-links"] = True
            seenUrls: list[str] = []

            def fakeGet(url: str, timeout: float) -> mock.MagicMock:
                del timeout
                seenUrls.append(url)
                if url == "http://example.com":
                    resp = mock.MagicMock()
                    resp.status_code = 200
                    return resp
                if url == "http://example.com/pass-test":
                    resp = mock.MagicMock()
                    resp.status_code = 404
                    return resp
                if url == "http://slow.invalid":
                    timeoutMsg = "timed out"
                    raise requests.exceptions.Timeout(timeoutMsg)
                connMsg = "dns failure"
                raise requests.exceptions.ConnectionError(connMsg)

            buf = io.StringIO()
            with (
                mock.patch("bikeshed.lint.brokenLinks.requests.get", side_effect=fakeGet),
                m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"),
            ):
                brokenLinks(doc)
            console = buf.getvalue()

        self.assertNotIn("mailto:test@example.com", seenUrls)
        self.assertNotIn("#local", seenUrls)
        self.assertIn("Checking links, this may take a while...", console)
        self.assertIn("Got a 404 status when fetching the link for:\nhttp://example.com/pass-test", console)
        self.assertIn("The following link caused an error when I tried to request it:\nhttp://foo.invalid", console)
        self.assertIn("The following link caused an error when I tried to request it:\nhttps://bar.invalid", console)
        self.assertIn("Checking the following link timed out:\nhttp://slow.invalid", console)
        self.assertNotIn("http://example.com\n", console)
        self.assertIn("Done checking links!", console)


class TestForceCrossorigin(unittest.TestCase):
    """Covers force-crossorigin001."""

    def test_force_crossorigin_applies_and_respects_overrides(self) -> None:
        body = """
<img id=i1 src=foo>
<video id=v1 src=foo></video>
<audio id=a1 src=foo></audio>
<script id=s1 src=foo></script>
<link id=l1 href=foo>
<a id=anchor1 href=foo>foo</a>
<img id=i2 crossorigin="use-credentials" src=bar>
<img id=i3 nocrossorigin src=baz>
<div id=d1 nocrossorigin>
\t<img id=i4 src=baz>
</div>
"""
        doc, console = _preprocessSpec(body, extraMeta="Force Crossorigin: yes\nImage Auto Size: no")
        self.assertEqual(console, "")
        with doc:
            for eid in ("i1", "v1", "a1", "s1", "l1"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasAttr("crossorigin"), f"#{eid} should have crossorigin")
                self.assertEqual(el.get("crossorigin"), "")
            canonical = find('link[rel="canonical"]', doc)
            assert canonical is not None
            self.assertTrue(canonical.hasAttr("crossorigin"))
            anchor = find("#anchor1", doc)
            assert anchor is not None
            self.assertFalse(anchor.hasAttr("crossorigin"))
            i2 = find("#i2", doc)
            assert i2 is not None
            self.assertEqual(i2.get("crossorigin"), "use-credentials")
            for eid in ("i3", "i4"):
                el = find(f"#{eid}", doc)
                assert el is not None
                self.assertFalse(el.hasAttr("crossorigin"))
                self.assertFalse(el.hasAttr("nocrossorigin"))
            d1 = find("#d1", doc)
            assert d1 is not None
            self.assertFalse(d1.hasAttr("nocrossorigin"))


class TestCssProductionGrammarAndRanges(unittest.TestCase):
    """Covers css-production-grammar001 and css-production-range001."""

    def test_css_production_grammar_linking_contexts_and_exclusions(self) -> None:
        body = """
<dfn at-rule>@example</dfn>
<span id="skip"></span>

<pre id=p1 class=prod>
<dfn export>&lt;all-symbols></dfn> =
\ta ? | b ! || c && d &amp;&amp; e , f * + #
\t| g{2} | h{1,3} | i{2,} | j#{2} | k#{1,3} | l#{2,}
\t| <<integer [0, 10]>> | [GRAMMAR-PART]
\t| '+' '?' '|' '*' '#' '!' ',' '&&'
\t| <a id=skip1 href="#skip">a | b + c?</a>
\t| <a id=skip2 href="#skip">[GRAMMAR-PART]</a>
</pre>

<xmp id=p2 class=prod>
<xmp-prod> = foo | bar? && baz{1,2} | qux#{3} | '+'
</xmp>

```prod
<fenced-prod> = foo || bar* + baz! , qux{2,}
```

<pre class=propdef>
Name: example-prop
Value: foo | bar? && baz &amp;&amp; qux{1,2} | <<integer [0, 5]>>#
Initial: foo
Applies to: all elements
Inherited: no
Percentages: n/a
Computed value: specified keyword
Animation type: discrete
</pre>

<pre class="propdef partial">
Name: example-prop
New values: extra+ || more#{2,}
</pre>

<pre class=descdef>
Name: example-desc
For: @example
Value: alpha || beta* | gamma{3}
Initial: alpha
</pre>

<div id=p3 class=prod>div: foo | bar?</div>
<span id=p4 class=prod>span: foo | bar?</span>
<code id=p5 class=prod>code: foo | bar?</code>
<pre id=no4>plain pre: foo | bar?</pre>
"""
        doc, console = _preprocessSpec(body, extraMeta="Text Macro: GRAMMAR-PART foo | bar+")
        self.assertEqual(console, "")
        with doc:
            p1 = find("#p1", doc)
            assert p1 is not None
            grammarTexts = {a.textContent() for a in h.findByTag(p1, "a") if a.get("data-link-type") == "grammar"}
            self.assertTrue(
                {"?", "|", "!", "||", "&&", ",", "*", "+", "#", "{2}", "{1,3}", "{2,}", "#{2}", "#{1,3}", "#{2,}"}
                <= grammarTexts,
            )
            # Macro expanded inside <pre class=prod> produced grammar links, while explicit <a> did not nest links
            skip1 = find("#skip1", doc)
            skip2 = find("#skip2", doc)
            assert skip1 is not None and skip2 is not None
            self.assertEqual(skip1.textContent(), "a | b + c?")
            self.assertEqual(h.findByTag(skip1, "a"), [skip1])
            self.assertEqual(skip2.textContent(), "foo | bar+")
            self.assertEqual(h.findByTag(skip2, "a"), [skip2])
            # Quoted tokens stay literal
            self.assertIn("'+' '?' '|' '*' '#' '!' ',' '&&'", p1.textContent())

            # xmp.prod, fenced prod, propdef, partial propdef, and descdef all get grammar links
            p2 = find("#p2", doc)
            assert p2 is not None
            self.assertGreaterEqual(len([a for a in h.findByTag(p2, "a") if a.get("data-link-type") == "grammar"]), 5)
            for td in findAll("td.prod", doc):
                self.assertGreaterEqual(
                    len([a for a in h.findByTag(td, "a") if a.get("data-link-type") == "grammar"]),
                    3,
                )

            # div.prod, span.prod, and code.prod also get grammar links (deduped to span[id^=ref-for-] in same section)
            for eid in ("p3", "p4", "p5"):
                el = find(f"#{eid}", doc)
                assert el is not None
                linkedTexts = {
                    child.textContent()
                    for child in el.iterChildElements()
                    if child.get("data-link-type") == "grammar" or (child.get("id") or "").startswith("ref-for-")
                }
                self.assertEqual(linkedTexts, {"|", "?"})

            # Plain <pre> without class=prod does NOT get grammar links
            no4 = find("#no4", doc)
            assert no4 is not None
            self.assertEqual(h.findByTag(no4, "a"), [])

    def test_css_production_grammar_quoted_literals(self) -> None:
        body = """
<pre id=q-pre class=prod>
'||' | '&&' | '&amp;&amp;' | '&&=' | '{2}' | '{1, 3}' | '#{1, 3}' | '|=' | '*=' | '+'? | '||'? | '&lt;||' | don't | won't
</pre>

<xmp id=q-xmp class=prod>
'||' | '&&' | '&&=' | '{2}' | '{1, 3}' | '#{1, 3}' | '|=' | '*=' | '+'? | '||'? | ''foo'' | ''bar'' | don't | won't
</xmp>

```prod
'||' | '{2}' | '|=' | '||'?
```

<pre class=propdef>
Name: quoted-prop
Value: '||' | '|=' | '{2}' | '+'? | <<'quoted-prop'>> || auto
Initial: auto
Applies to: all elements
Inherited: no
Percentages: n/a
Computed value: specified keyword
Animation type: discrete
</pre>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            qPre = find("#q-pre", doc)
            assert qPre is not None
            preLinks = [a.textContent() for a in h.findByTag(qPre, "a") if a.get("data-link-type") == "grammar"]
            self.assertEqual(preLinks, ["|"] * 9 + ["?", "|", "?", "|", "|", "|"])

            qXmp = find("#q-xmp", doc)
            assert qXmp is not None
            xmpLinks = [a.textContent() for a in h.findByTag(qXmp, "a") if a.get("data-link-type") == "grammar"]
            self.assertEqual(xmpLinks, ["|"] * 8 + ["?", "|", "?", "|", "|", "|", "|"])

            fenced = [el for el in findAll("pre.prod", doc) if el.get("id") not in ("q-pre", "q-xmp")]
            self.assertEqual(len(fenced), 1)
            fencedLinks = [a.textContent() for a in h.findByTag(fenced[0], "a") if a.get("data-link-type") == "grammar"]
            self.assertEqual(fencedLinks, ["|", "|", "|", "?"])

            td = find("td.prod", doc)
            assert td is not None
            tdGrammar = [a.textContent() for a in h.findByTag(td, "a") if a.get("data-link-type") == "grammar"]
            self.assertEqual(tdGrammar, ["|", "|", "|", "?", "|", "||"])
            tdProps = [a.textContent() for a in h.findByTag(td, "a") if a.get("data-link-type") == "property"]
            self.assertEqual(tdProps, ["<'quoted-prop'>"])

    def test_css_production_range_normalization_and_errors(self) -> None:
        body = """
<<integer [1,10]>>

<<integer [ 1 , 10 ]>>

<<integer [1, ∞]>>

<<integer [∞, 1]>>

<<integer [1, Infinity]>>

<<integer [-Infinity, 1]>>

<<integer [-2, -1]>>

<<integer [−2, −1]>>

<<integer [-∞, 0]>>

<<integer [−∞, 0]>>

<<integer [-Infinity, 0]>>

<<integer [−Infinity, 0]>>

<<length [0, 10px]>>

<<length [-20px, Infinity]>>

<<length [−20px, Infinity]>>

<<something [0, 20long-unit]>>

<pre class=prod><<integer [0, 10]>></pre>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            main = h.findFirstByTag(doc, "main")
            assert main is not None
            prods = [el.textContent() for el in h.findByClass(main, "production")]
        self.assertEqual(
            prods,
            [
                "<integer [1,10]>",
                "<integer [1,10]>",
                "<integer [1,∞]>",
                "<integer [∞,1]>",
                "<integer [1,∞]>",
                "<integer [-∞,1]>",
                "<integer [-2,-1]>",
                "<integer [-2,-1]>",
                "<integer [-∞,0]>",
                "<integer [-∞,0]>",
                "<integer [-∞,0]>",
                "<integer [-∞,0]>",
                "<length [0,10px]>",
                "<length [-20px,∞]>",
                "<length [-20px,∞]>",
                "<something [0,20long-unit]>",
                "<integer [0,10]>",
            ],
        )
        self.assertIn("has a range whose start is equal or greater than its end", console)
        self.assertIn("No 'type' refs found for '<something>'.", console)


class TestDedupIdsAcrossPasses(unittest.TestCase):
    """Covers dedup-ids001."""

    def test_dedup_ids_headings_admonitions_dfns_idl_cddl_oldids_and_autolinks(self) -> None:
        body = """
<h2 id="early-heading">Early Heading</h2>

<h2 id="bp-heading" oldids="bp-old-dupe" boilerplate="custom">Boilerplate Heading</h2>

<h2 id="dup-heading">Duplicate Heading 1</h2>
<h2 id="dup-heading">Duplicate Heading 2</h2>

<span id="silent-dupe" bs-silently-dedup>Silent 1</span>
<span id="silent-dupe" bs-silently-dedup>Silent 2</span>

<span id="translated-dupe">Translated 1</span>
<span id="translated-dupe">Translated 2</span>

<p class="issue">Identical issue text for silent deduping.</p>
<p class="issue">Identical issue text for silent deduping.</p>

<div class="example">Identical example text for warning.</div>
<div class="example">Identical example text for warning.</div>

<dfn export>mid-term</dfn>
<dfn for="mid" export>term</dfn>

<dfn export>early heading</dfn>

<dfn export>dom-foo-collide</dfn>

<pre class="idl">
[Exposed=Window]
interface Foo {
    attribute long collide;
    undefined bar(long x);
    undefined bar(DOMString y);
};
</pre>

<dfn export>cddl-type-myrule</dfn>

<pre class="cddl">
myrule = int
</pre>

<span id="bp-old-dupe">Later span colliding with boilerplate oldids</span>

<h2 id="paneled-heading" dfn export>paneled heading</h2>

Linking to [=paneled heading=] first time, and [=paneled heading=] second time.

Linking to {{Foo/collide}}, {{Foo/bar(x)}}, and {{Foo/bar(y)}}.
"""
        doc, console = _preprocessSpec(
            body,
            extraMeta="Translate IDs: translated-dupe① custom-translated-id",
        )
        with doc:
            allIds = [el.get("id") for el in h.findByAttr(doc, "id")]
            # Every ID in the entire document must be unique after preprocessing
            self.assertEqual(len(allIds), len(set(allIds)))
            idSet = set(allIds)
            for expected in (
                "early-heading",
                "early-heading①",
                "dup-heading",
                "dup-heading①",
                "silent-dupe",
                "silent-dupe①",
                "translated-dupe",
                "custom-translated-id",
                "mid-term",
                "mid-term①",
                "dom-foo-collide",
                "dom-foo-collide①",
                "cddl-type-myrule",
                "cddl-type-myrule①",
                "bp-old-dupe",
                "bp-old-dupe①",
                "ref-for-paneled-heading",
                "ref-for-paneled-heading①",
            ):
                self.assertIn(expected, idSet, f"Missing expected id {expected!r}")

        for warned in (
            "'dup-heading'",
            "'translated-dupe'",
            "'early-heading'",
            "'mid-term'",
            "'dom-foo-collide'",
            "'cddl-type-myrule'",
            "'bp-old-dupe'",
        ):
            self.assertIn(warned, console)
        # Silent dedups (bs-silently-dedup and .issue) must NOT emit warnings
        self.assertNotIn("'silent-dupe'", console)
        self.assertNotIn("'issue-", console)
        # Duplicate .example DOES emit a warning
        self.assertIn("'example-", console)


class TestBlockquoteAndIgnoredElements(unittest.TestCase):
    """Covers issue #1211: headings inside <blockquote> and inherited `ignore`."""

    def test_blockquote_excludes_headings_but_keeps_dfns_and_issues(self) -> None:
        body = """
<h2 id="first">First Section</h2>

<blockquote>
  <h1>QUOTED TITLE</h1>
  <h2>Quoted Section</h2>
  <h5>Quoted Deep Heading</h5>
  <h3 dfn>quoted heading dfn</h3>
  <p>A monkeypatched <dfn>quoted term</dfn> referencing [=quoted term=].</p>
  <p class="issue">Real issue in quote.</p>
</blockquote>

<h2 id="second">Second Section</h2>

<p>Outside link to [=quoted term=].</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            # Quoted headings must not trigger missing-ID warnings or heading-level-jump errors.
            self.assertNotIn("Quoted Section", console)
            self.assertNotIn("Quoted Deep Heading", console)
            self.assertNotIn("Heading level jumps", console)

            # Document <h1> stays intact; quoted <h1> is not promoted and doesn't get .allcaps.
            h1s = h.findByTag(doc, "h1")
            self.assertEqual(len(h1s), 2)
            self.assertNotEqual(h1s[0].textContent().strip(), "QUOTED TITLE")
            self.assertEqual(h1s[1].textContent().strip(), "QUOTED TITLE")
            self.assertFalse(h1s[1].hasClass("allcaps"))

            # Section numbering skips quoted headings completely.
            first = h.idMap(doc)["first"]
            second = h.idMap(doc)["second"]
            self.assertEqual(first.get("data-level"), "1")
            self.assertEqual(second.get("data-level"), "2")

            bq = h.findFirstByTag(doc, "blockquote")
            assert bq is not None
            bqH2 = h.findFirstByTag(bq, "h2")
            assert bqH2 is not None
            self.assertFalse(bqH2.hasClass("heading"))
            self.assertFalse(bqH2.hasClass("settled"))
            self.assertIsNone(bqH2.get("data-level"))
            self.assertIsNone(bqH2.get("id"))
            self.assertIsNone(h.findFirstByClass(bqH2, "secno"))
            self.assertIsNone(h.findFirstByClass(bqH2, "self-link"))

            # Quoted heading is absent from ToC and outline.
            toc = h.findFirstByClass(doc, "toc")
            assert toc is not None
            self.assertNotIn("Quoted Section", toc.textContent())
            self.assertNotIn("Quoted Deep Heading", toc.textContent())
            outlineTexts = [el.textContent().strip() for el in outline.collectHeadings(doc)]
            self.assertFalse(any("Quoted" in txt or "QUOTED" in txt for txt in outlineTexts))

            # Quoted heading-dfn is not registered, while plain <dfn> inside <blockquote> still is.
            dfnIds = {el.get("id") for el in h.findDfns(doc)}
            self.assertIn("quoted-term", dfnIds)
            self.assertNotIn("quoted-heading-dfn", dfnIds)
            quotedDfn = h.idMap(doc)["quoted-term"]
            # Quoted <h2> must not shadow the enclosing section for relevantHeadings or link section names.
            self.assertEqual(h.headingLevelOfElement(quotedDfn), "1")
            bqLink = h.findFirstByTag(bq, "a")
            assert bqLink is not None
            self.assertEqual(bqLink.get("href"), "#quoted-term")
            linkSections = h.collectLinksWithSectionNames(doc)
            self.assertEqual(linkSections[bqLink], "1. First Section")

            # Issues inside plain <blockquote> still get processed and indexed.
            bqIssue = h.findFirstByClass(bq, "issue")
            assert bqIssue is not None
            self.assertIsNotNone(bqIssue.get("id"))
            self.assertIn("issues-index", h.idMap(doc))

    def test_ignore_inherits_to_dfns_headings_issues_examples_and_vars(self) -> None:
        body = """
<h2 id="intro">Intro</h2>

<p>Define <dfn>real term</dfn>.</p>

<blockquote ignore>
  <p>Quoted <dfn>real term</dfn> and <dfn>ignored term</dfn>, with <var>loneVar</var>, linking [=real term=].</p>
  <p class="issue">Ignored quoted issue.</p>
  <div class="example">Ignored quoted example without ID.</div>
</blockquote>

<div ignore>
  <h2>Ignored Heading</h2>
  <p>Another <dfn>div ignored term</dfn>.</p>
</div>

<div algorithm>
  To <dfn>do thing</dfn>:
  <blockquote ignore><p>Old <dfn>old thing</dfn>.</p></blockquote>
</div>

<h2 id="after">After</h2>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-example-ids yes")
        with doc:
            self.assertNotIn("Ignored Heading", console)
            self.assertNotIn("loneVar", console)
            self.assertNotIn("Example is missing an ID", console)
            self.assertNotIn("too many <dfn>s", console)

            dfnIds = {el.get("id") for el in h.findDfns(doc)}
            self.assertEqual(dfnIds, {"real-term", "do-thing"})

            # Ignored heading outside <blockquote> does not get numbered or added to ToC.
            self.assertEqual(h.idMap(doc)["after"].get("data-level"), "2")
            toc = h.findFirstByClass(doc, "toc")
            assert toc is not None
            self.assertNotIn("Ignored Heading", toc.textContent())

            # Ignored issue/example don't get auto-IDs or create an Issues Index.
            bq = h.findFirstByTag(doc, "blockquote")
            assert bq is not None
            bqIssue = h.findFirstByClass(bq, "issue")
            bqExample = h.findFirstByClass(bq, "example")
            assert bqIssue is not None and bqExample is not None
            self.assertIsNone(bqIssue.get("id"))
            self.assertIsNone(bqExample.get("id"))
            self.assertNotIn("issues-index", h.idMap(doc))

            # Autolinks inside <blockquote ignore> still resolve.
            bqLink = h.findFirstByTag(bq, "a")
            assert bqLink is not None
            self.assertEqual(bqLink.get("href"), "#real-term")

    def test_is_ignored_indexed_mutations_and_detached(self) -> None:
        leaf = h.E.var("x")
        nested = h.E.dfn("y")
        heading = h.E.h2("z")
        wrap = h.E.div(nested, heading)
        root = h.E.div(leaf, wrap)

        # Detached tree (no DocumentIndex)
        self.assertFalse(h.isIgnored(nested))
        self.assertFalse(h.isIgnoredHeading(heading))
        wrap.set("bs-ignore", "")
        self.assertTrue(h.isIgnored(nested))
        self.assertTrue(h.isIgnoredHeading(heading))
        self.assertEqual(h.withoutIgnored(root, [leaf, nested]), [leaf])
        wrap.removeAttr("bs-ignore")

        # Indexed tree: empty, leaf-only, container, and removal back to empty
        h.DocumentIndex(root)
        items = [leaf, nested]
        self.assertIs(h.withoutIgnored(root, items), items)
        leaf.set("bs-ignore", "")
        self.assertEqual(h.withoutIgnored(root, items), [nested])
        self.assertFalse(h.isIgnoredHeading(heading))
        wrap.set("bs-ignore", "")
        self.assertEqual(h.withoutIgnored(root, items), [])
        self.assertTrue(h.isIgnoredHeading(heading))
        leaf.removeAttr("bs-ignore")
        wrap.removeAttr("bs-ignore")
        self.assertIs(h.withoutIgnored(root, items), items)
        self.assertFalse(h.isIgnored(nested))
        self.assertFalse(h.isIgnoredHeading(heading))


if __name__ == "__main__":
    unittest.main()
