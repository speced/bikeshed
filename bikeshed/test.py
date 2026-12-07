from __future__ import annotations

import contextlib
import dataclasses
import difflib
import enum
import http.client
import io
import os
import re
import time
import unittest

import kdl
from alive_progress import alive_bar

from . import config, metadata, retrieve, t
from . import messages as m
from .Spec import Spec

if t.TYPE_CHECKING:
    import argparse


def defaultTestDir() -> str:
    installedTests = os.path.abspath(os.path.join(config.scriptPath(), "..", "tests"))
    if os.path.isdir(installedTests):
        return installedTests
    return os.path.abspath("tests")


TEST_FILE_EXTENSIONS = (".bs", ".tar")


class TestTiming(t.NamedTuple):
    elapsed: float
    testName: str


class UnitTestResult(t.NamedTuple):
    passed: bool
    testsRun: int


@dataclasses.dataclass
class TestMetadata:
    networkTests: list[str] = dataclasses.field(default_factory=list)

    @staticmethod
    def fromTestDir(testDir: str | None = None) -> TestMetadata:
        path = os.path.join(testDir or defaultTestDir(), "metadata.kdl")
        with open(path, encoding="utf-8") as fh:
            data = fh.read()
        return TestMetadata.fromKdlStr(data)

    @staticmethod
    def fromKdlStr(data: str) -> TestMetadata:
        self = TestMetadata()
        kdlDoc = kdl.parse(data)
        for node in kdlDoc.getAll("network-tests"):
            for child in node.nodes:
                if child.name == "-" and child.args:
                    self.networkTests.append(str(child.args[0]).strip("/"))
                else:
                    self.networkTests.append(child.name.strip("/"))
        return self

    def isNetworkTest(self, testName: str) -> bool:
        normPath = "/".join(splitPath(testName))
        return any(normPath == p or normPath.startswith(p + "/") for p in self.networkTests)


class TestGroup(enum.Flag):
    """Bitflag enum selecting which test groups to run."""

    NONE = 0
    UNIT = enum.auto()
    MANUAL = enum.auto()
    INTEGRATION = enum.auto()
    SPECS = MANUAL | INTEGRATION
    ALL = UNIT | MANUAL | INTEGRATION


@dataclasses.dataclass
class TestFilter:
    patterns: list[str] | None = None
    groups: TestGroup = TestGroup.UNIT | TestGroup.MANUAL
    testDir: str | None = None

    @property
    def resolvedTestDir(self) -> str:
        if self.testDir is not None:
            return os.path.abspath(self.testDir)
        return defaultTestDir()

    def matches(self, target: str) -> bool:
        if not self.patterns:
            return True
        lowered = target.lower()
        return any(pattern.lower() in lowered for pattern in self.patterns)

    @staticmethod
    def fromOptions(options: argparse.Namespace) -> TestFilter:
        patterns = getattr(options, "filters", None) or None
        groups: TestGroup = getattr(options, "groups", TestGroup.NONE) or TestGroup.NONE
        if not groups:
            if options.rebase:
                groups = TestGroup.SPECS
            elif patterns:
                groups = TestGroup.ALL
            else:
                groups = TestGroup.UNIT | TestGroup.MANUAL
        return TestFilter(
            patterns=patterns,
            groups=groups,
            testDir=getattr(options, "testDir", None),
        )


def testPaths(filters: TestFilter) -> list[str]:
    testDir = filters.resolvedTestDir
    testMd = TestMetadata.fromTestDir(testDir)
    tests = list(sortTests(findTestFiles(filters), testDir=testDir))
    if any(testMd.isNetworkTest(testNameForPath(p, testDir)) for p in tests):
        if not probablyHaveInternet():
            m.warn("Can't immediately see the internet, so skipping network-tests.")
            tests = [p for p in tests if not testMd.isNetworkTest(testNameForPath(p, testDir))]
    return tests


def findTestFiles(filters: TestFilter) -> t.Generator[str, None, None]:
    testDir = filters.resolvedTestDir
    for root, _, filenames in os.walk(testDir):
        for filename in filenames:
            fullPath = os.path.join(root, filename)
            filePath = testNameForPath(fullPath, testDir)
            if not allowedPath(filePath, filters):
                continue
            yield fullPath


