from __future__ import annotations

import argparse
import os
import sys

from . import config, constants
from . import messages as m
from .update.mode import UpdateMode


def main() -> None:
    # Hack around argparse's lack of optional subparsers
    if len(sys.argv) == 1:
        sys.argv.append("spec")

    try:
        with open(config.scriptPath("semver.txt"), encoding="utf-8") as fh:
            semver = fh.read().strip()
        try:
            with open(config.scriptPath("semver-dev.txt"), encoding="utf-8") as fh:
                devSegment = fh.read().strip()
                semver += "-" + devSegment
        except FileNotFoundError:
            pass
        semverText = f"Bikeshed v{semver}: "
    except FileNotFoundError:
        semver = "???"
        semverText = ""

    argparser = argparse.ArgumentParser(description=f"{semverText}Processes spec source files into valid HTML.")
    argparser.add_argument("--version", action="version", version=semver)
    argparser.add_argument(
        "-q",
        "--quiet",
        dest="quiet",
        action="count",
        default=0,
        help="Silences one level of message, least-important first.",
    )
    argparser.add_argument(
        "-s",
        "--silent",
        dest="silent",
        action="store_true",
        help="Shorthand for 'as many -q as you need to shut it up'",
    )
    argparser.add_argument(
        "-f",
        "--force",
        dest="errorLevel",
        action="store_const",
        const="nothing",
        help="Force the preprocessor to run to completion; fatal errors don't stop processing.",
    )
    argparser.add_argument(
        "-d",
        "--dry-run",
        dest="dryRun",
        action="store_true",
        help="Prevents the processor from actually saving anything to disk, but otherwise fully runs.",
    )
    argparser.add_argument(
        "-a",
        "--ascii-only",
        dest="asciiOnly",
        action="store_true",
        help="Force all Bikeshed messages to be ASCII-only.",
    )
    argparser.add_argument(
        "--print",
        dest="printMode",
        choices=m.PRINT_MODES,
        default=None,
        help="How Bikeshed formats its message output. Options are 'plain' (just text), 'console' (text with console color codes), 'markup' (XML), and 'json' (JSON stream). Defaults to 'console'.",
    )
    argparser.add_argument(
        "--die-on",
        dest="errorLevel",
        choices=list(m.MESSAGE_LEVELS.keys()),
        help="Determines what sorts of errors cause Bikeshed to die (refuse to generate an output document). Default is 'fatal'; the -f flag is a shorthand for 'nothing'",
    )
    argparser.add_argument(
        "--die-when",
        dest="errorTiming",
        choices=m.DEATH_TIMING,
        default="late",
        help="When a disallowed error should force Bikeshed to stop. 'early' causes it to stop immediately so you can deal with the first error; 'late' makes it process the entire document first and only stop at the end so you can see all the errors.",
    )
    argparser.add_argument(
        "--no-update",
        dest="skipUpdate",
        action="store_true",
        help="Skips checking if your data files are up-to-date.",
    )
    argparser.add_argument(
        "--allow-nonlocal-files",
        dest="allowNonlocalFiles",
        action="store_true",
        help="Allows Bikeshed to see/include files from folders higher than the one your source document is in.",
    )
    argparser.add_argument(
        "--allow-execute",
        dest="allowExecute",
        action="store_true",
        help="Allow some features to execute arbitrary code from outside the Bikeshed codebase.",
    )

    subparsers = argparser.add_subparsers(title="Subcommands", dest="subparserName")

    specParser = subparsers.add_parser("spec", help="Process a spec source file into a valid output file.")
    specParser.add_argument(
        "infile",
        nargs="?",
        default=None,
        help='Path to the source file: stdin ("-"), an https URL, a .bs or.src.html file, or a tar archive containing an index.bs file.',
    )
    specParser.add_argument(
        "outfile",
        nargs="?",
        default=None,
        help='Path to the output file: stdout ("-"), or a filename.',
    )
    specParser.add_argument(
        "--debug",
        dest="debug",
        action="store_true",
        help="Switches on some debugging tools. Don't use for production!",
    )
    specParser.add_argument(
        "--debug-print",
        dest="debugPrint",
        choices=["none", "parse-nodes", "parsed-html", "boilerplate", "datablocks", "final"],
        nargs="?",
        help="Debug tool to print various views of the document at different stages.",
    )
    specParser.add_argument(
        "--gh-token",
        dest="ghToken",
        nargs="?",
        help="GitHub access token. Useful to avoid API rate limits. Generate tokens: https://github.com/settings/tokens.",
    )
    specParser.add_argument(
        "--byos",
        dest="byos",
        action="store_true",
        help="Bring-Your-Own-Spec: turns off all the Bikeshed auto-niceties, so you can piecemeal its features into your existing doc instead. Experimental, let me know if things get crashy or weird.",
    )
    specParser.add_argument(
        "-l",
        "--line-numbers",
        dest="lineNumbers",
        action="store_true",
        help="Hacky support for outputting line numbers on all error messages. Disables output, as this is hacky and might mess up your source.",
    )

    echidnaParser = subparsers.add_parser(
        "echidna",
        help="Process a spec source file into a valid output file and publish it according to certain automatic protocols.",
    )
    echidnaParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    echidnaParser.add_argument("--u", dest="un", metavar="USERNAME", required=False, help="W3C username.")
    echidnaParser.add_argument("--p", dest="pw", metavar="PASSWORD", required=False, help="W3C password.")
    echidnaParser.add_argument(
        "--decision",
        dest="decision",
        metavar="URL",
        required=False,
        help="URL recording the decision to publish.",
    )
    echidnaParser.add_argument(
        "--gh-token",
        dest="ghToken",
        required=False,
        help="GitHub access token. Useful to avoid API rate limits. Generate tokens: https://github.com/settings/tokens.",
    )
    echidnaParser.add_argument(
        "--timeout",
        dest="timeout",
        metavar="SECONDS",
        required=False,
        default=3,
        type=float,
        help="The timeout for contacting the publication service (default 3s).",
    )
    echidnaParser.add_argument(
        "--editorial",
        dest="editorial",
        action="store_true",
        required=False,
        help="Flags update as editorial.",
    )
    echidnaParser.add_argument(
        "--cc",
        dest="cc",
        metavar="EMAIL",
        required=False,
        help="Comma-separated list of email addresses to ping with the publication status when complete.",
    )
    echidnaParser.add_argument(
        "--additional-directories",
        dest="additionalDirectories",
        required=False,
        nargs="*",
        help="Directories to bundle in the tar file. Defaults to examples/, diagrams/, and images/.",
    )
    echidnaParser.add_argument(
        "--self-contained",
        dest="selfContained",
        action="store_true",
        help="The spec is self-contained, do not bundle any extra directories in the tar file.",
    )
    echidnaParser.add_argument(
        "--just-tar",
        dest="justTar",
        action="store_true",
        help="Don't actually submit to the echidna service, instead just echo the prepared TAR file to stdout.",
    )

    watchParser = subparsers.add_parser(
        "watch",
        help="Process a spec source file into a valid output file, automatically rebuilding when it changes.",
    )
    watchParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    watchParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")
    watchParser.add_argument(
        "--gh-token",
        dest="ghToken",
        nargs="?",
        help="GitHub access token. Useful to avoid API rate limits. Generate tokens: https://github.com/settings/tokens.",
    )
    watchParser.add_argument(
        "--byos",
        dest="byos",
        action="store_true",
        help="Bring-Your-Own-Spec: turns off all the Bikeshed auto-niceties, so you can piecemeal its features into your existing doc instead. Experimental, let me know if things get crashy or weird.",
    )

    serveParser = subparsers.add_parser("serve", help="Identical to 'watch', but also serves the folder on localhost.")
    serveParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    serveParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")
    serveParser.add_argument(
        "--port",
        dest="port",
        nargs="?",
        default="8000",
        help="Specify the port to serve it over.",
    )
    serveParser.add_argument(
        "--localhost",
        dest="localhost",
        action="store_true",
        help="Only allow connections from localhost.",
    )
    serveParser.add_argument(
        "--gh-token",
        dest="ghToken",
        nargs="?",
        help="GitHub access token. Useful to avoid API rate limits. Generate tokens: https://github.com/settings/tokens.",
    )
    serveParser.add_argument(
        "--byos",
        dest="byos",
        action="store_true",
        help="Bring-Your-Own-Spec: turns off all the Bikeshed auto-niceties, so you can piecemeal its features into your existing doc instead. Experimental, let me know if things get crashy or weird.",
    )

    updateParser = subparsers.add_parser(
        "update",
        help="Update supporting files (those in /spec-data).",
        epilog="If no options are specified, everything is downloaded.",
    )
    updateModeGroup = updateParser.add_mutually_exclusive_group()
    updateModeGroup.add_argument(
        "--skip-manifest",
        dest="updateMode",
        action="store_const",
        const=UpdateMode.MANUAL,
        help="Forces Bikeshed to do a full update manually, rather than using the manifest to get the preprocessed update (which can be several minutes old).",
    )
    updateModeGroup.add_argument(
        "--force-manifest",
        dest="updateMode",
        action="store_const",
        const=UpdateMode.MANIFEST | UpdateMode.FORCE,
        help="Force a manifest-based update even if local manifest data is more recent than the remote manifest.",
    )
    updateModeGroup.set_defaults(
        updateMode=UpdateMode.BOTH,
    )
    updateParser.add_argument("--anchors", action="store_true", help="Download crossref anchor data.")
    updateParser.add_argument("--backrefs", action="store_true", help="Download link backref data.")
    updateParser.add_argument("--biblio", action="store_true", help="Download biblio data.")
    updateParser.add_argument("--boilerplate", action="store_true", help="Download boilerplate files.")
    updateParser.add_argument("--caniuse", action="store_true", help="Download Can I Use... data.")
    updateParser.add_argument("--mdn", action="store_true", help="Download MDN Spec Links... data.")
    updateParser.add_argument(
        "--link-defaults",
        dest="linkDefaults",
        action="store_true",
        help="Download link default data.",
    )
    updateParser.add_argument(
        "--languages",
        dest="languages",
        action="store_true",
        help="Download language/translation data.",
    )
    updateParser.add_argument(
        "--wpt",
        dest="wpt",
        action="store_true",
        help="Download web-platform-tests data.",
    )

    issueParser = subparsers.add_parser(
        "issues-list",
        help="Process a plain-text issues file into HTML. Call with no args to see an example input text.",
    )
    issueParser.add_argument(
        "-t",
        dest="printTemplate",
        action="store_true",
        help="Output example Issues List template.",
    )
    issueParser.add_argument("infile", nargs="?", default=None, help="Path to the plain-text issue file.")
    issueParser.add_argument(
        "outfile",
        nargs="?",
        default=None,
        help="Path to the output file. Default is file of the same name as input, with .html.",
    )

    debugParser = subparsers.add_parser("debug", help="Run various debugging commands.")
    debugParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    debugCommands = debugParser.add_mutually_exclusive_group(required=True)
    debugCommands.add_argument(
        "--print-exports",
        dest="printExports",
        action="store_true",
        help="Prints those terms that will be exported for cross-ref purposes.",
    )
    debugCommands.add_argument("--print", dest="code", help="Runs the specified code and prints it.")
    debugCommands.add_argument(
        "--print-json",
        dest="jsonCode",
        help="Runs the specified code and prints it as formatted JSON.",
    )
    debugCommands.add_argument(
        "--refresh-data",
        dest="refreshData",
        action="store_true",
        help="Clobbers the readonly data files with the mutable ones.",
    )
    debugCommands.add_argument(
        "--print-metadata",
        dest="printMetadata",
        action="store_true",
        help="Prints all the metadata parsed for the spec as JSON. Top-level keys are presented in increasing order of importance; second-level keys are in order of first appearance in each context.",
    )

    refParser = subparsers.add_parser("refs", help="Search Bikeshed's ref database.")
    refParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    refParser.add_argument("--text", dest="text", default=None)
    refParser.add_argument("--type", dest="linkType", default=None)
    refParser.add_argument("--for", dest="linkFor", default=None)
    refParser.add_argument("--spec", dest="spec", default=None)
    refParser.add_argument("--status", dest="status", default=None)
    refParser.add_argument(
        "--exact",
        dest="exact",
        action="store_true",
        help="Only search for the exact text provided; don't apply Bikeshed's automatic conjugation help for plurals/etc.",
    )
    refParser.add_argument(
        "--latest-only",
        dest="latestOnly",
        action="store_true",
        help="Apply Bikeshed's logic for only returning the latest version of a given ref when it exists in multiple levels of a spec.",
    )

    sourceParser = subparsers.add_parser("source", help="Tools for formatting the *source* document.")
    sourceParser.add_argument(
        "--big-text",
        dest="bigText",
        action="store_true",
        help="Finds HTML comments containing 'Big Text: foo' and turns them into comments containing 'foo' in big text.",
    )
    sourceParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")
    sourceParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")

    outlineParser = subparsers.add_parser("outline", help="Generates an outline for the spec.")
    outlineParser.add_argument("infile", nargs="?", default=None, help="Path to the source file.")

    testParser = subparsers.add_parser("test", help="Tools for running Bikeshed's testsuite.")
    testParser.add_argument(
        "--rebase",
        default=False,
        action="store_true",
        help="Rebase the specified files. (Defaults to rebasing all tests if no filters are specified.)",
    )
    # Store `TestGroup` flag names as strings here (resolved in `handleTest`) so `bikeshed.test`
    # stays lazy-loaded and off CLI startup (enforced by ruff TID253).
    testParser.add_argument(
        "--unit",
        dest="groupNames",
        action="append_const",
        const="UNIT",
        help="Include the Python unit tests in tests/unit/.",
    )
    testParser.add_argument(
        "--manual",
        dest="groupNames",
        action="append_const",
        const="MANUAL",
        help="Include the manually-written spec tests in tests/manual/.",
    )
    testParser.add_argument(
        "--integration",
        dest="groupNames",
        action="append_const",
        const="INTEGRATION",
        help="Include the real-world spec tests in tests/github/.",
    )
    testParser.add_argument(
        "--all",
        dest="groupNames",
        action="append_const",
        const="ALL",
        help="Run all test groups (unit, manual, and integration).",
    )
    testParser.set_defaults(groupNames=[])
    testParser.add_argument(
        "--filter",
        "--file",
        "--folder",
        dest="filters",
        default=None,
        nargs="+",
        action="extend",
        help="Only run tests whose folder, filename, or unit test name contains any of these substrings. (--file and --folder are legacy synonyms.)",
    )
    testParser.add_argument(
        "--profile",
        dest="profile",
        default=False,
        action="store_true",
        help="Time each test and print all tests and times at the end, sorted by longest-running test first.",
    )
    testParser.add_argument(
        "--test-dir",
        dest="testDir",
        default=None,
        help="Path to the tests directory. (Not needed if testing from an editable install.)",
    )

    profileParser = subparsers.add_parser(
        "profile",
        help="Profile Bikeshed performance: breakdown pipeline phases, function bottlenecks, and interactive flamegraphs.",
    )
    profileParser.add_argument(
        "infile",
        nargs="?",
        default=None,
        help="Path to the source file to profile. Defaults to finding a spec in the current directory.",
    )
    profileParser.add_argument(
        "outfile",
        nargs="?",
        default=None,
        help="Path to write the HTML output to (if saving spec output). By default profiling runs in dry-run mode.",
    )
    profileParser.add_argument(
        "--html",
        dest="htmlFile",
        default=None,
        metavar="PATH",
        help="Generate a self-contained interactive HTML profile report with flamegraph and function explorer.",
    )
    profileParser.add_argument(
        "--svg",
        dest="svgFile",
        default=None,
        metavar="PATH",
        help="Save a standalone interactive SVG flamegraph to the specified file.",
    )
    profileParser.add_argument(
        "--json",
        dest="jsonFile",
        nargs="?",
        const="-",
        default=None,
        metavar="PATH",
        help="Output profile statistics as JSON. Outputs to stdout if no path is given.",
    )
    profileParser.add_argument(
        "--pstats",
        dest="pstatsFile",
        default=None,
        metavar="PATH",
        help="Save raw Python pstats data to the specified file for inspection with snakeviz/tuna.",
    )
    profileParser.add_argument(
        "--sort",
        dest="sortBy",
        choices=["cumtime", "tottime", "calls", "name"],
        default="cumtime",
        help="Sort key for function tables in terminal output (default: cumtime).",
    )
    profileParser.add_argument(
        "-n",
        "--limit",
        dest="limit",
        type=int,
        default=20,
        help="Maximum number of functions to display in terminal tables (default: 20).",
    )
    profileParser.add_argument(
        "--all",
        dest="showAll",
        action="store_true",
        default=False,
        help="Show all functions in tables, not just internal Bikeshed code and top hotspots.",
    )
    profileParser.add_argument(
        "--callers",
        dest="callersFunc",
        nargs="?",
        const="",
        default=None,
        metavar="FUNC",
        help="Show callers for slowest functions (or specify a function name filter).",
    )
    profileParser.add_argument(
        "--callees",
        dest="calleesFunc",
        nargs="?",
        const="",
        default=None,
        metavar="FUNC",
        help="Show callees for slowest functions (or specify a function name filter).",
    )
    profileParser.add_argument(
        "--save-output",
        dest="saveOutput",
        action="store_true",
        default=False,
        help="Save the generated HTML spec output to disk (by default, profiling dry-runs without modifying output).",
    )
    profileParser.add_argument(
        "--test",
        dest="profileTest",
        action="store_true",
        default=False,
        help="Profile test runs instead of a spec.",
    )
    profileParser.add_argument(
        "--filter",
        "--file",
        "--folder",
        dest="testFilters",
        nargs="+",
        action="extend",
        default=None,
        help="When profiling tests, only run tests whose folder, filename, or unit test name contains any of these substrings. (--file and --folder are legacy synonyms.)",
    )
    profileParser.add_argument(
        "--command",
        dest="command",
        default=None,
        help="Profile another Bikeshed command string (e.g. 'test --filter 001').",
    )
    profileParser.add_argument(
        "--synthetic",
        dest="syntheticSize",
        nargs="?",
        const="200kb",
        default=None,
        metavar="SIZE",
        help="Generate and profile a synthetic Bikeshed spec of approximately SIZE (e.g. 500kb, 2MB, 100k; bare numbers are in KB; default: 200kb).",
    )
    profileParser.add_argument(
        "--save-synthetic",
        dest="saveSynthetic",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help="Save the generated synthetic .bs source document to PATH (default: synth-<size>.bs in the current directory) and its compiled HTML output (used with --synthetic).",
    )
    profileParser.add_argument(
        "--root",
        dest="root",
        default=None,
        metavar="ROOTFUNC",
        help="Prune the flamegraph/call tree to start with the specified root node.",
    )
    profileParser.add_argument(
        "--leaf",
        dest="leaf",
        default=None,
        metavar="LEAFFUNC",
        help="Prune the flamegraph/call tree to only show ancestors of the specified leaf node.",
    )

    templateParser = subparsers.add_parser("template", help="Outputs a skeleton .bs file for you to start with.")
    templateParser.add_argument(
        "variant",
        choices=["spec", "minimal", "test"],
        nargs="?",
        default="spec",
    )
    templateParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")

    wptParser = subparsers.add_parser("wpt", help="Tools for writing Web Platform Tests.")
    wptParser.add_argument(
        "--template",
        default=False,
        action="store_true",
        help="Outputs a skeleton WPT file for you to start with.",
    )
    wptParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")

    options, extras = argparser.parse_known_args()

    if options.silent:
        m.state.printOn = "nothing"
        m.state.silent = True
    else:
        m.state.printOn = m.MessagesState.categoryName(options.quiet)
    if options.errorLevel is not None:
        m.state.dieOn = options.errorLevel
    m.state.dieWhen = options.errorTiming
    m.state.asciiOnly = options.asciiOnly
    if options.printMode is None:
        if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
            m.state.printMode = "plain"
        else:
            m.state.printMode = "console"
    else:
        m.state.printMode = options.printMode
    constants.dryRun = options.dryRun
    constants.chroot = not options.allowNonlocalFiles
    constants.executeCode = options.allowExecute

    m.printOpener()

    if options.subparserName in ("spec", "echidna", "watch", "serve", "refs"):
        from . import update

        updateMode = UpdateMode.NONE if options.skipUpdate else UpdateMode.BOTH
        update.fixupDataFiles(updateMode=updateMode)
    if options.subparserName == "update":
        handleUpdate(options)
    elif options.subparserName == "spec":
        handleSpec(options, extras)
    elif options.subparserName == "echidna":
        handleEchidna(options, extras)
    elif options.subparserName == "watch":
        handleWatch(options, extras)
    elif options.subparserName == "serve":
        handleServe(options, extras)
    elif options.subparserName == "debug":
        handleDebug(options, extras)
    elif options.subparserName == "refs":
        handleRefs(options, extras)
    elif options.subparserName == "issues-list":
        handleIssuesList(options)
    elif options.subparserName == "source":
        handleSource(options)
    elif options.subparserName == "outline":
        handleOutline(options)
    elif options.subparserName == "test":
        handleTest(options, extras)
    elif options.subparserName == "profile":
        handleProfile(options, extras)
    elif options.subparserName == "template":
        handleTemplate(options)
    elif options.subparserName == "wpt":
        handleWpt(options)

    m.printCloser()


