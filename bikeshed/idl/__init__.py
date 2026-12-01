from __future__ import annotations

from .. import h, t

if t.TYPE_CHECKING:
    from .main import (
        combineIdlLinkingTexts,
        getParser,
        markupIDLBlock,
        normalizeIdlWhitespace,
    )
    from .markers import IDLUI, DebugIDLBuilder, IDLBuilder, IDLSilent, IDLTreeBuilder
    from .merge import mergeMarkup
    from .parser import IDLParser
    from .productions import nodesFromType

_EXPORTS: dict[str, str] = {
    "IDLParser": "parser",
    "combineIdlLinkingTexts": "main",
    "getParser": "main",
    "markupIDLBlock": "main",
    "normalizeIdlWhitespace": "main",
    "IDLUI": "markers",
    "DebugIDLBuilder": "markers",
    "IDLBuilder": "markers",
    "IDLSilent": "markers",
    "IDLTreeBuilder": "markers",
    "mergeMarkup": "merge",
    "nodesFromType": "productions",
}


def markupIDL(doc: t.SpecT) -> None:
    doc.pendingIdlBlocks.clear()
    doc.pendingParsedIdlBlocks.clear()
    doc.normativeIdlBlocks.clear()
    doc.preResolvedRefs.clear()
    if not h.findByClass(doc, "idl", ordered=False) and not any(
        el.get("type") == "idl" for el in h.findByTag(doc, "script", ordered=False)
    ):
        return
    from .main import markupIDL as _markupIDL

    _markupIDL(doc)


def processIDL(doc: t.SpecT) -> None:
    if not doc.pendingIdlBlocks and not doc.pendingParsedIdlBlocks:
        return
    from .main import processIDL as _processIDL

    _processIDL(doc)


def __getattr__(name: str) -> t.Any:
    submodName = _EXPORTS.get(name)
    if submodName is not None:
        import importlib  # noqa: PLC0415

        submod = importlib.import_module(f".{submodName}", __name__)
        val = getattr(submod, name)
        globals()[name] = val
        return val
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
