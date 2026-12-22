from __future__ import annotations

import contextlib
import os
import stat

from .. import config, retrieve, t
from .. import messages as m
from . import manifest
from .mode import UpdateMode


def update(
    *,
    anchors: bool = False,
    backrefs: bool = False,
    biblio: bool = False,
    boilerplate: bool = False,
    caniuse: bool = False,
    linkDefaults: bool = False,
    mdn: bool = False,
    languages: bool = False,
    wpt: bool = False,
    path: str | None = None,
    dryRun: bool = False,
    updateMode: UpdateMode = UpdateMode.BOTH,
) -> manifest.Manifest | None:
    if path is None:
        path = config.dataPath()
    if not dryRun:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            m.die(f"Couldn't create data directory '{path}':\n{e}")
            return None

    from . import updateManifest

    if updateMode & UpdateMode.MANIFEST:
        try:
            newManifest = updateManifest.updateByManifest(path=path, dryRun=dryRun, updateMode=updateMode)
        except manifest.ChannelIncompatibleError:
            return None
        if newManifest:
            return newManifest
        if updateMode & UpdateMode.MANUAL:
            m.say("Falling back to a manual update...")

    if updateMode & UpdateMode.MANUAL:
        from . import (
            updateBackRefs,
            updateBiblio,
            updateBoilerplates,
            updateCanIUse,
            updateCrossRefs,
            updateLanguages,
            updateLinkDefaults,
            updateMdn,
            updateWpt,
        )

        # fmt: off
        # If all are False, update everything
        if anchors == backrefs == biblio == boilerplate == caniuse == linkDefaults == mdn == languages == wpt == False:  # noqa: E712
            anchors = backrefs =  biblio =  boilerplate =  caniuse =  linkDefaults =  mdn =  languages =  wpt =  True

        try:
            touchedPaths: dict[str, set[str]|None] = {
                "anchors": updateCrossRefs.update(path=path, dryRun=dryRun) if anchors else None,
                "backrefs": updateBackRefs.update(path=path, dryRun=dryRun) if backrefs else None,
                "biblio": updateBiblio.update(path=path, dryRun=dryRun) if biblio else None,
                "boilerplate": updateBoilerplates.update(path=path, dryRun=dryRun) if boilerplate else None,
                "caniuse": updateCanIUse.update(path=path, dryRun=dryRun) if caniuse else None,
                "mdn": updateMdn.update(path=path, dryRun=dryRun) if mdn else None,
                "linkDefaults": updateLinkDefaults.update(path=path, dryRun=dryRun) if linkDefaults else None,
                "languages": updateLanguages.update(path=path, dryRun=dryRun) if languages else None,
                "wpt": updateWpt.update(path=path, dryRun=dryRun) if wpt else None,
            }
        except (OSError, ValueError, RuntimeError) as e:
            msg = f"Encountered an error during manual update:\n{e}"
            m.die(msg)
            return None
        # fmt: on

        cleanupFiles(path, touchedPaths=touchedPaths, dryRun=dryRun)
    return updateManifest.createManifest(path=path, dryRun=dryRun)


def fixupDataFiles(updateMode: UpdateMode = UpdateMode.NONE) -> None:
    """
    Checks the readonly/ version is more recent than your current mutable data files.
    This happens if I changed the datafile format and shipped updated files as a result;
    using the legacy files with the new code is quite bad!
    """
    try:
        liveManifest = manifest.ManifestHeader.fromFile(livePath(manifest.MANIFEST_FILENAME))
    except (OSError, ValueError):
        liveManifest = None
    try:
        readonlyManifest = manifest.ManifestHeader.fromFile(readonlyPath(manifest.MANIFEST_FILENAME))
    except (OSError, ValueError):
        readonlyManifest = None

    if liveManifest and readonlyManifest and readonlyManifest.version > liveManifest.version:
        # If I've updated the readonly files more recently
        # than whatever version you're on,
        # I need to switch you over to the new version.
        try:
            os.makedirs(livePath(), exist_ok=True)
            for filename in os.listdir(readonlyPath()):
                copyanything(readonlyPath(filename), livePath(filename))
            if os.path.isfile(livePath("anchors.data")) and os.path.isdir(livePath("anchors")):
                import shutil  # noqa: PLC0415

                shutil.rmtree(livePath("anchors"), ignore_errors=True)
        except OSError as err:
            m.warn(
                f"Bikeshed's datafile format has changed, but I couldn't copy the new files over from cache. Bikeshed might be unstable; try running `bikeshed update`.\n  {err}",
            )
            return

    # Now see if the local datafiles are likely out-of-date.
    if not updateMode:
        return
    um = UpdateMode.NONE
    if liveManifest is None:
        m.warn("Couldn't find manifest from previous update run.\nTriggering a datafiles update to be safe...")
        um = UpdateMode.BOTH
    elif liveManifest.daysOld() >= 7:
        m.say("Bringing data files up-to-date...")
        um = updateMode

    if um:
        if not retrieve.probablyHaveInternet():
            m.warn(
                "Can't immediately see the internet, so stopping automatic update. Run `bikeshed update` to update manually, if you think you do have internet.",
            )
            return
        else:
            update(updateMode=UpdateMode.BOTH)


