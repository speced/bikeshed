# pylint: disable=attribute-defined-outside-init
from __future__ import annotations

import contextlib
import dataclasses
import glob
import json
import os
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime

from . import (
    InputSource,
    admonitions,
    algorithms,
    biblio,
    boilerplate,
    caniuse,
    cleanup,
    conditional,
    config,
    datablocks,
    dfns,
    doctypes,
    fingerprinting,
    h,
    headings,
    highlight,
    idl,
    includes,
    language,
    links,
    lint,
    mdn,
    metadata,
    refs,
    retrieve,
    stylescript,
    t,
    translate,
    wpt,
)
from . import messages as m

if t.TYPE_CHECKING:
    import argparse
    import types

    from .idl.main import PendingIdlBlock, PendingParsedIdlBlock
    from .idl.queries import IDLParser


_DEFAULT_INFORMATIVE_CLASSES: frozenset[str] = frozenset(("note", "example", "non-normative", "informative"))


@dataclasses.dataclass(frozen=True, slots=True)
class BuildOptions:
    """Per-build runtime options controlling filesystem writes and include sandboxing."""

    dryRun: bool = False
    chroot: bool = True
    useConfig: bool = True

    @classmethod
    def fromCliOptions(cls, options: argparse.Namespace) -> BuildOptions:
        return cls(
            dryRun=getattr(options, "dryRun", False),
            chroot=not getattr(options, "allowNonlocalFiles", False),
            useConfig=not getattr(options, "noConfig", False),
        )


@dataclasses.dataclass(slots=True)
class IdlCddlState:
    """Pass-handoff state for WebIDL and CDDL markup/processing on a `Spec`."""

    widl: IDLParser | None = None
    pendingIdlBlocks: list[PendingIdlBlock] = dataclasses.field(default_factory=list)
    pendingParsedIdlBlocks: list[PendingParsedIdlBlock] = dataclasses.field(default_factory=list)
    normativeIdlBlocks: list[t.ElementT] = dataclasses.field(default_factory=list)
    matchedIdlDfns: set[t.ElementT] = dataclasses.field(default_factory=set)
    missingManualIdlDfns: set[t.ElementT] = dataclasses.field(default_factory=set)
    preResolvedRefs: dict[t.ElementT, refs.Ref] = dataclasses.field(default_factory=dict)
    pendingCddlEls: list[t.ElementT] = dataclasses.field(default_factory=list)

    def clearIdl(self) -> None:
        self.pendingIdlBlocks.clear()
        self.pendingParsedIdlBlocks.clear()
        self.normativeIdlBlocks.clear()
        self.matchedIdlDfns.clear()
        self.missingManualIdlDfns.clear()
        self.preResolvedRefs.clear()

    def clear(self) -> None:
        self.widl = None
        self.clearIdl()
        self.pendingCddlEls.clear()


@dataclasses.dataclass
class PhaseRecord:
    name: str
    elapsed: float
    group: str = ""


class PhaseTimer:
    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled
        self.phases: list[PhaseRecord] = []

    @contextlib.contextmanager
    def phase(self, name: str, group: str = "") -> t.Generator[None, None, None]:
        if not self.enabled:
            yield
            return
        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - start
            self.phases.append(PhaseRecord(name=name, elapsed=elapsed, group=group))

    def total_time(self) -> float:
        return sum(p.elapsed for p in self.phases)


