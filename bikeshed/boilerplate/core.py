"""Core boilerplate loading, fill-container management, header/footer injection, notices, and document chrome."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .. import conditional, config, h, repository, retrieve, t
from .. import messages as m
from ..translate import _t

_BIKESHED_VERSION_CACHE: dict[tuple[str, str | None], str] = {}

# The CG assets style sheets and scripts
CG_ASSETS_BASE = "https://incubation.w3.org/assets/specs-2026/"
CG_ASSETS_STYLES = ("css/base.css", "css/cg-spec.css", "css/dark.css")
CG_ASSETS_SCRIPTS = ("js/cg-fixup.js", "js/dark.js", "js/cg-metadata.js")


def boilerplateFromHtml(doc: t.SpecT, htmlString: str, context: str) -> list[t.NodeT]:
    """Parse a boilerplate HTML snippet, evaluate conditional blocks, and return its child nodes."""
    bp = h.E.div({}, *h.parseBikeshedHTML(doc, htmlString, context=context))
    conditional.processConditionals(doc, bp)
    return bp.childNodes(clear=True)


def hasCustomBoilerplate(doc: t.SpecT, tag: str) -> bool:
    """Return True if an author-supplied `[bs-boilerplate]` overrides an active fill container for `tag`."""
    return bool(doc.fillContainers[tag]) and (
        tag in getattr(doc, "customBoilerplate", ()) or h.hasByBsValue(doc, "bs-boilerplate", tag)
    )


def loadBoilerplate(doc: t.SpecT, filename: str, bpname: str | None = None) -> None:
    """Fetch, parse, and inject boilerplate `filename` into containers matching `bpname`."""
    if bpname is None:
        bpname = filename
    if hasCustomBoilerplate(doc, bpname):
        return
    html = retrieve.retrieveBoilerplateFile(doc, filename)
    el = boilerplateFromHtml(doc, html, context=f"{filename} boilerplate")
    fillWith(bpname, el, doc=doc)


def addBikeshedVersion(doc: t.SpecT) -> None:
    """Append a `<meta name="generator">` tag containing the current Bikeshed version."""
    if "generator" not in doc.md.boilerplate:
        return
    bikeshedVersion: str | None = None
    scriptDir = config.scriptPath()
    gitDirs = repository.findGitDirs(scriptDir)
    if gitDirs is not None:
        remotes = repository.getGitRemoteUrls(scriptDir, dirs=gitDirs)
        if remotes and any("bikeshed" in url for urls in remotes.values() for url in urls):
            # In Bikeshed's repo (-e install); cache by (gitDir, HEAD) to avoid repeated git calls.
            headRev = repository.getGitHeadRevision(scriptDir, dirs=gitDirs)
            cacheKey = (gitDirs.gitDir, headRev)
            bikeshedVersion = _BIKESHED_VERSION_CACHE.get(cacheKey)
            if bikeshedVersion is None:
                import subprocess  # noqa: PLC0415

                try:
                    bikeshedVersion = (
                        subprocess.check_output(
                            ["git", "log", "-1", "--format=Bikeshed version %h, updated %cd"],
                            cwd=scriptDir,
                            stderr=subprocess.DEVNULL,
                        )
                        .decode(encoding="utf-8")
                        .strip()
                    )
                    if bikeshedVersion:
                        _BIKESHED_VERSION_CACHE[cacheKey] = bikeshedVersion
                except (subprocess.CalledProcessError, OSError):
                    bikeshedVersion = None
    if not bikeshedVersion:
        # Not in Bikeshed's repo, so instead grab from the datafile.
        bikeshedVersion = doc.dataFile.fetch("bikeshed-version.txt", fileType="readonly", str=True).strip()
    doc.head.appendChild(h.E.meta({"name": "generator", "content": bikeshedVersion}))


def addCanonicalURL(doc: t.SpecT) -> None:
    """Append a `<link rel="canonical">` tag for the configured canonical URL."""
    if doc.md.canonicalURL:
        doc.head.appendChild(h.E.link({"rel": "canonical", "href": doc.md.canonicalURL}))


def addFavicon(doc: t.SpecT) -> None:
    """Append a `<link rel="icon">` tag for the configured favicon URL."""
    if doc.md.favicon:
        doc.head.appendChild(h.E.link({"rel": "icon", "href": doc.md.favicon}))


def addSpecVersion(doc: t.SpecT) -> None:
    """Append a `<meta name="revision">` tag with the detected VCS revision of the spec."""
    if "document-revision" not in doc.md.boilerplate:
        return

    if not doc.inputSource.hasDirectory():
        return

    revision = repository.getVcsRevision(doc.inputSource.directory())
    if revision:
        doc.head.appendChild(h.E.meta({"name": "revision", "content": revision}))


def addHeaderFooter(doc: t.SpecT) -> None:
    """Wrap `doc.nodes` with parsed `header` and `footer` boilerplate nodes."""
    header = retrieve.retrieveBoilerplateFile(doc, "header") if "header" in doc.md.boilerplate else ""
    footer = retrieve.retrieveBoilerplateFile(doc, "footer") if "footer" in doc.md.boilerplate else ""

    headerNodes = list(h.nodesFromHtml(header, h.ParseConfig.fromSpec(doc, context="header.include"), context=None))
    footerNodes = list(h.nodesFromHtml(footer, h.ParseConfig.fromSpec(doc, context="footer.include"), context=None))
    doc.nodes = [
        *headerNodes,
        h.RawText(text="\n"),
        *doc.nodes,
        h.RawText(text="\n"),
        *footerNodes,
    ]


def fillWith(tag: str, newElements: t.Sequence[t.NodeT], doc: t.SpecT) -> None:
    """Replace the contents of every fill container registered for `tag` with `newElements`."""
    if hasCustomBoilerplate(doc, tag):
        return
    for el in doc.fillContainers[tag]:
        el.replaceContents(newElements)


def getFillContainer(tag: str, doc: t.SpecT, default: bool = False) -> t.ElementT | None:
    """
    Gets the element that should be filled with the stuff corresponding to tag.
    If it returns None, don't generate the section.

    If default=True,
    indicates that this is a "default on" section,
    and will be appended to <body> unless explicitly suppressed.
    Otherwise,
    it'll only be appended if explicitly requested with a data-fill-with or data-replace-with attribute.
    """

    # If you've explicitly suppressed that section, don't do anything
    if tag not in doc.md.boilerplate:
        return None

    # If the author supplied custom boilerplate for this fill container, skip default generation.
    if hasCustomBoilerplate(doc, tag):
        return None

    # If a fill-with is found, fill that
    if doc.fillContainers[tag]:
        return doc.fillContainers[tag][0]

    # Otherwise, append to the end of the document,
    # unless you're in the byos group
    if doc.doctype.group and doc.doctype.group.name == "BYOS":
        return None
    if default:
        return doc.body
    return None


def addLogo(doc: t.SpecT) -> None:
    """Load the `logo` boilerplate section."""
    loadBoilerplate(doc, "logo")


def addCopyright(doc: t.SpecT) -> None:
    """Load the `copyright` boilerplate section."""
    loadBoilerplate(doc, "copyright")


def addAbstract(doc: t.SpecT) -> None:
    """Load the `abstract` boilerplate section, or remove its container if suppressed."""
    if not doc.md.noAbstract:
        loadBoilerplate(doc, "abstract")
    else:
        container = getFillContainer("abstract", doc, default=False)
        if container is not None:
            container.remove()


def addStatusSection(doc: t.SpecT) -> None:
    """Load the `status` boilerplate section."""
    loadBoilerplate(doc, "status")


def isCGRedesign(doc: t.SpecT) -> bool:
    """Return True if `doc` uses the Community Group redesign statuses (`CG-LIVING` / `CG-SNAPSHOT`)."""
    return doc.doctype.status is not None and doc.doctype.status.name in ("CG-LIVING", "CG-SNAPSHOT")


def addCGAssets(doc: t.SpecT) -> None:
    """Append Community Group redesign stylesheets and deferred scripts to `<head>`."""
    if not isCGRedesign(doc):
        return
    for path in CG_ASSETS_STYLES:
        attrs = {"rel": "stylesheet", "href": CG_ASSETS_BASE + path}
        if path.endswith("dark.css"):
            attrs["class"] = "dark-mode"
            attrs["media"] = "(prefers-color-scheme: dark)"
        doc.head.appendChild(h.E.link(attrs))
    for path in CG_ASSETS_SCRIPTS:
        doc.head.appendChild(h.E.script({"src": CG_ASSETS_BASE + path, "defer": ""}))


def addCGStatusBlocks(doc: t.SpecT) -> None:
    """Load CG maturity status blocks for `CG-LIVING` documents."""
    if doc.doctype.status is None or doc.doctype.status.name != "CG-LIVING":
        # A snapshot's notice is fixed, and lives in its header box.
        return
    maturity = doc.md.cgMaturity or "draft"
    loadBoilerplate(doc, f"cg-status-blocks-{maturity}", "cg-status-blocks")


def addCGFoot(doc: t.SpecT) -> None:
    """Load the Community Group footer ('Get involved' and 'Usage guidance')."""
    if not isCGRedesign(doc):
        return
    assert doc.doctype.status is not None
    variant = "snapshot" if doc.doctype.status.name == "CG-SNAPSHOT" else (doc.md.cgMaturity or "draft")
    loadBoilerplate(doc, f"cg-foot-{variant}", "cg-foot")


def addCGHeader(doc: t.SpecT) -> None:
    """Load the header box of a Community Group specification."""
    if not isCGRedesign(doc):
        return
    assert doc.doctype.status is not None
    loadBoilerplate(doc, f"cg-header-{doc.doctype.status.name}", "cg-header")


def addExpiryNotice(doc: t.SpecT) -> None:
    """Inject an expired or upcoming-expiry warning banner when `Expires` metadata is set."""
    if doc.md.expires is None:
        return
    if doc.md.date >= doc.md.expires or datetime.utcnow().date() >= doc.md.expires:
        boilerplate = "warning-expired"
    else:
        boilerplate = "warning-expires"
        doc.extraJC.addExpires()
    loadBoilerplate(doc, boilerplate, "warning")
    doc.body.addClass(boilerplate)


def addObsoletionNotice(doc: t.SpecT) -> None:
    """Load the configured obsoletion/warning boilerplate banner, if any."""
    if doc.md.warning:
        loadBoilerplate(doc, doc.md.warning[0], "warning")


def addAtRisk(doc: t.SpecT) -> None:
    """Fill the `at-risk` boilerplate container with the spec's listed at-risk features."""
    if len(doc.md.atRisk) == 0:
        return
    html = [
        h.E.p({}, _t("The following features are at-risk, and may be dropped during the CR period:\n")),
    ]
    ul = h.E.ul()
    html.append(ul)
    for feature in doc.md.atRisk:
        li = h.E.li({}, *h.parseBikeshedHTML(doc, feature, context="At Risk metadata"))
        ul.appendChild(li)
    html.append(
        h.E.p(
            {},
            _t(
                "“At-risk” is a W3C Process term-of-art, and does not necessarily imply that the feature is in danger of being dropped or delayed. "
                + "It means that the WG believes the feature may have difficulty being interoperably implemented in a timely manner, "
                + "and marking it as such allows the WG to drop the feature if necessary when transitioning to the Proposed Rec stage, "
                + "without having to publish a new Candidate Rec without the feature first.",
            ),
        ),
    )
    fillWith("at-risk", html, doc=doc)


