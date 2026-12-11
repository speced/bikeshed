from __future__ import annotations

import dataclasses
import json
import re
from abc import ABCMeta, abstractmethod
from pathlib import Path

from .. import config, h, t
from .. import messages as m


@dataclasses.dataclass(slots=True)
class DfnPanelRef:
    id: str


@dataclasses.dataclass(slots=True)
class DfnPanelSection:
    title: str
    refs: list[DfnPanelRef]


@dataclasses.dataclass(slots=True)
class DfnPanel:
    dfnID: str
    url: str
    dfnText: str
    refSections: list[DfnPanelSection]
    external: bool

    def toJson(self) -> dict[str, t.Any]:
        return {
            "dfnID": self.dfnID,
            "url": self.url,
            "dfnText": self.dfnText,
            "refSections": [{"refs": [{"id": r.id} for r in s.refs], "title": s.title} for s in self.refSections],
            "external": self.external,
        }


@dataclasses.dataclass(slots=True)
class HighlightGrammarsData:
    grammars: dict[str, dict[str, t.Any]] = dataclasses.field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.grammars)


@dataclasses.dataclass(slots=True)
class RefsData:
    refs: dict[str, t.RefT] = dataclasses.field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.refs)


@dataclasses.dataclass(slots=True)
class LinkTitleData:
    titles: dict[str, str] = dataclasses.field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.titles)


@dataclasses.dataclass(slots=True)
class WptData:
    paths: list[str] = dataclasses.field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.paths)


@dataclasses.dataclass(slots=True)
class DfnPanelData:
    panels: dict[str, DfnPanel] = dataclasses.field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.panels)


type ScriptData = HighlightGrammarsData | RefsData | LinkTitleData | WptData | DfnPanelData


