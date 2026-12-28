from __future__ import annotations

import io
import unittest

from bikeshed import InputSource, Spec, h, retrieve
from bikeshed import messages as m
from bikeshed.idl import ast
from bikeshed.idl.builders import IDLBuilder
from bikeshed.idl.parser import parseArgumentListText
from bikeshed.idl.productions import nodesFromType
from bikeshed.idl.queries import IDLParser
from bikeshed.idl.tokenizer import (
    TOK_EOF,
    TOK_FLOAT,
    TOK_IDENT,
    TOK_INT,
    TOK_KEYWORD,
    TOK_OTHER,
    TOK_PUNCT,
    TOK_STRING,
    TokenStream,
)
from bikeshed.idl.validation import IDLUI, validateIDLConstructs
from tests.unit.dom_selectors import find, findAll


class _CaptureUI:
    def __init__(self) -> None:
        self.errors: list[tuple[int | None, str]] = []
        self.notes: list[tuple[int | None, str]] = []

    def error(self, detail: str, lineNum: int | None = None) -> None:
        self.errors.append((lineNum, detail))

    def note(self, detail: str, lineNum: int | None = None) -> None:
        self.notes.append((lineNum, detail))

    def formatLineNum(self, localNum: int) -> str | None:
        return str(localNum)


_BASE_METADATA = """<pre class=metadata>
Title: IDL Parser Unit Test
Group: test
Shortname: idl-unit-test
Level: 1
Status: LS
ED: https://example.com/idl-unit-test
Abstract: Testing native IDL parser integration.
Editor: Example Editor
Date: 1970-01-01
{extra}
</pre>
"""


def _preprocessSpec(body: str, *, extraMeta: str = "") -> tuple[Spec, str]:
    bsText = _BASE_METADATA.format(extra=extraMeta) + "\n" + body
    buf = io.StringIO()
    with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
        doc = Spec(
            inputSource=InputSource.StringInputSource(bsText, sourceName="<unit-test>"),
            fileRequester=retrieve.DataFileRequester(fileType="readonly"),
            testing=True,
        )
        doc.preprocess()
    return doc, buf.getvalue()


class TestIdlTokenizer(unittest.TestCase):
    def test_token_kinds_precedence_and_comments(self) -> None:
        src = '// line comment\n/* multi\nline */interface _or -Infinity -foo 1.5 .5 1e-3 0xFF 07 08 -42 "hi" ... . @ ;'
        stream = TokenStream(src)
        got = [(stream.kinds[i], stream.texts[i]) for i in range(stream.n)]
        self.assertEqual(
            got,
            [
                (TOK_KEYWORD, "interface"),
                (TOK_IDENT, "_or"),
                (TOK_KEYWORD, "-Infinity"),
                (TOK_IDENT, "-foo"),
                (TOK_FLOAT, "1.5"),
                (TOK_FLOAT, ".5"),
                (TOK_FLOAT, "1e-3"),
                (TOK_INT, "0xFF"),
                (TOK_INT, "07"),
                (TOK_INT, "0"),
                (TOK_INT, "8"),
                (TOK_INT, "-42"),
                (TOK_STRING, '"hi"'),
                (TOK_PUNCT, "..."),
                (TOK_PUNCT, "."),
                (TOK_OTHER, "@"),
                (TOK_PUNCT, ";"),
            ],
        )
        self.assertEqual(stream.kinds[stream.n], TOK_EOF)
        self.assertEqual(stream.lineAt(0), 3)
        self.assertEqual(stream.slice(0, 2), "interface _or")

    def test_unclosed_block_comment_falls_back_to_other(self) -> None:
        stream = TokenStream("/* unclosed")
        self.assertEqual(
            [(stream.kinds[i], stream.texts[i]) for i in range(stream.n)],
            [(TOK_OTHER, "/"), (TOK_OTHER, "*"), (TOK_IDENT, "unclosed")],
        )


class TestIdlParserConstructs(unittest.TestCase):
    def test_all_top_level_and_member_constructs(self) -> None:
        src = """
        [
          NoArgs,
          ArgList(long a, optional DOMString b = "hi"),
          Ident=Foo,
          IdentList=(A, B, C),
          LegacyFactoryFunction=MakeIt(long x),
          TypePair(DOMString, long),
          StrAttr="hello",
          IntAttr=42,
          DecAttr=3.14,
          IntList=(1, 2, 3),
          Unknown = { weird + tokens },
        ]
        interface Everything : Base {
          constructor(long a, optional DOMString b = []);
          const boolean? FLAG = true;
          const double INF = -Infinity;
          stringifier;
          stringifier attribute DOMString strAttr;
          stringifier DOMString toString();
          static readonly attribute unsigned long long count;
          static unrestricted double compute(any[] arr, (DOMString or long)?[] u);
          inherit attribute [EnforceRange] short? _or;
          attribute long async;
          attribute long required;
          undefined includes(long interface, optional object o = {});
          getter setter DOMString (unsigned long idx);
          deleter undefined (DOMString name);
          iterable<DOMString, [AllowShared] ArrayBuffer?>;
          legacyiterable<DOMString>;
          async_iterable<USVString, long>(optional D opts);
          readonly maplike<ByteString, record<USVString, FrozenArray<ObservableArray<Error>>>>;
          readonly setlike<Float16Array?>;
        };
        partial interface mixin Mix : MixBase {
          const long MC = 1;
          readonly attribute DOMString ma;
          undefined mm();
        };
        Everything includes Mix;
        [Exposed=Window] Everything implements LegacyMixin;
        partial namespace NS {
          readonly attribute DOMString v;
          const long C = 1;
          undefined run();
        };
        dictionary D : BaseDict {
          required [Clamp] unsigned long req = 0;
          DOMString opt = "x";
        };
        enum E { "", "a", "b", };
        typedef [Clamp] sequence<bigint> BigSeq;
        callback MyCb = Promise<any> (optional unsigned long x = NaN);
        callback interface EventListener {
          undefined handleEvent(Event event);
        };
        const unsigned short LEGACY_TOP_CONST = 0x10;
        """
        ui = _CaptureUI()
        parser = IDLParser(src, ui=ui)
        self.assertEqual(ui.errors, [])
        self.assertEqual(ui.notes, [])

        self.assertEqual(len(parser.constructs), 11)
        iface = parser.constructs[0]
        assert isinstance(iface, ast.Interface)
        self.assertEqual(iface.name, "Everything")
        self.assertEqual(iface.inheritance.base if iface.inheritance else None, "Base")
        assert iface.extendedAttributes is not None
        self.assertEqual(len(iface.extendedAttributes.attributes), 11)
        self.assertEqual(
            [ea.kind for ea in iface.extendedAttributes.attributes],
            [
                ast.EXT_NO_ARGS,
                ast.EXT_ARG_LIST,
                ast.EXT_IDENT,
                ast.EXT_IDENT_LIST,
                ast.EXT_NAMED_ARG_LIST,
                ast.EXT_TYPE_PAIR,
                ast.EXT_STRING,
                ast.EXT_INT,
                ast.EXT_DECIMAL,
                ast.EXT_INT_LIST,
                ast.EXT_UNKNOWN,
            ],
        )
        # Constructor extended attribute is exposed in constructors and searchable on interface
        self.assertEqual(len(iface.constructors), 1)
        self.assertEqual(iface.constructors[0].normalName, "MakeIt(x)")

        # Escaped `_or` identifier strips leading underscore for logical name
        orAttr = iface.findMember("or")
        assert isinstance(orAttr, ast.Attribute)
        self.assertEqual(orAttr.type.unattributedText, "short?")

        # Attribute/operation/argument keyword names work
        self.assertIsNotNone(iface.findMember("async"))
        self.assertIsNotNone(iface.findMember("required"))
        incOp = iface.findMethod("includes")
        assert isinstance(incOp, ast.Operation)
        self.assertEqual(incOp.methodName, "includes(interface, o)")
        self.assertEqual(incOp.methodNames, ["includes(interface, o)", "includes(interface)"])

        # Unnamed special operations derive __<first-special>__ names
        getterOp = iface.findMethod("__getter__")
        assert isinstance(getterOp, ast.Operation)
        self.assertEqual(getterOp.methodName, "__getter__(idx)")

        # Mixin, includes, implements, namespace, dictionary, enum, typedef, callbacks, top-level const
        mix = parser.constructs[1]
        assert isinstance(mix, ast.Interface)
        self.assertTrue(mix.isMixin)
        self.assertTrue(mix.partial)
        self.assertEqual(mix.idlType, "interface")

        self.assertIsInstance(parser.constructs[2], ast.IncludesStatement)
        self.assertIsInstance(parser.constructs[3], ast.ImplementsStatement)
        self.assertIsInstance(parser.constructs[4], ast.Namespace)
        dct = parser.constructs[5]
        assert isinstance(dct, ast.Dictionary)
        self.assertTrue(dct.hasRequiredMembers(parser.symbolTable))

        en = parser.constructs[6]
        assert isinstance(en, ast.Enum)
        self.assertEqual(len(en.valueToks), 3)

        self.assertIsInstance(parser.constructs[7], ast.Typedef)
        cbFn = parser.constructs[8]
        assert isinstance(cbFn, ast.Callback)
        self.assertIsNone(cbFn.interface)
        cbArg = cbFn.findArgument("x")
        assert cbArg is not None
        self.assertEqual(cbArg.name, "x")

        cbIface = parser.constructs[9]
        assert isinstance(cbIface, ast.Callback)
        self.assertIsNotNone(cbIface.interface)
        self.assertIsNotNone(cbIface.findMethod("handleEvent"))

        self.assertIsInstance(parser.constructs[10], ast.Const)

        # Symbol table holds named top-level types
        for sym in ("Everything", "Mix", "NS", "D", "E", "BigSeq", "MyCb", "EventListener"):
            self.assertIn(sym, parser.symbolTable)


