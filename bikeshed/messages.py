from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import sys
from collections import Counter
from contextvars import ContextVar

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

_SMOOTH_PROGRESS_CHARS = "▏▎▍▌▋▊▉█▁▂▃▄▅▆▇⚠✗"


@dataclasses.dataclass
class MessageOptions:
    msg: str
    lineNum: int | str | None = None
    el: t.ElementT | None = None

    def die(self) -> None:
        getState().die(**dataclasses.asdict(self))

    def linkerror(self) -> None:
        getState().linkerror(**dataclasses.asdict(self))

    def lint(self) -> None:
        getState().lint(**dataclasses.asdict(self))

    def warn(self) -> None:
        getState().warn(**dataclasses.asdict(self))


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

    def wrappedOutput(self) -> bool:
        return self.printMode in ("json", "markup")

    def progressTheme(self, stream: t.Any = None) -> str:
        """Return `'smooth'` if `stream` (default `sys.stdout`) can encode its Unicode glyphs, else ASCII `'classic'`."""
        if self.asciiOnly:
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

    def p(self, msg: str | tuple[str, str]) -> None:
        if isinstance(msg, tuple):
            msg, ascii = msg
        else:
            ascii = msg.encode("ascii", "replace").decode()
        if self.asciiOnly:
            msg = ascii
        try:
            print(msg, file=self.fh)
        except UnicodeEncodeError:
            if ascii is not None:
                print(ascii, file=self.fh)
            else:
                warning = self.formatMessage(
                    "warning",
                    "Your console does not understand Unicode.\n  Messages may be slightly corrupted.",
                )
                if warning not in self.seenMessages:
                    print(warning, file=self.fh)
                    self.record("warning", warning)
                print(msg.encode("ascii", "xmlcharrefreplace"), file=self.fh)

    def printOpener(self) -> None:
        if self.printMode == "json":
            self.p("[")
        elif self.printMode == "markup":
            self.p("<bikeshed-output>")

    def printCloser(self) -> None:
        if self.closed:
            return
        self.closed = True

        if self.categoryCounts["success"] == 0 and self.categoryCounts["failure"] == 0:
            # If something closes without actually going through success()/failure() first,
            # insert a dummy success message.
            # (Partially just to record *something*, but also to make sure that, say, JSON
            #  formats properly wrt commas.)
            if self.printMode in ("json", "markup") and self.shouldPrint("success"):
                self.p(self.formatMessage("success", "Success"))

        if self.printMode == "json":
            self.p("]")
        elif self.printMode == "markup":
            self.p("</bikeshed-output>")

    def _emit(
        self,
        category: str,
        msgType: str,
        msg: str,
        el: t.ElementT | None = None,
        lineNum: str | int | None = None,
    ) -> None:
        resolvedLine = getLineNum(lineNum, el)
        formattedMsg = self.formatMessage(msgType, msg, lineNum=resolvedLine)
        if formattedMsg not in self.seenMessages:
            self.record(category, formattedMsg)
            if self.shouldPrint(category):
                self.p(formattedMsg)
        if self.shouldDie(category):
            self.errorAndExit()

    def die(self, msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
        self._emit("fatal", "fatal", msg, el=el, lineNum=lineNum)

    def linkerror(self, msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
        self._emit("link-error", "link", msg, el=el, lineNum=lineNum)

    def lint(self, msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
        self._emit("lint", "lint", msg, el=el, lineNum=lineNum)

    def warn(self, msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
        self._emit("warning", "warning", msg, el=el, lineNum=lineNum)

    def say(self, msg: str) -> None:
        if self.shouldPrint("message"):
            self.p(self.formatMessage("message", msg))

    def success(self, msg: str) -> None:
        if self.shouldPrint("success"):
            formattedMsg = self.formatMessage("success", msg)
            self.p(formattedMsg)
            self.record("success", formattedMsg)
            self.printCloser()

    def failure(self, msg: str) -> None:
        if self.shouldPrint("failure"):
            formattedMsg = self.formatMessage("failure", msg)
            self.p(formattedMsg)
            self.record("failure", formattedMsg)
            self.printCloser()

    def retroactivelyCheckErrorLevel(self, timing: str = "early") -> bool:
        for levelName, msgCount in self.categoryCounts.items():
            if msgCount > 0 and self.shouldDie(levelName, timing):
                self.errorAndExit()
        return True

    def printColor(self, text: str, color: str = "white", *styles: str) -> str:
        if self.printMode == "console":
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

    def formatMessage(self, type: str, text: str, lineNum: str | None = None) -> str | tuple[str, str]:
        if self.printMode == "markup":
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
        elif self.printMode == "json":
            msg = {"lineNum": lineNum, "messageType": type, "text": text}
            jsonText = "  " + json.dumps(msg, ensure_ascii=False)
            if type not in ("success", "failure"):
                jsonText += ", "
            return jsonText

        if type == "message":
            return text
        if type == "success":
            return (
                self.printColor(" ✔ ", "green", "invert") + " " + text,
                self.printColor("YAY", "green", "invert") + " " + text,
            )
        if type == "failure":
            return (
                self.printColor(" ✘ ", "red", "invert") + " " + text,
                self.printColor("ERR", "red", "invert") + " " + text,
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
        return (
            self.printColor(headingText + ":", color, "bold")  # pylint: disable=possibly-used-before-assignment
            + " "
            + text
        )

    def errorAndExit(self) -> t.NoReturn:
        self.failure("Did not generate, due to errors exceeding the allowed error level.")
        raise FatalBuildError


_DEFAULT_STATE: t.Final[MessagesState] = MessagesState()
_currentState: ContextVar[MessagesState] = ContextVar("bikeshed_messages", default=_DEFAULT_STATE)


def getState() -> MessagesState:
    """Return the active context-local `MessagesState`."""
    return _currentState.get()


def wrappedOutput() -> bool:
    return _currentState.get().wrappedOutput()


def progressTheme(stream: t.Any = None) -> str:
    """Return `'smooth'` if `stream` (default `sys.stdout`) can encode its Unicode glyphs, else ASCII `'classic'`."""
    return _currentState.get().progressTheme(stream)


def p(msg: str | tuple[str, str]) -> None:
    _currentState.get().p(msg)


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
    _currentState.get().printOpener()


def printCloser() -> None:
    _currentState.get().printCloser()


def die(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    _currentState.get().die(msg, el=el, lineNum=lineNum)


def linkerror(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    _currentState.get().linkerror(msg, el=el, lineNum=lineNum)


def lint(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    _currentState.get().lint(msg, el=el, lineNum=lineNum)


def warn(msg: str, el: t.ElementT | None = None, lineNum: str | int | None = None) -> None:
    _currentState.get().warn(msg, el=el, lineNum=lineNum)


def say(msg: str) -> None:
    _currentState.get().say(msg)


def success(msg: str) -> None:
    _currentState.get().success(msg)


def failure(msg: str) -> None:
    _currentState.get().failure(msg)


def retroactivelyCheckErrorLevel(timing: str = "early") -> bool:
    return _currentState.get().retroactivelyCheckErrorLevel(timing=timing)


def printColor(text: str, color: str = "white", *styles: str) -> str:
    return _currentState.get().printColor(text, color, *styles)


def formatMessage(type: str, text: str, lineNum: str | None = None) -> str | tuple[str, str]:
    return _currentState.get().formatMessage(type, text, lineNum=lineNum)


class FatalBuildError(Exception):
    """Raised when recorded diagnostics exceed the configured error threshold (`dieOn` / `dieWhen`)."""

    def __init__(self, exitCode: int = 2) -> None:
        super().__init__("Did not generate, due to errors exceeding the allowed error level.")
        self.exitCode = exitCode


def errorAndExit() -> t.NoReturn:
    _currentState.get().errorAndExit()


@contextlib.contextmanager
def usingMessageState(newState: MessagesState) -> t.Iterator[MessagesState]:
    """Activate `newState` for this context, yielding the previous state and restoring it on exit."""
    oldState = _currentState.get()
    token = _currentState.set(newState)
    try:
        yield oldState
    finally:
        _currentState.reset(token)


@contextlib.contextmanager
def newMessageState(
    fh: str | t.TextIO,
    **kwargs: t.Any,
) -> t.Iterator[MessagesState]:
    """
    Temporarily activate a copy of the active `MessagesState` writing to `fh` (opening/closing it if
    `fh` is a file path), restoring the previous state on exit. Yields the previous `MessagesState`.
    """
    fhIsTemporary = isinstance(fh, str)
    openedFh: t.TextIO = open(fh, "w", encoding="utf-8") if isinstance(fh, str) else fh
    try:
        with usingMessageState(_currentState.get().replace(fh=openedFh, **kwargs)) as oldState:
            yield oldState
    finally:
        if fhIsTemporary:
            openedFh.close()


@contextlib.contextmanager
def messagesSilent() -> t.Iterator[t.TextIO]:
    with open(os.devnull, "w", encoding="utf-8") as fh, usingMessageState(_currentState.get().replace(fh=fh)):
        yield fh
