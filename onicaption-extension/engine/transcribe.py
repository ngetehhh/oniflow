"""Transcribe a media file to words with timings.

usage: transcribe.py MEDIA OUT_JSON [--language CODE|auto] [--start S] [--duration S]
                     [--prompt TEXT] [--english] [--lyrics TEXT_FILE]

Whisper large-v3 decides the words, one utterance at a time: given a long recording at
once it skips sentences. A separate forced-alignment model then
places each word on the audio, because Whisper's own word times drift. Singing over
loud music is first separated from the music with Demucs. With --lyrics the words are given,
so only their times are looked for. With --english another model
translates the words, and each translated line is spread over the time of the line it came from.
CODE is one of Whisper's language codes, or zh-Hans or zh-Hant for the kind of Chinese characters.
OUT_JSON: {"language": "id", "words": [{"text", "start", "end", "segment"}]}
In a language written without spaces, a word that has one after it also has "gap": true.
Times are seconds in the media file. Progress goes to stdout as "PROGRESS 0-100".
"""
import argparse
import json
import os
import re
import sys
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import torch

# Here and not where they are used: two threads that import torchaudio at once can fail.
import torchaudio
from torchaudio.functional import resample
from torchaudio.pipelines import MMS_FA

# ctranslate2 uses the CUDA libraries that ship with torch.
_torch_lib = os.path.join(os.path.dirname(torch.__file__), "lib")
os.add_dll_directory(_torch_lib)
os.environ["PATH"] = _torch_lib + os.pathsep + os.environ["PATH"]

from faster_whisper import WhisperModel, decode_audio  # noqa: E402
from faster_whisper.audio import pad_or_trim  # noqa: E402
from faster_whisper.tokenizer import Tokenizer  # noqa: E402
from faster_whisper.vad import VadOptions, get_speech_timestamps  # noqa: E402

import lead  # noqa: E402
import singing  # noqa: E402
from gpu import half, watched  # noqa: E402
from scripts import SPACELESS, convert, latin, spaceless, split_words  # noqa: E402
from translate import to_english  # noqa: E402

RATE = 16000
ECHO = 0.45  # seconds
PULL = 0.15  # how strongly a word is drawn to where Whisper hears it, per frame it is away
HOLD = 0.1  # cost of every frame between the letters of a word: it starts when it is sung, not before
NEAR = 0.02  # the same between the words of a line, so its first word does not stay behind in a break
LONG = 0.5  # seconds; Whisper's time of a word that lasts longer is doubtful
FAR = 0.6  # seconds from its time stamp where a line is looked for again
TRUST = 0.65  # so many of the time stamps have to fit, or none is used
LETTER = 6.5  # how much worse than silence a letter may be heard to count as sung
ALIKE = 2.0  # what a letter that Whisper heard as well adds to that
GAP = 0.4  # cost of a letter that only Whisper heard, or that it did not hear
FASTEST = 14  # letters a second; nobody sings a whole text faster
DROP = 1.0  # a line stays where it was if its letters are heard this much worse at its time stamp
HUSH = 0.15  # cost of a letter where the voice is silent, per decibel below QUIET
QUIET = -10  # decibels below the loud parts
HOME = Path.home() / ".katapas"
MODEL = HOME / "models" / "large-v3"
DEMUCS = HOME / "models" / "demucs" / "955717e8-8726e21a.th"
# What Whisper learned from the end of videos and writes when it is unsure of a song.
GOODBYE = re.compile(
    r"subscribe|thank(s| you) for (watching|listening)|(subtitles|captions) by|amara\.org"
    r"|terima kasih (telah|sudah) menonton|ghiền mì gõ|cảm ơn các bạn đã|다음 (영상|시간)에서? (만나|뵙)"
    r"|시청해\s?주셔서|구독|자막은|자막 제공|ご視聴|チャンネル登録|感谢(观看|收看)|感謝(觀看|收看)|字幕|请不吝点赞|請不吝點贊"
    r"|субтитры|продолжение следует|sous-titres|sottotitoli|untertitel|subtítulos|legendas|altyazı"
    r"|اشتركوا في القناة|กดติดตาม",
    re.I,
)
SINGING = 0.3  # how sure the voice detector must be of a separated voice; 0.5 for speech


