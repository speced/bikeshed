"""Command-line argument parser builder (`createParser`) for Bikeshed."""

from __future__ import annotations

import argparse

from .. import messages as m
from ..update.mode import UpdateMode

# (version string for `--version`, formatted prefix for CLI help description)
type _VersionInfo = tuple[str, str]


def _readLivePyprojectVersion(repoRoot: str) -> str | None:
    """Read static `[project].version` from `pyproject.toml` in an editable checkout, if available."""
    import os  # noqa: PLC0415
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


def _readVersion() -> _VersionInfo:
    """Read Bikeshed's semver (plus dev/git suffix for non-PyPI installs) for `--version` and help descriptions."""
    import importlib.metadata  # noqa: PLC0415
    import json  # noqa: PLC0415

    try:
        dist = importlib.metadata.distribution("bikeshed")
    except importlib.metadata.PackageNotFoundError:
        return "???", ""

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
                import os  # noqa: PLC0415

                from .. import config, repository  # noqa: PLC0415

                repoRoot = os.path.dirname(config.scriptPath())
                if liveVersion := _readLivePyprojectVersion(repoRoot):
                    semver = liveVersion
                semver += "-dev"
                if headRev := repository.getGitHeadRevision(config.scriptPath()):
                    semver += f"+{headRev[:7]}"
            elif isinstance(vcsInfo, dict) and isinstance(commitId := vcsInfo.get("commit_id"), str) and commitId:
                semver += f"+git.{commitId[:7]}"
    return semver, f"Bikeshed v{semver}: "


def createParser() -> argparse.ArgumentParser:
    """Build and return Bikeshed's top-level `ArgumentParser` and all subcommand parsers."""
    semver, semverText = _readVersion()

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
        "--no-config",
        dest="noConfig",
        action="store_true",
        help="Ignores Bikeshed's per-user configuration directory (override location with the BIKESHED_CONFIG_DIR environment variable).",
    )
    argparser.add_argument(
        "--allow-nonlocal-files",
        dest="allowNonlocalFiles",
        action="store_true",
        help="Allows Bikeshed to see/include files from folders higher than the one your source document is in.",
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
    specParser.add_argument(
        "--testing",
        dest="testing",
        action="store_true",
        help="Run in deterministic golden-test mode (readonly spec-data, test metadata defaults, pinned `Date: now`, and raw plain diagnostics without summary output).",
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
        help="Update supporting spec-data files in Bikeshed's data directory (override with the BIKESHED_DATA_DIR environment variable).",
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
    sourceParser.add_argument(
        "--dom-tree",
        dest="domTree",
        action="store_true",
        help="Converts `dom-tree` datablocks into canonical Unicode box-drawing characters and whitespace symbols.",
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
    testParser.add_argument(
        "--binary",
        dest="binary",
        default=None,
        metavar="PATH",
        help="Run spec golden tests black-box against an external Bikeshed-compatible executable (invoked as `<binary> --no-update --print=plain spec --testing [extras...] <infile> <outfile>`).",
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

    translateParser = subparsers.add_parser(
        "translate",
        help="Extract, initialize, merge, or compile GNU gettext translation catalogs.",
        epilog="If no options are specified, extracts messages.pot, merges existing .po catalogs, and compiles .mo files.",
    )
    translateParser.add_argument(
        "--extract",
        action="store_true",
        help="Extract translatable Python strings into bikeshed/translate/messages.pot via xgettext.",
    )
    translateParser.add_argument(
        "--init",
        dest="initLang",
        default=None,
        metavar="LANG",
        help="Initialize a new locale .po catalog (e.g. 'ja' or 'zh-Hans') via msginit.",
    )
    translateParser.add_argument(
        "--merge",
        action="store_true",
        help="Merge updated messages.pot strings into existing locale .po catalogs via msgmerge.",
    )
    translateParser.add_argument(
        "--compile",
        dest="compileMo",
        action="store_true",
        help="Compile existing locale .po catalogs into binary .mo files via msgfmt.",
    )

    wptParser = subparsers.add_parser("wpt", help="Tools for writing Web Platform Tests.")
    wptParser.add_argument(
        "--template",
        default=False,
        action="store_true",
        help="Outputs a skeleton WPT file for you to start with.",
    )
    wptParser.add_argument("outfile", nargs="?", default=None, help="Path to the output file.")

    return argparser
