"""Writing systems: where words end when no spaces are written, and how a word sounds in Latin letters."""
import ctypes
import re
from functools import lru_cache

import budoux
import cutlet

# Written without spaces between words: the script that gives each language away.
# Kana comes first, because Japanese also uses Chinese characters.
SPACELESS = {
    "ja": "\u3040-\u30ff",
    "zh": "\u3005\u3400-\u9fff\uf900-\ufaff",
    "th": "\u0e00-\u0e7f",
    "lo": "\u0e80-\u0eff",
    "bo": "\u0f00-\u0fff",
    "my": "\u1000-\u109f",
    "km": "\u1780-\u17ff",
}
OPENING = re.compile(r"[\s\"'“‘(\[{「『（《〈【¿¡]+")

_icu = ctypes.WinDLL("icu.dll")  # part of Windows
_icu.ubrk_open.restype = _icu.utrans_openU.restype = ctypes.c_void_p


def _check(error):
    if error.value > 0:
        raise OSError(f"Windows could not read this writing system (ICU error {error.value}).")


def spaceless(text):
    """The language of a text that is written without spaces between words, else None."""
    return next((k for k, letters in SPACELESS.items() if re.search(f"[{letters}]", text)), None)


def _icu_words(text, language):
    error = ctypes.c_int(0)
    buffer = ctypes.create_unicode_buffer(text)
    breaker = ctypes.c_void_p(_icu.ubrk_open(1, language.encode(), buffer, -1, ctypes.byref(error)))
    _check(error)
    units = text.encode("utf-16-le")  # ICU counts these
    words, start = [], 0
    while (end := _icu.ubrk_next(breaker)) >= 0:
        words.append(units[2 * start : 2 * end].decode("utf-16-le"))
        start = end
    _icu.ubrk_close(breaker)
    return words


def split_words(text, language):
    """[(word, gap)] of a text without spaces between words. Japanese has no clear words, so there
    they are the short phrases a reader pauses between. gap: a space is written after it."""
    found = []
    for chunk in text.split():
        if not spaceless(chunk):
            words = [chunk]
        elif language == "ja":
            words = budoux.load_default_japanese_parser().parse(chunk)
        else:
            words, before = [], ""
            for piece in _icu_words(chunk, language):
                if OPENING.fullmatch(piece):
                    before += piece
                elif words and not before and not re.search(r"\w", piece):
                    words[-1] += piece  # punctuation stays with its word
                else:
                    words.append(before + piece)
                    before = ""
            if before:
                words = words[:-1] + [words[-1] + before] if words else [before]
        found += [[w, False] for w in words]
        found[-1][1] = True
    for this, following in zip(found, found[1:]):
        # Chinese and Japanese put no space next to their own characters.
        if re.search("[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]", this[0][-1] + following[0][0]):
            this[1] = False
    return [tuple(f) for f in found]


@lru_cache(maxsize=None)
def _transliterator(rules):
    error = ctypes.c_int(0)
    opened = _icu.utrans_openU(ctypes.create_unicode_buffer(rules), -1, 0, None, 0, None, ctypes.byref(error))
    _check(error)
    return ctypes.c_void_p(opened)


def convert(text, rules):
    size = 8 * len(text) + 64
    buffer = ctypes.create_unicode_buffer(text, size)
    length = ctypes.c_int(len(text.encode("utf-16-le")) // 2)
    limit, error = ctypes.c_int(length.value), ctypes.c_int(0)
    _icu.utrans_transUChars(
        _transliterator(rules), buffer, ctypes.byref(length), size, 0, ctypes.byref(limit), ctypes.byref(error)
    )
    _check(error)
    return buffer.value


@lru_cache(maxsize=None)
def _romaji():
    converter = cutlet.Cutlet("hepburn")
    converter.use_foreign_spelling = False  # how it sounds, not "computer"
    return converter


def latin(text, language):
    """How a word sounds, in plain small Latin letters; scripts that are not known stay as they are."""
    if language == "yue":
        return ""  # only the Mandarin sounds are known
    if language == "ja" and spaceless(text) in ("ja", "zh"):
        text = _romaji().romaji(text)
    return convert(text, "Any-Latin; Latin-ASCII; Lower")
