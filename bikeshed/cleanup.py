from __future__ import annotations

import re

from PIL import Image

from . import config, h, t
from . import messages as m

_CSS_CLASS_TYPES = config.maybeTypes.union(config.linkTypeToDfnType["propdesc"])


def _isInside(el: t.ElementT, ancestor: t.ElementT) -> bool:
    cur = el.parent
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.parent
    return False


def cleanupHTML(doc: t.SpecT) -> None:
    # Cleanup done immediately before serialization, using DocumentIndex buckets
    # to visit only the elements relevant to each rule instead of scanning the entire DOM.
    head = doc.head
    body = doc.body

    # Move any stray <link>, <meta>, or <style> inside <body> into <head>.
    strayHeadEls = [el for el in h.findByTag(doc, "link", "meta", "style") if _isInside(el, body)]

    # <style scoped> is forbidden.
    styleScoped = []
    for el in h.findByAttr(doc, "scoped"):
        if el.tag == "style":
            m.die(
                "<style scoped> is no longer part of HTML. Ensure your styles can apply document-globally and remove the scoped attribute.",
                el=el,
            )
            styleScoped.append(el)

    # Convert the technically-invalid <nobr> element to an appropriate <span>.
    for el in h.findByTag(doc, "nobr", ordered=False):
        el.tag = "span"
        el.set("style", el.get("style", "") + ";white-space:nowrap")

    # Convert <xmp> to <pre> (must run before pre.idl / pre.cddl styling and pre-ancestor checks).
    for el in h.findByTag(doc, "xmp", ordered=False):
        el.tag = "pre"

    # If we accidentally recognized an autolink shortcut in SVG, kill it.
    for el in h.findByTag(doc, "{http://www.w3.org/2000/svg}a", ordered=False):
        if el.hasAttr("data-link-type"):
            h.removeAttr(el, "data-link-type")
            el.tag = "{http://www.w3.org/2000/svg}tspan"

    # Add .algorithm to [data-algorithm] elements, for styling.
    for el in h.findByAttr(doc, "data-algorithm", ordered=False):
        el.addClass("algorithm")

    # Mark pre.idl and pre.cddl blocks as .def, for styling.
    for el in h.findByClass(doc, "idl", "cddl", ordered=False):
        if el.tag == "pre":
            el.addClass("def")

    # Tag classes on wide types of dfns/links, and check for nested <a> elements.
    idlTypes = config.idlTypes
    cssClassTypes = _CSS_CLASS_TYPES
    for el in h.findByTag(doc, "dfn", ordered=False):
        dfnType = el.get("data-dfn-type")
        if dfnType in idlTypes:
            el.addClass("idl-code")
        if dfnType in cssClassTypes:
            if not h.hasAncestor(el, lambda x: x.tag == "pre"):
                el.addClass("css")

    nestedLinkWarnings: list[tuple[t.ElementT, t.ElementT]] = []
    for el in h.findByTag(doc, "a", ordered=False):
        linkType = el.get("data-link-type")
        if linkType in idlTypes:
            el.addClass("idl-code")
        if linkType in cssClassTypes:
            if not h.hasAncestor(el, lambda x: x.tag == "pre"):
                el.addClass("css")
        ancestor = h.closestAncestor(el, lambda x: x.tag == "a")
        if ancestor is not None:
            nestedLinkWarnings.append((el, ancestor))
    if nestedLinkWarnings:
        idx = doc.document.index
        if idx is not None and len(nestedLinkWarnings) > 1:
            orderMap = {el: i for i, el in enumerate(idx.sortInDocumentOrder(el for el, _ in nestedLinkWarnings))}
            nestedLinkWarnings.sort(key=lambda pair: orderMap[pair[0]])
        for el, ancestor in nestedLinkWarnings:
            m.warn(
                f"A link (probably auto-generated) is illegally nested in another link:\n{h.outerHTML(ancestor)}",
                el=el,
            )

    # Remove duplicate linking texts on dfn elements.
    dfnElements = config.dfnElements
    for el in h.findByAttr(doc, "data-lt", ordered=False):
        if el.tag in dfnElements and el.get("data-lt") == h.textContent(el, exact=True):
            h.removeAttr(el, "data-lt")

    # Transform the <css> fake tag into markup.
    for el in h.findByTag(doc, "css", ordered=False):
        el.tag = "span"
        el.addClass("css")

    # Transform <assert> fake tags and <div bs-assert> elements with stable content-hash IDs.
    for el in h.findByTag(doc, "assert", ordered=False):
        el.tag = "span"
        el.set("id", h.safeID(doc, "assert-" + h.hashContents(el)))
    for el in h.findByBs(doc, "bs-assert", ordered=False):
        if el.tag == "div":
            el.set("id", h.safeID(doc, "assert-" + h.hashContents(el)))

    # Add ARIA role of "note" to class="note" elements.
    for el in h.findByClass(doc, doc.md.noteClass, ordered=False):
        if el.tag in ("div", "p"):
            el.set("role", "note")

    # If the <h1> contains only capital letters, add a class=allcaps for styling hook.
    for el in h.findByTag(doc, "h1", ordered=False):
        for letter in h.textContent(el):
            if letter.isalpha() and letter.islower():
                break
        else:
            el.addClass("allcaps")

    # If a markdown-generated <dt> contains only a single paragraph,
    # remove that paragraph so it just contains naked text.
    flattenEls = []
    for el in h.findByAttr(doc, "data-md", ordered=False):
        if el.tag == "dt":
            dtChild = h.hasOnlyChild(el)
            if dtChild is not None and dtChild.tag == "p":
                flattenEls.append((el, dtChild))

    # Remove dfn-only attributes from non-dfn elements.
    for attrName in ("data-dfn-for", "data-dfn-type", "data-export", "data-noexport", "data-lt"):
        for el in h.findByAttr(doc, attrName, ordered=False):
            if el.tag not in dfnElements:
                h.removeAttr(el, attrName)

    # Remove the internal-use-only detail of whether export/noexport is manual or default.
    for el in h.findByAttr(doc, "data-export", ordered=False):
        if el.get("data-export"):
            el.set("data-export", "")
    for el in h.findByAttr(doc, "data-noexport", ordered=False):
        if el.get("data-noexport"):
            el.set("data-noexport", "")

    if doc.md.slimBuildArtifact:
        # Remove *all* data- attributes.
        for el in doc.document.iterElements():
            if el.attrs:
                for attrName in [k for k in el.attrs if k.startswith("data-")]:
                    h.removeAttr(el, attrName)

    for el in strayHeadEls:
        parent = el.parent
        if parent is not None:
            pos = parent.children.index(el)
            if pos + 1 < len(parent.children):
                nxt = parent.children[pos + 1]
                if isinstance(nxt, str) and nxt.isspace():
                    del parent.children[pos + 1]
        head.appendElement(el)
    for el in styleScoped:
        parent = el.parent
        if parent is not None:
            h.prependChild(parent, el)
    for el, dtChild in flattenEls:
        h.moveContents(fromEl=dtChild, toEl=el)


