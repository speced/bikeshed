"""Parser, HTML renderer, and Unicode source formatter for `dom-tree` datablocks."""

from __future__ import annotations

import dataclasses
import re

from .. import h, t
from .. import messages as m
from ..h.parser import html, markdown, shortcuts
from ..h.parser.nodes import StartTag
from ..h.parser.stream import ParseConfig, Stream
from .dedent import removeIndent

if t.TYPE_CHECKING:
    import kdl

_TREE_LINE_RE = re.compile(r"^((?:[│|]   |    )*)(?:[├└│|\\+'-][─-]{2} )(.*)$")
_ROOT_RE = re.compile(r"^(#document(?:-fragment)?)(?: (\(.*\)))?$")
_DATA_NODE_RE = re.compile(r"^(#text|#cdata-section|#comment):(?: (.*))?$")
_PI_NODE_RE = re.compile(r"^#processing-instruction (\S+):(?: (.*))?$")
_DOCTYPE_RE = re.compile(r"^DOCTYPE: (.*)$")
_FRAGMENT_RE = re.compile(r"^(#document-fragment|#shadow-root)(?: (\(.*\)))?$")
_LEADING_HWS_RE = re.compile(r"[ \t]*")
_SOURCE_SCAN_RE = re.compile(r"[`~<]")

_DATA_NODE_TYPES: dict[str, int] = {
    "#text": 3,
    "#cdata-section": 4,
    "#comment": 8,
}

_ASCII_WS = frozenset((" ", "\t", "\n", "\f", "\r"))
_KDL_RAW_STRING_RE = re.compile(r'^#+"')

_AUTOLINK_NAMESPACES = frozenset((None, "svg", "math"))

_ASCII_ESCAPES: dict[str, str] = {
    "s": "␣",
    "n": "⏎",
    "t": "␉",
    "f": "␌",
    "r": "␍",
    "0": "␀",
}


@dataclasses.dataclass(slots=True)
class DomTreeNode:
    """One parsed line in a `dom-tree` block and its nested child lines."""

    label: str
    lineNum: int | None
    children: list[DomTreeNode] = dataclasses.field(default_factory=list)
    element: _ParsedElement | None = None


@dataclasses.dataclass(slots=True)
class _ParsedElement:
    ns: str | None
    name: str
    attributes: list[tuple[str | None, str, str | None]]
    rest: str


def _normalizeEscapes(text: str, *, allowEllipsis: bool) -> str:
    """Convert unescaped ASCII whitespace/control shorthands (and optional `[...]`) to `domviewer` Unicode symbols."""
    if "\\" not in text and (not allowEllipsis or "[...]" not in text):
        return text
    out: list[str] = []
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "\\" and i + 1 < length:
            nxt = text[i + 1]
            replacement = _ASCII_ESCAPES.get(nxt)
            if replacement is not None:
                out.append(replacement)
            else:
                out.append(text[i : i + 2])
            i += 2
        elif allowEllipsis and text.startswith("[...]", i):
            out.append("[…]")
            i += 5
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _scanElement(label: str) -> _ParsedElement | None:
    """Parse an element line into `(ns, name, attributes, rest)`, mirroring `domviewer`'s scanner."""
    i = 0
    length = len(label)

    def readUntil(stops: str) -> str:
        nonlocal i
        start = i
        while i < length and label[i] not in stops:
            i += 2 if label[i] == "\\" else 1
        i = min(i, length)
        return label[start:i]

    def readLabel() -> str | None:
        nonlocal i
        if i >= length or label[i] != "(":
            return None
        start = i
        i += 1
        ns = readUntil(")")
        if ns and label.startswith(") ", i):
            i += 2
            return ns
        i = start
        return None

    ns = readLabel()
    name = readUntil(" ")
    if not name or name.startswith(("#", "(")):
        return None
    attributes: list[tuple[str | None, str, str | None]] = []
    while i < length:
        start = i
        i += 1
        attrNs = readLabel()
        attrName = readUntil("= ")
        if label[start] != " " or not attrName or not label.startswith('="', i):
            return _ParsedElement(ns, name, attributes, label[start:])
        i += 2
        value = readUntil('"')
        if i >= length or label[i] != '"':
            return _ParsedElement(ns, name, attributes, label[start:])
        i += 1
        attributes.append((attrNs, attrName, value))
    return _ParsedElement(ns, name, attributes, "")


