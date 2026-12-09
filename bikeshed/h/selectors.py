# pylint: disable=protected-access
from __future__ import annotations

import enum
import functools
import re

from .. import t
from ..messages import die
from .index import INDEXED_ATTRS, INDEXED_BS_ATTRS, DocumentIndex
from .tree import Element

# ---------------------------------------------------------------------------
# Pure-Python CSS selector engine (for extensions and uncommon queries)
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


_VALID_ATTR_OPS = frozenset({"=", "~=", "^=", "$=", "*=", "|="})


class _AttrTest(t.NamedTuple):
    name: str
    op: str
    value: str


class _SimpleSelector(t.NamedTuple):
    tag: str | None
    idVal: str | None
    classes: tuple[str, ...]
    attrs: tuple[_AttrTest, ...]
    empty: bool
    firstChild: bool
    nthChildren: tuple[int, ...]
    nots: tuple[_SimpleSelector, ...]


class _Combinator(enum.Enum):
    NONE = 0
    DESCENDANT = 1
    CHILD = 2


class _SelectorStep(t.NamedTuple):
    combinator: _Combinator
    simple: _SimpleSelector


type _ComplexSelT = tuple[_SelectorStep, ...]


class _BucketKind(enum.Enum):
    NONE = 0
    ALL_ID = 1
    CLASS = 2
    BS = 3
    ATTR = 4
    TAG = 5


def _parseSimpleSelector(s: str, pos: int) -> tuple[_SimpleSelector, int]:
    n = len(s)
    tag: str | None = None
    idVal: str | None = None
    classes: list[str] = []
    attrs: list[_AttrTest] = []
    empty = False
    firstChild = False
    nthChildren: list[int] = []
    nots: list[_SimpleSelector] = []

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
            if not attrName:
                msg = f"Expected attribute name in selector '{s}'"
                raise ValueError(msg)
            while pos < n and s[pos].isspace():
                pos += 1
            if pos < n and s[pos] == "]":
                pos += 1
                attrs.append(_AttrTest(attrName, "", ""))
            else:
                opStart = pos
                if pos < n and s[pos] in "^$*~|":
                    pos += 1
                if pos < n and s[pos] == "=":
                    pos += 1
                op = s[opStart:pos]
                if op not in _VALID_ATTR_OPS:
                    msg = f"Invalid attribute operator '{op}' in selector '{s}'"
                    raise ValueError(msg)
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
                    if pos >= n or s[pos] != q:
                        msg = f"Unclosed attribute quote in selector '{s}'"
                        raise ValueError(msg)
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
                if pos >= n or s[pos] != "]":
                    msg = f"Unclosed '[' in selector '{s}'"
                    raise ValueError(msg)
                pos += 1
                attrs.append(_AttrTest(attrName, op, attrVal))
        elif ch == ":":
            pos += 1
            start = pos
            while pos < n and (s[pos].isalnum() or s[pos] == "-"):
                pos += 1
            pName = s[start:pos]
            if pName == "not":
                if pos >= n or s[pos] != "(":
                    msg = f"Expected '(' after ':not' in selector '{s}'"
                    raise ValueError(msg)
                pos += 1
                while pos < n and s[pos].isspace():
                    pos += 1
                inner, pos = _parseSimpleSelector(s, pos)
                while pos < n and s[pos].isspace():
                    pos += 1
                if pos >= n or s[pos] != ")":
                    msg = f"Unclosed ':not(' in selector '{s}'"
                    raise ValueError(msg)
                pos += 1
                nots.append(inner)
            elif pName == "nth-child":
                if pos >= n or s[pos] != "(":
                    msg = f"Expected '(' after ':nth-child' in selector '{s}'"
                    raise ValueError(msg)
                pos += 1
                argStart = pos
                while pos < n and s[pos] != ")":
                    pos += 1
                if pos >= n:
                    msg = f"Unclosed ':nth-child(' in selector '{s}'"
                    raise ValueError(msg)
                arg = s[argStart:pos].strip()
                pos += 1
                try:
                    nthIdx = int(arg)
                except ValueError:
                    msg = f"Unsupported :nth-child({arg}) argument in selector '{s}' (only integers are supported)"
                    raise ValueError(msg) from None
                nthChildren.append(nthIdx)
            elif pName == "empty":
                empty = True
            elif pName == "first-child":
                firstChild = True
            else:
                msg = f"Unsupported pseudo-class ':{pName}' in selector '{s}'"
                raise ValueError(msg)
        else:
            msg = f"Unexpected character '{ch}' at position {pos} in selector '{s}'"
            raise ValueError(msg)

    return (
        _SimpleSelector(tag, idVal, tuple(classes), tuple(attrs), empty, firstChild, tuple(nthChildren), tuple(nots)),
        pos,
    )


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
        parts: list[_SelectorStep] = []
        comb = _Combinator.NONE
        while pos < n:
            simple, newPos = _parseSimpleSelector(sel, pos)
            if newPos == pos:
                msg = f"Failed to parse selector '{sel}' at position {pos}"
                raise ValueError(msg)
            pos = newPos
            parts.append(_SelectorStep(comb, simple))
            ws = False
            while pos < n and sel[pos].isspace():
                ws = True
                pos += 1
            if pos >= n or sel[pos] == ",":
                if pos < n and sel[pos] == ",":
                    pos += 1
                break
            if sel[pos] == ">":
                comb = _Combinator.CHILD
                pos += 1
                while pos < n and sel[pos].isspace():
                    pos += 1
            elif ws:
                comb = _Combinator.DESCENDANT
            else:
                msg = f"Unexpected token at position {pos} in selector '{sel}'"
                raise ValueError(msg)
        branches.append(tuple(parts))
    return tuple(branches)


