from __future__ import annotations

import dataclasses

from . import parsers
from .joins import MergeStrategy


@dataclasses.dataclass
class Metadata:
    humanName: str
    attrName: str
    merge: MergeStrategy
    parse: parsers.ParseFunc
    multiline: bool = False


_KNOWN_METADATA: tuple[Metadata, ...] = (
    Metadata("Abstract", "abstract", MergeStrategy.LIST, parsers.parseLiteralList, multiline=True),
    Metadata("Advisement Class", "advisementClass", MergeStrategy.VALUE, parsers.parseHtmlClass),
    Metadata("Assertion Class", "assertionClass", MergeStrategy.VALUE, parsers.parseHtmlClass),
    Metadata("Assume Explicit For", "assumeExplicitFor", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("At Risk", "atRisk", MergeStrategy.LIST, parsers.parseLiteralList),
    Metadata("Audience", "audience", MergeStrategy.LIST, parsers.parseAudience),
    Metadata("Block Elements", "blockElements", MergeStrategy.LIST, parsers.parseCommaSeparated),
    Metadata("Boilerplate", "boilerplate", MergeStrategy.BOOL_SET, parsers.parseBoilerplate),
    Metadata("Can I Use URL", "canIUseURLs", MergeStrategy.LIST, parsers.parseLiteralList),
    Metadata("Canonical URL", "canonicalURL", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("CG Maturity", "cgMaturity", MergeStrategy.VALUE, parsers.parseCgMaturity),
    Metadata("CG Transferred To", "cgTransferredTo", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Complain About", "complainAbout", MergeStrategy.BOOL_SET, parsers.parseComplainAbout),
    Metadata(
        "Custom Warning Text",
        "customWarningText",
        MergeStrategy.LIST,
        parsers.parseLiteralList,
        multiline=True,
    ),
    Metadata("Custom Warning Title", "customWarningTitle", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Dark Mode", "darkMode", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Date", "date", MergeStrategy.VALUE, parsers.parseDate),
    Metadata("Deadline", "deadline", MergeStrategy.VALUE, parsers.parseDate),
    Metadata("Default Biblio Display", "defaultBiblioDisplay", MergeStrategy.VALUE, parsers.parseBiblioDisplay),
    Metadata(
        "Default Biblio Status",
        "defaultRefStatus",
        MergeStrategy.VALUE,
        parsers.parseRefStatus,
    ),  # synonym of "Default Ref Status"
    Metadata("Default Highlight", "defaultHighlight", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Default Ref Status", "defaultRefStatus", MergeStrategy.VALUE, parsers.parseRefStatus),
    Metadata("Die On", "dieOn", MergeStrategy.VALUE, parsers.parseDieOn),
    Metadata("Die When", "dieWhen", MergeStrategy.VALUE, parsers.parseDieWhen),
    Metadata("ED", "ED", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Editor", "editors", MergeStrategy.LIST, parsers.parseEditor),
    Metadata("Editor Term", "editorTerm", MergeStrategy.VALUE, parsers.parseEditorTerm),
    Metadata("Expires", "expires", MergeStrategy.VALUE, parsers.parseDateOrDuration),
    Metadata("External Infotrees", "externalInfotrees", MergeStrategy.BOOL_SET, parsers.parseExternalInfotrees),
    Metadata("Favicon", "favicon", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Force Crossorigin", "forceCrossorigin", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Former Editor", "previousEditors", MergeStrategy.LIST, parsers.parseEditor),
    Metadata("Group", "rawGroup", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("H1", "h1", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Highlight Grammar", "highlightGrammars", MergeStrategy.DICT, parsers.parseHighlightGrammar),
    Metadata("Highlight Theme", "highlightTheme", MergeStrategy.VALUE, parsers.parseHighlightTheme),
    Metadata("Ignore Can I Use URL Failure", "ignoreCanIUseUrlFailure", MergeStrategy.LIST, parsers.parseLiteralList),
    Metadata("Ignore MDN Failure", "ignoreMDNFailure", MergeStrategy.LIST, parsers.parseIgnoreMdnFailure),
    Metadata("Ignored IDL Case", "ignoredIdlCase", MergeStrategy.LIST, parsers.parseIgnoredIdlCase),
    Metadata("Ignored IDL Dfns", "ignoredIdlDfns", MergeStrategy.LIST, parsers.parseIgnoredIdlDfns),
    Metadata("Ignored Terms", "ignoredTerms", MergeStrategy.LIST, parsers.parseCommaSeparated),
    Metadata("Ignored Vars", "ignoredVars", MergeStrategy.LIST, parsers.parseCommaSeparated),
    Metadata("Image Auto Size", "imgAutoSize", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Implementation Report", "implementationReport", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Include Can I Use Panels", "includeCanIUsePanels", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Include MDN Panels", "includeMdnPanels", MergeStrategy.VALUE, parsers.parseSoftBoolean),
    Metadata("Indent", "indent", MergeStrategy.VALUE, parsers.parseInteger),
    Metadata("Infer CSS Dfns", "inferCSSDfns", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Informative Classes", "informativeClasses", MergeStrategy.LIST, parsers.parseCommaSeparated),
    Metadata("Inline GitHub Issues", "inlineGithubIssues", MergeStrategy.VALUE, parsers.parseInlineGithubIssues),
    Metadata("Issue Class", "issueClass", MergeStrategy.VALUE, parsers.parseHtmlClass),
    Metadata("Issue Tracker Template", "issueTrackerTemplate", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Issue Tracking", "issues", MergeStrategy.LIST, parsers.parseLinkedText),
    Metadata("Language", "language", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Level", "level", MergeStrategy.VALUE, parsers.parseLevel),
    Metadata("Line Numbers", "lineNumbers", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Link Checker Timeout", "linkCheckerTimeout", MergeStrategy.VALUE, parsers.parseLinkCheckerTimeout),
    Metadata("Link Defaults", "linkDefaults", MergeStrategy.DD_LIST, parsers.parseLinkDefaults),
    Metadata("Local Boilerplate", "localBoilerplate", MergeStrategy.BOOL_SET, parsers.parseBoolishList),
    Metadata("Logo", "logo", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Mailing List Archives", "mailingListArchives", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Mailing List", "mailingList", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Markup Shorthands", "markupShorthands", MergeStrategy.BOOL_SET, parsers.parseMarkupShorthands),
    Metadata("Max ToC Depth", "maxToCDepth", MergeStrategy.VALUE, parsers.parseMaxToCDepth),
    Metadata("Metadata Include", "metadataInclude", MergeStrategy.BOOL_SET, parsers.parseBoolishList),
    Metadata("Metadata Order", "metadataOrder", MergeStrategy.VALUE, parsers.parseMetadataOrder),
    Metadata("No Abstract", "noAbstract", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("No Editor", "noEditor", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Note Class", "noteClass", MergeStrategy.VALUE, parsers.parseHtmlClass),
    Metadata("Opaque Elements", "opaqueElements", MergeStrategy.LIST, parsers.parseCommaSeparated),
    Metadata("Org", "rawOrg", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Prepare For TR", "prepTR", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Previous Version", "previousVersions", MergeStrategy.LIST, parsers.parsePreviousVersion),
    Metadata("Publish File", "publishFiles", MergeStrategy.LIST, parsers.parsePublishFile),
    Metadata("Remove Multiple Links", "removeMultipleLinks", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Repository", "repository", MergeStrategy.VALUE, parsers.parseRepository),
    Metadata("Required IDs", "requiredIDs", MergeStrategy.LIST, parsers.parseIdList),
    Metadata("Revision", "level", MergeStrategy.VALUE, parsers.parseLevel),
    Metadata("Shortname", "displayShortname", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Slim Build Artifact", "slimBuildArtifact", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Status Text", "statusText", MergeStrategy.LIST, parsers.parseLiteralList, multiline=True),
    Metadata("Status", "rawStatus", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Test Suite", "testSuite", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Text Macro", "customTextMacros", MergeStrategy.LIST, parsers.parseTextMacro),
    Metadata("Title", "title", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Toggle Diffs", "toggleDiffs", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("TR", "TR", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Tracking Vector Class", "trackingVectorClass", MergeStrategy.VALUE, parsers.parseLiteralOrNone),
    Metadata("Tracking Vector Image", "trackingVectorImage", MergeStrategy.VALUE, parsers.parseLiteralOrNone),
    Metadata("Tracking Vector Image Width", "trackingVectorImageWidth", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Tracking Vector Image Height", "trackingVectorImageHeight", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Tracking Vector Alt Text", "trackingVectorAltText", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Tracking Vector Title", "trackingVectorTitle", MergeStrategy.VALUE, parsers.parseLiteral),
    Metadata("Translate IDs", "translateIDs", MergeStrategy.DICT, parsers.parseTranslateIDs),
    Metadata("Translation", "translations", MergeStrategy.LIST, parsers.parseTranslation),
    Metadata("URL", "ED", MergeStrategy.VALUE, parsers.parseLiteral),  # URL is a synonym for ED
    Metadata("Use <i> Autolinks", "useIAutolinks", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Use Dfn Panels", "useDfnPanels", MergeStrategy.VALUE, parsers.parseBoolean),
    Metadata("Version History", "versionHistory", MergeStrategy.LIST, parsers.parseLiteralList),
    Metadata("Warning", "warning", MergeStrategy.VALUE, parsers.parseWarning),
    Metadata("Work Status", "workStatus", MergeStrategy.VALUE, parsers.parseWorkStatus),
    Metadata("WPT Display", "wptDisplay", MergeStrategy.VALUE, parsers.parseWptDisplay),
    Metadata("WPT Errors", "wptErrors", MergeStrategy.VALUE, parsers.parseWptErrors),
    Metadata("WPT Path Prefix", "wptPathPrefix", MergeStrategy.VALUE, parsers.parseLiteral),
)

KNOWN_KEYS: dict[str, Metadata] = {md.humanName.lower(): md for md in _KNOWN_METADATA}
ATTR_METADATA: dict[str, Metadata] = {}
for _md in _KNOWN_METADATA:
    ATTR_METADATA.setdefault(_md.attrName, _md)
