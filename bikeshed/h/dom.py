# pylint: disable=protected-access
from __future__ import annotations

import functools
import hashlib
import html
import re

from .. import t
from ..messages import die, warn
from . import elements, parser
from .tree import INDEXED_ATTRS, INDEXED_BS_ATTRS, DocumentIndex, Element, _orderKey

if t.TYPE_CHECKING:
    type ElementPredT = t.Callable[[t.ElementT], bool]
    type FlattenListT = t.Iterable[t.NodeT | FlattenListT]


def unescape(string: str) -> str:
    return html.unescape(string)


# ---------------------------------------------------------------------------
# Fast indexed document queries (no CSS selector parsing)
# ---------------------------------------------------------------------------


def _getIndex(context: t.SpecT | Element) -> DocumentIndex | None:
    if isinstance(context, Element):
        return None
    return context.document.index


def findByTag(context: t.SpecT | Element, *tags: str, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None:
        if ordered:
            return idx.byTagsOrdered(*tags)
        if len(tags) == 1:
            b = idx.byTag.get(tags[0])
            return list(b) if b else []
        res: list[Element] = []
        for tag in tags:
            if b := idx.byTag.get(tag):
                res.extend(b)
        return res
    root = context if isinstance(context, Element) else context.document
    return list(root.iterElements(*tags))


def findFirstByTag(context: t.SpecT | Element, *tags: str) -> Element | None:
    idx = _getIndex(context)
    if idx is not None:
        els = idx.byTagsOrdered(*tags)
        return els[0] if els else None
    root = context if isinstance(context, Element) else context.document
    return next(root.iterElements(*tags), None)


def findByClass(context: t.SpecT | Element, *classes: str, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None:
        if ordered:
            return idx.byClassesOrdered(*classes)
        if len(classes) == 1:
            b = idx.byClass.get(classes[0])
            return list(b) if b else []
        seen: dict[Element, None] = {}
        for cls in classes:
            if b := idx.byClass.get(cls):
                seen.update(b)
        return list(seen)
    root = context if isinstance(context, Element) else context.document
    if len(classes) == 1:
        cls = classes[0]
        return [el for el in root.iterElements() if el.classes is not None and cls in el.classes]
    clsSet = frozenset(classes)
    return [el for el in root.iterElements() if el.classes is not None and not el.classes.isdisjoint(clsSet)]


def findFirstByClass(context: t.SpecT | Element, cls: str) -> Element | None:
    idx = _getIndex(context)
    if idx is not None:
        els = idx.byClassOrdered(cls)
        return els[0] if els else None
    root = context if isinstance(context, Element) else context.document
    for el in root.iterElements():
        if el.classes is not None and cls in el.classes:
            return el
    return None


def findByAttr(context: t.SpecT | Element, attr: str, *, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None and (attr == "id" or attr in INDEXED_ATTRS):
        if ordered:
            return idx.byAttrOrdered(attr)
        if attr == "id":
            return [el for b in idx.byId.values() for el in b]
        b = idx.byAttr.get(attr)
        return list(b) if b else []
    root = context if isinstance(context, Element) else context.document
    return [el for el in root.iterElements() if el.hasAttr(attr)]


def findByBs(context: t.SpecT | Element, bsAttr: str, *, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None and bsAttr in INDEXED_BS_ATTRS:
        if ordered:
            return idx.byBsOrdered(bsAttr)
        b = idx.byBs.get(bsAttr)
        return list(b) if b else []
    root = context if isinstance(context, Element) else context.document
    return [el for el in root.iterElements() if el.bs is not None and bsAttr in el.bs]


def findByLangClass(doc: t.SpecT) -> list[Element]:
    idx = doc.document.index
    if idx is not None:
        return idx.byLangClassOrdered()
    return [
        el
        for el in doc.document.iterElements()
        if el.classes is not None and any("lang-" in c or "language-" in c for c in el.classes)
    ]


_SECTION_HEADING_TAGS = ("h2", "h3", "h4", "h5", "h6")
_SECTION_HEADING_SET = frozenset(_SECTION_HEADING_TAGS)


def findHeadings(doc: t.SpecT) -> list[Element]:
    idx = doc.document.index
    if idx is not None:
        return idx.byTagsOrdered(*_SECTION_HEADING_TAGS)
    return list(doc.document.iterElements(*_SECTION_HEADING_TAGS))


def findDfns(context: t.SpecT | Element) -> list[Element]:
    """
    Matches `config.dfnElementsSelector`:
    `dfn:not([bs-ignore]), h2[data-dfn-type], h3[data-dfn-type], h4[data-dfn-type], h5[data-dfn-type], h6[data-dfn-type]`.
    """
    idx = _getIndex(context)
    if idx is not None:
        dfnBucket = idx.byTag.get("dfn")
        dfnTypeBucket = idx.byAttr.get("data-dfn-type")
        headingDfns = [el for el in dfnTypeBucket if el._tag in _SECTION_HEADING_SET] if dfnTypeBucket else []
        if not headingDfns:
            if not dfnBucket:
                return []
            return [el for el in idx.byTagOrdered("dfn") if el.bs is None or "bs-ignore" not in el.bs]
        res: list[Element] = []
        if dfnBucket:
            res.extend(el for el in dfnBucket if el.bs is None or "bs-ignore" not in el.bs)
        res.extend(headingDfns)
        return idx.sortInDocumentOrder(res)
    root = context if isinstance(context, Element) else context.document
    res = []
    for el in root.iterElements():
        tag = el._tag
        if tag == "dfn":
            if el.bs is None or "bs-ignore" not in el.bs:
                res.append(el)
        elif tag in _SECTION_HEADING_SET and el.attrs is not None and "data-dfn-type" in el.attrs:
            res.append(el)
    return res


def hasDfns(doc: t.SpecT) -> bool:
    idx = doc.document.index
    if idx is not None:
        dfnBucket = idx.byTag.get("dfn")
        if dfnBucket:
            for el in dfnBucket:
                if el.bs is None or "bs-ignore" not in el.bs:
                    return True
        dfnTypeBucket = idx.byAttr.get("data-dfn-type")
        if dfnTypeBucket:
            for el in dfnTypeBucket:
                if el._tag in _SECTION_HEADING_SET:
                    return True
        return False
    return bool(findDfns(doc))


def hasByClass(doc: t.SpecT, cls: str) -> bool:
    idx = doc.document.index
    if idx is not None:
        return bool(idx.byClass.get(cls))
    return findFirstByClass(doc.document, cls) is not None


def hasByBsValue(doc: t.SpecT, bsAttr: str, value: str) -> bool:
    idx = doc.document.index
    if idx is not None and bsAttr in INDEXED_BS_ATTRS:
        bucket = idx.byBs.get(bsAttr)
        if not bucket:
            return False
        return any(el.bs is not None and el.bs.get(bsAttr) == value for el in bucket)
    return any(el.get(bsAttr) == value for el in doc.document.iterElements())


def allIds(doc: t.SpecT) -> set[str]:
    idx = doc.document.index
    if idx is not None:
        return set(idx.byId.keys())
    return {el.attrs["id"] for el in doc.document.iterElements() if el.attrs is not None and "id" in el.attrs}


def idMap(doc: t.SpecT) -> dict[str, Element]:
    idx = doc.document.index
    if idx is not None:
        return idx.idMap()
    return {el.attrs["id"]: el for el in doc.document.iterElements() if el.attrs is not None and "id" in el.attrs}


# ---------------------------------------------------------------------------
# Pure-Python CSS selector fallback (for extensions and uncommon queries)
# ---------------------------------------------------------------------------

_CSS_UNESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6}\s?|.)")


def _unescapeCSSIdent(s: str) -> str:
    if "\\" not in s:
        return s

    def _repl(m: re.Match[str]) -> str:
        tok = m.group(1)
        if tok[0] in "0123456789abcdefABCDEF":
            return chr(int(tok.strip(), 16))
        return tok

    return _CSS_UNESCAPE_RE.sub(_repl, s)


type _AttrTestT = tuple[str, str, str]  # (name, op, value)
type _SimpleSelT = tuple[
    str | None,  # tag (None for *)
    str | None,  # id
    tuple[str, ...],  # classes
    tuple[_AttrTestT, ...],  # attr tests
    tuple[str, ...],  # pseudos: "empty", "first-child", "nth-child:N"
    tuple[_SimpleSelT, ...],  # :not(...) simple selectors
]
# A complex selector is a tuple of `(combinator, simpleSel)` where the first combinator is ""
# and subsequent combinators are " " (descendant) or ">" (child).
type _ComplexSelT = tuple[tuple[str, _SimpleSelT], ...]


def _parseSimpleSelector(s: str, pos: int) -> tuple[_SimpleSelT, int]:
    n = len(s)
    tag: str | None = None
    idVal: str | None = None
    classes: list[str] = []
    attrs: list[_AttrTestT] = []
    pseudos: list[str] = []
    nots: list[_SimpleSelT] = []

    if pos < n and s[pos] == "*":
        pos += 1
    elif pos < n and (s[pos].isalpha() or s[pos] in "_-"):
        start = pos
        while pos < n and (s[pos].isalnum() or s[pos] in "_-|"):
            pos += 1
        rawTag = s[start:pos]
        if "|" in rawTag:
            _, _, rawTag = rawTag.partition("|")
        tag = rawTag

    while pos < n:
        ch = s[pos]
        if ch in " \t\n\r,>":
            break
        if ch == ")":
            break
        if ch == ".":
            pos += 1
            start = pos
            while pos < n and (s[pos].isalnum() or s[pos] in "_-\\"):
                if s[pos] == "\\" and pos + 1 < n:
                    pos += 2
                else:
                    pos += 1
            classes.append(_unescapeCSSIdent(s[start:pos]))
        elif ch == "#":
            pos += 1
            start = pos
            while pos < n and (s[pos].isalnum() or s[pos] in "_-\\"):
                if s[pos] == "\\" and pos + 1 < n:
                    pos += 2
                else:
                    pos += 1
            idVal = _unescapeCSSIdent(s[start:pos])
        elif ch == "[":
            pos += 1
            while pos < n and s[pos].isspace():
                pos += 1
            start = pos
            while pos < n and s[pos] not in "=^$*~|] \t\n\r":
                pos += 1
            attrName = s[start:pos]
            while pos < n and s[pos].isspace():
                pos += 1
            if pos < n and s[pos] == "]":
                pos += 1
                attrs.append((attrName, "", ""))
            else:
                opStart = pos
                if s[pos] in "^$*~|":
                    pos += 1
                if pos < n and s[pos] == "=":
                    pos += 1
                op = s[opStart:pos]
                while pos < n and s[pos].isspace():
                    pos += 1
                if pos < n and s[pos] in ('"', "'"):
                    q = s[pos]
                    pos += 1
                    valChars: list[str] = []
                    while pos < n and s[pos] != q:
                        if s[pos] == "\\" and pos + 1 < n:
                            valChars.append(s[pos : pos + 2])
                            pos += 2
                        else:
                            valChars.append(s[pos])
                            pos += 1
                    pos += 1  # skip closing quote
                    attrVal = _unescapeCSSIdent("".join(valChars))
                else:
                    vStart = pos
                    while pos < n and s[pos] not in "] \t\n\r":
                        if s[pos] == "\\" and pos + 1 < n:
                            pos += 2
                        else:
                            pos += 1
                    attrVal = _unescapeCSSIdent(s[vStart:pos])
                while pos < n and s[pos].isspace():
                    pos += 1
                if pos < n and s[pos] == "]":
                    pos += 1
                attrs.append((attrName, op, attrVal))
        elif ch == ":":
            pos += 1
            start = pos
            while pos < n and (s[pos].isalnum() or s[pos] == "-"):
                pos += 1
            pName = s[start:pos]
            if pName == "not":
                if pos < n and s[pos] == "(":
                    pos += 1
                    while pos < n and s[pos].isspace():
                        pos += 1
                    inner, pos = _parseSimpleSelector(s, pos)
                    while pos < n and s[pos].isspace():
                        pos += 1
                    if pos < n and s[pos] == ")":
                        pos += 1
                    nots.append(inner)
            elif pName == "nth-child":
                if pos < n and s[pos] == "(":
                    pos += 1
                    argStart = pos
                    while pos < n and s[pos] != ")":
                        pos += 1
                    arg = s[argStart:pos].strip()
                    pos += 1
                    pseudos.append(f"nth-child:{arg}")
            elif pName in ("empty", "first-child"):
                pseudos.append(pName)
            else:
                msg = f"Unsupported pseudo-class ':{pName}' in selector '{s}'"
                raise ValueError(msg)
        else:
            msg = f"Unexpected character '{ch}' at position {pos} in selector '{s}'"
            raise ValueError(msg)

    return (tag, idVal, tuple(classes), tuple(attrs), tuple(pseudos), tuple(nots)), pos


@functools.lru_cache(maxsize=256)
def _compileSelector(sel: str) -> tuple[_ComplexSelT, ...]:
    n = len(sel)
    pos = 0
    branches: list[_ComplexSelT] = []
    while pos < n:
        while pos < n and sel[pos].isspace():
            pos += 1
        if pos >= n:
            break
        parts: list[tuple[str, _SimpleSelT]] = []
        comb = ""
        while pos < n:
            simple, newPos = _parseSimpleSelector(sel, pos)
            if newPos == pos:
                msg = f"Failed to parse selector '{sel}' at position {pos}"
                raise ValueError(msg)
            pos = newPos
            parts.append((comb, simple))
            ws = False
            while pos < n and sel[pos].isspace():
                ws = True
                pos += 1
            if pos >= n or sel[pos] == ",":
                if pos < n and sel[pos] == ",":
                    pos += 1
                break
            if sel[pos] == ">":
                comb = ">"
                pos += 1
                while pos < n and sel[pos].isspace():
                    pos += 1
            elif ws:
                comb = " "
            else:
                msg = f"Unexpected token at position {pos} in selector '{sel}'"
                raise ValueError(msg)
        branches.append(tuple(parts))
    return tuple(branches)


def _matchSimple(el: Element, simple: _SimpleSelT) -> bool:
    tag, idVal, classes, attrs, pseudos, nots = simple
    if tag is not None and el._tag != tag:
        return False
    if idVal is not None:
        if el.attrs is None or el.attrs.get("id") != idVal:
            return False
    if classes:
        elClasses = el.classes
        if elClasses is None:
            return False
        for c in classes:
            if c not in elClasses:
                return False
    if attrs:
        for attrName, op, expected in attrs:
            val = el.get(attrName)
            if val is None:
                return False
            if op == "":
                continue
            if op == "=":
                if val != expected:
                    return False
            elif op == "~=":
                if expected not in val.split():
                    return False
            elif op == "^=":
                if not expected or not val.startswith(expected):
                    return False
            elif op == "$=":
                if not expected or not val.endswith(expected):
                    return False
            elif op == "*=":
                if not expected or expected not in val:
                    return False
            elif op == "|=":
                if val != expected and not val.startswith(expected + "-"):
                    return False
    if pseudos:
        for pseudo in pseudos:
            if pseudo == "empty":
                if el.children:
                    return False
            elif pseudo == "first-child":
                parent = el.parent
                if parent is None or parent.firstChildElement() is not el:
                    return False
            elif pseudo.startswith("nth-child:"):
                parent = el.parent
                if parent is None:
                    return False
                targetIdx = int(pseudo[10:])
                count = 0
                for sib in parent.children:
                    if isinstance(sib, Element):
                        count += 1
                        if sib is el:
                            if count != targetIdx:
                                return False
                            break
                else:
                    return False
    if nots:
        for neg in nots:
            if _matchSimple(el, neg):
                return False
    return True


def _matchComplex(el: Element, branch: _ComplexSelT, root: Element) -> bool:
    if not _matchSimple(el, branch[-1][1]):
        return False
    if len(branch) == 1:
        return True
    cur = el
    for i in range(len(branch) - 1, 0, -1):
        comb = branch[i][0]
        targetSimple = branch[i - 1][1]
        if comb == ">":
            parent = cur.parent
            if parent is None:
                return False
            # Ensure parent stays within root (root itself can match ancestor selectors in CSSSelector)
            if not _matchSimple(parent, targetSimple):
                return False
            cur = parent
        else:
            # Descendant combinator
            parent = cur.parent
            matched = False
            while parent is not None:
                if _matchSimple(parent, targetSimple):
                    cur = parent
                    matched = True
                    break
                if parent is root:
                    break
                parent = parent.parent
            if not matched:
                return False
    return True


def _indexedCandidates(idx: DocumentIndex, simple: _SimpleSelT) -> list[Element] | None:
    """Pick the narrowest DocumentIndex bucket for the rightmost simple selector, if any."""
    tag, idVal, classes, attrs, _, _ = simple
    if idVal is not None:
        return idx.byIdOrdered(idVal)
    # Pick smallest bucket among classes, indexed attrs, indexed bs-attrs, and tag.
    best: dict[Element, None] | None = None
    bestKind: str = ""
    bestKey: str = ""

    def consider(bucket: dict[Element, None] | None, kind: str, key: str) -> None:
        nonlocal best, bestKind, bestKey
        if bucket is None:
            best = {}
            bestKind = kind
            bestKey = key
            return
        if best is None or len(bucket) < len(best):
            best = bucket
            bestKind = kind
            bestKey = key

    if classes:
        for c in classes:
            consider(idx.byClass.get(c), "class", c)
    if attrs:
        for attrName, op, _ in attrs:
            if attrName == "id":
                consider(None if not idx.byId else idx.byTag.get("__none__"), "id", "")
                if idx.byId:
                    best = None
                    bestKind = "allId"
                    bestKey = ""
                    break
            elif attrName == "class" and op == "*":
                pass
            elif attrName in INDEXED_BS_ATTRS:
                consider(idx.byBs.get(attrName), "bs", attrName)
            elif attrName in INDEXED_ATTRS:
                consider(idx.byAttr.get(attrName), "attr", attrName)
    if tag is not None:
        consider(idx.byTag.get(tag), "tag", tag)

    if bestKind == "":
        return None
    if bestKind == "allId":
        return idx.allWithIdOrdered()
    if best is not None and len(best) == 0:
        return []
    if bestKind == "class":
        return idx.byClassOrdered(bestKey)
    if bestKind == "bs":
        return idx.byBsOrdered(bestKey)
    if bestKind == "attr":
        return idx.byAttrOrdered(bestKey)
    if bestKind == "tag":
        return idx.byTagOrdered(bestKey)
    return None


def findAll(sel: str, context: t.SpecT | t.ElementT) -> list[t.ElementT]:
    try:
        branches = _compileSelector(sel)
    except Exception as e:
        die(f"The selector '{sel}' returned an error:\n{e}")
        return []

    if isinstance(context, Element):
        root = context
        idx = None
    else:
        root = context.document
        idx = root.index

    if len(branches) == 1:
        branch = branches[0]
        if idx is not None:
            candidates = _indexedCandidates(idx, branch[-1][1])
            if candidates is not None:
                if len(branch) == 1:
                    simple = branch[0][1]
                    return [el for el in candidates if _matchSimple(el, simple)]
                return [el for el in candidates if _matchComplex(el, branch, root)]
        return [el for el in root.iterElements() if _matchComplex(el, branch, root)]

    if idx is not None:
        allIndexed = True
        matched: dict[Element, None] = {}
        for branch in branches:
            candidates = _indexedCandidates(idx, branch[-1][1])
            if candidates is None:
                allIndexed = False
                break
            if len(branch) == 1:
                simple = branch[0][1]
                for el in candidates:
                    if _matchSimple(el, simple):
                        matched[el] = None
            else:
                for el in candidates:
                    if _matchComplex(el, branch, root):
                        matched[el] = None
        if allIndexed:
            return idx.sortInDocumentOrder(matched)

    return [el for el in root.iterElements() if any(_matchComplex(el, b, root) for b in branches)]


def find(sel: str, context: t.SpecT | t.ElementT) -> t.ElementT | None:
    result = findAll(sel, context)
    if result:
        return result[0]
    return None


def escapeCSSIdent(val: str) -> str:
    if len(val) == 0:
        die("Programming error: can't escape an empty ident.")
        return ""
    ident = ""
    firstCode = val[0]
    for i, code in enumerate(ord(x) for x in val):
        if code == 0:
            die(f"Invalid character: the string '{val}' somehow has a NUL in it.")
            return ""
        if (
            0x1 <= code <= 0x1F
            or code == 0x7F
            or (i == 0 and 0x30 <= code <= 0x39)
            or (i == 1 and 0x30 <= code <= 0x39 and firstCode == 0x2D)
        ):
            ident += rf"\{code:x} "
        elif (
            code >= 0x80 or code in (0x2D, 0x5F) or 0x30 <= code <= 0x39 or 0x41 <= code <= 0x5A or 0x61 <= code <= 0x7A
        ):
            ident += chr(code)
        else:
            ident += r"\{}".format(chr(code))
    return ident


def escapeUrlFrag(val: str) -> str:
    result = ""
    for char in val:
        if validUrlUnit(char):
            result += char
        else:
            for b in char.encode("utf-8"):
                result += f"%{b:0>2x}"
    return result


def validUrlUnit(char: str) -> bool:
    c = ord(char)
    if c < 0xA0:
        # ASCII range
        return (
            c in (0x21, 0x24)
            or 0x26 <= c <= 0x29
            or 0x2A <= c <= 0x3B
            or c == 0x3D
            or 0x3F <= c <= 0x5A
            or c == 0x5F
            or 0x61 <= c <= 0x7A
            or c == 0x7E
        )
    else:
        if 0xD800 <= c <= 0xDFFF or 0xFDD0 <= c <= 0xFDEF:
            return False
        if (c % 0xFFFF) in [0xFFFE, 0xFFFF]:
            # Last two bytes are FFFE or FFFF
            return False
        return True


def textContent(el: t.ElementT, exact: bool = False) -> str:
    # If exact is False, then any elements with bs-deco attribute
    # get ignored in the textContent.
    # This allows me to ignore things added by Bikeshed by default.
    children = el.children
    if not children:
        return ""
    if len(children) == 1 and isinstance(children[0], str):
        return children[0]
    if exact:
        return el.textOnly()
    return textContentIgnoringDecorative(el)


def textContentIgnoringDecorative(el: t.ElementT) -> str:
    children = el.children
    if not children:
        return ""
    if len(children) == 1 and isinstance(children[0], str):
        return children[0]
    parts: list[str] = []
    stack: list[Element | str] = list(reversed(children))
    while stack:
        item = stack.pop()
        if isinstance(item, Element):
            if item.bs is None or "bs-deco" not in item.bs:
                if item.children:
                    stack.extend(reversed(item.children))
        else:
            parts.append(item)
    return "".join(parts)


def _formatOuterAttr(k: str, v: str) -> str:
    if "&" in v:
        v = v.replace("&", "&amp;")
    if '"' in v and "'" not in v:
        return f" {k}='{v}'"
    if '"' in v:
        v = v.replace('"', "&quot;")
    return f' {k}="{v}"'


def _serializeOuterHTML(el: Element) -> str:
    out: list[str] = []
    voidEls = elements.VOID_ELEMENTS

    def _emit(node: Element) -> None:
        tag = node._tag
        out.append("<" + tag)
        if node.lineNumber is not None:
            out.append(_formatOuterAttr("bs-line-number", node.lineNumber))
        if node.parseContext is not None:
            out.append(_formatOuterAttr("bs-parse-context", node.parseContext))
        if node.attrs or node.bs:
            combined: list[tuple[str, str]] = []
            if node.attrs:
                combined.extend(node.attrs.items())
            if node.bs:
                combined.extend(node.bs.items())
            combined.sort()
            for k, v in combined:
                out.append(_formatOuterAttr(k, v))
        if node.classes is not None:
            clsVal = " ".join(sorted(node.classes))
            out.append(_formatOuterAttr("class", clsVal))
        out.append(">")
        if tag in voidEls:
            return
        for c in node.children:
            if isinstance(c, Element):
                _emit(c)
            else:
                text = c
                if "&" in text:
                    text = text.replace("&", "&amp;")
                if "<" in text:
                    text = text.replace("<", "&lt;")
                if ">" in text:
                    text = text.replace(">", "&gt;")
                out.append(text)
        out.append(f"</{tag}>")

    _emit(el)
    return "".join(out)


def innerHTML(el: t.ElementT | None) -> str:
    if el is None:
        return ""
    parts: list[str] = []
    for c in el.children:
        if isinstance(c, Element):
            parts.append(_serializeOuterHTML(c))
        else:
            parts.append(c)
    return "".join(parts)


def outerHTML(
    el: t.NodeT | None,
    literal: bool = False,
    with_tail: bool = False,  # pylint: disable=unused-argument
) -> str:
    if el is None:
        return ""
    if isinstance(el, str):
        return el
    if not literal and el.bs is not None and "bs-autolink-syntax" in el.bs:
        return el.bs["bs-autolink-syntax"]
    return _serializeOuterHTML(el)


def _allAttrItems(node: Element, *, includeBs: bool = True) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if node.attrs:
        items.extend(node.attrs.items())
    if node.classes is not None:
        items.append(("class", " ".join(sorted(node.classes))))
    if includeBs:
        if node.lineNumber is not None:
            items.append(("bs-line-number", node.lineNumber))
        if node.parseContext is not None:
            items.append(("bs-parse-context", node.parseContext))
        if node.bs:
            items.extend(node.bs.items())
    items.sort()
    return items


def printNodeTree(node: t.NodeT | str, maxDepth: int | None = None, depth: int = 0) -> str:
    # Debugging tool
    if isinstance(node, str):
        content = repr(node)
        if len(content) > 60:
            content = content[:60] + " [...]"
        return "#text: " + content
    if isOddNode(node):
        return outerHTML(node)
    subLines: list[list[str]] = []
    if isinstance(node, list):
        s = "[]"
    else:
        s = f"{serializeTag(node, includeBs=True, shortenAttrs=True)}"
    if len(s) > 60:
        s = f"<{node._tag} [...]>"
        subLines.append([])
        for k, v in _allAttrItems(node, includeBs=True):
            if len(v) < 80:
                subLines[0].append(f'# {k!s}="{escapeAttr(str(v))}"')
            else:
                subLines[0].append(f'# {k!s}="{escapeAttr(str(v[0:40]))}[...]"')
    if not maxDepth or depth < maxDepth:
        subLines.extend(printNodeTree(child, maxDepth, depth + 1).split("\n") for child in node.children)
    else:
        childCount = f"({len(node.children)} children)"
        if not subLines and len(s) < 40:
            s += " " + childCount
        else:
            subLines.append([childCount])
    if subLines:
        for childLines in subLines[:-1]:
            childLines[0] = " ├" + childLines[0]
            childLines[1:] = [" │" + line for line in childLines[1:]]
            s += "\n" + "\n".join(childLines)
        childLines = subLines[-1]
        childLines[0] = " ╰" + childLines[0]
        childLines[1:] = ["  " + line for line in childLines[1:]]
        s += "\n" + "\n".join(childLines)
    return s


def linkTextsFromElement(el: t.ElementT) -> list[str]:
    texts: list[str] = []
    dataLt = el.attrs.get("data-lt") if el.attrs is not None else None
    if dataLt == "":
        return []
    elif dataLt:
        if dataLt in ("|", "||", "|||"):
            texts = [dataLt]
        else:
            texts = [x.strip() for x in dataLt.split("|")]
    else:
        tag = el._tag
        if tag in ("dfn", "a"):
            texts = [textContent(el).strip()]
        elif tag in _SECTION_HEADING_SET:
            textEl = findFirstByClass(el, "content")
            if textEl is None:
                textEl = el
            texts = [textContent(textEl).strip()]
    localLt = el.attrs.get("data-local-lt") if el.attrs is not None else None
    if localLt:
        localTexts = [x.strip() for x in localLt.split("|")]
        for text in localTexts:
            if text in texts:
                # lt and local-lt both specify the same thing
                raise DuplicatedLinkText(text, texts + localTexts, el)
        texts += localTexts

    texts = [_WS_RE.sub(" ", x) for x in texts if x != ""]
    return texts


_WS_RE = re.compile(r"\s+")


class DuplicatedLinkText(Exception):
    def __init__(self, offendingText: str, allTexts: list[str], el: t.ElementT) -> None:
        super().__init__()
        self.offendingText = offendingText
        self.allTexts = allTexts
        self.el = el

    def __unicode__(self) -> str:
        return f"<Text '{self.offendingText}' shows up in both lt and local-lt>"


def firstLinkTextFromElement(el: t.ElementT) -> str | None:
    try:
        texts = linkTextsFromElement(el)
    except DuplicatedLinkText as e:
        texts = e.allTexts
    return texts[0] if len(texts) > 0 else None


def serializeTag(el: t.ElementT, includeBs: bool = False, shortenAttrs: bool = False) -> str:
    # Serialize *just* the opening tag for the element.
    # Use when you want to output the HTML,
    # but it might be a container with a lot of content.
    tag = "<" + el._tag
    for n, v in _allAttrItems(el, includeBs=includeBs):
        if shortenAttrs and len(v) > 40:
            v = str(v[0:30]) + "[...]" + str(v[-5:])
        tag += f' {n!s}="{escapeAttr(str(v))}"'
    tag += ">"
    return tag


def tagName(el: t.ElementT | None) -> str | None:
    if el is None:
        return None
    return el._tag


_FOLD_WS_RE = re.compile(r"[\s\xa0]+")


def foldWhitespace(text: str) -> str:
    return _FOLD_WS_RE.sub(" ", text)


def sortElements(el: t.Iterable[t.ElementT]) -> list[t.ElementT]:
    return sorted(el, key=lambda x: (x.lineNumber or "", textContent(x)))


def parseRawHTML(text: str, *, context: str, startLine: int = 1) -> list[t.NodeT]:
    config = parser.ParseConfig(rawHtml=True, context=context)
    container = parser.buildFragment(
        parser.nodesFromHtml(text, config, startLine=startLine, closeElements=True, context=context),
    )
    return container.clearChildren()


def parseBikeshedHTML(doc: t.SpecT, text: str, *, context: str, startLine: int = 1) -> list[t.NodeT]:
    config = parser.ParseConfig.fromSpec(doc, context=context)
    container = parser.buildFragment(
        parser.nodesFromHtml(text, config, startLine=startLine, closeElements=True, context=context),
    )
    return container.clearChildren()


def parseInto(
    container: t.ElementT,
    text: str,
    *,
    context: str,
    startLine: int = 1,
    allowEmpty: bool = False,
) -> t.ElementT:
    clearContents(container)
    appendChild(container, *parseRawHTML(text, context=context, startLine=startLine), allowEmpty=allowEmpty)
    return container


def escapeHTML(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def escapeAttr(text: str) -> str:
    return text.replace("&", "&amp;").replace("'", "&apos;").replace('"', "&quot;")


def clearContents(el: t.ElementT) -> t.ElementT:
    el.clearChildren()
    return el


def parentElement(el: t.ElementT | None, depth: int = 1) -> t.ElementT | None:
    for _ in range(depth):
        if el is None:
            return None
        el = el.parent
    return el


def nextSiblingNode(el: t.ElementT) -> t.ElementT | None:
    return el.nextSiblingElement()


def nextSiblingElement(el: t.ElementT) -> t.ElementT | None:
    return el.nextSiblingElement()


@t.overload
def appendChild(parent: t.ElementT, *els: t.NodeT | None, allowEmpty: t.Literal[False] = False) -> t.ElementT: ...


@t.overload
def appendChild(parent: t.ElementT, *els: t.NodeT | None, allowEmpty: bool) -> t.ElementT | None: ...


def appendChild(parent: t.ElementT, *children: t.NodeT | None, allowEmpty: bool = False) -> t.ElementT | None:
    # Appends either text or an element.
    if len(children) == 0:
        if not allowEmpty:
            msg = "Empty child list appended without allowEmpty=True"
            raise Exception(msg)
        return None
    pChildren = parent.children
    idx = parent.index
    ret: t.ElementT | None = None
    for child in children:
        if child is None:
            continue
        if isinstance(child, Element):
            if child.parent is not None:
                child.detach()
            pChildren.append(child)
            child.parent = parent
            parent._linkAppendEl(child)
            if idx is not None:
                idx.attachSubtree(child)
            ret = child
        else:
            if child:
                if pChildren and isinstance(pChildren[-1], str):
                    pChildren[-1] += child
                else:
                    pChildren.append(child)
            ret = None
    return ret


def _normalizeInsertNodes(nodes: t.Sequence[t.NodeT]) -> list[t.NodeT]:
    """Detach any attached Elements in `nodes`, skip empty strings, and coalesce adjacent strings."""
    res: list[t.NodeT] = []
    for n in nodes:
        if isinstance(n, Element):
            if n.parent is not None:
                n.detach()
            res.append(n)
        elif n:
            if res and isinstance(res[-1], str):
                res[-1] += n
            else:
                res.append(n)
    return res


def _spliceChildren(parent: Element, pos: int, nodes: list[t.NodeT], nextEl: Element | None) -> None:
    """Splice normalized `nodes` into `parent.children` at `pos`, updating sibling links, boundary strings, and index."""
    if not nodes:
        return
    pChildren = parent.children
    idx = parent.index

    # Coalesce right boundary with pChildren[pos] if both are strings.
    if pos < len(pChildren) and isinstance(nodes[-1], str) and isinstance(pChildren[pos], str):
        pChildren[pos] = nodes.pop() + pChildren[pos]  # type: ignore[operator]
        if not nodes:
            return

    # Coalesce left boundary with pChildren[pos - 1] if both are strings.
    if pos > 0 and isinstance(nodes[0], str) and isinstance(pChildren[pos - 1], str):
        pChildren[pos - 1] += nodes[0]  # type: ignore[operator]
        nodes = nodes[1:]
        if not nodes:
            return

    pChildren[pos:pos] = nodes
    newEls = [n for n in nodes if isinstance(n, Element)]
    if newEls:
        for el in newEls:
            el.parent = parent
        parent._linkInsertElsBefore(newEls, nextEl)
        if idx is not None:
            for el in newEls:
                idx.attachSubtree(el)


def prependChild(parent: t.ElementT, *children: t.NodeT) -> None:
    if not children:
        return
    nodes = _normalizeInsertNodes(children)
    _spliceChildren(parent, 0, nodes, parent._firstChildEl)


def insertBefore(target: t.ElementT, *els: t.NodeT) -> t.ElementT:
    parent = target.parent
    assert parent is not None
    if not els:
        return target
    nodes = _normalizeInsertNodes(els)
    pos = parent.children.index(target)
    _spliceChildren(parent, pos, nodes, target)
    return target


def insertAfter(target: t.ElementT, *els: t.NodeT) -> t.ElementT:
    parent = target.parent
    assert parent is not None
    if not els:
        return target
    nodes = _normalizeInsertNodes(els)
    pos = parent.children.index(target) + 1
    if pos < len(parent.children) and isinstance(parent.children[pos], str):
        pos += 1
    _spliceChildren(parent, pos, nodes, target._nextEl)
    for n in reversed(nodes):
        if isinstance(n, Element):
            return n
    return target


def copyNode(node: t.ElementT) -> t.ElementT:
    return node.clone(deep=True, stripLineNumbers=True)


def removeNode(node: t.ElementT) -> t.ElementT:
    node.detach()
    return node


def replaceNode(node: t.ElementT, *replacements: t.NodeT) -> t.NodeT | None:
    if len(replacements) == 1 and node is replacements[0]:
        # Sometimes we replace a node.... with itself
        return node
    insertBefore(node, *replacements)
    removeNode(node)
    if replacements:
        return replacements[0]
    return None


def transferAttributes(source: t.ElementT, target: t.ElementT, *, mergeClass: bool = False) -> t.ElementT:
    if source.attrs:
        for k, v in source.attrs.items():
            target.set(k, v)
    if source.bs:
        for k, v in source.bs.items():
            target.set(k, v)
    if source.lineNumber is not None:
        target.lineNumber = source.lineNumber
    if source.parseContext is not None:
        target.parseContext = source.parseContext
    if source.classes is not None:
        if mergeClass and target.classes is not None:
            for c in source.classes:
                target.addClass(c)
        else:
            target.set("class", " ".join(source.classes))
    return target


def appendContents(el: t.ElementT, container: t.ElementT | t.NodeListT) -> t.ElementT:
    # Accepts either an iterable *or* a container element
    if isinstance(container, Element):
        nodes: t.NodeListT = container.clearChildren()
    else:
        nodes = container
    appendChild(el, *nodes, allowEmpty=True)
    return el


def replaceContents(el: t.ElementT, newElements: t.ElementT | t.NodeListT) -> t.ElementT:
    clearContents(el)
    return appendContents(el, newElements)


def replaceWithContents(el: t.ElementT) -> t.NodeT | None:
    return replaceNode(el, *el.clearChildren())


def moveContents(toEl: t.ElementT, fromEl: t.ElementT) -> None:
    replaceContents(toEl, fromEl)


def wrapContents(parentEl: t.ElementT, wrapperEl: t.ElementT) -> t.ElementT:
    appendContents(wrapperEl, parentEl)
    appendChild(parentEl, wrapperEl, allowEmpty=True)
    return parentEl


def headingLevelOfElement(el: t.ElementT) -> str | None:
    for heading in relevantHeadings(el, levels=[2, 3, 4, 5, 6]):
        if heading.attrs is not None and "data-level" in heading.attrs:
            return heading.attrs["data-level"]
    return None


def relevantHeadings(startEl: t.ElementT, levels: list[int] | None = None) -> t.Generator[t.ElementT, None, None]:
    if levels is None:
        levels = [1, 2, 3, 4, 5, 6]
    tagNames = ["h" + str(level) for level in levels]
    currentHeadingLevel = float("inf")
    for el in scopingElements(startEl, tagNames):
        tagLevel = int(el._tag[1])
        if tagLevel < currentHeadingLevel:
            yield el
            currentHeadingLevel = tagLevel
        if tagLevel == 2:
            return


def sectionName(doc: t.SpecT, el: t.ElementT) -> str | None:
    """
    Return the name of the nearest section to el,
    or None if that section isn't meant to be referenced.
    """
    try:
        h = next(relevantHeadings(el))
    except StopIteration:
        return "Unnamed section"
    if hasClass(doc, h, "no-ref"):
        return None
    return textContent(h)


def collectLinksWithSectionNames(
    doc: t.SpecT,
    root: t.ElementT | None = None,
    links: dict[t.ElementT, str | None] | None = None,
    name: str | None = "Unnamed section",
) -> dict[t.ElementT, str | None]:
    # Tree-walk to collect all links, and compute their section names
    # along the way.
    if links is None:
        links = {}
    if root is None:
        root = doc.body
    headingEls = elements.HEADING_ELEMENTS
    for child in root.children:
        if not isinstance(child, Element):
            continue
        ctag = child._tag
        if ctag == "a":
            links[child] = name
            continue
        if ctag in headingEls:
            if child.classes is not None and "no-ref" in child.classes:
                name = None
            else:
                name = _WS_RE.sub(" ", textContent(child).strip())
        if child.children:
            collectLinksWithSectionNames(doc, child, links, name)
    return links


def scopingElements(startEl: t.ElementT, tags: list[str]) -> t.Generator[t.ElementT, None, None]:
    # Elements that could form a "scope" for the startEl
    # Ancestors, and preceding siblings of ancestors.
    # Maps to the things that can establish a counter scope.
    tagFilter = frozenset(tags)

    for sib in startEl.iterSiblings(preceding=True):
        if sib._tag in tagFilter:
            yield sib
    cur = startEl.parent
    while cur is not None:
        if cur._tag in tagFilter:
            yield cur
        for sib in cur.iterSiblings(preceding=True):
            if sib._tag in tagFilter:
                yield sib
        cur = cur.parent


def treeElements(
    el: t.ElementT,
    *tags: str,
    oddNodes: bool = False,  # pylint: disable=unused-argument
) -> t.Iterator[t.ElementT]:
    return el.iterElements(*tags)


def childElements(
    parentEl: t.ElementT,
    oddNodes: bool = False,  # pylint: disable=unused-argument
) -> t.Iterator[t.ElementT]:
    cur = parentEl._firstChildEl
    while cur is not None:
        yield cur
        cur = cur._nextEl


def siblingElements(el: t.ElementT, preceding: bool = False) -> t.Iterable[t.ElementT]:
    return el.iterSiblings(preceding=preceding)


def ancestorElements(el: t.ElementT, self: bool = False) -> t.Iterator[t.ElementT]:
    return el.iterAncestors(includeSelf=self)


def childNodes(
    parentEl: t.ElementT,
    clear: bool = False,
    skipOddNodes: bool = True,  # pylint: disable=unused-argument
    mergeText: bool = False,  # pylint: disable=unused-argument
) -> list[t.NodeT]:
    """
    Returns all child nodes (`Element | str`) of `parentEl` in DOM order.
    If `clear=True`, detaches all children from `parentEl` and returns them.
    """
    if clear:
        return parentEl.clearChildren()
    return list(parentEl.children)


def nodeIter(
    el: t.ElementT,
    clear: bool = False,
    skipOddNodes: bool = True,  # pylint: disable=unused-argument
) -> t.Generator[t.NodeT, None, None]:
    if isinstance(el, str):
        yield el
        return
    yield el
    children = el.clearChildren() if clear else list(el.children)
    for c in children:
        if isinstance(c, Element):
            yield from nodeIter(c, clear=clear)
        else:
            yield c


def treeAttr(el: t.ElementT, attrName: str) -> str | None:
    cur: Element | None = el
    if attrName.startswith("bs-") and attrName not in ("bs-line-number", "bs-parse-context"):
        while cur is not None:
            if cur.bs is not None and attrName in cur.bs:
                return cur.bs[attrName]
            cur = cur.parent
        return None
    while cur is not None:
        val = cur.get(attrName)
        if val is not None:
            return val
        cur = cur.parent
    return None


def closestAttr(el: t.ElementT, *attrs: str) -> tuple[str, str] | tuple[None, None]:
    cur: Element | None = el
    while cur is not None:
        for attrName in attrs:
            val = cur.get(attrName)
            if val is not None:
                return attrName, val
        cur = cur.parent
    return None, None


def closestAncestor(el: t.ElementT, pred: ElementPredT) -> t.ElementT | None:
    cur = el.parent
    while cur is not None:
        if pred(cur):
            return cur
        cur = cur.parent
    return None


def filterAncestors(el: t.ElementT, pred: ElementPredT) -> t.Generator[t.ElementT, None, None]:
    cur = el.parent
    while cur is not None:
        if pred(cur):
            yield cur
        cur = cur.parent


def hasAncestor(el: t.ElementT, pred: ElementPredT) -> bool:
    cur = el.parent
    while cur is not None:
        if pred(cur):
            return True
        cur = cur.parent
    return False


def removeAttr(el: t.ElementT, *attrNames: str) -> t.ElementT:
    for attrName in attrNames:
        el.deleteAttr(attrName)
    return el


def renameAttr(el: t.ElementT, oldAttr: str, newAttr: str) -> t.ElementT:
    val = el.get(oldAttr)
    if val is not None:
        el.set(newAttr, val)
        el.deleteAttr(oldAttr)
    return el


def hasAnyAttr(el: t.ElementT, *attrNames: str) -> bool:
    return any(el.hasAttr(attrName) for attrName in attrNames)


def hasAttr(el: t.ElementT, attrName: str) -> bool:
    return el.hasAttr(attrName)


def hasAttrs(el: t.ElementT) -> bool:
    return el.hasAnyAttrs()


def addClass(doc: t.SpecT, el: t.ElementT, cls: str) -> t.ElementT:  # pylint: disable=unused-argument
    el.addClass(cls)
    return el


def hasClass(doc: t.SpecT, el: t.ElementT, cls: str) -> bool:  # pylint: disable=unused-argument
    return el.classes is not None and cls in el.classes


def removeClass(el: t.ElementT, cls: str) -> t.ElementT:
    el.removeClass(cls)
    return el


def isElement(node: t.Any) -> t.TypeIs[t.ElementT]:
    return isinstance(node, Element)


def isNode(node: t.Any) -> t.TypeIs[t.NodeT]:
    return isinstance(node, (Element, str))


def isOddNode(node: t.Any) -> bool:
    return not isinstance(node, (Element, str))


def isNormative(doc: t.SpecT, el: t.ElementT) -> bool:
    # Returns whether the element is "informative" or "normative" with a crude algo.
    # Currently just tests whether the element is in a class=example or class=note block, or not.
    cached = el._normative
    if cached is not None:
        return cached
    elClasses = el.classes
    if elClasses:
        if not elClasses.isdisjoint(doc.informativeClassSet):
            el._normative = False
            return False
        if "normative" in elClasses:
            el._normative = True
            return True
    parent = el.parent
    if parent is None:
        el._normative = True
        return True
    norm = isNormative(doc, parent)
    el._normative = norm
    return norm


def isEmpty(el: t.ElementT) -> bool:
    # Returns whether the element is empty - no non-whitespace text or child elements.
    children = el.children
    if not children:
        return True
    return len(children) == 1 and isinstance(children[0], str) and children[0].isspace()


def hasChildElements(el: t.ElementT) -> bool:
    return el._firstChildEl is not None


# If the element has one child element (and no significant surrounding text), returns it.
# Otherwise, returns None
def hasOnlyChild(el: t.ElementT, wsAllowed: bool = True) -> t.ElementT | None:
    children = el.children
    n = len(children)
    if n == 0 or n > 3:
        return None
    single: Element | None = None
    for c in children:
        if isinstance(c, Element):
            if single is not None:
                return None
            single = c
        else:
            if not wsAllowed or not c.isspace():
                return None
    return single


def isOnlyChild(el: t.ElementT, wsAllowed: bool = True) -> bool:
    parent = el.parent
    if parent is None:
        return True
    return hasOnlyChild(parent, wsAllowed) is not None


def fixSurroundingTypography(el: t.ElementT) -> t.ElementT:
    parent = el.parent
    if parent is None:
        return el
    children = parent.children
    idx = children.index(el)
    if idx + 1 < len(children):
        nxt = children[idx + 1]
        if isinstance(nxt, str) and nxt.startswith("'"):
            children[idx + 1] = "’" + nxt[1:]
    return el


def unfixTypography(text: str) -> str:
    if "’" in text:
        text = text.replace("’", "'")
    if "—<wbr>" in text:
        text = text.replace("—<wbr>", "--")
    return text


def emptyText(text: str | None, wsAllowed: bool = True) -> bool:
    if text is None:
        return True
    if not wsAllowed:
        return text == ""
    return text.strip() == ""


def hashContents(el: t.ElementT) -> str:
    # Hash the contents of an element into an 8-character alphanum string.
    # Generally used for generating probably-unique IDs.
    # Normalize whitespace away to avoid git-related newline normalization issues.
    text = _WS_RE.sub(" ", textContent(el).strip()).encode("ascii", "xmlcharrefreplace")
    return hashlib.md5(text).hexdigest()[0:8]


def replaceMacrosTextly(text: str, macros: t.Mapping[str, str], context: str) -> str:
    def macroReplacer(match: t.Match) -> str:
        fullText = match.group(0)
        innerText = match.group(2).lower() or ""
        optional = match.group(3) == "?"
        if fullText.startswith("\\"):
            return fullText[1:]
        if fullText.startswith("[["):
            return fullText
        if innerText in macros:
            return macros[innerText]
        if optional:
            return ""
        die(
            f"Found unmatched text macro {fullText}. Correct the macro, or escape it with a leading backslash.",
            lineNum=context,
        )
        return fullText

    return re.sub(r"(\\|\[)?\[([A-Z\d-]*[A-Z][A-Z\d-]*)(\??)\]", macroReplacer, text)


def fixupIDs(doc: t.SpecT, els: t.Iterable[t.ElementT]) -> None:
    if not isinstance(els, (list, tuple, set)):
        els = tuple(els)
    if not els:
        return
    addOldIDs(els)
    dedupIDs(doc)


def safeID(doc: t.SpecT, id: str) -> str:
    trans = doc.md.translateIDs
    if id in trans:
        return trans[id]
    return id


def uniqueID(*s: str) -> str:
    return hashlib.md5("".join(s).encode("utf-8")).hexdigest()[:8]


def addOldIDs(els: t.Iterable[t.ElementT]) -> None:
    for el in els:
        if el.bs is None or not (oldIdAttr := el.bs.get("bs-oldids")):
            continue
        oldIDs = [id.strip() for id in oldIdAttr.strip().split(",")]
        for oldID in oldIDs:
            prependChild(el, E.span({"id": oldID, "class": "bs-old-id"}))
        # Remove so repeated addOldIDs()/fixupIDs() passes don't duplicate spans.
        el.deleteAttr("bs-oldids")


_ISSUE_ID_RE = re.compile(r"issue-[0-9a-fA-F]{8}$")


def dedupIDs(doc: t.SpecT) -> None:
    idx = doc.document.index
    if idx is not None:
        if not idx.dupeIds:
            return
        dupesOrdered: list[tuple[list[float], str, list[Element]]] = []
        for dupeId in list(idx.dupeIds):
            els = idx.byIdOrdered(dupeId)
            if len(els) > 1:
                dupesOrdered.append((_orderKey(els[0]), dupeId, els))
        if not dupesOrdered:
            return
        dupesOrdered.sort(key=lambda x: x[0])
        seenIds: set[str] = set(idx.byId.keys())
        complaints: list[tuple[SortableLineNumber, str]] = []
        for _, dupeId, els in dupesOrdered:
            warnAboutDupes = not (dupeId.startswith("ref-for-") or _ISSUE_ID_RE.match(dupeId))
            complaintEls: list[Element] = []
            if warnAboutDupes:
                for el in els:
                    if el.bs is not None and "bs-silently-dedup" in el.bs:
                        continue
                    complaintEls.append(el)
            dedupIndex = 1
            for el in els[1:]:
                altId = el.bs.get("bs-alternate-id") if el.bs is not None else None
                if altId and altId not in seenIds:
                    newId = safeID(doc, altId)
                    el.set("id", newId)
                    seenIds.add(altId)
                    seenIds.add(newId)
                    if el in complaintEls:
                        complaintEls.remove(el)
                    continue
                altId = f"{dupeId}{circledDigits(dedupIndex)}"
                while altId in seenIds:
                    dedupIndex += 1
                    altId = f"{dupeId}{circledDigits(dedupIndex)}"
                dedupIndex += 1
                newId = safeID(doc, altId)
                el.set("id", newId)
                seenIds.add(altId)
                seenIds.add(newId)

            if len(complaintEls) > 1:
                elLocations = sorted(
                    ((sortableLineNumber(approx := approximateLineNumber(el)), el, approx) for el in complaintEls),
                    key=lambda x: x[0],
                )
                details = ", ".join(f"<{el._tag}> on line {approx}" for _, el, approx in elLocations)
                complaints.append((elLocations[0][0], f"  '{dupeId}': {details}"))

        if complaints:
            complaints.sort(key=lambda x: x[0])
            warn(
                "Multiple elements have the same id; deduping, but these IDs may not be stable across revisions:\n"
                + "\n".join(msg for _, msg in complaints),
            )
        return

    # Fallback if somehow called without an index
    firstSeen: dict[str, t.ElementT] = {}
    dupes: dict[str, list[t.ElementT]] = {}
    for el in doc.document.iterElements():
        elId = el.get("id")
        if elId is None:
            continue
        if elId in firstSeen:
            if elId in dupes:
                dupes[elId].append(el)
            else:
                dupes[elId] = [firstSeen[elId], el]
        else:
            firstSeen[elId] = el
    if not dupes:
        return
    complaints = []
    for dupeId, els in dupes.items():
        warnAboutDupes = not (dupeId.startswith("ref-for-") or _ISSUE_ID_RE.match(dupeId))
        complaintEls = []
        if warnAboutDupes:
            for el in els:
                if el.bs is not None and "bs-silently-dedup" in el.bs:
                    continue
                complaintEls.append(el)
        dedupIndex = 1
        for el in els[1:]:
            altId = el.bs.get("bs-alternate-id") if el.bs is not None else None
            if altId and altId not in firstSeen:
                el.set("id", safeID(doc, altId))
                firstSeen[altId] = el
                if el in complaintEls:
                    complaintEls.remove(el)
                continue
            altId = f"{dupeId}{circledDigits(dedupIndex)}"
            while altId in firstSeen:
                dedupIndex += 1
                altId = f"{dupeId}{circledDigits(dedupIndex)}"
            dedupIndex += 1
            el.set("id", safeID(doc, altId))
            firstSeen[altId] = el
        if len(complaintEls) > 1:
            elLocations = sorted(
                ((sortableLineNumber(approx := approximateLineNumber(el)), el, approx) for el in complaintEls),
                key=lambda x: x[0],
            )
            details = ", ".join(f"<{el._tag}> on line {approx}" for _, el, approx in elLocations)
            complaints.append((elLocations[0][0], f"  '{dupeId}': {details}"))
    if complaints:
        complaints.sort(key=lambda x: x[0])
        warn(
            "Multiple elements have the same id; deduping, but these IDs may not be stable across revisions:\n"
            + "\n".join(msg for _, msg in complaints),
        )


def approximateLineNumber(el: t.ElementT, setIntermediate: bool = True) -> str | None:
    if el.lineNumber:
        return el.lineNumber
    parent = el.parent
    if parent is None:
        return None
    approx = approximateLineNumber(parent, setIntermediate=setIntermediate)
    if approx is None:
        return None
    if approx[0].isdigit():
        approx = "~" + approx
    if setIntermediate:
        el.lineNumber = approx
    return approx


class SortableLineNumber(t.NamedTuple):
    line: int = 0
    col: int = 0


_ZERO_LINE_NUMBER = SortableLineNumber()


def sortableLineNumber(approx: str | None) -> SortableLineNumber:
    if not approx:
        return _ZERO_LINE_NUMBER
    lineStr, _, colStr = approx.lstrip("~").partition(":")
    try:
        line = int(lineStr)
    except ValueError:
        return _ZERO_LINE_NUMBER
    try:
        col = int(colStr)
    except ValueError:
        col = 0
    return SortableLineNumber(line, col)


def parseLineNumber(el: t.ElementT) -> int | None:
    attr = el.lineNumber
    if not attr:
        return None
    try:
        return int(attr)
    except ValueError:
        try:
            return int(attr.partition(":")[0])
        except ValueError:
            return None


_CIRCLED_DIGITS_TABLE = str.maketrans("0123456789", "⓪①②③④⑤⑥⑦⑧⑨")


def circledDigits(num: int) -> str:
    assert num >= 0
    return str(num).translate(_CIRCLED_DIGITS_TABLE)


def collectIds(el: t.ElementT, ids: dict[str, t.ElementT] | None = None) -> dict[str, t.ElementT]:
    if ids is None:
        ids = {}
    idx = el.index
    if idx is not None and el is idx.root:
        for idVal, bucket in idx.byId.items():
            if idVal and idVal not in ids:
                ids[idVal] = next(iter(bucket)) if len(bucket) == 1 else idx.byIdOrdered(idVal)[0]
        return ids
    for child in el.iterElements():
        if child.attrs is not None:
            idVal = child.attrs.get("id")
            if idVal and idVal not in ids:
                ids[idVal] = child
    return ids


def collectAutolinks(el: t.ElementT, links: list[t.ElementT] | None = None) -> list[t.ElementT]:
    if links is None:
        links = []
    idx = el.index
    if idx is not None and (el is idx.root or el._tag == "body"):
        head = idx.root.firstChildElement()
        found: list[Element] = []
        if bsLinks := idx.byTag.get("bs-link"):
            for child in bsLinks:
                if el._tag == "body" and child.parent is head:
                    continue
                found.append(child)
        if aLinks := idx.byTag.get("a"):
            for child in aLinks:
                if child.attrs is None or ("href" not in child.attrs and child.attrs.get("data-link-type") != "biblio"):
                    if el._tag == "body" and child.parent is head:
                        continue
                    found.append(child)
        if len(found) > 1:
            if "a" in idx.dirtyTags or "bs-link" in idx.dirtyTags or (idx.byTag.get("bs-link") and idx.byTag.get("a")):
                found.sort(key=_orderKey)
        links.extend(found)
        return links
    for child in el.iterElements("a", "bs-link"):
        if child._tag == "bs-link" or (
            child.attrs is None or ("href" not in child.attrs and child.attrs.get("data-link-type") != "biblio")
        ):
            links.append(child)
    return links


def collectSyntaxHighlightables(el: t.ElementT, els: list[t.ElementT] | None = None) -> list[t.ElementT]:
    if els is None:
        els = []
    idx = el.index
    if idx is not None and (el is idx.root or el._tag == "body"):
        head = idx.root.firstChildElement()
        for child in idx.byTagsOrdered("xmp", "pre", "code"):
            if el._tag == "body" and child.parent is head:
                continue
            els.append(child)
        return els
    els.extend(el.iterElements("xmp", "pre", "code"))
    return els


def createElement(
    tag: str,
    attrs: t.Mapping[str, str | None] | None = None,
    *children: t.NodeT | None,
) -> t.ElementT:
    el = Element(tag, attrs)
    if children:
        appendChild(el, *children, allowEmpty=True)
    return el


if t.TYPE_CHECKING:

    class ElementCreatorFnT(t.Protocol):
        def __call__(
            self,
            attrsOrChild: t.Mapping[str, str | None] | t.NodeT | None = None,
            *children: t.NodeT | None,
        ) -> t.ElementT: ...


class ElementCreationHelper:
    def __getattr__(self, name: str) -> ElementCreatorFnT:
        attrName = name
        if name in ("inline", "block"):
            name = "bs-" + name

        def _creater(
            attrsOrChild: t.Mapping[str, str | None] | t.NodeT | None = None,
            *children: t.NodeT | None,
        ) -> t.ElementT:
            if attrsOrChild is None:
                return createElement(name, None, *children)
            if isinstance(attrsOrChild, dict):
                return createElement(name, attrsOrChild, *children)
            if isinstance(attrsOrChild, (Element, str)):
                return createElement(name, None, attrsOrChild, *children)
            assert isinstance(attrsOrChild, t.Mapping)
            return createElement(name, attrsOrChild, *children)

        setattr(self, attrName, _creater)
        return _creater


E = ElementCreationHelper()