def handleUpdate(options: argparse.Namespace) -> None:
    from . import update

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
        dryRun=constants.dryRun,
        updateMode=options.updateMode,
    )


def handleSpec(options: argparse.Namespace, extras: list[str]) -> None:
    import gc

    from . import metadata
    from .Spec import Spec

    # Avoid ~50ms of cyclic GC pauses during one-shot builds; `Spec.__exit__` breaks DOM/Spec cycles.
    gcWasEnabled = gc.isenabled()
    gc.disable()
    try:
        with Spec(
            inputFilename=options.infile,
            debug=options.debug,
            debugPrint=options.debugPrint,
            token=options.ghToken,
            lineNumbers=options.lineNumbers,
        ) as doc:
            if not doc.valid:
                m.die("Spec is in an invalid state; exitting.")
                return
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            if options.errorLevel:
                doc.mdCommandLine.addData("Die On", options.errorLevel)
            if options.errorTiming:
                doc.mdCommandLine.addData("Die When", options.errorTiming)
            if options.byos:
                doc.mdCommandLine.addData("Group", "byos")
            doc.preprocess()
            doc.finish(outputFilename=options.outfile)
    finally:
        if gcWasEnabled:
            gc.enable()


def handleEchidna(options: argparse.Namespace, extras: list[str]) -> None:
    from . import metadata, publish
    from .Spec import Spec

    with Spec(inputFilename=options.infile, token=options.ghToken) as doc:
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
    from . import metadata
    from .Spec import Spec

    with Spec(inputFilename=options.infile, token=options.ghToken) as doc:
        if not doc.valid:
            m.die("Spec is in an invalid state; exitting.")
            return
        doc.mdCommandLine = metadata.fromCommandLine(extras)
        if options.byos:
            doc.mdCommandLine.addData("Group", "byos")
        doc.watch(outputFilename=options.outfile)