def _normalizeLabel(label: str) -> str:
    """Normalize ASCII shorthand escapes inside a single `dom-tree` node label."""
    if match := _DATA_NODE_RE.match(label):
        kind, data = match.group(1), match.group(2)
        if data is None:
            return f"{kind}:"
        return f"{kind}: {_normalizeEscapes(data, allowEllipsis=True)}"
    if match := _PI_NODE_RE.match(label):
        target, data = match.group(1), match.group(2)
        if data is None:
            return f"#processing-instruction {target}:"
        return f"#processing-instruction {target}: {_normalizeEscapes(data, allowEllipsis=True)}"
    if _DOCTYPE_RE.match(label) or _FRAGMENT_RE.match(label) or _ROOT_RE.match(label):
        return label
    element = _scanElement(label)
    if element is None:
        return label
    parts: list[str] = []
    if element.ns is not None:
        parts.append(f"({_normalizeEscapes(element.ns, allowEllipsis=False)}) ")
    parts.append(_normalizeEscapes(element.name, allowEllipsis=False))
    for attrNs, attrName, attrVal in element.attributes:
        parts.append(" ")
        if attrNs is not None:
            parts.append(f"({_normalizeEscapes(attrNs, allowEllipsis=False)}) ")
        normAttrName = _normalizeEscapes(attrName, allowEllipsis=False)
        if attrVal is None:
            parts.append(normAttrName)
        else:
            normAttrVal = _normalizeEscapes(attrVal, allowEllipsis=False)
            parts.append(f'{normAttrName}="{normAttrVal}"')
    if element.rest:
        parts.append(element.rest)
    return "".join(parts)


def _encodeDomTreeText(text: str, specials: str = "") -> str:
    """Encode raw text into `domviewer`'s single-line unambiguous symbol representation."""
    out: list[str] = []
    length = len(text)
    for i, ch in enumerate(text):
        code = ord(ch)
        if ch == "\\" or ch in specials or 0x2400 <= code <= 0x2421 or ch in ("␣", "⏎"):
            out.append(f"\\{ch}")
        elif ch == " ":
            if i > 0 and text[i - 1] not in _ASCII_WS and i + 1 < length and text[i + 1] not in _ASCII_WS:
                out.append(" ")
            else:
                out.append("␣")
        elif ch == "\n":
            out.append("⏎")
        elif code == 0x7F:
            out.append("␡")
        elif code < 0x20:
            out.append(chr(0x2400 + code))
        else:
            out.append(ch)
    return "".join(out)


def _encodeDomTreeData(text: str) -> str:
    return _encodeDomTreeText(text).replace("[…]", r"\[…]")


def _splitXikName(name: str) -> tuple[str | None, str]:
    prefix, sep, local = name.partition(":")
    if sep and prefix and local:
        return prefix, local
    return None, name


def isKdlDomTree(lines: list[str]) -> bool:
    """Return True if trimmed, non-empty `dom-tree` lines appear to use XiK (KDL v2) syntax."""
    first = lines[0].lstrip()
    if first.startswith("#") and _KDL_RAW_STRING_RE.match(first) is None:
        return False
    if any(_TREE_LINE_RE.match(line) for line in lines[1:]):
        return False
    if first.startswith(("!", "?", "//", "/*", "/-")):
        return True
    if any(line.rstrip().endswith("{") for line in lines):
        return True
    return " {" in first and first.rstrip().endswith("}")


