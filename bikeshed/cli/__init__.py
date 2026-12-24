"""Bikeshed CLI entrypoint, global option configuration, and subcommand dispatch."""

from __future__ import annotations

import os
import sys

from .. import messages as m
from ..update.mode import UpdateMode
from .handlers import (
    handleDebug,
    handleEchidna,
    handleIssuesList,
    handleOutline,
    handleProfile,
    handleRefs,
    handleServe,
    handleSource,
    handleSpec,
    handleTemplate,
    handleTest,
    handleTranslate,
    handleUpdate,
    handleWatch,
    handleWpt,
)
from .parser import createParser

__all__ = [
    "createParser",
    "handleDebug",
    "handleEchidna",
    "handleIssuesList",
    "handleOutline",
    "handleProfile",
    "handleRefs",
    "handleServe",
    "handleSource",
    "handleSpec",
    "handleTemplate",
    "handleTest",
    "handleTranslate",
    "handleUpdate",
    "handleWatch",
    "handleWpt",
    "main",
]


def main() -> None:
    """Parse CLI arguments, configure global message/runtime state, and dispatch to the requested subcommand."""
    # Hack around argparse's lack of optional subparsers
    if len(sys.argv) == 1:
        sys.argv.append("spec")

    argparser = createParser()
    options, extras = argparser.parse_known_args()

    currentState = m.getState()
    printOn: m.MessageLevel = "nothing" if options.silent else m.MessagesState.categoryName(options.quiet)
    dieOn: m.MessageLevel = options.errorLevel if options.errorLevel is not None else currentState.dieOn
    printMode: m.PrintMode
    if options.printMode is None:
        if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
            printMode = "plain"
        else:
            printMode = "console"
    else:
        printMode = options.printMode

    cliState = currentState.replace(
        printOn=printOn,
        silent=options.silent,
        dieOn=dieOn,
        dieWhen=options.errorTiming,
        asciiOnly=options.asciiOnly,
        printMode=printMode,
    )
    with m.usingMessageState(cliState):
        m.printOpener()

        try:
            if options.subparserName in ("spec", "echidna", "watch", "serve", "refs") and not (
                options.subparserName == "spec" and options.testing
            ):
                from .. import update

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
                handleProfile(options, extras, cliMain=main)
            elif options.subparserName == "template":
                handleTemplate(options)
            elif options.subparserName == "translate":
                handleTranslate(options)
            elif options.subparserName == "wpt":
                handleWpt(options)
        except m.FatalBuildError as err:
            sys.exit(err.exitCode)

        m.printCloser()
