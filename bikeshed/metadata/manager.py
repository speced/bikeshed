from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from .. import config, h, repository, t
from .. import messages as m
from ..translate import _t, _tMark
from ..unset import UNSET
from . import keys, parsers


class MetadataLayer:
    """Sparse parsed metadata entries and layer-level resets from a single input source."""

    def __init__(self) -> None:
        self.hasMetadata: bool = False
        # All raw metadata strings ever passed to .addData(), keyed by display name.
        self.allData: t.DefaultDict[str, list[str]] = defaultdict(list)
        # Parsed values keyed by canonical MetadataManager attribute name.
        self.values: dict[str, t.Any] = {}
        # Canonical attribute names cleared to their bare empty state before applying `values`.
        self.resets: set[str] = set()
        # Custom `!`-prefixed metadata values (stored without the leading `!`).
        self.otherMetadata: dict[str, list[str]] = {}
        self.otherResets: set[str] = set()

    def addData(self, key: str, val: str, lineNum: str | int | None = None) -> MetadataLayer:
        key = key.strip()
        val = val.strip()

        if key.startswith("!"):
            self.allData[key].append(val)
            self.otherMetadata.setdefault(key[1:], []).append(val)
            return self

        normKey = key.lower()
        if normKey == "reset metadata":
            self.allData["Reset Metadata"].append(val)
            self._addReset(val, lineNum=lineNum)
            return self

        md = keys.KNOWN_KEYS.get(normKey)
        if md is None:
            m.die(f'Unknown metadata key "{key}". Prefix custom keys with "!".', lineNum=lineNum)
            return self

        try:
            parsedVal = md.parse(md.humanName, val, lineNum=lineNum, reporter=m.getState())
        except (ValueError, TypeError, KeyError, IndexError, OSError) as e:
            m.die(f"Error while parsing '{md.humanName}' metadata value:\n  {val}\n{e}")
            return self

        self.allData[md.humanName].append(val)
        if parsedVal is UNSET:
            return self
        self.addParsedData(normKey, parsedVal)
        return self

    def _addReset(self, val: str, lineNum: str | int | None = None) -> None:
        entries = [piece.strip() for piece in val.split(",") if piece.strip()]
        if not entries:
            m.die("Reset Metadata requires at least one metadata key name.", lineNum=lineNum)
            return
        for entry in entries:
            if entry.startswith("!"):
                customKey = entry[1:]
                if not customKey:
                    m.die('Empty custom metadata key "!" in Reset Metadata.', lineNum=lineNum)
                    continue
                self.otherResets.add(customKey)
                continue
            normEntry = entry.lower()
            if normEntry == "reset metadata":
                m.die("'Reset Metadata' cannot reset itself.", lineNum=lineNum)
                continue
            target = keys.KNOWN_KEYS.get(normEntry)
            if target is None:
                m.die(
                    f'Unknown metadata key "{entry}" in Reset Metadata. Prefix custom keys with "!".',
                    lineNum=lineNum,
                )
                continue
            self.resets.add(target.attrName)

    def addParsedData(self, key: str, val: t.Any) -> MetadataLayer:
        normKey = key.strip().lower()
        md = keys.KNOWN_KEYS[normKey]
        if md.attrName in self.values:
            self.values[md.attrName] = md.merge.combine(self.values[md.attrName], val)
        else:
            self.values[md.attrName] = md.merge.copy(val)
        return self


