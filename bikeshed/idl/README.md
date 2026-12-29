# Bikeshed WebIDL Parser & Markup Subsystem (`bikeshed/idl`)

This package implements Bikeshed's built-in single-pass WebIDL parser, compact AST, symbol/method query API, direct DOM markup builders, markup merger, and `argumentdef` type renderer.

All internal submodules are lazy-loaded behind [`__init__.py`](__init__.py) so specs without WebIDL never pay import cost for the parser.

## Module Overview

- [`__init__.py`](__init__.py) — Lazy facade exposed as `from bikeshed import idl`. Short-circuits `markupIDL()` and `processIDL()` on specs without `.idl` or `<script type=idl>` elements, and lazily resolves re-exports via `__getattr__`.
- [`tokenizer.py`](tokenizer.py) — Single-pass regex lexer (`TokenStream` with `formatLineAt()`), integer token kind constants (`TOK_EOF`..`TOK_OTHER`), WebIDL keyword/type classification sets (`KEYWORDS`, `BUFFER_TYPES`, `STRING_TYPES`, `OBJECT_TYPES`, `ARGUMENT_NAME_KEYWORDS`, etc.), `stripLeadingUnderscore()`, and `IDLUIProtocol`.
- [`ast.py`](ast.py) — Compact `__slots__` WebIDL AST (`IdlType` with `.nullable` / `.unattributedNonNullText`, `DefaultValue` with `.valueText`, `Inheritance`, `ArgumentList`, `ExtendedAttributeList`, `Construct` with `.lineNum`, and concrete construct classes).
- [`parser.py`](parser.py) — Single-pass LL(1)/LL(k) recursive-descent grammar parser (`parseConstructs`), error recovery, legacy WebIDL compatibility, and fast-pathed `parseArgumentListText()`.
- [`queries.py`](queries.py) — `IDLParser` symbol table and indexed symbol/method/member query API (`parse`, `find`, `findAll`, `findMethods`, `normalizedMethodNames`, `findTypedMembers`).
- [`validation.py`](validation.py) — Semantic validation (`checkDictionaryArguments`, `validateIDLConstructs`, `validateIDLOverloads`) and diagnostic adapters (`IDLUI`, `IDLSilent`).
- [`builtins.py`](builtins.py) — Pre-populated WebIDL built-in `Ref` fast path (`resolveWebIDLBuiltin`), local manual-dfn lookup (`findLocalManualDfn`), linking-text merging (`mergeManualDfnLinkingTexts`), and IDL block/ID helpers (`parseForcedInterfaces`, `canPreResolveLinks`, `normalizeIdlWhitespace`, `staticIdlDfnIds`).
- [`builders.py`](builders.py) — Direct and indirect AST-to-DOM builder (`IDLBuilder`, with monotonic exact line-number tracking and shared semantic rules) and `NewIdlDfn`.
- [`merge.py`](merge.py) — Conservative markup merger (`mergeMarkup`) that interleaves author-written HTML inside `<pre class=idl>` blocks with parser-generated `<a>`/`<idl>` elements when valid, or drops misnested author markup with errors.
- [`productions.py`](productions.py) — `nodesFromType()` renderer turning an `ast.IdlType` into a linked `<code class="idl">` element for `argumentdef` tables.
- [`main.py`](main.py) — Spec-level passes (`markupIDL`, `processIDL`, `markupIDLBlock`), `resolveArgumentMethod()`, `checkForExtraneousXmp()`, and `getParser()`.

### Module Dependency Order

