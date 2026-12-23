"""CSS autolink shorthand and production grammar parsers (`<<production>>`, `''maybe''`, `'propdesc'`, and `.prod` grammar symbols)."""

from __future__ import annotations

import re

from ... import config, t
from ..tree import Element
from .autolinks import parseLinkText
from .macros import replaceMacrosInText
from .nodes import EndTag, ParserNode, RawText, SafeText, StartTag
from .result import Err, Ok, isOk
from .stream import Stream

if t.TYPE_CHECKING:
    from ...messages import MessagesState
    from .result import ResultT
    from .stream import ExperimentalNodesFn, ResultGeneratorFn

PROD_PROPDESC_RE = re.compile(r"^'(?:(\S*)/)?([\w*-]+)(?:!!([\w-]+))?'$")
PROD_FUNC_RE = re.compile(r"^(?:(\S*)/)?([\w*-]+\(\))$")
PROD_ATRULE_RE = re.compile(r"^(?:(\S*)/)?(@[\w*-]+)$")
PROD_TYPE_RE = re.compile(
    r"""
    ^(?:(\S*)/)?
    (\S+)
    (?:\s+
        \[\s*
        ([-−]?(?:\d+[\w-]*|∞|[Ii]nfinity|&infin;|&\#8734;))\s*
        ,\s*
        ([-−]?(?:\d+[\w-]*|∞|[Ii]nfinity|&infin;|&\#8734;))\s*
        \]\s*
    )?$
    """,
    re.X,
)
TYPEWITHARGS_RE = re.compile(
    r"""
    ^(?:(\S*)/)?
    (\S+)
    \s*\[([^\]]*)\]\s*$
    """,
    re.X,
)

MAYBE_DECL_RE = re.compile(r"(@[\w-]+/)?([\w-]+)$")
MAYBE_VAL_RE = re.compile(r"^(?:(\S*)/)?(\S[^!]*)(?:!!([\w-]+))?$")

# Allow `[` and `]` inside names for `macros-in-autolinks` (e.g. `'[MACRO]'`),
# and an empty `for` alternative `(@...|)/` for explicit empty-for `'/prop'`.
AUTOLINK_PROPDESC_RE = re.compile(
    r"""
    (?:(@[\w\[\]-]+|)/)?
    ([\w*\[\]-]+)
    (?:!!([\w\[\]-]+))?
    """,
    flags=re.X,
)

PROD_GRAMMAR_START_CHARS = "#{?!*+|&,"
PROD_GRAMMAR_START_SET = frozenset(PROD_GRAMMAR_START_CHARS)

_PROD_HASH_MULT_RE = re.compile(r"#\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\}")
_PROD_MULT_RE = re.compile(r"\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\}")
# Trailing `'` checks at the match sites avoid linking quoted literal delim tokens like `','`, `'+'`, `'||'`.
# Stream mode (`<pre class=prod>`) accepts HTML entity-encoded `&&`; raw-text mode (`<xmp>`/fenced) matches literal `&&`.
_PROD_AMP_ENTITY_RE = re.compile(r"&amp;|&#38;|&#[xX]0*26;")
_PROD_DOUBLE_AMP_RE = re.compile(r"&&|&amp;&amp;|&#38;&#38;|&#[xX]0*26;&#[xX]0*26;")
_PROD_QUOTED_LITERAL_RE = re.compile(
    r"'(?:(?:[^'\s<&\[\\]|&&|&amp;&amp;|&#38;&#38;|&#[xX]0*26;&#[xX]0*26;)+|#?\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\})'",
)
_PROD_GRAMMAR_TEXT_RE = re.compile(
    r"'(?:[^'\s]+|#?\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\})'"
    + r"|#\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\}"
    + r"|\{\s*\d+(?:\s*,(?:\s*\d+)?)?\s*\}"
    + r"|\|\||\||&&|[?!#*+,]",
)
_WORD_CHAR_RE = re.compile(r"\w")
_RANGE_NUM_RE = re.compile(r"(\d+)([\w-]*)")


