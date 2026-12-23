from __future__ import annotations

import os
import re
import sys
import time

from .. import messages, t


def englishFromList(items: t.Iterable[str], conjunction: str = "or") -> str:
    # Format a list of strings into an English list.
    items = list(items)
    assert len(items) > 0
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return "{0} {2} {1}".format(items[0], items[1], conjunction)
    return "{0}, {2} {1}".format(", ".join(items[:-1]), items[-1], conjunction)


def intersperse[IterT, DelimT](
    iterable: t.Iterable[IterT],
    delimiter: DelimT,
) -> t.Iterator[IterT | DelimT]:
    first = True
    for x in iterable:
        if not first:
            yield delimiter
        first = False
        yield x


def flatIntersperse[IterT, DelimT](
    iterable: t.Iterable[t.Iterable[IterT]],
    delimiter: t.Iterable[DelimT],
) -> t.Iterator[IterT | DelimT]:
    first = True
    for x in iterable:
        if not first:
            yield from delimiter
        first = False
        yield from x


def processTextNodes(
    nodes: t.NodeListT,
    regex: t.Pattern,
    replacer: t.Callable[[t.Match], t.NodeT],
) -> list[t.NodeT]:
    """
    Takes an array of nodes,
    and flatmaps reSubObject over the text parts.
    """
    ret: list[t.NodeT] = []
    for node in nodes:
        if isinstance(node, str):
            ret.extend(reSubObject(regex, node, replacer))
        else:
            ret.append(node)
    return ret


@t.overload
def reSubObject(
    pattern: t.Pattern,
    string: str,
    repl: None = None,
) -> list[str | t.Match]: ...


@t.overload
def reSubObject[SubT](
    pattern: t.Pattern,
    string: str,
    repl: t.Callable[[t.Match], SubT],
) -> list[str | SubT]: ...


def reSubObject[SubT](
    pattern: t.Pattern,
    string: str,
    repl: t.Callable[[t.Match], SubT] | None = None,
) -> list[str | t.Match] | list[str | SubT] | list[str | t.Match | SubT]:
    """
    like re.sub, but replacements don't have to be text;
    returns an array of alternating unmatched text and match objects instead.
    If repl is specified, it's called with each match object,
    and the result then shows up in the array instead.
    """
    lastEnd = 0
    pieces: list[str | t.Match | SubT] = []
    for match in pattern.finditer(string):
        pieces.append(string[lastEnd : match.start()])
        if repl:
            pieces.append(repl(match))
        else:
            pieces.append(match)
        lastEnd = match.end()
    pieces.append(string[lastEnd:])
    return pieces


_SIMPLIFY_DIRTY_RE = re.compile(r"[^a-z0-9_-]")
_SIMPLIFY_SEP_RE = re.compile(r"[\s/(,]+")


def simplifyText(text: str) -> str:
    # Remove anything that's not a name character.
    text = text.strip().lower()
    if _SIMPLIFY_DIRTY_RE.search(text) is None:
        return text.rstrip("-")
    # I convert ( to - so foo(bar) becomes foo-bar,
    # but then I have to remove () because there's nothing to separate,
    # otherwise I get a double-dash in some cases.
    if "()" in text:
        text = text.replace("()", "")
    text = _SIMPLIFY_SEP_RE.sub("-", text)
    text = _SIMPLIFY_DIRTY_RE.sub("", text)
    text = text.rstrip("-")
    return text


_WS_RE = re.compile(r"\s+")


@t.overload
def splitForValues(forValues: str) -> list[str]: ...


@t.overload
def splitForValues(forValues: None) -> None: ...


def splitForValues(forValues: str | None) -> list[str] | None:
    """
    Splits a string of 1+ "for" values into an array of individual value.
    Respects function args, etc.
    Currently, for values are separated by commas.
    """
    if forValues is None:
        return None
    # Fast path for the common case (a single normalized ASCII `for` value like "Window" or "color"):
    # avoids regex substitution (`_WS_RE`) and splitting on every autolink/dfn.
    if (
        forValues
        and "," not in forValues
        and "  " not in forValues
        and "\n" not in forValues
        and "\t" not in forValues
        and not forValues[0].isspace()
        and not forValues[-1].isspace()
        and forValues.isascii()
        and "\r" not in forValues
        and "\x0b" not in forValues
        and "\x0c" not in forValues
    ):
        return [forValues]
    forValues = _WS_RE.sub(" ", forValues).strip()
    if not forValues:
        return []
    if "," not in forValues:
        return [forValues]
    if "(" not in forValues:
        return [val for value in forValues.split(",") if (val := value.strip())]
    parts: list[str] = []
    start = 0
    parenDepth = 0
    for idx, ch in enumerate(forValues):
        if ch == "(":
            parenDepth += 1
        elif ch == ")" and parenDepth > 0:
            parenDepth -= 1
        elif ch == "," and parenDepth == 0:
            if val := forValues[start:idx].strip():
                parts.append(val)
            start = idx + 1
    if val := forValues[start:].strip():
        parts.append(val)
    return parts


SCRIPT_PATH_BASE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# Bump whenever the spec-data wire/on-disk schema changes incompatibly.
DATA_FORMAT_VERSION: t.Final[int] = 2


def scriptPath(*pathSegs: str) -> str:
    return os.path.join(SCRIPT_PATH_BASE, *pathSegs)


