"""Hears the words of songs with Qwen3-ASR, next to what Whisper heard."""
import base64
import difflib
import io
import re
import unicodedata
import wave

import numpy as np

from llama import HOME, SERVER, running

MODEL = HOME / "models" / "qwen3-asr" / "Qwen3-ASR-1.7B-Q8_0.gguf"
SOUND = MODEL.with_name("mmproj-Qwen3-ASR-1.7B-Q8_0.gguf")
RATE = 16000
LENGTH = 150  # seconds heard at once: with more of the song around them, words are easier to tell
LANGUAGES = {  # It knows Filipino too, but Whisper heard that better.
    "zh": "Chinese", "en": "English", "yue": "Cantonese", "ar": "Arabic", "de": "German", "fr": "French",
    "es": "Spanish", "pt": "Portuguese", "id": "Indonesian", "it": "Italian", "ko": "Korean",
    "ru": "Russian", "th": "Thai", "vi": "Vietnamese", "ja": "Japanese", "tr": "Turkish", "hi": "Hindi",
    "ms": "Malay", "nl": "Dutch", "sv": "Swedish", "da": "Danish", "fi": "Finnish", "pl": "Polish",
    "cs": "Czech", "fa": "Persian", "el": "Greek", "hu": "Hungarian",
    "mk": "Macedonian", "ro": "Romanian",
}


def knows(language):
    return language in LANGUAGES and SERVER.exists() and MODEL.exists() and SOUND.exists()


def parts(clips):
    """Joins neighbouring (start, end) clips to at most LENGTH."""
    result = []
    for start, end in clips:
        if result and end - result[-1][0] <= LENGTH * RATE:
            result[-1] = (result[-1][0], end)
        else:
            result.append((start, end))
    return result


def _sound_file(audio):
    file = io.BytesIO()
    with wave.open(file, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((audio / max(1e-6, np.abs(audio).max()) * 29000).astype("<i2").tobytes())
    return base64.b64encode(file.getvalue()).decode()


def _letters(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).lower() if c.isalnum())


def _likeness(a, b):
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return 2 * sum(b.size for b in blocks if b.size >= 3) / max(1, len(a) + len(b))


def most_agreed(texts):
    """The number of the text that is most like the others. None of the models is always the best
    one, but each goes wrong in its own way."""
    letters = [_letters(t) for t in texts]
    return max(range(len(texts)), key=lambda i: sum(
        _likeness(letters[i], other) for n, other in enumerate(letters) if n != i
    ))


def listen(audio, clips, language, hint, whisper):
    """For each (start, end) in clips: the text, or None where Whisper's should stay.
    whisper: its text of each clip."""
    result = []
    with running("-m", MODEL, "--mmproj", SOUND) as ask:
        for (start, end), other in zip(clips, whisper):
            sound = {"type": "input_audio", "input_audio": {"data": _sound_file(audio[start:end]), "format": "wav"}}
            question = [{"role": "system", "content": hint}] * bool(hint) + [{"role": "user", "content": [sound]}]
            # Once in the given language and once in any: songs mix them.
            given = [{"role": "assistant", "content": f"language {LANGUAGES[language]}<asr_text>"}]
            seconds = (end - start) / RATE
            texts = []
            for messages in (question + given, question):
                text = ask(messages, max_tokens=int(50 + 10 * seconds)).split("<asr_text>")[-1].strip()
                # A phrase again and again is the model going round in circles.
                texts.append(re.sub(r"(.{1,80}?)\1{5,}", r"\1\1", text, flags=re.S))
            texts = [t for t in texts if _letters(t) and len(t) < 30 * seconds]
            best = most_agreed([*texts, other]) if texts else 0
            result.append(texts[best] if best < len(texts) else None)
    return result
