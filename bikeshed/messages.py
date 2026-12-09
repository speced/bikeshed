from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import sys
from collections import Counter

from . import t

MESSAGE_LEVELS = {
    "everything": 0,
    "message": 1,
    "lint": 2,
    "warning": 3,
    "link-error": 4,
    "fatal": 5,
    "nothing": 6,
}

DEATH_TIMING = [
    "early",  # die as soon as the first disallowed error occurs
    "late",  # die at the end of processing
]

PRINT_MODES = [
    "plain",
    "console",
    "markup",
    "json",
]


@dataclasses.dataclass
class MessageOptions:
    msg: str
    lineNum: int | str | None = None
    el: t.ElementT | None = None

    def die(self) -> None:
        die(**dataclasses.asdict(self))

    def linkerror(self) -> None:
        linkerror(**dataclasses.asdict(self))

    def lint(self) -> None:
        lint(**dataclasses.asdict(self))

    def warn(self) -> None:
        warn(**dataclasses.asdict(self))


@dataclasses.dataclass()
class MessagesState:
    # What message category (or higher) to stop processing on
    dieOn: str = "fatal"
    # When to stop processing when an error that trips failure happens
    dieWhen: str = "late"
    # What message category (or higher) to print
    printOn: str = "everything"
    # Suppress *all* categories, *plus* the final success/fail message
    silent: bool = False
    printMode: str = "console"
    asciiOnly: bool = False
    fh: t.TextIO = sys.stdout
    seenMessages: set[str | tuple[str, str]] = dataclasses.field(default_factory=set)
    categoryCounts: Counter[str] = dataclasses.field(default_factory=Counter)
    closed: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.fh, io.TextIOWrapper):
            self.fh.reconfigure(encoding="utf-8")

    def record(self, category: str, message: str | tuple[str, str]) -> None:
        self.categoryCounts[category] += 1
        self.seenMessages.add(message)

    def replace(self, **kwargs: t.Any) -> MessagesState:
        return dataclasses.replace(self, seenMessages=set(), categoryCounts=Counter(), **kwargs)

    def shouldDie(self, category: str, timing: str = "early") -> bool:
        if self.dieWhen == "never":
            return False
        if self.dieWhen == "late" and timing == "early":
            return False
        deathLevel = MESSAGE_LEVELS[self.dieOn]
        queriedLevel = MESSAGE_LEVELS[category]
        return queriedLevel >= deathLevel

    def shouldPrint(self, category: str) -> bool:
        if self.silent:
            return False
        if category in ("success", "failure"):
            return True
        printLevel = MESSAGE_LEVELS[self.printOn]
        queriedLevel = MESSAGE_LEVELS[category]
        return queriedLevel >= printLevel

    @staticmethod
    def categoryName(categoryNum: int) -> str:
        assert categoryNum >= 0
        if categoryNum >= len(MESSAGE_LEVELS):
            return "nothing"
        return list(MESSAGE_LEVELS.keys())[categoryNum]


state = MessagesState()


def wrappedOutput() -> bool:
    return state.printMode in ("json", "markup")


_SMOOTH_PROGRESS_CHARS = "▏▎▍▌▋▊▉█▁▂▃▄▅▆▇⚠✗"


def progressTheme(stream: t.Any = None) -> str:
    """Return `'smooth'` if `stream` (default `sys.stdout`) can encode its Unicode glyphs, else ASCII `'classic'`."""
    if state.asciiOnly:
        return "classic"
    if stream is None:
        stream = sys.stdout
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return "smooth" if isinstance(stream, io.StringIO) else "classic"
    try:
        _SMOOTH_PROGRESS_CHARS.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return "classic"
    return "smooth"


def p(msg: str | tuple[str, str]) -> None:
    if isinstance(msg, tuple):
        msg, ascii = msg
    else:
        ascii = msg.encode("ascii", "replace").decode()
    if state.asciiOnly:
        msg = ascii
    try:
        print(msg, file=state.fh)
    except UnicodeEncodeError:
        if ascii is not None:
            print(ascii, file=state.fh)
        else:
            warning = formatMessage(
                "warning",
                "Your console does not understand Unicode.\n  Messages may be slightly corrupted.",
            )
            if warning not in state.seenMessages:
                print(warning, file=state.fh)
                state.record("warning", warning)
            print(msg.encode("ascii", "xmlcharrefreplace"), file=state.fh)


