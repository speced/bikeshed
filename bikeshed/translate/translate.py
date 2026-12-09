from __future__ import annotations

import contextlib
import gettext
import os
from contextvars import ContextVar

from .. import t

DOMAIN: t.Final[str] = "bikeshed"
TRANSLATE_DIR: t.Final[str] = os.path.dirname(os.path.realpath(__file__))
POT_PATH: t.Final[str] = os.path.join(TRANSLATE_DIR, "messages.pot")
LOCALES_DIR: t.Final[str] = os.path.join(TRANSLATE_DIR, "locales")

_NULL_TRANSLATIONS: t.Final[gettext.NullTranslations] = gettext.NullTranslations()
_currentTranslation: ContextVar[gettext.NullTranslations] = ContextVar(
    "bikeshed_translation",
    default=_NULL_TRANSLATIONS,
)
_CATALOG_CACHE: dict[str, gettext.NullTranslations] = {}


def normalizeLanguageTag(lang: str) -> str:
    """Normalize a BCP 47 language tag (e.g. `zh-Hans`) to gettext's underscore form (`zh_Hans`)."""
    return "_".join(part for part in lang.strip().replace("-", "_").split("_") if part)


def languageCandidates(lang: str) -> list[str]:
    """Expand a BCP 47 tag into progressively less specific gettext locale directory names."""
    normalized = normalizeLanguageTag(lang)
    if not normalized:
        return []
    parts = normalized.split("_")
    candidates: list[str] = []
    for end in range(len(parts), 0, -1):
        tag = "_".join(parts[:end])
        if tag not in candidates:
            candidates.append(tag)
    return candidates


def loadTranslation(lang: str | None, *, localesDir: str | None = None) -> gettext.NullTranslations:
    """Load the compiled gettext `.mo` catalog for `lang`, falling back to untranslated strings."""
    if not lang:
        return _NULL_TRANSLATIONS
    candidates = languageCandidates(lang)
    if not candidates or candidates == ["en"]:
        return _NULL_TRANSLATIONS
    if localesDir is None:
        cacheKey = candidates[0]
        cached = _CATALOG_CACHE.get(cacheKey)
        if cached is not None:
            return cached
        translation = gettext.translation(DOMAIN, localedir=LOCALES_DIR, languages=candidates, fallback=True)
        _CATALOG_CACHE[cacheKey] = translation
        return translation
    return gettext.translation(DOMAIN, localedir=localesDir, languages=candidates, fallback=True)


@contextlib.contextmanager
def usingLanguage(lang: str | None, *, localesDir: str | None = None) -> t.Iterator[gettext.NullTranslations]:
    """Activate the gettext translation catalog for `lang` within the scope of this context manager."""
    translation = loadTranslation(lang, localesDir=localesDir)
    token = _currentTranslation.set(translation)
    try:
        yield translation
    finally:
        _currentTranslation.reset(token)


def _t(message: str) -> str:
    """Translate a document output string using the active spec translation catalog."""
    return _currentTranslation.get().gettext(message)


def _tMark(message: str) -> str:
    """Mark a string literal for `xgettext` extraction without translating it at definition time."""
    return message