def allowedPath(filePath: str, filters: TestFilter) -> bool:
    extension = os.path.splitext(filePath)[1]
    pathSegs = splitPath(filePath)

    if extension not in TEST_FILE_EXTENSIONS:
        return False

    if len(pathSegs) >= 2 and re.search(r"\d{3}-files$", pathSegs[-2]):
        # support files for a manual test
        return False

    isManual = pathSegs[0] == "manual"
    if isManual and TestGroup.MANUAL not in filters.groups:
        return False
    if not isManual and TestGroup.INTEGRATION not in filters.groups:
        return False

    if not filters.matches("/".join(pathSegs)):
        return False

    return True


def splitPath(path: str) -> list[str]:
    [head, tail] = os.path.split(path)
    if head in ("", "/", path):
        return [tail] if tail else []
    return [*splitPath(head), tail]


# The test name will be the path relative to the tests directory,
# or the path as given if the test is outside of that directory.
def testNameForPath(path: str, testDir: str | None = None) -> str:
    if testDir is None:
        testDir = defaultTestDir()
    prefix = os.path.join(os.path.normpath(testDir), "")
    normPath = os.path.normpath(path)
    if normPath.startswith(prefix):
        return normPath[len(prefix) :]
    return path


def sortTests(tests: t.Iterable[str], testDir: str | None = None) -> t.Iterable[str]:
    return sorted(tests, key=lambda x: (0 if testNameForPath(x, testDir).startswith("manual") else 1, x))


def _iterUnitTests(suite: unittest.TestSuite | unittest.TestCase) -> t.Iterator[unittest.TestCase]:
    if isinstance(suite, unittest.TestSuite):
        for item in suite:
            yield from _iterUnitTests(item)
    else:
        yield suite


class TimingTestResult(unittest.TextTestResult):
    def __init__(
        self,
        stream: t.Any,
        descriptions: bool,
        verbosity: int,
        *,
        onStart: t.Callable[[unittest.TestCase], None] | None = None,
        onStop: t.Callable[[unittest.TestCase], None] | None = None,
    ) -> None:
        super().__init__(stream, descriptions, verbosity)
        self.times: list[TestTiming] = []
        self._startTimes: dict[str, float] = {}
        self._onStart = onStart
        self._onStop = onStop

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        self._startTimes[test.id()] = time.perf_counter()
        if self._onStart is not None:
            self._onStart(test)

    def stopTest(self, test: unittest.TestCase) -> None:
        start = self._startTimes.pop(test.id(), None)
        if start is not None:
            self.times.append(TestTiming(time.perf_counter() - start, test.id()))
        if self._onStop is not None:
            self._onStop(test)
        super().stopTest(test)


class ProgressTestRunner(unittest.TextTestRunner):
    def __init__(
        self,
        *,
        stream: t.Any,
        verbosity: int = 1,
        onStart: t.Callable[[unittest.TestCase], None] | None = None,
        onStop: t.Callable[[unittest.TestCase], None] | None = None,
    ) -> None:
        super().__init__(stream=stream, verbosity=verbosity)
        self._onStart = onStart
        self._onStop = onStop

    def _makeResult(self) -> TimingTestResult:
        return TimingTestResult(
            self.stream,
            self.descriptions,
            self.verbosity,
            onStart=self._onStart,
            onStop=self._onStop,
        )


def _unitTestSearchTarget(testCase: unittest.TestCase) -> str:
    testId = testCase.id()
    moduleName = testId.partition(".")[0]
    return f"unit/{moduleName}.py:{testId}"


def discoverUnitTests(filters: TestFilter) -> list[unittest.TestCase] | None:
    unitDir = os.path.join(filters.resolvedTestDir, "unit")
    if not os.path.isdir(unitDir):
        return None
    loader = unittest.TestLoader()
    discovered = loader.discover(start_dir=unitDir, top_level_dir=unitDir)
    tests = list(_iterUnitTests(discovered))
    if filters.patterns:
        tests = [test for test in tests if filters.matches(_unitTestSearchTarget(test))]
    return tests


