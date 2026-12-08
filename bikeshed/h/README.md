# Bikeshed DOM & HTML Subsystem (`bikeshed/h`)

This package implements Bikeshed's bespoke Python HTML DOM, live document index, DOM helpers, HTML serializer, and parser (`bikeshed/h/parser/`).

## Module Overview

- [`tree.py`](tree.py) — Core `__slots__`-based `Element` node (including tree mutation, attribute/class, traversal, and text methods) and `PROMOTED_BS_ATTRS`.
- [`index.py`](index.py) — Live inverted `DocumentIndex` (`INDEXED_ATTRS`, `INDEXED_BS_ATTRS`, `_orderKey`).
- [`dom.py`](dom.py) — Standalone document/spec-scoped query and helper functions (`findByTag`, `findByClass`, `findByAttr`, `findByBs`, `findHeadings`, `findDfns`, `dedupIDs`, `isNormative`, `E.*`, `outerHTML`/`innerHTML`, and string/escaping utilities).
- [`selectors.py`](selectors.py) — Pure-Python CSS selector compiler, matcher, and index-backed evaluator (`findAll`, `find`, `escapeCSSIdent`) for `bs-extensions.include` and uncommon queries.
- [`serializer.py`](serializer.py) — Pretty-printing HTML5 `Serializer` that streams directly from `Element.children`, `attrs`, and `classes`.
- [`elements.py`](elements.py) — HTML/Bikeshed element classification sets (`VOID_ELEMENTS`, `RAW_ELEMENTS`, `INLINE_ELEMENTS`, `HEAD_ELEMENTS`, auto-closing rules, etc.). (SVG camelCase tag/attribute fixups live in [`serializer.py`](serializer.py).)
- [`merge.py`](merge.py) — Unused WIP markup-merging prototype (active IDL markup merging lives in `bikeshed/idl/merge.py`).
- [`parser/`](parser/README.md) — Unified Markdown/HTML/shorthand parser and direct `TreeBuilder` (`buildDocument`, `buildFragment`).
- [`__init__.py`](__init__.py) — Public re-exports exposed as `from bikeshed import h`.

## `Element` Data Model

`Element` uses a real DOM child list rather than lxml's `.text`/`.tail` model, and partitions attributes by role so hot paths avoid parsing strings or filtering internal Bikeshed metadata:

- **`children: list[Element | str]`** — Mixed child elements and text strings in DOM order.
  - **Normalization invariant**: `children` never contains empty strings (`""`) and never contains two adjacent `str` nodes.