class MetadataManager:
    @property
    def vshortname(self) -> str | None:
        if self.level:
            return f"{self.shortname}-{self.level}"
        return self.shortname

    @property
    def displayVshortname(self) -> str | None:
        if self.level:
            return f"{self.displayShortname}-{self.level}"
        return self.displayShortname

    def __init__(self) -> None:
        self.hasMetadata: bool = False

        # required metadata
        self.abstract: list[str] = []
        self.ED: str | None = None
        self.level: str | None = None
        self.displayShortname: str | None = None
        self.shortname: str | None = None

        # optional metadata
        self.advisementClass: str = "advisement"
        self.assertionClass: str = "assertion"
        self.assumeExplicitFor: bool = False
        self.atRisk: list[str] = []
        self.audience: list[str] = []
        self.blockElements: list[str] = []
        self.boilerplate: config.BoolSet = config.BoolSet(default=True)
        self.canIUseURLs: list[str] = []
        self.canonicalURL: str | None = None
        self.cgMaturity: str | None = None
        self.cgTransferredTo: str | None = None
        self.complainAbout: config.BoolSet = config.BoolSet(default=False)
        self.customTextMacros: list[tuple[str, str]] = []
        self.customWarningText: list[str] = []
        self.customWarningTitle: str | None = None
        self.darkMode: bool = True
        self.date: date = datetime.utcnow().date()
        self.deadline: date | None = None
        self.defaultHighlight: str | None = None
        self.defaultBiblioDisplay: str = "index"
        self.defaultRefStatus: str | None = None
        self.dieOn: m.MessageLevel | None = None
        self.dieWhen: m.DeathTiming | None = None
        self.editors: list[parsers.Editor] = []
        self.editorTerm: parsers.EditorTerm = parsers.EditorTerm(singular=_tMark("Editor"), plural=_tMark("Editors"))
        self.expires: date | None = None
        self.externalInfotrees: config.BoolSet = config.BoolSet(default=False)
        self.favicon: str | None = None
        self.forceCrossorigin: bool = False
        self.h1: str | None = None
        self.highlightGrammars: dict[str, str] = {}
        self.highlightTheme: str = "monokai"
        self.ignoreCanIUseUrlFailure: list[str] = []
        self.ignoreMDNFailure: list[str] = []
        self.ignoredIdlCase: list[str] = []
        self.ignoredIdlDfns: list[str] = []
        self.ignoredTerms: list[str] = []
        self.ignoredVars: list[str] = []
        self.implementationReport: str | None = None
        self.includeCanIUsePanels: bool = False
        self.includeMdnPanels: bool = False
        self.indent: int = 4
        self.inferCSSDfns: bool = False
        self.informativeClasses: list[str] = []
        self.inlineGithubIssues: bool = False
        self.issueClass: str = "issue"
        self.issues: list[tuple[str, str]] = []
        self.issueTrackerTemplate: str | None = None
        self.language: str | None = None
        self.lineNumbers: bool = False
        self.linkCheckerTimeout: parsers.LinkCheckerTimeout = parsers.LinkCheckerTimeout()
        self.linkDefaults: t.LinkDefaultsT = defaultdict(list)
        self.localBoilerplate: config.BoolSet = config.BoolSet(default=False)
        self.logo: str | None = None
        self.mailingList: str | None = None
        self.mailingListArchives: str | None = None
        self.markupShorthands: config.BoolSet = config.BoolSet(default=False)
        self.maxToCDepth: int | None = None
        self.metadataInclude: config.BoolSet = config.BoolSet(default=True)
        self.metadataOrder: list[str] = ["*", "!*"]
        self.noAbstract: bool = False
        self.noEditor: bool = False
        self.noteClass: str = "note"
        self.opaqueElements: list[str] = []
        self.prepTR: bool = False
        self.previousEditors: list[parsers.Editor] = []
        self.previousVersions: list[parsers.PreviousVersion] = []
        self.publishFiles: list[tuple[str, str]] = []
        self.rawGroup: str | None = None
        self.rawOrg: str | None = None
        self.rawStatus: str | None = None
        self.removeMultipleLinks: bool = False
        self.repository: repository.Repository | None = None
        self.requiredIDs: list[str] = []
        self.slimBuildArtifact: bool = False
        self.statusText: list[str] = []
        self.testSuite: str | None = None
        self.title: str | None = None
        self.toggleDiffs: bool = False
        self.TR: str | None = None
        self.trackingVectorAltText: str = _tMark("(This is a tracking vector.)")
        self.trackingVectorClass: str = "tracking-vector"
        self.trackingVectorImage: str | None = None
        self.trackingVectorImageHeight: str = "64"
        self.trackingVectorImageWidth: str = "46"
        self.trackingVectorTitle: str = _tMark("There is a tracking vector here.")
        self.translateIDs: dict[str, str] = {}
        self.translations: list[parsers.Translation] = []
        self.useDfnPanels: bool = True
        self.useIAutolinks: bool = False
        self.versionHistory: list[str] = []
        self.warning: str | None = None
        self.workStatus: str | None = None
        self.wptDisplay: str = "none"
        self.wptErrors: str = "minimal"
        self.wptPathPrefix: str | None = None
        self.wptTestSuiteUrl: str | None = None
        self.imgAutoSize: bool = True

        self.otherMetadata: dict[str, list[str]] = {}

        self.explicitAttrs: set[str] = set()

    def computeImplicitMetadata(self, doc: t.SpecT) -> None:
        # Do some "computed metadata", based on the value of other metadata.
        # Only call this when you're sure all metadata sources are parsed.

        if doc.doctype.group and doc.doctype.group.name == "BYOS":
            self.boilerplate.default = False
        if not self.repository and doc:
            self.repository = getSpecRepository(doc)
        if (
            isinstance(self.repository, repository.GithubRepository)
            and "feedback-header" in self.boilerplate
            and "repository-issue-tracking" in self.boilerplate
        ):
            self.issues.append(("GitHub", self.repository.formatIssueUrl()))

        if (
            doc.doctype.status
            and doc.doctype.status.name in ("CG-LIVING", "CG-SNAPSHOT")
            and "metadataOrder" not in self.explicitAttrs
        ):
            # The redesign's header box names only the people. Everything else
            # bikeshed would list there -- this version, issue tracking -- is
            # either elsewhere in the box or not part of it at all.
            self.metadataOrder = ["Editor", "Former Editor"]

        self.expires = canonicalizeExpiryDate(self.date, self.expires)

        # for TR document, defaults to TR
        # fallbacks to ED
        if (self.canonicalURL is None or self.canonicalURL == "TR") and self.TR:
            self.canonicalURL = self.TR
        elif (self.canonicalURL is None or self.canonicalURL == "ED") and self.ED:
            self.canonicalURL = self.ED

        if self.displayShortname:
            self.shortname = self.displayShortname.lower()

        if "indent" not in self.explicitAttrs and doc.indentInfo and doc.indentInfo.size:
            self.indent = doc.indentInfo.size

        if self.dieOn:
            m.getState().dieOn = self.dieOn

    def validate(self, doc: t.SpecT) -> bool:
        if doc.doctype.group and doc.doctype.group.name == "BYOS":
            return True

        if not self.hasMetadata:
            m.die("The document requires at least one <pre class=metadata> block.")
            return False

        requiredMd = [
            keys.KNOWN_KEYS["status"],
            keys.KNOWN_KEYS["shortname"],
            keys.KNOWN_KEYS["title"],
        ]

        if doc.doctype.status:
            for mdName in doc.doctype.status.requires:
                if (reqMd := keys.KNOWN_KEYS.get(mdName.lower())) is not None:
                    requiredMd.append(reqMd)
                else:
                    m.warn(
                        f"Programming error: your Status '{doc.doctype.status.fullName()}' claims to require the unknown metadata '{mdName}'. Please report this to the maintainer.",
                    )
        if doc.doctype.group:
            for mdName in doc.doctype.group.requires:
                if (reqMd := keys.KNOWN_KEYS.get(mdName.lower())) is not None:
                    requiredMd.append(reqMd)
                else:
                    m.warn(
                        f"Programming error: your Group '{doc.doctype.group.fullName()}' claims to require the unknown metadata '{mdName}'. Please report this to the maintainer.",
                    )

        if not self.noEditor:
            requiredMd.append(keys.KNOWN_KEYS["editor"])
        if not self.noAbstract:
            requiredMd.append(keys.KNOWN_KEYS["abstract"])

        errors = []
        for md in requiredMd:
            if getattr(self, md.attrName) is None:
                errors.append(f"    Missing '{md.humanName}'")
        if errors:
            m.die("Not all required metadata was provided:\n" + "\n".join(errors))
            return False

        if (
            doc.doctype.status
            and doc.doctype.status.name in ("CG-LIVING", "CG-SNAPSHOT")
            and "cg-foot" in self.boilerplate
            and (doc.doctype.status.name == "CG-SNAPSHOT" or (self.cgMaturity or "draft") != "unmaintained")
            and "CG-ISSUES-URL" not in doc.macros
        ):
            m.warn(
                "Neither 'Issue Tracking' nor 'Repository' is set; the [CG-ISSUES-URL] text macro will not be defined.",
            )
        return True

    def fillTextMacros(
        self,
        macros: t.DefaultDict[str, str],
        doc: t.SpecT,
        *,
        nodeMacros: dict[str, list[h.ParserNode]] | None = None,
        parseHtmlMacros: bool = True,
    ) -> None:
        # Fills up a set of text macros based on metadata.
        # HTML-bearing metadata fields keep their original text in `macros` as a plain-text fallback
        # and (when `parseHtmlMacros=True`) are parsed once into `nodeMacros` for direct injection.
        if self.title:
            macros["TITLE"] = self.title
        if self.h1:
            macros["SPECTITLE"] = self.h1
        elif self.title:
            macros["SPECTITLE"] = self.title
        if self.displayShortname:
            macros["SHORTNAME"] = self.displayShortname
        macros["STATUSTEXT"] = _joinRawLines(self.statusText) if self.statusText else ""
        macros["LEVEL"] = str(self.level)
        if self.displayVshortname:
            macros["VSHORTNAME"] = self.displayVshortname
        if doc.doctype.status and doc.doctype.status.name == "FINDING" and doc.doctype.group:
            macros["LONGSTATUS"] = _t("Finding of the {group}").format(group=doc.doctype.group.name)
        elif doc.doctype.status and doc.doctype.status.name == "DRAFT-FINDING" and doc.doctype.group:
            macros["LONGSTATUS"] = _t("Draft Finding of the {group}").format(group=doc.doctype.group.name)
        elif doc.doctype.status:
            macros["LONGSTATUS"] = doc.doctype.status.longName
        else:
            macros["LONGSTATUS"] = ""
        if doc.doctype.group and doc.doctype.group.name == "W3C" and doc.doctype.status:
            if doc.doctype.status.name in ("LCWD", "FPWD"):
                macros["STATUS"] = "WD"
            elif doc.doctype.status.name in ("NOTE-FPWD", "NOTE-WD"):
                macros["STATUS"] = "DNOTE"
            elif doc.doctype.status.name in ("WG-NOTE", "IG-NOTE"):
                macros["STATUS"] = "NOTE"
            elif doc.doctype.status.name == "NOTE-ED":
                macros["STATUS"] = "ED"
            else:
                macros["STATUS"] = doc.doctype.status.name
        elif doc.doctype.status:
            macros["STATUS"] = doc.doctype.status.name
        if self.workStatus:
            macros["WORKSTATUS"] = self.workStatus
        if doc.doctype.status and doc.doctype.status.name in ("CG-LIVING", "CG-SNAPSHOT"):
            maturity = self.cgMaturity or "draft"
            macros["CG-MATURITY"] = maturity
            macros["CG-MATURITY-LABEL"] = maturity.capitalize()
            if maturity == "transferred" and not self.cgTransferredTo:
                m.warn(
                    "CG Maturity is 'transferred' but CG Transferred To is not set; the notice will not name an organization.",
                )
            macros["CG-TRANSFERRED-TO"] = self.cgTransferredTo or _t("Another organization")
            shortname = self.displayShortname or ""
            macros["CG-SNAPSHOTS-INDEX"] = f"https://incubation.w3.org/specs/{shortname}/snapshots/"
            macros["CG-SNAPSHOT-ADDRESS"] = (
                f"https://incubation.w3.org/specs/{shortname}-{self.date.strftime('%Y%m%d')}/"
            )
            # Where "Get involved" sends feedback. The repository itself is the
            # fallback for a spec with no issue tracker.
            if self.issues:
                macros["CG-ISSUES-URL"] = self.issues[0][1]
            elif self.repository:
                macros["CG-ISSUES-URL"] = self.repository.url
        if self.TR:
            macros["LATEST"] = self.TR
        if self.abstract:
            macros["ABSTRACT"] = _joinRawLines(self.abstract)
        elif self.noAbstract:
            macros["ABSTRACT"] = ""
        macros["YEAR"] = str(self.date.year)
        macros["DATE"] = self.date.strftime(f"{self.date.day} %B %Y")
        macros["DATE-DMMY"] = self.date.strftime(f"{self.date.day} %B %Y")  # same as plain 'DATE'
        macros["CDATE"] = self.date.strftime("%Y%m%d")
        macros["ISODATE"] = self.date.strftime("%Y-%m-%d")
        macros["DATE-MY"] = self.date.strftime("%b %Y")
        macros["DATE-MMY"] = self.date.strftime("%B %Y")
        if isinstance(self.expires, date):
            macros["EXPIRES"] = self.expires.strftime(f"{self.expires.day} %B %Y")
            macros["EXPIRES-DMMY"] = self.expires.strftime(f"{self.expires.day} %B %Y")  # same as plain 'EXPIRES'
            macros["CEXPIRES"] = self.expires.strftime("%Y%m%d")
            macros["ISOEXPIRES"] = self.expires.strftime("%Y-%m-%d")
            macros["EXPIRES-MY"] = self.expires.strftime("%b %Y")
            macros["EXPIRES-MMY"] = self.expires.strftime("%B %Y")
        if self.deadline:
            macros["DEADLINE"] = self.deadline.strftime(f"{self.deadline.day} %B %Y")
            macros["ISODEADLINE"] = self.deadline.strftime("%Y-%m-%d")
        if (
            doc.doctype.org
            and doc.doctype.org.name == "W3C"
            and doc.doctype.status
            and "Date" in doc.doctype.status.requires
        ):
            status_name = doc.doctype.status.name
            if status_name == "NOTE-WD":
                status_name = "DNOTE"
            macros["VERSION"] = (
                f"https://www.w3.org/TR/{macros['YEAR']}/{status_name}-{macros['VSHORTNAME']}-{macros['CDATE']}/"
            )
            macros["HISTORY"] = f"https://www.w3.org/standards/history/{self.displayVshortname}/"
        elif self.ED:
            macros["VERSION"] = self.ED
        if self.warning and len(self.warning) >= 2:
            macros["REPLACEDBY"] = self.warning[1]
        if self.warning and len(self.warning) >= 3:
            macros["SNAPSHOTID"] = self.warning[2]
        if self.warning and len(self.warning) >= 4:
            macros["SNAPSHOTURL"] = self.warning[3]
        if self.logo:
            macros["LOGO"] = self.logo
        if self.repository:
            macros["REPOSITORY"] = self.repository.name or _t("Unnamed Repo")
            macros["REPOSITORYURL"] = self.repository.url
        if self.mailingList:
            macros["MAILINGLIST"] = self.mailingList
        if self.mailingListArchives:
            macros["MAILINGLISTARCHIVES"] = self.mailingListArchives
        if doc.doctype.org and doc.doctype.org.name == "W3C" and doc.doctype.status:
            statusName = doc.doctype.status.name
            if statusName == "FPWD":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/W3C-WD"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#FPWD"
            elif statusName in ("NOTE-FPWD", "NOTE-WD"):
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/W3C-DNOTE"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#DNOTE"
            elif statusName == "FINDING":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/base.css"
                macros["W3C-STATUS-URL"] = "https://tag.w3.org/findings/"
            elif statusName == "DRAFT-FINDING":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/base.css"
                macros["W3C-STATUS-URL"] = "https://tag.w3.org/findings/"
            elif statusName == "CG-DRAFT":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/cg-draft"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#CG-DRAFT"
            elif statusName == "CG-FINAL":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/cg-final"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#CG-FINAL"
            elif statusName == "NOTE-ED":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/W3C-ED"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#ED"
            elif statusName == "STATEMENT":
                macros["W3C-STYLESHEET-URL"] = "https://www.w3.org/StyleSheets/TR/2021/W3C-STMT"
                macros["W3C-STATUS-URL"] = "https://www.w3.org/standards/types/#STMT"
            else:
                macros["W3C-STYLESHEET-URL"] = f"https://www.w3.org/StyleSheets/TR/2021/W3C-{statusName}"
                macros["W3C-STATUS-URL"] = f"https://www.w3.org/standards/types/#{statusName}"
        if self.customWarningText is not None:
            macros["CUSTOMWARNINGTEXT"] = _joinRawLines(self.customWarningText) if self.customWarningText else ""
        if self.customWarningTitle is not None:
            macros["CUSTOMWARNINGTITLE"] = self.customWarningTitle
        # Custom macros (applied before parsing HTML-bearing metadata fields so custom
        # macros expand inside Title/Abstract/Status Text while still winning on name collision).
        customNames: set[str] = set()
        for name, text in self.customTextMacros:
            upper = name.upper()
            macros[upper] = text
            customNames.add(upper)
            if nodeMacros is not None:
                nodeMacros.pop(upper, None)

        if not parseHtmlMacros:
            return

        if nodeMacros is None:
            if self.title and "TITLE" not in customNames:
                macros["TITLE"] = h.parseTitle(
                    self.title,
                    h.ParseConfig.fromSpec(doc, context="Title metadata"),
                    context="Title metadata",
                )
            if (self.h1 or self.title) and "SPECTITLE" not in customNames:
                specTitleText, specTitleCtx = (self.h1, "H1 metadata") if self.h1 else (self.title, "Title metadata")
                assert specTitleText is not None
                macros["SPECTITLE"] = h.parseText(
                    specTitleText,
                    h.ParseConfig.fromSpec(doc, context=specTitleCtx),
                    context=specTitleCtx,
                )
            if self.statusText and "STATUSTEXT" not in customNames:
                macros["STATUSTEXT"] = parsedTextFromRawLines(
                    self.statusText,
                    doc=doc,
                    context="Status Text metadata",
                )
            if self.abstract and "ABSTRACT" not in customNames:
                macros["ABSTRACT"] = parsedTextFromRawLines(
                    self.abstract,
                    doc=doc,
                    context="Abstract metadata",
                )
            if self.customWarningText is not None and "CUSTOMWARNINGTEXT" not in customNames:
                macros["CUSTOMWARNINGTEXT"] = parsedTextFromRawLines(
                    self.customWarningText,
                    doc=doc,
                    context="Custom Warning Text metadata",
                )
            if self.customWarningTitle is not None and "CUSTOMWARNINGTITLE" not in customNames:
                macros["CUSTOMWARNINGTITLE"] = h.parseText(
                    self.customWarningTitle,
                    h.ParseConfig.fromSpec(doc, context="Custom Warning Title metadata"),
                    context="Custom Warning Title metadata",
                )
            return

        parsedTitleNodes: list[h.ParserNode] | None = None
        if self.title and "TITLE" not in customNames:
            parsedTitleNodes = list(
                h.nodesFromHtml(
                    self.title,
                    h.ParseConfig.fromSpec(doc, context="Title metadata"),
                    closeElements=True,
                    context="Title metadata",
                ),
            )
            titleNodes: list[h.ParserNode] = [n for n in parsedTitleNodes if isinstance(n, h.Text)]
            nodeMacros["TITLE"] = titleNodes
            macros["TITLE"] = h.strFromNodes(titleNodes)
        if (self.h1 or self.title) and "SPECTITLE" not in customNames:
            if self.h1:
                nodeMacros["SPECTITLE"] = list(
                    h.nodesFromHtml(
                        self.h1,
                        h.ParseConfig.fromSpec(doc, context="H1 metadata"),
                        closeElements=True,
                        context="H1 metadata",
                    ),
                )
            elif parsedTitleNodes is not None:
                nodeMacros["SPECTITLE"] = parsedTitleNodes
            else:
                assert self.title is not None
                nodeMacros["SPECTITLE"] = list(
                    h.nodesFromHtml(
                        self.title,
                        h.ParseConfig.fromSpec(doc, context="Title metadata"),
                        closeElements=True,
                        context="Title metadata",
                    ),
                )
        if "STATUSTEXT" not in customNames:
            if self.statusText:
                nodeMacros["STATUSTEXT"] = parsedNodesFromRawLines(
                    self.statusText,
                    doc=doc,
                    context="Status Text metadata",
                )
            else:
                nodeMacros.pop("STATUSTEXT", None)
        if "ABSTRACT" not in customNames:
            if self.abstract:
                nodeMacros["ABSTRACT"] = parsedNodesFromRawLines(
                    self.abstract,
                    doc=doc,
                    context="Abstract metadata",
                )
            elif self.noAbstract:
                nodeMacros.pop("ABSTRACT", None)
        if self.customWarningText is not None and "CUSTOMWARNINGTEXT" not in customNames:
            if self.customWarningText:
                nodeMacros["CUSTOMWARNINGTEXT"] = parsedNodesFromRawLines(
                    self.customWarningText,
                    doc=doc,
                    context="Custom Warning Text metadata",
                )
            else:
                nodeMacros.pop("CUSTOMWARNINGTEXT", None)
        if self.customWarningTitle is not None and "CUSTOMWARNINGTITLE" not in customNames:
            nodeMacros["CUSTOMWARNINGTITLE"] = list(
                h.nodesFromHtml(
                    self.customWarningTitle,
                    h.ParseConfig.fromSpec(doc, context="Custom Warning Title metadata"),
                    closeElements=True,
                    context="Custom Warning Title metadata",
                ),
            )