def runUnitTests(filters: TestFilter, profile: bool = False) -> UnitTestResult:
    unitOnly = filters.groups == TestGroup.UNIT
    tests = discoverUnitTests(filters)
    if tests is None:
        if unitOnly:
            unitDir = os.path.join(filters.resolvedTestDir, "unit")
            m.p(m.printColor(f"No unit tests directory found at '{unitDir}'.", color="red"))
            return UnitTestResult(False, 0)
        return UnitTestResult(True, 0)

    if not tests:
        if unitOnly:
            m.p("No unit tests were found.")
        return UnitTestResult(True, 0)

    suite = unittest.TestSuite(tests)
    buf = io.StringIO()
    start = time.perf_counter()
    with alive_bar(len(tests), dual_line=True, length=20) as progress:

        def onStart(test: unittest.TestCase) -> None:
            with contextlib.suppress(UnicodeEncodeError):
                progress.text(test.id())

        def onStop(_test: unittest.TestCase) -> None:
            with contextlib.suppress(UnicodeEncodeError):
                progress()  # pylint: disable=not-callable

        runner = ProgressTestRunner(stream=buf, verbosity=1, onStart=onStart, onStop=onStop)
        with m.newMessageState(
            fh=io.StringIO(),
            printMode="plain",
            dieOn="nothing",
            silent=False,
            printOn="everything",
        ) as _:
            result = runner.run(suite)
    elapsed = time.perf_counter() - start

    if profile and isinstance(result, TimingTestResult):
        printProfile(result.times)

    if result.wasSuccessful():
        m.p(m.printColor(f"✔ All {result.testsRun} unit tests passed ({elapsed:.2f}s).", color="green"))
        return UnitTestResult(True, result.testsRun)

    output = buf.getvalue().rstrip()
    if output:
        m.p(output)
    m.p(
        m.printColor(
            f"✘ Unit tests failed ({len(result.failures)} failures, {len(result.errors)} errors out of {result.testsRun} tests).",
            color="red",
        ),
    )
    return UnitTestResult(False, result.testsRun)


def run(
    filters: TestFilter,
    md: t.MetadataManager | None = None,
    profile: bool = False,
) -> bool:
    runUnit = TestGroup.UNIT in filters.groups
    runSpecs = bool(filters.groups & TestGroup.SPECS)
    unitPassed = True
    unitRan = 0
    if runUnit:
        unitPassed, unitRan = runUnitTests(filters, profile=profile)
    if not runSpecs:
        return unitPassed
    testDir = filters.resolvedTestDir
    paths = testPaths(filters)
    if len(paths) == 0:
        if unitRan == 0:
            m.p("No tests were found.")
        return unitPassed
    numPassed = 0
    total = 0
    fails = []
    times: list[TestTiming] = []
    with alive_bar(len(paths), dual_line=True, length=20) as progress:
        for path in paths:
            testName = testNameForPath(path, testDir)
            with contextlib.suppress(UnicodeEncodeError):
                progress.text(testName)
            try:
                total += 1
                start = time.perf_counter()
                consoleFh = io.StringIO()
                with m.newMessageState(fh=consoleFh, printMode="plain") as _:
                    doc = processTest(path, md)
                    testConsole = consoleFh.getvalue()
                with doc:
                    testOutput = doc.serialize()
                times.append(TestTiming(time.perf_counter() - start, testName))
                if testOutput is None:
                    m.p(m.printColor("Serialization failed.", color="red"))
                    fails.append(testName)
                    continue
                with open(replaceExtension(path, ".html"), "r", encoding="utf-8") as golden:
                    goldenOutput = golden.read()
                with open(replaceExtension(path, ".console.txt"), "r", encoding="utf-8") as golden:
                    goldenConsole = golden.read()
                if compare(testOutput, goldenOutput, path=path) and compare(testConsole, goldenConsole, path=path):
                    numPassed += 1
                else:
                    fails.append(testName)
            except Exception as e:
                print(f"Python threw an error when running '{testName}':\n{e}")  # noqa: T201
                raise e
            finally:
                with contextlib.suppress(UnicodeEncodeError):
                    progress()  # pylint: disable=not-callable
    if profile:
        printProfile(times)
    if numPassed == total:
        if unitPassed:
            m.p(m.printColor("✔ All tests passed.", color="green"))
        else:
            m.p(m.printColor("✔ All spec tests passed, but unit tests failed (see above).", color="red"))
        return unitPassed
    m.p(m.printColor(f"✘ {numPassed}/{total} tests passed.", color="red"))
    m.p(m.printColor("Failed Tests:", color="red"))
    for fail in fails:
        m.p("* " + fail)
    return False