def updateReadonlyDataFiles() -> None:
    """
    Like fixupDataFiles(), but in the opposite direction --
    copies all my current mutable data files into the readonly directory.
    This is a debugging tool to help me quickly update the built-in data files,
    and will not be called as part of normal operation.
    """
    import shutil  # noqa: PLC0415

    from . import updateManifest

    try:
        updateManifest.ensureLocalIndices(livePath())
        liveManifestPath = livePath(manifest.MANIFEST_FILENAME)
        liveHeader = manifest.ManifestHeader.fromFile(liveManifestPath) if os.path.isfile(liveManifestPath) else None
        liveEntries = set(os.listdir(livePath()))
        for filename in liveEntries:
            if filename.startswith("readonly"):
                continue
            copyanything(livePath(filename), readonlyPath(filename))
        for filename in (*updateManifest.KNOWN_FILES, *updateManifest.KNOWN_FOLDERS):
            if filename not in liveEntries:
                stalePath = readonlyPath(filename)
                if os.path.isdir(stalePath) and not os.path.islink(stalePath):
                    shutil.rmtree(stalePath, onexc=_handleRemoveReadonly)
                elif os.path.lexists(stalePath):
                    os.remove(stalePath)
        if os.path.isfile(readonlyPath("anchors.data")) and os.path.isdir(readonlyPath("anchors")):
            shutil.rmtree(readonlyPath("anchors"), ignore_errors=True)
        roManifest = manifest.Manifest.fromPath(
            readonlyPath(),
            allowedFiles=updateManifest.KNOWN_FILES,
            allowedFolders=updateManifest.KNOWN_FOLDERS,
        )
        if liveHeader is not None:
            roManifest.dt = liveHeader.dt
        roManifest.save(readonlyPath())
    except OSError as err:
        m.warn(f"Error copying over the datafiles:\n{err}")
        return


def cleanupFiles(root: str, touchedPaths: dict[str, set[str] | None], dryRun: bool = False) -> None:
    if dryRun:
        return
    # The paths of all files that were updated this run.
    paths = set()
    # Top-level files that will be deleted if they weren't updated.
    deletableFiles = ["test-suites.json"]
    # Folders that will have everything deleted that wasn't updated.
    deletableFolders = []
    if touchedPaths["anchors"] is not None:
        deletableFiles.extend(
            [
                "specs.json",
                "methods.json",
                "methods.json.idx",
                "methods.idx",
                "fors.json",
                "fors.json.idx",
                "fors.idx",
                "anchors.data",
                "anchors.data.idx",
                "anchors.idx",
            ],
        )
        deletableFolders.extend(["headings", "anchors"])
        paths.update(touchedPaths["anchors"])
    if touchedPaths["biblio"] is not None:
        deletableFiles.extend(["biblio-keys.json", "biblio-numeric-suffixes.json"])
        deletableFolders.extend(["biblio"])
        paths.update(touchedPaths["biblio"])
    if touchedPaths["caniuse"] is not None:
        deletableFiles.extend(["caniuse.json"])
        deletableFolders.extend(["caniuse"])
        paths.update(touchedPaths["caniuse"])
    if touchedPaths["mdn"] is not None:
        deletableFolders.extend(["mdn"])
        paths.update(touchedPaths["mdn"])
    if touchedPaths["boilerplate"] is not None:
        deletableFolders.extend(["boilerplate"])
        paths.update(touchedPaths["boilerplate"])

    m.say("Cleaning up old data files...")
    normalizedPaths = {os.path.normpath(p) for p in paths}
    oldPaths = []
    for absPath, relPath in manifest.getDatafilePaths(root):
        if "/" not in relPath and relPath not in deletableFiles:
            continue
        if "/" in relPath and relPath.partition("/")[0] not in deletableFolders:
            continue
        if os.path.normpath(absPath) not in normalizedPaths:
            os.remove(absPath)
            oldPaths.append(relPath)
    if "anchors" in deletableFolders:
        anchorsDir = os.path.join(root, "anchors")
        if os.path.isdir(anchorsDir):
            with contextlib.suppress(OSError):
                os.rmdir(anchorsDir)
    if oldPaths:
        m.say(f"Success! Deleted {len(oldPaths)} old files.")
    else:
        m.say("Success! Nothing to delete.")


def _makeOwnerWritable(path: str, *, isDir: bool) -> None:
    extra = stat.S_IRWXU if isDir else (stat.S_IRUSR | stat.S_IWUSR)
    with contextlib.suppress(OSError):
        os.chmod(path, os.stat(path).st_mode | extra)


def _handleRemoveReadonly(
    func: t.Callable[[str], object],
    path: str,
    exc: BaseException,
) -> None:
    if not isinstance(exc, PermissionError):
        raise exc
    parent = os.path.dirname(path)
    if parent:
        _makeOwnerWritable(parent, isDir=True)
    _makeOwnerWritable(path, isDir=os.path.isdir(path))
    func(path)


def copyanything(src: str, dst: str) -> None:
    import shutil  # noqa: PLC0415

    if os.path.isdir(dst) and not os.path.islink(dst):
        shutil.rmtree(dst, onexc=_handleRemoveReadonly)
    elif os.path.lexists(dst):
        try:
            os.remove(dst)
        except PermissionError as exc:
            _handleRemoveReadonly(os.remove, dst, exc)

    if os.path.isdir(src):
        shutil.copytree(src, dst, copy_function=shutil.copyfile)
        for root, _, files in os.walk(dst):
            _makeOwnerWritable(root, isDir=True)
            for name in files:
                _makeOwnerWritable(os.path.join(root, name), isDir=False)
    else:
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copyfile(src, dst)
        _makeOwnerWritable(dst, isDir=False)


def livePath(*segs: str) -> str:
    return config.dataPath(*segs)


def readonlyPath(*segs: str) -> str:
    return config.readonlyDataPath(*segs)
