# pylint: disable=protected-access
from __future__ import annotations

from .. import t
from . import dom, elements
from .tree import Element

# Precomputed indentation strings to avoid repeated `" " * indent` allocations.
_INDENTS: list[str] = [" " * i for i in range(128)]
_NL_INDENTS: list[str] = ["\n" + " " * i for i in range(128)]

# Element kind codes stored on `_TagInfo` to avoid chained method/set checks per node.
_KIND_NORMAL: int = 0
_KIND_VOID: int = 1
_KIND_WRAPPER: int = 2  # bs-inline, bs-block — no start/end tags emitted
_KIND_OPAQUE: int = 3  # pre, etc. — whitespace preserved, children serialized inline
_KIND_RAW: int = 4  # xmp, script, style — text not HTML-escaped
_KIND_TITLE: int = 5  # <title> — raw if `bs-title-contents` bs-attr is present, else normal
_KIND_MATH: int = 6  # <math> — inline by default, block if `display=block`
_KIND_TRANSPARENT: int = 7  # <ins>, <del> — inline by default, block if containing a block child


class _TagInfo(t.NamedTuple):
    tag: str
    kind: int
    isBlock: bool
    openTag: str
    # "" if end tag is always omitted (void, wrapper, or ALWAYS_OMIT_END_TAG_ELEMENTS),
    # None for <dt>/<dd> (conditional), else f"</{tag}>"
    closeTag: str | None


# Cache of tag metadata dicts keyed by `(opaqueEls, blockEls)` so repeated Serializer
# runs (e.g. during tests) reuse already-computed tag entries without recreating or copying.
_TAG_INFO_CACHE: dict[tuple[frozenset[str], frozenset[str]], dict[str, _TagInfo]] = {}


