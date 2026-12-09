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
interface Foo {
\treadonly attribute Promise<DOMString> bar;
\tlong baz((short or boolean) qux1, DOMString? qux2, optional boolean qux3);
};
</script>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            for pid in ("p1", "p2", "p3"):
                pre = h.find(f"#{pid}", doc)
                assert pre is not None
                self.assertEqual(pre.get("data-language"), "webidl")
                # Highlight-only and example blocks do NOT create <dfn> elements
                self.assertEqual(h.findByTag(pre, "dfn"), [])
            # <script type=idl> turns into a <pre class="def highlight idl"> with real dfns
            dfns = h.findByTag(doc, "dfn")
            dfnNames = {d.textContent() for d in dfns}
            self.assertTrue({"Foo", "bar", "baz", "qux1", "qux2", "qux3"} <= dfnNames)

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
            pLinks = h.find("#links", doc)
            assert pLinks is not None
            hrefs = [a.get("href") for a in h.findByTag(pLinks, "a")]
            self.assertEqual(hrefs, ["#foo", "#dom-foo-foo", "#dom-foo-or", "#dom-foo-or"])
            pNs = h.find("#ns", doc)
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
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            hIface = h.find("#h-iface", doc)
            d1 = h.find("#d1", doc)
            d2 = h.find("#d2", doc)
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
<p id=badarg>{{Foo()/baz}}</p>
<p id=ambig>{{baz}}</p>
"""
        doc, console = _preprocessSpec(body)
        with doc:
            pCtors = h.find("#ctors", doc)
            assert pCtors is not None
            ctorLinks = h.findByTag(pCtors, "a")
            self.assertEqual([a.get("href") for a in ctorLinks], ["#dom-foo-foo"] * 4)
            pBad = h.find("#badarg", doc)
            assert pBad is not None
            self.assertEqual(len(h.findByClass(pBad, "link-error")), 1)
        self.assertIn("No 'idl' refs found for 'baz'.", console)
        self.assertIn("Multiple possible 'idl' local refs for 'baz'.", console)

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
interface Foo {
\tundefined foo(
\t\tPromise<(DOMString or unsigned long or BarEnum)?> a,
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
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            dictDefs = h.find("#dict-defs", doc)
            assert dictDefs is not None
            dts = h.findByTag(dictDefs, "dt")
            self.assertEqual(len(dts), 6)
            # Simple HKTs link their inner type(s); union HKTs render without crashing or link errors
            self.assertEqual(len(h.findByTag(dts[0], "a")), 1)  # sequence<long>
            self.assertEqual(len(h.findByTag(dts[2], "a")), 1)  # Promise<long>
            self.assertEqual(len(h.findByTag(dts[4], "a")), 2)  # record<DOMString, long>
            self.assertEqual(h.findByClass(doc, "link-error"), [])

            argTable = h.find("table.argumentdef", doc)
            assert argTable is not None
            rows = h.findAll("tbody tr", argTable)
            self.assertEqual(len(rows), 3)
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
interface ExtAttrs {
    attribute [EnforceRange] long bar;
    attribute [EnforceRange] long? baz;
};
dictionary ExtDict {
    required [EnforceRange] short member1;
};

[LegacyFactoryFunction=MakeFoo(long arg1, long arg2)]
interface Foo {
  constructor();
};

[LegacyFactoryFunction=MakeBar(long arg1, long arg2)]
interface Bar {
  constructor();
};
</pre>

<dfn constructor for=Foo>MakeFoo(arg1, arg2)</dfn>
<dfn constructor for=Bar>Bar()</dfn>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            barDfn = h.find("#dom-extattrs-bar", doc)
            bazDfn = h.find("#dom-extattrs-baz", doc)
            memDfn = h.find("#dom-extdict-member1", doc)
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
            makeFooLink = h.find('a[href="#dom-foo-makefoo"]', doc)
            assert makeFooLink is not None
            self.assertEqual(makeFooLink.get("data-link-type"), "constructor")
            makeBarDfn = h.find("#dom-bar-makebar", doc)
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
            idlPre = h.find("pre.idl", doc)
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
            argDfn = h.find("#dom-incfoo-foomethod-fooarg-fooarg", doc)
            assert argDfn is not None
            self.assertEqual(argDfn.get("data-dfn-type"), "argument")
        self.assertNotIn("LINK ERROR", console)
        self.assertNotIn("Can't find method", console)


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
            pGood = h.find("#good", doc)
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

            pBad = h.find("#bad", doc)
            assert pBad is not None
            self.assertEqual(len(h.findByClass(pBad, "link-error")), 2)

            # `all` module definition must NOT appear in the generated CDDL index
            cddlIndex = h.find("#cddl-index", doc)
            assert cddlIndex is not None
            self.assertNotIn("all =", cddlIndex.textContent())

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
            pGen = h.find("#gen", doc)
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
                el = h.find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"), f"#{eid} missing highlight class")
                self.assertEqual(el.get("data-language"), lang, f"#{eid} wrong data-language")
                self.assertFalse(el.hasAttr("highlight"))

            # nohighlight blocks must NOT get highlighted; once an outer <pre> is activated,
            # a nested <code nohighlight> cannot override it.
            for eid in ("p-nohl", "p-lang-nohl"):
                el = h.find(f"#{eid}", doc)
                assert el is not None
                self.assertFalse(el.hasClass("highlight"))
                self.assertFalse(el.hasAttr("nohighlight"))
            pInner = h.find("#p-inner-nohl", doc)
            cInner = h.find("#c-inner-nohl", doc)
            assert pInner is not None and cInner is not None
            self.assertEqual(pInner.get("data-language"), "javascript")
            self.assertIsNone(cInner.get("data-language"))

            # HTML highlighting preserved <wbr>, leading space, and zero-width space
            cHtml = h.find("#c-html", doc)
            assert cHtml is not None
            self.assertIsNotNone(h.findFirstByTag(cHtml, "wbr"))
            self.assertTrue(cHtml.textContent().startswith(" <ruby>"))
            self.assertIn("\u200b", cHtml.textContent())

            # Inline markup inside highlighted code is preserved intact
            pMarkup = h.find("#p-markup", doc)
            assert pMarkup is not None
            self.assertEqual(len(h.findByTag(pMarkup, "span")), 2)
            self.assertEqual(len(h.findByTag(pMarkup, "a")), 1)
            self.assertEqual(len(h.findByTag(pMarkup, "em")), 1)

            # Unknown highlight languages emit an error and are left unhighlighted
            pUnknown = h.find("#p-unknown", doc)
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
                el = h.find(f"#{eid}", doc)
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
            pDefNohl = h.find("#p-def-nohl", doc)
            pDefExplicit = h.find("#p-def-explicit", doc)
            pDefIdl = h.find("#p-def-idl", doc)
            pDefIdlExplicit = h.find("#p-def-idl-explicit", doc)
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
                el = h.find(f"#{eid}", doc)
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
                el = h.find(f"#{eid}", doc)
                assert el is not None
                self.assertTrue(el.hasClass("highlight"), eid)
                self.assertEqual(el.get("data-language"), "javascript", eid)
            for eid in ("c-bound-default", "c-bound-pre", "c-bound-nohl", "c-bound-deep", "c-inner-bound"):
                el = h.find(f"#{eid}", doc)
                assert el is not None
                self.assertFalse(el.hasClass("highlight"), eid)
                self.assertIsNone(el.get("data-language"), eid)

        # Without Default Highlight, a plain <pre> is default no-highlight so a child <code highlight=css> opts in.
        docDefaultOff, consoleDefaultOff = _preprocessSpec(
            "<pre id=p-plain><code id=c-opt-in-default highlight=css>body {}</code></pre>",
        )
        self.assertEqual(consoleDefaultOff, "")
        with docDefaultOff:
            pPlain = h.find("#p-plain", docDefaultOff)
            cOptIn = h.find("#c-opt-in-default", docDefaultOff)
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
            p1 = h.find("#p1", doc)
            p2 = h.find("#p2", doc)
            p3 = h.find("#p3", doc)
            p4 = h.find("#p4", doc)
            p5 = h.find("#p5", doc)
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
            opBlock = h.find("#op-block", doc)
            outerPre = h.find("#outer-pre", doc)
            innerOp = h.find("#inner-op", doc)
            inlineP = h.find("#inline-p", doc)
            opSpan = h.find("#op-span", doc)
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

<xmp class=idl>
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
            xPlain = h.find("#x-plain", doc)
            assert xPlain is not None
            self.assertEqual(xPlain.tag, "pre")
            self.assertEqual(xPlain.textContent(), "foo\n  tab-indented\n")
            self.assertIsNotNone(h.find("#namespacedef-foo", doc))
            self.assertIsNotNone(h.find("#propdef-justify-self", doc))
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
            tbl = h.find("table.simpledef", doc)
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