def _readLivePyprojectVersion(repoRoot: str) -> str | None:
    """Read static `[project].version` from `pyproject.toml` in an editable checkout, if available."""
    import tomllib  # noqa: PLC0415

    pyprojectPath = os.path.join(repoRoot, "pyproject.toml")
    try:
        with open(pyprojectPath, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project")
    if isinstance(project, dict) and isinstance(version := project.get("version"), str) and version.strip():
        return version.strip()
    return None


def bikeshedVersion() -> str | None:
    """Return Bikeshed's installed semver (plus dev/git suffix for non-PyPI installs), or None if unavailable."""
    import importlib.metadata  # noqa: PLC0415
    import json  # noqa: PLC0415

    try:
        dist = importlib.metadata.distribution("bikeshed")
    except importlib.metadata.PackageNotFoundError:
        return None

    semver = dist.version
    if directUrlText := dist.read_text("direct_url.json"):
        try:
            directUrl = json.loads(directUrlText)
        except ValueError:
            directUrl = None
        if isinstance(directUrl, dict):
            dirInfo = directUrl.get("dir_info")
            vcsInfo = directUrl.get("vcs_info")
            if isinstance(dirInfo, dict) and dirInfo.get("editable"):
                from .. import repository  # noqa: PLC0415

                pkgDir = scriptPath()
                repoRoot = os.path.dirname(pkgDir)
                if liveVersion := _readLivePyprojectVersion(repoRoot):
                    semver = liveVersion
                semver += "-dev"
                if headRev := repository.getGitHeadRevision(pkgDir):
                    semver += f"+{headRev[:7]}"
            elif isinstance(vcsInfo, dict) and isinstance(commitId := vcsInfo.get("commit_id"), str) and commitId:
                semver += f"+git.{commitId[:7]}"
    return semver


def _envAbsDir(envVar: str, *fallbackRel: str) -> str:
    override = os.environ.get(envVar)
    if override and os.path.isabs(override) and (sys.platform != "win32" or bool(os.path.splitdrive(override)[0])):
        return override
    return os.path.join(os.path.expanduser("~"), *fallbackRel)


def dataPath(*pathSegs: str) -> str:
    """Return a path inside Bikeshed's writable per-user spec-data directory."""
    override = os.environ.get("BIKESHED_DATA_DIR")
    versionDir = f"v{DATA_FORMAT_VERSION}"
    if override:
        base = os.path.abspath(os.path.expanduser(override))
    elif sys.platform == "win32":
        base = os.path.join(_envAbsDir("LOCALAPPDATA", "AppData", "Local"), "bikeshed", "spec-data", versionDir)
    elif sys.platform == "darwin":
        base = os.path.join(
            os.path.expanduser("~"),
            "Library",
            "Application Support",
            "bikeshed",
            "spec-data",
            versionDir,
        )
    else:
        base = os.path.join(_envAbsDir("XDG_DATA_HOME", ".local", "share"), "bikeshed", "spec-data", versionDir)
    return os.path.join(base, *pathSegs)


def readonlyDataPath(*pathSegs: str) -> str:
    """Return a path inside the read-only baseline spec-data bundled with Bikeshed."""
    return scriptPath("spec-data", "readonly", *pathSegs)


def cachePath(*pathSegs: str) -> str:
    """Return a path inside Bikeshed's writable per-user cache directory."""
    override = os.environ.get("BIKESHED_CACHE_DIR")
    if override:
        base = os.path.abspath(os.path.expanduser(override))
    elif sys.platform == "win32":
        base = os.path.join(_envAbsDir("LOCALAPPDATA", "AppData", "Local"), "bikeshed", "Cache")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches", "bikeshed")
    else:
        base = os.path.join(_envAbsDir("XDG_CACHE_HOME", ".cache"), "bikeshed")
    return os.path.join(base, *pathSegs)


def configPath(*pathSegs: str) -> str:
    """Return a path inside Bikeshed's per-user configuration directory."""
    override = os.environ.get("BIKESHED_CONFIG_DIR")
    if override:
        base = os.path.abspath(os.path.expanduser(override))
    elif sys.platform == "win32":
        base = os.path.join(_envAbsDir("APPDATA", "AppData", "Roaming"), "bikeshed")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "bikeshed")
    else:
        base = os.path.join(_envAbsDir("XDG_CONFIG_HOME", ".config"), "bikeshed")
    return os.path.join(base, *pathSegs)


def docPath(doc: t.SpecT, *pathSegs: str) -> str | None:
    ret = doc.inputSource.relative(*pathSegs)
    if ret:
        return str(ret)
    return None


def chrootPath(rootPath: str, path: str) -> str:
    rootPath = os.path.abspath(rootPath)
    path = os.path.abspath(path)
    if not path.startswith(rootPath):
        messages.die(
            f"Attempted to access a file ({path}) outside the source document's directory ({rootPath}). See --allow-nonlocal-files.",
        )
        raise Exception
    else:
        return path


def doEvery(s: float, action: t.Callable[[], t.Any], lastTime: float | None = None) -> float:
    # Takes an action every N seconds.
    # Pass it the duration and the last time it took the action;
    # it returns the time it last took the action
    # (possibly just now).
    # If you want to take action on first call,
    # pass 0 as lastTime;
    # otherwise it won't take action until N seconds.
    newTime = time.time()
    if lastTime is None:
        lastTime = newTime
    if lastTime == 0 or newTime - lastTime > s:
        action()
        return newTime
    return lastTime


@t.overload
def safeIndex[ValT](coll: t.Sequence[ValT], needle: ValT) -> int | None: ...


@t.overload
def safeIndex[ValT, DefaultT](coll: t.Sequence[ValT], needle: ValT, default: DefaultT) -> int | DefaultT: ...


def safeIndex[ValT, DefaultT](
    coll: t.Sequence[ValT],
    needle: ValT,
    default: DefaultT | None = None,
) -> int | DefaultT | None:
    try:
        return coll.index(needle)
    except ValueError:
        return default


def uniqueList[ValT](items: t.Iterable[ValT]) -> list[ValT]:
    """Return a list of unique elements from `items`, preserving first-seen order."""
    return list(dict.fromkeys(items))
