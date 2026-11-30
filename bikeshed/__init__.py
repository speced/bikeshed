from __future__ import annotations

import sys
import types

from . import t

if t.TYPE_CHECKING:
    from . import cli, config, update
    from .cli import main
    from .Spec import Spec

__all__ = ["Spec", "cli", "config", "main", "update", "verify_python_version"]


def verify_python_version() -> None:
    if sys.version_info < (3, 12):
        import platform  # noqa: PLC0415

        print(
            """Bikeshed now requires Python 3.12 or higher; you are on {}.
    For instructions on how to set up a pyenv with 3.12, see:
    https://speced.github.io/bikeshed/#installing""".format(
                platform.python_version(),
            ),
        )
        sys.exit(1)


verify_python_version()


class _BikeshedModule(types.ModuleType):
    def __setattr__(self, name: str, value: t.Any) -> None:
        # Preserve `bikeshed.Spec` referring to the `Spec` class (not the `bikeshed.Spec`
        # submodule) whenever `bikeshed.Spec` is lazily imported by Python's import machinery.
        if name == "Spec" and isinstance(value, types.ModuleType) and hasattr(value, "Spec"):
            value = value.Spec
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _BikeshedModule


def __getattr__(name: str) -> t.Any:
    if name in ("cli", "config", "update"):
        import importlib  # noqa: PLC0415

        mod = importlib.import_module(f".{name}", __name__)
        globals()[name] = mod
        return mod
    if name == "main":
        import importlib  # noqa: PLC0415

        val = importlib.import_module(".cli", __name__).main
        globals()[name] = val
        return val
    if name == "Spec":
        import importlib  # noqa: PLC0415

        val = importlib.import_module(".Spec", __name__).Spec
        globals()[name] = val
        return val
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