class TestIdlQueriesAndNormalization(unittest.TestCase):
    def test_find_findAll_findMethods_and_normalizedMethodNames(self) -> None:
        parser = IDLParser(
            """
            Foo includes Bar;
            interface Foo {
              undefined op(long a, optional DOMString b, optional boolean c);
              undefined varop(long first, DOMString... rest);
            };
            interface Bar {
              undefined op(long x);
            };
            """,
        )
        argB = parser.find("Foo/op/b")
        argA = parser.find("Foo.op.a")
        opFound = parser.find("Foo/op(a, b)")
        assert argB is not None and argA is not None and opFound is not None
        self.assertEqual(argB.name, "b")
        self.assertEqual(argA.name, "a")
        self.assertEqual(opFound.name, "op")
        self.assertEqual(len(parser.findAll("Foo")), 2)

        # Typed arglist normalization (standalone, doesn't even require matching IDL)
        self.assertEqual(
            parser.normalizedMethodNames("doThing(long x, optional DOMString y)"),
            ["doThing(x, y)", "doThing(x)"],
        )
        # Lookup against parsed interface
        self.assertEqual(
            parser.normalizedMethodNames("op(a)", "Foo"),
            ["op(a, b, c)", "op(a, b)", "op(a)"],
        )
        self.assertEqual(
            parser.normalizedMethodNames("varop(first, rest)", "Foo"),
            ["varop(first, ...rest)", "varop(first)"],
        )
        self.assertEqual(
            parser.normalizedMethodNames("varop(first, ...rest)", "Foo"),
            ["varop(first, ...rest)", "varop(first)"],
        )
        self.assertEqual(
            parser.normalizedMethodNames("varop(long first, DOMString... rest)"),
            ["varop(first, ...rest)", "varop(first)"],
        )
        # Unknown method fallback normalizes whitespace
        self.assertEqual(parser.normalizedMethodNames("missing( a , b )", "NoSuch"), ["missing(a, b)"])

        # Empty parens match a 0-arg method rather than falling through to an unrelated optional-arg overload
        zeroArgParser = IDLParser(
            """
            interface Alpha { undefined ping(); };
            interface Beta { undefined ping(optional long x); };
            """,
        )
        self.assertEqual(zeroArgParser.normalizedMethodNames("ping()", "Alpha"), ["ping()"])
        self.assertEqual(zeroArgParser.normalizedMethodNames("ping()"), ["ping()"])
        self.assertEqual(zeroArgParser.normalizedMethodNames("ping()", "Beta"), ["ping(x)", "ping()"])

        # findMethods skips `IncludesStatement` named Foo and resolves method on `Interface` Foo
        found = parser.findMethods("Foo/op(long a, DOMString b)")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].fullName, "Foo/op(a, b, c)")
        # findMethods matches variadic signatures both with `...` and with typed args
        self.assertEqual(len(parser.findMethods("Foo/varop(first, ...rest)")), 1)
        self.assertEqual(len(parser.findMethods("Foo/varop(long first, DOMString... rest)")), 1)

    def test_findMethods_autolink_flexibility(self) -> None:
        parser = IDLParser(
            """
            interface Foo {
              constructor(long a, optional DOMString b);
              undefined _or(boolean flag);
              undefined unique(long x, long y);
              getter DOMString (unsigned long index);
            };
            interface Multi {
              constructor(long x);
              constructor(long x, long y);
            };
            interface Part {
              undefined split(long a);
              undefined zero(long a);
            };
            partial interface Part {
              undefined split(DOMString b);
              undefined zero();
            };
            interface Other {
              undefined zero(long z);
            };
            """,
        )
        # Constructor aliases: qualified with/without parens, unqualified only with parens
        for spec in (
            "Foo/Foo()",
            "Foo/Foo(a)",
            "Foo/Foo",
            "Foo/constructor()",
            "Foo/constructor(a)",
            "Foo()",
            "Foo(a)",
        ):
            found = parser.findMethods(spec)
            self.assertEqual([meth.fullName for meth in found], ["Foo/constructor(a, b)"], spec)
        self.assertEqual(parser.findMethods("Foo"), [])
        self.assertEqual(
            parser.findMethods("Foo/Foo()")[0].argumentForValues,
            ["Foo/Foo(a, b)", "Foo/constructor(a, b)", "Foo/Foo(a)", "Foo/constructor(a)"],
        )
        # normalizedMethodNames expands constructor aliases unless restricted to dfnType="method"
        self.assertEqual(
            parser.normalizedMethodNames("Foo(a)", "Foo"),
            ["Foo(a, b)", "constructor(a, b)", "Foo(a)", "constructor(a)"],
        )
        self.assertEqual(
            parser.normalizedMethodNames("Foo()", "Foo", dfnType="constructor"),
            ["Foo(a, b)", "constructor(a, b)", "Foo(a)", "constructor(a)"],
        )
        self.assertEqual(parser.normalizedMethodNames("Foo(a)", "Foo", dfnType="method"), ["Foo(a)"])
        # Unambiguous argless fallback, leading `_`, and ambiguous overload reporting
        self.assertEqual(parser.normalizedMethodNames("unique()", "Foo", dfnType="method"), ["unique(x, y)"])
        self.assertEqual(parser.normalizedMethodNames("_or()", "Foo", dfnType="method"), ["or(flag)"])
        self.assertEqual(parser.normalizedMethodNames("zero()", "Part", dfnType="method"), ["zero()"])
        self.assertEqual(parser.normalizedMethodNames("unique(wrong)"), ["unique(wrong)"])
        ui = _CaptureUI()
        self.assertEqual(parser.normalizedMethodNames("split()", "Part", ui=ui, dfnType="method"), ["split()"])
        self.assertEqual(len(ui.errors), 1)
        self.assertIn("Multiple methods on 'Part' match 'split()'", ui.errors[0][1])

        # Overloaded constructors
        self.assertEqual(len(parser.findMethods("Multi/Multi()")), 2)
        self.assertEqual([meth.fullName for meth in parser.findMethods("Multi/Multi(x)")], ["Multi/constructor(x)"])

        # Leading underscore escape and synthetic special-operation names
        for spec in ("Foo/_or()", "Foo/or()", "Foo/_or", "_or()"):
            self.assertEqual([meth.fullName for meth in parser.findMethods(spec)], ["Foo/or(flag)"], spec)
        self.assertEqual(
            [meth.fullName for meth in parser.findMethods("Foo/__getter__(index)")],
            ["Foo/__getter__(index)"],
        )

        # Whitespace and malformed specifiers
        self.assertEqual([meth.fullName for meth in parser.findMethods(" Foo / unique(x,\n y) ")], ["Foo/unique(x, y)"])
        self.assertEqual([meth.fullName for meth in parser.findMethods("Foo/unique(x,y)")], ["Foo/unique(x, y)"])
        for bad in ("Foo/unique/x", "Foo/unique(x", "Foo/unique(x, y) extra", "unique(wrong)", "Foo/unique(,)"):
            self.assertEqual(parser.findMethods(bad), [], bad)

        # Partial interface overloads and exact 0-arg preference across containers
        self.assertEqual(len(parser.findMethods("Part/split()")), 2)
        self.assertEqual([meth.fullName for meth in parser.findMethods("Part/zero()")], ["Part/zero()"])
        self.assertEqual(len(parser.findMethods("Part/zero")), 2)
        self.assertEqual([meth.fullName for meth in parser.findMethods("zero()")], ["Part/zero()"])