def getLineNum(lineNum: str | int | t.ElementT | None = None, el: t.ElementT | None = None) -> str | None:
    if isinstance(lineNum, str):
        return lineNum
    elif isinstance(lineNum, int):
        return str(lineNum)
    elif lineNum is not None:
        return getLineNum(el=lineNum)
    elif el is not None and el.lineNumber:
        s = el.lineNumber
        context = el.parseContext
        if context and not s.endswith(context):
            s += " of " + context
        return s
    elif el is not None:
        return getApproxLineNumber(el)
    return None


def getApproxLineNumber(el: t.ElementT) -> str | None:
    if el.lineNumber:
        s = el.lineNumber
        context = el.parseContext
        if context and not s.endswith(context):
            s += " of " + context
        if s and s[0].isdigit():
            s = "~" + s
        return s
    parentEl = el.parent
    if parentEl is not None:
        return getApproxLineNumber(parentEl)
    else:
        return None


def printOpener() -> None:
    if state.printMode == "json":
        p("[")
    elif state.printMode == "markup":
        p("<bikeshed-output>")
    else:
        pass


def printCloser() -> None:
    if state.closed:
        return
    state.closed = True

    if state.categoryCounts["success"] == 0 and state.categoryCounts["failure"] == 0:
        # If something closes without actually going through success()/failure() first,
        # insert a dummy success message.
        # (Partially just to record *something*, but also to make sure that, say, JSON
        #  formats properly wrt commas.)
        if state.printMode in ("json", "markup") and state.shouldPrint("success"):
            p(formatMessage("success", "Success"))

    if state.printMode == "json":
        p("]")
    elif state.printMode == "markup":
        p("</bikeshed-output>")
    else:
        pass