def handleServe(options: argparse.Namespace, extras: list[str]) -> None:
    from . import metadata
    from .Spec import Spec

    with Spec(inputFilename=options.infile, token=options.ghToken) as doc:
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
    from . import metadata
    from .Spec import Spec

    m.state.dieOn = "nothing"
    m.state.printOn = "fatal"
    if options.printExports:
        with Spec(inputFilename=options.infile) as doc:
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            doc.printTargets()
    elif options.jsonCode:
        with Spec(inputFilename=options.infile) as doc:
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            exec(f"print(config.printjson({options.jsonCode}))")
    elif options.code:
        with Spec(inputFilename=options.infile) as doc:
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            exec(f"print({options.code})")
    elif options.refreshData:
        from . import update

        m.state.printOn = "everything"
        update.updateReadonlyDataFiles()
        m.warn("Don't forget to bump the version number!")
    elif options.printMetadata:
        import json

        from . import printjson

        with Spec(inputFilename=options.infile) as doc:
            doc.mdCommandLine = metadata.fromCommandLine(extras)
            doc.preprocess()
            md = {
                "defaults.include": doc.mdDefaults.allData if doc.mdDefaults else [],
                "computed-metadata.include": doc.mdOverridingDefaults.allData if doc.mdOverridingDefaults else [],
                "document": doc.mdDocument.allData if doc.mdDocument else [],
                "command-line": doc.mdCommandLine.allData,
            }
            print(json.dumps(md, indent=2, default=printjson.getjson))  # noqa: T201


