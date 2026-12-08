"""In-place DOM dedenting and indentation stripping for `<pre>` and opaque datablocks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .. import h, t

_LEADING_INDENT_RE = re.compile(r"([ \t]+)(.*)")


@dataclass(slots=True)
class _TextSlot:
    """A single string child in `parent.children[childIdx]` split on newlines for in-place editing."""

    parent: t.ElementT
    childIdx: int
    # Setting a part to "" clears its text while keeping the newline; None removes the line break too.
    parts: list[str | None]


class _TextSegment(t.NamedTuple):
    slot: _TextSlot
    partIdx: int


@dataclass(slots=True)
class _DomLine:
    """One logical line spanning one or more text slots and tags inside an element."""

    hasOpenTag: bool = False
    hasCloseTag: bool = False
    segments: list[_TextSegment] = field(default_factory=list)
    # First text segment on the line if no tag preceded it; None means the line starts with a tag (indent 0).
    leadingSegment: _TextSegment | None = None


def transformPre(el: t.ElementT, atomicTags: frozenset[str]) -> None:
    """Strip leading blank lines and shared indent from a `<pre>` element in place."""
    # Removes empty initial lines and shared indent, treating a leading `<code>` wrapper as
    # transparent (and dropping trailing whitespace after `</code>`, which is safe to pop directly
    # from `el.children` because text nodes are not tracked in DocumentIndex or sibling links).
    children = el.children
    unwrapOuterCode = (
        bool(children)
        and h.isElement(children[0])
        and children[0].tag == "code"
        and not children[0].hasAttr("bs-opaque")
    )
    if (
        unwrapOuterCode
        and len(children) >= 2
        and isinstance(children[-1], str)
        and children[-1].isspace()
        and h.isElement(children[-2])
        and children[-2].tag == "code"
    ):
        children.pop()
    lineNumAdjustment = dedentElement(
        el,
        stripLeadingBlankLines=True,
        atomicTags=atomicTags,
        unwrapOuterCode=unwrapOuterCode,
    )
    if lineNumAdjustment:
        el.set("bs-line-number-content-adjustment", str(lineNumAdjustment))


def transformOpaque(el: t.ElementT, atomicTags: frozenset[str]) -> None:
    """Remove shared indent from a custom/block opaque element without stripping leading blank lines."""
    dedentElement(el, stripLeadingBlankLines=False, atomicTags=atomicTags)


def dedentElement(
    el: t.ElementT,
    *,
    stripLeadingBlankLines: bool,
    atomicTags: frozenset[str],
    unwrapOuterCode: bool = False,
    tabSize: int = 2,
) -> int:
    """
    Dedents `el` in place on the DOM without serializing/reparsing HTML.
    Optionally strips leading blank lines (returning the count removed),
    expands leading tabs to `tabSize` spaces (2 by historical Bikeshed `<pre>` convention),
    and removes the smallest shared indent.
    """
    # Fast path when `el` contains only plain text (no child elements).
    children = el.children
    if not children:
        return 0
    if len(children) == 1 and isinstance(children[0], str):
        lines = children[0].split("\n")
        lineNumAdjustment = 0
        if stripLeadingBlankLines:
            while lineNumAdjustment < len(lines) and lines[lineNumAdjustment].strip() == "":
                lineNumAdjustment += 1
            if lineNumAdjustment:
                lines = lines[lineNumAdjustment:]
        lines = removeIndent(lines, tabSize)
        joined = "\n".join(lines) if lines else ""
        if joined:
            children[0] = joined
        else:
            children.clear()
        return lineNumAdjustment

    # Walk the DOM in document order to map text children onto logical lines.
    slots: list[_TextSlot] = []
    domLines: list[_DomLine] = [_DomLine()]

    def addTextSlot(parent: t.ElementT, childIdx: int, text: str) -> None:
        if not text:
            return
        parts: list[str | None] = list(text.split("\n"))
        slot = _TextSlot(parent, childIdx, parts)
        slots.append(slot)
        curLine = domLines[-1]
        firstSeg = _TextSegment(slot, 0)
        curLine.segments.append(firstSeg)
        if not curLine.hasOpenTag and not curLine.hasCloseTag and curLine.leadingSegment is None:
            curLine.leadingSegment = firstSeg
        for partIdx in range(1, len(parts)):
            seg = _TextSegment(slot, partIdx)
            domLines.append(
                _DomLine(
                    segments=[seg],
                    leadingSegment=seg,
                ),
            )

    def walk(node: t.ElementT, *, skipFirstOpenTag: bool = False) -> None:
        seenElement = False
        for childIdx, child in enumerate(node.children):
            if isinstance(child, str):
                addTextSlot(node, childIdx, child)
                continue
            # When unwrapping `<pre><code>...`, treat the first `<code>` open tag as transparent
            # on line 0 so leading blank lines and indentation inside `<code>` are handled normally.
            if not (skipFirstOpenTag and not seenElement):
                domLines[-1].hasOpenTag = True
            seenElement = True
            # Skip recursing into nested opaque/datablock elements; they are dedented on their own visit.
            if (
                child.tag not in atomicTags
                and not child.hasAttr("bs-datablock-type")
                and not child.hasAttr("bs-opaque")
            ):
                walk(child)
                domLines[-1].hasCloseTag = True

    walk(el, skipFirstOpenTag=unwrapOuterCode)

    def isBlankLine(line: _DomLine, *, isLast: bool = False) -> bool:
        if line.hasOpenTag:
            return False
        # Allow closing-tag-only final lines (e.g. `  </code></pre>`) to be treated as blank
        # so their trailing indent doesn't lower the shared indent for the whole block.
        if line.hasCloseTag and not isLast:
            return False
        for slot, idx in line.segments:
            part = slot.parts[idx]
            if part is not None and part.strip() != "":
                return False
        return True

    # Drop leading blank lines (removing both text and newlines via None).
    lastIdx = len(domLines) - 1
    lineNumAdjustment = 0
    startIdx = 0
    if stripLeadingBlankLines:
        while startIdx < len(domLines) and isBlankLine(domLines[startIdx], isLast=(startIdx == lastIdx)):
            for slot, idx in domLines[startIdx].segments:
                slot.parts[idx] = None
            lineNumAdjustment += 1
            startIdx += 1

    # Measure minimum shared indent across non-blank lines (expanding leading tabs to `tabSize` spaces),
    # and clear stray whitespace on blank lines while preserving their newlines.
    minIndentSize: int | None = None
    nonBlankLines: list[_DomLine] = []
    for lineIdx in range(startIdx, len(domLines)):
        line = domLines[lineIdx]
        if isBlankLine(line, isLast=(lineIdx == lastIdx)):
            for slot, idx in line.segments:
                slot.parts[idx] = ""
            continue
        nonBlankLines.append(line)
        if line.leadingSegment is None:
            minIndentSize = 0
            continue
        slot, idx = line.leadingSegment
        part = slot.parts[idx]
        assert part is not None
        match = _LEADING_INDENT_RE.match(part)
        if not match:
            minIndentSize = 0
            continue
        indent = match[1]
        if "\t" in indent:
            indent = indent.replace("\t", " " * tabSize)
            slot.parts[idx] = indent + match[2]
        minIndentSize = len(indent) if minIndentSize is None else min(minIndentSize, len(indent))

    # Strip the shared indent from each non-blank line's leading text segment.
    if minIndentSize is not None and minIndentSize > 0:
        minIndent = " " * minIndentSize
        for line in nonBlankLines:
            if line.leadingSegment is None:
                continue
            slot, idx = line.leadingSegment
            part = slot.parts[idx]
            if part is not None and part.startswith(minIndent):
                slot.parts[idx] = part[minIndentSize:]

    # Rejoin each text slot and write it back to its `parent.children[childIdx]`.
    parentsWithEmpties: dict[t.ElementT, None] = {}
    for slot in slots:
        newText = "\n".join(p for p in slot.parts if p is not None)
        slot.parent.children[slot.childIdx] = newText
        if newText == "":
            parentsWithEmpties[slot.parent] = None
    for parent in parentsWithEmpties:
        parent.children = [c for c in parent.children if c != ""]

    return lineNumAdjustment


def removeIndent(lines: list[str], tabSize: int) -> list[str]:
    """Find the smallest indent across non-whitespace lines and remove it from all lines."""
    minIndentSize: int | None = None
    for i, line in enumerate(lines):
        if line.strip() == "":
            lines[i] = ""
            continue
        match = _LEADING_INDENT_RE.match(line)
        if not match:
            minIndentSize = 0
            continue
        indent = match[1]
        if "\t" in indent:
            indent = indent.replace("\t", " " * tabSize)
            lines[i] = indent + match[2]
        indentSize = len(indent)
        minIndentSize = indentSize if minIndentSize is None else min(minIndentSize, indentSize)
    if minIndentSize is None or minIndentSize == 0:
        # nothing to remove
        return lines
    minIndent = " " * minIndentSize
    for i, line in enumerate(lines):
        if line.startswith(minIndent):
            lines[i] = line[minIndentSize:]
    return lines
