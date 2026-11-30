# Bikeshed WebIDL Parser & Markup Subsystem (`bikeshed/idl`)

This package implements Bikeshed's built-in single-pass WebIDL parser, compact AST, symbol/method query API, direct DOM markup builders, markup merger, and `argumentdef` type renderer.

All internal submodules are lazy-loaded behind [`__init__.py`](__init__.py) so specs without WebIDL never pay import cost for the parser.

## Module Overview

- [`__init__.py`](__init__.py) — Lazy facade exposed as `from bikeshed import idl`. Short-circuits `markupIDL()` and `processIDL()` on specs without `.idl` or `<script type=idl>` elements, and lazily resolves re-exports via `__getattr__`.
- [`tokenizer.py`](tokenizer.py) — Single-pass regex lexer (`TokenStream`), integer token kind constants (`TOK_EOF`..`TOK_OTHER`), WebIDL keyword/type classification sets (`KEYWORDS`, `BUFFER_TYPES`, `STRING_TYPES`, `OBJECT_TYPES`, `ARGUMENT_NAME_KEYWORDS`, etc.), `stripLeadingUnderscore()`, and `IDLUIProtocol`.
- [`ast.py`](ast.py) — Compact `__slots__` WebIDL AST (`IdlType`, `DefaultValue`, `Inheritance`, `ArgumentList`, `ExtendedAttributeList`, `Construct`, and concrete construct classes).
- [`parser.py`](parser.py) — Single-pass LL(1)/LL(k) recursive-descent parser (`IDLParser`), error recovery, legacy WebIDL compatibility, `parseArgumentListText()`, and symbol/method query API (`find`, `findAll`, `findMethods`, `normalizedMethodNames`).
- [`markers.py`](markers.py) — Direct AST-to-DOM builders (`IDLTreeBuilder`, `IDLBuilder`, `DebugIDLBuilder`) and diagnostic adapters (`IDLUI`, `IDLSilent`).
- [`merge.py`](merge.py) — Conservative markup merger (`mergeMarkup`) that interleaves author-written HTML inside `<pre class=idl>` blocks with parser-generated `<a>`/`<idl>` elements when valid, or drops misnested author markup with errors.
- [`productions.py`](productions.py) — `nodesFromType()` renderer turning an `ast.IdlType` into a linked `<code class="idl">` element for `argumentdef` tables.
- [`main.py`](main.py) — Spec-level passes (`markupIDL`, `processIDL`, `markupIDLBlock`), `checkForExtraneousXmp()`, `combineIdlLinkingTexts()`, `normalizeIdlWhitespace()`, and `getParser()`.

### Module Dependency Order