class Spec:
    def __init__(
        self,
        inputFilename: str | None = None,
        *,
        inputSource: InputSource.InputSource | None = None,
        debug: bool = False,
        debugPrint: str | None = None,
        token: str | None = None,
        lineNumbers: bool = False,
        fileRequester: retrieve.DataFileRequester | None = None,
        testing: bool = False,
        timer: PhaseTimer | None = None,
        buildOptions: BuildOptions | None = None,
    ) -> None:
        self.timer: PhaseTimer = timer or PhaseTimer(enabled=False)
        self.valid: bool = False
        self._messageStateScope: (
            tuple[contextlib.AbstractContextManager[m.MessagesState], m.MessagesState, m.MessagesState] | None
        ) = None
        self.lineNumbers: bool = lineNumbers
        self.buildOptions: BuildOptions = buildOptions or BuildOptions()
        if lineNumbers:
            # line-numbers are too hacky, so force this to be a dry run
            self.buildOptions = dataclasses.replace(self.buildOptions, dryRun=True)
        self.inputSource: InputSource.InputSource
        if inputSource is not None:
            self.inputSource = inputSource
        else:
            catchArgparseBug(inputFilename)
            if inputFilename is None:
                inputFilename = findImplicitInputFile()
            if inputFilename is None:  # still
                m.die(
                    "No input file specified, and no *.bs or *.src.html files found in current directory.\nPlease specify an input file, or use - to pipe from STDIN.",
                )
                return
            self.inputSource = InputSource.inputFromName(inputFilename, chroot=self.buildOptions.chroot)
        self.transitiveDependencies: set[InputSource.InputSource] = set()
        self.debug: bool = debug
        self.debugPrint: str | None = debugPrint
        self.token: str | None = token
        self.testing: bool = testing
        self.useConfig: bool = self.buildOptions.useConfig and not self.testing
        self.dataFile: retrieve.DataFileRequester
        if fileRequester is None:
            self.dataFile = retrieve.defaultRequester
        else:
            self.dataFile = fileRequester

        self.nodes: list[h.ParserNode] = []
        self.valid = self.initializeState()

    def initializeState(self) -> bool:
        self.normativeRefs: dict[str, biblio.BiblioEntry] = {}
        self.informativeRefs: dict[str, biblio.BiblioEntry] = {}
        self.refs: refs.ReferenceManager = refs.ReferenceManager(fileRequester=self.dataFile, testing=self.testing)
        self.externalRefsUsed: refs.ExternalRefsManager = refs.ExternalRefsManager()

        self.md: metadata.MetadataManager
        self.mdBaseline: metadata.MetadataLayer | None = metadata.MetadataLayer()
        self.mdDocument: metadata.MetadataLayer | None = None
        self.mdCommandLine: metadata.MetadataLayer | None = metadata.MetadataLayer()
        self.mdDefaults: metadata.MetadataLayer | None = None
        self.mdOverridingDefaults: metadata.MetadataLayer | None = None
        self.metadataSpans: dict[int, int] | None = None
        self.indentInfo: metadata.IndentInfo | None = None

        self.typeExpansions: dict[str, str | None] = {}

        self.cachedLinksFromHref: dict[str, list[t.ElementT]] = {}
        self.cachedLinkSectionNames: dict[t.ElementT, str | None] | None = None
        self.customBoilerplate: set[str] = set()
        self.informativeClassSet: frozenset[str] = _DEFAULT_INFORMATIVE_CLASSES

        defaultMacro: t.Callable[[], str] = lambda: "???"
        self.macros: t.DefaultDict[str, str] = defaultdict(defaultMacro)
        self.nodeMacros: dict[str, list[h.ParserNode]] = {}

        self.idlCddl: IdlCddlState = IdlCddlState()

        self.languages: dict[str, language.Language] = fetchLanguages(self.dataFile)
        self.doctypes: doctypes.DoctypeManager = fetchDoctypes(self.dataFile, useConfig=self.useConfig)

        self.highlightGrammars: highlight.HighlightGrammarManager = highlight.HighlightGrammarManager(
            useConfig=self.useConfig,
        )

        self.extraJC = stylescript.JCManager()
        self.extraJC.addColors()
        self.extraJC.addMdLists()
        self.extraJC.addAutolinks()
        self.extraJC.addSelflinks()
        self.extraJC.addCounters()
        self.extraJC.addIssues()

        try:
            self.inputContent = self.inputSource.read()
            if self.inputContent.date is not None:
                self.mdBaseline.addParsedData("Date", self.inputContent.date)
        except FileNotFoundError:
            m.die(f"Couldn't find the input file at the specified location '{self.inputSource}'.")
            return False
        except OSError:
            m.die(f"Couldn't open the input file '{self.inputSource}'.")
            return False

        return True

    def applyTestMetadata(self) -> None:
        """Apply the deterministic baseline and CLI metadata overrides used by the golden test suite."""
        assert self.mdBaseline is not None
        assert self.mdCommandLine is not None
        self.mdBaseline.addData("Boilerplate", "omit feedback-header, omit generator, omit document-revision")
        self.mdBaseline.addData("Repository", "test/test")
        self.mdBaseline.addData("Date", "1970-01-01")
        if "inlineGithubIssues" not in self.mdCommandLine.values:
            self.mdCommandLine.addData("Inline GitHub Issues", "no")

    def initMetadata(self, inputContent: InputSource.InputContent) -> None:
        # mdDefault is already set up
        # and cli() inited the mdCommandLine

        # Extract and parse metadata blocks near the start of the document.
        extracted = h.extractMetadata(inputContent.content)
        self.metadataSpans = extracted.spans
        self.indentInfo = metadata.inferIndent(inputContent.content, excludeSpans=extracted.spans)
        self.mdDocument = metadata.parse(inputContent.content, extracted=extracted)
        # In test mode, pin explicit `Date: now` in document metadata to epoch so golden outputs stay deterministic
        # (unless the caller explicitly overrode `Date` on the command line).
        if (
            self.testing
            and (self.mdCommandLine is None or "date" not in self.mdCommandLine.values)
            and self.mdDocument.allData.get("Date")
            and self.mdDocument.allData["Date"][-1] == "now"
        ):
            self.mdDocument.addData("Date", "1970-01-01")

        # Combine the data so far, and compute the doctype
        # (the other md sources need the doctype in order to be found)
        self.md = metadata.resolve(self.mdBaseline, self.mdDocument, self.mdCommandLine)
        rawDoctype = (self.md.rawOrg, self.md.rawGroup, self.md.rawStatus)
        self.doctype = self.doctypes.getDoctype(self.md.rawOrg, self.md.rawGroup, self.md.rawStatus)

        self.mdDefaults = metadata.fromJson(
            data=retrieve.retrieveBoilerplateFile(self, "defaults"),
            source="defaults",
        )
        self.md = metadata.resolve(self.mdBaseline, self.mdDefaults, self.mdDocument, self.mdCommandLine)
        if rawDoctype != (self.md.rawOrg, self.md.rawGroup, self.md.rawStatus):
            # recompute doctype
            self.doctype = self.doctypes.getDoctype(self.md.rawOrg, self.md.rawGroup, self.md.rawStatus)

        # Using all of that, load up the text macros so I can sub them into the computed-metadata file.
        with translate.usingLanguage(self.md.language):
            self.md.fillTextMacros(self.macros, doc=self, nodeMacros=self.nodeMacros, parseHtmlMacros=False)
        jsonEscapedMacros = {k: json.dumps(v, ensure_ascii=False)[1:-1] for k, v in self.macros.items()}

        computedMdText = h.replaceMacrosTextly(
            retrieve.retrieveBoilerplateFile(self, "computed-metadata"),
            macros=jsonEscapedMacros,
            context="computed-metadata.include",
        )
        self.mdOverridingDefaults = metadata.fromJson(data=computedMdText, source="computed-metadata")
        # And create the final, complete md combo
        self.md = metadata.resolve(
            self.mdBaseline,
            self.mdDefaults,
            self.mdOverridingDefaults,
            self.mdDocument,
            self.mdCommandLine,
        )
        # Finally, compute the "implicit" things and re-expand macros under the resolved language.
        with translate.usingLanguage(self.md.language):
            self.md.computeImplicitMetadata(doc=self)
            # And compute macros again (parsing HTML-bearing metadata fields once into `nodeMacros`).
            self.md.fillTextMacros(self.macros, doc=self, nodeMacros=self.nodeMacros, parseHtmlMacros=True)

        self.md.validate(doc=self)
        self.informativeClassSet = _DEFAULT_INFORMATIVE_CLASSES | frozenset(self.md.informativeClasses)
        m.retroactivelyCheckErrorLevel()

    def checkValidity(self) -> bool:
        return True

    def recordDependencies(self, *inputSources: InputSource.InputSource) -> None:
        self.transitiveDependencies.update(inputSources)

    @property
    def hasWidl(self) -> bool:
        """Return True if the WebIDL parser has been instantiated for this spec (without triggering lazy import)."""
        return self.idlCddl.widl is not None

    @property
    def widl(self) -> IDLParser:
        """Lazily create the spec's `IDLParser` so non-WebIDL specs avoid importing `bikeshed.idl.queries`/`parser`."""
        if self.idlCddl.widl is None:
            self.idlCddl.widl = idl.getParser()
        return self.idlCddl.widl

    @widl.setter
    def widl(self, val: IDLParser) -> None:
        self.idlCddl.widl = val

    def preprocess(self) -> Spec:
        self.transitiveDependencies.clear()
        self.assembleDocument()
        self.processDocument()
        return self

    def assembleDocument(self) -> Spec:
        with self.timer.phase("assembleDocument: initMetadata & recordDependencies"):
            self.initMetadata(self.inputContent)
            self.recordDependencies(self.inputSource)
        with translate.usingLanguage(self.md.language):
            return self._assembleDocumentBody()

    def _assembleDocumentBody(self) -> Spec:

        indentChecker: h.IndentChecker | None = None
        if "mixed-indents" in self.md.complainAbout and self.indentInfo and self.indentInfo.char:
            indentChecker = h.IndentChecker(
                indentChar=self.indentInfo.char,
                opaqueTags=frozenset(self.md.opaqueElements),
            )

        with self.timer.phase("assembleDocument: initialDocumentParse"):
            self.nodes = h.initialDocumentParse(
                self.inputContent.content,
                h.ParseConfig.fromSpec(self),
                indentChecker=indentChecker,
                metadataSpans=self.metadataSpans,
            )
        if self.debugPrint == "parse-nodes":
            h.debugNodes(self.nodes)
        elif self.debugPrint == "parsed-html":
            print(h.strFromNodes(self.nodes))  # noqa: T201

        if indentChecker is not None:
            indentChecker.emit()

        # Initialize things
        with self.timer.phase("assembleDocument: initializeRefs"):
            self.refs.initializeRefs(doc=self, datablocks=datablocks)
        with self.timer.phase("assembleDocument: initializeBiblio"):
            self.refs.initializeBiblio(doc=self)

        with self.timer.phase("assembleDocument: addHeaderFooter"):
            boilerplate.addHeaderFooter(self)

        # Build the document
        with self.timer.phase("assembleDocument: buildDocument"):
            self.document, self.head, self.body = h.buildDocument(self.nodes)
            self.nodes.clear()
        if self.debugPrint == "boilerplate":
            print(h.printNodeTree(self.document))  # noqa: T201
        with self.timer.phase("assembleDocument: transformDataBlocks"):
            datablocks.transformDataBlocks(self, self.document)
        if self.debugPrint == "datablocks":
            print(h.printNodeTree(self.document))  # noqa: T201
        with self.timer.phase("assembleDocument: setSpecData"):
            self.refs.setSpecData(self)
        with self.timer.phase("assembleDocument: correctFrontMatter"):
            boilerplate.correctFrontMatter(self)
        with self.timer.phase("assembleDocument: processInclusions"):
            includes.processInclusions(self)
        with self.timer.phase("assembleDocument: metadata.parseDoc"):
            metadata.parseDoc(self)
        return self

    def processDocument(self) -> Spec:
        with translate.usingLanguage(self.md.language):
            return self._processDocumentBody()

    def _processDocumentBody(self) -> Spec:
        # Fill in and clean up a bunch of data
        with self.timer.phase("processDocument: boilerplate setup"):
            conditional.processConditionals(self)
            self.fillContainers: t.FillContainersT = boilerplate.locateFillContainers(self)
            self.customBoilerplate = set()
            lint.exampleIDs(self)
            wpt.processWptElements(self)

            boilerplate.addBikeshedVersion(self)
            boilerplate.addCanonicalURL(self)
            boilerplate.addFavicon(self)
            boilerplate.addSpecVersion(self)
            boilerplate.addStatusSection(self)
            if boilerplate.isCGRedesign(self):
                # The header box and foot bring fill containers of their own
                # (status blocks, spec-metadata, join links), so rebuild the
                # index once before filling them.
                boilerplate.addCGHeader(self)
                boilerplate.addCGFoot(self)
                self.fillContainers = boilerplate.locateFillContainers(self)
                boilerplate.addCGStatusBlocks(self)
            boilerplate.addLogo(self)
            boilerplate.addCopyright(self)
            boilerplate.addSpecMetadataSection(self)
            boilerplate.addAbstract(self)
            boilerplate.addExpiryNotice(self)
            boilerplate.addObsoletionNotice(self)
            boilerplate.addAtRisk(self)
            admonitions.addNoteHeaders(self)
            boilerplate.removeUnwantedBoilerplate(self)

        with self.timer.phase("processDocument: algorithms"):
            algorithms.addImplicitAlgorithms(self)
            datablocks.fixManualDefTables(self)
        with self.timer.phase("processDocument: headings (pass 1)"):
            headings.processHeadings(self)
            algorithms.checkVarHygiene(self)
        with self.timer.phase("processDocument: admonitions"):
            admonitions.processIssuesAndExamples(self)
        with self.timer.phase("processDocument: IDL & CDDL markup"):
            idl.markupIDL(self)
            self.idlCddl.pendingCddlEls.clear()
            if h.findByClass(self, "cddl", ordered=False):
                from . import cddl

                cddl.markupCDDL(self)
            admonitions.inlineRemoteIssues(self)
            cleanup.addImageSize(self)

        # Handle all the links
        with self.timer.phase("processDocument: biblio links"):
            biblio.processBiblioLinks(self)
        with self.timer.phase("processDocument: dfns"):
            # Resolve argumentdef tables before processDfns so their <dfn>s get canonical for-values and match IDL.
            datablocks.formatArgumentdefTables(self)
            dfns.processDfns(self)
            idl.processIDL(self)
            if self.idlCddl.pendingCddlEls:
                from . import cddl

                cddl.processCDDL(self)
            dfns.annotateDfns(self)
        with self.timer.phase("processDocument: def tables"):
            datablocks.formatElementdefTables(self)
        with self.timer.phase("processDocument: links.processAutolinks (pass 1)"):
            links.processAutolinks(self)
        with self.timer.phase("processDocument: references & indexes"):
            links.fixInterDocumentReferences(self)
            biblio.dedupBiblioReferences(self)
            boilerplate.addIndexSection(self)
            boilerplate.addExplicitIndexes(self)
            boilerplate.addStyles(self)
            boilerplate.addReferencesSection(self)
            boilerplate.addPropertyIndex(self)
            boilerplate.addIDLSection(self)
            boilerplate.addCDDLSection(self)
            boilerplate.addIssuesSection(self)
            boilerplate.addCustomBoilerplate(self)
        with self.timer.phase("processDocument: headings (pass 2)"):
            headings.processHeadings(self, "all")  # again
            boilerplate.removeUnwantedBoilerplate(self)
            boilerplate.addTOCSection(self)
            links.addSelfLinks(self)
        with self.timer.phase("processDocument: links.processAutolinks (pass 2)"):
            links.processAutolinks(self)
            boilerplate.removeUnwantedBoilerplate(self)
        # Add MDN panels after all IDs/anchors have been added
        with self.timer.phase("processDocument: MDN & CanIUse panels"):
            mdn.addMdnPanels(self)
            caniuse.addCanIUsePanels(self)
        with self.timer.phase("processDocument: syntax highlighting"):
            highlight.addSyntaxHighlighting(self)
        with self.timer.phase("processDocument: boilerplate & references"):
            boilerplate.addBikeshedBoilerplate(self)
            boilerplate.unwrapReplaceContainers(self)
            boilerplate.addDarkmodeIndicators(self)
            fingerprinting.addTrackingVector(self)
            links.fixIntraDocumentReferences(self)
            links.fixInterDocumentReferences(self)
            biblio.verifyUsageOfAllLocalBiblios(self)
            links.removeMultipleLinks(self)
            cleanup.forceCrossorigin(self)
            addDomintroStyles(self)
        with self.timer.phase("processDocument: lint"):
            lint.brokenLinks(self)
            lint.accidental2119(self)
            lint.missingExposed(self)
            lint.unmatchedIdlDfns(self)
            lint.missingManualIdlDfns(self)
            lint.requiredIDs(self)
            lint.unusedInternalDfns(self)

        if self.debugPrint == "final":
            print(h.printNodeTree(self.document))  # noqa: T201

        # Any final HTML cleanups
        with self.timer.phase("processDocument: cleanup HTML"):
            cleanup.cleanupHTML(self)
            boilerplate.addCGAssets(self)
            if self.md.prepTR:
                prepTR(self)

        return self

    def __enter__(self) -> t.Self:
        outer = m.getState()
        buildState = outer.replace()
        cm = m.usingMessageState(buildState)
        cm.__enter__()
        self._messageStateScope = (cm, outer, buildState)
        return self

    def __exit__(
        self,
        excType: type[BaseException] | None,
        excVal: BaseException | None,
        excTb: types.TracebackType | None,
    ) -> None:
        scope = self._messageStateScope
        self._messageStateScope = None
        try:
            self.close()
        finally:
            if scope is not None:
                cm, outer, buildState = scope
                if buildState.closed and buildState.fh is outer.fh:
                    outer.closed = True
                cm.__exit__(excType, excVal, excTb)

    def close(self) -> None:
        """Release DOM tree and index references to avoid cyclic GC overhead in multi-spec runs."""
        doc = getattr(self, "document", None)
        if doc is not None:
            doc.dispose()
        refsMgr = getattr(self, "refs", None)
        if refsMgr is not None:
            refsMgr.close()
        idlCddl = getattr(self, "idlCddl", None)
        if idlCddl is not None:
            idlCddl.clear()
        for attr in (
            "nodes",
            "nodeMacros",
            "cachedLinksFromHref",
            "cachedLinkSectionNames",
            "fillContainers",
            "customBoilerplate",
        ):
            container = getattr(self, attr, None)
            if container is not None:
                container.clear()
        self.cachedLinkSectionNames = None

    def serialize(self) -> str | None:
        with self.timer.phase("serialize (HTML)"):
            try:
                rendered = h.Serializer(self.md.opaqueElements, self.md.blockElements).serialize(self.document)
            except ValueError as e:
                m.die(str(e))
                return None
            return rendered

    def fixMissingOutputFilename(self, outputFilename: str | None) -> str:
        if outputFilename is None:
            # More sensible defaults!
            if isinstance(self.inputSource, InputSource.TarInputSource):
                outputFilename = os.path.splitext(self.inputSource.sourceName)[0] + ".html"
            elif not isinstance(self.inputSource, InputSource.FileInputSource):
                outputFilename = "-"
            else:
                outputFilename = defaultOutputFilename(self.inputSource.sourceName)
        return outputFilename

    def finish(self, outputFilename: str | None = None, newline: str | None = None) -> None:
        # Check the errors one more time.
        m.retroactivelyCheckErrorLevel(timing="late")
        catchArgparseBug(outputFilename)
        self.printResultMessage()
        outputFilename = self.fixMissingOutputFilename(outputFilename)
        rendered = self.serialize()
        if rendered and not self.buildOptions.dryRun:
            with self.timer.phase("write output file"):
                try:
                    if outputFilename == "-":
                        sys.stdout.write(rendered)
                    else:
                        with open(outputFilename, "w", encoding="utf-8", newline=newline) as f:
                            f.write(rendered)
                except OSError as e:
                    m.die(f"Something prevented me from saving the output document to {outputFilename}:\n{e}")

    def printResultMessage(self) -> None:
        # If I reach this point, I've succeeded, but maybe with reservations.
        counts = m.getState().categoryCounts
        fatals = counts["fatal"]
        linkErrors = counts["link-error"]
        warnings = counts["warning"]
        if self.lineNumbers:
            m.warn("Because --line-numbers was used, no output was saved.")
        if fatals:
            m.success("Successfully generated, but fatal errors were suppressed")
            return
        if linkErrors:
            m.success(f"Successfully generated, with {linkErrors} linking errors")
            return
        if warnings:
            m.success("Successfully generated, with warnings")
            return

    def watch(self, outputFilename: str | None, port: int | None = None, localhost: bool = False) -> None:
        if m.wrappedOutput():
            m.die(f"Watch mode only supports console output; you've set --print={m.getState().printMode}")
            return

        outputFilename = self.fixMissingOutputFilename(outputFilename)
        if self.inputSource.mtime() is None:
            m.die(f"Watch mode doesn't support {self.inputSource}")
            return
        if outputFilename == "-":
            m.die("Watch mode doesn't support streaming to STDOUT.")
            return

        if port:
            # Serve the folder on an HTTP server
            import http.server  # noqa: PLC0415
            import socketserver  # noqa: PLC0415
            import threading  # noqa: PLC0415

            class SilentServer(http.server.SimpleHTTPRequestHandler):
                def log_message(self, format: t.Any, *args: t.Any) -> None:
                    pass

            socketserver.TCPServer.allow_reuse_address = True
            server = socketserver.TCPServer(("localhost" if localhost else "", port), SilentServer)

            print(f"Serving at http://localhost:{port}/")  # noqa: T201
            thread = threading.Thread(target=server.serve_forever)
            thread.daemon = True
            thread.start()
        else:
            server = None

        mdCommandLine = self.mdCommandLine

        watchBaseState = m.getState()
        try:
            with m.usingMessageState(watchBaseState.replace()):
                self.preprocess()
                self.finish(outputFilename)
                lastInputModified = {dep: dep.mtime() for dep in self.transitiveDependencies}
                printDone()
            try:
                while True:
                    # Comparing mtimes with "!=" handles when a file starts or
                    # stops existing, and it's fine to rebuild if an mtime
                    # somehow gets older.
                    if any(input.mtime() != lastModified for input, lastModified in lastInputModified.items()):
                        with m.usingMessageState(watchBaseState.replace()):
                            m.say("Source file modified. Rebuilding...")
                            self.close()
                            self.initializeState()
                            self.mdCommandLine = mdCommandLine
                            self.preprocess()
                            self.finish(outputFilename)
                            lastInputModified = {dep: dep.mtime() for dep in self.transitiveDependencies}
                            printDone()
                    time.sleep(1)
            except KeyboardInterrupt:
                m.say("Exiting~")
                m.printCloser()
                return
        except OSError as e:
            m.die(f"Something went wrong while watching the file:\n{e}")
        finally:
            if server:
                server.shutdown()
                thread.join()

    def printTargets(self) -> None:
        exportMsg = "Exported terms:\n"
        for el in h.findByAttr(self, "data-export"):
            for term in h.linkTextsFromElement(el):
                exportMsg += "  " + term + "\n"
        m.say(exportMsg)
        unexportMsg = "Unexported terms:\n"
        for el in h.findByAttr(self, "data-noexport"):
            for term in h.linkTextsFromElement(el):
                unexportMsg += "  " + term + "\n"
        m.say(unexportMsg)

    def isOpaqueElement(self, el: t.ElementT) -> bool:
        if el.tag in h.DEFAULT_OPAQUE_ELEMENTS:
            return True
        if el.tag in self.md.opaqueElements:
            return True
        if el.get("bs-opaque") is not None:
            return True
        return False