def _joinRawLines(lines: list[str]) -> str:
    return "".join(line.rstrip() + "\n" for line in lines)


def parsedNodesFromRawLines(lines: list[str], doc: t.SpecT, context: str) -> list[h.ParserNode]:
    if len(lines) == 0:
        return []
    return list(
        h.nodesFromHtml(
            _joinRawLines(lines),
            h.ParseConfig.fromSpec(doc, context=context),
            closeElements=True,
            context=context,
            blockMarkdown=True,
        ),
    )


def parsedTextFromRawLines(lines: list[str], doc: t.SpecT, context: str) -> str:
    if len(lines) == 0:
        return ""
    return h.strFromNodes(parsedNodesFromRawLines(lines, doc=doc, context=context))


def parse(text: str, *, extracted: h.ExtractedMetadata | None = None) -> MetadataLayer:
    # Extracts all <pre/xmp class=metadata> blocks near the start of the document
    # using the HTML parser and parses their key: value lines.
    # Returns a sparse MetadataLayer object.
    if extracted is None:
        extracted = h.extractMetadata(text)

    md = MetadataLayer()
    for block in extracted.blocks:
        md.hasMetadata = True
        lastKey: str | None = None
        multilineVal = False
        inComment = False
        commentStartLine: int | None = None
        startLine = block.startTag.endLine
        for offset, lineText in enumerate(block.data.splitlines(keepends=True)):
            lineNum = startLine + offset
            if inComment:
                endIdx = lineText.find("-->")
                if endIdx != -1:
                    inComment = False
                    if lineText[endIdx + 3 :].strip() != "":
                        m.die(
                            "Significant text isn't allowed after '-->' closing a comment in metadata.",
                            lineNum=lineNum,
                        )
                continue
            if lineText.startswith("<!--"):
                endIdx = lineText.find("-->", 4)
                if endIdx != -1:
                    if lineText[endIdx + 3 :].strip() != "":
                        m.die(
                            "Significant text isn't allowed after '-->' closing a comment in metadata.",
                            lineNum=lineNum,
                        )
                else:
                    inComment = True
                    commentStartLine = lineNum
                continue
            stripped = lineText.strip()
            # Skip newlines except for multiline blocks
            if stripped == "" and not multilineVal:
                continue
            if lastKey and (stripped == "" or re.match(r"\s+", lineText)):
                # empty lines, or lines that start with 1+ spaces, continue previous key
                md.addData(lastKey, lineText, lineNum=lineNum)
            else:
                match = re.match(r"([^:]+):(.*)", lineText)
                if match:
                    key = match[1].strip()
                    val = match[2].strip()
                    mdEntry = keys.KNOWN_KEYS.get(key.lower())
                    if mdEntry and mdEntry.multiline:
                        multilineVal = True
                    elif key.startswith("!"):
                        multilineVal = True
                    else:
                        multilineVal = False
                    md.addData(key, val, lineNum=lineNum)
                    lastKey = key
                else:
                    m.die(
                        f"Incorrectly formatted metadata line:\n{lineText}",
                        lineNum=lineNum,
                    )
                    continue
        if inComment:
            m.die("Unclosed HTML comment in metadata block.", lineNum=commentStartLine)
    if extracted.h1Title is not None and "title" not in md.values:
        md.addData("Title", extracted.h1Title, lineNum=extracted.h1Line)
    return md