def _parseKdlDomTree(text: str, *, startLine: int | None = None) -> tuple[DomTreeNode, bool]:
    """Parse a XiK (XML-in-KDL v2) `dom-tree` block (plus `!document`, `!document-fragment`, `!shadow-root`, and `#null` boolean attrs)."""
    import kdl as kdlMod

    empty = DomTreeNode(label="", lineNum=startLine)
    try:
        kdlDoc = kdlMod.parse(text, kdlMod.ParseConfig(version=2))
    except kdlMod.ParseError as err:
        m.die(f"Error parsing KDL dom-tree:\n{err}", lineNum=startLine)
        return empty, True

    if not kdlDoc.nodes:
        m.die("Empty KDL dom-tree block.", lineNum=startLine)
        return empty, True

    hadError = False

    def fail(msg: str) -> None:
        nonlocal hadError
        m.die(msg, lineNum=startLine)
        hadError = True

    def dataNode(prefix: str, raw: str) -> DomTreeNode:
        encoded = _encodeDomTreeData(raw)
        return DomTreeNode(label=f"{prefix}: {encoded}" if encoded else f"{prefix}:", lineNum=startLine)

    def stringArgs(node: kdl.Node) -> list[str] | None:
        result: list[str] = []
        for raw in node.args:
            if not isinstance(raw, str):
                fail(f'Arguments to KDL dom-tree node "{node.name}" must be untagged strings.')
                return None
            result.append(raw)
        return result

    def rejectTag(node: kdl.Node) -> None:
        if node.tag is not None:
            if node.name.startswith(("!", "?")) or node.name == "-":
                fail(f'KDL dom-tree node "{node.name}" cannot have a type annotation "({node.tag})".')
            else:
                fail(
                    f'Unexpected KDL type annotation "({node.tag})" on "{node.name}"; use XML prefix syntax "{node.tag}:{node.name}".',
                )

    def convert(node: kdl.Node) -> DomTreeNode:
        rejectTag(node)
        name = node.name
        if name == "-":
            if node.props:
                fail('XiK text node "-" cannot have properties.')
            if node.nodes:
                fail('XiK text node "-" cannot have child nodes.')
            args = stringArgs(node)
            if args is None or len(args) != 1:
                if args is not None:
                    fail('XiK text node "-" requires a single string argument.')
                return empty
            return dataNode("#text", args[0])

        if name.startswith("?"):
            target = name[1:]
            if not target or any(ch.isspace() for ch in target):
                fail(f'Invalid XiK processing instruction name "{name}".')
                return empty
            if node.nodes:
                fail(f'XiK processing instruction "{name}" cannot have child nodes.')
            if node.args and node.props:
                fail(f'XiK processing instruction "{name}" cannot mix a string argument with properties.')
                return empty
            if node.args:
                args = stringArgs(node)
                if args is None or len(args) != 1:
                    if args is not None:
                        fail(f'Unstructured XiK processing instruction "{name}" requires a single string argument.')
                    return empty
                return dataNode(f"#processing-instruction {target}", args[0])
            piParts: list[str] = []
            for propName, rawVal in node.props.items():
                if not propName:
                    fail(f'XiK processing instruction "{name}" cannot have an empty property name.')
                    continue
                if not isinstance(rawVal, str):
                    fail(f'Property "{propName}" on XiK processing instruction "{name}" must be an untagged string.')
                    continue
                piParts.append(f'{propName}="{rawVal}"')
            return dataNode(f"#processing-instruction {target}", " ".join(piParts))

        if name.startswith("!"):
            if node.props:
                fail(f'KDL dom-tree node "{name}" cannot have properties.')
            args = stringArgs(node)
            if args is None:
                return empty
            if name == "!document":
                label = f"#document ({', '.join(args)})" if args else "#document"
                return DomTreeNode(label=label, lineNum=startLine, children=[convert(c) for c in node.nodes])
            if name == "!document-fragment":
                if len(args) > 1:
                    fail('KDL dom-tree node "!document-fragment" accepts at most one note argument.')
                label = f"#document-fragment ({args[0]})" if args else "#document-fragment"
                return DomTreeNode(label=label, lineNum=startLine, children=[convert(c) for c in node.nodes])
            if name == "!shadow-root":
                if len(args) != 1 or not args[0]:
                    fail('KDL dom-tree node "!shadow-root" requires a single mode argument (e.g. "open" or "closed").')
                    return empty
                return DomTreeNode(
                    label=f"#shadow-root ({args[0]})",
                    lineNum=startLine,
                    children=[convert(c) for c in node.nodes],
                )
            if node.nodes:
                fail(f'KDL dom-tree node "{name}" cannot have child nodes.')
            if name == "!":
                if len(args) != 1:
                    fail('XiK comment node "!" requires a single string argument.')
                    return empty
                return dataNode("#comment", args[0])
            if name == "!doctype":
                if len(args) != 1:
                    fail('XiK doctype node "!doctype" requires a single string argument.')
                    return empty
                return DomTreeNode(label=f"DOCTYPE: {args[0]}", lineNum=startLine)
            fail(f'Unknown KDL dom-tree node "{name}".')
            return empty

        if not name:
            fail("KDL dom-tree element name cannot be empty.")
        children: list[DomTreeNode] = []
        if node.args:
            if node.nodes:
                fail(
                    f'XiK element "{name}" cannot have both a text argument and child nodes; use `-` children instead.',
                )
            args = stringArgs(node)
            if args is not None:
                if len(args) != 1:
                    fail(f'XiK element "{name}" accepts at most one text argument.')
                else:
                    children = [dataNode("#text", args[0])]
        else:
            children = [convert(c) for c in node.nodes]

        rawNs, rawLocal = _splitXikName(name)
        encodedNs = _encodeDomTreeText(rawNs, ")") if rawNs is not None else None
        encodedName = _encodeDomTreeText(rawLocal, '"=()')
        encodedAttrs: list[tuple[str | None, str, str | None]] = []
        parts: list[str] = []
        if encodedNs is not None:
            parts.append(f"({encodedNs}) ")
        parts.append(encodedName)
        for attrName, rawVal in node.props.items():
            if not attrName:
                fail(f'KDL dom-tree element "{name}" cannot have an empty attribute name.')
                continue
            if isinstance(rawVal, kdlMod.Value):
                fail(
                    f'Unexpected KDL type annotation "({rawVal.tag})" on attribute "{attrName}" of "{name}"; use XML prefix syntax "{rawVal.tag}:{attrName}".',
                )
                continue
            if rawVal is not None and not isinstance(rawVal, str):
                fail(f'Attribute "{attrName}" on KDL dom-tree element "{name}" must have a string or #null value.')
                continue
            rawAttrNs, rawAttrLocal = _splitXikName(attrName)
            encodedAttrNs = _encodeDomTreeText(rawAttrNs, ")") if rawAttrNs is not None else None
            encodedAttrName = _encodeDomTreeText(rawAttrLocal, '"=()')
            encodedAttrVal = _encodeDomTreeText(rawVal, '"') if rawVal is not None else None
            encodedAttrs.append((encodedAttrNs, encodedAttrName, encodedAttrVal))
            parts.append(" ")
            if encodedAttrNs is not None:
                parts.append(f"({encodedAttrNs}) ")
            if encodedAttrVal is None:
                parts.append(encodedAttrName)
            else:
                parts.append(f'{encodedAttrName}="{encodedAttrVal}"')
        return DomTreeNode(
            label="".join(parts),
            lineNum=startLine,
            children=children,
            element=_ParsedElement(encodedNs, encodedName, encodedAttrs, ""),
        )

    topNodes = kdlDoc.nodes
    if len(topNodes) == 1 and (
        topNodes[0].name in ("!document", "!document-fragment")
        or (not topNodes[0].name.startswith(("!", "?")) and topNodes[0].name != "-")
    ):
        root = convert(topNodes[0])
    else:
        elementCount = 0
        for top in topNodes:
            if top.name in ("!document", "!document-fragment", "!shadow-root", "-"):
                fail(f'Top-level KDL dom-tree node "{top.name}" cannot appear alongside sibling root nodes.')
            elif not top.name.startswith(("!", "?")):
                elementCount += 1
        if elementCount > 1:
            fail(
                "A KDL dom-tree block without a !document or !document-fragment wrapper can contain at most one root element.",
            )
        root = DomTreeNode(label="#document", lineNum=startLine, children=[convert(n) for n in topNodes])

    if hadError:
        return empty, True
    return root, False


