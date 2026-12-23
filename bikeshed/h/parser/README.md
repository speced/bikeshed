# Bikeshed HTML / Markdown / Shorthand Parser (`bikeshed/h/parser`)

This package implements Bikeshed's unified single-pass parser, turning raw spec source text (block-level Markdown, inline Markdown, HTML, Bikeshed autolinks/shorthands, and text macros) into `ParserNode`s and then directly into Bikeshed's Python `Element` DOM tree.

## Module Overview

- [`main.py`](main.py) — Top-level public entrypoints (`initialDocumentParse`, `nodesFromHtml`, `parseText`, `parseTitle`, `parseTitleNodes`, `strFromNodes`, `debugNodes`).
- [`blocks.py`](blocks.py) — Block-level Markdown parser (`parseBlockStream`, `parseBlocks`, `parseBlockBsMacro`, `parseParagraph`, heading builders).
- [`blockquotes.py`](blockquotes.py) — Markdown blockquote parsing (`parseBlockquote`, `bqLineAllowsLazyContinuation`, `matchFenceAt`).
- [`lists.py`](lists.py) — Markdown and mixed HTML/Markdown list parsing (`ListStop`, `shouldStopForList`, `blankEndsList`, `matchHtmlListParent`, `parseHtmlListItem`, `parseList`).
- [`indents.py`](indents.py) — Line/indentation scanning primitives (`skipHws`, `findLineEnd`, `scanLineIndent`, `consumeIndentAt`) and mixed-indentation linter (`IndentChecker`).
- [`metadata.py`](metadata.py) — Bounded front-of-document metadata block and fallback `<h1>` extraction (`ExtractedMetadata`, `extractMetadata`, `isMetadataBlock`, `parseMetadataBlockToEnd`).
- [`parser.py`](parser.py) — Top-level syntax dispatchers (`parseNode`, `parseAngleStart`, `parseLToEnd`, `parseBsMacro`), stream entrypoints (`parseInlineNodes`, `nodesFromStream`, `parseAnything`, `generateResults`, `generateExperimentalNodes`), and `closeOpenElements`.
- [`inline.py`](inline.py) — Core inline scanning loop (`parseInlineNodes`, `_parseRawHtmlNodes`), scan-mode regex tables (`_INLINE_MODE_TABLE`, `_resolveInlineScanMode`), and fast-path HTML/autolink emission.
- [`html.py`](html.py) — HTML lexical and tag-level parsing: tags, attributes, character references, comments, doctypes, lookahead helpers (`peekHtmlTagAt`, `trySkipCommentOrDoctypeAt`), and raw-text element bodies (`<script>`, `<style>`, `<xmp>`, `<title>`, datablock `<pre>`).
- [`shortcuts.py`](shortcuts.py) — Bikeshed attribute-shortcut canonicalization (`ATTR_SHORTCUTS`, `canonicalizeShortcuts`) and datablock class helpers (`isDatablock`, `isDatablockClass`).
- [`autolinks.py`](autolinks.py) — Non-CSS Bikeshed autolinks and shorthands (`[=dfn=]`, `[$abstract$]`, `[:Header:]`, `{{idl}}`, `{^cddl^}`, `<{element}>`, `|var|`, `[[biblio]]` / `[[#section]]`, `<#123>` / `<org/repo#123>`), plus shared target parsing and `parseLinkText`.
- [`css.py`](css.py) — CSS autolink shorthands (`<<production>>`, `''maybe''` declarations/values, `'propdesc'`) and `.prod` production grammar symbol links (`parseCSSProductionGrammar()`, `parseCSSProductionGrammarInText()`).
- [`markdown.py`](markdown.py) — Inline Markdown constructs and fenced code blocks (CommonMark `*`/`**` emphasis via `parseEmphasisRun()` and `resolveEmphasis()`, backtick code spans, fenced code blocks, `[text](dest "title")` links, CommonMark URI/email autolinks via `parseMarkdownAutolink()`, backslash escapes).
- [`macros.py`](macros.py) — `[MACRO]` / `[MACRO?]` and `<bs-macro>` balanced body scanning (`parseBsMacroToEnd`), lookup, and expansion in node, block, attribute-list, and plain-text contexts.
- [`nodes.py`](nodes.py) — `ParserNode` AST types (`RawText`, `EmphDelim`, `SafeText`, `StartTag`, `EndTag`, `SelfClosedTag`, `Comment`, `Doctype`, `RawElement`, `SafeElement`), `PreparsedNodes` / `cloneParserNodes()` for pre-parsed metadata macros, pre-built `Element` helpers (`buildElementFromRawAttrs`, `makeStartTag`), and HTML/attribute escaping.
- [`tagstack.py`](tagstack.py) — Stateful open-element stack (`TagStack`, `TagStackEntry`, `TagStackShorthandEntry`, `TagStackSyntheticEntry`, `ParentContext`, `BlockParent`), HTML auto-closing rules, opacity/prod counters, and direct-parent / ancestor context validation.
- [`stream.py`](stream.py) — `ParseConfig` and `Stream` (character buffer, O(1) sequential / O(log N) bisect line/column mapping, `subStream`, and open-element delegation).
- [`treebuilder.py`](treebuilder.py) — Direct Python DOM `TreeBuilder` (`buildDocument`, `buildFragment`, `consumeNodes`).
- [`preds.py`](preds.py) — Character classification predicates, SVG/MathML tag table, and HTML named character reference table.
- [`result.py`](result.py) — Lightweight `(value, next_index, is_error)` result tuple helpers (`Ok`, `Err`, `isOk`, `isErr`).

