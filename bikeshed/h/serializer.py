# pylint: disable=protected-access
from __future__ import annotations

from .. import t
from . import dom, elements
from .tree import Element

# Precomputed indentation strings to avoid repeated `" " * indent` allocations.
_INDENTS: list[str] = [" " * i for i in range(128)]
_NL_INDENTS: list[str] = ["\n" + " " * i for i in range(128)]

# Per-tag metadata tuple: (unaliased_tag, kind, is_block, bare_open_tag, close_tag)
# `kind` integer codes avoid chained method calls per node:
#    0: normal element
#    1: void element (area, base, br, etc.)
#    2: Bikeshed wrapper element (bs-inline, bs-block) - no start/end tags emitted
#    3: opaque element (pre, etc.) - whitespace preserved, children serialized inline
#    4: raw CDATA element (xmp, script, style) - text not HTML-escaped
#    5: <title> element - raw if `bs-title-contents` bs-attr is present, else normal
#    6: <math> element - inline by default (and when `display=inline`), block if `display=block`
# `close_tag` is:
#   ""         if the end tag is always omitted (or for wrapper elements)
#   None       for <dt>/<dd>, whose end tag is omitted only before another <dt>/<dd> or end of parent
#   f"</{tag}>" otherwise
type TagInfoT = tuple[str, int, bool, str, str | None]

# Cache of tag metadata dicts keyed by `(opaqueEls, blockEls)` so repeated Serializer
# runs (e.g. during tests) reuse already-computed tag entries without recreating or copying.
_TAG_INFO_CACHE: dict[tuple[frozenset[str], frozenset[str]], dict[str, TagInfoT]] = {}


