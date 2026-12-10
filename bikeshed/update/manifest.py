from __future__ import annotations

import dataclasses
import os
import re
from datetime import datetime, timezone

from .. import config, t
from .. import messages as m

if t.TYPE_CHECKING:
    ManifestRelPath: t.TypeAlias = str
    ManifestFileHash: t.TypeAlias = str | None

# Mirror `config.DATA_FORMAT_VERSION`; bump when changing the datafile schema incompatibly.
# Every manifest format is guaranteed to carry `version`, so parsers always extract
# and check it first and bail immediately if a file's version exceeds `maxVersion`.
CURRENT_VERSION: t.Final[int] = config.DATA_FORMAT_VERSION
MANIFEST_FILENAME: t.Final[str] = "manifest.kdl"


class UnsupportedManifestVersionError(ValueError):
    """Raised when a manifest declares a schema version newer than this client supports."""

    def __init__(self, version: int, maxVersion: int) -> None:
        self.version = version
        self.maxVersion = maxVersion
        super().__init__(
            f"Manifest version {version} is newer than supported version {maxVersion}; please update Bikeshed.",
        )


class ChannelIncompatibleError(Exception):
    """Raised when a remote data channel is retired or requires a newer Bikeshed release."""


_MANIFEST_FIRST_LINE_RE = re.compile(r"^manifest\s+(?P<props>.*?)(?P<brace>\s*\{)?\s*$")
_MANIFEST_VERSION_RE = re.compile(r"(?:^|\s)version=(\d+(?:\.\d+)?)(?:\s|$)")
_MANIFEST_UPDATED_RE = re.compile(r'(?:^|\s)updated=\(date-time\)"([^"]+)"(?:\s|$)')