class RangeBound(t.NamedTuple):
    """One parsed bound of a CSS range notation (`[min, max]`)."""

    formatted: str
    value: float | int


def parseCSSProduction(
    s: Stream,
    start: int,
    *,
    reporter: MessagesState,
) -> ResultT[ParserNode | list[ParserNode]]:
    """Parse a CSS grammar production autolink (`<<type>>`, `<<'prop'>>`, `<<func()>>`, `<<@rule>>`, or ranged/parameterized types)."""
    if s.slice(start, start + 2) != "<<":
        return Err(start)
    textStart = start + 2

    text, textEnd, _ = s.skipTo(textStart, ">>")
    if text is None:
        reporter.die(
            "Saw the start of a CSS production (like <<foo>>), but couldn't find the end.",
            lineNum=s.loc(start),
        )
        failNode = SafeText.fromStream(s, start, start + 2)
        return Ok(failNode, start + 2)
    elif "\n" in text:
        reporter.die(
            "Saw the start of a CSS production (like <<foo>>), but couldn't find the end on the same line.",
            lineNum=s.loc(start),
        )
        failNode = SafeText.fromStream(s, start, start + 2)
        return Ok(failNode, start + 2)
    elif "<" in text or ">" in text:
        # Allow <<boolean [<<foo>>]>>
        if "[" in text:
            argVal, endOfArg, _ = s.skipTo(textEnd, "]")
            endVal, newTextEnd, _ = s.skipTo(endOfArg, ">>") if argVal is not None else (None, endOfArg, True)
            if argVal is None or endVal is None:
                reporter.die(
                    "It seems like you wrote a CSS production with an argument (like <<foo [<<bar>>]>>), but either included more [] in the argument, or otherwise messed up the syntax.",
                    lineNum=s.loc(start),
                )
                return Ok(SafeText.fromStream(s, start, start + 2), start + 2)
            textEnd = newTextEnd
            text = s.slice(textStart, textEnd)
        else:
            reporter.die(
                "It seems like you wrote a CSS production (like <<foo>>), but there's more markup inside of it, or you didn't close it properly.",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, start + 2), start + 2)
    nodeEnd = textEnd + 2

    el = Element.newEmpty("a")
    el.bsAutolinkSyntax = s.slice(start, nodeEnd)
    el.classes = {"production"}
    el.rareBs = {"bs-opaque": ""}
    if match := PROD_PROPDESC_RE.match(text):
        linkFor, lt, linkType = match.groups()
        if linkFor == "":
            linkFor = "/"
        if linkType is None:
            linkType = "property" if linkFor is None else "propdesc"
        elif linkType not in ("property", "descriptor"):
            reporter.die(
                f"Shorthand <<{match[0]}>> gives type as '{linkType}', but only 'property' and 'descriptor' are allowed.",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, nodeEnd), nodeEnd)
        el.attrs = {"data-link-type": linkType}
        el.bsLt = lt
        if linkFor is not None:
            el.bsLinkFor = linkFor
        text = f"<'{lt}'>"
    elif match := PROD_FUNC_RE.match(text):
        linkFor, lt = match.groups()
        el.attrs = {"data-link-type": "function"}
        el.bsLt = lt
        if linkFor is not None:
            el.bsLinkFor = linkFor
        text = f"<{lt}>"
    elif match := PROD_ATRULE_RE.match(text):
        linkFor, lt = match.groups()
        el.attrs = {"data-link-type": "at-rule"}
        el.bsLt = lt
        if linkFor is not None:
            el.bsLinkFor = linkFor
        text = f"<{lt}>"
    elif match := PROD_TYPE_RE.match(text):
        linkFor, term, rangeStart, rangeEnd = match.groups()
        el.attrs = {"data-link-type": "type"}
        el.bsLt = f"<{term}>"
        if linkFor is not None:
            el.bsLinkFor = linkFor
        if rangeStart is not None:
            startBound = parseRangeComponent(s, textStart + match.start(3), rangeStart, reporter=reporter)
            endBound = parseRangeComponent(s, textStart + match.start(4), rangeEnd, reporter=reporter)
            if startBound is None or endBound is None:
                reporter.die(f"Shorthand <<{text}>> has an invalid range.", lineNum=s.loc(start))
                return Ok(SafeText.fromStream(s, start, nodeEnd), nodeEnd)
            elif startBound.value >= endBound.value:
                reporter.die(
                    f"Shorthand <<{text}>> has a range whose start is equal or greater than its end.",
                    lineNum=s.loc(start),
                )
                # Getting this wrong is an error, but shouldn't stop
                # the link from working, so continue on if you can.
            text = f"<{term} [{startBound.formatted},{endBound.formatted}]>"
        else:
            text = f"<{term}>"
    elif match := TYPEWITHARGS_RE.match(text):
        linkFor, term, arg = match.groups()
        el.bsLt = f"<{term}>"
        el.attrs = {"data-link-type": "type"}
        if linkFor is not None:
            el.bsLinkFor = linkFor
        if "<<" in arg:
            arg = arg.replace("<<", "<").replace(">>", ">")
        text = f"<{term}[{arg}]>"
    else:
        reporter.die(f"Shorthand <<{text}>> does not match any recognized shorthand grammar.", lineNum=s.loc(start))
        return Ok(SafeText.fromStream(s, start, nodeEnd), nodeEnd)

    startTag = StartTag.fromElement(el, s, start, textStart)
    contents = SafeText.fromStream(s, textStart, textEnd, text)
    endTag = EndTag.fromStream(s, textEnd, nodeEnd, startTag)
    return Ok([startTag, contents, endTag], nodeEnd)


