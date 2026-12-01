from __future__ import annotations

from .. import t
from .mode import UpdateMode

if t.TYPE_CHECKING:
    from . import (
        updateBackRefs,
        updateBiblio,
        updateCanIUse,
        updateCrossRefs,
        updateLanguages,
        updateLinkDefaults,
    )
    from .main import fixupDataFiles, update, updateReadonlyDataFiles
    from .manifest import Manifest
    from .updateManifest import createManifest

__all__ = [
    "Manifest",
    "UpdateMode",
    "createManifest",
    "fixupDataFiles",
    "update",
    "updateBackRefs",
    "updateBiblio",
    "updateCanIUse",
    "updateCrossRefs",
    "updateLanguages",
    "updateLinkDefaults",
    "updateReadonlyDataFiles",
]

# Lazy-loaded to keep CLI startup fast (update submodules pull in aiohttp/kdl/requests).
_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    "Manifest": (".manifest", "Manifest"),
    "createManifest": (".updateManifest", "createManifest"),
    "fixupDataFiles": (".main", "fixupDataFiles"),
    "update": (".main", "update"),
    "updateReadonlyDataFiles": (".main", "updateReadonlyDataFiles"),
    "updateBackRefs": (".updateBackRefs", None),
    "updateBiblio": (".updateBiblio", None),
    "updateCanIUse": (".updateCanIUse", None),
    "updateCrossRefs": (".updateCrossRefs", None),
    "updateLanguages": (".updateLanguages", None),
    "updateLinkDefaults": (".updateLinkDefaults", None),
}


def __getattr__(name: str) -> t.Any:
    target = _LAZY_EXPORTS.get(name)
    if target is not None:
        import importlib  # noqa: PLC0415

        modName, attrName = target
        mod = importlib.import_module(modName, __name__)
        val = getattr(mod, attrName) if attrName is not None else mod
        globals()[name] = val
        return val
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