def _parseTextDomTree(lines: list[str], *, startLine: int | None = None) -> tuple[DomTreeNode, bool]:
    """Parse dedented, trimmed tree-drawing `dom-tree` lines (Unicode or ASCII) into canonical `DomTreeNode` labels."""
    root = DomTreeNode(label=_normalizeLabel(lines[0]), lineNum=startLine)
    stack = [root]
    hadError = False
    for offset, line in enumerate(lines[1:], start=1):
        lineNum = startLine + offset if startLine is not None else None
        match = _TREE_LINE_RE.match(line)
        if match is None:
            m.die(f'Can\'t parse dom-tree line "{line}".', lineNum=lineNum)
            hadError = True
            continue
        depth = len(match.group(1)) // 4 + 1
        if depth > len(stack):
            m.die(f'Unexpected indentation in dom-tree line "{line}".', lineNum=lineNum)
            hadError = True
            continue
        node = DomTreeNode(label=_normalizeLabel(match.group(2)), lineNum=lineNum)
        del stack[depth:]
        stack[depth - 1].children.append(node)
        stack.append(node)
    return root, hadError


def parseDomTree(lines: list[str], *, startLine: int | None = None) -> tuple[DomTreeNode, bool]:
    """Parse dedented, trimmed `dom-tree` lines (auto-detecting KDL v2 vs. Unicode/ASCII tree syntax)."""
    if isKdlDomTree(lines):
        return _parseKdlDomTree("\n".join(lines), startLine=startLine)
    return _parseTextDomTree(lines, startLine=startLine)