def parseRangeComponent(s: Stream, i: int, val: str, *, reporter: MessagesState) -> RangeBound | None:
    """Parse one bound of a CSS range notation (`[min, max]`)"""
    sign = ""
    signVal = 1
    num: float | int
    val = val.strip()
    if val[0] in ["-", "−"]:
        sign = "-"
        signVal = -1
        val = val[1:]

    lowerVal = val.lower()
    if lowerVal == "infinity":
        val = "∞"
    elif lowerVal in ("&infin;", "&#8734;"):
        reporter.warn(
            f"Infinite ranges should be written as 'infinity' or '∞', not an HTML entity. (Got {val})",
            lineNum=s.loc(i),
        )
        val = "∞"
    if val == "∞":
        return RangeBound(sign + val, signVal * float("inf"))

    match = _RANGE_NUM_RE.match(val)
    if match is None:
        return None
    digits, unit = match.groups()
    num = int(digits) * signVal
    val = str(num)

    return RangeBound(val + unit, num)


def parseCSSMaybe(
    s: Stream,
    start: int,
    generateResults: ResultGeneratorFn,
    generateExperimentalNodes: ExperimentalNodesFn,
    *,
    reporter: MessagesState,
) -> ResultT[list[ParserNode]]:
    """Parse a `''...''` CSS maybe shorthand, trying a `prop: value` declaration first and then a value."""
    if s.slice(start, start + 2) != "''":
        return Err(start)
    textStart = start + 2

    res = parseMaybeDecl(s, textStart, generateResults)
    if isOk(res):
        return res

    res = parseMaybeValue(s, textStart, generateExperimentalNodes, reporter=reporter)
    if isOk(res):
        return res

    return Err(start)