class TestIdlErrorRecoveryAndValidation(unittest.TestCase):
    def test_syntax_errors_missing_semicolons_and_variadic_error(self) -> None:
        ui = _CaptureUI()
        parser = IDLParser(
            """interface Good {
  attribute long ok;
  bad member tokens;
  undefined variadicErr(long... first, long second);
  attribute long missingSemi extra;
}
??? top level junk;
interface After {
  undefined fine();
};
""",
            ui=ui,
        )
        # Recovered both interfaces and all valid members
        self.assertEqual([c.idlType for c in parser.constructs], ["interface", "unknown", "interface"])
        good = parser.constructs[0]
        assert isinstance(good, ast.Interface)
        self.assertIsNotNone(good.findMember("ok"))
        self.assertIsNotNone(good.findMethod("variadicErr"))
        after = parser.constructs[2]
        assert isinstance(after, ast.Interface)
        self.assertIsNotNone(after.findMethod("fine"))

        msgs = [detail for _, detail in ui.errors]
        self.assertTrue(any('skipped: "bad member tokens"' in msg for msg in msgs))
        self.assertTrue(any('expected ";"' in msg for msg in msgs))
        self.assertTrue(any('not allowed to follow variadic argument "first"' in msg for msg in msgs))
        self.assertTrue(any('skipped: "??? top level junk"' in msg for msg in msgs))

    def test_legacy_ignored_syntax_emits_notes_and_preserves_text(self) -> None:
        src = """interface Legacy : A, B, C {
  attribute DOMString a getraises(DOMException);
  attribute DOMString b inherits getter;
  undefined f(in DOMString x, optional out long y = 1) raises(DOMException);
};
"""
        ui = _CaptureUI()
        parser = IDLParser(src, ui=ui)
        self.assertEqual(ui.errors, [])
        self.assertEqual(len(ui.notes), 6)

        container = h.Element("pre")
        IDLBuilder().buildInto(container, parser)
        self.assertEqual(container.textContent(), src)

    def test_dictionary_required_argument_validation_and_cycle_safety(self) -> None:
        bsText = """<pre class=metadata>
Title: Dict Validation Test
Group: test
Shortname: dict-val
Level: 1
Status: LS
ED: http://example.com/dict-val
Abstract: Testing deferred dictionary validation.
Editor: Example Editor
Date: 1970-01-01
</pre>

<pre class=idl>
interface EarlyUser {
  undefined badDirect(ForwardOptDict d);
  undefined okOptional(optional ForwardOptDict d);
  undefined okFollowed(ForwardOptDict d, long x);
  undefined okInherited(SubReqDict d);
  undefined badCycle(CycleA d);
};
</pre>

<pre class=idl>
dictionary ForwardOptDict { long a; };
dictionary BaseReqDict { required long req; };
dictionary SubReqDict : BaseReqDict { long extra; };
dictionary CycleA : CycleB { long a; };
dictionary CycleB : CycleA { long b; };
</pre>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<dict-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            doc.preprocess()
            doc.close()
        out = buf.getvalue()
        # Both badDirect and badCycle should fail; okOptional, okFollowed, okInherited should not
        self.assertEqual(out.count("without required members must be marked optional"), 2)

    def test_partial_dictionary_merging_external_bases_and_typedefs(self) -> None:
        parser = IDLParser(
            """
            dictionary BaseReq { required long a; };
            partial dictionary BaseReq { long b; };

            dictionary BaseOpt { long a; };
            partial dictionary BaseOpt { required long b; };

            partial dictionary PartialFirst { long extra; };
            partial dictionary PartialFirst { long extra2; };
            dictionary PartialFirst : BaseReq { long baseOnly; };

            partial dictionary PartialOnly { long extMember; };
            dictionary SubExternal : UnknownExternalBase { long local; };

            dictionary PlainOpt { long x; };
            typedef PlainOpt PlainOptAlias;
            typedef BaseReq BaseReqAlias;
            typedef sequence<PlainOpt> PlainOptSeq;
            typedef CyclicA CyclicB;
            typedef CyclicB CyclicA;

            interface Host { undefined a(); };
            partial interface Host { undefined b(); };
            namespace Ns { undefined a(); };
            partial namespace Ns { undefined b(); };
            """,
        )

        # Base dictionary stays canonical in symbolTable without mutating base.members
        baseReq = parser.symbolTable["BaseReq"]
        assert isinstance(baseReq, ast.Dictionary)
        self.assertFalse(baseReq.partial)
        self.assertEqual(len(baseReq.members), 1)
        self.assertEqual(len(baseReq.partials), 1)
        self.assertTrue(baseReq.hasRequiredMembers(parser.symbolTable))
        self.assertEqual(len(parser.findTypedMembers("dict-member", "b", "BaseReq")), 1)

        # Partial adding a required member makes merged dictionary have required members
        baseOpt = parser.symbolTable["BaseOpt"]
        assert isinstance(baseOpt, ast.Dictionary)
        self.assertTrue(baseOpt.hasRequiredMembers(parser.symbolTable))

        # Partials declared before the base dictionary are transferred onto the base
        partialFirst = parser.symbolTable["PartialFirst"]
        assert isinstance(partialFirst, ast.Dictionary)
        self.assertFalse(partialFirst.partial)
        self.assertEqual(len(partialFirst.partials), 2)
        self.assertTrue(partialFirst.hasRequiredMembers(parser.symbolTable))

        # Partial-only and external-base dicts don't claim known required members,
        # but with unknownIsRequired=True they avoid false-positive validation errors.
        partialOnly = parser.symbolTable["PartialOnly"]
        subExternal = parser.symbolTable["SubExternal"]
        assert isinstance(partialOnly, ast.Dictionary) and isinstance(subExternal, ast.Dictionary)
        self.assertFalse(partialOnly.hasRequiredMembers(parser.symbolTable))
        self.assertTrue(partialOnly.hasRequiredMembers(parser.symbolTable, unknownIsRequired=True))
        self.assertFalse(subExternal.hasRequiredMembers(parser.symbolTable))
        self.assertTrue(subExternal.hasRequiredMembers(parser.symbolTable, unknownIsRequired=True))

        # Partial interface/namespace do not overwrite non-partial base entries
        host = parser.symbolTable["Host"]
        ns = parser.symbolTable["Ns"]
        assert isinstance(host, ast.Interface) and isinstance(ns, ast.Namespace)
        self.assertFalse(host.partial)
        self.assertFalse(ns.partial)

        # End-to-end validation: partials, external bases, typedefs, and nested unions
        bsText = """<pre class=metadata>