def serializeDomTree(root: DomTreeNode) -> list[str]:
    """Serialize a parsed `dom-tree` back to canonical Unicode box-drawing lines."""
    lines: list[str] = [root.label]

    def walk(children: list[DomTreeNode], indent: str) -> None:
        lastIdx = len(children) - 1
        for idx, child in enumerate(children):
            isLast = idx == lastIdx
            branch = "└── " if isLast else "├── "
            lines.append(indent + branch + child.label)
            if child.children:
                walk(child.children, indent + ("    " if isLast else "│   "))

    walk(root.children, "")
    return lines


def _trimBlankBounds(lines: list[str]) -> tuple[int, int] | None:
    """Return inclusive `(first, last)` indices of non-blank lines, or `None` if all lines are blank."""
    first = 0
    while first < len(lines) and lines[first].strip() == "":
        first += 1
    if first == len(lines):
        return None
    last = len(lines) - 1
    while last > first and lines[last].strip() == "":
        last -= 1
    return first, last


def formatDomTreeBlock(rawBody: str, *, startLine: int | None = None) -> str:
    """Rewrite a tree-syntax `dom-tree` datablock body to canonical Unicode, leaving KDL blocks as-is."""
    lines = rawBody.split("\n")
    bounds = _trimBlankBounds(lines)
    if bounds is None:
        return rawBody
    first, last = bounds
    bodyLines = lines[first : last + 1]
    indents: list[str] = []
    for line in bodyLines:
        if line.strip() != "":
            match = _LEADING_HWS_RE.match(line)
            assert match is not None
            indents.append(match.group(0))
    firstIndent = min(indents)
    lastIndent = max(indents)
    prefixLen = 0
    while prefixLen < len(firstIndent) and firstIndent[prefixLen] == lastIndent[prefixLen]:
        prefixLen += 1
    baseIndent = firstIndent[:prefixLen]
    dedented = [line[len(baseIndent) :] if line.startswith(baseIndent) else line for line in bodyLines]
    if isKdlDomTree(dedented):
        return rawBody
    treeStartLine = startLine + first if startLine is not None else None
    root, hadError = _parseTextDomTree(dedented, startLine=treeStartLine)
    if hadError:
        return rawBody
    formatted = [baseIndent + line for line in serializeDomTree(root)]
    return "\n".join([*lines[:first], *formatted, *lines[last + 1 :]])