The package forms a strict acyclic DAG (enforced by `pylint` and `ruff`'s `TID253` lazy-import rules in `pyproject.toml`):

```text
tokenizer
  └─> ast
        ├─> parser (also imports tokenizer)
        │     └─> queries (also imports tokenizer, ast, parser)
        ├─> validation (imports ast)
        ├─> builtins (standalone: config, h, refs.ref)
        │     └─> builders (imports tokenizer, ast, validation, builtins)
        │           └─> main (imports ast, queries, validation, builtins, builders; lazy-imports merge)
        ├─> productions
        └─> __init__ (lazy facade for all submodules)
```

---

## Core Data Structures & Classes

### Tokenization (`tokenizer.py`)

**`TokenStream`** lexes an IDL block in one pass using a single compiled master regex (`_TOKEN_RE`) that consumes whitespace, `//` line comments, and `/* ... */` block comments inside the regex engine and emits only real tokens into flat parallel lists:

- `raw: str` — Original source string of the IDL block.
- `kinds: list[int]` — Integer kind constants (`TOK_IDENT`, `TOK_KEYWORD`, `TOK_PUNCT`, `TOK_INT`, `TOK_FLOAT`, `TOK_STRING`, `TOK_OTHER`, terminated by `TOK_EOF`).
- `texts: list[str]` — Exact token strings (`""` for the trailing `TOK_EOF` sentinel).
- `starts: list[int]` / `ends: list[int]` — Character offsets `[start, end)` of each token in `raw` (`len(raw)` for `TOK_EOF`).
- `pos: int` — Current integer cursor; lookahead/backtracking is just saving and restoring `pos`.

Because trivia is preserved implicitly by the gaps between `ends[i - 1]` and `starts[i]`, the stream allocates no trivia or punctuation wrapper objects while providing:

- `slice(startTok, endTok)` — O(1) lossless source substring via `raw[starts[startTok]:ends[endTok - 1]]`.
- `lineAt(tokIdx)` / `lineAfter(tokIdx)` — Lazy 1-based line numbers (`raw.count("\n", 0, ...)`), only computed when emitting diagnostics.
- `seekMatching(stopPuncts)` / `reportSyntaxError(...)` / `reportError(...)` / `reportIgnored(...)` — Nesting-aware (`()`, `{}`, `[]`) recovery and error reporting.

### AST (`ast.py`)

Every node uses `__slots__` and carries `(stream, startTok, endTok)` token spans so `str(node)` and DOM building stay lossless without reconstructing text from child objects.

- **`IdlType`** — Unified node for all WebIDL types, discriminated by integer `kind`:
  - Leaf/builtin kinds: `TYPE_PRIMITIVE`, `TYPE_STRING`, `TYPE_BUFFER`, `TYPE_OBJECT`, `TYPE_ANY`, `TYPE_NAMED`.
  - Parameterized/composite kinds: `TYPE_SEQUENCE` (`sequence`, `async_sequence`, `FrozenArray`, `ObservableArray`), `TYPE_PROMISE`, `TYPE_RECORD` (with `keyTok`), `TYPE_UNION` (with `unionMembers`).
  - Tracks `startTok` (including leading `extAttrs`), `innerStartTok` (after leading `extAttrs`), `baseEndTok` (before `?`/`[]` suffix), and `endTok` (including suffix), providing `.nullable` (O(1) trailing-`?` check), `.suffixText`, `.unattributedText`, `.unattributedNonNullText` (used for `attribute-info` and `[PutForwards]`), and `.typeNames` (top-level named types used for required-dictionary validation).
- **`ExtendedAttribute` & `ExtendedAttributeList`** — Unified node for all 10 WebIDL extended attribute grammars (`EXT_NO_ARGS`, `EXT_ARG_LIST`, `EXT_IDENT`, `EXT_IDENT_LIST`, `EXT_NAMED_ARG_LIST`, `EXT_TYPE_PAIR`, `EXT_STRING`, `EXT_INT`, `EXT_DECIMAL`, `EXT_INT_LIST`) plus `EXT_UNKNOWN` fallback. Classifies `[Constructor]`, `[LegacyFactoryFunction]`, and `[NamedConstructor]` with `idlType == "constructor"`.
- **`Argument` & `ArgumentList`** — Method/callback/extended-attribute arguments with `optional`, `variadic`, `required`, `default` (`DefaultValue`), `closeParenTok` (for dictionary-validation line reporting), `argumentNames` (all trailing-optional variants plus `...` variadic prefix), and `matchesNames()`.
- **`Construct` hierarchy**:
  - Top-level containers: `Interface` (covers both `interface` and `interface mixin` via `isMixin`; seeds `members` with any constructor extended attributes before body members), `Namespace`, `Dictionary` (with cycle-safe `hasRequiredMembers(symbolTable)`), `Callback` (either callback function with `returnType`/`arguments`, or `callback interface` wrapping an `Interface`).
  - Top-level definitions/statements: `Enum`, `Typedef`, `Const` (also valid as a member), `IncludesStatement`, `ImplementsStatement` (legacy), `SyntaxErrorConstruct`.
  - Members: `Attribute` (regular, mixin, `readonly`, `inherit`, `static`, `stringifier`), `Operation` (regular, special with `specialToks`, `static`, `stringifier`, and `constructor` with `isConstructor=True`), `IterableMember` (`iterable`, `legacyiterable`, `async_iterable`), `MaplikeMember`, `SetlikeMember`, `DictionaryMember`. Both `Attribute` and `Operation` track `isStatic` and `staticClashes`: static members append `static `-prefixed aliases to `linkingTexts`, or emit only the `static `-prefixed forms (and prefix `normalName`) when `staticClashes` is set.
  - Shared query interface on `Construct` / `_ContainerConstruct`: `idlType`, `name`, `methodName`, `methodNames`, `linkingTexts`, `argumentForValues`, `normalName`, `fullName`, `findMember(s)`, `findMethod(s)`, `findArgument(s)`, `matchesArgumentNames()`. Leading `_` escapes are stripped in `.name` while preserved in `stream.texts[nameTok]`.

### Parser & Queries (`parser.py`, `queries.py`)

**`IDLParser`** parses one or more IDL blocks into `self.constructs` and registers named top-level types (`Interface`, `Namespace`, `Dictionary`, `Enum`, `Typedef`, `Callback`) in `self.symbolTable`:

- **Single-pass dispatch**: Top-level definitions and interface/mixin/namespace/dictionary members parse any leading `[ExtendedAttributeList]` once, then dispatch in O(1) on the next keyword/token (falling back to `SyntaxErrorConstruct` only on malformed input). Extended attributes similarly dispatch on the token after the attribute identifier (`=`, `(`, or delimiter).
- **Error recovery & legacy support**:
  - Missing semicolons skip to `;` or `}` without consuming the enclosing block's closing `}`.
  - Unrecognized constructs/members emit `SyntaxErrorConstruct` and continue parsing subsequent definitions/members.
  - Variadic arguments followed by another argument emit an error once the enclosing argument list commits.
  - Legacy syntax (`in`/`out`, `inherits getter`, `getraises`/`setraises`/`raises(...)`, multiple inheritance `, B, C`, top-level `const`, `implements`, `legacyiterable`, `creator`/`legacycaller`) is accepted, reported as notes where appropriate, and preserved verbatim.
- **Query & normalization methods**:
  - `parse(text, ui=None) -> list[ast.Construct]` — Appends parsed constructs to `self.constructs`, updates `self.symbolTable` and `_constructsByName`, marks `staticClashes` for static operations/attributes sharing a name with a regular one across local non-mixin `interface` / `partial interface` blocks, invalidates lazy member/method indices, and returns the newly parsed slice.
  - `find(name)` / `findAll(name)` — O(1)-indexed construct lookups plus member/argument search (supports bare names, `Interface/member`, `Interface.member`, `Interface/method/arg`, stripping `(...)`).
  - `findMethods(methodText)` — Indexed method resolution with IDL-autolink flexibility (`Foo/bar(a, b)`, `Foo/static bar(a, b)`, omitted optional/variadic args, typed args, argless `Foo/bar()`, parenless `Foo/bar`, constructor aliases `Foo/Foo(...)`/`Foo/Foo`/`Foo(...)`, leading `_` escapes, overloads across `partial` blocks, and unqualified `bar()`). Used via `resolveArgumentMethod()` by [`datablocks/defs.py`](../datablocks/defs.py) and [`dfns/main.py`](../dfns/main.py).
  - `normalizedMethodNames(methodText, interfaceName=None, ui=None, *, dfnType=None)` — Normalizes typed or untyped method/constructor/stringifier signatures (including optional-arg subsets, constructor aliases, leading `_` escapes, `partial` blocks, unambiguous argless `()` fallback, and fallback to clashing static methods when a bare signature matches no regular method) for implicit and explicit `lt` values in [`dfns/main.py`](../dfns/main.py).
  - `findTypedMembers(refType, memberName, containerName=None)` — Lazy-indexed lookup of `Attribute` / `DictionaryMember` AST nodes (supporting `static `-prefixed attribute names, and preferring regular attributes over clashing static ones on bare lookups), used by `attribute-info` / `dict-member-info` in [`dfns/attributeInfo.py`](../dfns/attributeInfo.py) and static attribute normalization in [`dfns/main.py`](../dfns/main.py).

---

## Bikeshed Integration Pipeline

### 1. Parse & Validation Pass (`main.py:markupIDL`, `validation.py`, `builders.py`, `merge.py`)

Called from `Spec.processDocument()` before local dfns are collected:

1. Finds all `<pre class="idl">`, `<xmp class="idl">` (without `bs-no-idl`), and `<script type="idl">` (rewritten to `<pre class="idl">`), recording normative blocks in `doc.idlCddl.normativeIdlBlocks` (reused later by `boilerplate.addIDLSection()`).
2. **Parse phase**: Parses every normative block once via `doc.widl.parse(text, ui=IDLUI.fromEl(el, buffered=True))` (accounting for `bs-line-number-content-adjustment` for exact source lines) so every block's symbols are registered in `doc.widl.symbolTable` before dictionary validation runs.
3. **Validation & deferral**: Flushes buffered parse diagnostics in document order and runs `validateIDLConstructs()` (`[Constructor]` deprecation, required-dictionary-argument checks, recursive `typedef` checks, `sequence<T>` attribute/constant checks, and conservative local-only union / nullable-union checks with exact line numbers), followed by `validateIDLOverloads()` once across `doc.widl.constructs` (conservative local-only `#idl-overloading` validation):
   - **Plain-text blocks (the common case, `!el.hasChildElements()`):** Queues `(el, ui, blockConstructs)` in `doc.idlCddl.pendingParsedIdlBlocks` — deferring DOM emission until after `dfns.processDfns()` so no intermediate `<idl>` elements are created.
   - **Blocks with manual author HTML (`el.hasChildElements()`):** Eagerly builds `<idl>` placeholders via `IDLBuilder`, merges them with author HTML via `mergeMarkup()` before `dfns.processDfns()`, and queues remaining `<idl>` elements in `doc.idlCddl.pendingIdlBlocks`.

### 2. Direct DOM Emission & Definition Registration (`main.py:processIDL`, `builtins.py`, `builders.py`)

Called from `Spec.processDocument()` right after manual `<dfn>` elements are indexed in `doc.refs.localRefs`:

1. For each deferred plain-text block in `doc.idlCddl.pendingParsedIdlBlocks`, **`IDLBuilder.buildDirectInto()`** walks the AST once with monotonic line tracking (`_curLine`), building detached nodes via `Element.newEmpty()` and bulk-attaching once via `container.setFreshChildren()`:
   - Every emitted `<a>` and `<dfn>` receives its exact source `lineNumber` and `parseContext`.
   - Defining names check `findLocalManualDfn()` against `doc.refs.localRefs` in O(1):
     - If matched to a manual `<dfn>` (unless forced via `bs-dfn-force`), merges only genuinely new linking texts via `mergeManualDfnLinkingTexts()` (avoiding redundant re-classification and duplicate `Ref` entries), emits the final `<a>`, and records exact matches in `doc.idlCddl.preResolvedRefs`.
     - Otherwise emits the final `<dfn>` (with `data-dfn-type`, `data-lt`, `data-dfn-for`, `id` / `bs-alternate-id`, `data-export`/`data-noexport`, and inner `<code bs-nohighlight>`) directly from AST metadata and block-level inherited attributes.
   - Built-in WebIDL types (`DOMString`, `boolean`, `unsigned long`, `Promise`, `sequence`, etc.) are pre-resolved via `resolveWebIDLBuiltin()` into `doc.idlCddl.preResolvedRefs` whenever safe (not building WebIDL itself and not overridden locally, via `<pre class=anchors>`, or via `link-defaults`).
2. Any merged blocks in `doc.idlCddl.pendingIdlBlocks` run through `markupIDLBlock()` + `dfns.classifyDfns()`.
3. Runs `h.dedupIDs(doc)` once, then registers new IDL `<dfn>`s directly via `doc.refs.addIdlLocalDfns()` and newly added manual-dfn aliases via `doc.refs.addLocalDfnTexts()`.

### 3. Other Bikeshed Consumers

- [`Spec.py`](../Spec.py) — Lazily instantiates `doc.widl` via `idl.getParser()`, holds IDL/CDDL pass state in `doc.idlCddl` (`IdlCddlState`), and invokes `idl.markupIDL(self)` and `idl.processIDL(self)`.
- [`links.py`](../links.py) (`processAutolinks`) — Consumes `doc.idlCddl.preResolvedRefs` to skip `classifyLink` / `getRef` for pre-resolved manual-dfn and WebIDL built-in links while preserving document-order `ref-for-*` numbering and `refsJSON` ref-hints.
- [`dfns/attributeInfo.py`](../dfns/attributeInfo.py) (`fillAttributeInfoSpans`) — Queries `doc.widl.findTypedMembers()` directly for `attribute-info` and `dict-member-info` spans.
- [`datablocks/defs.py`](../datablocks/defs.py) (`formatArgumentdefTables`) — Runs before `dfns.processDfns()`, resolves methods and canonical `data-dfn-for` values via `idl.resolveArgumentMethod()`, checks `arg.type.nullable`, and renders parameter types via `idl.nodesFromType(arg.type)`.
- [`dfns/main.py`](../dfns/main.py) (`classifyDfns`) — Calls `doc.widl.normalizedMethodNames()` for `<dfn method>` linking texts and `idl.resolveArgumentMethod()` to expand standalone `<dfn argument>` `data-dfn-for` values.
- [`boilerplate/indexes.py`](../boilerplate/indexes.py) (`addIDLSection`) — Reuses `doc.idlCddl.normativeIdlBlocks` and builds a detached `<pre>` via `_buildIndexPre()` (shared with `addCDDLSection`) before attaching once.
- [`lint/missingExposed.py`](../lint/missingExposed.py) — Inspects `doc.widl.constructs` for `[Exposed]` / `[NoInterfaceObject]` / `[LegacyNoInterfaceObject]` on non-partial namespaces, non-mixin interfaces, and callback interfaces with constants, emitting exact line numbers via `construct.nameLineNum`.
- [`lint/unmatchedIdlDfns.py`](../lint/unmatchedIdlDfns.py) — Checks prose IDL `<dfn>`s against `doc.idlCddl.matchedIdlDfns`, `doc.idlCddl.normativeIdlBlocks`, and `bs-idl-def-link` anchors (unnamed special operations and manual merged `<a>` links) without importing `bikeshed.idl`.
- [`lint/missingManualIdlDfns.py`](../lint/missingManualIdlDfns.py) — Reports auto-generated IDL `method` and `attribute` `<dfn>`s recorded in `doc.idlCddl.missingManualIdlDfns` (populated by `IDLBuilder` / `markupIDLBlock`, excluding `[Default]`, HTML's full-reflection `[Reflect*]` attributes, `callback interface` members, and `for`-capitalization mismatches) in `doc.idlCddl.normativeIdlBlocks` order without importing `bikeshed.idl`.

---

## Practical Notes

- **Lazy-import hygiene**: All submodules (`bikeshed.idl.tokenizer`, `ast`, `parser`, `queries`, `validation`, `builtins`, `builders`, `merge`, `productions`, `main`) are listed in `banned-module-level-imports` in `pyproject.toml`. External callers should import `from bikeshed import idl` (or put type-only imports behind `if t.TYPE_CHECKING:`).
- **Adding new WebIDL types/keywords**: Update the classification sets in [`tokenizer.py`](tokenizer.py), type parsing in [`parser.py`](parser.py), built-in refs in [`builtins.py`](builtins.py), markup specs in [`builders.py`](builders.py), and type rendering in [`productions.py`](productions.py) together.
- **Tests**: Unit tests live in [`tests/unit/test_idl_parser.py`](../../tests/unit/test_idl_parser.py) (tokenizer, parser, AST, queries, error recovery, dictionary validation, `IDLBuilder`, `nodesFromType`), [`tests/unit/test_idl_cddl_highlight.py`](../../tests/unit/test_idl_cddl_highlight.py) (end-to-end Spec IDL processing), and [`tests/unit/test_spec_and_passes.py`](../../tests/unit/test_spec_and_passes.py) (`TestWebIdlMethods`).
