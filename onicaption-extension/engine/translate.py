"""Translates lines of text into English with Hy-MT3, which llama.cpp runs on this computer."""
import re
import sys

from llama import HOME, SERVER, running

MODEL = HOME / "models" / "hy-mt3" / "Hy-MT3-7B-Q4_K_M.gguf"
LINES = 40  # translated together, so that each line is understood from the others
LATIN = re.compile(r"[^\W\d_]")


def _foreign(line):
    """Whether a line has letters of another script than the Latin one."""
    return any(ord(c) > 0x24F and not 0x1E00 <= ord(c) <= 0x1EFF for c in LATIN.findall(line))


def to_english(lines, sung):
    """The English of every line, or None where the line can stay as it is."""
    if not SERVER.exists() or not MODEL.exists():
        sys.exit("The translation model is not installed.")
    # A Korean or Japanese song with whole lines in English: those are kept.
    mixed = any(map(_foreign, lines))
    wanted = [i for i, line in enumerate(lines) if _foreign(line) or not mixed]
    result = [None] * len(lines)
    kind = "song lyrics" if sung else "subtitles"

    try:
        with running("-m", MODEL) as ask:
            def reply(prompt):
                return ask([{"role": "user", "content": prompt}], repeat_penalty=1.05, max_tokens=4000)

            for first in range(0, len(lines), LINES):
                part = range(first, min(first + LINES, len(lines)))
                if not any(i in wanted for i in part):
                    continue
                text = "\n".join(f"{i + 1}. {lines[i]}" for i in part)
                answer = reply(
                    f"Please accurately translate the following {kind} into English. Keep every line and its "
                    f"number; write one translated line for each line.\n\n{text}"
                )
                found = {int(n) - 1: t.strip() for n, t in re.findall(r"^\s*(\d+)\.\s*(.+)$", answer, re.M)}
                for i in part:
                    if i in wanted:
                        result[i] = found.get(i) or reply(
                            f"[Background Information]\n{text}\n\nPlease translate the following text into "
                            "English, taking the provided background information into consideration. Only output "
                            f"the translated result.\n\n[Source Text]\n{lines[i]}"
                        )
    except OSError:
        sys.exit("The translator could not run. Close other programs that use the graphics card and try again.")
    return [None if new is None or new == old else " ".join(new.split()) for new, old in zip(result, lines)]
