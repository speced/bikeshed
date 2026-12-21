# Profiling runners (`profileSpec`, `profileSynthetic`, `profileTest`,
# `profileCommand`) and `bikeshed profile` CLI dispatch.

from __future__ import annotations

import contextlib
import cProfile
import gc
import json
import sys
import time

from .. import InputSource, metadata, synthetic, t
from .. import messages as m
from ..Spec import BuildOptions, PhaseTimer, Spec, defaultOutputFilename
from .analysis import ProfileAnalysis, analyzeProfile, exportJson
from .render_html import generateHtmlReport
from .render_text import generateSvgFlamegraph, printTerminalReport

if t.TYPE_CHECKING:
    import argparse

    from ..test import TestFilter


def profileSpec(
    options: argparse.Namespace,
    extras: list[str],
    *,
    inputSource: InputSource.InputSource | None = None,
    targetName: str | None = None,
    defaultOutfile: str | None = None,
    saveOutput: bool = False,
) -> ProfileAnalysis:
    """Profile compiling a Bikeshed specification from a file path or explicit InputSource."""
    infile = getattr(options, "infile", None)
    timer = PhaseTimer(enabled=True)

    pr = cProfile.Profile()
    startWall = time.perf_counter()

    # Mirror `cli.handleSpec()`'s GC disabling so profiled spec builds match real CLI builds.
    gcWasEnabled = gc.isenabled()
    gc.disable()
    pr.enable()
    try:
        with Spec(
            inputFilename=infile if inputSource is None else None,
            inputSource=inputSource,
            debug=getattr(options, "debug", False),
            debugPrint=getattr(options, "debugPrint", None),
            token=getattr(options, "ghToken", None),
            lineNumbers=getattr(options, "lineNumbers", False),
            timer=timer,
            buildOptions=BuildOptions.fromCliOptions(options),
        ) as doc:
            if not doc.valid:
                m.die("Spec is in an invalid state; exitting.")
                sys.exit(1)

            doc.mdCommandLine = metadata.fromCommandLine(extras)
            errorLevel = getattr(options, "errorLevel", None) or "nothing"
            doc.mdCommandLine.addData("Die On", errorLevel)
            if getattr(options, "errorTiming", None):
                doc.mdCommandLine.addData("Die When", options.errorTiming)
            if getattr(options, "byos", False):
                doc.mdCommandLine.addData("Group", "byos")

            doc.preprocess()

            # Finish & serialize
            outfile = getattr(options, "outfile", None)
            shouldSaveOutput = saveOutput or getattr(options, "saveOutput", False) or bool(outfile)

            if shouldSaveOutput:
                doc.finish(outputFilename=outfile or defaultOutfile)
            else:
                # Dry run finish: serialize without writing file
                doc.serialize()

            resolvedTarget = targetName or infile or (doc.inputSource.sourceName if doc.inputSource else "index.bs")
    finally:
        pr.disable()
        elapsedWall = time.perf_counter() - startWall
        if gcWasEnabled:
            gc.enable()

    analysis = analyzeProfile(
        pr=pr,
        wallTime=elapsedWall,
        phases=timer.phases,
        targetName=resolvedTarget,
        rootFilter=getattr(options, "root", None),
        leafFilter=getattr(options, "leaf", None),
    )
    return analysis


def profileSynthetic(
    sizeStr: str,
    options: argparse.Namespace,
    extras: list[str],
) -> ProfileAnalysis:
    """Generate a synthetic benchmark spec of sizeStr, optionally save it and its HTML, and profile it."""
    try:
        targetBytes = synthetic.parseSize(sizeStr)
    except ValueError as e:
        m.die(str(e))
        sys.exit(1)

    content = synthetic.generateSyntheticSpec(targetBytes)
    actualBytes = len(content.encode("utf-8"))
    lineCount = content.count("\n")

    saveSynthetic = getattr(options, "saveSynthetic", None)
    if saveSynthetic == "":
        saveSynthetic = synthetic.defaultFilename(sizeStr)
    if saveSynthetic is not None:
        try:
            with open(saveSynthetic, "w", encoding="utf-8") as fh:
                fh.write(content)
        except OSError as e:
            m.die(f"Couldn't save synthetic spec to '{saveSynthetic}':\n{e}")
            sys.exit(1)
        if getattr(options, "jsonFile", None) != "-":
            m.say(
                f"Saved synthetic spec ({synthetic.formatSize(actualBytes)}, {lineCount:,} lines) to {saveSynthetic}",
            )

    source = InputSource.StringInputSource(content, sourceName=saveSynthetic or "<synthetic>")
    targetName = f"synthetic ({synthetic.formatSize(actualBytes)}, {lineCount:,} lines)"
    defaultOutfile: str | None = None
    if saveSynthetic is not None:
        defaultOutfile = defaultOutputFilename(saveSynthetic)
    elif getattr(options, "saveOutput", False):
        defaultOutfile = "synthetic.html"

    analysis = profileSpec(
        options,
        extras,
        inputSource=source,
        targetName=targetName,
        defaultOutfile=defaultOutfile,
        saveOutput=saveSynthetic is not None,
    )

    resolvedOutfile = getattr(options, "outfile", None) or defaultOutfile
    if (
        saveSynthetic is not None
        and resolvedOutfile is not None
        and resolvedOutfile != "-"
        and not getattr(options, "dryRun", False)
        and getattr(options, "jsonFile", None) != "-"
    ):
        m.say(f"Saved synthetic output HTML to {resolvedOutfile}")

    return analysis


