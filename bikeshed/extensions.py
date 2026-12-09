from __future__ import annotations

from . import retrieve, t


def load(doc: t.SpecT) -> None:
    code = retrieve.retrieveBoilerplateFile(doc, "bs-extensions", allowLocal=doc.buildOptions.executeCode)
    exec(code, globals())