def handleRefs(options: argparse.Namespace, extras: list[str]) -> None:
    import json

    from . import datablocks, metadata, printjson
    from .refs import ReferenceManager
    from .Spec import Spec

    m.state.dieOn = "nothing"
    m.state.printOn = "nothing"
    with Spec(inputFilename=options.infile) as doc:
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
            if m.state.printMode == "json":
                dumped = json.dumps(refs, indent=2, default=printjson.getjson)
                dumped = dumped[1:]  # Remove the opening [ since that's printed by printOpener()
                m.p(dumped)  # Go straight to m.p() so no formatting happens.
                sys.exit(0)  # Exit early so printCloser() doesn't run
            else:
                m.state.printOn = "everything"
                m.say(printjson.printjson(refs))
        finally:
            if standaloneRm is not None:
                standaloneRm.close()


def handleIssuesList(options: argparse.Namespace) -> None:
    from . import issuelist

    if options.printTemplate:
        issuelist.printHelpMessage()
    else:
        success = issuelist.printIssueList(options.infile, options.outfile)
        if not success:
            m.failure("An error prevented the issues list from being generated.")


def handleSource(options: argparse.Namespace) -> None:
    from . import fonts

    try:
        fontPath = config.scriptPath("fonts", "smallblocks.bsfont")
        font = fonts.Font.fromPath(fontPath)
        fonts.replaceComments(font=font, inputFilename=options.infile, outputFilename=options.outfile)
    except Exception as e:
        m.die(f"Error trying to embiggen text:\n{e}")
        return