Title: Partial Dict Validation Test
Group: test
Shortname: partial-dict-val
Level: 1
Status: LS
ED: http://example.com/partial-dict-val
Abstract: Testing partial dictionary merging and typedef/union unwrapping.
Editor: Example Editor
Date: 1970-01-01
</pre>

<pre class=idl>
interface Consumer {
  undefined okBaseReqWithPartial(BaseReq d);
  undefined okPartialAddsReq(BaseOpt d);
  undefined okPartialBeforeBase(PartialFirst d);
  undefined okPartialOnly(PartialOnly d);
  undefined okExternalBase(SubExternal d);
  undefined okReqAlias(BaseReqAlias d);
  undefined okSeqOfOpt(PlainOptSeq d);
  undefined okCyclicTypedef(CyclicA d);
  undefined badOptWithPartial(StillOpt bad1);
  undefined badTypedef(PlainOptAlias bad2);
  undefined badNestedUnion(((DOMString or PlainOpt) or long) bad3);
};

dictionary BaseReq { required long a; };
partial dictionary BaseReq { long b; };

dictionary BaseOpt { long a; };
partial dictionary BaseOpt { required long b; };

partial dictionary PartialFirst { long extra; };
dictionary PartialFirst : BaseReq { long baseOnly; };

partial dictionary PartialOnly { long extMember; };
dictionary SubExternal : UnknownExternalBase { long local; };

dictionary StillOpt { long a; };
partial dictionary StillOpt { long b; };

dictionary PlainOpt { long x; };
typedef PlainOpt PlainOptAlias;
typedef BaseReq BaseReqAlias;
typedef sequence<PlainOpt> PlainOptSeq;
typedef CyclicA CyclicB;
typedef CyclicB CyclicA;
</pre>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<partial-dict-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            doc.preprocess()
            doc.close()
        out = buf.getvalue()
        self.assertEqual(out.count("without required members must be marked optional"), 3)
        self.assertIn('Dictionary argument "bad1"', out)
        self.assertIn('Dictionary argument "bad2"', out)
        self.assertIn('Dictionary argument "bad3"', out)

    def test_recursive_typedef_validation(self) -> None:
        bsText = """<pre class=metadata>
Title: Recursive Typedef Test
Group: test
Shortname: recursive-typedef
Level: 1
Status: LS
ED: http://example.com/recursive-typedef
Abstract: Testing recursive WebIDL typedef detection.
Editor: Example Editor
Date: 1970-01-01
</pre>

<xmp class=idl>
typedef DirectSelf DirectSelf;
typedef NullableSelf? NullableSelf;
typedef Promise<PromiseSelf> PromiseSelf;
typedef sequence<SeqSelf> SeqSelf;
typedef FrozenArray<FrozenSelf> FrozenSelf;
typedef ObservableArray<ObsSelf> ObsSelf;
typedef record<DOMString, RecordSelf> RecordSelf;
typedef (UnionSelf or undefined) UnionSelf;
typedef (Promise<record<DOMString, sequence<DeepSelf?>>> or long) DeepSelf;
typedef _EscapedSelf EscapedSelf;
typedef (DupSelf or DupSelf) DupSelf;

typedef MutualB MutualA;
typedef sequence<ChainB> ChainA;
typedef MutualA PointsIntoCycle;

typedef long OkBase;
typedef (OkBase or DOMString) OkLeft;
typedef (OkBase or boolean) OkRight;
typedef (OkLeft or OkRight) OkDiamond;

[Exposed=Window]
interface RefHost {
  attribute HostAlias selfRef;
};
typedef RefHost HostAlias;
</xmp>

<xmp class=idl>
typedef MutualA MutualB;
typedef Promise<ChainC> ChainB;
typedef (ChainA or undefined) ChainC;
</xmp>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<recursive-typedef-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with doc:
                doc.preprocess()
                fatalCount = m.getState().categoryCounts["fatal"]
        out = buf.getvalue()

        directNames = (
            "DirectSelf",
            "NullableSelf",
            "PromiseSelf",
            "SeqSelf",
            "FrozenSelf",
            "ObsSelf",
            "RecordSelf",
            "UnionSelf",
            "DeepSelf",
            "EscapedSelf",
            "DupSelf",
        )
        for name in directNames:
            self.assertEqual(
                out.count(f"Typedef '{name}' cannot refer to itself."),
                1,
                msg=f"Expected exactly 1 error for {name}, got:\n{out}",
            )

        # Indirect / cross-block mutual cycles report the cycle path with exact line numbers
        self.assertIn("Typedef 'MutualA' cannot refer to itself (cycle: MutualA -> MutualB -> MutualA).", out)
        self.assertIn("Typedef 'MutualB' cannot refer to itself (cycle: MutualB -> MutualA -> MutualB).", out)
        self.assertIn(
            "Typedef 'ChainA' cannot refer to itself (cycle: ChainA -> ChainB -> ChainC -> ChainA).",
            out,
        )
        self.assertIn(
            "Typedef 'ChainB' cannot refer to itself (cycle: ChainB -> ChainC -> ChainA -> ChainB).",
            out,
        )
        self.assertIn(
            "Typedef 'ChainC' cannot refer to itself (cycle: ChainC -> ChainA -> ChainB -> ChainC).",
            out,
        )

        # Exact line numbers on every error
        self.assertRegex(out, r"LINE 14: Typedef 'DirectSelf' cannot refer to itself\.")
        self.assertRegex(out, r"LINE 43: Typedef 'MutualB' cannot refer to itself")
        self.assertNotIn("LINE ~", out)

        # Non-cyclic typedefs (including diamonds, interface aliases, and typedefs pointing into an unrelated cycle) must not error
        for okName in ("OkBase", "OkLeft", "OkRight", "OkDiamond", "HostAlias", "PointsIntoCycle"):
            self.assertNotIn(f"Typedef '{okName}'", out)

        # All 16 recursive typedefs are fatal errors (11 direct + 5 indirect)
        self.assertEqual(fatalCount, len(directNames) + 5)

    def test_sequence_disallowed_on_attributes_and_constants(self) -> None:
        bsText = """<pre class=metadata>
Title: Sequence Member Validation Test
Group: test
Shortname: seq-member-val
Level: 1
Status: LS
ED: http://example.com/seq-member-val
Abstract: Testing sequence<T> rejection on attributes and constants.
Editor: Example Editor
Date: 1970-01-01
</pre>

<xmp class=idl unmatched-idl-dfn>
typedef sequence<long> LongSeq;
typedef (LongSeq or DOMString) SeqUnion;
typedef FrozenArray<DOMString> FrozenStrs;

[Exposed=Window]
interface SeqBad {
  attribute sequence<long> badDirect;
  readonly attribute sequence<DOMString>? badNullable;
  static attribute (sequence<long> or DOMString) badUnion;
  attribute LongSeq badTypedef;
  attribute SeqUnion badTypedefUnion;
  const LongSeq BAD_CONST_TYPEDEF = 1;
  const sequence<long> BAD_CONST_DIRECT = 1;

  readonly attribute FrozenArray<DOMString> okFrozen;
  attribute ObservableArray<DOMString> okObservable;
  readonly attribute FrozenStrs okFrozenTypedef;
  readonly attribute FrozenArray<sequence<long>> okFrozenOfSeq;
  sequence<long> okReturn(sequence<long> okArg);
  const long OK_CONST = 1;
};

interface mixin SeqMixin {
  readonly attribute sequence<long> badMixinAttr;
};