def addStyles(doc: t.SpecT) -> None:
    """Populate the `stylesheet` boilerplate container with the spec's boilerplate stylesheet."""
    el = getFillContainer("stylesheet", doc)
    if el is not None:
        el.clearContents()
        el.appendText(retrieve.retrieveBoilerplateFile(doc, "stylesheet"))


def addCustomBoilerplate(doc: t.SpecT) -> None:
    """Move author-supplied `[bs-boilerplate]` elements into their corresponding fill containers."""
    customBoilerplate = getattr(doc, "customBoilerplate", None)
    for el in h.findByBs(doc, "bs-boilerplate"):
        tag = el.get("bs-boilerplate", "")
        if doc.fillContainers[tag]:
            doc.fillContainers[tag][0].replaceContents(el)
            if customBoilerplate is not None:
                customBoilerplate.add(tag)
            el.remove()


def removeUnwantedBoilerplate(doc: t.SpecT) -> None:
    """Remove fill containers whose boilerplate section was explicitly suppressed."""
    for tag, els in doc.fillContainers.items():
        if tag not in doc.md.boilerplate:
            for el in els:
                el.remove()


def w3cStylesheetInUse(doc: t.SpecT) -> bool:
    """Return True if the document is using W3C TR styling."""
    return doc.md.prepTR or (doc.doctype.group is not None and doc.doctype.group.name == "W3C")