def profileTest(filters: TestFilter, options: argparse.Namespace) -> ProfileAnalysis:
    """Profile running Bikeshed's test suite with the configured test filters."""
    from .. import test  # noqa: PLC0415

    pr = cProfile.Profile()
    startWall = time.perf_counter()

    pr.enable()
    try:
        test.run(filters)
    finally:
        pr.disable()

    elapsedWall = time.perf_counter() - startWall

    analysis = analyzeProfile(
        pr=pr,
        wallTime=elapsedWall,
        phases=[],
        targetName=f"test (filters={filters})",
        rootFilter=getattr(options, "root", None),
        leafFilter=getattr(options, "leaf", None),
    )
    return analysis


def profileCommand(commandStr: str, options: argparse.Namespace, cliMain: t.Callable[[], None]) -> ProfileAnalysis:
    """Run an arbitrary Bikeshed CLI command string under the profiler."""
    origArgv = sys.argv[:]
    pr = cProfile.Profile()
    startWall = time.perf_counter()

    try:
        sys.argv = ["bikeshed", *commandStr.split()]
        pr.enable()
        cliMain()
    except SystemExit:
        pass
    finally:
        pr.disable()
        sys.argv = origArgv

    elapsedWall = time.perf_counter() - startWall

    analysis = analyzeProfile(
        pr=pr,
        wallTime=elapsedWall,
        phases=[],
        targetName=f"command: {commandStr}",
        rootFilter=getattr(options, "root", None),
        leafFilter=getattr(options, "leaf", None),
    )
    return analysis


def handleProfileCli(options: argparse.Namespace, extras: list[str], cliMain: t.Callable[[], None]) -> None:
    """Dispatch `bikeshed profile` CLI options to run profiling and emit requested reports."""
    syntheticSize = getattr(options, "syntheticSize", None)
    saveSynthetic = getattr(options, "saveSynthetic", None)
    isTestMode = bool(
        getattr(options, "profileTest", False) or getattr(options, "testFilters", None),
    )
    isCommandMode = bool(getattr(options, "command", None))

    if saveSynthetic is not None and syntheticSize is None:
        m.die("--save-synthetic can only be used together with --synthetic.")
        sys.exit(1)

    if syntheticSize is not None:
        if isCommandMode or isTestMode:
            m.die("--synthetic cannot be combined with --test, --filter, --file, --folder, or --command.")
            sys.exit(1)
        if getattr(options, "infile", None):
            m.die("Cannot specify an input file together with --synthetic.")
            sys.exit(1)
        analysis = profileSynthetic(syntheticSize, options, extras)
    elif isCommandMode:
        analysis = profileCommand(options.command, options, cliMain)
    elif isTestMode:
        from .. import test  # noqa: PLC0415

        patterns = getattr(options, "testFilters", None) or None
        groups = test.TestGroup.ALL if patterns else (test.TestGroup.UNIT | test.TestGroup.MANUAL)
        filters = test.TestFilter(
            patterns=patterns,
            groups=groups,
            testDir=getattr(options, "testDir", None),
        )
        if not test.validateTestDir(filters):
            sys.exit(1)
        analysis = profileTest(filters, options)
    else:
        # Default: profile spec
        analysis = profileSpec(options, extras)

    # Save raw pstats if requested
    pstatsFile = getattr(options, "pstatsFile", None)
    if pstatsFile:
        analysis.stats.dump_stats(pstatsFile)
        m.say(f"Saved raw pstats to {pstatsFile}")

    # Generate and save SVG flamegraph if requested
    svgFile = getattr(options, "svgFile", None)
    if svgFile:
        svgContent = generateSvgFlamegraph(
            analysis,
        )
        with open(svgFile, "w", encoding="utf-8") as f:
            f.write(svgContent)
        m.say(f"Saved interactive SVG flamegraph to {svgFile}")

    # Generate and save HTML report if requested
    htmlFile = getattr(options, "htmlFile", None)
    if htmlFile:
        htmlContent = generateHtmlReport(analysis)
        with open(htmlFile, "w", encoding="utf-8") as f:
            f.write(htmlContent)
        m.say(f"Saved interactive HTML profile report to {htmlFile}")

    # JSON export
    jsonFile = getattr(options, "jsonFile", None)
    if jsonFile:
        jsonObj = exportJson(analysis)
        jsonStr = json.dumps(jsonObj, indent=2, ensure_ascii=False)
        if jsonFile == "-":
            with contextlib.suppress(BrokenPipeError):
                print(jsonStr)  # noqa: T201
            return
        with open(jsonFile, "w", encoding="utf-8") as f:
            f.write(jsonStr)
        m.say(f"Saved profile JSON to {jsonFile}")
        return

    # Print terminal report
    msgState = m.getState()
    if not msgState.silent and msgState.printOn != "nothing":
        printTerminalReport(
            analysis=analysis,
            sortBy=getattr(options, "sortBy", "cumtime"),
            limit=getattr(options, "limit", 20),
            showAll=getattr(options, "showAll", False),
            callersFunc=getattr(options, "callersFunc", None),
            calleesFunc=getattr(options, "calleesFunc", None),
        )