[Exposed=Window]
namespace SeqNs {
  readonly attribute sequence<long> badNsAttr;
};

[Exposed=Window]
callback interface SeqCb {
  const LongSeq BAD_CB_CONST = 1;
};

dictionary SeqDict {
  sequence<long> okDictMember;
};
</xmp>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<seq-member-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with doc:
                doc.preprocess()
        out = buf.getvalue()

        for attrName in (
            "badDirect",
            "badNullable",
            "badUnion",
            "badTypedef",
            "badTypedefUnion",
            "badMixinAttr",
            "badNsAttr",
        ):
            self.assertIn(
                f"Attribute '{attrName}' cannot have a sequence type",
                out,
                msg=f"Expected error for attribute {attrName}, got:\n{out}",
            )

        self.assertIn("Constant 'BAD_CONST_TYPEDEF' cannot have a sequence type.", out)
        self.assertIn("Constant 'BAD_CB_CONST' cannot have a sequence type.", out)
        # Direct `const sequence<long>` is rejected by the grammar parser as a syntax error
        self.assertIn('skipped: "const sequence<long> BAD_CONST_DIRECT = 1"', out)

        # Exact source line numbers
        self.assertRegex(out, r"LINE 20: Attribute 'badDirect' cannot have a sequence type")
        self.assertRegex(out, r"LINE 25: Constant 'BAD_CONST_TYPEDEF' cannot have a sequence type\.")
        self.assertNotIn("LINE ~", out)

        # Valid uses must not error
        for okName in (
            "okFrozen",
            "okObservable",
            "okFrozenTypedef",
            "okFrozenOfSeq",
            "okReturn",
            "okArg",
            "OK_CONST",
            "okDictMember",
        ):
            self.assertNotIn(okName, out)

    def test_idl_prose_dfn_case_mismatched_for_warns(self) -> None:
        # Regression test for #2199: a prose `<dfn>` whose `for` differs only in capitalization
        # from the IDL construct's `for` prevents IDL->prose hookup and must emit a warning.
        bsText = """<pre class=metadata>
Title: Case Mismatched For Test
Group: test
Shortname: case-for-test
Level: 1
Status: LS
ED: http://example.com/case-for-test
Abstract: Testing prose `for` capitalization mismatch warnings during IDL hookup.
Editor: Example Editor
Date: 1970-01-01
</pre>

<xmp class=idl>
[Exposed=Window]
interface StylePropertyMapReadOnly {
  readonly attribute unsigned long size;
  undefined getAll(DOMString prop);
  stringifier attribute DOMString label;
};

enum SampleMode { "fast" };

[Exposed=Window]
interface DualCase {
  readonly attribute long item;
};
[Exposed=Window]
interface dualcase {
  readonly attribute long item;
};
</xmp>

<pre class=idl>
[Exposed=Window]
interface MergedBlock {
  <b>readonly</b> attribute long mergedAttr;
};
</pre>

The <dfn attribute for="StylePropertyMapReadonly">size</dfn> attribute.
The <dfn method for="StylePropertyMapReadonly">getAll(prop)</dfn> method.
The <dfn argument for="StylePropertyMapReadOnly/getall(prop)">prop</dfn> argument.
The <dfn for="StylePropertyMapReadonly">stringification behavior</dfn> steps.
The <dfn enum-value for="Samplemode">fast</dfn> mode.
The <dfn attribute for="Mergedblock">mergedAttr</dfn> attribute.
The <dfn attribute for="dualcase">item</dfn> attribute on the lowercase interface.
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="warning"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<case-for-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with doc:
                doc.preprocess()
                warnCount = m.getState().categoryCounts["warning"]
                fatalCount = m.getState().categoryCounts["fatal"]
        out = buf.getvalue()

        # Exactly 6 case-mismatch warnings (plus dedup-ID warnings for the colliding IDs), 0 fatals.
        self.assertEqual(fatalCount, 0)
        self.assertGreaterEqual(warnCount, 6)
        self.assertEqual(
            out.count(
                "The prose <dfn> for 'size' uses for='StylePropertyMapReadonly', "
                + "which differs only in capitalization from the IDL definition's 'StylePropertyMapReadOnly'.",
            ),
            1,
        )
        self.assertEqual(
            out.count(
                "The prose <dfn> for 'getAll(prop)' uses for='StylePropertyMapReadonly', "
                + "which differs only in capitalization from the IDL definition's 'StylePropertyMapReadOnly'.",
            ),
            1,
        )
        self.assertEqual(
            out.count(
                "The prose <dfn> for 'prop' uses for='StylePropertyMapReadOnly/getall(prop)', "
                + "which differs only in capitalization from the IDL definition's 'StylePropertyMapReadOnly/getAll(prop)'.",
            ),
            1,
        )
        self.assertEqual(
            out.count(
                "The prose <dfn> for 'stringification behavior' uses for='StylePropertyMapReadonly', "
                + "which differs only in capitalization from the IDL definition's 'StylePropertyMapReadOnly'.",
            ),
            1,
        )
        self.assertEqual(
            out.count(
                "The prose <dfn> for '\"fast\"' uses for='Samplemode', "
                + "which differs only in capitalization from the IDL definition's 'SampleMode'.",
            ),
            1,
        )
        self.assertEqual(
            out.count(
                "The prose <dfn> for 'mergedAttr' uses for='Mergedblock', "
                + "which differs only in capitalization from the IDL definition's 'MergedBlock'.",
            ),
            1,
        )
        # Distinct real lowercase interface `dualcase` must NOT trigger a false-positive warning for `DualCase`.
        self.assertNotIn("uses for='dualcase'", out)

        # `Ignored IDL Case` suppresses matching warnings (exact `for/member`, unquoted enum value,
        # paren-containing method/arg `for`, or whole `for` construct) without hiding others.
        suppressedText = bsText.replace(
            "Date: 1970-01-01\n</pre>",
            "Date: 1970-01-01\n"
            + "Ignored IDL Case: StylePropertyMapReadOnly/size, StylePropertyMapReadOnly/getAll(prop)/prop, SampleMode/fast\n"
            + "Ignored IDL Case: MergedBlock\n"
            + "</pre>",
        )
        bufSup = io.StringIO()
        with m.newMessageState(fh=bufSup, printMode="plain", dieOn="nothing", printOn="warning"):
            docSup = Spec(
                inputSource=InputSource.StringInputSource(suppressedText, sourceName="<case-for-suppressed>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            with docSup:
                docSup.preprocess()
        outSup = bufSup.getvalue()
        self.assertNotIn("The prose <dfn> for 'size'", outSup)
        self.assertNotIn("The prose <dfn> for 'prop'", outSup)
        self.assertNotIn("The prose <dfn> for '\"fast\"'", outSup)
        self.assertNotIn("The prose <dfn> for 'mergedAttr'", outSup)
        # Unsuppressed entries still warn.
        self.assertIn("The prose <dfn> for 'getAll(prop)'", outSup)
        self.assertIn("The prose <dfn> for 'stringification behavior'", outSup)


class TestIdlBuildersAndProductions(unittest.TestCase):
    def test_idl_builder_putforwards_legacywindowalias_deprecated_ctor_and_comments(self) -> None:
        src = """