### Module Dependency Order

The parser modules form an acyclic dependency graph (recursive inline sub-parsers accept `generateResults` / `generateExperimentalNodes` / `nodesFromStream` callbacks rather than importing `parser.py`):

```text
result, preds
  └─> nodes (TYPE_CHECKING -> stream)
        ├─> treebuilder
        └─> tagstack (TYPE_CHECKING -> stream)
              └─> stream
                    ├─> shortcuts
                    ├─> indents
                    │     └─> macros (also imports indents)
                    └─> html (also imports shortcuts, indents, macros)
                          ├─> markdown (also imports shortcuts)
                          │     └─> metadata (also imports html, shortcuts)
                          └─> autolinks
                                └─> css
                                      └─> inline (also imports markdown, autolinks)
                                            └─> parser (also imports html, shortcuts, macros, markdown, metadata, autolinks, css)
                                                  └─> lists (also imports indents, html)
                                                        └─> blockquotes (also imports indents, html, markdown)
                                                              └─> blocks (also imports indents, html, macros, markdown, lists, css, shortcuts)
                                                                    └─> main (also imports indents, parser)
```

---

## Parsing Flow

### 1. Entry & Setup (`Spec.py`, `main.py`, `stream.py`)

1. `Spec.assembleDocument()` extracts metadata first (`initMetadata()` → `extractMetadata()`), creates an optional `IndentChecker`, and invokes **`initialDocumentParse()`** with the extracted `metadataSpans`.
2. **`ParseConfig.fromSpec()`** builds the configuration snapshot (enabled shorthand/Markdown flags, macros, indent width, block/opaque element sets).
3. **`Stream(...)`** wraps the input text, pre-indexes newline offsets (`_lineBreaks` with an O(1) sequential cache falling back to O(log N) `bisect_left` for `line()`/`col()`/`loc()`), and initializes a **`TagStack`** (`s.openEls`) for tracking open elements and opacity.
4. Fragment callers (`h.parseRawHTML()`, `h.parseBikeshedHTML()`, `includes.py`, `boilerplate/`, `datablocks/defs.py`, metadata helpers) enter through **`nodesFromHtml()`**, **`parseText()`**, or **`parseTitle()`** instead, optionally enabling `blockMarkdown=True` or `rawHtml=True`.