def _matchSimple(el: Element, simple: _SimpleSelector) -> bool:
    tag, idVal, classes, attrs, empty, firstChild, nthChildren, nots = simple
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
    if empty and el.children:
        return False
    if firstChild:
        parent = el.parent
        if parent is None or parent.firstChildElement() is not el:
            return False
    if nthChildren:
        if el.parent is None:
            return False
        for targetIdx in nthChildren:
            if targetIdx < 1:
                return False
            count = 1
            cur = el._prevEl
            while cur is not None:
                count += 1
                if count > targetIdx:
                    return False
                cur = cur._prevEl
            if count != targetIdx:
                return False
    if nots:
        for neg in nots:
            if _matchSimple(el, neg):
                return False
    return True


def _matchComplexAt(cur: Element, branch: _ComplexSelT, idx: int, root: Element) -> bool:
    """Recursively match `branch[0..idx]` against `cur` (which already matched `branch[idx].simple`)."""
    if idx == 0:
        return True
    # Ancestor combinators must stay within `root` (though `root` itself can match an ancestor part).
    if cur is root:
        return False
    comb = branch[idx].combinator
    targetSimple = branch[idx - 1].simple
    if comb is _Combinator.CHILD:
        parent = cur.parent
        return (
            parent is not None and _matchSimple(parent, targetSimple) and _matchComplexAt(parent, branch, idx - 1, root)
        )
    # Descendant combinator: try every matching ancestor up to `root` so left-side combinators can backtrack.
    parent = cur.parent
    while parent is not None:
        if _matchSimple(parent, targetSimple) and _matchComplexAt(parent, branch, idx - 1, root):
            return True
        if parent is root:
            break
        parent = parent.parent
    return False


def _matchComplex(el: Element, branch: _ComplexSelT, root: Element) -> bool:
    if not _matchSimple(el, branch[-1].simple):
        return False
    if len(branch) == 1:
        return True
    return _matchComplexAt(el, branch, len(branch) - 1, root)


def _indexedCandidates(idx: DocumentIndex, simple: _SimpleSelector) -> list[Element] | None:
    """Pick the narrowest DocumentIndex bucket for the rightmost simple selector, if any."""
    tag, idVal, classes, attrs, _, _, _, _ = simple
    if idVal is not None:
        return idx.byIdOrdered(idVal)
    # Pick smallest bucket among classes, indexed attrs, indexed bs-attrs, id, and tag.
    bestLen: int | None = None
    bestKind = _BucketKind.NONE
    bestKey: str = ""

    def consider(bucket: dict[Element, None] | None, kind: _BucketKind, key: str) -> bool:
        """Consider `bucket` as candidate source; returns False if bucket is empty (impossible match)."""
        nonlocal bestLen, bestKind, bestKey
        if not bucket:
            return False
        blen = len(bucket)
        if bestLen is None or blen < bestLen:
            bestLen = blen
            bestKind = kind
            bestKey = key
        return True

    if classes:
        for c in classes:
            if not consider(idx.byClass.get(c), _BucketKind.CLASS, c):
                return []
    if attrs:
        for attrName, op, expected in attrs:
            if attrName == "id":
                if op == "=":
                    return idx.byIdOrdered(expected)
                if not idx.byId:
                    return []
                idCount = len(idx.byId)
                if bestLen is None or idCount < bestLen:
                    bestLen = idCount
                    bestKind = _BucketKind.ALL_ID
                    bestKey = ""
            elif attrName == "class" and op == "~=" and expected:
                if not consider(idx.byClass.get(expected), _BucketKind.CLASS, expected):
                    return []
            elif attrName in INDEXED_BS_ATTRS:
                if not consider(idx.byBs.get(attrName), _BucketKind.BS, attrName):
                    return []
            elif attrName in INDEXED_ATTRS:
                if not consider(idx.byAttr.get(attrName), _BucketKind.ATTR, attrName):
                    return []
    if tag is not None:
        if not consider(idx.byTag.get(tag), _BucketKind.TAG, tag):
            return []

    match bestKind:
        case _BucketKind.NONE:
            return None
        case _BucketKind.ALL_ID:
            return idx.allWithIdOrdered()
        case _BucketKind.CLASS:
            return idx.byClassOrdered(bestKey)
        case _BucketKind.BS:
            return idx.byBsOrdered(bestKey)
        case _BucketKind.ATTR:
            return idx.byAttrOrdered(bestKey)
        case _BucketKind.TAG:
            return idx.byTagOrdered(bestKey)


def findAll(sel: str, context: t.SpecT | t.ElementT) -> list[t.ElementT]:
    try:
        branches = _compileSelector(sel)
    except ValueError as e:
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
            candidates = _indexedCandidates(idx, branch[-1].simple)
            if candidates is not None:
                if len(branch) == 1:
                    simple = branch[0].simple
                    return [el for el in candidates if _matchSimple(el, simple)]
                return [el for el in candidates if _matchComplex(el, branch, root)]
        return [el for el in root.iterElements() if _matchComplex(el, branch, root)]

    if idx is not None:
        allIndexed = True
        matched: dict[Element, None] = {}
        for branch in branches:
            candidates = _indexedCandidates(idx, branch[-1].simple)
            if candidates is None:
                allIndexed = False
                break
            if len(branch) == 1:
                simple = branch[0].simple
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
    firstCode = ord(val[0])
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
