"""Wrappers around GNU gettext CLI tools (`xgettext`, `msginit`, `msgmerge`, `msgfmt`) for Bikeshed catalogs."""

from __future__ import annotations

import os
import re
import shutil

from .. import messages as m
from .translate import DOMAIN, LOCALES_DIR, POT_PATH, TRANSLATE_DIR, normalizeLanguageTag

_VALID_LANG_RE = re.compile(r"^[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*$")
_SKIP_DIRS = frozenset({"__pycache__", ".mypy_cache", "spec-data"})


def _requireTool(name: str) -> str | None:
    path = shutil.which(name)
    if path is None:
        m.die(f"Required gettext tool '{name}' was not found on PATH. Install GNU gettext to use 'bikeshed translate'.")
    return path


def _runTool(cmd: list[str], *, cwd: str | None = None) -> bool:
    import subprocess  # noqa: PLC0415

    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False)  # noqa: S603
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        msg = f"'{os.path.basename(cmd[0])}' exited with status {proc.returncode}."
        if detail:
            msg += f"\n{detail}"
        m.die(msg)
        return False
    return True


def _iterSourceFiles(packageDir: str) -> tuple[str, list[str]]:
    absPkg = os.path.abspath(packageDir)
    rootDir = os.path.dirname(absPkg)
    relFiles: list[str] = []
    for dirpath, dirnames, filenames in os.walk(absPkg):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for filename in sorted(filenames):
            if filename.endswith(".py"):
                rel = os.path.relpath(os.path.join(dirpath, filename), rootDir)
                relFiles.append(rel.replace(os.sep, "/"))
    return rootDir, relFiles


def _findPoFiles(localesDir: str) -> list[str]:
    if not os.path.isdir(localesDir):
        return []
    poFiles: list[str] = []
    for entry in sorted(os.listdir(localesDir)):
        poPath = os.path.join(localesDir, entry, "LC_MESSAGES", f"{DOMAIN}.po")
        if os.path.isfile(poPath):
            poFiles.append(poPath)
    return poFiles


def extractTemplate(*, potPath: str = POT_PATH, packageDir: str | None = None) -> bool:
    """Extract all `_t(...)` and `_tMark(...)` strings under `bikeshed/` into `potPath` via `xgettext`."""
    xgettext = _requireTool("xgettext")
    if xgettext is None:
        return False
    pkgDir = packageDir if packageDir is not None else os.path.dirname(TRANSLATE_DIR)
    rootDir, relFiles = _iterSourceFiles(pkgDir)
    os.makedirs(os.path.dirname(os.path.abspath(potPath)), exist_ok=True)
    cmd = [
        xgettext,
        "--language=Python",
        "--from-code=UTF-8",
        "--keyword",
        "--keyword=_t:1",
        "--keyword=_tMark:1",
        "--sort-by-file",
        "--package-name=Bikeshed",
        "--output",
        os.path.abspath(potPath),
        *relFiles,
    ]
    if not _runTool(cmd, cwd=rootDir):
        return False
    m.say(f"Extracted translation template to {potPath}.")
    return True


def initLocale(lang: str, *, potPath: str = POT_PATH, localesDir: str = LOCALES_DIR) -> bool:
    """Initialize a new `.po` catalog for `lang` from `potPath` via `msginit`."""
    if not _VALID_LANG_RE.match(lang.strip()):
        m.die(f"Invalid language tag '{lang}'. Expected a BCP 47 tag such as 'ja' or 'zh-Hans'.")
        return False
    msginit = _requireTool("msginit")
    if msginit is None:
        return False
    if not os.path.isfile(potPath) and not extractTemplate(potPath=potPath):
        return False
    normLang = normalizeLanguageTag(lang)
    poPath = os.path.join(localesDir, normLang, "LC_MESSAGES", f"{DOMAIN}.po")
    if os.path.exists(poPath):
        m.die(f"Translation catalog already exists at {poPath}. Use --merge to update it.")
        return False
    os.makedirs(os.path.dirname(poPath), exist_ok=True)
    cmd = [msginit, "--no-translator", f"--input={potPath}", f"--output={poPath}", f"--locale={normLang}"]
    if not _runTool(cmd):
        return False
    m.say(f"Initialized translation catalog at {poPath}.")
    return True


def mergeCatalogs(*, potPath: str = POT_PATH, localesDir: str = LOCALES_DIR) -> bool:
    """Update every `.po` catalog under `localesDir` from `potPath` via `msgmerge`."""
    msgmerge = _requireTool("msgmerge")
    if msgmerge is None:
        return False
    if not os.path.isfile(potPath):
        m.die(f"Translation template not found at {potPath}. Run 'bikeshed translate --extract' first.")
        return False
    poFiles = _findPoFiles(localesDir)
    for poPath in poFiles:
        if not _runTool([msgmerge, "--update", "--backup=none", "--quiet", poPath, potPath]):
            return False
    m.say(f"Merged {len(poFiles)} translation catalog(s).")
    return True


def compileCatalogs(*, localesDir: str = LOCALES_DIR) -> bool:
    """Compile every `.po` catalog under `localesDir` to a binary `.mo` file via `msgfmt`."""
    msgfmt = _requireTool("msgfmt")
    if msgfmt is None:
        return False
    poFiles = _findPoFiles(localesDir)
    for poPath in poFiles:
        moPath = os.path.splitext(poPath)[0] + ".mo"
        if not _runTool([msgfmt, "--check", f"--output-file={moPath}", poPath]):
            return False
    m.say(f"Compiled {len(poFiles)} translation catalog(s).")
    return True


def run(
    *,
    extract: bool = False,
    merge: bool = False,
    compileMo: bool = False,
    initLang: str | None = None,
    potPath: str = POT_PATH,
    localesDir: str = LOCALES_DIR,
    packageDir: str | None = None,
) -> bool:
    """Run the selected gettext catalog steps (defaulting to extract, merge, and compile)."""
    if not (extract or merge or compileMo or initLang is not None):
        extract = merge = compileMo = True
    if extract and not extractTemplate(potPath=potPath, packageDir=packageDir):
        return False
    if initLang is not None and not initLocale(initLang, potPath=potPath, localesDir=localesDir):
        return False
    if merge and not mergeCatalogs(potPath=potPath, localesDir=localesDir):
        return False
    if compileMo and not compileCatalogs(localesDir=localesDir):
        return False
    return True
