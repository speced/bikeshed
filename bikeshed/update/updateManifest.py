from __future__ import annotations

import contextlib
import io
import os
import tarfile
import tempfile
from datetime import datetime, timezone

import requests

from .. import messages as m
from .. import t
from ..refs import index as refIndex
from .manifest import (
    CURRENT_VERSION,
    MANIFEST_FILENAME,
    ChannelIncompatibleError,
    Manifest,
    UnsupportedManifestVersionError,
    hashFile,
)
from .mode import UpdateMode

# Manifest creation relies on these data structures.
# Add to them whenever new types of data files are created.
# Binary *.idx files are derived locally and intentionally excluded from manifests.
KNOWN_FILES = [
    "anchors.data",
    "biblio-keys.json",
    "biblio-numeric-suffixes.json",
    "fors.json",
    "languages.json",
    "link-defaults.infotree",
    "mdn.json",
    "methods.json",
    "specs.json",
    "wpt-tests.txt",
]
KNOWN_FOLDERS = [
    "biblio",
    "boilerplate",
    "caniuse",
    "headings",
    "mdn",
]
_KNOWN_FILES_SET = frozenset(KNOWN_FILES)
_KNOWN_FOLDERS_SET = frozenset(KNOWN_FOLDERS)

CHANNEL_NAME: t.Final[str] = f"data-v{CURRENT_VERSION}"
ARCHIVE_FILENAME: t.Final[str] = f"{CHANNEL_NAME}.tar.gz"
ghPrefix = f"https://github.com/speced/bikeshed-data/releases/download/{CHANNEL_NAME}/"


def createManifest(path: str, dryRun: bool = False) -> Manifest:
    """Generates a manifest file for all the data files."""
    manifest = Manifest.fromPath(path, allowedFiles=KNOWN_FILES, allowedFolders=KNOWN_FOLDERS)
    if not dryRun:
        manifest.save(path)
    return manifest


def updateByManifest(path: str, dryRun: bool = False, updateMode: UpdateMode = UpdateMode.MANIFEST) -> Manifest | None:
    """
    Attempts to update local datafiles from the channel's GitHub Release manifest and tarball.
    Returns None if updating failed and a full update should be performed;
    returns the manifest if updating was a success.
    """
    m.say("Updating via manifest...")

    m.say("Gathering local manifest data...")
    # Get the last-update time from the local manifest
    try:
        with open(os.path.join(path, MANIFEST_FILENAME), encoding="utf-8") as fh:
            oldManifest = Manifest.fromString(fh.read())
    except (OSError, ValueError) as e:
        oldManifest = None
        m.warn(f"Couldn't find manifest from previous update run:\n  {e}")

    # Get the actual file data by regenerating the local manifest,
    # to guard against mistakes or shenanigans.
    # Include legacy "anchors" folder so pre-migration remotes diff cleanly
    # and post-migration remotes delete obsolete anchors/anchors-*.data files.
    localManifest = Manifest.fromPath(path, allowedFiles=KNOWN_FILES, allowedFolders=[*KNOWN_FOLDERS, "anchors"])
    if oldManifest:
        localManifest.dt = oldManifest.dt
        localManifest.version = oldManifest.version
    else:
        # Ensure it thinks it's old
        localManifest.dt = dtZero()
        localManifest.version = 0

    m.say("Fetching remote manifest data...")
    try:
        response = requests.get(ghPrefix + MANIFEST_FILENAME, timeout=5)
        if response.status_code in (404, 410):
            msg = (
                f"Data channel v{CURRENT_VERSION} is unavailable (HTTP {response.status_code}). Please update Bikeshed."
            )
            m.die(msg)
            raise ChannelIncompatibleError(msg)
        response.raise_for_status()
        remoteManifestText = response.text
    except requests.RequestException as e:
        m.warn(
            f"Couldn't download remote manifest file, so can't update. Please report this!\n{e}",
        )
        m.warn("If absolutely necessary, you can update manually with `bikeshed update --skip-manifest`.")
        return None
    try:
        remoteManifest = Manifest.fromString(remoteManifestText, maxVersion=CURRENT_VERSION)
    except UnsupportedManifestVersionError as e:
        m.die(str(e))
        raise ChannelIncompatibleError(str(e)) from e

    if remoteManifest is None:
        m.die("Something's gone wrong with the remote data; I can't read its timestamp. Please report this!")
        return None
    if remoteManifest.sunset is not None:
        detail = f": {remoteManifest.sunset}" if remoteManifest.sunset else "."
        msg = f"Data channel v{CURRENT_VERSION} has been retired{detail}"
        m.die(msg)
        raise ChannelIncompatibleError(msg)

    localMatchesManifest = oldManifest is not None and localManifest.entries == oldManifest.entries
    if oldManifest and oldManifest.hasError():
        # A previous update run didn't complete successfully,
        # so I definitely need to try again.

        m.warn("Previous update had some download errors, so re-running...")
    else:
        if remoteManifest.daysOld() > 2:
            m.warn(
                f"Remote data ({printDt(remoteManifest.dt)}) is more than two days older than local time ({printDt(dtNow())}); either your local time is wrong (no worries, this warning will just repeat each time) or the update process has fallen over (please report this!).",
            )
        if oldManifest and not localMatchesManifest:
            m.warn("Local datafiles don't match the local manifest; re-syncing with remote...")
        elif not (updateMode & UpdateMode.FORCE) and localManifest.version == remoteManifest.version:
            # If the update isn't forced, allow it to be skipped
            # if the local files match their manifest and are already sufficiently fresh.
            if (
                localManifest.dt == remoteManifest.dt
                and localManifest.dt != dtZero()
                and localManifest.entries == remoteManifest.entries
            ):
                if not dryRun:
                    ensureLocalIndices(path)
                m.say(f"Local data is already up-to-date with remote ({printDt(localManifest.dt)})")
                return localManifest
            elif localManifest.dt > remoteManifest.dt:
                # No need to update, local data is more recent.
                if not dryRun:
                    ensureLocalIndices(path)
                m.say(
                    f"Local data is fresher ({printDt(localManifest.dt)}) than remote ({printDt(remoteManifest.dt)}), so nothing to update.",
                )
                return localManifest

    if not oldManifest or len(oldManifest.entries) == 0:
        m.say("The local manifest is borked or missing; re-downloading everything...")
    if len(remoteManifest.entries) == 0:
        m.die("The remote data doesn't have any data in it. Please report this!")
        return None
    newPaths = [
        filePath
        for filePath, fileHash in remoteManifest.entries.items()
        if fileHash != localManifest.entries.get(filePath)
    ]
    deletedPaths = [filePath for filePath in localManifest.entries if filePath not in remoteManifest.entries]

    if dryRun:
        m.say("Done!")
        return Manifest.fromPath(path, allowedFiles=KNOWN_FILES, allowedFolders=KNOWN_FOLDERS)

    if newPaths:
        m.say(f"Downloading {ARCHIVE_FILENAME} to update {len(newPaths)} file{'s' if len(newPaths) > 1 else ''}...")
        if not _downloadAndExtractArchive(
            path,
            ghPrefix + ARCHIVE_FILENAME,
            expectedHashes=remoteManifest.entries,
            extractPaths=newPaths,
        ):
            return None

    removedCount = 0
    for filePath in deletedPaths:
        relPath = localizePath(path, filePath)
        if os.path.exists(relPath):
            os.remove(relPath)
            removedCount += 1
    if removedCount:
        m.say(f"Deleted {removedCount} old data file{'s' if removedCount > 1 else ''}.")

    ensureLocalIndices(path, updatedRelPaths=newPaths)
    try:
        _writeManifestAtomically(path, str(remoteManifest))
    except OSError as e:
        m.warn(f"Couldn't save new manifest file.\n{e}")
        return None

    m.say("Done!")
    return remoteManifest