def forceCrossorigin(doc: t.SpecT) -> None:
    if not doc.md.forceCrossorigin:
        return
    for el in h.findByTag(doc, "link", "script", "audio", "video", "img", ordered=False):
        if el.tag == "script" and not el.hasAttr("src"):
            continue
        if el.get("crossorigin") is not None or h.treeAttr(el, "bs-nocrossorigin") is not None:
            continue
        el.set("crossorigin", "")


def addImageSize(doc: t.SpecT) -> None:
    if doc.md.imgAutoSize is False:
        return
    imgElements = h.findByTag(doc, "img")
    for el in imgElements:
        if el.get("width") or el.get("height"):
            continue
        if el.get("bs-no-autosize") is not None:
            continue
        src = el.get("src")
        srcset = el.get("srcset")
        res = 1
        if src is None and srcset is None:
            m.warn(
                "<img> elements must have at least one of src or srcset.",
                el=el,
            )
            continue
        elif src is not None and srcset is not None:
            continue
        elif src is None:
            match = re.match(r"^[ \t\n]*([^ \t\n]+)[ \t\n]+(\d+)x[ \t\n]*$", srcset or "")
            if match is None:
                m.die(
                    f"Couldn't parse 'srcset' attribute: \"{srcset}\"\n"
                    + "Bikeshed only supports a single image followed by an integer resolution. If not targeting Bikeshed specifically, HTML requires a 'src' attribute (and probably a 'width' and 'height' attribute too). This warning can also be suppressed by adding a 'no-autosize' attribute.",
                    el=el,
                )
                continue
            else:
                src = match.group(1)
                el.set("src", src)
                res = int(match.group(2) or "1")
        assert src is not None
        if not doc.inputSource.cheaplyExists(""):
            # If the input source can't tell whether a file cheaply exists,
            # PIL very likely can't use it either.
            m.warn(
                f"At least one <img> doesn't have its size set ({h.outerHTML(el)}), but given the type of input document, Bikeshed can't figure out what the size should be.\nEither set 'width'/'height' manually, or opt out of auto-detection by setting the 'no-autosize' attribute.",
                el=el,
            )
            return
        if re.match(r"^(https?:/)?/", src):
            m.warn(
                f"Autodetection of image dimensions is only supported for local files, skipping this image: {h.outerHTML(el)}\nConsider setting 'width' and 'height' manually or opting out of autodetection by setting the 'no-autosize' attribute.",
                el=el,
            )
            continue
        localImg = doc.inputSource.relative(src)
        if localImg is None:
            continue
        imgPath = localImg.sourceName
        try:
            im = Image.open(imgPath)
            width, height = im.size
        except FileNotFoundError:
            m.warn(
                f"Image doesn't exist, so I couldn't determine its width and height: '{src}'",
                el=el,
            )
            continue
        except Exception as e:
            m.warn(
                f"Couldn't determine width and height of this image: '{src}'\n{e}",
                el=el,
            )
            continue
        if width % res == 0:
            el.set("width", str(int(width / res)))
        else:
            m.warn(
                f"The width ({width}px) of this image is not a multiple of the declared resolution ({res}): {src}\nConsider fixing the image so its width is a multiple of the resolution, or setting its 'width' and 'height' attribute manually.",
                el=el,
            )
        if height % res == 0:
            el.set("height", str(int(height / res)))
        else:
            m.warn(
                f"The height ({height}px) of this image is not a multiple of the declared resolution ({res}): {src}\nConsider fixing the image so its height is a multiple of the resolution, or setting its 'width' and 'height' attribute manually.",
                el=el,
            )