The package forms a strict acyclic DAG (enforced by `pylint` and `ruff`'s `TID253` lazy-import rules in `pyproject.toml`):

```text
tokenizer
  └─> ast
        ├─> parser (also imports tokenizer)
        │     └─> markers (also imports tokenizer, ast)
        └─> productions
              └─> main (also imports ast, markers, merge, parser)
                    └─> __init__ (lazy facade)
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
  - Tracks `startTok` (including leading `extAttrs`), `innerStartTok` (after leading `extAttrs`), `baseEndTok` (before `?`/`[]` suffix), and `endTok` (including suffix), providing `.suffixText`, `.unattributedText` (used for `bs-type`), and `.typeNames` (top-level named types used for required-dictionary validation).
- **`ExtendedAttribute` & `ExtendedAttributeList`** — Unified node for all 10 WebIDL extended attribute grammars (`EXT_NO_ARGS`, `EXT_ARG_LIST`, `EXT_IDENT`, `EXT_IDENT_LIST`, `EXT_NAMED_ARG_LIST`, `EXT_TYPE_PAIR`, `EXT_STRING`, `EXT_INT`, `EXT_DECIMAL`, `EXT_INT_LIST`) plus `EXT_UNKNOWN` fallback. Classifies `[Constructor]`, `[LegacyFactoryFunction]`, and `[NamedConstructor]` with `idlType == "constructor"`.
- **`Argument` & `ArgumentList`** — Method/callback/extended-attribute arguments with `optional`, `variadic`, `required`, `default` (`DefaultValue`), `closeParenTok` (for dictionary-validation line reporting), `argumentNames` (all trailing-optional variants plus `...` variadic prefix), and `matchesNames()`.
- **`Construct` hierarchy**:
  - Top-level containers: `Interface` (covers both `interface` and `interface mixin` via `isMixin`; seeds `members` with any constructor extended attributes before body members), `Namespace`, `Dictionary` (with cycle-safe `hasRequiredMembers(symbolTable)`), `Callback` (either callback function with `returnType`/`arguments`, or `callback interface` wrapping an `Interface`).
  - Top-level definitions/statements: `Enum`, `Typedef`, `Const` (also valid as a member), `IncludesStatement`, `ImplementsStatement` (legacy), `SyntaxErrorConstruct`.
  - Members: `Attribute` (regular, mixin, `readonly`, `inherit`, `static`, `stringifier`), `Operation` (regular, `SpecialOperation` with `specialToks`, `static`, `stringifier`, and `constructor` with `isConstructor=True`), `IterableMember` (`iterable`, `legacyiterable`, `async_iterable`), `MaplikeMember`, `SetlikeMember`, `DictionaryMember`.
  - Shared query interface on `Construct` / `_ContainerConstruct`: `idlType`, `name`, `methodName`, `methodNames`, `normalName`, `fullName`, `findMember(s)`, `findMethod(s)`, `findArgument(s)`, `matchesArgumentNames()`. Leading `_` escapes are stripped in `.name` while preserved in `stream.texts[nameTok]`.

### Parser & Queries (`parser.py`)

**`IDLParser`** parses one or more IDL blocks into `self.constructs` and registers named top-level types (`Interface`, `Namespace`, `Dictionary`, `Enum`, `Typedef`, `Callback`) in `self.symbolTable`:

- **Single-pass dispatch**: Top-level definitions and interface/mixin/namespace/dictionary members parse any leading `[ExtendedAttributeList]` once, then dispatch in O(1) on the next keyword/token (falling back to `SyntaxErrorConstruct` only on malformed input). Extended attributes similarly dispatch on the token after the attribute identifier (`=`, `(`, or delimiter).
- **Error recovery & legacy support**:
  - Missing semicolons skip to `;` or `}` without consuming the enclosing block's closing `}`.
  - Unrecognized constructs/members emit `SyntaxErrorConstruct` and continue parsing subsequent definitions/members.
  - Variadic arguments followed by another argument emit an error once the enclosing argument list commits.
  - Legacy syntax (`in`/`out`, `inherits getter`, `getraises`/`setraises`/`raises(...)`, multiple inheritance `, B, C`, top-level `const`, `implements`, `legacyiterable`, `creator`/`legacycaller`) is accepted, reported as notes where appropriate, and preserved verbatim.
- **Query & normalization methods**:
  - `parse(text, ui=None) -> list[ast.Construct]` — Appends parsed constructs to `self.constructs`, updates `self.symbolTable`, and returns the newly parsed slice.
  - `find(name)` / `findAll(name)` — Searches constructs, members, and arguments (supports bare names, `Interface/member`, `Interface.member`, `Interface/method/arg`, stripping `(...)`).
  - `findMethods(methodText)` — Resolves method specifiers (such as `Foo/bar(a, b)`, `Foo/bar(long a, DOMString b)`, or `bar()`) with empty-parens fallback to all overloads and skipping non-container constructs like `IncludesStatement`. Used by `argumentdef` tables in [`datablocks.py`](../datablocks.py).
  - `normalizedMethodNames(methodText, interfaceName=None)` — Normalizes typed or untyped method signatures (and optional-arg subsets) for `<dfn method>` and `<dfn argument>` inference in [`dfns/main.py`](../dfns/main.py).

---

## Bikeshed Integration Pipeline

### 1. Markup Pass (`main.py:markupIDL`, `markers.py`, `merge.py`)

Called from `Spec.processDocument()` before local dfns are collected:

1. Finds all `<pre class="idl">`, `<xmp class="idl">` (without `bs-no-idl`), and `<script type="idl">` (rewritten to `<pre class="idl">`).
2. **Parse phase**: Parses every normative block once via `doc.widl.parse(text, ui=IDLUI.fromEl(el, buffered=True))` so every block's symbols are registered in `doc.widl.symbolTable` before dictionary validation runs (handling forward-referenced dictionaries across blocks).
3. **DOM build phase**: For each block, flushes buffered parse diagnostics in document order and runs `IDLBuilder` (or `DebugIDLBuilder` when `doc.debug` is true):
   - **`IDLTreeBuilder`** walks the block's AST constructs using a character offset `_cursor` into `stream.raw`. Untouched text (whitespace, comments, punctuation, plain keywords) is emitted as contiguous `raw[cursor:start]` slices, while marked-up spans emit `<a>` or `<idl>` elements directly into the DOM container (recording `<idl>` elements in `builder.idlElements`).
   - **`IDLBuilder`** applies Bikeshed's linking/definition rules: primitive/string/buffer/object types → `<a data-link-type="interface">`; built-in keywords (`any`, `sequence`, `record`, `Promise`, `FrozenArray`, `ObservableArray`, `iterable`, `maplike`, `setlike`) → WebIDL spec links; `stringifier` / unnamed `getter`/`setter`/`deleter` → special dfn/method links; `[Exposed]` values unlinked; `[PutForwards]` → attribute link on the attribute's type; `[LegacyWindowAlias]` → `<idl bs-idl-type="interface">`; `[LegacyFactoryFunction]` → constructor `<idl>`; `[Constructor]` → deprecation error; `partial` containers → links; defining names → `<idl>` with `bs-lt`, `bs-idl-type`, `bs-idl-for`, `bs-type`, `bs-readonly`, `bs-default`.
   - **`IDLTreeBuilder._checkDictionaryArguments()`** validates that required dictionary arguments without required members (including inherited members) are marked `optional` unless followed by a required argument.
   - If the `<pre class=idl>` originally had no child elements (the common case), `buildIntoConstructs()` populates `el` directly; otherwise `buildNodesFromConstructs()` builds a node list and `mergeMarkup()` merges it with the author's original child elements.
   - Appends `(el, idlElements)` to `doc.pendingIdlBlocks` for `processIDL()`.

### 2. Definition Resolution Pass (`main.py:processIDL` / `markupIDLBlock`)

Called from `Spec.processDocument()` after manual `<dfn>` elements have been indexed:

1. Walks every `<idl>` element in `doc.pendingIdlBlocks`:
   - Looks up local manual `<dfn>`s matching the element's `bs-idl-type`, `bs-lt` variants, and `bs-idl-for` values (unless forced via `bs-dfn-force`).
   - If no manual `<dfn>` exists (or forced), converts `<idl>` into `<dfn data-dfn-type=... data-lt=... data-dfn-for=...>`.
   - Otherwise merges auto-generated linking texts onto the manual `<dfn>` via `combineIdlLinkingTexts()` and converts `<idl>` into an `<a>` linking to it.
2. Sorts all new and updated IDL dfns, runs `dfns.classifyDfns()` and `h.fixupIDs()`, and registers them via `doc.refs.addLocalDfns()`.

### 3. Other Bikeshed Consumers

- [`Spec.py`](../Spec.py) — Lazily instantiates `doc.widl` via `idl.getParser()`, and invokes `idl.markupIDL(self)` and `idl.processIDL(self)`.
- [`datablocks.py`](../datablocks.py) (`formatArgumentdefTables`) — Resolves methods via `doc.widl.findMethods()` and renders parameter types via `idl.nodesFromType(arg.type)`.
- [`dfns/main.py`](../dfns/main.py) (`classifyDfns`) — Calls `doc.widl.normalizedMethodNames()` for `<dfn method>` and inferred `<dfn argument>` linking texts.
- [`lint/missingExposed.py`](../lint/missingExposed.py) — Inspects `doc.widl.constructs` for `[Exposed]` / `[NoInterfaceObject]` on interfaces and namespaces.

---

## Practical Notes

- **Lazy-import hygiene**: All submodules (`bikeshed.idl.tokenizer`, `ast`, `parser`, `markers`, `productions`, `main`) are listed in `banned-module-level-imports` in `pyproject.toml`. External callers should import `from bikeshed import idl` (or put type-only imports behind `if t.TYPE_CHECKING:`).
- **Adding new WebIDL types/keywords**: Update the classification sets in [`tokenizer.py`](tokenizer.py), type parsing in [`parser.py`](parser.py), markup specs in [`markers.py`](markers.py), and type rendering in [`productions.py`](productions.py) together.
- **Tests**: Unit tests live in [`tests/unit/test_idl_parser.py`](../../tests/unit/test_idl_parser.py) (tokenizer, parser, AST, queries, error recovery, dictionary validation, `IDLBuilder`, `DebugIDLBuilder`, `nodesFromType`), [`tests/unit/test_idl_cddl_highlight.py`](../../tests/unit/test_idl_cddl_highlight.py) (end-to-end Spec IDL processing), and [`tests/unit/test_spec_and_passes.py`](../../tests/unit/test_spec_and_passes.py) (`TestWebIdlMethods`).
