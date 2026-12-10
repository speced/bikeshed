from __future__ import annotations

import json
from pathlib import Path

from .. import config, t
from .. import messages as m

LANGUAGE_ALIASES: dict[str, str] = {
    "1c": "bsl",
    "1c-query": "sdbl",
    "actionscript": "actionscript-3",
    "adoc": "asciidoc",
    "ahk1": "ahk",
    "as3": "actionscript-3",
    "asm": "assembly",
    "batch": "bat",
    "be": "berry",
    "bison": "yacc",
    "bs": "bikeshed",
    "c#": "csharp",
    "c++": "cpp",
    "cdc": "cadence",
    "chpl": "chapel",
    "clj": "clojure",
    "closure-templates": "soy",
    "cmd": "bat",
    "coffeescript": "coffee",
    "console": "shellsession",
    "cql": "cypher",
    "diff": "git-diff",
    "docker": "dockerfile",
    "elisp": "emacs-lisp",
    "erl": "erlang",
    "f": "fortran-fixed-form",
    "f#": "fsharp",
    "f03": "fortran-free-form",
    "f08": "fortran-free-form",
    "f18": "fortran-free-form",
    "f77": "fortran-fixed-form",
    "f90": "fortran-free-form",
    "f95": "fortran-free-form",
    "flex": "lex",
    "for": "fortran-fixed-form",
    "fs": "fsharp",
    "fsl": "jssm",
    "ftl": "fluent",
    "gd": "gdscript",
    "gjs": "glimmer-js",
    "golang": "go",
    "gql": "graphql",
    "grm": "gold",
    "gts": "glimmer-ts",
    "hbs": "handlebars",
    "hs": "haskell",
    "idl": "webidl",
    "jade": "pug",
    "jl": "julia",
    "js": "javascript",
    "jsx": "javascript",
    "justfile": "just",
    "lean4": "lean",
    "lisp": "common-lisp",
    "makefile": "make",
    "markup": "html",
    "mbt": "moonbit",
    "mbti": "moonbit",
    "md": "markdown",
    "mediawiki": "wikitext",
    "mmd": "mermaid",
    "nar": "narrat",
    "nf": "nextflow",
    "nu": "nushell",
    "peggy": "pegjs",
    "perl6": "raku",
    "pot": "po",
    "protobuf": "proto",
    "py": "python",
    "ql": "codeql",
    "rb": "ruby",
    "regex": "regexp",
    "ruby-signature": "rbs",
    "sass": "scss",
    "scad": "openscad",
    "sh": "bash",
    "shader": "shaderlab",
    "shell": "bash",
    "shellscript": "bash",
    "spl": "splunk",
    "styl": "stylus",
    "surql": "surrealql",
    "svg": "html",
    "talon": "talonscript",
    "tres": "gdresource",
    "ts": "typescript",
    "tscn": "gdresource",
    "tsp": "typespec",
    "typ": "typst",
    "vim": "viml",
    "vimscript": "viml",
    "vy": "vyper",
    "wiki": "wikitext",
    "wl": "wolfram",
    "yml": "yaml",
    "zsh": "bash",
    "文言": "wenyan",
}

SUPPORTED_THEMES: frozenset[str] = frozenset(
    [
        "cobalt2",
        "dracula",
        "flexoki",
        "github",
        "gruvbox",
        "min",
        "monokai",
        "night-owl",
        "solarized-light",
        "tokyo-night",
        "vesper",
        "vscode-plus",
        "none",
    ],
)


