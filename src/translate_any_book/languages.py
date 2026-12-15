"""Shared language aliases and default for configuration and setup."""
from __future__ import annotations

import re

DEFAULT_TARGET = "id"

# Common languages. A name is stored as its code; unknown names and codes are stored exactly as typed.
LANGUAGES = {
    "id": ("indonesian", "bahasa indonesia", "bahasa"), "ms": ("malay", "bahasa melayu"),
    "jv": ("javanese", "bahasa jawa"), "su": ("sundanese", "bahasa sunda"),
    "en": ("english", "inggris"), "es": ("spanish", "espanol", "español"), "fr": ("french", "francais", "français"),
    "de": ("german", "deutsch"), "pt": ("portuguese", "portugues", "português"), "it": ("italian", "italiano"),
    "nl": ("dutch", "nederlands"), "ja": ("japanese", "日本語"), "ko": ("korean", "한국어"),
    "zh": ("chinese", "mandarin", "中文"), "ar": ("arabic", "العربية"), "hi": ("hindi", "हिन्दी"),
    "bn": ("bengali", "bangla"), "ru": ("russian", "русский"), "tr": ("turkish", "türkçe", "turkce"),
    "vi": ("vietnamese", "tieng viet", "tiếng việt"), "th": ("thai", "ไทย"), "tl": ("filipino", "tagalog"),
    "fil": ("filipino",), "sw": ("swahili",), "ta": ("tamil", "தமிழ்"), "te": ("telugu",), "mr": ("marathi",),
    "ur": ("urdu", "اردو"), "fa": ("persian", "farsi"), "pl": ("polish", "polski"), "uk": ("ukrainian",),
    "cs": ("czech",), "sk": ("slovak",), "hu": ("hungarian", "magyar"), "ro": ("romanian",), "el": ("greek",),
    "he": ("hebrew",), "sv": ("swedish", "svenska"), "da": ("danish", "dansk"), "fi": ("finnish", "suomi"),
    "no": ("norwegian", "norsk"), "ca": ("catalan",), "hr": ("croatian",), "sr": ("serbian",), "bg": ("bulgarian",),
    "my": ("burmese", "myanmar"), "km": ("khmer",), "lo": ("lao",), "ne": ("nepali",), "si": ("sinhala",),
    "am": ("amharic",), "yo": ("yoruba",), "ha": ("hausa",), "ig": ("igbo",), "zu": ("zulu",), "pa": ("punjabi",),
    "gu": ("gujarati",), "kn": ("kannada",), "ml": ("malayalam",),
}
_LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
_LANGUAGE_NAME = re.compile(r"[^\W\d_][^\W\d_ ,'()/-]*")


def normalize_language(text) -> str | None:
    """'indonesian' or 'id' -> 'id'. Unknown names and codes are kept as typed. None if it cannot be a language."""
    t = " ".join(str(text or "").split()).strip(".,;:")
    if not t or len(t) > 40:
        return None
    low = t.casefold()
    for code, names in LANGUAGES.items():
        if low == code or low in names:
            return code
    if _LANGUAGE_CODE.fullmatch(t):
        return t.lower() if t.isalpha() else t
    if _LANGUAGE_NAME.fullmatch(t):
        return t
    return None


def language_display(code: str | None) -> str:
    names = LANGUAGES.get(code or "")
    return f"{code} ({names[0].capitalize()})" if names else (code or "unknown")