def replaceDomTreesInText(text: str) -> str:
    """Format all closed `dom-tree` datablocks (fenced, `<pre>`, and `<xmp>`) in spec source `text`."""
    silentReporter = m.MessagesState(dieOn="nothing", printOn="nothing")
    s = Stream(text, ParseConfig(rawHtml=True))
    chars = s.chars
    length = s.length
    replacements: list[tuple[int, int, str]] = []
    i = 0
    while i < length:
        match = _SOURCE_SCAN_RE.search(chars, i)
        if match is None:
            break
        i = match.start()
        ch = chars[i]
        if ch in ("`", "~"):
            with m.usingMessageState(silentReporter):
                fencedEl, nextI, _ = markdown.parseFencedCodeBlock(s, i)
            if fencedEl is not None:
                bodyStart = s.nextLineStart(i)
                bodyEnd = bodyStart + len(fencedEl.data)
                if (
                    bodyEnd < nextI
                    and "dom-tree" in fencedEl.startTag.getClasses()
                    and shortcuts.isDatablock(fencedEl.startTag, s.loc(i)) == "dom-tree"
                ):
                    startLine = chars.count("\n", 0, bodyStart) + 1
                    formatted = formatDomTreeBlock(fencedEl.data, startLine=startLine)
                    if formatted != fencedEl.data:
                        replacements.append((bodyStart, bodyEnd, formatted))
                i = nextI
                continue
            if ch == "`":
                with m.usingMessageState(silentReporter):
                    codeSpan, nextI, _ = markdown.parseCodeSpan(s, i)
                if codeSpan is not None:
                    i = nextI
                    continue
            i += 1
            continue
        if chars.startswith("<!--", i):
            comment, nextI, _ = html.parseComment(s, i, reporter=silentReporter)
            if comment is not None:
                i = nextI
                continue
        tagNode, nextI, _ = html.parseStartTag(s, i, reporter=silentReporter)
        if isinstance(tagNode, StartTag) and tagNode.tag in ("pre", "xmp", "script", "style"):
            tag = tagNode.tag
            bodyStart = nextI
            rawBody, endI, _ = html.parseRawElementToEnd(s, bodyStart, tag, reporter=silentReporter)
            bodyEnd = bodyStart + len(rawBody)
            if (
                tag in ("pre", "xmp")
                and bodyEnd < endI
                and "dom-tree" in tagNode.getClasses()
                and shortcuts.isDatablock(tagNode, s.loc(i)) == "dom-tree"
            ):
                startLine = chars.count("\n", 0, bodyStart) + 1
                formatted = formatDomTreeBlock(rawBody, startLine=startLine)
                if formatted != rawBody:
                    replacements.append((bodyStart, bodyEnd, formatted))
            i = endI
            continue
        i = nextI if tagNode is not None else i + 1
    if not replacements:
        return text
    out: list[str] = []
    cursor = 0
    for start, end, replacement in replacements:
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def _nsSpan(label: str) -> t.ElementT:
    return h.E.span({"class": "ns"}, f"({label})")


def _renderElement(element: _ParsedElement, label: str, lineNum: int | None) -> t.ElementT:
    if element.ns is None and element.name in ("svg", "math"):
        m.warn(f'"{label}" is an HTML element; did you mean "({element.name}) {element.name}"?', lineNum=lineNum)
    li = h.E.li({"class": "t1"})
    if element.ns is not None:
        li.appendChild(_nsSpan(element.ns))
        li.appendText(" ")
    canAutolinkEl = element.ns in _AUTOLINK_NAMESPACES
    if canAutolinkEl:
        nameContent: t.NodeT = h.E.a(
            {"data-link-type": "element", "bs-okay-to-fail": "", "bs-unwrap-on-link-fail": ""},
            element.name,
        )
    else:
        nameContent = element.name
    li.appendChild(h.E.code(nameContent))
    for attrNs, attrName, attrVal in element.attributes:
        t2 = h.E.span({"class": "t2"})
        if attrNs is not None:
            t2.appendChild(_nsSpan(attrNs))
            t2.appendText(" ")
        if canAutolinkEl and attrNs is None:
            attrNameContent: t.NodeT = h.E.a(
                {
                    "data-link-type": "element-attr",
                    "bs-link-for": element.name,
                    "bs-okay-to-fail": "",
                    "bs-unwrap-on-link-fail": "",
                },
                attrName,
            )
        else:
            attrNameContent = attrName
        t2.appendChild(h.E.code({"class": "attribute name"}, attrNameContent))
        if attrVal is not None:
            t2.appendText('="')
            t2.appendChild(h.E.code({"class": "attribute value"}, attrVal))
            t2.appendText('"')
        li.appendText(" ")
        li.appendChild(t2)
    if element.rest:
        m.die(f'Can\'t parse the attributes in dom-tree line "{label}".', lineNum=lineNum)
        li.appendText(element.rest)
    return li