// Header comment
[LegacyWindowAlias=(AliasA, AliasB), Constructor(long bad)]
interface Host {
  [PutForwards=value] readonly attribute Target? prop;
  stringifier;
};
partial interface Host {
  undefined extra();
};
"""
        parser = IDLParser(src)
        container = h.Element("pre")
        builder = IDLBuilder()
        builder.buildInto(container, parser)

        # Lossless text preservation (aside from leading whitespace stripping)
        self.assertEqual(container.textContent(), src.lstrip())
        # Deprecated [Constructor] diagnosed by validateIDLConstructs()
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            validateIDLConstructs(parser.constructs, symbolTable=parser.symbolTable, ui=None)
        self.assertIn("[Constructor] extended attribute (on Host) is deprecated", buf.getvalue())

        # [PutForwards=value] links to Target/value (nullable suffix stripped)
        links = h.findByTag(container, "a")
        putForwardsLinks = [a for a in links if a.textContent() == "value"]
        self.assertEqual(len(putForwardsLinks), 1)
        self.assertEqual(putForwardsLinks[0].get("data-link-type"), "attribute")
        self.assertEqual(putForwardsLinks[0].get("bs-link-for"), "Target")

        # [LegacyWindowAlias] emits <idl bs-idl-type=interface> for both AliasA and AliasB
        aliasEls = [el for el in container.iterElements("idl") if el.textContent() in ("AliasA", "AliasB")]
        self.assertEqual(len(aliasEls), 2)
        self.assertTrue(all(el.get("bs-idl-type") == "interface" for el in aliasEls))

        # `partial interface Host` emits <a> link instead of <idl>
        partialHostLinks = [a for a in links if a.textContent() == "Host"]
        self.assertEqual(len(partialHostLinks), 1)
        self.assertEqual(partialHostLinks[0].get("data-link-type"), "interface")

        # Bare `stringifier;` emits <a> link to `stringification behavior` for Host (not <idl>)
        stringifierLinks = [a for a in links if a.textContent() == "stringifier"]
        self.assertEqual(len(stringifierLinks), 1)
        self.assertEqual(stringifierLinks[0].get("data-link-type"), "dfn")
        self.assertEqual(stringifierLinks[0].get("bs-link-for"), "Host")
        self.assertEqual(stringifierLinks[0].get("bs-lt"), "stringification behavior")

    def test_unnamed_stringifier_requires_dfn_and_variadic_extattr_normalName(self) -> None:
        # ExtendedAttribute.normalName & methodNames preserve `...` and emit optional/variadic arity variants
        parser = IDLParser(
            """
            [Constructor(long... nums),
             LegacyFactoryFunction=Make(DOMString head, long... rest),
             LegacyFactoryFunction=Audio(optional DOMString src),
             LegacyFactoryFunction=MakeEmpty()]
            interface VariadicHost {};
            """,
        )
        iface = parser.constructs[0]
        assert isinstance(iface, ast.Interface)
        self.assertEqual(
            [ctor.normalName for ctor in iface.constructors],
            ["VariadicHost(...nums)", "Make(head, ...rest)", "Audio(src)", "MakeEmpty()"],
        )
        self.assertEqual(
            [ctor.methodNames for ctor in iface.constructors],
            [
                ["VariadicHost(...nums)", "VariadicHost()"],
                ["Make(head, ...rest)", "Make(head)"],
                ["Audio(src)", "Audio()"],
                ["MakeEmpty()"],
            ],
        )

        # Indirect builder emits all constructor linking texts on `<idl>` for LegacyFactoryFunction
        indirectPre = h.Element("pre")
        indirectBuilder = IDLBuilder()
        indirectBuilder.buildInto(indirectPre, parser)
        ctorSpecs = {
            el.textContent(): el.get("bs-lt")
            for el in indirectPre.iterElements("idl")
            if el.get("bs-idl-type") == "constructor"
        }
        self.assertEqual(ctorSpecs["Make"], "Make(head, ...rest)|Make(head)")
        self.assertEqual(ctorSpecs["Audio"], "Audio(src)|Audio()")
        self.assertEqual(ctorSpecs["MakeEmpty"], "MakeEmpty()")

        # End-to-end: unnamed `stringifier;` / `stringifier DOMString ();` require a manual
        # `<dfn for=...>stringification behavior</dfn>` (and don't mangle its `data-lt`),
        # named `stringifier attribute` still auto-defines `<dfn id="...-stringification-behavior">`,
        # and `[LegacyFactoryFunction]` exposes optional/variadic arity linking texts.
        bsText = """<pre class=metadata>
Title: Stringifier Behavior Test
Group: test
Shortname: stringifier-test
Level: 1
Status: LS
ED: http://example.com/stringifier-test
Abstract: Testing unnamed vs named stringifier markup and LegacyFactoryFunction variants.
Editor: Example Editor
Date: 1970-01-01
</pre>

<pre class=idl unmatched-idl-dfn>
[Exposed=Window,
 LegacyFactoryFunction=Audio(optional DOMString src),
 LegacyFactoryFunction=Make(DOMString head, long... rest)]
interface HasDfn {
  stringifier;
};
[Exposed=Window]
interface MissingDfn {
  stringifier;
};
[Exposed=Window]
interface UnnamedOpMissing {
  stringifier DOMString ();
};
[Exposed=Window]
interface NamedAttr {
  stringifier attribute DOMString label;
};
</pre>