def parseMaybeDecl(
    s: Stream,
    textStart: int,
    generateResults: ResultGeneratorFn,
) -> ResultT[list[ParserNode]]:
    """Parse a `''prop: value''` CSS declaration shorthand starting right after the opening `''`."""
    rawText, colonStart, _ = s.skipToSameLine(textStart, ":")
    if not rawText:
        return Err(textStart)
    if "'" in rawText:
        return Err(textStart)
    if not s[colonStart + 1].isspace():
        return Err(textStart)
    colonEnd = colonStart + 1

    if s.config.macrosInAutolinks and not s.inNoMacrosElement() and "[" in rawText:
        text = replaceMacrosInText(
            text=rawText,
            s=s,
            start=textStart,
            context=f"''{rawText}: ...''",
        )
    else:
        text = rawText
    match = MAYBE_DECL_RE.match(text)
    if not match:
        return Err(textStart)

    linkFor, propdescname = match.groups()

    autolinkSyntax = f"''{rawText}: ...''"
    if rawText != text:
        autolinkSyntax += f" (expands to ''{text}: ...'')"

    el = Element.newEmpty("a")
    el.bsAutolinkSyntax = autolinkSyntax
    el.classes = {"css"}
    el.attrs = {"data-link-type": "descriptor" if linkFor else "propdesc"}
    el.bsLt = propdescname
    if linkFor:
        el.bsLinkFor = linkFor
    startTag = StartTag.fromElement(el, s, textStart - 2, textStart)

    declStart = RawText.fromStream(s, textStart, colonEnd, propdescname + ":")

    rest, nodeEnd, _ = parseLinkText(s, colonEnd, "''", "''", startTag, generateResults=generateResults)
    if rest is None:
        return Err(textStart)
    return Ok([startTag, declStart, *rest], nodeEnd)