def printDone() -> None:
    contents = f"Finished at {datetime.now().strftime('%H:%M:%S %b-%d-%Y')}"
    contentLen = len(contents) + 2
    if not m.getState().asciiOnly:
        m.p(f"╭{'─'*contentLen}╮")
        m.p(f"│ {contents} │")
        m.p(f"╰{'─'*contentLen}╯")
        m.p("")
    else:
        m.p(f"/{'-'*contentLen}\\")
        m.p(f"| {contents} |")
        m.p(f"\\{'-'*contentLen}/")
        m.p("")


def defaultOutputFilename(inputFilename: str) -> str:
    if inputFilename.endswith(".bs"):
        return inputFilename[0:-3] + ".html"
    elif inputFilename.endswith(".src.html"):
        return inputFilename[0:-9] + ".html"
    else:
        return "-"


def findImplicitInputFile() -> str | None:
    """
    Find what input file the user *probably* wants to use,
    by scanning the current folder.
    In preference order:
    1. index.bs
    2. Overview.bs
    3. the first file with a .bs extension
    4. the first file with a .src.html extension
    """

    if os.path.isfile("index.bs"):
        return "index.bs"
    if os.path.isfile("Overview.bs"):
        return "Overview.bs"

    allBs = glob.glob("*.bs")
    if allBs:
        return allBs[0]

    allHtml = glob.glob("*.src.html")
    if allHtml:
        return allHtml[0]

    return None