The <dfn for=HasDfn>stringification behavior</dfn> returns "ok".
Call {{Audio()}}, {{Audio(src)}}, {{Make(head)}}, or {{Make(head, ...rest)}}.
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<stringifier-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            doc.preprocess()
            html = doc.serialize() or ""
            doc.close()
        out = buf.getvalue()
        # MissingDfn and UnnamedOpMissing must fail with broken link errors for `stringification behavior`
        self.assertIn("No 'dfn' refs found for 'stringification behavior' with for='['MissingDfn']'", out)
        self.assertIn("No 'dfn' refs found for 'stringification behavior' with for='['UnnamedOpMissing']'", out)
        self.assertNotIn("HasDfn", out)
        self.assertNotIn("NamedAttr", out)
        self.assertNotIn("Audio", out)
        self.assertNotIn("Make", out)
        # HasDfn's manual dfn must not have its data-lt mangled to "stringificationbehavior"
        self.assertNotIn("stringificationbehavior", html)
        self.assertIn('href="#hasdfn-stringification-behavior"', html)
        # NamedAttr still auto-defines its stringification behavior dfn
        self.assertIn('id="NamedAttr-stringification-behavior"', html)
        # LegacyFactoryFunction optional/variadic arity variants all link cleanly
        self.assertIn('href="#dom-hasdfn-audio">Audio()</a>', html)
        self.assertIn('href="#dom-hasdfn-make">Make(head)</a>', html)
        self.assertIn('href="#dom-hasdfn-make">Make(head, ...rest)</a>', html)

    def test_nodesFromType_covers_all_type_shapes(self) -> None:
        parser = IDLParser(
            """
            interface T {
              undefined f(
                any[] a1,
                unsigned long? a2,
                sequence<DOMString> a3,
                Promise<Bar> a4,
                record<USVString, [AllowShared] ArrayBuffer?> a5,
                ([Clamp] short or [Exposed=(Window, Worker)] boolean or [Custom=Val] octet) a6
              );
            };
            """,
        )
        op = parser.find("T/f")
        assert isinstance(op, ast.Operation) and op.arguments is not None
        rendered = [h.outerHTML(nodesFromType(arg.type)) for arg in op.arguments]
        self.assertIn(">any[]</a>", rendered[0])
        self.assertIn(">unsigned long</a>?", rendered[1])
        self.assertIn(">sequence</a>&lt;", rendered[2])
        self.assertIn(">Promise</a>&lt;", rendered[3])
        self.assertIn(">record</a>&lt;", rendered[4])
        self.assertIn(">AllowShared</a>", rendered[4])
        self.assertIn(">Clamp</a>", rendered[5])
        self.assertIn(">Window</a>, ", rendered[5])
        self.assertIn(">Custom</a>=Val", rendered[5])

    def test_idlui_buffered_message_formatting(self) -> None:
        ui = IDLUI(lineStart=10, parseContext="test.bs", buffered=True)
        ui.error("bad token", 3)
        ui.note("context note", 4)
        ui.note("no line")
        self.assertEqual(len(ui.messages), 3)
        self.assertTrue(ui.messages[0].isError)
        self.assertEqual(ui.messages[0].opts.lineNum, "13 of test.bs")
        self.assertFalse(ui.messages[1].isError)
        self.assertEqual(ui.messages[1].opts.lineNum, "14 of test.bs")
        self.assertFalse(ui.messages[2].isError)
        self.assertIsNone(ui.messages[2].opts.lineNum)

    def test_indexed_queries_nullable_and_default_value_text(self) -> None:
        parser = IDLParser(
            """
            interface Alpha {
              readonly attribute [EnforceRange] unsigned long? count;
              undefined ping(long a, optional DOMString b);
              undefined ping(DOMString s);
            };
            partial interface Alpha {
              attribute DOMString label;
            };
            dictionary Opts {
              sequence<long> items = [ ];
              object meta = { };
              DOMString? title = null;
            };
            """,
        )
        # findTypedMembers indexes attributes and dict-members both scoped and unscoped
        countMembers = parser.findTypedMembers("attribute", "count", "Alpha")
        self.assertEqual(len(countMembers), 1)
        countAttr = countMembers[0]
        assert isinstance(countAttr, ast.Attribute)
        self.assertTrue(countAttr.readonly)
        self.assertTrue(countAttr.type.nullable)
        self.assertEqual(countAttr.type.unattributedNonNullText, "unsigned long")

        labelMembers = parser.findTypedMembers("attribute", "label")
        self.assertEqual(len(labelMembers), 1)
        self.assertFalse(labelMembers[0].type.nullable)

        itemsMembers = parser.findTypedMembers("dict-member", "items", "Opts")
        self.assertEqual(len(itemsMembers), 1)
        assert isinstance(itemsMembers[0], ast.DictionaryMember) and itemsMembers[0].default is not None
        self.assertEqual(itemsMembers[0].default.valueText, "[]")

        metaMembers = parser.findTypedMembers("dict-member", "meta", "Opts")
        assert isinstance(metaMembers[0], ast.DictionaryMember) and metaMembers[0].default is not None
        self.assertEqual(metaMembers[0].default.valueText, "{}")

        titleMembers = parser.findTypedMembers("dict-member", "title", "Opts")
        assert isinstance(titleMembers[0], ast.DictionaryMember) and titleMembers[0].default is not None
        self.assertTrue(titleMembers[0].type.nullable)
        self.assertEqual(titleMembers[0].default.valueText, "null")

        # Bare argument-name lists short-circuit without TokenStream backtracking
        self.assertIsNone(parseArgumentListText(""))
        self.assertIsNone(parseArgumentListText("a, b"))
        self.assertIsNone(parseArgumentListText("...items"))
        self.assertIsNotNone(parseArgumentListText("long a, optional DOMString b"))
        self.assertEqual(len(parser.findMethods("Alpha/ping(a)")), 1)
        self.assertEqual(len(parser.findMethods("Alpha/ping()")), 2)
        self.assertEqual(parser.normalizedMethodNames("ping(a, b)", "Alpha"), ["ping(a, b)", "ping(a)"])

        # Trailing unconsumed tokens after a typed argument list fail and report an error
        ui = _CaptureUI()
        self.assertIsNone(parseArgumentListText("long a extra garbage", ui=ui))
        self.assertIsNone(parseArgumentListText("long a, optional DOMString b;", ui=ui))
        self.assertEqual(len(ui.errors), 2)
        self.assertIn("extra garbage", ui.errors[0][1])
        self.assertIn(";", ui.errors[1][1])

        # End-to-end: trailing junk in <dfn method> and argumentdef tables flags an error
        bsText = """<pre class=metadata>
Title: Trailing Arglist Test
Group: test
Shortname: trailing-arglist
Level: 1
Status: LS
ED: http://example.com/trailing-arglist
Abstract: Testing trailing tokens in method argument lists.
Editor: Example Editor
Date: 1970-01-01
</pre>

<pre class=idl>
interface Foo {
  undefined bar(long a);
};
</pre>

<dfn method for=Foo>bar(long a extra garbage)</dfn>

<table class=argumentdef data-dfn-for="Foo/bar(long a junk)">
 <tbody>
  <tr>
   <td>a
   <td>
   <td>
   <td>
   <td>desc
</table>
"""
        buf = io.StringIO()
        with m.newMessageState(fh=buf, printMode="plain", dieOn="nothing", printOn="everything"):
            doc = Spec(
                inputSource=InputSource.StringInputSource(bsText, sourceName="<trailing-arglist-test>"),
                fileRequester=retrieve.DataFileRequester(fileType="readonly"),
                testing=True,
            )
            doc.preprocess()
            doc.close()
        out = buf.getvalue()
        self.assertIn('Unexpected trailing tokens in WebIDL argument list: "extra garbage"', out)
        self.assertIn('Unexpected trailing tokens in WebIDL argument list: "junk"', out)

    def test_exact_line_numbers_across_idl_errors_and_lints(self) -> None:
        body = """<pre class=idl>
interface GoodHolder {
  attribute UnknownType1 bad1;
};

[Constructor()]
interface OldCtor {
  attribute UnknownType2 bad2;
};
</pre>

<pre class=idl>

namespace UnexposedNs {
  undefined go(UnknownType3 x);
};
</pre>

<script type=idl>
interface ScriptIface {
  attribute UnknownType4 bad4;
};
</script>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-exposed yes")
        with doc:
            pre1 = find("pre.idl", doc)
            assert pre1 is not None
            base = h.parseLineNumber(pre1)
            assert base is not None
            self.assertIn(f"LINE {base + 2}: No 'idl-name' refs found for 'UnknownType1'.", console)
            self.assertIn(
                f"LINE {base + 5}: The [Constructor] extended attribute (on OldCtor) is deprecated",
                console,
            )
            self.assertIn(f"LINE {base + 7}: No 'idl-name' refs found for 'UnknownType2'.", console)
            self.assertIn(
                f"LINE {base + 13}: The 'UnexposedNs' namespace is missing an [Exposed] extended attribute.",
                console,
            )
            self.assertIn(f"LINE {base + 14}: No 'idl-name' refs found for 'UnknownType3'.", console)
            self.assertIn(f"LINE {base + 20}: No 'idl-name' refs found for 'UnknownType4'.", console)
            # None of the IDL errors should fall back to approximate '~' line numbers
            self.assertNotIn("LINE ~", console)

    def test_ast_attribute_info_webidl_builtins_and_deduped_local_refs(self) -> None:
        body = """
<pre class=anchors>
url: https://example.com/custom-byte; type: interface; text: byte;
</pre>

<xmp class=idl>
[Exposed=Window]
interface Sample {
  readonly attribute [EnforceRange] unsigned long? size;
  attribute DOMString name;
  attribute byte customByte;
  undefined act(long x, optional boolean flag = false);
};

dictionary SampleInit {
  required [EnforceRange] short count;
  sequence<DOMString> tags = [];
};
</xmp>

<dl id=sample-members>
  <dt><dfn attribute for=Sample oldids="legacy-size">size</dfn></dt>
  <dd>The size.</dd>
  <dt><dfn attribute for=Sample>name</dfn></dt>
  <dd>The name.</dd>
  <dt><dfn method for=Sample lt="act(x)">act(x)</dfn></dt>
  <dd>Perform an action.</dd>
  <dt><dfn dict-member for=SampleInit>tags</dfn></dt>
  <dd>Tags list.</dd>