def ensureLocalIndices(path: str, updatedRelPaths: t.Collection[str] = ()) -> None:
    """
    Ensure derived local caches exist and are current: `*.idx` binary hash indices for
    `anchors.data`, `fors.json`, and `methods.json`, plus the `doctypes.json` cache for
    `boilerplate/doctypes.kdl`.
    """
    updated = set(updatedRelPaths)

    anchorsData = os.path.join(path, "anchors.data")
    anchorsIdx = f"{anchorsData}.idx"
    if os.path.isfile(anchorsData):
        if "anchors.data" in updated or not _isIndexCurrent(anchorsData, anchorsIdx, isAnchor=True):
            m.say("Indexing anchors.data...")
            refIndex.buildAnchorIndex(anchorsData, anchorsIdx)
        anchorsDir = os.path.join(path, "anchors")
        if os.path.isdir(anchorsDir):
            # Remove the now-empty legacy per-prefix `anchors/` directory (ignore if non-empty).
            with contextlib.suppress(OSError):
                os.rmdir(anchorsDir)
    elif os.path.isfile(anchorsIdx):
        os.remove(anchorsIdx)

    for jsonRel in ("fors.json", "methods.json"):
        jsonPath = os.path.join(path, jsonRel)
        idxPath = f"{jsonPath}.idx"
        if os.path.isfile(jsonPath):
            if jsonRel in updated or not _isIndexCurrent(jsonPath, idxPath, isAnchor=False):
                m.say(f"Indexing {jsonRel}...")
                refIndex.buildJsonObjectIndex(jsonPath, idxPath)
        elif os.path.isfile(idxPath):
            os.remove(idxPath)

    doctypesKdl = os.path.join(path, "boilerplate", "doctypes.kdl")
    doctypesJson = os.path.join(path, "doctypes.json")
    if os.path.isfile(doctypesKdl):
        from ..doctypes import DoctypeManager  # noqa: PLC0415

        DoctypeManager.fromKdlFile(doctypesKdl, cachePath=doctypesJson)
    elif os.path.isfile(doctypesJson):
        os.remove(doctypesJson)