def _parseVersion(raw: object) -> int | None:
    """Parse an integer manifest version (accepting whole-number floats like KDL's `1.0`)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        try:
            if "." in raw:
                val = float(raw)
                return int(val) if val.is_integer() else None
            return int(raw)
        except ValueError:
            return None
    return None


def _warnNewerVersion(version: int, maxVersion: int = CURRENT_VERSION) -> None:
    m.warn(str(UnsupportedManifestVersionError(version, maxVersion)))


class ManifestHeader(t.NamedTuple):
    dt: datetime
    version: int = CURRENT_VERSION

    def daysOld(self) -> int:
        return (dtNow() - self.dt).days

    @staticmethod
    def fromFile(path: str, *, maxVersion: int = CURRENT_VERSION) -> ManifestHeader | None:
        """
        Fast-path parser that reads only the manifest header (`version`/`dt`) without importing KDL.
        Extracts and checks `version` first, bailing immediately if it exceeds `maxVersion`.
        """
        with open(path, encoding="utf-8") as fh:
            firstLine = fh.readline()
            firstMatch = _MANIFEST_FIRST_LINE_RE.match(firstLine)
            if firstMatch:
                propsText = firstMatch.group("props")
                verMatch = _MANIFEST_VERSION_RE.search(propsText)
                if verMatch:
                    version = _parseVersion(verMatch.group(1))
                    if version is not None:
                        if version > maxVersion:
                            _warnNewerVersion(version, maxVersion)
                            return None
                        if firstMatch.group("brace") is not None:
                            updMatch = _MANIFEST_UPDATED_RE.search(propsText)
                            if updMatch:
                                try:
                                    dt = datetime.fromisoformat(updMatch.group(1))
                                    if dt.tzinfo is None:
                                        dt = dt.replace(tzinfo=timezone.utc)
                                    return ManifestHeader(dt=dt, version=version)
                                except ValueError:
                                    pass
            fh.seek(0)
            try:
                full = Manifest.fromString(fh.read(), maxVersion=maxVersion)
            except UnsupportedManifestVersionError as err:
                m.warn(str(err))
                return None
            if full is None:
                return None
            return ManifestHeader(dt=full.dt, version=full.version)


@dataclasses.dataclass
class Manifest:
    dt: datetime = dataclasses.field(default_factory=lambda: dtNow())
    entries: dict[ManifestRelPath, ManifestFileHash] = dataclasses.field(default_factory=dict)
    version: int = CURRENT_VERSION
    sunset: str | None = None

    @staticmethod
    def fromString(text: str, *, maxVersion: int = CURRENT_VERSION) -> Manifest | None:
        import kdl

        try:
            doc = kdl.parse(text, kdl.ParseConfig(version=2))
        except kdl.errors.ParseError:
            return Manifest.legacyFromString(text, maxVersion=maxVersion)
        manifest = doc.get("manifest")
        if manifest is None:
            return None
        version = _parseVersion(manifest.getEntry("version", None))
        if version is None:
            m.warn("Manifest is missing a valid version number.")
            return None
        if version > maxVersion:
            raise UnsupportedManifestVersionError(version, maxVersion)
        rawSunset = manifest.getEntry("sunset", None)
        sunset = rawSunset if isinstance(rawSunset, str) else None
        updated = manifest.getEntry("updated", None)
        if not isinstance(updated, datetime):
            if sunset is not None:
                return Manifest(dt=dtZero(), version=version, entries={}, sunset=sunset)
            m.warn("Manifest is missing a valid updated timestamp.")
            return None
        entries = {file("path"): file("hash") for file in manifest.getAll("file")}
        return Manifest(dt=updated, version=version, entries=entries, sunset=sunset)

    @staticmethod
    def legacyFromString(text: str, *, maxVersion: int = CURRENT_VERSION) -> Manifest | None:
        lines = text.split("\n")
        if len(lines) < 10:
            # Something's definitely borked
            m.warn(
                f"Error when parsing manifest: manifest is {len(lines)} long, which is too short to possibly be valid. Please report this!\nEntire manifest:\n{text}",
            )
            return None
        try:
            version = int(lines[1].strip())
            entryLines = lines[2:]
        except ValueError:
            version = 0
            entryLines = lines[1:]
        if version > maxVersion:
            raise UnsupportedManifestVersionError(version, maxVersion)
        dt = parseDt(lines[0].strip())
        if dt is None:
            return None
        entries: dict[str, str | None] = {}
        for line in entryLines:
            line = line.strip()
            if line == "":
                continue
            hash, _, path = line.strip().partition(" ")
            if hash.startswith("error"):
                entries[path.strip()] = None
            else:
                entries[path.strip()] = hash

        return Manifest(dt, entries, version)

    @staticmethod
    def fromPath(
        path: str,
        allowedFiles: t.Container[str] | None = None,
        allowedFolders: t.Container[str] | None = None,
    ) -> Manifest:
        manifest = Manifest()
        for absPath, relPath in getDatafilePaths(path):
            if allowedFiles is None and allowedFolders is None:
                # No filter
                pass
                # Otherwise you have to pass at least one filter
            elif allowedFiles and relPath in allowedFiles:
                pass
            elif allowedFolders and relPath.partition("/")[0] in allowedFolders:
                pass
            else:
                continue
            with open(absPath, encoding="utf-8") as fh:
                manifest.entries[relPath] = hashFile(fh)
        return manifest

    def __str__(self) -> str:
        import kdl

        props: dict[str, t.Any] = {"updated": self.dt, "version": self.version}
        if self.sunset is not None:
            props["sunset"] = self.sunset
        doc = kdl.Document(
            nodes=[
                kdl.Node(
                    "manifest",
                    None,
                    props=props,
                ),
            ],
        )
        manifestNode = doc["manifest"]
        for p, h in sorted(self.entries.items(), key=keyManifest):
            node = kdl.Node("file", None, props={"hash": h, "path": p})
            if h is None:
                node.props["error"] = True
            manifestNode.nodes.append(node)
        return doc.print()

    def daysOld(self) -> int:
        return (dtNow() - self.dt).days

    def save(self, path: str) -> None:
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, MANIFEST_FILENAME), "w", encoding="utf-8") as fh:
            fh.write(str(self))

    def hasError(self) -> bool:
        return self.dt == dtZero() or any(x is None for x in self.entries.values())


def keyManifest(entry: tuple[str, t.Any]) -> tuple[int, int | str, str]:
    name = entry[0]
    if "/" in name:
        dir, _, file = name.partition("/")
        return 1, dir, file
    else:
        return 0, len(name), name


def hashFile(fh: t.TextIO) -> str:
    import hashlib  # noqa: PLC0415

    return hashlib.md5(fh.read().encode("utf-8")).hexdigest()


def getDatafilePaths(basePath: str) -> t.Generator[tuple[str, str], None, None]:
    for root, dirs, files in os.walk(basePath, topdown=True):
        if "readonly" in dirs:
            dirs.remove("readonly")
        for filename in files:
            if filename == "":
                continue
            filePath = os.path.join(root, filename)
            relPath = os.path.relpath(filePath, basePath)
            if os.sep != "/":
                relPath = relPath.replace(os.sep, "/")
            yield filePath, relPath


def parseDt(s: str) -> datetime | None:
    dt = trystrptime(s, "%Y-%m-%d %H:%M:%S.%f")
    if dt:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def trystrptime(s: str, format: str) -> datetime | None:
    try:
        return datetime.strptime(s, format)
    except ValueError:
        return None


def dtNow() -> datetime:
    return datetime.now(timezone.utc)


def dtZero() -> datetime:
    return datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
