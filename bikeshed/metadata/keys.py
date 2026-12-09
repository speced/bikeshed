from __future__ import annotations

import dataclasses
from functools import partial

from .. import t
from . import joins, parsers


@dataclasses.dataclass
class Metadata:
    humanName: str
    attrName: str
    join: t.Callable[[t.Any, t.Any], t.Any]
    parse: parsers.ParseFunc
    multiline: bool = False


_KNOWN_METADATA: tuple[Metadata, ...] = (
    Metadata("Abstract", "abstract", joins.joinList, parsers.parseLiteralList, multiline=True),
    Metadata(
        "Advisement Class",
        "advisementClass",
        joins.joinValue,
        partial(parsers.parseHtmlClass, default="advisement"),
    ),
    Metadata(
        "Assertion Class",
        "assertionClass",
        joins.joinValue,
        partial(parsers.parseHtmlClass, default="assertion"),
    ),
    Metadata("Assume Explicit For", "assumeExplicitFor", joins.joinValue, parsers.parseBoolean),
    Metadata("At Risk", "atRisk", joins.joinList, parsers.parseLiteralList),
    Metadata("Audience", "audience", joins.joinList, parsers.parseAudience),
    Metadata("Block Elements", "blockElements", joins.joinList, parsers.parseCommaSeparated),
    Metadata("Boilerplate", "boilerplate", joins.joinBoolSet, parsers.parseBoilerplate),
    Metadata("Can I Use URL", "canIUseURLs", joins.joinList, parsers.parseLiteralList),
    Metadata("Canonical URL", "canonicalURL", joins.joinValue, parsers.parseLiteral),
    Metadata("CG Maturity", "cgMaturity", joins.joinValue, parsers.parseCgMaturity),
    Metadata("CG Transferred To", "cgTransferredTo", joins.joinValue, parsers.parseLiteral),
    Metadata("Complain About", "complainAbout", joins.joinBoolSet, parsers.parseComplainAbout),
    Metadata(
        "Custom Warning Text",
        "customWarningText",
        joins.joinList,
        parsers.parseLiteralList,
        multiline=True,
    ),
    Metadata(
        "Custom Warning Title",
        "customWarningTitle",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata("Dark Mode", "darkMode", joins.joinValue, parsers.parseBoolean),
    Metadata("Date", "date", joins.joinValue, parsers.parseDate),
    Metadata("Deadline", "deadline", joins.joinValue, parsers.parseDate),
    Metadata(
        "Default Biblio Display",
        "defaultBiblioDisplay",
        joins.joinValue,
        parsers.parseBiblioDisplay,
    ),
    Metadata(
        "Default Biblio Status",
        "defaultRefStatus",
        joins.joinValue,
        parsers.parseRefStatus,
    ),  # synonym of "Default Ref Status"
    Metadata("Default Highlight", "defaultHighlight", joins.joinValue, parsers.parseLiteral),
    Metadata("Default Ref Status", "defaultRefStatus", joins.joinValue, parsers.parseRefStatus),
    Metadata("Die On", "dieOn", joins.joinValue, parsers.parseDieOn),
    Metadata("Die When", "dieWhen", joins.joinValue, parsers.parseDieWhen),
    Metadata("ED", "ED", joins.joinValue, parsers.parseLiteral),
    Metadata("Editor", "editors", joins.joinList, parsers.parseEditor),
    Metadata("Editor Term", "editorTerm", joins.joinValue, parsers.parseEditorTerm),
    Metadata("Expires", "expires", joins.joinValue, parsers.parseDateOrDuration),
    Metadata(
        "External Infotrees",
        "externalInfotrees",
        joins.joinBoolSet,
        parsers.parseExternalInfotrees,
    ),
    Metadata("Favicon", "favicon", joins.joinValue, parsers.parseLiteral),
    Metadata("Force Crossorigin", "forceCrossorigin", joins.joinValue, parsers.parseBoolean),
    Metadata("Former Editor", "previousEditors", joins.joinList, parsers.parseEditor),
    Metadata("Group", "rawGroup", joins.joinValue, parsers.parseLiteral),
    Metadata("H1", "h1", joins.joinValue, parsers.parseLiteral),
    Metadata(
        "Highlight Grammar",
        "highlightGrammars",
        joins.joinDict,
        parsers.parseHighlightGrammar,
    ),
    Metadata("Highlight Theme", "highlightTheme", joins.joinValue, parsers.parseHighlightTheme),
    Metadata(
        "Ignore Can I Use URL Failure",
        "ignoreCanIUseUrlFailure",
        joins.joinList,
        parsers.parseLiteralList,
    ),
    Metadata(
        "Ignore MDN Failure",
        "ignoreMDNFailure",
        joins.joinList,
        parsers.parseIgnoreMdnFailure,
    ),
    Metadata("Ignored Terms", "ignoredTerms", joins.joinList, parsers.parseCommaSeparated),
    Metadata("Ignored Vars", "ignoredVars", joins.joinList, parsers.parseCommaSeparated),
    Metadata("Image Auto Size", "imgAutoSize", joins.joinValue, parsers.parseBoolean),
    Metadata(
        "Implementation Report",
        "implementationReport",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata(
        "Include Can I Use Panels",
        "includeCanIUsePanels",
        joins.joinValue,
        parsers.parseBoolean,
    ),
    Metadata("Include MDN Panels", "includeMdnPanels", joins.joinValue, parsers.parseSoftBoolean),
    Metadata("Indent", "indent", joins.joinValue, parsers.parseInteger),
    Metadata("Infer CSS Dfns", "inferCSSDfns", joins.joinValue, parsers.parseBoolean),
    Metadata(
        "Informative Classes",
        "informativeClasses",
        joins.joinList,
        parsers.parseCommaSeparated,
    ),
    Metadata(
        "Inline GitHub Issues",
        "inlineGithubIssues",
        joins.joinValue,
        parsers.parseInlineGithubIssues,
    ),
    Metadata(
        "Inline Tag Command",
        "inlineTagCommands",
        joins.joinDict,
        parsers.parseInlineTagCommand,
    ),
    Metadata(
        "Issue Class",
        "issueClass",
        joins.joinValue,
        partial(parsers.parseHtmlClass, default="issue"),
    ),
    Metadata(
        "Issue Tracker Template",
        "issueTrackerTemplate",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata("Issue Tracking", "issues", joins.joinList, parsers.parseLinkedText),
    Metadata("Level", "level", joins.joinValue, parsers.parseLevel),
    Metadata("Line Numbers", "lineNumbers", joins.joinValue, parsers.parseBoolean),
    Metadata(
        "Link Checker Timeout",
        "linkCheckerTimeout",
        joins.joinValue,
        parsers.parseLinkCheckerTimeout,
    ),
    Metadata("Link Defaults", "linkDefaults", joins.joinDdList, parsers.parseLinkDefaults),
    Metadata(
        "Local Boilerplate",
        "localBoilerplate",
        joins.joinBoolSet,
        partial(parsers.parseBoolishList, default=False),
    ),
    Metadata("Logo", "logo", joins.joinValue, parsers.parseLiteral),
    Metadata(
        "Mailing List Archives",
        "mailingListArchives",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata("Mailing List", "mailingList", joins.joinValue, parsers.parseLiteral),
    Metadata(
        "Markup Shorthands",
        "markupShorthands",
        joins.joinBoolSet,
        parsers.parseMarkupShorthands,
    ),
    Metadata("Max ToC Depth", "maxToCDepth", joins.joinValue, parsers.parseMaxToCDepth),
    Metadata(
        "Metadata Include",
        "metadataInclude",
        joins.joinBoolSet,
        partial(parsers.parseBoolishList, default=True),
    ),
    Metadata("Metadata Order", "metadataOrder", joins.joinValue, parsers.parseMetadataOrder),
    Metadata("No Abstract", "noAbstract", joins.joinValue, parsers.parseBoolean),
    Metadata("No Editor", "noEditor", joins.joinValue, parsers.parseBoolean),
    Metadata(
        "Note Class",
        "noteClass",
        joins.joinValue,
        partial(parsers.parseHtmlClass, default="note"),
    ),
    Metadata("Opaque Elements", "opaqueElements", joins.joinList, parsers.parseCommaSeparated),
    Metadata("Org", "rawOrg", joins.joinValue, parsers.parseLiteral),
    Metadata("Prepare For TR", "prepTR", joins.joinValue, parsers.parseBoolean),
    Metadata("Previous Version", "previousVersions", joins.joinList, parsers.parsePreviousVersion),
    Metadata(
        "Remove Multiple Links",
        "removeMultipleLinks",
        joins.joinValue,
        parsers.parseBoolean,
    ),
    Metadata("Repository", "repository", joins.joinValue, parsers.parseRepository),
    Metadata("Required IDs", "requiredIDs", joins.joinList, parsers.parseIdList),
    Metadata("Revision", "level", joins.joinValue, parsers.parseLevel),
    Metadata("Shortname", "displayShortname", joins.joinValue, parsers.parseLiteral),
    Metadata("Slim Build Artifact", "slimBuildArtifact", joins.joinValue, parsers.parseBoolean),
    Metadata("Status Text", "statusText", joins.joinList, parsers.parseLiteralList, multiline=True),
    Metadata("Status", "rawStatus", joins.joinValue, parsers.parseLiteral),
    Metadata("Test Suite", "testSuite", joins.joinValue, parsers.parseLiteral),
    Metadata("Text Macro", "customTextMacros", joins.joinList, parsers.parseTextMacro),
    Metadata("Title", "title", joins.joinValue, parsers.parseLiteral),
    Metadata("Toggle Diffs", "toggleDiffs", joins.joinValue, parsers.parseBoolean),
    Metadata("TR", "TR", joins.joinValue, parsers.parseLiteral),
    Metadata(
        "Tracking Vector Class",
        "trackingVectorClass",
        joins.joinValue,
        parsers.parseLiteralOrNone,
    ),
    Metadata(
        "Tracking Vector Image",
        "trackingVectorImage",
        joins.joinValue,
        parsers.parseLiteralOrNone,
    ),
    Metadata(
        "Tracking Vector Image Width",
        "trackingVectorImageWidth",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata(
        "Tracking Vector Image Height",
        "trackingVectorImageHeight",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata(
        "Tracking Vector Alt Text",
        "trackingVectorAltText",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata(
        "Tracking Vector Title",
        "trackingVectorTitle",
        joins.joinValue,
        parsers.parseLiteral,
    ),
    Metadata("Translate IDs", "translateIDs", joins.joinDdList, parsers.parseTranslateIDs),
    Metadata("Translation", "translations", joins.joinList, parsers.parseTranslation),
    Metadata("URL", "ED", joins.joinValue, parsers.parseLiteral),  # URL is a synonym for ED
    Metadata("Use <i> Autolinks", "useIAutolinks", joins.joinValue, parsers.parseBoolean),
    Metadata("Use Dfn Panels", "useDfnPanels", joins.joinValue, parsers.parseBoolean),
    Metadata("Version History", "versionHistory", joins.joinList, parsers.parseLiteralList),
    Metadata("Warning", "warning", joins.joinValue, parsers.parseWarning),
    Metadata("Work Status", "workStatus", joins.joinValue, parsers.parseWorkStatus),
    Metadata("WPT Display", "wptDisplay", joins.joinValue, parsers.parseWptDisplay),
    Metadata("WPT Errors", "wptErrors", joins.joinValue, parsers.parseWptErrors),
    Metadata("WPT Path Prefix", "wptPathPrefix", joins.joinValue, parsers.parseLiteral),
)

KNOWN_KEYS: dict[str, Metadata] = {md.humanName.lower(): md for md in _KNOWN_METADATA}