class Serializer:
    def __init__(self, opaqueElements: t.Iterable[str], blockElements: t.Iterable[str]) -> None:
        self.opaqueEls = frozenset(opaqueElements) | elements.DEFAULT_OPAQUE_ELEMENTS
        self.blockEls = frozenset(blockElements) | elements.DEFAULT_BLOCK_ELEMENTS

    def serialize(self, root: Element) -> str:
        """
        Serializes a bespoke Python `Element` tree into an HTML string.

        Because `Element` separates HTML attributes (`attrs`), CSS classes (`classes`),
        and internal Bikeshed metadata (promoted `bs-*` slots and `rareBs`), serialization
        never inspects or filters `bs-*` attributes, hits bare `<tag>` in O(1) whenever
        `not el.attrs and el.classes is None`, and walks `el.children` directly without
        LXML `.text`/`.tail` juggling or O(N) `len(el)` calls.
        """
        out: list[str] = ["<!doctype html>"]
        write = out.append

        opaqueEls = self.opaqueEls
        blockEls = self.blockEls

        cacheKey = (opaqueEls, blockEls)
        if cacheKey in _TAG_INFO_CACHE:
            tagInfo = _TAG_INFO_CACHE[cacheKey]
        else:
            tagInfo = {}
            _TAG_INFO_CACHE[cacheKey] = tagInfo
        singleClassCache: dict[str, str] = {}
        multiClassCache: dict[str, str] = {}
        transparentBlockCache: dict[int, bool] = {}

        def _getTagInfo(rawTag: str) -> _TagInfo:
            # Restore SVG camelCase lowercased by the HTML parser.
            tag = "clipPath" if rawTag == "clippath" else rawTag
            if tag in elements.VOID_ELEMENTS:
                kind = _KIND_VOID
            elif tag in elements.RAW_ELEMENTS:
                kind = _KIND_RAW
            elif tag == "title":
                kind = _KIND_TITLE
            elif tag in opaqueEls:
                kind = _KIND_OPAQUE
            elif tag in ("bs-inline", "bs-block"):
                kind = _KIND_WRAPPER
            elif tag == "math":
                kind = _KIND_MATH
            elif tag in ("ins", "del"):
                kind = _KIND_TRANSPARENT
            else:
                kind = _KIND_NORMAL
            isBlock = (
                tag not in elements.INLINE_ELEMENTS and kind != _KIND_TRANSPARENT and "-" not in tag
            ) or tag in blockEls
            openTag = "" if kind == _KIND_WRAPPER else f"<{tag}>"
            if kind in (_KIND_VOID, _KIND_WRAPPER) or rawTag in elements.ALWAYS_OMIT_END_TAG_ELEMENTS:
                closeTag: str | None = ""
            elif rawTag in ("dt", "dd"):
                closeTag = None
            else:
                closeTag = f"</{tag}>"
            res = _TagInfo(tag, kind, isBlock, openTag, closeTag)
            tagInfo[rawTag] = res
            return res

        def _isBlockMath(el: Element) -> bool:
            if el.attrs is None:
                return False
            return el.attrs.get("display", "inline").lower() == "block"

        def _isBlockTransparent(el: Element) -> bool:
            elId = id(el)
            cached = transparentBlockCache.get(elId)
            if cached is not None:
                return cached
            for child in el.children:
                if isinstance(child, str):
                    continue
                ctag = child._tag
                try:
                    cinfo = tagInfo[ctag]
                except KeyError:
                    cinfo = _getTagInfo(ctag)
                cKind = cinfo.kind
                if (
                    cinfo.isBlock
                    or (cKind == _KIND_MATH and _isBlockMath(child))
                    or (cKind == _KIND_TRANSPARENT and _isBlockTransparent(child))
                ):
                    transparentBlockCache[elId] = True
                    return True
            transparentBlockCache[elId] = False
            return False

        def _formatClasses(classes: set[str]) -> str:
            n = len(classes)
            if n == 0:
                return " class"
            if n == 1:
                c = next(iter(classes))
                try:
                    return singleClassCache[c]
                except KeyError:
                    res = f' class="{dom.escapeAttr(c)}"'
                    singleClassCache[c] = res
                    return res
            s = " ".join(sorted(classes))
            try:
                return multiClassCache[s]
            except KeyError:
                res = f' class="{dom.escapeAttr(s)}"'
                multiClassCache[s] = res
                return res

        def _formatAttr(k: str, v: str) -> str:
            # Restore SVG camelCase attribute names lowercased by the HTML parser.
            if k == "viewbox":
                k = "viewBox"
            elif k == "clippath":
                k = "clipPath"
            if v == "":
                return " " + k
            if "&" in v:
                v = v.replace("&", "&amp;")
            if "'" in v:
                v = v.replace("'", "&apos;")
            if '"' in v:
                v = v.replace('"', "&quot;")
            return f' {k}="{v}"'

        def _startTag(
            tag: str,
            openTag: str,
            attrs: dict[str, str] | None,
            classes: set[str] | None,
        ) -> str:
            if not attrs:
                if classes is None:
                    return openTag
                return f"<{tag}{_formatClasses(classes)}>"
            nAttrs = len(attrs)
            if nAttrs == 1:
                for k, v in attrs.items():
                    if k == "viewbox":
                        k = "viewBox"
                    elif k == "clippath":
                        k = "clipPath"
                    if v == "":
                        s0 = " " + k
                    else:
                        if "&" in v:
                            v = v.replace("&", "&amp;")
                        if "'" in v:
                            v = v.replace("'", "&apos;")
                        if '"' in v:
                            v = v.replace('"', "&quot;")
                        s0 = f' {k}="{v}"'
                    if classes is None:
                        return f"<{tag}{s0}>"
                    clsStr = _formatClasses(classes)
                    return f"<{tag}{s0}{clsStr}>" if k < "class" else f"<{tag}{clsStr}{s0}>"
            if nAttrs == 2 and classes is None:
                (k0, v0), (k1, v1) = attrs.items()
                s0 = _formatAttr(k0, v0)
                s1 = _formatAttr(k1, v1)
                return f"<{tag}{s0}{s1}>" if k0 < k1 else f"<{tag}{s1}{s0}>"

            items = sorted(attrs.items())
            res = "<" + tag
            if classes is None:
                for k, v in items:
                    res += _formatAttr(k, v)
                return res + ">"
            clsEmitted = False
            for k, v in items:
                if not clsEmitted and k > "class":
                    res += _formatClasses(classes)
                    clsEmitted = True
                res += _formatAttr(k, v)
            if not clsEmitted:
                res += _formatClasses(classes)
            return res + ">"

        def _writeRaw(tag: str, openTag: str, el: Element, indent_str: str) -> None:
            attrs = el.attrs
            classes = el.classes
            start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
            if tag == "script" and attrs is not None and "src" in attrs:
                write(f"{indent_str}{start}</script>")
                return
            if tag == "title":
                titleContents = el.rareBs.get("bs-title-contents", "") if el.rareBs is not None else ""
                write(f"{indent_str}{start}{titleContents}</title>")
                return
            write(start)
            for child in el.children:
                if isinstance(child, Element):
                    msg = f"Somehow a CDATA element got an element child:\n{dom.outerHTML(el)}"
                    raise ValueError(msg)
                write(child)
            write(f"</{tag}>")

        def _writeInline(el: Element, info: _TagInfo) -> None:
            """Serialize `el` and its descendants inline without inserting pretty-print newlines or indentation."""
            tag, kind, _, openTag, _ = info

            if kind in (_KIND_NORMAL, _KIND_OPAQUE, _KIND_MATH, _KIND_TRANSPARENT):
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                children = el.children
                if not children:
                    write(f"{start}</{tag}>")
                    return
                if len(children) == 1 and isinstance(children[0], str):
                    text: str = children[0]
                    if "&" in text:
                        text = text.replace("&", "&amp;")
                    if "<" in text:
                        text = text.replace("<", "&lt;")
                    write(f"{start}{text}</{tag}>")
                    return
                write(start)
                for child in children:
                    if isinstance(child, str):
                        if "&" in child:
                            child = child.replace("&", "&amp;")
                        if "<" in child:
                            child = child.replace("<", "&lt;")
                        write(child)
                        continue
                    ctag = child._tag
                    try:
                        cinfo = tagInfo[ctag]
                    except KeyError:
                        cinfo = _getTagInfo(ctag)
                    cTag, cKind, _, cOpenTag, cCloseTag = cinfo
                    if cKind in (_KIND_NORMAL, _KIND_MATH, _KIND_TRANSPARENT):
                        cchildren = child.children
                        cn = len(cchildren)
                        if cn == 0:
                            cattrs = child.attrs
                            cclasses = child.classes
                            cstart = (
                                _startTag(cTag, cOpenTag, cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cOpenTag
                            )
                            cend = cCloseTag or f"</{cTag}>"
                            write(cstart + cend)
                            continue
                        if cn == 1 and isinstance(cchildren[0], str):
                            cattrs = child.attrs
                            cclasses = child.classes
                            cstart = (
                                _startTag(cTag, cOpenTag, cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cOpenTag
                            )
                            cend = cCloseTag or f"</{cTag}>"
                            ctext: str = cchildren[0]
                            if "&" in ctext:
                                ctext = ctext.replace("&", "&amp;")
                            if "<" in ctext:
                                ctext = ctext.replace("<", "&lt;")
                            write(f"{cstart}{ctext}{cend}")
                            continue
                    _writeInline(child, cinfo)
                write(f"</{tag}>")
            elif kind == _KIND_VOID:
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                write(start)
            elif kind == _KIND_WRAPPER:
                for child in el.children:
                    if isinstance(child, str):
                        if "&" in child:
                            child = child.replace("&", "&amp;")
                        if "<" in child:
                            child = child.replace("<", "&lt;")
                        write(child)
                    else:
                        ctag = child._tag
                        try:
                            cinfo = tagInfo[ctag]
                        except KeyError:
                            cinfo = _getTagInfo(ctag)
                        _writeInline(child, cinfo)
            elif kind == _KIND_RAW or (
                kind == _KIND_TITLE and el.rareBs is not None and el.rareBs.get("bs-title-contents")
            ):
                _writeRaw(tag, openTag, el, "")
            else:
                # Only reachable for `<title>` without `bs-title-contents`.
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                write(start)
                for child in el.children:
                    if isinstance(child, str):
                        if "&" in child:
                            child = child.replace("&", "&amp;")
                        if "<" in child:
                            child = child.replace("<", "&lt;")
                        write(child)
                    else:
                        ctag = child._tag
                        try:
                            cinfo = tagInfo[ctag]
                        except KeyError:
                            cinfo = _getTagInfo(ctag)
                        _writeInline(child, cinfo)
                write(f"</{tag}>")

        def _writeBlock(el: Element, indent: int, info: _TagInfo) -> str:
            """
            Serialize a block-level `Element` at `indent` spaces in a single pass.

            To avoid pre-scanning children to decide single-line vs multi-line formatting:
            - `header` (`indent_str + "<tag ...>"`) is deferred until the first child forces a layout.
            - If inline content starts first, `header` is written at `headerIdx` optimistically for a
              single-line block; if a block child later appears, `out[headerIdx]` is patched in-place to
              append `nl_next` so the preceding inline run is indented on its own line.
            - Returns `childPendingClose` (e.g. `"</dt>"`/`"</dd>"`) when a `<dt>`/`<dd>` end tag is
              deferred until the caller sees whether the next sibling is another `<dt>`/`<dd>` or end of parent.
            """
            tag, kind, _, openTag, closeTag = info
            indent_str = _INDENTS[indent] if indent < 128 else " " * indent

            if kind == _KIND_VOID:
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                write(indent_str + start)
                return ""
            if kind == _KIND_OPAQUE or (
                kind in (_KIND_NORMAL, _KIND_MATH, _KIND_TRANSPARENT)
                and el.rareBs is not None
                and "bs-opaque" in el.rareBs
            ):
                _writeInline(el, info)
                return ""
            if kind == _KIND_RAW or (
                kind == _KIND_TITLE and el.rareBs is not None and el.rareBs.get("bs-title-contents")
            ):
                _writeRaw(tag, openTag, el, indent_str)
                return ""

            if kind != _KIND_WRAPPER:
                attrs = el.attrs
                classes = el.classes
                header = indent_str + (
                    _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                )
            else:
                header = indent_str

            children = el.children
            if not children:
                if closeTag is not None:
                    write(header + closeTag if closeTag else header)
                    return ""
                write(header)
                return f"</{tag}>"
            if len(children) == 1 and isinstance(children[0], str):
                onlyText: str = children[0]
                if not onlyText.isspace():
                    if "&" in onlyText:
                        onlyText = onlyText.replace("&", "&amp;")
                    if "<" in onlyText:
                        onlyText = onlyText.replace("<", "&lt;")
                    if closeTag is not None:
                        write(f"{header}{onlyText}{closeTag}")
                        return ""
                    write(header + onlyText)
                    return f"</{tag}>"
                if closeTag is not None:
                    write(header + closeTag if closeTag else header)
                    return ""
                write(header)
                return f"</{tag}>"

            pendingText: str | None = None
            hasBlocks = False
            inInlineRun = False
            headerIdx = -1
            childPendingClose = ""

            for item in children:
                if isinstance(item, str):
                    if inInlineRun:
                        if "&" in item:
                            item = item.replace("&", "&amp;")
                        if "<" in item:
                            item = item.replace("<", "&lt;")
                        write(item)
                    elif pendingText is None:
                        pendingText = item
                    else:
                        pendingText += item
                    continue

                ctag = item._tag
                try:
                    cinfo = tagInfo[ctag]
                except KeyError:
                    cinfo = _getTagInfo(ctag)
                cTag, cKind, cIsBlock, cOpenTag, cCloseTag = cinfo
                if not cIsBlock and (
                    cKind < _KIND_MATH
                    or (cKind == _KIND_MATH and not _isBlockMath(item))
                    or (cKind == _KIND_TRANSPARENT and not _isBlockTransparent(item))
                ):
                    # Inline child
                    if not inInlineRun:
                        if hasBlocks:
                            if childPendingClose:
                                write(childPendingClose)
                                childPendingClose = ""
                            nl_next = _NL_INDENTS[indent + 1] if indent + 1 < 128 else "\n" + " " * (indent + 1)
                            if pendingText is not None:
                                if "&" in pendingText:
                                    pendingText = pendingText.replace("&", "&amp;")
                                if "<" in pendingText:
                                    pendingText = pendingText.replace("<", "&lt;")
                                write(nl_next + pendingText)
                                pendingText = None
                            else:
                                write(nl_next)
                        else:
                            headerIdx = len(out)
                            write(header)
                            if pendingText is not None:
                                if "&" in pendingText:
                                    pendingText = pendingText.replace("&", "&amp;")
                                if "<" in pendingText:
                                    pendingText = pendingText.replace("<", "&lt;")
                                write(pendingText)
                                pendingText = None
                        inInlineRun = True

                    if cKind in (_KIND_NORMAL, _KIND_MATH, _KIND_TRANSPARENT):
                        cchildren = item.children
                        cn = len(cchildren)
                        if cn == 0:
                            cattrs = item.attrs
                            cclasses = item.classes
                            cstart = (
                                _startTag(cTag, cOpenTag, cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cOpenTag
                            )
                            cend = cCloseTag or f"</{cTag}>"
                            write(cstart + cend)
                            continue
                        if cn == 1 and isinstance(cchildren[0], str):
                            cattrs = item.attrs
                            cclasses = item.classes
                            cstart = (
                                _startTag(cTag, cOpenTag, cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cOpenTag
                            )
                            cend = cCloseTag or f"</{cTag}>"
                            ctext = cchildren[0]
                            if "&" in ctext:
                                ctext = ctext.replace("&", "&amp;")
                            if "<" in ctext:
                                ctext = ctext.replace("<", "&lt;")
                            write(f"{cstart}{ctext}{cend}")
                            continue
                    _writeInline(item, cinfo)
                else:
                    # Block child
                    if inInlineRun:
                        if not hasBlocks:
                            nl_next = _NL_INDENTS[indent + 1] if indent + 1 < 128 else "\n" + " " * (indent + 1)
                            out[headerIdx] = header + nl_next
                        inInlineRun = False
                    elif not hasBlocks:
                        if pendingText is not None and not pendingText.isspace():
                            nl_next = _NL_INDENTS[indent + 1] if indent + 1 < 128 else "\n" + " " * (indent + 1)
                            if "&" in pendingText:
                                pendingText = pendingText.replace("&", "&amp;")
                            if "<" in pendingText:
                                pendingText = pendingText.replace("<", "&lt;")
                            write(f"{header}{nl_next}{pendingText}\n")
                        else:
                            write(header + "\n")
                        pendingText = None
                        hasBlocks = True
                        childPendingClose = _writeBlock(item, indent + 1, cinfo)
                        continue
                    elif pendingText is not None:
                        if not pendingText.isspace():
                            if childPendingClose:
                                write(childPendingClose)
                                childPendingClose = ""
                            nl_next = _NL_INDENTS[indent + 1] if indent + 1 < 128 else "\n" + " " * (indent + 1)
                            if "&" in pendingText:
                                pendingText = pendingText.replace("&", "&amp;")
                            if "<" in pendingText:
                                pendingText = pendingText.replace("<", "&lt;")
                            write(nl_next + pendingText)
                        pendingText = None
                    if childPendingClose:
                        if ctag not in ("dt", "dd"):
                            write(childPendingClose)
                        childPendingClose = ""
                    hasBlocks = True
                    write("\n")
                    childPendingClose = _writeBlock(item, indent + 1, cinfo)

            if not hasBlocks:
                if inInlineRun:
                    if closeTag is not None:
                        if closeTag:
                            write(closeTag)
                        return ""
                    return f"</{tag}>"
                if pendingText is not None and not pendingText.isspace():
                    if "&" in pendingText:
                        pendingText = pendingText.replace("&", "&amp;")
                    if "<" in pendingText:
                        pendingText = pendingText.replace("<", "&lt;")
                    if closeTag is not None:
                        write(f"{header}{pendingText}{closeTag}")
                        return ""
                    write(header + pendingText)
                    return f"</{tag}>"
                if closeTag is not None:
                    write(header + closeTag if closeTag else header)
                    return ""
                write(header)
                return f"</{tag}>"

            if not inInlineRun and pendingText is not None and not pendingText.isspace():
                if childPendingClose:
                    write(childPendingClose)
                nl_next = _NL_INDENTS[indent + 1] if indent + 1 < 128 else "\n" + " " * (indent + 1)
                if "&" in pendingText:
                    pendingText = pendingText.replace("&", "&amp;")
                if "<" in pendingText:
                    pendingText = pendingText.replace("<", "&lt;")
                write(nl_next + pendingText)

            nl_indent = _NL_INDENTS[indent] if indent < 128 else "\n" + indent_str
            if closeTag is not None:
                if closeTag:
                    write(nl_indent + closeTag)
                elif kind == _KIND_WRAPPER:
                    # Wrapper elements omit tags, but still end their multi-line block with a newline + indent.
                    write(nl_indent)
                return ""
            return f"{nl_indent}</{tag}>"

        try:
            rinfo = tagInfo[root._tag]
        except KeyError:
            rinfo = _getTagInfo(root._tag)
        _writeBlock(root, 0, rinfo)
        return "".join(out)
