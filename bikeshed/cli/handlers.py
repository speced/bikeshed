"""Subcommand handlers (`handle*`) invoked by Bikeshed's CLI entrypoint."""

from __future__ import annotations

import argparse
import contextlib
import sys

from .. import config, t
from .. import messages as m


def handleUpdate(options: argparse.Namespace) -> None:
    """Execute `bikeshed update` to refresh local spec-data files."""
    from .. import update

    update.update(
        anchors=options.anchors,
        backrefs=options.backrefs,
        biblio=options.biblio,
        boilerplate=options.boilerplate,
        caniuse=options.caniuse,
        mdn=options.mdn,
        linkDefaults=options.linkDefaults,
        languages=options.languages,
        wpt=options.wpt,
        dryRun=options.dryRun,
        updateMode=options.updateMode,
    )


def handleSpec(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed spec` to compile a specification document."""
    import gc
    import io

    from .. import metadata, retrieve
    from ..Spec import BuildOptions, Spec

    testing = options.testing
    fileRequester = retrieve.DataFileRequester(fileType="readonly") if testing else None
    currentState = m.getState()
    if testing and isinstance(currentState.fh, io.TextIOWrapper):
        currentState.fh.reconfigure(encoding="utf-8", newline="\n")
    stateCtx: contextlib.AbstractContextManager[t.Any] = (
        m.usingMessageState(currentState.replace(dieOn="nothing"))
        if testing and options.errorLevel is None
        else contextlib.nullcontext()
    )

    # Avoid ~50ms of cyclic GC pauses during one-shot builds; `Spec.__exit__` breaks DOM/Spec cycles.
    gcWasEnabled = gc.isenabled()
    gc.disable()
    try:
        with (
            stateCtx,
            Spec(
                inputFilename=options.infile,
                fileRequester=fileRequester,
                debug=options.debug,
                debugPrint=options.debugPrint,
                token=options.ghToken,
                lineNumbers=options.lineNumbers,
                testing=testing,
                buildOptions=BuildOptions.fromCliOptions(options),
            ) as doc,
        ):
            if not doc.valid:
                m.die("Spec is in an invalid state; exitting.")
                return
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            if options.errorLevel:
                doc.mdCommandLine.addData("Die On", options.errorLevel)
            if options.errorTiming and not testing:
                doc.mdCommandLine.addData("Die When", options.errorTiming)
            if options.byos:
                doc.mdCommandLine.addData("Group", "byos")
            if testing:
                doc.applyTestMetadata()
            doc.preprocess()
            if testing:
                rendered = doc.serialize()
                if rendered is None:
                    m.die("Serialization failed.")
                    sys.exit(1)
                if not doc.buildOptions.dryRun:
                    outputFilename = doc.fixMissingOutputFilename(options.outfile)
                    if outputFilename == "-":
                        sys.stdout.write(rendered)
                    else:
                        with open(outputFilename, "w", encoding="utf-8", newline="\n") as fh:
                            fh.write(rendered)
            else:
                doc.finish(outputFilename=options.outfile)
    finally:
        if gcWasEnabled:
            gc.enable()


def handleEchidna(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed echidna` to build and publish a spec via W3C Echidna."""
    from .. import metadata, publish
    from ..Spec import BuildOptions, Spec

    with Spec(
        inputFilename=options.infile,
        token=options.ghToken,
        buildOptions=BuildOptions.fromCliOptions(options),
    ) as doc:
        if not doc.valid:
            m.die("Spec is in an invalid state; exitting.")
            return
        doc.mdCommandLine = metadata.fromCommandLine(extras)
        doc.mdCommandLine.addData("Prepare For TR", "yes")
        doc.preprocess()
        addDirs = [] if options.selfContained else options.additionalDirectories
        if options.justTar:
            tarBytes = publish.prepareTar(doc, additionalDirectories=addDirs)
            sys.stdout.buffer.write(tarBytes)
        else:
            publish.publishEchidna(
                doc,
                username=options.un,
                password=options.pw,
                decision=options.decision,
                additionalDirectories=addDirs,
                cc=options.cc,
                editorial=options.editorial,
                timeout=options.timeout,
            )


def handleWatch(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed watch` to rebuild a spec whenever source files change."""
    from .. import metadata
    from ..Spec import BuildOptions, Spec

    with Spec(
        inputFilename=options.infile,
        token=options.ghToken,
        buildOptions=BuildOptions.fromCliOptions(options),
    ) as doc:
        if not doc.valid:
            m.die("Spec is in an invalid state; exitting.")
            return
        doc.mdCommandLine = metadata.fromCommandLine(extras)
        if options.byos:
            doc.mdCommandLine.addData("Group", "byos")
        doc.watch(outputFilename=options.outfile)


def handleServe(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed serve` to watch and serve a spec over HTTP."""
    from .. import metadata
    from ..Spec import BuildOptions, Spec

    with Spec(
        inputFilename=options.infile,
        token=options.ghToken,
        buildOptions=BuildOptions.fromCliOptions(options),
    ) as doc:
        if not doc.valid:
            m.die("Spec is in an invalid state; exitting.")
            return
        doc.mdCommandLine = metadata.fromCommandLine(extras)
        # Can't have an error killing the watcher
        doc.mdCommandLine.addData("Die On", "nothing")
        if options.byos:
            doc.mdCommandLine.addData("Group", "byos")
        doc.watch(outputFilename=options.outfile, port=int(options.port))


def handleDebug(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed debug` commands for inspecting exports or metadata, or refreshing data."""
    from .. import metadata
    from ..Spec import BuildOptions, Spec

    baseState = m.getState()
    if options.printExports:
        with (
            m.usingMessageState(baseState.replace(dieOn="nothing", printOn="fatal")),
            Spec(inputFilename=options.infile, buildOptions=BuildOptions.fromCliOptions(options)) as doc,
        ):
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            doc.printTargets()
    elif options.refreshData:
        from .. import update

        with m.usingMessageState(baseState.replace(dieOn="nothing", printOn="everything")):
            update.updateReadonlyDataFiles()
            m.warn("Don't forget to bump the version number!")
    elif options.printMetadata:
        import json

        from .. import printjson

        with (
            m.usingMessageState(baseState.replace(dieOn="nothing", printOn="fatal")),
            Spec(inputFilename=options.infile, buildOptions=BuildOptions.fromCliOptions(options)) as doc,
        ):
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            md = {
                "defaults.include": doc.mdDefaults.allData if doc.mdDefaults else [],
                "computed-metadata.include": doc.mdOverridingDefaults.allData if doc.mdOverridingDefaults else [],
                "document": doc.mdDocument.allData if doc.mdDocument else [],
                "command-line": doc.mdCommandLine.allData,
            }
            print(json.dumps(md, indent=2, default=printjson.getjson, ensure_ascii=False))  # noqa: T201


def handleRefs(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed refs` to query Bikeshed's reference database."""
    import json

    from .. import datablocks, metadata, printjson
    from ..refs import ReferenceManager
    from ..Spec import BuildOptions, Spec

    with (
        m.usingMessageState(m.getState().replace(dieOn="nothing", printOn="nothing")),
        Spec(inputFilename=options.infile, buildOptions=BuildOptions.fromCliOptions(options)) as doc,
    ):
        standaloneRm: ReferenceManager | None = None
        try:
            if doc.valid:
                doc.mdCommandLine = metadata.fromCommandLine(extras)
                doc.preprocess()
                rm = doc.refs
            else:
                standaloneRm = ReferenceManager()
                standaloneRm.initializeRefs(datablocks=datablocks)
                rm = standaloneRm
            refs = rm.queryAllRefs(
                text=options.text,
                linkFor=options.linkFor,
                linkType=options.linkType,
                status=options.status,
                spec=options.spec,
                latestOnly=options.latestOnly,
                exact=options.exact,
            )
            if m.getState().printMode == "json":
                dumped = json.dumps(refs, indent=2, default=printjson.getjson, ensure_ascii=False)
                dumped = dumped[1:]  # Remove the opening [ since that's printed by printOpener()
                m.p(dumped)  # Go straight to m.p() so no formatting happens.
                sys.exit(0)  # Exit early so printCloser() doesn't run
            else:
                with m.usingMessageState(m.getState().replace(printOn="everything")):
                    m.say(printjson.printjson(refs))
        finally:
            if standaloneRm is not None:
                standaloneRm.close()


def handleIssuesList(options: argparse.Namespace) -> None:
    """Execute `bikeshed issues-list` to render a plain-text issues file to HTML."""
    from .. import issuelist

    if options.printTemplate:
        issuelist.printHelpMessage()
    else:
        success = issuelist.printIssueList(options.infile, options.outfile)
        if not success:
            m.failure("An error prevented the issues list from being generated.")


def handleSource(options: argparse.Namespace) -> None:
    """Execute `bikeshed source` to format Big Text comments and/or `dom-tree` datablocks."""
    from ..fonts import rewrite

    runBigText = options.bigText
    runDomTree = options.domTree
    if not runBigText and not runDomTree:
        runBigText = True
        runDomTree = True

    lines, inputFilename = rewrite.getInputLines(options.infile)
    if not inputFilename:
        return

    if runBigText:
        import kdl

        from .. import fonts

        try:
            fontPath = config.scriptPath("fonts", "smallblocks.bsfont")
            font = fonts.Font.fromPath(fontPath)
            lines = rewrite.replaceCommentsInLines(font, lines)
        except (OSError, ValueError, kdl.ParseError) as e:
            m.die(f"Error trying to embiggen text:\n{e}")
            return

    if runDomTree:
        from ..datablocks.domtree import replaceDomTreesInText

        lines = replaceDomTreesInText("".join(lines)).splitlines(keepends=True)

    rewrite.writeOutputLines(options.outfile, inputFilename, lines)


def handleOutline(options: argparse.Namespace) -> None:
    """Execute `bikeshed outline` to print a document's heading outline."""
    from .. import outline
    from ..Spec import BuildOptions, Spec

    with Spec(inputFilename=options.infile, buildOptions=BuildOptions.fromCliOptions(options)) as doc:
        if not doc.valid:
            return
        with m.messagesSilent() as _:
            doc.preprocess()
        m.say(outline.printOutline(doc))


def handleTest(options: argparse.Namespace, extras: list[str]) -> None:
    """Execute `bikeshed test` to run or rebase unit, manual, and integration tests."""
    from .. import metadata, test

    groups = test.TestGroup.NONE
    for name in options.groupNames:
        groups |= test.TestGroup[name]
    options.groups = groups
    filters = test.TestFilter.fromOptions(options)
    if options.rebase and options.binary:
        m.die("--binary cannot be used with --rebase.")
        sys.exit(1)
    if options.rebase and not (filters.groups & test.TestGroup.SPECS):
        m.die("--rebase cannot be used with only --unit.")
        sys.exit(1)
    if options.binary and not (filters.groups & test.TestGroup.SPECS):
        m.die("--binary cannot be used with only --unit.")
        sys.exit(1)
    if options.binary:
        import shutil

        if shutil.which(options.binary) is None:
            m.die(f"Could not find executable '{options.binary}'.")
            sys.exit(1)
    if not test.validateTestDir(filters):
        sys.exit(1)
    md = metadata.fromCommandLine(extras) if not options.binary else None
    with m.usingMessageState(m.getState().replace(dieOn="nothing")):
        if options.rebase:
            test.rebase(filters, md=md, profile=options.profile)
        else:
            result = test.run(filters, md=md, profile=options.profile, binary=options.binary, extraArgs=extras)
            sys.exit(0 if result else 1)


def handleProfile(options: argparse.Namespace, extras: list[str], *, cliMain: t.Callable[[], None]) -> None:
    """Execute `bikeshed profile` to profile a spec, test suite, or CLI command."""
    from .. import profiling

    profiling.handleProfileCli(options, extras, cliMain=cliMain)


def handleTemplate(options: argparse.Namespace) -> None:
    """Execute `bikeshed template` to output a starter `.bs` document."""
    from .. import template

    if not options.outfile:
        ret = template.getTemplate(options.variant)
        if ret:
            m.say(ret)
        else:
            m.failure("Could not generate a template.")
    else:
        with open(options.outfile, "w", encoding="utf-8") as fh:
            fh.write(template.getTemplate(options.variant) or "")


def handleTranslate(options: argparse.Namespace) -> None:
    """Execute `bikeshed translate` to maintain GNU gettext catalogs."""
    from ..translate import tools

    ok = tools.run(
        extract=options.extract,
        merge=options.merge,
        compileMo=options.compileMo,
        initLang=options.initLang,
    )
    if not ok:
        sys.exit(1)


def handleWpt(options: argparse.Namespace) -> None:
    """Execute `bikeshed wpt` to output a starter WPT template."""
    from .. import template

    if options.template:
        if not options.outfile:
            ret = template.getTemplate("wpt")
            if ret:
                m.say(ret)
            else:
                m.failure("Could not generate a template.")
        else:
            with open(options.outfile, "w", encoding="utf-8") as fh:
                fh.write(template.getTemplate("wpt") or "")
    else:
        m.failure("Unknown sub-option for `bikeshed wpt` (currently only --template is supported).")