class Serializer:
    inlineEls = elements.INLINE_ELEMENTS
    rawEls = elements.RAW_ELEMENTS
    voidEls = elements.VOID_ELEMENTS
    omitEndTagEls = elements.OMIT_END_TAG_ELEMENTS
    alwaysOmitEndTagEls = elements.ALWAYS_OMIT_END_TAG_ELEMENTS

    def __init__(self, opaqueElements: t.Iterable[str], blockElements: t.Iterable[str]) -> None:
        self.opaqueEls = frozenset(opaqueElements) | elements.DEFAULT_OPAQUE_ELEMENTS
        self.blockEls = frozenset(blockElements) | elements.DEFAULT_BLOCK_ELEMENTS

    def serialize(self, root: Element) -> str:
        """
        Serializes a bespoke Python `Element` tree into an HTML string.

        Because `Element` separates HTML attributes (`attrs`), CSS classes (`classes`),
        and internal Bikeshed metadata (`bs`, `lineNumber`, `parseContext`), serialization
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

        def _getTagInfo(rawTag: str) -> TagInfoT:
            tag = rawTag
            if "{" in tag:
                tag = tag.partition("}")[2]
            if tag == "clippath":
                tag = "clipPath"
            if tag in elements.VOID_ELEMENTS:
                kind = 1
            elif tag in elements.RAW_ELEMENTS:
                kind = 4
            elif tag == "title":
                kind = 5
            elif tag in opaqueEls:
                kind = 3
            elif tag in ("bs-inline", "bs-block"):
                kind = 2
            elif tag == "math":
                kind = 6
            else:
                kind = 0
            isBlock = (tag not in elements.INLINE_ELEMENTS and "-" not in tag) or tag in blockEls
            openTag = "" if kind == 2 else f"<{tag}>"
            if kind == 2 or rawTag in elements.ALWAYS_OMIT_END_TAG_ELEMENTS:
                closeTag: str | None = ""
            elif rawTag in ("dt", "dd"):
                closeTag = None
            else:
                closeTag = f"</{tag}>"
            res = (tag, kind, isBlock, openTag, closeTag)
            tagInfo[rawTag] = res
            return res

        def _isBlockMath(el: Element) -> bool:
            if el.attrs is None:
                return False
            return el.attrs.get("display", "inline").lower() == "block"

        def _formatClasses(classes: set[str]) -> str:
            n = len(classes)
            if n == 0:
                return " class"
            if n == 1:
                c = next(iter(classes))
                try:
                    return singleClassCache[c]
                except KeyError:
                    s = c
                    if "&" in s:
                        s = s.replace("&", "&amp;")
                    if "'" in s:
                        s = s.replace("'", "&apos;")
                    if '"' in s:
                        s = s.replace('"', "&quot;")
                    res = f' class="{s}"'
                    singleClassCache[c] = res
                    return res
            s = " ".join(sorted(classes))
            try:
                return multiClassCache[s]
            except KeyError:
                esc = s
                if "&" in esc:
                    esc = esc.replace("&", "&amp;")
                if "'" in esc:
                    esc = esc.replace("'", "&apos;")
                if '"' in esc:
                    esc = esc.replace('"', "&quot;")
                res = f' class="{esc}"'
                multiClassCache[s] = res
                return res

        def _formatAttr(k: str, v: str) -> str:
            if "{" in k:
                k = k.partition("}")[2]
                if k.startswith("bs-"):
                    return ""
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
                    if "{" in k:
                        k = k.partition("}")[2]
                        if k.startswith("bs-"):
                            return f"<{tag}{_formatClasses(classes)}>" if classes is not None else openTag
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
                    raise Exception(msg)
                write(child)
            write(f"</{tag}>")

        def _writeInline(el: Element, indent_str: str, info: TagInfoT) -> None:
            tag, kind, _, openTag, _ = info

            if kind in (0, 3, 6):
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
                    ckind = cinfo[1]
                    if ckind in (0, 6):
                        cchildren = child.children
                        cn = len(cchildren)
                        if cn == 0:
                            cattrs = child.attrs
                            cclasses = child.classes
                            cstart = (
                                _startTag(cinfo[0], cinfo[3], cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cinfo[3]
                            )
                            cend = cinfo[4] or f"</{cinfo[0]}>"
                            write(cstart + cend)
                            continue
                        if cn == 1 and isinstance(cchildren[0], str):
                            cattrs = child.attrs
                            cclasses = child.classes
                            cstart = (
                                _startTag(cinfo[0], cinfo[3], cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cinfo[3]
                            )
                            cend = cinfo[4] or f"</{cinfo[0]}>"
                            ctext: str = cchildren[0]
                            if "&" in ctext:
                                ctext = ctext.replace("&", "&amp;")
                            if "<" in ctext:
                                ctext = ctext.replace("<", "&lt;")
                            write(f"{cstart}{ctext}{cend}")
                            continue
                    _writeInline(child, indent_str, cinfo)
                write(f"</{tag}>")
            elif kind == 1:
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                write(indent_str + start if indent_str else start)
            elif kind == 2:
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
                        _writeInline(child, indent_str, cinfo)
            elif kind == 4 or (kind == 5 and el.rareBs is not None and el.rareBs.get("bs-title-contents")):
                _writeRaw(tag, openTag, el, indent_str)
            else:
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
                        _writeInline(child, indent_str, cinfo)
                write(f"</{tag}>")

        def _writeBlock(el: Element, indent: int, info: TagInfoT) -> str:
            tag, kind, _, openTag, closeTag = info
            indent_str = _INDENTS[indent] if indent < 128 else " " * indent

            if kind == 1:
                attrs = el.attrs
                classes = el.classes
                start = _startTag(tag, openTag, attrs, classes) if (attrs or classes is not None) else openTag
                write(indent_str + start)
                return ""
            if kind == 3:
                _writeInline(el, indent_str, info)
                return ""
            if kind == 4 or (kind == 5 and el.rareBs is not None and el.rareBs.get("bs-title-contents")):
                _writeRaw(tag, openTag, el, indent_str)
                return ""

            if kind != 2:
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
                ckind = cinfo[1]
                if not cinfo[2] and not (ckind == 6 and _isBlockMath(item)):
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

                    if ckind in (0, 6):
                        cchildren = item.children
                        cn = len(cchildren)
                        if cn == 0:
                            cattrs = item.attrs
                            cclasses = item.classes
                            cstart = (
                                _startTag(cinfo[0], cinfo[3], cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cinfo[3]
                            )
                            write(f"{cstart}{cinfo[4]}")
                            continue
                        if cn == 1 and isinstance(cchildren[0], str):
                            cattrs = item.attrs
                            cclasses = item.classes
                            cstart = (
                                _startTag(cinfo[0], cinfo[3], cattrs, cclasses)
                                if (cattrs or cclasses is not None)
                                else cinfo[3]
                            )
                            ctext = cchildren[0]
                            if "&" in ctext:
                                ctext = ctext.replace("&", "&amp;")
                            if "<" in ctext:
                                ctext = ctext.replace("<", "&lt;")
                            write(f"{cstart}{ctext}{cinfo[4]}")
                            continue
                    _writeInline(item, "", cinfo)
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
                elif kind == 2:
                    write(nl_indent)
                return ""
            return f"{nl_indent}</{tag}>"

        try:
            rinfo = tagInfo[root._tag]
        except KeyError:
            rinfo = _getTagInfo(root._tag)
        _writeBlock(root, 0, rinfo)
        return "".join(out)