_MIN_INDENT_LINES = 20
_MAX_INDENT_STEP = 8
_OPAQUE_OPEN_RE = re.compile(
    r"<(" + "|".join(sorted(h.DEFAULT_OPAQUE_ELEMENTS)) + r")(?=[\s>/]|$)",
    re.I,
)
_OPAQUE_CLOSE_RES: dict[str, re.Pattern[str]] = {
    tag: re.compile(rf"</{tag}(?=[\s>]|$)", re.I) for tag in h.DEFAULT_OPAQUE_ELEMENTS
}
_FENCE_OPEN_RE = re.compile(r"(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"(`{3,}|~{3,})[ \t]*$")
_LIST_MARKER_START_CHARS = frozenset("*+-:0123456789")
_LIST_MARKER_RE = re.compile(r"(?:(?:-?[0-9]+)\.|[*+-]|:{1,2})(?:[ \t]+|$)")
# Single-space-separated ordered/dd markers (e.g. `1. `, `:: `) whose wrapped prose often aligns
# to the marker width (3 spaces) rather than the document's indent unit. Markers padded with extra
# spaces (like `1.  `) are intentionally excluded so they still count as 4-space indentation.
_HANG_MARKER_RE = re.compile(r"(?:(?:-?[0-9]+)\.|::) (?=\S)")


class _IndentFrame(t.NamedTuple):
    indent: int
    hangLen: int
    isHang: bool


@dataclasses.dataclass
class IndentInfo:
    size: int | None = None
    char: str | None = None
    spaceLines: int = 0
    tabLines: int = 0
    neitherLines: int = 0

    def tooShort(self) -> bool:
        return (self.spaceLines + self.tabLines) < _MIN_INDENT_LINES


def _iterIndentLines(text: str) -> t.Iterator[tuple[str, str]]:
    """Yield `(line, lstripped)` for non-blank lines outside opaque elements, fenced blocks, and HTML comments.

    Opening `<pre>`/`<xmp>`/`<script>`/`<style>` and fence lines are still yielded because their own
    leading whitespace belongs to the surrounding document; only their bodies and closing lines are skipped.
    """
    inOpaqueClose: re.Pattern[str] | None = None
    inFenceChar = ""
    inFenceLen = 0
    inComment = False
    for line in text.splitlines():
        if inOpaqueClose is not None:
            if "</" in line and inOpaqueClose.search(line):
                inOpaqueClose = None
            continue
        if inFenceChar:
            stripped = line.lstrip(" \t")
            if stripped and stripped[0] == inFenceChar:
                if (fm := _FENCE_CLOSE_RE.match(stripped)) and len(fm.group(1)) >= inFenceLen:
                    inFenceChar = ""
            continue
        if inComment:
            if "-->" in line:
                inComment = False
            continue
        stripped = line.lstrip(" \t")
        if not stripped:
            continue
        firstCh = stripped[0]
        if firstCh == "<" and stripped.startswith("<!--"):
            if "-->" not in stripped[4:]:
                inComment = True
            continue
        yield line, stripped
        if firstCh == "<":
            if rm := _OPAQUE_OPEN_RE.match(stripped):
                closeRe = _OPAQUE_CLOSE_RES[rm.group(1).lower()]
                if not closeRe.search(stripped, rm.end()):
                    inOpaqueClose = closeRe
        elif firstCh in ("`", "~"):
            if (fm := _FENCE_OPEN_RE.match(stripped)) and not (firstCh == "`" and "`" in fm.group(2)):
                inFenceChar = firstCh
                inFenceLen = len(fm.group(1))


def inferIndent(text: str, excludeSpans: dict[int, int] | None = None) -> IndentInfo:
    """Infer the document's indentation character (`" "` or `"\\t"`) and space indent width (1-8).

    Skips blank lines, HTML comments, and the bodies of opaque elements and fenced code blocks
    (which often use a different style from the surrounding spec, e.g. 2-space IDL in a 1-space or
    4-space spec). For space-indented documents, maintains a stack of enclosing indent levels and
    counts each line's step above its nearest shallower enclosing line, so 1-space indentation and
    deeply nested 4-space indentation are both measured directly instead of by divisibility.
    """
    if excludeSpans:
        nonMetadataParts: list[str] = []
        pos = 0
        for spanStart, spanEnd in sorted(excludeSpans.items()):
            nonMetadataParts.append(text[pos:spanStart])
            pos = spanEnd
        nonMetadataParts.append(text[pos:])
        indentText = "".join(nonMetadataParts)
    else:
        indentText = text

    info = IndentInfo()
    steps: Counter[int] = Counter()
    allSteps: Counter[int] = Counter()
    stack: list[_IndentFrame] = [_IndentFrame(0, 0, False)]

    for line, stripped in _iterIndentLines(indentText):
        lead = line[0]
        if lead == "\t":
            info.tabLines += 1
            stack = [_IndentFrame(0, 0, False)]
            continue
        if lead == " ":
            info.spaceLines += 1
            spaceCount = len(line) - len(stripped)
            if "\t" in line[:spaceCount]:
                continue
        else:
            info.neitherLines += 1
            spaceCount = 0

        while stack[-1].indent > spaceCount:
            stack.pop()

        firstCh = stripped[0]
        isList = firstCh in _LIST_MARKER_START_CHARS and _LIST_MARKER_RE.match(stripped) is not None
        hangLen = 0
        if isList and firstCh not in ("*", "+"):
            if hm := _HANG_MARKER_RE.match(stripped):
                hangLen = len(hm.group(0))

        if spaceCount == 0:
            stack = [_IndentFrame(0, hangLen, False)]
            continue

        top = stack[-1]
        if top.indent == spaceCount:
            step = spaceCount - stack[-2].indent
            isHang = top.isHang and not isList
            stack[-1] = _IndentFrame(spaceCount, hangLen, isHang)
        else:
            step = spaceCount - top.indent
            isHang = step == top.hangLen and not isList
            stack.append(_IndentFrame(spaceCount, hangLen, isHang))

        if 1 <= step <= _MAX_INDENT_STEP:
            allSteps[step] += 1
            if not isHang:
                steps[step] += 1

    if info.tooShort():
        return info
    info.char = "\t" if info.spaceLines < info.tabLines else " "
    if info.char == " " and info.spaceLines >= _MIN_INDENT_LINES:
        chosen = steps or allSteps
        if chosen:
            # Break exact ties toward the smaller step so valid narrower indents aren't rejected.
            info.size = max(chosen, key=lambda k: (chosen[k], -k))
    return info


def fromCommandLine(overrides: list[str]) -> MetadataLayer:
    # Given a list of strings representing command-line arguments,
    # finds the args that correspond to metadata keys
    # and fills a MetadataLayer accordingly.
    md = MetadataLayer()
    for o in overrides:
        match = re.match(r"--md-([^ =]+)=(.+)", o)
        if not match:
            # Not a metadata key
            continue
        # Convert the key into a metadata name
        key = match.group(1).replace("-", " ")
        val = match.group(2).strip()
        md.addData(key, val)
    return md


def fromJson(data: str, source: str) -> MetadataLayer:
    md = MetadataLayer()
    try:
        defaults = json.loads(data)
    except json.JSONDecodeError as e:
        if data != "":
            if source == "computed-metadata":
                m.die(
                    f"Error loading computed-metadata JSON.\nCheck if you need to JSON-escape some characters in a text macro?\n{e}",
                )
            else:
                m.die(f"Error loading {source} JSON:\n{e}")
        return md
    for key, val in defaults.items():
        if isinstance(val, str):
            md.addData(key, val)
        elif isinstance(val, list):
            for indivVal in val:
                md.addData(key, indivVal)
        else:
            m.die(f"JSON metadata values must be strings or arrays of strings. '{key}' is something else.")
            return md
    return md


def getSpecRepository(doc: t.SpecT) -> repository.Repository | None:
    """
    Attempts to find the name of the repository the spec is a part of.
    Currently only searches for GitHub repos.
    Returns a "shortname" of the repo, and the full url.
    """
    if doc and doc.inputSource and doc.inputSource.hasDirectory():
        return repository.getGithubRepositoryFromGitDir(doc.inputSource.directory())
    return None


def canonicalizeExpiryDate(base: date, expires: timedelta | datetime | date | None) -> date | None:
    if expires is None:
        return None
    if isinstance(expires, timedelta):
        return base + expires
    if isinstance(expires, datetime):
        return expires.date()
    if isinstance(expires, date):
        return expires
    # Lazy-imported only for ISO-8601 `Duration` (e.g. `Expires: P3M`); stdlib types exit above
    # without paying `isodate` import cost (ruff TID253).
    from isodate import Duration

    if isinstance(expires, Duration):
        return t.cast(date, base + expires)
    m.die(f"Unexpected expiry type: canonicalizeExpiryDate({base}, {expires})")
    return None


def parseDoc(doc: t.SpecT) -> None:
    # Look through the doc for any additional metadata information that might be needed.
    if (
        "feedback-header" in doc.md.boilerplate
        and "issues-index" in doc.md.boilerplate
        and h.hasByClass(doc, doc.md.issueClass)
    ):
        # There's at least one inline issue.
        doc.md.issues.append((_t("Inline In Spec"), "#issues-index"))


def merge(*layers: MetadataLayer | None) -> MetadataLayer:
    """Associatively combine sparse metadata layers from lowest to highest precedence."""
    merged = MetadataLayer()
    merged.hasMetadata = any(layer.hasMetadata for layer in layers if layer is not None)
    for layer in layers:
        if layer is None:
            continue
        for attr in layer.resets:
            merged.resets.add(attr)
            merged.values.pop(attr, None)
        for attr, val in layer.values.items():
            entry = keys.ATTR_METADATA[attr]
            if attr in merged.values:
                merged.values[attr] = entry.merge.combine(merged.values[attr], val)
            else:
                merged.values[attr] = entry.merge.copy(val)
        for k in layer.otherResets:
            merged.otherResets.add(k)
            merged.otherMetadata.pop(k, None)
        for k, vals in layer.otherMetadata.items():
            merged.otherMetadata.setdefault(k, []).extend(vals)
    return merged


# Seeded initial flags for accumulative metadata keys, applied beneath all caller layers
# so MetadataManager() stays bare empty for every accumulator and `Reset Metadata` drops them uniformly.
_DEFAULT_LAYER: MetadataLayer = (
    MetadataLayer()
    .addParsedData(
        "Complain About",
        {
            "mixed-indents": True,
            "missing-exposed": True,
            "missing-manual-idl-dfns": True,
            "unmatched-idl-dfns": True,
        },
    )
    .addParsedData(
        "Markup Shorthands",
        {
            "css": True,
            "dfn": True,
            "biblio": True,
            "markdown-block": True,
            "markup": True,
            "http": True,
            "idl": True,
            "cddl": True,
            "algorithm": True,
            "repository-links": True,
        },
    )
)


def resolve(*layers: MetadataLayer | None) -> MetadataManager:
    """Apply metadata layers (lowest to highest precedence) onto built-in defaults."""
    userLayers = merge(*layers)
    combined = merge(_DEFAULT_LAYER, userLayers)
    md = MetadataManager()
    md.hasMetadata = combined.hasMetadata
    for attr, val in combined.values.items():
        entry = keys.ATTR_METADATA[attr]
        setattr(md, attr, entry.merge.apply(getattr(md, attr), val))
    md.explicitAttrs = set(userLayers.values)
    md.otherMetadata = {k: list(v) for k, v in combined.otherMetadata.items()}
    return md