</dl>
"""
        doc, console = _preprocessSpec(body, extraMeta="Complain About: missing-manual-idl-dfns no")
        self.assertEqual(console, "")
        with doc:
            # attribute-info / dict-member-info filled from AST (including stripped [EnforceRange])
            dts = findAll("#sample-members > dt", doc)
            sizeInfo = h.outerHTML(dts[0])
            self.assertIn("unsigned long", sizeInfo)
            self.assertIn(", readonly", sizeInfo)
            self.assertIn(", nullable", sizeInfo)
            # Manual dfn with oldids must NOT be double-wrapped in <code><code>
            self.assertNotIn('<code><span class="bs-old-id"', sizeInfo)

            tagsInfo = h.outerHTML(dts[3])
            self.assertIn("sequence", tagsInfo)
            self.assertIn("defaulting to <code>[]</code>", tagsInfo)

            # WebIDL built-in fast path resolves DOMString/boolean to webidl, while <pre class=anchors> overrides byte
            domStrLink = find('pre.idl a[href="https://webidl.spec.whatwg.org/#idl-DOMString"]', doc)
            self.assertIsNotNone(domStrLink)
            byteLink = find('pre.idl a[href="https://example.com/custom-byte"]', doc)
            self.assertIsNotNone(byteLink)

            # Manual local dfns must not produce duplicate Ref entries in localRefs
            for refList in doc.refs.localRefs.refs.values():
                seen: set[tuple[str, str, tuple[str, ...]]] = set()
                for ref in refList:
                    key = (ref.type, ref.url, tuple(ref.for_))
                    self.assertNotIn(key, seen)
                    seen.add(key)

            # Optional-arg alias `act(x, flag)` was still registered on the manual dfn
            self.assertIn("act(x, flag)", doc.refs.localRefs.refs)

            # IDL Index cloned detached with <dfn> -> <a href="#..."> and IDs stripped
            idlIndex = find("#idl-index", doc)
            assert idlIndex is not None
            idlIndexPre = idlIndex.nextSiblingElement()
            assert idlIndexPre is not None and idlIndexPre.tag == "pre"
            self.assertEqual(findAll("dfn", idlIndexPre), [])
            self.assertEqual(h.findByAttr(idlIndexPre, "id"), [])
            self.assertIsNotNone(find('a[href="#sample"]', idlIndexPre))

            # collectSyntaxHighlightables skips auto-generated IDL <code> descendants
            highlightables = h.collectSyntaxHighlightables(doc.body)
            for el in highlightables:
                if el.tag == "code" and el.parent is not None and el.parent.parent is not None:
                    gp = el.parent.parent
                    self.assertFalse(gp.tag in ("pre", "xmp") and gp.hasClass("idl"))

    def test_manually_filled_attribute_info_does_not_abort_later_spans(self) -> None:
        body = """
<xmp class=idl>
[Exposed=Window]
interface Sample {
  readonly attribute unsigned long size;
  attribute DOMString name;
};

dictionary SampleInit {
  boolean enabled = true;
};
</xmp>

<dl id=members>
  <dt><dfn attribute for=Sample>size</dfn>, <span attribute-info for="Sample/size">custom info</span></dt>
  <dd>The size.</dd>
  <dt><dfn attribute for=Sample>name</dfn></dt>
  <dd>The name.</dd>
  <dt><dfn dict-member for=SampleInit>enabled</dfn></dt>
  <dd>Whether enabled.</dd>
</dl>
"""
        doc, console = _preprocessSpec(body)
        self.assertEqual(console, "")
        with doc:
            dts = findAll("#members > dt", doc)
            self.assertIn("custom info", dts[0].textContent())
            self.assertNotIn("unsigned long", dts[0].textContent())
            self.assertIn("of type DOMString", dts[1].textContent())
            self.assertIn("of type boolean, defaulting to true", dts[2].textContent())

    def test_multi_for_dict_member_and_attribute_info(self) -> None:
        # Regression test for #2571: multiple `for` containers on dict-member / attribute dfns
        # collapse identical signatures and group differing ones by container.
        bodyTwo = """
<xmp class=idl>
dictionary EffectTiming {
  double delay = 0;
  DOMString shared = "auto";
};
dictionary OptionalEffectTiming {
  double delay;
  DOMString shared = "auto";
};
[Exposed=Window]
interface Alpha {
  readonly attribute DOMString label;
  attribute long count;
};
[Exposed=Window]
interface Beta {
  readonly attribute DOMString label;
  readonly attribute long count;
};
</xmp>

<dl id=dict-members dfn-type=dict-member dfn-for="EffectTiming, OptionalEffectTiming">
  <dt><dfn>delay</dfn></dt>
  <dd>Different defaults across dictionaries.</dd>
  <dt><dfn>shared</dfn></dt>
  <dd>Identical across dictionaries.</dd>
</dl>

<dl id=iface-attrs dfn-type=attribute dfn-for="Alpha, Beta">
  <dt><dfn>label</dfn></dt>
  <dd>Identical attributes.</dd>
  <dt><dfn>count</dfn></dt>
  <dd>Different readonly flags.</dd>
</dl>

<p id=manual-span><span dict-member-info for="EffectTiming/delay, OptionalEffectTiming/delay"></span></p>
<p id=links>{{EffectTiming/delay}}, {{OptionalEffectTiming/delay}}, {{Alpha/label}}, {{Beta/label}}</p>
"""
        doc, console = _preprocessSpec(bodyTwo)
        self.assertEqual(console, "")
        with doc:
            dictDts = findAll("#dict-members > dt", doc)
            self.assertEqual(
                dictDts[0].textContent(),
                "delay,  of type double, defaulting to 0 (for EffectTiming); of type double (for OptionalEffectTiming)",
            )
            self.assertEqual(dictDts[1].textContent(), 'shared,  of type DOMString, defaulting to "auto"')
            # Container names in `(for ...)` are auto-linked to their IDL dictionary definitions.
            self.assertIsNotNone(find('a[href="#dictdef-effecttiming"]', dictDts[0]))
            self.assertIsNotNone(find('a[href="#dictdef-optionaleffecttiming"]', dictDts[0]))

            attrDts = findAll("#iface-attrs > dt", doc)
            self.assertEqual(attrDts[0].textContent(), "label,  of type DOMString, readonly")
            self.assertEqual(
                attrDts[1].textContent(),
                "count,  of type long (for Alpha); of type long, readonly (for Beta)",
            )
            self.assertIsNotNone(find('a[href="#alpha"]', attrDts[1]))
            self.assertIsNotNone(find('a[href="#beta"]', attrDts[1]))

            manualSpan = find("#manual-span > span", doc)
            assert manualSpan is not None
            self.assertEqual(
                manualSpan.textContent(),
                " of type double, defaulting to 0 (for EffectTiming); of type double (for OptionalEffectTiming)",
            )

        # Grouping 3 containers where 1st and 3rd share a signature lists both in one `(for ...)` group.
        bodyThree = """
<xmp class=idl>
dictionary EffectTiming {
  double delay = 0;
};
dictionary OptionalEffectTiming {
  double delay;
};
dictionary ThirdTiming {
  double delay = 0;
};
</xmp>
<dl id=three-dicts dfn-type=dict-member dfn-for="EffectTiming, OptionalEffectTiming, ThirdTiming">
  <dt><dfn>delay</dfn></dt>
  <dd>Groups matching containers together.</dd>
</dl>
"""
        doc3, console3 = _preprocessSpec(bodyThree)
        self.assertEqual(console3, "")
        with doc3:
            dt3 = find("#three-dicts > dt", doc3)
            assert dt3 is not None
            self.assertEqual(
                dt3.textContent(),
                "delay,  of type double, defaulting to 0 (for EffectTiming, ThirdTiming); of type double (for OptionalEffectTiming)",
            )

        # Missing container in a multi-for list still reports a clear error naming the missing target.
        bodyErr = """
<xmp class=idl>
dictionary EffectTiming {
  double delay = 0;
};
</xmp>
<dl dfn-type=dict-member dfn-for="EffectTiming, MissingDict">
  <dt><dfn>delay</dfn></dt>
  <dd>Missing second dictionary.</dd>
</dl>
"""
        _, consoleErr = _preprocessSpec(bodyErr)
        self.assertIn("Couldn't find target MissingDict/delay 'dict-member'.", consoleErr)