def parseMaybeValue(
    s: Stream,
    textStart: int,
    generateExperimentalNodes: ExperimentalNodesFn,
    *,
    reporter: MessagesState,
) -> ResultT[list[ParserNode]]:
    """Parse a `''value''` CSS maybe autolink (or inline CSS snippet), distinguishing explicit autolinks from rich content."""
    start = textStart - 2

    # Ugh, "maybe" autolinks might be text *or* html; we can't tell until we examine them.
    # So, do a real (but experimental) parse to the next '', holding onto the results.
    # Do some analysis on the *text* in those bounds,
    # and then, only if it looks like we need to, process the parse results.

    nodes: list[ParserNode] = []
    textEnd = -1
    with reporter.buffered() as buffered:
        for i in generateExperimentalNodes(s, textStart, nodes):
            if s.chars.count("\n", start, i) > 3:
                break
            if s.slice(i, i + 2) == "''":
                textEnd = i
                break
    if textEnd == -1:
        reporter.die(
            "CSS-maybe autolink (''foo'') was opened, but no closing '' was found within a few lines. Either close your autolink, switch to the <css></css> element if you need the contents to stretch across that many lines, or escape the initial '' as &bs';&bs'; if it wasn't intended at all.",
            lineNum=s.loc(textStart),
        )
        return Err(textStart)
    buffered.flush()
    nodeEnd = textEnd + 2

    rawText = s.slice(textStart, textEnd)
    if s.config.macrosInAutolinks and not s.inNoMacrosElement() and "[" in rawText:
        text = replaceMacrosInText(
            text=rawText,
            s=s,
            start=textStart,
            context=f"''{rawText}''",
        )
    else:
        text = rawText
    # Do some text-based analysis of the contents first.

    match = MAYBE_VAL_RE.match(text)
    if match:
        linkFor, valueName, linkType = match.groups()
        probablyAutolink = (linkFor is not None and not linkFor.endswith("<")) or linkType is not None
    else:
        linkFor = None
        valueName = text
        linkType = None
        probablyAutolink = False

    if linkType is None:
        linkType = "maybe"
    elif linkType in config.maybeTypes:
        pass
    else:
        # Looks like a maybe shorthand, just with an illegal type,
        # so format it nicely and leave it alone.
        reporter.die(
            f"Shorthand ''{rawText}'' gives type as '{linkType}', but only “maybe” sub-types are allowed: {config.englishFromList(config.maybeTypes)}.",
            lineNum=s.loc(start),
        )
        cssStart = StartTag.fromElement(Element.newEmpty("css"), s, start, textStart)
        return Ok(
            [
                cssStart,
                SafeText.fromStream(s, textStart, textEnd, valueName),
                EndTag.fromStream(s, textEnd, nodeEnd, cssStart),
            ],
            nodeEnd,
        )

    # If the text looked sufficiently like an autolink,
    # (has a for value (that doesn't look like it's from an end tag) and/or a manual type),
    # act as if the text was autolinking literal the whole time,
    # and format it nicely (just give it the valueName as contents).
    # Otherwise, use the parsed nodes as contents,
    # but set it up for autolinking based on the text,
    # and tell it what to replace itself with if it *does* succeed at linking.
    el = Element.newEmpty("bs-link")
    el.classes = {"css"}
    el.bsAutolinkSyntax = s.slice(start, nodeEnd)
    el.attrs = {"data-link-type": linkType}
    el.bsLt = valueName
    if probablyAutolink:
        if "&lt" in text or "&gt" in text:
            reporter.die(
                f"The autolink {s.slice(start, nodeEnd)} is using an escaped < or > in its value; you probably just want to use a literal < and >.",
                lineNum=s.loc(start),
            )
            reporter.say("(See https://speced.github.io/bikeshed/#autolink-limits )")
        elif "<<" in text:
            reporter.die(
                f"The autolink {s.slice(start, nodeEnd)} is using << in its value; you probably just want to use a single < and >.",
                lineNum=s.loc(start),
            )
            reporter.say("(See https://speced.github.io/bikeshed/#autolink-limits )")
        if linkFor:
            el.bsLinkFor = linkFor
    startTag = StartTag.fromElement(el, s, start, textStart)

    s.observeShorthandOpen(startTag, ("''", "''"))
    if probablyAutolink:
        # Nothing to observe, this is just text.
        nodes = [SafeText.fromStream(s, textStart, textEnd, safeFromDoubleAngles(t.cast(str, valueName)))]
    else:
        el.rareBs = {"bs-replace-text-on-link-success": safeFromDoubleAngles(text)}
        s.observeNodes(nodes)
    virtualEndTags = s.observeShorthandClose(textEnd, startTag, ("''", "''"))
    endTag = EndTag.fromStream(s, textEnd, nodeEnd, startTag)
    return Ok([startTag, *nodes, *virtualEndTags, endTag], nodeEnd)


def safeFromDoubleAngles(text: str) -> str:
    """Convert `<<` and `>>` in CSS maybe text into literal `<` and `>` (for `SafeText` or attribute escaping)."""
    return text.replace("<<", "<").replace(">>", ">")