@dataclasses.dataclass
class JCManager:
    styles: dict[str, Style] = dataclasses.field(default_factory=dict)
    scripts: dict[str, Script] = dataclasses.field(default_factory=dict)

    def getStyles(self, allowList: t.BoolSet) -> list[Style]:
        styles: dict[str, Style] = {}
        for style in self.styles.values():
            if not style.insertable(allowList):
                continue
            styles[style.name] = style
        for script in self.scripts.values():
            if not script.insertable(allowList):
                continue
            for style in script.styles:
                if style.insertable(allowList):
                    styles[style.name] = style
        return sorted(styles.values(), key=lambda x: x.name)

    def getScripts(self, allowList: t.BoolSet) -> list[Library | Script]:
        libs: dict[str, Library] = {}
        scripts: dict[str, Script] = {}
        for style in self.styles.values():
            if not style.insertable(allowList):
                continue
            for script in style.scripts:
                if script.insertable(allowList):
                    scripts[script.name] = script
        for script in self.scripts.values():
            if not script.insertable(allowList):
                continue
            if script.libraries:
                for lib in script.libraries.values():
                    if lib.insertable(allowList):
                        libs[lib.name] = lib
            scripts[script.name] = script
        return sorted(libs.values(), key=lambda x: x.name) + sorted(scripts.values(), key=lambda x: x.name)

    def _addCSS(self, name: str, moduleName: str = "stylescript") -> Style:
        if name not in self.styles:
            self.styles[name] = Style(name, Path(config.scriptPath(f"{moduleName}/{name}.css")))
        return self.styles[name]

    def _addJS(self, name: str, moduleName: str = "stylescript") -> Script:
        if name not in self.scripts:
            self.scripts[name] = Script(name, Path(config.scriptPath(f"{moduleName}/{name}.js")))
        return self.scripts[name]

    def addColors(self) -> None:
        self._addCSS("colors")

    def addMdLists(self) -> None:
        self._addCSS("md-lists")

    def addAutolinks(self) -> None:
        self._addCSS("autolinks")

    def addSelflinks(self) -> None:
        self._addCSS("selflinks")

    def addCounters(self) -> None:
        self._addCSS("counters")

    def addIssues(self) -> None:
        self._addCSS("issues")

    def addMdn(self) -> None:
        style = self._addCSS("mdn-anno", "mdn")
        if not style.scripts:
            style.scripts = [
                Script("mdn-anno", Path(config.scriptPath("mdn/mdn-anno.js"))),
                Script("position-annos", Path(config.scriptPath("stylescript/position-annos.js"))),
            ]

    def addCiu(self) -> None:
        style = self._addCSS("caniuse-panel", "caniuse")
        if not style.scripts:
            style.scripts = [Script("position-annos", Path(config.scriptPath("stylescript/position-annos.js")))]

    def addDomintro(self) -> None:
        self._addCSS("domintro")

    def addDomTree(self) -> None:
        self._addCSS("dom-tree")

    def addSyntaxHighlighting(
        self,
        theme: str = "monokai",
        grammars: dict[str, dict[str, t.Any]] | None = None,
    ) -> Script:
        script = self._addJS("microlighter", "highlight")
        if not script.styles and theme != "none":
            script.styles = [Style(f"syntax-theme-{theme}", Path(config.scriptPath(f"highlight/themes/{theme}.css")))]
        if script.data is None:
            script.data = HighlightGrammarsData()
        assert isinstance(script.data, HighlightGrammarsData)
        if grammars:
            script.data.grammars.update(grammars)
        return script

    def addLineNumbers(self) -> None:
        self._addCSS("line-numbers", "highlight")

    def addLineHighlighting(self) -> None:
        self._addCSS("line-highlighting", "highlight")

    def addExpires(self) -> None:
        self._addJS("expires")

    def addHidedel(self) -> None:
        self._addCSS("hidedel")

    def addVarClickHighlighting(self) -> None:
        script = self._addJS("var-click-highlighting")
        if not script.styles:
            script.styles = [
                Style(
                    "var-click-highlighting",
                    Path(config.scriptPath("stylescript/var-click-highlighting.css")),
                ),
            ]

    def addRefHints(self) -> dict[str, t.RefT]:
        script = self._addJS("ref-hints", "refs")
        if not script.styles:
            script.styles = [Style("ref-hints", Path(config.scriptPath("refs/ref-hints.css")))]
        if "dom-helper" not in script.libraries:
            script.libraries["dom-helper"] = Library("dom-helper", Path(config.scriptPath("stylescript/dom-helper.js")))
        if script.data is None:
            script.data = RefsData()
        assert isinstance(script.data, RefsData)
        return script.data.refs

    def addLinkTitles(self) -> dict[str, str]:
        script = self._addJS("link-titles")
        if script.data is None:
            script.data = LinkTitleData()
        assert isinstance(script.data, LinkTitleData)
        return script.data.titles

    def addCDDLHighlighting(self) -> None:
        self._addCSS("cddl-highlighting")

    def addIDLHighlighting(self) -> None:
        self._addCSS("idl-highlighting")

    def addRailroad(self) -> None:
        self._addCSS("railroad")

    def addWptCSS(self) -> None:
        self._addCSS("wpt", "wpt")

    def addWpt(self, paths: list[str] | None) -> None:
        script = self._addJS("wpt", "wpt")
        if not script.styles:
            script.styles = [Style("wpt", Path(config.scriptPath("wpt/wpt.css")))]
        if "dom-helper" not in script.libraries:
            script.libraries["dom-helper"] = Library("dom-helper", Path(config.scriptPath("stylescript/dom-helper.js")))
        if script.data is None:
            script.data = WptData()
        assert isinstance(script.data, WptData)
        if paths:
            script.data.paths = sorted(set(script.data.paths + paths))

    def addDfnPanels(self) -> dict[str, DfnPanel]:
        script = self._addJS("dfn-panel", "dfnpanels")
        if not script.styles:
            script.styles = [Style("dfn-panel", Path(config.scriptPath("dfnpanels/dfn-panel.css")))]
        if "dom-helper" not in script.libraries:
            script.libraries["dom-helper"] = Library("dom-helper", Path(config.scriptPath("stylescript/dom-helper.js")))
        if script.data is None:
            script.data = DfnPanelData()
        assert isinstance(script.data, DfnPanelData)
        return script.data.panels


@dataclasses.dataclass
class JCResource(metaclass=ABCMeta):
    name: str

    @abstractmethod
    def insertable(self, allowList: t.BoolSet) -> bool:
        pass

    @abstractmethod
    def toElement(self) -> t.ElementT:
        pass