def addBikeshedBoilerplate(doc: t.SpecT) -> None:
    """Inject required Bikeshed inline `<style>` and `<script>` blocks into their fill containers."""
    for style in doc.extraJC.getStyles(doc.md.boilerplate):
        container = getFillContainer("style-" + style.name, doc)
        if container is None:
            container = getFillContainer("bs-styles", doc, default=True)
        if container is not None:
            container.appendChild(style.toElement(darkMode=doc.md.darkMode))
    for script in doc.extraJC.getScripts(doc.md.boilerplate):
        container = getFillContainer("script-" + script.name, doc)
        if container is None:
            container = getFillContainer("bs-scripts", doc, default=True)
        if container is not None:
            container.appendChild(script.toElement())


def addDarkmodeIndicators(doc: t.SpecT) -> None:
    """Add `<meta name="color-scheme">` and W3C darkmode stylesheet link when dark mode is enabled."""
    # Unless otherwise indicated, Bikeshed docs are assumed
    # to be darkmode-aware.
    if not doc.md.darkMode:
        return

    # If a boilerplate already contains a color-scheme,
    # assume they know what they're doing.
    # Otherwise, add the color-scheme meta to indicate darkmode-ness.
    existingColorScheme = next((el for el in h.findByTag(doc, "meta") if el.get("name") == "color-scheme"), None)
    if existingColorScheme is not None:
        return
    doc.head.appendChild(h.E.meta({"name": "color-scheme", "content": "dark light"}))

    # Specs using the Bikeshed stylesheet will get darkmode colors
    # automatically, but W3C specs don't. Instead, auto-add their
    # darkmode styles.
    w3cStylesheet = next(
        (el for el in h.findByTag(doc, "link") if el.get("href", "").startswith("https://www.w3.org/StyleSheets/TR")),
        None,
    )
    if w3cStylesheet is not None:
        doc.head.appendChild(
            h.E.link(
                {
                    "rel": "stylesheet",
                    "href": "https://www.w3.org/StyleSheets/TR/2021/dark.css",
                    "type": "text/css",
                    "media": "(prefers-color-scheme: dark)",
                },
            ),
        )


