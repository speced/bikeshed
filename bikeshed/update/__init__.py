from __future__ import annotations

from .. import t
from .mode import UpdateMode

if t.TYPE_CHECKING:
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


def __getattr__(name: str) -> t.Any:
    if name in ("fixupDataFiles", "update", "updateReadonlyDataFiles"):
        import importlib  # noqa: PLC0415

        val = getattr(importlib.import_module(".main", __name__), name)
        globals()[name] = val
        return val
    if name == "Manifest":
        import importlib  # noqa: PLC0415

        val = importlib.import_module(".manifest", __name__).Manifest
        globals()[name] = val
        return val
    if name == "createManifest":
        import importlib  # noqa: PLC0415

        val = importlib.import_module(".updateManifest", __name__).createManifest
        globals()[name] = val
        return val
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