@dataclasses.dataclass
class Script(JCResource):
    path: Path
    libraries: dict[str, Library] = dataclasses.field(default_factory=dict)
    styles: list[Style] = dataclasses.field(default_factory=list)
    data: ScriptData | None = None

    def insertable(self, allowList: t.BoolSet) -> bool:
        if f"script-{self.name}" not in allowList:
            return False
        return self.data is None or bool(self.data)

    def toElement(self) -> t.ElementT:
        text = f'/* Boilerplate: script-{self.name} */\n"use strict";\n{{\n'
        if self.data is not None:
            varName, entries = _serializeScriptData(self.data)
            text += f"let {varName} = {{\n"
            for key, jsonVal in entries:
                jsonStr = scriptEscapeRe.sub(
                    r"\\u003c\1",
                    json.dumps(jsonVal, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                )
                text += f'"{key}": {jsonStr},\n'
            text += "};\n\n"
        with self.path.open("r", encoding="utf-8") as fh:
            text += fh.read()
        if not text.endswith("\n"):
            text += "\n"
        text += "}\n"
        return h.E.script(text)


def _serializeScriptData(data: ScriptData) -> tuple[str, list[tuple[str, t.Any]]]:
    match data:
        case HighlightGrammarsData(grammars=grammars):
            return ("highlightGrammars", [(k, grammars[k]) for k in sorted(grammars)])
        case RefsData(refs=refs):
            return ("refsData", [(k, refs[k].__json__()) for k in sorted(refs)])
        case LinkTitleData(titles=titles):
            return ("linkTitleData", [(k, titles[k]) for k in sorted(titles)])
        case WptData(paths=paths):
            return ("wptData", [("paths", paths)])
        case DfnPanelData(panels=panels):
            return ("dfnPanelData", [(k, panels[k].toJson()) for k in sorted(panels)])


@dataclasses.dataclass
class Library(JCResource):
    path: Path

    def insertable(self, allowList: t.BoolSet) -> bool:
        return True

    def toElement(self) -> t.ElementT:
        with self.path.open("r", encoding="utf-8") as fh:
            text = fh.read()
        return h.E.script(f'/* Boilerplate: script-{self.name} */\n"use strict";\n{text}')


@dataclasses.dataclass
class Style(JCResource):
    textPath: Path
    scripts: list[Script] = dataclasses.field(default_factory=list)

    def insertable(self, allowList: t.BoolSet) -> bool:
        return f"style-{self.name}" in allowList

    def toElement(self, darkMode: bool = True) -> t.ElementT:
        with self.textPath.open("r", encoding="utf-8") as fh:
            sheet = fh.read()
        if not darkMode:
            sheet = removeInlineDarkStyles(self.name, sheet)
        if not sheet.endswith("\n"):
            sheet += "\n"
        return h.E.style(f"/* Boilerplate: style-{self.name} */\n{sheet}")


scriptEscapeRe = re.compile(r"<(!--|/?script)", re.IGNORECASE)

darkModeRe = re.compile(
    r"""
    ^@media\s+\(prefers-color-scheme:\s*dark\s*\)\s*{$ # start of block
    .*? # inside the block
    ^}(\n?)
    """,
    re.MULTILINE | re.DOTALL | re.X,
)
darkModeMaybe = re.compile(r"prefers-color-scheme\s*:\s*dark")


def removeInlineDarkStyles(name: str, text: str) -> str:
    # Looks for an @media declaring dark-mode styles,
    # and removes it from the text.
    # Simplistic: requires the @media and the closing }
    # to be against the left margin, and the block's contents
    # to all be indented.

    maybeMatch = re.search(darkModeMaybe, text)
    if not maybeMatch:
        return text
    match = re.search(darkModeRe, text)
    if not match:
        m.warn(
            f"The {name} stylesheet appears to contain darkmode styles, but they aren't being correctly detected. Please report this to the Bikeshed maintainer.",
        )
        return text
    text = re.sub(darkModeRe, "", text)
    # In case there are multiple blocks
    text = removeInlineDarkStyles(name, text)
    return text