### 2. Block-Level Pass (`blocks.py`, `lists.py`, `blockquotes.py`, `indents.py`)

When `config.markdownBlock` is enabled, `initialDocumentParse()` runs **`parseBlockStream()` → `parseBlocks()`** (when disabled, it skips directly to inline **`nodesFromStream()`**).

`parseBlocks()` scans the stream line by line inline using `scanLineIndent()` (handling metadata spans, blanks, standalone comments/doctypes, list exits, and indentation frames via `minIndent`, `ListStop`, and `IndentChecker.checkLine()`), dispatching raw openers or falling through to `_parseInlineBlockLine()`:

1. **Opaque element passthrough**: If `s.inOpaqueElement()` is true (e.g. inside an unclosed `<pre>`, `<xmp>`, or `bs-opaque` element), block Markdown is skipped and the line goes straight to **`parseInlineNodes(..., stopAtNewline=True)`**.
2. **Blank lines & standalone comments/doctypes**: Blank lines either terminate an active list (`blankEndsList()`) or set `canStartParagraph = True`. Standalone `<!-- ... -->` and `<!doctype ...>` lines are skipped (`trySkipCommentOrDoctypeAt()`).
3. **Raw Markdown block openers** (`matchRawBlockStart()`):
   - `#` ATX heading → `parseInlineNodes()` for heading content → **`buildSingleLineHeading()`**.
   - `***` / `---` horizontal rule → `SelfClosedTag.fromElement(Element.newEmpty("hr"))`.
   - `*` / `1.` / `:` / `::` list item → **`parseList()`**, which inspects `s.openEls` (`matchHtmlListParent()`) to merge directly into an enclosing matching HTML `<ul>`/`<ol>`/`<dl>` (or `<dl> > <div>`) when present, otherwise opens a synthetic container pushed onto `s.openEls` as a `TagStackSyntheticEntry`, emits `<li>`/`<dt>`/`<dd>` (also supporting interleaved HTML list items via `parseHtmlListItem()`), and recurses into **`parseBlocks()`** with `minIndent = baseIndent + 1`, `minTagDepth = len(s.openEls.tags)`, `firstLineTrimmed=True`, and a chained `ListStop`.
   - `>` blockquote → **`parseBlockquote()`**, which collects consecutive `>` lines (plus CommonMark §5.1 lazy continuations via `bqLineAllowsLazyContinuation()` / `matchFenceAt()`), strips prefixes while recording per-line `colOffsets`, and recurses into **`parseBlocks()`** on a child `Stream` sharing `s.openEls`.
   - ```` ``` ```` / `~~~` fenced code block → **`markdown.parseFencedCodeBlock()`** (tagging datablock classes via `shortcuts.isDatablock()` and expanding `prod` grammar blocks via `css.parseCSSProductionGrammarInText()`).
4. **Block-level `<bs-macro>`** (`parseBlockBsMacro()`): Expands `<bs-macro name="...">fallback</bs-macro>` (always requiring a closing tag) in block Markdown mode via `parseBlocks()` sharing `s.openEls` (supporting HTML/Markdown list merging and direct-child checks, with optional fallback content parsed only when the macro is absent/empty).
5. **Everything else (HTML, paragraphs, Setext headings)**:
   - Parses one logical line via **`parseInlineNodes(..., stopAtNewline=True)`**.
   - Empty results (stripped `<pre class=metadata>` blocks or empty optional macros) behave like blank lines; block-level HTML tags (`not isInlineStart()`) are emitted directly.
   - Inline text checks **`peekSetextUnderline()`** (`===` / `---` → **`buildMultiLineHeading()`**); otherwise, if `canStartParagraph` is true, enters **`parseParagraph()`**.
   - **`parseParagraph()`** handles admonition prefixes (`Note:`, `Issue:`, `Assert:`, `Advisement:`) and consumes continuation lines via **`parseInlineNodes(..., stopAtNewline=True)`** until a blank line, list exit, raw block opener, or block HTML line (handing any already-parsed non-paragraph line back as a `PendingLine` so `parseBlocks()` does not re-parse it).

### 3. Inline Parsing Loop (`inline.py`, `tagstack.py`)

Both `parseBlocks()` (with `stopAtNewline=True`) and `nodesFromStream()` (whole stream) call **`parseInlineNodes()`** (which delegates immediately to **`_parseRawHtmlNodes()`** when `config.rawHtml` is true).

`parseInlineNodes()` jumps between `ACTUAL_NODE_START_CHARS` (`& < \` ' [ { | \ -`) using mode-specific scan regexes (`_INLINE_MODE_SEARCH_TABLE`, with single-charset line-stop regexes) and inline fast paths for bare `<tag>`/`</tag>`, `|var|`, and 3/5-node balanced autolinks:

