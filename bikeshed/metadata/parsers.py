# pylint: disable=unused-argument

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from .. import config, constants, h, highlight, repository, t
from .. import messages as m
from ..h.parser import preds
from ..unset import UNSET

if t.TYPE_CHECKING:

    class ParseFunc(t.Protocol):
        def __call__(self, key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> t.Any: ...

    from ..stringEnum import StringEnum


def parseLiteral(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str:
    return val


def isValidHtmlClass(val: str) -> bool:
    """Return True if `val` is a single valid HTML class token (non-empty, no whitespace, controls, or noncharacters)."""
    if not val:
        return False
    return not any(
        ch.isspace() or preds.isControl(ch) or preds.isNoncharacter(ch) or 0xD800 <= ord(ch) <= 0xDFFF for ch in val
    )


def parseHtmlClass(
    key: str,
    val: str,
    lineNum: str | int | None = None,
    *,
    reporter: m.MessagesState,
) -> str | t.UnsetT:
    val = val.strip()
    if isValidHtmlClass(val):
        return val
    reporter.die(
        f"'{key}' must be a single valid HTML class name (non-empty, with no whitespace or control characters). Got '{val}'.",
        lineNum=lineNum,
    )
    return UNSET


def parseLiteralOrNone(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | None:
    if val.lower() == "none":
        return None
    return val


def parseLiteralCaseless(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str:
    return val.lower()


def parseLiteralList(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    return [val]


def parseFixedList[ValT: str](
    key: str,
    val: str,
    validValues: t.Sequence[ValT],
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> ValT | t.UnsetT:
    val = val.lower()
    for valid in validValues:
        if val == valid:
            return valid
    printableValues = config.englishFromList(f"'{x}'" for x in validValues)
    reporter.die(
        f"{key} metadata only accepts the values {printableValues}. Got '{val}'.",
        lineNum=lineNum,
    )
    return UNSET


def parseStringEnum(
    key: str,
    val: str,
    enum: StringEnum,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> str | t.UnsetT:
    val = val.strip().lower()
    if val in enum:
        return val
    printableValues = config.englishFromList(f"'{x}'" for x in list(enum))
    reporter.die(f"'{key}' must be {printableValues}. Got '{val}'", lineNum=lineNum)
    return UNSET


def parseDate(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> date | t.UnsetT:
    if val == "now":
        return datetime.utcnow().date()
    try:
        return datetime.strptime(val, "%Y-%m-%d").date()
    except ValueError:
        reporter.die(f'The {key} field must be in the format YYYY-MM-DD - got "{val}" instead.', lineNum=lineNum)
        return UNSET


def parseDateOrDuration(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> date | timedelta | t.UnsetT | None:
    if val == "now":
        return datetime.utcnow().date()
    if val == "never" or boolish(val) is False:
        return None
    try:
        if val.startswith("P"):
            from isodate import parse_duration

            return t.cast(timedelta, parse_duration(val))
        return datetime.strptime(val, "%Y-%m-%d").date()
    except ValueError:
        reporter.die(
            f"The {key} field must be an ISO 8601 duration, a date in the format YYYY-MM-DD, now, never, false, no, n, or off. Got '{val}' instead.",
            lineNum=lineNum,
        )
        return UNSET


def parseLevel(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str:
    val = val.lower().strip()
    if val == "none":
        return ""
    return val.strip()


def parseInteger(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> int:
    return int(val)


def parseBoolean(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> bool | t.UnsetT:
    b = boolish(val)
    if b is None:
        reporter.die(
            f"The {key} field must be true/false, yes/no, y/n, or on/off. Got '{val}' instead.",
            lineNum=lineNum,
        )
        return UNSET
    return b


def parseSoftBoolean(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> bool | t.Literal["maybe"] | t.UnsetT:
    b = boolish(val)
    if b is not None:
        return b
    if val.lower() in ["maybe", "if possible", "if needed"]:
        return "maybe"
    reporter.die(f"The {key} field must be boolish, or 'maybe'. Got '{val}' instead.", lineNum=lineNum)
    return UNSET


def parseBoolishList(
    key: str,
    val: str,
    lineNum: str | int | None = None,
    *,
    validLabels: t.AbstractSet[str] | None = None,
    extraValues: dict[str, bool] | None = None,
    reporter: m.MessagesState,
) -> dict[str, bool]:
    # Parses "label <boolish>, label <boolish>" into an explicit flag delta dict.
    # validLabels gives an allowlist of valid labels (by default, anything is accepted).
    # extraValues gives alternate boolish strings you want to allow, such as {"omit": False}.
    flags: dict[str, bool] = {}

    if extraValues is None:
        extraValues = {}
    vals = [v.strip() for v in val.split(",")]
    for v in vals:
        name, _, boolstring = v.strip().rpartition(" ")
        if not name or not boolstring:
            reporter.die(f"{key} metadata pieces are a label followed by a boolish. Got:\n{v}", lineNum=lineNum)
            continue
        if validLabels and name not in validLabels:
            reporter.die(
                f"Unknown {key} label '{name}'. Valid values are:\n{config.englishFromList(validLabels, "or")}",
                lineNum=lineNum,
            )
            continue
        if boolstring in extraValues:
            flags[name] = extraValues[boolstring]
        else:
            onoff = boolish(boolstring)
            if isinstance(onoff, bool):
                flags[name] = onoff
            else:
                reporter.die(f"{key} metadata pieces are a label followed by a boolish. Got:\n{v}", lineNum=lineNum)
                continue
    return flags


def boolish(val: str) -> bool | None:
    if val.lower() in ("true", "yes", "y", "on"):
        return True
    if val.lower() in ("false", "no", "n", "off"):
        return False
    return None


def parseWarning(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> tuple[str, ...] | t.UnsetT:
    if val.lower() == "obsolete":
        return ("warning-obsolete",)
    if val.lower() == "not ready":
        return ("warning-not-ready",)
    if val.lower() == "custom":
        return ("warning-custom",)
    match = re.match(r"Commit +([^ ]+) +(.+) +replaced by +(.+)", val, re.I)
    if match:
        return "warning-commit", match.group(3), match.group(1), match.group(2)
    match = re.match(r"Branch +([^ ]+) +(.+) +replaced by +(.+)", val, re.I)
    if match:
        return "warning-branch", match.group(3), match.group(1), match.group(2)
    match = re.match(r"Replaced By +(.+)", val, re.I)
    if match:
        return "warning-replaced-by", match.group(1)
    match = re.match(r"New Version +(.+)", val, re.I)
    if match:
        return "warning-new-version", match.group(1)
    reporter.die(
        f"""Unknown value "{val}" for "{key}" metadata. Expected one of:
  obsolete
  not ready
  replaced by [new url]
  new version [new url]
  commit [snapshot id] [snapshot url] replaced by [master url]
  branch [branch name] [branch url] replaced by [master url]
  custom""",
        lineNum=lineNum,
    )
    return UNSET


@dataclasses.dataclass(slots=True)
class Editor:
    name: str
    w3cid: str | None = None
    org: str | None = None
    orglink: str | None = None
    link: str | None = None
    email: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class EditorTerm:
    singular: str
    plural: str


@dataclasses.dataclass(slots=True)
class Translation:
    langCode: str
    url: str
    name: str | None = None
    nativeName: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class PreviousVersionUrl:
    url: str


@dataclasses.dataclass(frozen=True, slots=True)
class PreviousVersionBiblio:
    key: str | None = None


type PreviousVersion = PreviousVersionUrl | PreviousVersionBiblio


def parseEditor(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[Editor]:
    pieces = [h.unescape(piece.strip()) for piece in val.split(",")]

    def looksLinkish(string: str) -> bool:
        return bool(re.match(r"\w+:", string)) or looksEmailish(string)

    def looksEmailish(string: str) -> bool:
        return bool(re.match(r".+@.+\..+", string))

    data = Editor(name=pieces[0])
    # Handle well-known pieces, split off the ambiguous ones
    ambiguousPieces = []
    for piece in pieces[1:]:
        if re.match(r"w3cid \d+$", piece) and data.w3cid is None:
            data.w3cid = piece[6:]
        else:
            ambiguousPieces.append(piece)
    if len(ambiguousPieces) == 3 and looksLinkish(ambiguousPieces[1]) and looksLinkish(ambiguousPieces[2]):
        # [org, email, url] or [org, url, email]
        data.org = ambiguousPieces[0]
        if looksEmailish(ambiguousPieces[1]):
            data.email = ambiguousPieces[1]
            data.link = ambiguousPieces[2]
        else:
            data.link = ambiguousPieces[1]
            data.email = ambiguousPieces[2]
    elif len(ambiguousPieces) == 2 and looksLinkish(ambiguousPieces[0]) and looksLinkish(ambiguousPieces[1]):
        # [email, url] or [url, email]
        if looksEmailish(ambiguousPieces[0]):
            data.email = ambiguousPieces[0]
            data.link = ambiguousPieces[1]
        else:
            data.link = ambiguousPieces[0]
            data.email = ambiguousPieces[1]
    elif len(ambiguousPieces) == 2 and looksLinkish(ambiguousPieces[1]):
        # [org, email] or [org, url]
        data.org = ambiguousPieces[0]
        if looksEmailish(ambiguousPieces[1]):
            data.email = ambiguousPieces[1]
        else:
            data.link = ambiguousPieces[1]
    elif len(ambiguousPieces) == 1:
        # [org], [email], or [url]
        if looksLinkish(ambiguousPieces[0]):
            if looksEmailish(ambiguousPieces[0]):
                data.email = ambiguousPieces[0]
            else:
                data.link = ambiguousPieces[0]
        else:
            data.org = ambiguousPieces[0]
    elif len(ambiguousPieces) == 0:
        pass
    else:
        reporter.die(
            f"'{key}' format is '<name>, <company>?, <email-or-contact-page>?'. Got:\n{val}",
            lineNum=lineNum,
        )
        return []
    # Check if the org ends with a link
    if data.org is not None and " " in data.org and looksLinkish(data.org.split()[-1]):
        pieces = data.org.split()
        data.orglink = pieces[-1]
        data.org = " ".join(pieces[:-1])
    # Check if the name ends with an ID.
    # TODO: remove this, it's redundant with the "w3cid ####" piece
    if data.name and re.search(r"\s\d+$", data.name):
        pieces = data.name.split()
        data.w3cid = pieces[-1]
        data.name = " ".join(pieces[:-1])
    return [data]


def parseCommaSeparated(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    return [term.strip().lower() for term in val.split(",")]


def parseIgnoredIdlCase(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    return [term.lower() for term in config.splitForValues(val)]


def parseIgnoredIdlDfns(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    return config.splitForValues(val)


def parseIdList(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    terms = [term.strip() for term in val.split(",")]
    if terms and terms[-1] == "":
        terms.pop()
    ids: list[str] = []
    for term in terms:
        if term:
            ids.append(term)
        else:
            reporter.warn(f"'{key}' contains an empty entry (extra comma).", lineNum=lineNum)
    return ids


def parseLinkDefaults(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> t.LinkDefaultsT:
    defaultSpecs: t.LinkDefaultsT = defaultdict(list)
    for default in val.split(","):
        match = re.match(
            r"^([\w\d-]+)  (?:\s+\( ({}) (?:\s+(snapshot|current))? \) )  \s+(.*)$".format(
                "|".join(config.dfnTypes.union(["dfn"])),
            ),
            default.strip(),
            re.X,
        )
        if match:
            spec = match.group(1).lower()
            type = match.group(2)
            status = match.group(3)
            terms = match.group(4).split("/")
            dfnFor = None
            for term in terms:
                text = term.strip()
                if not text.isascii():
                    text = h.unfixTypography(text)
                if type in config.lowercaseTypes:
                    text = text.lower()
                defaultSpecs[text].append((spec, type, status, dfnFor))
        else:
            reporter.die(
                f"'{key}' is a comma-separated list of '<spec> (<dfn-type>) <terms>'. Got:\n{default}",
                lineNum=lineNum,
            )
            continue
    return defaultSpecs


def parseBoilerplate(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> dict[str, bool]:
    boilerplate: dict[str, bool] = {}
    for command in val.split(","):
        pieces = command.lower().strip().split()
        if len(pieces) != 2:
            reporter.die(
                f"Boilerplate metadata pieces are a boilerplate label and a boolean. Got:\n{command}",
                lineNum=lineNum,
            )
            continue
        if pieces[0] == "omit":
            # legacy syntax; allows "omit foo" in addition to the normal "foo off"/etc
            boilerplate[pieces[1]] = False
        else:
            onoff = boolish(pieces[1])
            if onoff is None:
                reporter.die(
                    f"Boilerplate metadata pieces are a boilerplate label and a boolean. Got:\n{command}",
                    lineNum=lineNum,
                )
                continue
            boilerplate[pieces[0]] = onoff
    return boilerplate


def parseBiblioDisplay(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    return parseStringEnum(key, val, constants.biblioDisplay, lineNum, reporter=reporter)


def parseRefStatus(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    # Legacy term that used to be allowed
    if val.strip().lower() == "dated":
        return "snapshot"
    return parseStringEnum(key, val, constants.refStatus, lineNum, reporter=reporter)


def parseComplainAbout(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> dict[str, bool]:
    validLabels = frozenset(
        [
            "missing-example-ids",
            "broken-links",
            "accidental-2119",
            "missing-exposed",
            "missing-manual-idl-dfns",
            "mixed-indents",
            "unmatched-idl-dfns",
        ],
    )
    return parseBoolishList(key, val.lower(), validLabels=validLabels, lineNum=lineNum, reporter=reporter)


def parseExternalInfotrees(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> dict[str, bool]:
    return parseBoolishList(
        key,
        val.lower(),
        validLabels=frozenset(["anchors.bsdata", "link-defaults.infotree"]),
        lineNum=lineNum,
        reporter=reporter,
    )


def parseLinkedText(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> list[tuple[str, str]]:
    # Parses anything defined as "text url, text url, text url" into a list of 2-tuples.
    entries = []
    vals = [v.strip() for v in val.split(",")]
    for v in vals:
        pieces = v.rsplit(" ", 1)
        entries.append((pieces[0], pieces[1]))
    return entries


def parseMarkupShorthands(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> dict[str, bool]:
    # Format is comma-separated list of shorthand category followed by boolean.
    validCategories = frozenset(
        [
            "algorithm",
            "biblio",
            "cddl",
            "css",
            "dfn",
            "http",
            "idl",
            "macros-in-autolinks",
            "markdown",
            "markdown-block",
            "markdown-blockquotes",
            "markdown-inline",
            "markdown-escapes",
            "markup",
            "repository-links",
        ],
    )
    ret = parseBoolishList(key, val.lower(), lineNum=lineNum, validLabels=validCategories, reporter=reporter)
    # markdown is an alias for markdown-inline.
    # TODO: convert all specs to use markdown-inline, and then turn markdown
    # into a shorthand for markdown-*.
    if ret.get("markdown") is True:
        ret["markdown-inline"] = True
        del ret["markdown"]
    return ret


def parseInlineGithubIssues(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> t.Literal[False] | str | t.UnsetT:
    val = val.lower()
    if val in ["title", "full"]:
        return val
    b = boolish(val)
    if b is None:
        reporter.die(f"{key} must be 'title', 'full' or a boolish value. Got: '{val}'", lineNum=lineNum)
        return UNSET
    if b is True:
        return "full"
    return False


def parseTextMacro(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> list[tuple[str, str]]:
    # Each Text Macro line is just a macro name (must be uppercase)
    # followed by the text it expands to.
    try:
        name, text = val.lstrip().split(None, 1)
    except ValueError:
        reporter.die(
            f"Text Macro lines must contain a macro name followed by the macro text. Got:\n{val}",
            lineNum=lineNum,
        )
        return []
    if not re.match(r"[A-Z0-9-]+$", name):
        reporter.die(f"Text Macro names must be all-caps and alphanumeric. Got '{name}'", lineNum=lineNum)
        return []
    return [(name, text)]


def parseWorkStatus(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    return parseFixedList(
        key,
        val,
        ["completed", "stable", "testing", "refining", "revising", "exploring", "rewriting", "abandoned"],
        lineNum,
        reporter=reporter,
    )


def parseRepository(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> repository.Repository | t.UnsetT:
    # Shortname followed by url, or just url.
    # If just url, I'll try to recognize the shortname from it; otherwise it's the url again.
    val = val.strip()
    pieces = val.split(None, 1)
    if len(pieces) == 2:
        return repository.UnknownRepository(url=pieces[0], name=pieces[1])
    if len(pieces) == 1:
        # Try to recognize a GitHub url
        ghRepo = repository.parseGithubRepositoryUrl(val)
        if ghRepo is not None:
            return ghRepo
        # If you just provide a user/repo pair, assume it's a github.com repo.
        # Will provide ways to opt into other repos when people care.
        match = re.match(r"([\w-]+)/([\w.-]+)$", val)
        if match and match.group(2) not in (".", ".."):
            return repository.GithubRepository("com", *match.groups())
        # Otherwise just use the url as the shortname
        return repository.UnknownRepository(url=val)
    reporter.die(f"Repository must be a url, optionally followed by a shortname. Got '{val}'", lineNum=lineNum)
    return UNSET


def parseTranslateIDs(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> dict[str, str]:
    translations = {}
    for v in val.split(","):
        pieces = v.strip().split()
        if len(pieces) != 2:
            reporter.die(f"‘Translate IDs’ values must be an old ID followed by a new ID. Got '{v}'", lineNum=lineNum)
            continue
        old, new = pieces
        translations[old] = new
    return translations


def parseTranslation(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> list[Translation]:
    # Format is <lang-code> <url> [ [ , name <name-in-spec-lang> ] || [ , native-name <name-in-the-lang> ] ]?
    pieces = val.split(",")
    if not (1 <= len(pieces) <= 3):
        reporter.die(
            f"Format of a Translation line is <lang-code> <url> [ [ , name <name-in-spec-lang> ] || [ , native-name <name-in-the-lang> ] ]?. Got:\n{val}",
            lineNum=lineNum,
        )
        return []
    firstParts = pieces[0].split()
    if len(firstParts) != 2:
        reporter.die(
            f"First part of a Translation line must be a lang-code followed by a url. Got:\n{pieces[0]}",
            lineNum=lineNum,
        )
        return []
    langCode, url = firstParts
    name = None
    nativeName = None
    for piece in pieces[1:]:
        k, v = piece.split(None, 1)
        if k.lower() == "name":
            name = v
        elif k.lower() == "native-name":
            nativeName = v
        else:
            reporter.die(
                f"Later parts of a Translation line must start with 'name' or 'native-name'. Got:\n{piece}",
                lineNum=lineNum,
            )
    return [Translation(langCode=langCode, url=url, name=name, nativeName=nativeName)]


def parseAudience(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    # WG21 value
    values = [x.strip().upper() for x in val.strip().split(",")]
    if len(values) == 1 and values[0] == "ALL":
        return ["all"]
    elif len(values) >= 1:
        ret = []
        namedAudiences = {"CWG", "LWG", "EWG", "LEWG", "DIRECTION"}
        pseudonymAudiences = {
            "Concurrency": "SG1",
            "Modules": "SG2",
            "Networking": "SG4",
            "TM": "SG5",
            "Numerics": "SG6",
            "Reflection": "SG7",
            "FeatureTesting": "SG10",
            "UB": "SG12",
            "HMI": "SG13",
            "LowLatency": "SG14",
            "Tooling": "SG15",
            "Unicode": "SG16",
            "EWGI": "SG17",
            "LEWGI": "SG18",
            "MachineLearning": "SG19",
            "Education": "SG20",
            "Contracts": "SG21",
        }
        for v in values:
            if v in namedAudiences:
                ret.append(v)
            elif v in pseudonymAudiences:
                ret.append(pseudonymAudiences[v])
            elif re.match(r"WG\d+|SG\d+", v):
                ret.append(v)
            else:
                reporter.die(f"Unknown 'Audience' value '{v}'.", lineNum=lineNum)
                continue
        return ret
    else:
        reporter.die("Audience metadata must have at least one value if specified.")
        return []


def parseEditorTerm(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> EditorTerm | t.UnsetT:
    values = [x.strip() for x in val.strip().split(",")]
    if len(values) == 2:
        return EditorTerm(singular=values[0], plural=values[1])
    reporter.die(
        f"Editor Term metadata must be two comma-separated terms, giving the singular and plural term for editors. Got '{val}'.",
        lineNum=lineNum,
    )
    return UNSET


def parseMaxToCDepth(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> int | t.UnsetT | None:
    if val.lower() == "none":
        return None
    try:
        v = int(val)
    except ValueError:
        reporter.die(
            f"Max ToC Depth metadata must be 'none' or an integer 1-5. Got '{val}'.",
            lineNum=lineNum,
        )
        return UNSET
    if not (1 <= v <= 5):
        reporter.die(
            f"Max ToC Depth metadata must be 'none' or an integer 1-5. Got '{val}'.",
            lineNum=lineNum,
        )
        return UNSET
    return v


def parseMetadataOrder(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    pieces = [x.strip() for x in val.split(",")]
    return pieces


def parseWptDisplay(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    return parseFixedList(key, val, ["none", "inline", "open", "closed"], lineNum, reporter=reporter)


def parseWptErrors(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    return parseFixedList(key, val, ["minimal", "verbose"], lineNum, reporter=reporter)


def parsePreviousVersion(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> list[PreviousVersion]:
    biblioMatch = re.match(r"from biblio(\s+\S+)?", val.lower())
    if biblioMatch:
        return [PreviousVersionBiblio(biblioMatch.group(1).strip() if biblioMatch.group(1) else None)]
    return [PreviousVersionUrl(val)]


def parseDieOn(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> m.MessageLevel | t.UnsetT:
    return parseFixedList(key, val, list(m.MESSAGE_LEVELS.keys()), lineNum, reporter=reporter)


def parseDieWhen(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> m.DeathTiming | t.UnsetT:
    return parseFixedList(key, val, m.DEATH_TIMING, lineNum, reporter=reporter)


def parseIgnoreMdnFailure(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> list[str]:
    vals = [x.strip() for x in val.split(",")]
    vals = [x[1:] if x.startswith("#") else x for x in vals]
    return vals


@dataclasses.dataclass
class LinkCheckerTimeout:
    each: int | float = 5
    total: int | float = 10


def parseLinkCheckerTimeout(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> LinkCheckerTimeout | t.UnsetT:
    vals = val.strip().split()
    if len(vals) != 2:
        reporter.die(f"Link Checker Timeout metadata needs exactly two numbers. Got: '{val}'.", lineNum=lineNum)
        return UNSET
    try:
        each = float(vals[0])
        total = float(vals[1])
    except ValueError:
        reporter.die(f"Link Checker Timeout metadata needs exactly two numbers. Got: '{val}'.", lineNum=lineNum)
        return UNSET
    return LinkCheckerTimeout(each, total)


def parseCgMaturity(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    return parseFixedList(key, val, ["draft", "transferred", "unmaintained"], lineNum, reporter=reporter)


def parseHighlightGrammar(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> dict[str, str]:
    vals = val.strip().split(maxsplit=1)
    if len(vals) != 2:
        reporter.die(
            f"Highlight Grammar metadata must be of the form '<grammar-name> <file-path>', got '{val}'.",
            lineNum=lineNum,
        )
        return {}
    return {vals[0]: vals[1]}


def parseHighlightTheme(key: str, val: str, lineNum: str | int | None, *, reporter: m.MessagesState) -> str | t.UnsetT:
    val = val.strip().lower()
    if val not in highlight.grammarmanager.SUPPORTED_THEMES:
        reporter.die(
            f"Unknown Highlight Theme '{val}'. Supported themes are: {', '.join(sorted(highlight.grammarmanager.SUPPORTED_THEMES))}.",
            lineNum=lineNum,
        )
        return UNSET
    return val


def _splitQuotedPaths(val: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(val)
    while i < n:
        while i < n and val[i].isspace():
            i += 1
        if i >= n:
            break
        if val[i] in ('"', "'"):
            quote = val[i]
            i += 1
            chars: list[str] = []
            while i < n and val[i] != quote:
                if val[i] == "\\" and i + 1 < n and val[i + 1] in (quote, "\\"):
                    chars.append(val[i + 1])
                    i += 2
                else:
                    chars.append(val[i])
                    i += 1
            if i >= n:
                msg = f"unclosed {quote} quote"
                raise ValueError(msg)
            i += 1
            if i < n and not val[i].isspace():
                msg = f"expected whitespace after closing {quote} quote"
                raise ValueError(msg)
            tokens.append("".join(chars))
        else:
            start = i
            while i < n and not val[i].isspace():
                i += 1
            tokens.append(val[start:i])
    return tokens


def parsePublishFile(
    key: str,
    val: str,
    lineNum: str | int | None,
    *,
    reporter: m.MessagesState,
) -> list[tuple[str, str]]:
    try:
        parts = _splitQuotedPaths(val)
    except ValueError as e:
        reporter.die(f"Invalid {key} metadata ({e}). Got '{val}'.", lineNum=lineNum)
        return []
    if len(parts) == 1:
        src = dest = parts[0]
    elif len(parts) == 2:
        src, dest = parts[0], parts[1]
    else:
        reporter.die(
            f"{key} metadata must be '<source-path>' or '<source-path> <dest-path>'. Got '{val}'.",
            lineNum=lineNum,
        )
        return []
    if not src:
        reporter.die(f"{key} source path must not be empty. Got '{val}'.", lineNum=lineNum)
        return []
    destSegments = dest.replace("\\", "/").split("/")
    if (
        dest.startswith(("/", "\\"))
        or bool(re.match(r"^[A-Za-z]:", dest))
        or ".." in destSegments
        or all(seg in ("", ".") for seg in destSegments)
    ):
        reporter.die(
            f"{key} destination path must be a relative path within the publish bundle (no leading slash or '..'). Got '{dest}'.",
            lineNum=lineNum,
        )
        return []
    return [(src, dest)]