def catchArgparseBug(string: str | None) -> bool:
    # Argparse has had a long-standing bug
    # https://bugs.python.org/issue22433
    # about spaces in the values of unknown optional arguments
    # (even when the space is in a quoted string!).
    # I can't fix this without doing a lot of work myself,
    # but I *can* discover when it has been tripped,
    # as the input or output filename will look like
    # a command-line flag, very unlikely on its own.

    if isinstance(string, str) and string.startswith("--") and "=" in string:
        m.die(
            "You're hitting a bug with Python's argparse library. Please specify both the input and output filenames manually, and move all command-line flags with spaces in their values to after those arguments.\nSee <https://speced.github.io/bikeshed/#md-issues> for details.",
        )
        return False
    return True


def fetchLanguages(dataFile: retrieve.DataFileRequester) -> dict[str, language.Language]:
    return {
        k: language.Language(v["name"], v["native-name"])
        for k, v in json.loads(dataFile.fetch("languages.json", str=True)).items()
    }


def fetchDoctypes(dataFile: retrieve.DataFileRequester, *, useConfig: bool = False) -> doctypes.DoctypeManager:
    # Walk the requester fallback chain to pair each `doctypes.kdl` with its sibling `doctypes.json`
    # cache at the same requester tier, avoiding mixing a live KDL file with a readonly JSON cache.
    mgr: doctypes.DoctypeManager | None = None
    requester: retrieve.DataFileRequester | None = dataFile
    while requester is not None:
        kdlPath = requester.path("boilerplate", "doctypes.kdl")
        if os.path.isfile(kdlPath):
            mgr = doctypes.DoctypeManager.fromKdlFile(kdlPath, cachePath=requester.path("doctypes.json"))
            break
        requester = requester.fallback
    if mgr is None:
        mgr = doctypes.DoctypeManager.fromKdlStr(dataFile.fetch("boilerplate", "doctypes.kdl", str=True))
    if useConfig:
        userDoctypesPath = config.configPath("boilerplate", "doctypes.kdl")
        if os.path.isfile(userDoctypesPath):
            import kdl as kdlMod

            try:
                with open(userDoctypesPath, encoding="utf-8") as fh:
                    mgr.merge(doctypes.DoctypeManager.fromKdlStr(fh.read()))
            except (OSError, kdlMod.errors.ParseError) as err:
                m.die(f"Error loading config doctypes from '{userDoctypesPath}': {err}")
    return mgr


