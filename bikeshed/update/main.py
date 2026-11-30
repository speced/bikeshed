from __future__ import annotations

import contextlib
import errno
import os

from .. import config, t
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
        path = config.scriptPath("spec-data")
    assert path is not None

    from . import updateManifest

    if updateMode & UpdateMode.MANIFEST:
        newManifest = updateManifest.updateByManifest(path=path, dryRun=dryRun, updateMode=updateMode)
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
        except Exception as e:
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
        liveManifest = manifest.Manifest.headerFromFile(livePath("manifest.txt"))
    except:  # pylint: disable=bare-except
        liveManifest = None
    try:
        readonlyManifest = manifest.Manifest.headerFromFile(readonlyPath("manifest.txt"))
    except:  # pylint: disable=bare-except
        readonlyManifest = None

    if liveManifest and readonlyManifest and readonlyManifest.version > liveManifest.version:
        # If I've updated the readonly files more recently
        # than whatever version you're on,
        # I need to switch you over to the new version.
        try:
            for filename in os.listdir(readonlyPath()):
                copyanything(readonlyPath(filename), livePath(filename))
            if os.path.isfile(livePath("anchors.data")) and os.path.isdir(livePath("anchors")):
                import shutil  # noqa: PLC0415

                shutil.rmtree(livePath("anchors"), ignore_errors=True)
        except Exception as err:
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
        if not probablyHaveInternet():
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
    from . import updateManifest

    try:
        updateManifest.ensureLocalIndices(livePath())
        for filename in os.listdir(livePath()):
            if filename.startswith("readonly"):
                continue
            copyanything(livePath(filename), readonlyPath(filename))
        if os.path.isfile(readonlyPath("anchors.data")) and os.path.isdir(readonlyPath("anchors")):
            import shutil  # noqa: PLC0415

            shutil.rmtree(readonlyPath("anchors"), ignore_errors=True)
    except Exception as err:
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
            ["specs.json", "methods.json", "methods.idx", "fors.json", "fors.idx", "anchors.data", "anchors.idx"],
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
    for absPath, relPath in getDatafilePaths(root):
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


def copyanything(src: str, dst: str) -> None:
    import shutil  # noqa: PLC0415

    try:
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst)
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.EINVAL):
            shutil.copy(src, dst)
        else:
            raise


def livePath(*segs: str) -> str:
    return config.scriptPath("spec-data", *segs)


def readonlyPath(*segs: str) -> str:
    return config.scriptPath("spec-data", "readonly", *segs)


def getDatafilePaths(basePath: str) -> t.Generator[tuple[str, str], None, None]:
    for root, _, files in os.walk(basePath):
        for filename in files:
            filePath = os.path.join(root, filename)
            relPath = os.path.relpath(filePath, basePath)
            if os.sep != "/":
                relPath = relPath.replace(os.sep, "/")
            yield filePath, relPath


def probablyHaveInternet() -> bool:
    import http.client  # noqa: PLC0415

    conn = http.client.HTTPSConnection("8.8.8.8", timeout=1)
    try:
        conn.request("HEAD", "/")
        return True
    except Exception:
        return False
    finally:
        conn.close()
