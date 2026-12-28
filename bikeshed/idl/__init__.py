from __future__ import annotations

from .. import h, t

if t.TYPE_CHECKING:
    from .builders import IDLBuilder
    from .builtins import normalizeIdlWhitespace, staticIdlDfnIds
    from .main import (
        getParser,
        markupIDLBlock,
        resolveArgumentMethod,
    )
    from .merge import mergeMarkup
    from .productions import nodesFromType
    from .queries import IDLParser
    from .validation import IDLUI, IDLSilent

_EXPORTS: dict[str, str] = {
    "IDLParser": "queries",
    "getParser": "main",
    "markupIDLBlock": "main",
    "resolveArgumentMethod": "main",
    "normalizeIdlWhitespace": "builtins",
    "staticIdlDfnIds": "builtins",
    "IDLUI": "validation",
    "IDLSilent": "validation",
    "IDLBuilder": "builders",
    "mergeMarkup": "merge",
    "nodesFromType": "productions",
}


def markupIDL(doc: t.SpecT) -> None:
    doc.idlCddl.clearIdl()
    if not h.findByClass(doc, "idl", ordered=False) and not any(
        el.get("type") == "idl" for el in h.findByTag(doc, "script", ordered=False)
    ):
        return
    from .main import markupIDL as _markupIDL

    _markupIDL(doc)


def processIDL(doc: t.SpecT) -> None:
    if not doc.idlCddl.pendingIdlBlocks and not doc.idlCddl.pendingParsedIdlBlocks:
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