def parseCSSPropdesc(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[SafeText | list[ParserNode]]:
    """Parse a single-quoted CSS property/descriptor autolink (`'prop'`, `'@rule/desc'`, `'--custom'`)."""
    if s[start] != "'":
        return Err(start)
    # Reject quoted literal hyphen delimiter (`'-'`) so it isn't mistaken for a CSS property named `-`.
    if s.slice(start, start + 3) == "'-'":
        return Err(start)

    innerStart = start + 1

    match, innerEnd, _ = s.matchRe(innerStart, AUTOLINK_PROPDESC_RE)
    if match is None:
        return Err(start)

    if s.config.macrosInAutolinks and not s.inNoMacrosElement() and "[" in match[0]:
        innerText = replaceMacrosInText(
            text=match[0],
            s=s,
            start=innerStart,
            context=f"'{match[0]}'",
        )
        match = AUTOLINK_PROPDESC_RE.match(innerText)
        if match:
            innerText = match[0]
        else:
            reporter.die(
                f"After macro replacement, couldn't parse a CSS property/descriptor autolink.\n  Original: '{s.slice(innerStart, innerEnd)}'\n  After macros: '{innerText}'",
                lineNum=s.loc(start),
            )
            return Err(start)
    else:
        innerText = match[0]
    linkFor, lt, linkType = match.groups()

    if s[innerEnd] != "'":
        # If you provided a for or type, you almost certainly *meant*
        # this to be a propdesc, and just left off the closing '.
        if linkFor is not None or linkType is not None:
            reporter.die(
                f"It appears that you meant to write a property/descriptor autolink ({s.slice(start, innerEnd)}), but didn't finish it. Close it with a final ', or escape the initial ' character.",
                lineNum=s.loc(start),
            )
            return Ok(
                SafeText.fromStream(s, start, innerEnd),
                innerEnd,
            )
        else:
            # Otherwise this is likely just an innocent apostrophe
            # used for other purposes, and should just fail to parse.
            return Err(start)

    if linkType is None:
        if linkFor is None:
            linkType = "property"
        else:
            linkType = "propdesc"
    elif linkType in ("property", "descriptor"):
        pass
    else:
        reporter.die(
            f"Propdesc link '{innerText}' gave its type as '{linkType}', but only 'property' or 'descriptor' is allowed.",
            lineNum=s.loc(start),
        )
        linkType = "propdesc"

    # Wildcard property families (`'margin-*'`) and custom properties (`'--foo'`) aren't linkable; emit `<css>`.
    if "*" in lt or lt.startswith("--"):
        el = Element.newEmpty("css")
        el.bsAutolinkSyntax = "'" + innerText + "'"
    else:
        el = Element.newEmpty("a")
        el.classes = {"property"}
        el.attrs = {"data-link-type": linkType}
        el.bsLt = lt
        el.bsAutolinkSyntax = "'" + innerText + "'"
        if linkFor is not None:
            el.bsLinkFor = linkFor
    startTag = StartTag.fromElement(el, s, start, innerStart)

    nodeEnd = innerEnd + 1
    middleText = SafeText.fromStream(s, innerStart, innerEnd, lt)
    endTag = EndTag.fromStream(s, innerEnd, nodeEnd, startTag)
    return Ok([startTag, middleText, endTag], nodeEnd)


def _makeGrammarLink(s: Stream, start: int, end: int, lt: str, text: str) -> list[ParserNode]:
    """Build `[StartTag('a'), SafeText, EndTag('a')]` for a CSS production grammar symbol link."""
    el = Element.newEmpty("a")
    el.attrs = {"data-link-type": "grammar"}
    el.bsLt = lt
    el.bsLinkFor = ""
    startTag = StartTag.fromElement(el, s, start, start)
    content = SafeText.fromStream(s, start, end, text)
    endTag = EndTag.fromStream(s, end, end, startTag)
    return [startTag, content, endTag]


def parseCSSProductionLiteral(s: Stream, start: int) -> ResultT[RawText | SafeText]:
    """Consume a single-quoted CSS grammar literal (e.g. `'||'`, `'|='`, `'{1,2}'`) so symbols inside aren't linked."""
    if s[start] != "'":
        return Err(start)
    if start > 0:
        prev = s.chars[start - 1]
        if prev.isalnum() or prev in ("_", "'"):
            return Err(start)
    match, end, _ = s.matchRe(start, _PROD_QUOTED_LITERAL_RE)
    if match is None:
        return Err(start)
    raw = match.group(0)
    if "&" in raw:
        return Ok(SafeText.fromStream(s, start, end, _PROD_AMP_ENTITY_RE.sub("&", raw)), end)
    return Ok(RawText.fromStream(s, start, end), end)


def parseCSSProductionGrammar(s: Stream, start: int) -> ResultT[list[ParserNode]]:
    """Parse a CSS production grammar combinator or multiplier at `start` (`?`, `!`, `#`, `*`, `+`, `|`, `||`, `&&`, `,`, `{A}`, `{A,B}`, `#{...}`)."""
    ch = s[start]
    # Checking `!= "'"` avoids linking quoted literal delim tokens like `','`, `'+'`, `'#'`, `'||'`.
    if ch == "#":
        match, end, _ = s.matchRe(start, _PROD_HASH_MULT_RE)
        if match is not None:
            if s[end] != "'":
                return Ok(_makeGrammarLink(s, start, end, "#", match.group(0)), end)
            return Err(start)
        if s[start + 1] != "'":
            return Ok(_makeGrammarLink(s, start, start + 1, "#", "#"), start + 1)
        return Err(start)
    if ch == "{":
        match, end, _ = s.matchRe(start, _PROD_MULT_RE)
        if match is not None:
            if s[end] != "'":
                tok = match.group(0)
                lt = "{A,B}" if "," in tok else "{A}"
                return Ok(_makeGrammarLink(s, start, end, lt, tok), end)
            return Err(start)
        return Err(start)
    if ch == "|":
        if s.slice(start, start + 2) == "||":
            if s[start + 2] != "'":
                return Ok(_makeGrammarLink(s, start, start + 2, "||", "||"), start + 2)
            return Err(start)
        if s[start + 1] != "'":
            return Ok(_makeGrammarLink(s, start, start + 1, "|", "|"), start + 1)
        return Err(start)
    if ch == "&":
        match, end, _ = s.matchRe(start, _PROD_DOUBLE_AMP_RE)
        if match is not None and s[end] != "'":
            return Ok(_makeGrammarLink(s, start, end, "&&", "&&"), end)
        return Err(start)
    if ch in ("?", "!", "*", "+", ","):
        if s[start + 1] != "'":
            return Ok(_makeGrammarLink(s, start, start + 1, ch, ch), start + 1)
        return Err(start)
    return Err(start)


def parseCSSProductionGrammarInText(
    s: Stream,
    baseOffset: int,
    text: str,
    *,
    exactOffsets: bool = True,
) -> list[ParserNode]:
    """Split raw `<xmp class=prod>` or fenced `prod` body text into `SafeText` and CSS grammar link nodes.

    Pass `exactOffsets=False` when `bs-macros` expansion altered `text`'s length, pinning node
    offsets to `baseOffset` so line/column reporting stays valid.
    """
    nodes: list[ParserNode] = []
    pos = 0

    def off(n: int) -> int:
        return baseOffset + n if exactOffsets else baseOffset

    textLen = len(text)
    scanPos = 0
    while (match := _PROD_GRAMMAR_TEXT_RE.search(text, scanPos)) is not None:
        tok = match.group(0)
        mStart, mEnd = match.span()
        if tok[0] == "'":
            if mStart > 0 and (text[mStart - 1] == "'" or _WORD_CHAR_RE.match(text, mStart - 1) is not None):
                # Preceded by a word char or quote, so this is not a standalone quoted literal.
                scanPos = mStart + 1
            else:
                # Skip single-quoted literals (e.g. `'||'`, `'|='`, `'{1,2}'`) so they stay literal text.
                scanPos = mEnd
            continue
        if mEnd < textLen and text[mEnd] == "'":
            if tok.startswith("#{"):
                # With `#{...}` rejected by the trailing quote, the leading `#` still matches on its own.
                tok = "#"
                mEnd = mStart + 1
            else:
                scanPos = mStart + 1
                continue
        if mStart > pos:
            nodes.append(SafeText.fromStream(s, off(pos), off(mStart), text[pos:mStart]))
        if tok.startswith("#{"):
            lt = "#"
        elif tok.startswith("{"):
            lt = "{A,B}" if "," in tok else "{A}"
        else:
            lt = tok
        nodes.extend(_makeGrammarLink(s, off(mStart), off(mEnd), lt, tok))
        pos = mEnd
        scanPos = mEnd
    if pos < len(text):
        nodes.append(SafeText.fromStream(s, off(pos), off(len(text)), text[pos:]))
    return nodes