- Contiguous plain text is accumulated via `textStart`, dedented after newlines when `minIndent > 0` (`_stripIndentAfterNewlines()`), curlified (`RawText.curlifyApostrophes()`), and merged into adjacent `RawText` nodes whenever their emitted newlines match their source line span.
- At each candidate start character, it invokes **`parseNode()`**:
  - `openEls.update()` / `updateStartTag()` / `updateEndTag()` / `s.observeNodes()` update `s.openEls` (`TagStack` in `tagstack.py`) for every emitted node, maintaining O(1) counters (`_opaqueCount`, `_prodCount`, `_containerCount`, `_pCount`, `_tagCounts`) through `pushEntry()`/`popEntry()`, checking required ancestor/direct-parent contexts (`verifyTagContext()`/`checkDirectParent()`), and applying HTML auto-closing rules (`autoCloseStart()`/`autoCloseEnd()`).
  - Macro expansions (identified because their nodes belong to a child `Stream`) are forwarded to `onMacroNodes` (`IndentChecker.checkMacroNodes()`).

### 4. Syntax Dispatch from `parseNode()`

`parseNode()` dispatches based on the leading 1–3 characters, `ParseConfig` flags, and `inOpaque` / `inA` / `inDfn` state:

- **`--` at EOL**: Em-dash (`—`), prefixed with a space unless at start-of-stream or preceded by whitespace (leaving the newline intact).
- **`&`**: **`html.parseCharRef()`** — HTML named/numeric character references and `&bs...;` Bikeshed escapes.
- **`<`**: **`parseAngleStart()`**:
  - `<!` → `html.parseDoctype()` / `html.parseComment()`.
  - `</` → `html.parseEndTag()`.
  - `<tag...` → **`html.parseStartTag()`** (`parseTagName()` → `parseAttributeList()` → `shortcuts.canonicalizeShortcuts()`; also delegates `<org/` to `autolinks.parseRepositoryLink()` and, on the non-tag-delimiter error path when `markdownInline` is enabled outside opaque/`rawHtml` contexts, letter-starting `<scheme:...>` / `<user@domain>` to `markdown.parseMarkdownAutolink()`).
    - Special elements consume their bodies immediately: `<l>` → **`parseLToEnd()`** (dispatches any autolink + `</l>`), `<bs-macro>` → **`parseBsMacro()`** (reads balanced body via `macros.parseBsMacroToEnd()`, resolves macro or fallback via `macros.resolveBsMacro()`, and parses via `s.blockParser` when `markdownBlock` is enabled), `<title>` → `html.parseTitleToEnd()`, `<pre/xmp class=metadata>` → `metadata.parseMetadataBlockToEnd()` (stripped from output), datablock `<pre>` → `html.parseDatablockPreToEnd()`, and `<script>`/`<style>`/`<xmp>` → `html.parseRawElementToEnd()` (with optional `bs-macros` expansion via `macros.replaceMacrosInText()`).
  - Fallback `<#123>` → `autolinks.parseRepositoryLink()`; non-letter-starting email autolinks (including `<!` other than `<!--`, `<?`, `</`, digits, and punctuation) → `markdown.parseMarkdownAutolink()`; `<<` and `<{` fall through to CSS/markup shorthands below; any other unrecognized `<` is emitted as escaped `SafeText`.