def addDomintroStyles(doc: Spec) -> None:
    # Adds common WHATWG styles for domintro blocks.

    if not h.hasByClass(doc, "domintro"):
        return

    doc.extraJC.addDomintro()


def prepTR(doc: t.SpecT) -> None:
    # Don't try and override the W3C's icon.
    for el in h.findByAttr(doc, "rel"):
        if "icon" in (el.get("rel") or "").split():
            el.remove()
    # Make sure the W3C stylesheet is after all other styles.
    for el in h.findByTag(doc, "link"):
        if el.get("href", "").startswith("https://www.w3.org/StyleSheets/TR"):
            doc.head.appendChild(el)
    # Ensure that all W3C links are https.
    for el in h.findByTag(doc, "a"):
        upgradeToHttpsDomain(el)
    # Rewrite <link href> targets for files relocated into the TR bundle via `Publish File`.
    linkRewrites = {src: dest for src, dest in doc.md.publishFiles if src != dest}
    if linkRewrites:
        for el in h.findByTag(doc, "link"):
            href = el.get("href")
            if href in linkRewrites:
                el.set("href", linkRewrites[href])


def upgradeToHttpsDomain(el: t.ElementT) -> None:
    href = el.get("href")
    if not href:
        return
    parsed = urllib.parse.urlparse(href)
    if parsed.scheme == "http":
        hostname = parsed.hostname
        assert hostname is not None
        if hostname == "w3.org" or hostname.endswith("w3.org"):
            el.set("href", parsed._replace(scheme="https").geturl())