def rebase(
    filters: TestFilter,
    md: t.MetadataManager | None = None,
    profile: bool = False,
) -> bool:
    testDir = filters.resolvedTestDir
    paths = testPaths(filters)
    if len(paths) == 0:
        m.p("No tests were found.")
        return True
    times: list[TestTiming] = []
    with alive_bar(len(paths), dual_line=True, length=20) as progress:
        for path in paths:
            testName = testNameForPath(path, testDir)
            with contextlib.suppress(UnicodeEncodeError):
                progress.text(testName)
            try:
                start = time.perf_counter()
                with m.newMessageState(fh=replaceExtension(path, ".console.txt"), printMode="plain") as _:
                    doc = processTest(path, md)
                with doc, m.messagesSilent() as _:
                    doc.finish(newline="\n")
                times.append(TestTiming(time.perf_counter() - start, testName))
            except Exception as e:
                print(f"Python threw an error when running '{testName}':\n{e}")  # noqa: T201
                raise e
            finally:
                with contextlib.suppress(UnicodeEncodeError):
                    progress()  # pylint: disable=not-callable
    if profile:
        printProfile(times)
    return True


def printProfile(times: list[TestTiming]) -> None:
    for timing in sorted(times, reverse=True):
        m.p(f"{timing.elapsed:6.3f}s\t{timing.testName}")


def processTest(
    path: str,
    md: metadata.MetadataManager | None = None,
    fileRequester: t.DataFileRequester = retrieve.DataFileRequester(fileType="readonly"),
) -> t.SpecT:
    try:
        doc = None
        doc = Spec(inputFilename=path, fileRequester=fileRequester, testing=True)
        if md is not None:
            doc.mdCommandLine = metadata.join(md)
        addTestMetadata(doc)
        doc.preprocess()
    except Exception as e:
        if doc is not None:
            doc.close()
        print(f"Error running test {path}:\n  {e}")  # noqa: T201
        raise e
    assert doc is not None
    return doc


def compare(suspect: str, golden: str, path: str) -> bool:
    if suspect == golden:
        return True
    m.p(f"FILE: {path}")
    for line in difflib.unified_diff(golden.split("\n"), suspect.split("\n"), fromfile="golden", tofile="suspect"):
        if line[0] == "-":
            m.p(m.printColor(line, color="red"))
        elif line[0] == "+":
            m.p(m.printColor(line, color="green"))
        else:
            m.p(line)
    m.p("")
    return False


def addTestMetadata(doc: t.SpecT) -> None:
    assert doc.mdBaseline is not None
    assert doc.mdCommandLine is not None
    doc.mdBaseline.addData("Boilerplate", "omit feedback-header, omit generator, omit document-revision")
    doc.mdBaseline.addData("Repository", "test/test")
    doc.mdBaseline.addData("Date", "1970-01-01")
    if "Inline Github Issues" not in doc.mdCommandLine.manuallySetKeys:
        doc.mdCommandLine.addData("Inline Github Issues", "no")


def replaceExtension(path: str, newExt: str) -> str:
    assert newExt[0] == "."
    trunk = os.path.splitext(path)[0]
    return f"{trunk}{newExt}"


def probablyHaveInternet() -> bool:
    conn = http.client.HTTPSConnection("8.8.8.8", timeout=1)
    try:
        conn.request("HEAD", "/")
        return True
    except Exception:
        return False
    finally:
        conn.close()