def progress(value):
    progress.most = max(progress.most, int(value))  # a later step may count from a lower number
    print(f"PROGRESS {progress.most}", flush=True)


progress.most = 0


def unspaced_words(segment, language):
    """The words of a segment in a language that is written without spaces between them."""
    letters = []  # the time of every letter
    for w in segment.words:
        step = (float(w.end) - float(w.start)) / max(1, len(w.word.strip()))
        letters += [
            (float(w.start) + i * step, float(w.start) + (i + 1) * step)
            for i, c in enumerate(w.word.strip())
            if not c.isspace()
        ]
    words = []
    for text, gap in split_words("".join(w.word for w in segment.words), language):
        part, letters = letters[: len(text)], letters[len(text) :]
        words.append({"text": text, "start": part[0][0], "end": part[-1][1], "gap": gap})
    return words


def segment_words(segment, language):
    if language in SPACELESS or language == "yue":
        return unspaced_words(segment, language)
    words = []
    for w in segment.words:
        # A piece without a leading space continues the previous word ("anak" + "-anak").
        if words and not w.word.startswith(" "):
            words[-1]["text"] += w.word
            words[-1]["end"] = float(w.end)
        elif w.word.strip():
            words.append({"text": w.word.strip(), "start": float(w.start), "end": float(w.end)})
    return [part for word in words for part in split_dash(word)]


def split_dash(word):
    """ "need—one" is two spoken words. A plain hyphen ("anak-anak") stays one."""
    parts = re.findall(r"[^—–]+[—–]*", word["text"]) if re.search(r"\D[—–]+\D", word["text"]) else []
    if len(parts) < 2:
        return [word]
    step = (word["end"] - word["start"]) / len(parts)
    return [
        {"text": p, "start": word["start"] + i * step, "end": word["start"] + (i + 1) * step}
        for i, p in enumerate(parts)
    ]


def drop_echoes(segments):
    """Whisper may write a segment's last word again at the start of the next one.

    Real repetition takes time to say; an echo squeezes both into a moment.
    """
    bare = lambda w: re.sub(r"\W", "", w["text"].lower())
    for before, after in zip(segments, segments[1:]):
        if before and after and bare(before[-1]) == bare(after[0]):
            if after[0]["end"] - before[-1]["start"] < ECHO:
                before[-1]["end"] = after.pop(0)["end"]
    return [words for words in segments if words]


def even_out(audio):
    """Raise quiet passages; without this the voice detector takes a soft speaker for silence."""
    peaks = np.array([np.abs(audio[i : i + RATE]).max() for i in range(0, len(audio), RATE)])
    around = np.array([peaks[max(0, i - 2) : i + 3].max() for i in range(len(peaks))])
    gain = np.clip(0.5 / np.maximum(around, 1e-6), 1, 100)
    centres = (np.arange(len(gain)) + 0.5) * RATE
    smooth = np.interp(np.arange(len(audio)), centres, gain)
    return (audio * smooth).clip(-1, 1).astype(np.float32)


def voices(audio, sure=0.5):
    return get_speech_timestamps(
        audio,
        VadOptions(
            threshold=sure, min_silence_duration_ms=700, speech_pad_ms=200, max_speech_duration_s=25
        ),
    )


def buried(audio):
    """Whether much of what may be a voice is not clearly one, as with singing over music."""
    length = lambda regions: sum(r["end"] - r["start"] for r in regions)
    return length(voices(audio)) < 0.7 * length(voices(audio, 0.1))


def demucs_voice(sound, device):
    """The voice in a sound, 2 x samples at lead.RATE."""
    from demucs.apply import apply_model
    from demucs.states import load_model

    # The file holds a pickled model; it is the official one, checked when it was downloaded.
    model = load_model(torch.load(DEMUCS, map_location="cpu", weights_only=False)).eval()
    mean, spread = sound.mean(), sound.std() + 1e-8
    with torch.inference_mode():
        parts = apply_model(model, ((sound - mean) / spread)[None], shifts=0, device=device)[0]
    return (parts[model.sources.index("vocals")] * spread + mean).cpu()