- **Doubly-linked element siblings & order keys**:
  - `_firstChildEl`, `_lastChildEl`, `_prevEl`, `_nextEl` provide O(1) element-only sibling traversal and detachment.
  - `_sibOrder: float` is strictly increasing across direct `Element` children of a parent (using midpoint floats on mid-list insertions, renumbering only that parent's direct children if precision runs out). Document-order sorting computes an O(depth) `_orderKey(el)` path from root instead of walking the full tree.
- **Partitioned attributes**:
  - `attrs: dict[str, str] | None` — Real HTML attributes only (never `class`, never `bs-*`). Emitted verbatim by `Serializer` and `outerHTML`.
  - `classes: set[str] | None` — Parsed CSS class tokens (`None` means no `class` attribute; `set()` means `class=""`).
  - **Promoted `bs-*` slots** (`PROMOTED_BS_ATTRS`) — High-frequency internal metadata stored directly as typed slots:
    - Strings (`str | None`): `lineNumber` (`bs-line-number`), `parseContext` (`bs-parse-context`), `bsLt` (`bs-lt`), `bsAutolinkSyntax` (`bs-autolink-syntax`), `bsLinkFor` (`bs-link-for`).
    - Booleans (`bool`): `bsSilentlyDedup` (`bs-silently-dedup`), `bsNohighlight` (`bs-nohighlight`), `bsDeco` (`bs-deco`), `bsIgnore` (`bs-ignore`).
  - `rareBs: dict[str, str] | None` — All remaining low-frequency `bs-*` attributes (`None` on ~94% of elements).
- **`_normative: bool | None`** — Inline per-element cache for `h.isNormative(doc, el)` on indexed (attached) elements, invalidated automatically on class changes and subtree attach/detach.
- **`parent: Element | None`** and **`index: DocumentIndex | None`** — Back-pointers to the enclosing element and live document index (`None` for detached elements/fragments).

## `DocumentIndex`

Documents built with `h.buildDocument()` carry a live `DocumentIndex` on `doc.document.index` (and every attached element's `.index`). Detached elements and fragments (`h.E.*`, `el.copy()`, `h.buildFragment()`) have `index = None` until attached to an indexed document, at which point `attachSubtree()` indexes the entire subtree in one pass.

Indexed buckets (all insertion-ordered `dict[Element, None]` for O(1) insert/delete/membership):

- `byTag` — All element tags.
- `byClass` — All CSS classes, plus `langClassEls` for classes containing `lang-` or `language-` (matching `[class*=lang-], [class*=language-]`).
- `byId` — All `id` values, plus `dupeIds: set[str]` so `h.dedupIDs(doc)` runs in O(duplicates) instead of scanning the document.
- `byAttr` — Watched HTML attributes listed in `INDEXED_ATTRS` in [`index.py`](index.py).
- `byBs` — Watched `bs-*` attributes listed in `INDEXED_BS_ATTRS` in [`index.py`](index.py) (all live in `rareBs`).

During `buildDocument()`, `registerDuringBuild()` inserts elements in strict pre-order so all buckets start clean and already in document order. Later insertions mark only the affected bucket keys dirty; ordered queries lazily Timsort only the requested dirty bucket via `_orderKey`.

## Maintaining Invariants When Mutating the DOM

**All invariants are maintained automatically if you use `Element`'s mutator methods (and standalone `h.*` helpers for doc-scoped operations):**

- **Tree mutations**: `el.appendChild`, `el.appendElement`, `el.appendText`, `el.prependChild`, `el.insertBefore`, `el.insertAfter`, `el.insertAfterText`, `el.remove`, `el.removeTrailingWhitespaceSibling`, `el.replaceWith`, `el.replaceWithContents`, `el.clearContents`, `el.clearChildren`, `el.appendContents`, `el.replaceContents`, `el.setFreshChildren`, `el.wrapContents`, `el.copy`, `el.clone`, `el.fixSurroundingTypography`, `el.dispose`, `Element.newEmpty`, and `h.parseInto`.
- **Attribute, class, and tag mutations**: `el.set(k, v)`, `el.removeAttr(*names)`, `el.renameAttr(old, new)`, `el.transferAttributes(target, ...)`, `el.addClass(cls)`, `el.removeClass(cls)`, and `el.tag = newTag`.
- **Traversal & inspection**: `el.childNodes`, `el.childElements`, `el.elementChildren`, `el.firstChildElement`, `el.nextSiblingElement`, `el.iterElements`, `el.iterAncestors`, `el.iterSiblings`, `el.nodeIter`, `el.hasChildElements`, `el.isEmpty`, `el.hasOnlyChild`, `el.isOnlyChild`, `el.closestAncestor`, `el.closestAncestorTag`, `el.filterAncestors`, `el.hasAncestor`, `el.hasAncestorTag`, `el.hasAncestorClass`, `el.treeAttr`, `el.closestAttr`, `el.textContent`, `el.hasAttr`, `el.hasAnyAttr`, `el.hasAttrs`, `el.hasClass`.
- **Direct reads** of any `Element` field (`children`, `attrs`, `classes`, `rareBs`, `parent`, `tag`, promoted slots) are always safe.
- **Direct writes to the 9 promoted `bs-*` slots** (`el.bsLt = ...`, `el.bsSilentlyDedup = True`, etc.) are safe because none of them are indexed in `DocumentIndex`.

### Do Not Mutate Directly

| Field | Invariants broken by direct mutation | Use instead |
| --- | --- | --- |
| `el.children` | Leaves `parent`, sibling links (`_firstChildEl`/`_lastChildEl`/`_prevEl`/`_nextEl`), `_sibOrder`, `DocumentIndex`, and text normalization (no `""`, no adjacent `str`) out of sync. *(Replacing an existing `str` in place with a non-empty `str` is safe.)* | `el.appendChild`, `el.insertBefore`, `el.remove`, `el.appendText`, etc. |
| `el.attrs` | Bypasses `DocumentIndex.byId` / `dupeIds` and `byAttr`. Never put `class` or `bs-*` into `el.attrs`—they would be serialized as raw HTML attributes. | `el.set(k, v)`, `el.removeAttr(*names)` |
| `el.classes` | Bypasses `DocumentIndex.byClass` + `langClassEls`, and leaves `el._normative` caches stale across the subtree. | `el.addClass(cls)`, `el.removeClass(cls)`, `el.set("class", ...)`, `el.removeAttr("class")` |
| `el.rareBs` | Bypasses `DocumentIndex.byBs`, and risks shadowing a promoted `bs-*` slot. | `el.set(k, v)`, `el.removeAttr(*names)` |
| `el._tag` | Bypasses `DocumentIndex.byTag`. | `el.tag = newTag` |

## Practical Notes

- **Adding new indexed queries**: `h.findByAttr()` and `h.findByBs()` work for any attribute name, but silently fall back to a full tree walk unless the attribute is listed in `INDEXED_ATTRS` or `INDEXED_BS_ATTRS` in [`index.py`](index.py). Add new hot document-wide attributes there to get O(matches) lookups.
- **Use `ordered=False` when order doesn't matter or when filtering first**: `findByTag`, `findByClass`, `findByAttr`, and `findByBs` return fresh lists (safe to mutate the DOM while iterating) and default to `ordered=True`. If you don't need document order—or if you're filtering a large bucket like `data-link-type` down to a small subset—pass `ordered=False` and call `idx.sortInDocumentOrder(matches)` afterward if needed.
- **`el.insertAfter(*els)` vs `el.insertAfterText(*els)`**: `insertAfter` inserts immediately after `el` in `parent.children` (standard DOM semantics); `insertAfterText` skips past an immediately following `str` sibling first (useful when appending prose after an inline element plus trailing text).
- **Internal `bs-*` attributes are omitted from HTML serialization**: Both `Serializer` and `h.outerHTML`/`h.innerHTML` emit only real HTML attributes (`attrs` + `class`, sorted alphabetically). `h.outerHTML(el)` still displays `el.bsAutolinkSyntax` when present (unless `literal=True`), and `h.printNodeTree()` passes `includeBs=True` to `h.serializeTag()` for debugging.
- **Memory & lifecycle**: `Element` uses strong parent/sibling/index references for speed (avoiding `weakref` allocation and dereference overhead). Prefer `with Spec(...) as doc:` (or calling `doc.close()` / `Element.dispose()` / `DocumentIndex.dispose()`, as in `Spec.watch()`) when done with a document so CPython reclaims the DOM immediately via refcounting instead of incurring cyclic GC pauses (including at process exit).