def _renderItem(node: DomTreeNode) -> t.ElementT:
    label = node.label
    lineNum = node.lineNum
    if node.element is not None:
        li = _renderElement(node.element, label, lineNum)
    elif match := _DATA_NODE_RE.match(label):
        nodeType = _DATA_NODE_TYPES[match.group(1)]
        li = h.E.li({"class": f"t{nodeType}"}, h.E.code(match.group(1)), ": ", h.E.span(match.group(2) or ""))
    elif match := _PI_NODE_RE.match(label):
        target = match.group(1)
        data = match.group(2) or ""
        li = h.E.li({"class": "t7"}, h.E.code("#processing-instruction"), ": ", h.E.span(f"{target} {data}"))
    elif match := _DOCTYPE_RE.match(label):
        li = h.E.li({"class": "t10"}, "DOCTYPE: ", h.E.code(match.group(1)))
    elif match := _FRAGMENT_RE.match(label):
        li = h.E.li({"class": "t11"}, h.E.code(match.group(1)))
        if match.group(2):
            li.appendText(f" {match.group(2)}")
    elif (element := _scanElement(label)) is not None:
        li = _renderElement(element, label, lineNum)
    else:
        m.die(f'Can\'t parse dom-tree label "{label}".', lineNum=lineNum)
        li = h.E.li({"class": "t1"}, label)

    if node.children:
        li.appendChild(_renderList(node.children))
    return li


def _renderList(nodes: list[DomTreeNode], *, root: bool = False) -> t.ElementT:
    ul = h.E.ul({"class": "domTree", "bs-opaque": ""}) if root else h.E.ul()
    for node in nodes:
        ul.appendChild(_renderItem(node))
    return ul


def _renderRoot(label: str) -> t.ElementT:
    rootMatch = _ROOT_RE.match(label)
    if rootMatch is not None:
        p = h.E.p({"class": "domTreeRoot"}, h.E.code(rootMatch.group(1)))
        if rootMatch.group(2):
            p.appendText(f" {rootMatch.group(2)}")
        return p
    return h.E.p({"class": "domTreeRoot"}, label)


def transformDomTree(data: str, el: t.ElementT, doc: t.SpecT) -> t.ElementT | None:
    """Transform a `dom-tree` datablock into a `div.dom-tree` containing `p.domTreeRoot` and nested `ul.domTree`."""
    lines = data.split("\n")
    bounds = _trimBlankBounds(lines)
    if bounds is None:
        m.die("Empty dom-tree datablock.", el=el)
        return None
    first, last = bounds
    bodyLines = removeIndent(lines[first : last + 1], doc.md.indent)
    baseLine = h.parseLineNumber(el)
    if baseLine is not None:
        isFenced = el.rareBs is not None and "bs-infostring" in el.rareBs
        startLine: int | None = baseLine + first + (1 if isFenced else 0)
    else:
        startLine = None
    root, hadError = parseDomTree(bodyLines, startLine=startLine)
    if hadError and not root.label:
        return None
    doc.extraJC.addDomTree()
    ret = el.transferAttributes(h.E.div())
    ret.addClass("dom-tree")
    ret.bsNohighlight = True
    ret.appendChild(_renderRoot(root.label))
    ret.appendChild(_renderList(root.children, root=True))
    return ret