def _isIndexCurrent(dataPath: str, idxPath: str, *, isAnchor: bool) -> bool:
    if not os.path.isfile(idxPath):
        return False
    try:
        store: refIndex.IndexedAnchorStore | refIndex.IndexedJsonStore = (
            refIndex.IndexedAnchorStore(dataPath, idxPath) if isAnchor else refIndex.IndexedJsonStore(dataPath, idxPath)
        )
        store.close()
    except (ValueError, OSError):
        return False
    return True


def _normalizeArchivePath(name: str) -> str:
    if "\x00" in name or "\\" in name or name.startswith("/"):
        msg = f"Unsafe archive entry path: {name!r}"
        raise ValueError(msg)
    rel = name
    while rel.startswith("./"):
        rel = rel[2:]
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        msg = f"Unsafe archive entry path: {name!r}"
        raise ValueError(msg)
    return rel


def _downloadAndExtractArchive(
    path: str,
    archiveUrl: str,
    *,
    expectedHashes: t.Mapping[str, str | None],
    extractPaths: t.Sequence[str],
) -> bool:
    os.makedirs(path, exist_ok=True)
    tmpArchivePath: str | None = None
    try:
        with requests.get(archiveUrl, timeout=(10, 120), stream=True) as response:
            response.raise_for_status()
            with tempfile.NamedTemporaryFile(
                dir=path,
                prefix=".data-update-",
                suffix=".tar.gz",
                delete=False,
            ) as tmpFh:
                tmpArchivePath = tmpFh.name
                for chunk in response.iter_content(chunk_size=65536):
                    if chunk:
                        tmpFh.write(chunk)
        with tarfile.open(tmpArchivePath, mode="r:gz") as archive:
            filesByRel: dict[str, tarfile.TarInfo] = {}
            seenManifest = False
            for member in archive.getmembers():
                if member.isdir():
                    stripped = member.name.rstrip("/")
                    if stripped in ("", "."):
                        continue
                    relDir = _normalizeArchivePath(stripped)
                    top = relDir.partition("/")[0]
                    if top not in _KNOWN_FOLDERS_SET:
                        msg = f"Unexpected archive directory: {member.name!r}"
                        raise ValueError(msg)
                    continue
                if not member.isfile():
                    msg = f"Unsupported archive entry type: {member.name!r}"
                    raise ValueError(msg)
                rel = _normalizeArchivePath(member.name)
                if rel == MANIFEST_FILENAME:
                    if seenManifest:
                        msg = f"Duplicate archive entry: {rel!r}"
                        raise ValueError(msg)
                    seenManifest = True
                    continue
                top, sep, _ = rel.partition("/")
                if (not sep and rel not in _KNOWN_FILES_SET) or (sep and top not in _KNOWN_FOLDERS_SET):
                    msg = f"Unexpected archive entry: {member.name!r}"
                    raise ValueError(msg)
                if rel in filesByRel:
                    msg = f"Duplicate archive entry: {rel!r}"
                    raise ValueError(msg)
                filesByRel[rel] = member

            missing = set(expectedHashes) - set(filesByRel)
            if missing:
                firstMissing = sorted(missing)[0]
                msg = f"Archive is missing {len(missing)} manifest file(s), e.g. {firstMissing!r}"
                raise ValueError(msg)

            for rel in extractPaths:
                destPath = localizePath(path, rel)
                src = archive.extractfile(filesByRel[rel])
                if src is None:
                    msg = f"Could not read archive entry: {rel!r}"
                    raise ValueError(msg)
                with src:
                    data = src.read()
                expectedHash = expectedHashes.get(rel)
                if expectedHash is not None:
                    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as textFh:
                        actualHash = hashFile(textFh)
                    if actualHash != expectedHash:
                        msg = f"Hash mismatch for archive entry {rel!r}: expected {expectedHash}, got {actualHash}"
                        raise ValueError(msg)
                os.makedirs(os.path.dirname(destPath), exist_ok=True)
                with open(destPath, "wb") as dst:
                    dst.write(data)
    except (requests.RequestException, tarfile.TarError, OSError, ValueError) as e:
        m.warn(f"Couldn't download or extract remote data archive ({ARCHIVE_FILENAME}).\n{e}")
        m.warn("If absolutely necessary, you can update manually with `bikeshed update --skip-manifest`.")
        return False
    finally:
        if tmpArchivePath is not None:
            with contextlib.suppress(OSError):
                os.remove(tmpArchivePath)
    return True


def _writeManifestAtomically(path: str, content: str) -> None:
    tmpManifestPath: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path,
            prefix=".manifest-",
            suffix=".tmp",
            delete=False,
        ) as tmpFh:
            tmpManifestPath = tmpFh.name
            tmpFh.write(content)
        os.replace(tmpManifestPath, os.path.join(path, MANIFEST_FILENAME))
    except OSError:
        if tmpManifestPath is not None:
            with contextlib.suppress(OSError):
                os.remove(tmpManifestPath)
        raise


def localizePath(root: str, relPath: str) -> str:
    return os.path.join(root, *relPath.split("/"))


def printDt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def dtNow() -> datetime:
    return datetime.now(timezone.utc)


def dtZero() -> datetime:
    return datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