class HighlightGrammarManager:
    def __init__(self, *, useConfig: bool = False) -> None:
        self.useConfig: bool = useConfig
        self.grammars: dict[str, dict[str, t.Any]] = {}
        self.grammarPaths: dict[str, str] = {}
        self.scopes: dict[str, dict[str, t.Any]] = {}
        self._configGrammars: set[str] | None = None
        self._builtins: set[str] | None = None

    @staticmethod
    def normalizeLanguage(lang: str | None) -> str | None:
        if lang is None:
            return None
        lang = lang.strip().lower()
        if lang == "aspnet":
            return "aspx-cs"
        if lang == "idl":
            return "webidl"
        return LANGUAGE_ALIASES.get(lang, lang)

    @property
    def configGrammars(self) -> set[str]:
        if self._configGrammars is None:
            if not self.useConfig:
                self._configGrammars = set()
            else:
                grammars_dir = Path(config.configPath("grammars"))
                self._configGrammars = {p.stem for p in grammars_dir.glob("*.json")} if grammars_dir.is_dir() else set()
        return self._configGrammars

    @property
    def builtins(self) -> set[str]:
        if self._builtins is None:
            grammars_dir = Path(config.scriptPath("spec-data", "grammars"))
            if grammars_dir.is_dir():
                self._builtins = {p.stem for p in grammars_dir.glob("*.json")}
            else:
                self._builtins = set()
        return self._builtins

    def hasGrammar(self, lang: str) -> bool:
        normalized = self.normalizeLanguage(lang)
        if not normalized:
            return False
        if normalized in self.grammars:
            return True
        if normalized in self.grammarPaths:
            return True
        if normalized in self.configGrammars:
            return True
        if normalized in self.builtins:
            return True
        return False

    def addGrammarPath(self, lang: str, filePath: str) -> None:
        normalized = self.normalizeLanguage(lang)
        if not normalized:
            return
        self.grammarPaths[normalized] = filePath

    def addGrammar(self, lang: str, grammar: dict[str, t.Any]) -> None:
        normalized = self.normalizeLanguage(lang)
        if not normalized:
            return
        self.grammars[normalized] = grammar
        scopeName = grammar.get("scopeName")
        if isinstance(scopeName, str):
            self.scopes[scopeName] = grammar

    def addGrammarFromFile(
        self,
        lang: str,
        filePath: str,
        doc: t.SpecT | None = None,
        el: t.ElementT | None = None,
    ) -> None:
        if doc is None:
            m.die(f"Cannot load grammar '{lang}' without a document context.", el=el)
            return
        try:
            source = doc.inputSource.relative(filePath)
            if source is None:
                m.die(
                    f"Tried to load highlight grammar at '{filePath}', but the current input type can't resolve relative paths.",
                    el=el,
                )
                return
            doc.recordDependencies(source)
            input_content = source.read()
            if input_content is None:
                m.die(f"Couldn't read highlight grammar file at '{filePath}'.", el=el)
                return
            grammar = parseGrammarText(input_content.content)
            self.addGrammar(lang, grammar)
        except (OSError, ValueError) as e:
            m.die(f"Error loading highlight grammar from '{filePath}': {e}", el=el)

    def getGrammar(self, langOrScope: str, doc: t.SpecT | None = None) -> dict[str, t.Any] | None:
        normalized = self.normalizeLanguage(langOrScope)
        if normalized and normalized in self.grammars:
            return self.grammars[normalized]
        if normalized and normalized in self.grammarPaths:
            path = self.grammarPaths.pop(normalized)
            self.addGrammarFromFile(normalized, path, doc=doc)
            if normalized in self.grammars:
                return self.grammars[normalized]
        if langOrScope in self.scopes:
            return self.scopes[langOrScope]
        if normalized and normalized in self.configGrammars:
            grammar_path = Path(config.configPath("grammars", f"{normalized}.json"))
            try:
                grammar = parseGrammarText(grammar_path.read_text(encoding="utf-8"))
                self.grammars[normalized] = grammar
                scopeName = grammar.get("scopeName")
                if isinstance(scopeName, str):
                    self.scopes[scopeName] = grammar
                return grammar
            except (OSError, ValueError) as e:
                m.die(f"Error loading config highlight grammar '{normalized}': {e}")
                return None
        if normalized and normalized in self.builtins:
            grammar_path = Path(config.scriptPath("spec-data", "grammars", f"{normalized}.json"))
            try:
                with grammar_path.open("r", encoding="utf-8") as fh:
                    grammar = json.load(fh)
                if isinstance(grammar, dict):
                    self.grammars[normalized] = grammar
                    scopeName = grammar.get("scopeName")
                    if isinstance(scopeName, str):
                        self.scopes[scopeName] = grammar
                    return grammar
            except (OSError, json.JSONDecodeError) as e:
                m.die(f"Error loading built-in grammar '{normalized}': {e}")
                return None
        return None

    def getExternalLanguages(self, grammar: dict[str, t.Any]) -> set[str]:
        languages: set[str] = set()

        def visit(item: t.Any) -> None:
            if isinstance(item, list):
                for x in item:
                    visit(x)
            elif isinstance(item, dict):
                inc = item.get("include")
                if isinstance(inc, str) and not inc.startswith("#") and not inc.startswith("$"):
                    scope = inc.split("#")[0]
                    # Check if scope matches source.<lang> or text.<lang>
                    parts = scope.split(".")
                    if len(parts) >= 2 and parts[0] in ("source", "text"):
                        languages.add(parts[1])
                for v in item.values():
                    visit(v)

        visit(grammar)
        return languages

    def getGrammarsForLanguages(
        self,
        languages: t.Iterable[str],
        doc: t.SpecT | None = None,
    ) -> dict[str, dict[str, t.Any]]:
        result: dict[str, dict[str, t.Any]] = {}
        pending: set[str] = set()
        for lang in languages:
            norm = self.normalizeLanguage(lang)
            if norm:
                pending.add(norm)
        visited: set[str] = set()

        while pending:
            curr = pending.pop()
            if curr in visited:
                continue
            visited.add(curr)
            grammar = self.getGrammar(curr, doc=doc)
            if grammar is None:
                continue
            result[curr] = grammar
            deps = grammar.get("dependencies")
            dep_langs = deps if isinstance(deps, list) else self.getExternalLanguages(grammar)
            for dep in dep_langs:
                if not isinstance(dep, str):
                    continue
                norm_dep = self.normalizeLanguage(dep)
                if norm_dep and norm_dep not in visited:
                    pending.add(norm_dep)

        return result


def parseGrammarText(text: str) -> dict[str, t.Any]:
    try:
        res = json.loads(text)
    except json.JSONDecodeError as e:
        msg = f"Highlight grammar must be valid JSON: {e}"
        raise ValueError(msg) from e
    if not isinstance(res, dict):
        msg = f"Highlight grammar must be a JSON object, got {type(res).__name__}."
        raise ValueError(msg)
    return res
