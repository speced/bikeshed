"""Bikeshed datablock dispatch, in-place `<pre>`/opaque dedenting, def-table parsing, and InfoTree blocks."""

from __future__ import annotations

from .. import h, t
from .. import messages as m
from .dedent import dedentElement, removeIndent, transformOpaque, transformPre
from .defs import (
    DefBlockEntry,
    canonicalizeAttrs,
    fixManualDefTables,
    formatArgumentdefTables,
    formatElementdefTables,
    parseDefBlock,
    transformArgumentdef,
    transformDescdef,
    transformElementdef,
    transformPropdef,
    transformSimpleDef,
    wrapCommaList,
)
from .domtree import replaceDomTreesInText, transformDomTree
from .info import (
    parseInfoTree,
    processAnchors,
    processIgnoredSpecs,
    processInfo,
    processLinkDefaults,
    removeCommentLines,
    transformAnchors,
    transformBiblio,
    transformHighlightGrammar,
    transformIgnoredSpecs,
    transformInclude,
    transformIncludeCode,
    transformIncludeRaw,
    transformInfo,
    transformLinkDefaults,
    transformRailroad,
)

if t.TYPE_CHECKING:
    from .info import InfoTreeT

    class TransformFuncT(t.Protocol):
        def __call__(
            self,
            data: str,
            el: t.ElementT,
            doc: t.SpecT,
        ) -> t.ElementT | None: ...


__all__ = [
    "DefBlockEntry",
    "InfoTreeT",
    "canonicalizeAttrs",
    "dedentElement",
    "fixManualDefTables",
    "formatArgumentdefTables",
    "formatElementdefTables",
    "parseDefBlock",
    "parseInfoTree",
    "processAnchors",
    "processIgnoredSpecs",
    "processInfo",
    "processLinkDefaults",
    "removeCommentLines",
    "removeIndent",
    "replaceDomTreesInText",
    "transformAnchors",
    "transformArgumentdef",
    "transformBiblio",
    "transformDataBlocks",
    "transformDescdef",
    "transformDomTree",
    "transformElementdef",
    "transformHighlightGrammar",
    "transformIgnoredSpecs",
    "transformInclude",
    "transformIncludeCode",
    "transformIncludeRaw",
    "transformInfo",
    "transformLinkDefaults",
    "transformOpaque",
    "transformPre",
    "transformPropdef",
    "transformRailroad",
    "transformSimpleDef",
    "wrapCommaList",
]

_BLOCK_TYPES: dict[str, TransformFuncT] = {
    "simpledef": transformSimpleDef,
    "propdef": transformPropdef,
    "descdef": transformDescdef,
    "elementdef": transformElementdef,
    "argumentdef": transformArgumentdef,
    "railroad": transformRailroad,
    "dom-tree": transformDomTree,
    "biblio": transformBiblio,
    "anchors": transformAnchors,
    "link-defaults": transformLinkDefaults,
    "ignored-specs": transformIgnoredSpecs,
    "info": transformInfo,
    "highlight-grammar": transformHighlightGrammar,
    "include": transformInclude,
    "include-code": transformIncludeCode,
    "include-raw": transformIncludeRaw,
}


def _applyDataBlock(
    doc: t.SpecT,
    el: t.ElementT,
    blockType: str,
    customOpaqueElements: frozenset[str],
    atomicTags: frozenset[str],
) -> None:
    el.removeAttr("bs-datablock-type")
    transform = _BLOCK_TYPES.get(blockType)
    if transform is None:
        m.die(f"Unknown datablock type '{blockType}'.", el=el)
        return
    blockData = el.children[0] if el.children and isinstance(el.children[0], str) else ""
    newEl = transform(blockData, el, doc)
    if newEl is not None:
        el.replaceWith(newEl)
        _transformDataBlocksInSubtree(doc, newEl, customOpaqueElements, atomicTags)
    else:
        el.remove()


def _isDedentableOpaque(el: t.ElementT, customOpaqueElements: frozenset[str]) -> bool:
    if el.tag in customOpaqueElements:
        return True
    # Dedent block-level/custom `bs-opaque` elements (like `<div bs-opaque>`),
    # skipping default opaque tags (`<pre>` uses `transformPre`; `<script>`/`<style>` stay raw)
    # and inline `bs-opaque` elements (such as backtick `<code>`, `<<prod>>` `<a>`, or `<span bs-opaque>`).
    return (
        el.tag not in h.DEFAULT_OPAQUE_ELEMENTS
        and el.tag not in h.INLINE_ELEMENTS
        and el.rareBs is not None
        and "bs-opaque" in el.rareBs
    )


def transformDataBlocks(doc: t.SpecT, tree: t.SpecT | t.ElementT) -> None:
    """Transform all datablocks and dedent `<pre>` and block-level opaque elements within `tree`."""
    root = tree if h.isElement(tree) else tree.document
    customOpaqueElements = frozenset(doc.md.opaqueElements) - h.DEFAULT_OPAQUE_ELEMENTS
    atomicTags = h.DEFAULT_OPAQUE_ELEMENTS | customOpaqueElements

    if root.index is not None and root is root.index.root:
        candidates = set(
            h.findUnion(
                root,
                tags=("pre", *customOpaqueElements),
                bsAttrs=("bs-datablock-type",),
                ordered=False,
            ),
        )
        candidates.update(
            el
            for el in h.findByBs(root, "bs-opaque", ordered=False)
            if el.tag not in h.DEFAULT_OPAQUE_ELEMENTS and el.tag not in h.INLINE_ELEMENTS
        )
        for el in h.sortInDocumentOrder(candidates):
            if el.index is None or el is root:
                continue
            blockType = el.get("bs-datablock-type")
            if blockType is not None:
                _applyDataBlock(doc, el, blockType, customOpaqueElements, atomicTags)
            elif el.tag == "pre":
                transformPre(el, atomicTags)
            elif _isDedentableOpaque(el, customOpaqueElements):
                transformOpaque(el, atomicTags)
        return

    _transformDataBlocksInSubtree(doc, root, customOpaqueElements, atomicTags)


def _transformDataBlocksInSubtree(
    doc: t.SpecT,
    parent: t.ElementT,
    customOpaqueElements: frozenset[str],
    atomicTags: frozenset[str],
) -> None:
    for el in parent.elementChildren():
        blockType = el.get("bs-datablock-type")
        if blockType is not None:
            _applyDataBlock(doc, el, blockType, customOpaqueElements, atomicTags)
        else:
            if el.tag == "pre":
                transformPre(el, atomicTags)
            elif _isDedentableOpaque(el, customOpaqueElements):
                transformOpaque(el, atomicTags)
            _transformDataBlocksInSubtree(doc, el, customOpaqueElements, atomicTags)