- **`` ` ``**: **`markdown.parseCodeSpan()`**.
- **`''` / `'` / `<<` / `.prod` grammar symbols**: **`css.parseCSSMaybe()`** (`parseMaybeDecl()` / `parseMaybeValue()`), **`css.parseCSSPropdesc()`**, **`css.parseCSSProduction()`**, and (when `css` is enabled inside `.prod` elements, ```` ```prod ````, or `propdef`/`descdef` `Value` cells via `ParseConfig.inProd`) **`css.parseCSSProductionGrammar()`** / **`css.parseCSSProductionGrammarInText()`**.
- **`[=` / `[$` / `[:` / `{{` / `{^` / `<{` / `|` / `[[`**: **`autolinks.parseAutolink*()`** and **`parseShorthandVariable()`** — target data is parsed with `_parseLinkTarget()`, and optional `|custom text` is parsed with `parseLinkText()`.
- **`[text](url)` / `*` / `\`**: **`markdown.parseMarkdownLink()`**, **`markdown.parseEmphasisRun()`** (emits `EmphDelim` runs resolved per HTML element scope by **`markdown.resolveEmphasis()`** at the end of `parseBlockStream()` / `parseInlineNodes()`), and **`markdown.isMarkdownEscape()`**.
- **`[MACRO]`**: **`macros.parseMacroToNodes()`** — clones pre-parsed `ParseConfig.nodeMacros` directly as `PreparsedNodes` (applying only top-level `TagStack.applyPreparsedFragment()` without re-parsing), or resolves text macros into a child `Stream` and recurses via `nodesFromStream()` (similarly, `html.parseAttributeList()` calls `macros.parseMacroToAttrs()`, and `html.parseTitleToEnd()` calls `macros.parseMacroToText()`).

#### Recursive Inline Sub-Parsing

Four constructs can contain arbitrary nested inline markup:

- `autolinks.parseLinkText()` (explicit `|linktext` in autolinks and `''prop: val''` declarations) iterates **`generateResults()`** → **`parseAnything()`** → **`parseNode()`**, scoped on `TagStack` via `observeShorthandOpen()` / `observeShorthandClose()`.
- `css.parseMaybeValue()` and `markdown.parseMarkdownLink()` perform speculative lookahead via **`generateExperimentalNodes()`** (`generateResults(..., experimental=True)`), committing parsed nodes to `TagStack` only once the closing delimiter (`''` or `](`) is found.
- `macros.parseMacroToNodes()` recurses via **`nodesFromStream()`** on a `subStream` (depth-limited to 10 to guard against recursive macros).

### 5. Closing Open Elements & Tree Building (`parser.py`, `treebuilder.py`)

1. At the end of `initialDocumentParse()`, **`closeOpenElements()`** pops any tags still on `s.openEls` (silently closing a trailing `<p>`, logging errors for anything else) and appends synthetic `EndTag` nodes.
2. Back in `Spec.assembleDocument()`, `boilerplate.addHeaderFooter()` prepends and appends parsed header/footer `ParserNode`s to `self.nodes`.
3. **`buildDocument(self.nodes)`** (or **`buildFragment()`** for subtrees) creates a **`TreeBuilder`**, runs **`consumeNodes()`** to adopt pre-built `Element` nodes from `StartTag._el`/`SelfClosedTag._el` (cloning only on reuse, lazily stamping `lineNumber`/`parseContext` via `Stream.loc()`, and handling HTML `<head>`/`<body>` placement and auto-closing) while registering elements in pre-order into the document's live `DocumentIndex`, and **`TreeBuilder.finish()`** merges deferred `<html>`/`<head>`/`<body>` attributes and returns `BuiltDocument(document, head, body)` (after which `self.nodes.clear()` releases the parsed nodes).