def die(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    lineNum = getLineNum(lineNum, el)
    formattedMsg = formatMessage("fatal", msg, lineNum=lineNum)
    if formattedMsg not in state.seenMessages:
        state.record("fatal", formattedMsg)
        if state.shouldPrint("fatal"):
            p(formattedMsg)
    if state.shouldDie("fatal"):
        errorAndExit()


def linkerror(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    lineNum = getLineNum(lineNum, el)
    formattedMsg = formatMessage("link", msg, lineNum=lineNum)
    if formattedMsg not in state.seenMessages:
        state.record("link-error", formattedMsg)
        if state.shouldPrint("link-error"):
            p(formattedMsg)
    if state.shouldDie("link-error"):
        errorAndExit()


def lint(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    lineNum = getLineNum(lineNum, el)
    formattedMsg = formatMessage("lint", msg, lineNum=lineNum)
    if formattedMsg not in state.seenMessages:
        state.record("lint", formattedMsg)
        if state.shouldPrint("lint"):
            p(formattedMsg)
    if state.shouldDie("lint"):
        errorAndExit()


def warn(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    lineNum = getLineNum(lineNum, el)
    formattedMsg = formatMessage("warning", msg, lineNum=lineNum)
    if formattedMsg not in state.seenMessages:
        state.record("warning", formattedMsg)
        if state.shouldPrint("warning"):
            p(formattedMsg)
    if state.shouldDie("warning"):
        errorAndExit()


def say(msg: str) -> None:
    if state.shouldPrint("message"):
        p(formatMessage("message", msg))


def success(msg: str) -> None:
    if state.shouldPrint("success"):
        formattedMsg = formatMessage("success", msg)
        p(formattedMsg)
        state.record("success", formattedMsg)
        printCloser()


def failure(msg: str) -> None:
    if state.shouldPrint("failure"):
        formattedMsg = formatMessage("failure", msg)
        p(formattedMsg)
        state.record("failure", formattedMsg)
        printCloser()


def retroactivelyCheckErrorLevel(level: str | None = None, timing: str = "early") -> bool:
    if level is None:
        level = state.dieOn
    for levelName, msgCount in state.categoryCounts.items():
        if msgCount > 0 and state.shouldDie(levelName, timing):
            errorAndExit()
    return True


def printColor(text: str, color: str = "white", *styles: str) -> str:
    if state.printMode == "console":
        colorsConverter = {
            "black": 30,
            "red": 31,
            "green": 32,
            "yellow": 33,
            "blue": 34,
            "magenta": 35,
            "cyan": 36,
            "light gray": 37,
            "dark gray": 90,
            "light red": 91,
            "light green": 92,
            "light yellow": 93,
            "light blue": 94,
            "light magenta": 95,
            "light cyan": 96,
            "white": 97,
        }
        stylesConverter = {
            "normal": 0,
            "bold": 1,
            "bright": 1,
            "dim": 2,
            "underline": 4,
            "underlined": 4,
            "blink": 5,
            "reverse": 7,
            "invert": 7,
            "hidden": 8,
        }

        colorNum = colorsConverter[color.lower()]
        styleNum = ";".join(str(stylesConverter[style.lower()]) for style in styles)
        return f"\033[{styleNum};{colorNum}m{text}\033[0m"
    return text


def formatMessage(type: str, text: str, lineNum: str | None = None) -> str | tuple[str, str]:
    if state.printMode == "markup":
        text = text.replace("<", "&lt;")
        if type == "fatal":
            return f"  <fatal>{text}</fatal>"
        if type == "link":
            return f"  <linkerror>{text}</linkerror>"
        if type == "lint":
            return f"  <lint>{text}</lint>"
        if type == "warning":
            return f"  <warning>{text}</warning>"
        if type == "message":
            return f"  <message>{text}</message>"
        if type == "success":
            return f"  <final-success>{text}</final-success>"
        if type == "failure":
            return f"  <final-failure>{text}</final-failure>"
    elif state.printMode == "json":
        msg = {"lineNum": lineNum, "messageType": type, "text": text}
        jsonText = "  " + json.dumps(msg, ensure_ascii=False)
        if type not in ("success", "failure"):
            jsonText += ", "
        return jsonText

    if type == "message":
        return text
    if type == "success":
        return (
            printColor(" ✔ ", "green", "invert") + " " + text,
            printColor("YAY", "green", "invert") + " " + text,
        )
    if type == "failure":
        return (
            printColor(" ✘ ", "red", "invert") + " " + text,
            printColor("ERR", "red", "invert") + " " + text,
        )
    if type == "fatal":
        headingText = "FATAL ERROR"
        color = "red"
    elif type == "link":
        headingText = "LINK ERROR"
        color = "yellow"
    elif type == "lint":
        headingText = "LINT"
        color = "yellow"
    elif type == "warning":
        headingText = "WARNING"
        color = "light cyan"
    if lineNum:
        if lineNum[0] == "~" or lineNum[0].isdigit():
            headingText = f"LINE {lineNum}"
        else:
            headingText = f"ERROR IN {lineNum}"
    return printColor(headingText + ":", color, "bold") + " " + text  # pylint: disable=possibly-used-before-assignment


class FatalBuildError(Exception):
    """Raised when recorded diagnostics exceed the configured error threshold (`dieOn` / `dieWhen`)."""

    def __init__(self, exitCode: int = 2) -> None:
        super().__init__("Did not generate, due to errors exceeding the allowed error level.")
        self.exitCode = exitCode


def errorAndExit() -> t.NoReturn:
    failure("Did not generate, due to errors exceeding the allowed error level.")
    raise FatalBuildError


@contextlib.contextmanager
def usingMessageState(newState: MessagesState) -> t.Generator[MessagesState, None, None]:
    """Temporarily replace `messages.state` with `newState`, yielding the previous state and restoring it on exit."""
    global state
    oldState = state
    state = newState
    try:
        yield oldState
    finally:
        state = oldState


@contextlib.contextmanager
def newMessageState(
    fh: str | t.TextIO,
    **kwargs: t.Any,
) -> t.Generator[MessagesState, None, None]:
    """
    Temporarily swap global `messages.state` with a copy writing to `fh` (opening/closing it if
    `fh` is a file path), restoring the previous state on exit. Yields the previous `MessagesState`.
    """
    fhIsTemporary = isinstance(fh, str)
    openedFh: t.TextIO = open(fh, "w", encoding="utf-8") if isinstance(fh, str) else fh
    global state
    oldState = state
    try:
        state = oldState.replace(fh=openedFh, **kwargs)
        yield oldState
    finally:
        state = oldState
        if fhIsTemporary:
            openedFh.close()


@contextlib.contextmanager
def messagesSilent() -> t.Generator[t.TextIO, None, None]:
    fh = open(os.devnull, "w", encoding="utf-8")
    global state
    oldState = state
    state = oldState.replace(fh=fh)
    try:
        yield fh
    finally:
        state = oldState
        fh.close()