def correctFrontMatter(doc: t.SpecT) -> None:
    """Replace the boilerplate `<h1>` when the author supplied a normative `<h1>` manually."""
    h1s = [h1 for h1 in h.findByTag(doc, "h1") if h.isNormative(doc, h1)]
    if len(h1s) == 2:
        h1s[0].replaceWith(h1s[1])


def locateFillContainers(doc: t.SpecT) -> t.FillContainersT:
    """Discover and index all `data-fill-with` and `data-replace-with` containers in document order."""
    fillContainers = defaultdict(list)
    replaceEls = h.findByAttr(doc, "data-replace-with", ordered=False)
    if not replaceEls:
        for el in h.findByAttr(doc, "data-fill-with"):
            fillContainers[t.cast(str, el.get("data-fill-with"))].append(el)
        return fillContainers
    combined: dict[t.ElementT, str] = {}
    for el in h.findByAttr(doc, "data-fill-with", ordered=False):
        combined[el] = t.cast(str, el.get("data-fill-with"))
    for el in replaceEls:
        if el in combined:
            m.warn(
                "Element has both data-fill-with and data-replace-with attributes; ignoring data-replace-with.",
                el=el,
            )
            el.removeAttr("data-replace-with")
            continue
        combined[el] = t.cast(str, el.get("data-replace-with"))
    for el in h.sortInDocumentOrder(combined):
        fillContainers[combined[el]].append(el)
    return fillContainers


def unwrapReplaceContainers(doc: t.SpecT) -> None:
    """Unwrap all `data-replace-with` wrapper elements after boilerplate sections are populated."""
    for el in h.findByAttr(doc, "data-replace-with", ordered=False):
        if el.parent is not None and el is not doc.head and el is not doc.body:
            el.replaceWithContents()