def separate(media, first, last, device):
    """The voice in samples first to last of a file, without the music. With Demucs: split.py
    sounds better, but the words come out no better with it."""
    sound = np.stack(decode_audio(media, sampling_rate=lead.RATE, split_stereo=True))
    sound = torch.from_numpy(sound[:, first * lead.RATE // RATE : last * lead.RATE // RATE])
    return resample(demucs_voice(sound, device).mean(0), lead.RATE, RATE).numpy()


def lead_only(media, first, last, device):
    """Like separate(), but without the backing voices. None if that cannot be done here."""
    if not lead.MODEL.exists() or device == "cpu":
        return None
    sound = np.stack(decode_audio(media, sampling_rate=lead.RATE, split_stereo=True))
    sound = sound[:, first * lead.RATE // RATE : last * lead.RATE // RATE]
    try:
        voice = lead.lead_voice(sound, device)
    except torch.cuda.OutOfMemoryError:
        return None
    finally:
        torch.cuda.empty_cache()  # the other models need the room
    return resample(torch.from_numpy(voice.mean(0)), lead.RATE, RATE).numpy()


def verses(voice):
    """Like utterances(), but long: sung words are hard to tell without the lines around them."""
    result = []
    for region in voices(voice, SINGING):
        start, end = region["start"], region["end"]
        if result and end - result[-1][0] < 28 * RATE and start - result[-1][1] < 5 * RATE:
            result[-1] = (result[-1][0], end)
        else:
            result.append((start, end))
    return result


def utterances(audio):
    """Sample ranges that hold speech, cut at pauses. Short ones join the next for context."""
    result = []
    for region in voices(audio):
        start, end = region["start"], region["end"]
        if result:
            begin, stop = result[-1]
            if stop - begin < 5 * RATE and start - stop < 1.5 * RATE and end - begin < 25 * RATE:
                result[-1] = (begin, end)
                continue
        result.append((start, end))
    return result


def invented(segment, sung):
    """Noise or music makes Whisper write things like "terima kasih telah menonton"."""
    if not re.search(r"\w", segment.text):
        return True  # only a note sign
    return segment.no_speech_prob > 0.6 and segment.avg_logprob < (-0.6 if sung else -0.3)


def load_whisper(device):
    if device == "cuda":
        return WhisperModel(str(MODEL), device=device, compute_type="float16" if half() else "int8_float32")
    return WhisperModel(str(MODEL), device=device, compute_type="int8")


def hear(model, audio, song, options):
    """What Whisper hears in a clip. song: the same clip with all its music, if this is singing.

    When Whisper says goodbye to viewers in the middle of a song, it often still hears
    the words with the music, or once it may not begin with that sentence.
    """
    listen = lambda sound, **more: list(model.transcribe(sound, **options, **more)[0])
    goodbye = lambda segments: next((s for s in segments if GOODBYE.search(s.text)), None)
    segments = listen(audio)
    if song is None or not goodbye(segments):
        return segments
    other = listen(song)
    if other and not goodbye(other):
        return other
    banned = [-1]  # the signs that are always left out
    while (said := goodbye(segments)) and len(banned) < 4:
        banned.append(next(t for t in said.tokens if t < model.hf_tokenizer.token_to_id("<|endoftext|>")))
        segments = listen(audio, suppress_tokens=banned)
    return [s for s in segments if not GOODBYE.search(s.text)]


def recognise(audio, song, clips, language, prompt, device):
    """song: the audio with all its music, or None if nobody sings.
    Returns segments (lists of words) and the language."""
    if not clips:
        return [], language
    model = load_whisper(device)
    if not language:
        heard = np.concatenate([audio[start:end] for start, end in clips])
        language = model.detect_language(heard, language_detection_segments=4)[0]
    options = dict(language=language, beam_size=5, condition_on_previous_text=False)

    result = []
    for i, (start, end) in enumerate(clips):
        heard = hear(
            model,
            audio[start:end],
            None if song is None else song[start:end],
            dict(options, word_timestamps=True, initial_prompt=prompt or None),
        )
        for segment in heard:
            if invented(segment, song is not None):
                continue
            words = [w for w in segment_words(segment, language) if not re.fullmatch(r"[♩♪♫♬🎵🎶\s]+", w["text"])]
            for w in words:
                w["start"] += start / RATE
                w["end"] = min(w["end"] + start / RATE, end / RATE)
            if words:
                result.append(words)
        progress(5 + 75 * (i + 1) / len(clips))
    return drop_echoes(result), language


def hear_again(audio, clips, segments, language, hint):
    """The segments of a song, with the words of a second model where that one seems to hear better."""
    parts = singing.parts(clips)
    starts = [start / RATE for start, _ in parts[1:]]
    whisper = [[] for _ in parts]
    for segment in segments:
        whisper[bisect_right(starts, segment[0]["start"])].append(segment)
    texts = [" ".join(w["text"] for s in part for w in s) for part in whisper]
    try:
        better = singing.listen(audio, parts, language, hint, texts)
    except OSError as error:  # no room on the graphics card, say: Whisper's words are still good
        print(f"Only Whisper was used: {error}", file=sys.stderr)
        return segments
    if not any(better):
        return segments
    result = []
    for text, part in zip(better, whisper):
        if text:
            result += lyric_lines(re.sub(r"(?<=[.?!])\s+|(?<=[。？！])\s*", "\n", text), language)[0]
        else:
            result += part
    for word in (w for segment in result for w in segment):
        word.pop("start", None)  # place() looks for all of them anew
        word.setdefault("gap", language not in SPACELESS)
    return result


def spread(text, start, end):
    """English words over the time of the speech they translate, longer words longer."""
    words = text.split()
    step = (end - start) / max(1, sum(len(w) + 1 for w in words))
    result = []
    for w in words:
        stop = start + (len(w) + 1) * step
        result.append({"text": w, "start": start, "end": stop})
        start = stop
    return result


def spellable(text, language, dictionary):
    """Letters of a word that the alignment model knows; empty for digits and unknown scripts."""
    plain = latin(text, language)
    if re.search(r"\d", plain):
        return []
    return [dictionary[c] for c in plain if c in dictionary and c not in "-*"]


def load_aligner(device):
    # Its output ends with a "star" token: any sound.
    return MMS_FA.get_model().to(device).eval(), MMS_FA.get_dict()


def align(audio, segments, language, device, model, dictionary):
    """Replace word times in place. A segment that cannot be aligned keeps Whisper's times."""
    star = dictionary["*"]
    duration = len(audio) / RATE

    for i, words in enumerate(segments):
        before = segments[i - 1][-1]["end"] if i else 0
        after = segments[i + 1][0]["start"] if i + 1 < len(segments) else duration
        # Whisper's edges may be off, so listen a little wider, up to the neighbours.
        begin = max(before, words[0]["start"] - 0.5, 0)
        finish = min(after, words[-1]["end"] + 0.5, duration)
        clip = audio[int(begin * RATE) : int(finish * RATE)]
        known = [spellable(w["text"], language, dictionary) for w in words]
        if not any(known):
            continue
        tokens = [letters or [star] for letters in known]
        flat = [t for word in tokens for t in word]
        if len(clip) < RATE // 10:
            continue
        with torch.inference_mode():
            emission, _ = model(torch.from_numpy(clip).unsqueeze(0).to(device))
            repeats = sum(a == b for a, b in zip(flat, flat[1:]))
            if emission.shape[1] < len(flat) + repeats:
                continue
            path, scores = torchaudio.functional.forced_align(
                emission, torch.tensor([flat], device=device), blank=0
            )
            spans = torchaudio.functional.merge_tokens(path[0], scores[0].exp())
        if len(spans) != len(flat):
            continue
        seconds = len(clip) / RATE / emission.shape[1]
        at = 0
        for word, letters in zip(words, tokens):
            part = spans[at : at + len(letters)]
            at += len(letters)
            word["start"] = begin + part[0].start * seconds
            word["end"] = begin + part[-1].end * seconds
        progress(82 + 17 * (i + 1) / len(segments))


def lyric_lines(text, language):
    """The lines of a pasted text as segments, without "[Chorus]" and the like, and the time stamp of
    each: "[01:23.45] words" is 83.45 seconds, None if there is none."""
    lines, stamps = [], []
    for line in text.splitlines():
        stamp = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\]", line)
        line = re.sub(r"\[[^\]]*\]", "", line)
        if spaceless(line):
            words = [{"text": w, "gap": gap} for w, gap in split_words(line, language)]
        else:
            words = [{"text": w, "gap": True} for w in line.split()]
        if words:
            lines.append(words)
            stamps.append(int(stamp[1]) * 60 + float(stamp[2]) if stamp else None)
    return lines, stamps


def letters_heard(audio, device, model):
    """The alignment model's output, 50 frames a second, worked out in parts to save memory."""
    step, margin, hop = 30 * RATE, 2 * RATE, 320
    parts = []
    for start in range(0, len(audio), step):
        begin = max(0, start - margin)
        clip = audio[begin : start + step + margin]
        if len(clip) < 2 * hop:
            break
        with torch.inference_mode():
            emission, _ = model(torch.from_numpy(clip).unsqueeze(0).to(device))
        first = (start - begin) // hop
        parts.append(emission[0, first : first + step // hop])
    return torch.cat(parts).unsqueeze(0)


def rough_times(audio, lines, guess, language, device):
    """(start, end) of every word as Whisper hears them: never far off, but not exact either.

    Whisper listens to 30 seconds at a time. guess: about when each word ends, which decides
    what goes in such a part; the last words of a part are done again in the next one.
    """
    model = load_whisper(device)
    language = language or model.detect_language(audio[: 120 * RATE], language_detection_segments=4)[0]
    tokenizer = Tokenizer(model.hf_tokenizer, True, task="transcribe", language=language)
    words = [w["text"] for line in lines for w in line]
    words_apart = not spaceless(words[0])
    texts = [w["text"] + " " * w["gap"] for line in lines for w in line]
    times, heard = [], 0.0
    while len(times) < len(words):
        first = len(times)
        begin = max(0, heard - 0.3)
        last = first + 1
        while last < len(words) and guess[last] + 2 - begin < 28:
            last += 1
        clip = audio[int(begin * RATE) : int(min(begin + 30, guess[last - 1] + 2.5) * RATE)]
        if len(clip) < RATE // 10:
            return None
        sound = model.encode(pad_or_trim(model.feature_extractor(clip)))
        tokens = tokenizer.encode(" " * words_apart + "".join(texts[first:last]).rstrip())
        found = model.find_alignment(tokenizer, [tokens], sound, min(3000, len(clip) * 100 // RATE))[0]
        # Whisper may cut words differently, so go by the letters.
        letters = [(f["start"], f["end"]) for f in found for c in f["word"] if not c.isspace()]
        sizes = [len("".join(w.split())) for w in words[first:last]]
        if len(letters) != sum(sizes):
            return None
        at, part = 0, []
        for size in sizes:
            part.append((begin + letters[at][0], begin + letters[at + size - 1][1]))
            at += size
        if last < len(words):
            part = part[: max(1, len(part) - 6)]
        times += part
        heard = times[-1][1]
        progress(50 + 40 * len(times) / len(words))
    return times


def likely_times(rough, lines):
    """Where each word may be, given Whisper's times. A word that lasts for seconds there, as next to
    a break, is heard near the end of that time, and then the word before it in its line may be there
    as well. The last word of a line stays: it is often a long note."""
    times = [list(r) for r in rough]
    end = len(times)
    for line in reversed(lines):
        for n in range(end - 2, end - len(line) - 1, -1):
            if rough[n + 1][1] - rough[n + 1][0] > LONG:
                times[n][1] = max(times[n][1], times[n + 1][1])
        end -= len(line)
    return times


def best_path(scores, tokens, windows, owner):
    """The most likely frames (first, last) of each token. Outside its window of frames a token
    costs more the further away it is, so only clearly heard letters win from the window.
    owner: the word each token belongs to."""
    count = len(tokens)
    states = np.zeros(2 * count + 1, dtype=int)  # blanks (0) around and between the tokens
    states[1::2] = tokens
    low, high = np.zeros(len(states)), np.full(len(states), np.inf)
    low[1::2], high[1::2] = np.array(windows).T
    skip = np.zeros(len(states), dtype=bool)  # from token to token, without a blank
    skip[3::2] = states[3::2] != states[1:-2:2]
    hold = np.zeros(len(states))
    hold[2:-1:2] = [0 if None in (a, b) else HOLD if a == b else NEAR for a, b in zip(owner, owner[1:])]
    best = np.full(len(states), -np.inf)
    best[0] = 0
    back = np.zeros((len(scores), len(states)), dtype=np.int8)
    for t, frame in enumerate(scores):
        one = np.concatenate(([-np.inf], best[:-1]))
        two = np.where(skip, np.concatenate(([-np.inf] * 2, best[:-2])), -np.inf)
        options = np.stack((best, one, two))
        back[t] = options.argmax(0)
        away = np.maximum(0, np.maximum(low - t, t - high))
        best = options.max(0) + frame[states] - PULL * away - hold
    state = len(states) - 1 if best[-1] >= best[-2] else len(states) - 2
    if best[state] == -np.inf:
        return None
    spans = [[0, 0] for _ in tokens]
    for t in range(len(scores) - 1, -1, -1):
        if state % 2:
            span = spans[state // 2]
            span[0] = t
            span[1] = max(span[1], t)
        state -= int(back[t, state])
    return spans


def finish_scores(scores, lines, star):
    """How well the sound fits the first 1, 2, ... of these lines, each a list of letters. All of them
    explain every frame of the sound, so they can be compared: letters that are not heard cost, and
    so does sound without letters."""
    states, ends = [0, star], []
    for line in lines:
        for letter in (*line, star):
            states += [0, letter]
        ends.append(len(states) - 1)
    states = np.array(states)
    skip = np.zeros(len(states), dtype=bool)  # from letter to letter, without a blank
    skip[3::2] = states[3::2] != states[1:-2:2]
    gain = np.zeros(len(states))  # or fewer lines would always do best
    gain[1::2] = LETTER
    gain[[1, *ends]] = 0
    best = np.full(len(states), -np.inf)
    best[:2] = 0
    for frame in scores:
        one = np.concatenate(([-np.inf], best[:-1])) + gain
        two = np.where(skip, np.concatenate(([-np.inf] * 2, best[:-2])), -np.inf) + gain
        best = np.maximum(np.maximum(best, one), two) + frame[states]
    # The last line ends in any sound or in the blanks before that.
    return np.maximum(best[ends], best[np.array(ends) - 1])


def resemblance(heard, lines):
    """How well all the letters that Whisper heard line up with the first 1, 2, ... of these lines."""
    letters = np.array([letter for line in lines for letter in line])
    place = GAP * np.arange(len(letters) + 1)
    best = -place
    for letter in heard:
        through = np.concatenate(([-np.inf], best[:-1] + np.where(letters == letter, 1, -0.6)))
        best = np.maximum(through, best - GAP)
        best = np.maximum.accumulate(best + place) - place  # letters it did not hear
    return best[np.cumsum([len(line) for line in lines])]


def part_heard(scores, heard, lines, stamps, language, dictionary):
    """(first, last) of the lines that are heard, if the text has more than this sound, as that of a
    whole song for a part of it; None to keep all. heard: the words that Whisper heard, or a function
    that returns them, as that takes a while."""
    seconds = len(scores) / 50
    known = [n for n, stamp in enumerate(stamps) if stamp is not None]
    letters = [[t for w in line for t in spellable(w["text"], language, dictionary)] for line in lines]
    if len(known) > len(lines) / 2:
        times = [*np.interp(range(len(lines)), known, [stamps[n] for n in known])]
        if times[-1] - times[0] <= seconds:
            return None
        times = [-np.inf, *times, np.inf]  # of line n: times[n + 1]

        def fits(first, last):  # lines sung in that time, and not much less than that
            return (times[last] - times[first + 1] <= seconds
                    and times[last + 1] - times[first] >= seconds - 0.5)
    elif sum(map(len, letters)) > FASTEST * seconds:
        def fits(first, last):
            return True
    else:
        return None
    star = dictionary["*"]
    letters = [line or [star] for line in letters]
    heard = [t for word in heard() for t in spellable(word, language, dictionary)]
    found, count = [], len(lines)
    for first in range(count):
        lasts = [last for last in range(first + 1, count + 1) if fits(first, last)]
        if lasts:
            part = letters[first : lasts[-1]]
            fit = finish_scores(scores, part, star) + ALIKE * resemblance(heard, part)
            found += [(fit[last - first - 1], first, last) for last in lasts]
    return max(found)[1:] if found else None


def loudness(audio, frames):
    """Decibels of every frame, compared to the loud parts."""
    power = np.convolve(audio**2, np.ones(RATE // 10) / (RATE // 10), "same")[160::320]
    power = np.pad(power, (0, max(0, frames - len(power))), "edge")[:frames]
    decibels = 10 * np.log10(power + 1e-10)
    return decibels - np.percentile(decibels, 90)


def guided(lines, stamps):
    """New windows, {number of the word: (start, end)}, for the lines that are far from where their
    time stamps say: {number of the line: those windows}.

    The stamps come from people who tapped along with maybe another release of the song: all of them
    may be shifted alike. Empty if too few of them fit to what was heard. stamps: seconds or None."""
    known = [(n, line[0]["start"], stamp) for n, (line, stamp) in enumerate(zip(lines, stamps)) if stamp is not None]
    if len(known) < 5:
        return {}
    shift = float(np.median([start - stamp for _, start, stamp in known]))
    far = {n: start - stamp - shift for n, start, stamp in known}
    if np.mean([abs(d) <= 0.3 for d in far.values()]) < TRUST:
        return {}
    result, first = {}, 0
    for n, line in enumerate(lines):
        if abs(far.get(n, 0)) > FAR:
            begin = stamps[n] + shift
            following = next((t for t in stamps[n + 1 :] if t is not None), None)
            end = begin + 10 if following is None else following + shift
            result[n] = {first + i: (begin - 0.3, end + 0.3 if i else begin + 0.6) for i in range(len(line))}
        first += len(line)
    return result


def sung_letters(audio, leading, device, model, dictionary):
    """How likely each letter is in every frame of a voice.
    leading: the same voice without the backing voices, or None."""
    star = dictionary["*"]
    emission = letters_heard(audio, device, model)[0].cpu().numpy()
    if leading is not None:  # with both, backing voices lead fewer words astray
        other = letters_heard(leading, device, model)[0].cpu().numpy()
        emission = (emission[: len(other)] + other[: len(emission)]) / 2
    emission[:, star] = -1.0  # below what a clearly heard letter scores
    emission[:, 1:] -= HUSH * np.maximum(0, QUIET - loudness(audio, len(emission)))[:, None]
    return emission


def place(audio, emission, lines, language, device, dictionary, stamps=None):
    """Gives the words of sung lines their times. Between lines anything may be heard. Words that
    Whisper recognised have its times already; those of a pasted text do not.
    emission: its sung_letters().

    Long sung vowels lead the letters astray, so each word has to stay near where Whisper hears it.
    """
    star = dictionary["*"]
    tokens, owner = [star], [None]  # owner: number of the word a token belongs to
    words = [w for line in lines for w in line]
    number = 0
    for line in lines:
        for word in line:
            letters = spellable(word["text"], language, dictionary) or [star]
            tokens += letters
            owner += [number] * len(letters)
            number += 1
        tokens.append(star)
        owner.append(None)
    rate = RATE / 320  # frames a second

    line_of = [i for i, line in enumerate(lines) for _ in line]

    def set_times(windows):
        """windows: (start, end) of every word in seconds, or None for anywhere. Returns how well the
        letters of each line are heard at the times found, or None if the words do not fit."""
        spans = best_path(emission, tokens, [
            (0, np.inf) if n is None or not windows else (windows[n][0] * rate, windows[n][1] * rate + 10)
            for n in owner
        ], owner)
        if not spans:
            return None
        for word in words:
            word.pop("start", None)
        for (begin, end), n in zip(spans, owner):
            if n is not None:
                words[n].setdefault("start", begin / rate)
                words[n]["end"] = (end + 1) / rate
        heard = [[] for _ in lines]
        for (begin, end), n, letter in zip(spans, owner, tokens):
            if n is not None:
                heard[line_of[n]].append(emission[begin : end + 1, letter].max())
        return [np.mean(scores) for scores in heard]

    if "start" in words[0]:
        rough = [(w["start"], w["end"]) for w in words]
    else:
        if not set_times(None):
            sys.exit("The pasted text is too long for this layer. Paste only the part that is heard.")
        guess = [w["end"] for w in words]
        if tokens.count(star) > len(tokens) / 2:  # the letters of this script say nothing
            guess = list(np.linspace(0, len(audio) / RATE, len(words) + 1)[1:])
        rough = rough_times(audio, lines, guess, language, device)
    if rough:
        likely = likely_times(rough, lines)
        before = set_times(likely)
        moves = guided(lines, stamps) if stamps and before else {}
        while moves:
            windows = dict(enumerate(likely))
            for move in moves.values():
                windows.update(move)
            after = set_times(windows)
            worse = [n for n in moves if after and after[n] < before[n] - DROP]
            if after and not worse:
                break
            moves = {n: move for n, move in moves.items() if after and n not in worse}
            if not moves:
                set_times(likely)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("media")
    parser.add_argument("out")
    parser.add_argument("--language", default="auto")
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--prompt", default="")
    parser.add_argument("--english", action="store_true")
    parser.add_argument("--lyrics")
    args = parser.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    progress(1)
    audio = decode_audio(args.media, sampling_rate=RATE)
    first = int(max(0, args.start) * RATE)
    last = first + int(args.duration * RATE) if args.duration else len(audio)
    audio = np.ascontiguousarray(audio[first:last])
    if not len(audio):
        sys.exit("There is no audio in the selected range.")
    progress(5)

    language = None if args.language == "auto" else args.language
    characters = {"zh-Hans": "Traditional-Simplified", "zh-Hant": "Simplified-Traditional"}.get(language)
    if characters:
        language = "zh"
    original, audio = audio, even_out(audio)
    with ThreadPoolExecutor(1) as background:
        aligner = background.submit(load_aligner, device)  # while Whisper loads and listens
        sung = buried(audio)
        leading = None
        if sung:
            voice = separate(args.media, first, first + len(audio), device)[: len(audio)]
            leading = lead_only(args.media, first, first + len(audio), device)
            if leading is not None:
                leading = even_out(leading[: len(audio)])
            clips = verses(even_out(voice))
            # A little of the music keeps consonants that the separation took away.
            audio = even_out(voice + 0.25 * original[: len(voice)])
        else:
            clips = utterances(audio)
        if args.lyrics:
            text = Path(args.lyrics).read_text(encoding="utf-8")
            if language not in ("ja", "zh", "yue"):  # these share characters
                language = spaceless(text) or language
            segments, stamps = lyric_lines(text, language)
            if segments:
                progress(50)
                voice = even_out(voice) if sung else audio
                model, dictionary = aligner.result()
                letters = sung_letters(voice, leading, device, model, dictionary)

                def heard():
                    song = even_out(original) if sung else None
                    found, _ = recognise(audio, song, clips, language, "", device)
                    return [w["text"] for words in found for w in words]

                part = part_heard(letters, heard, segments, stamps, language, dictionary)
                if part:
                    segments, stamps = segments[slice(*part)], stamps[slice(*part)]
                place(voice, letters, segments, language, device, dictionary, stamps)
        else:
            segments, language = recognise(
                audio, even_out(original) if sung else None, clips, language, args.prompt, device
            )
            if segments and sung:
                if singing.knows(language):
                    segments = hear_again(audio, clips, segments, language, args.prompt)
                voice = even_out(voice)
                model, dictionary = aligner.result()
                letters = sung_letters(voice, leading, device, model, dictionary)
                place(voice, letters, segments, language, device, dictionary)
            elif segments:
                align(audio, segments, language, device, *aligner.result())
    if args.english and language != "en" and segments:
        lines = [
            "".join(w["text"] + " " * w.get("gap", language not in SPACELESS) for w in words).strip()
            for words in segments
        ]
        segments = [
            spread(text, words[0]["start"], words[-1]["end"]) if text else words
            for words, text in zip(segments, to_english(lines, sung or bool(args.lyrics)))
        ]
        language = "en"
    elif characters and not args.lyrics:
        for w in (w for segment in segments for w in segment):
            w["text"] = convert(w["text"], characters)

    words = [
        {
            "text": w["text"],
            "start": round(w["start"] + first / RATE, 3),
            "end": round(w["end"] + first / RATE, 3),
            "segment": i,
            **({"gap": True} if w.get("gap") and language in SPACELESS else {}),
        }
        for i, segment in enumerate(segments)
        for w in segment
    ]
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"language": language or "auto", "words": words}, f, ensure_ascii=False)
    progress(100)


if __name__ == "__main__":
    with watched("listening"):
        main()