def handleOutline(options: argparse.Namespace) -> None:
    from . import outline
    from .Spec import Spec

    with Spec(inputFilename=options.infile) as doc:
        if not doc.valid:
            return
        with m.messagesSilent() as _:
            doc.preprocess()
        m.say(outline.printOutline(doc))


def handleTest(options: argparse.Namespace, extras: list[str]) -> None:
    from . import metadata, test

    groups = test.TestGroup.NONE
    for name in options.groupNames:
        groups |= test.TestGroup[name]
    options.groups = groups
    filters = test.TestFilter.fromOptions(options)
    if options.rebase and not (filters.groups & test.TestGroup.SPECS):
        m.die("--rebase cannot be used with only --unit.")
        sys.exit(1)
    md = metadata.fromCommandLine(extras)
    m.state.dieOn = "nothing"
    if options.rebase:
        test.rebase(filters, md=md, profile=options.profile)
    else:
        result = test.run(filters, md=md, profile=options.profile)
        sys.exit(0 if result else 1)


def handleProfile(options: argparse.Namespace, extras: list[str]) -> None:
    from . import profiling

    profiling.handleProfileCli(options, extras, cliMain=main)


def handleTemplate(options: argparse.Namespace) -> None:
    from . import template

    if not options.outfile:
        ret = template.getTemplate(options.variant)
        if ret:
            m.say(ret)
        else:
            m.failure("Could not generate a template.")
    else:
        with open(options.outfile, "w", encoding="utf-8") as fh:
            fh.write(template.getTemplate(options.variant) or "")


def handleWpt(options: argparse.Namespace) -> None:
    from . import template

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
