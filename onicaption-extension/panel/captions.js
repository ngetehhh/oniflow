// Turns timed words into captions. No After Effects or DOM here, so it can be tested in Node.
const PAUSE = 0.6; // seconds of silence that start a new caption
const LONG_PAUSE = 1.5; // the same for phrases and sentences: singers hold words
const HOLD = 0.3; // a caption may stay this long after its last word
const SENTENCE_LETTERS = 70;

const endsSentence = (text) => /[.!?…。！？؟۔।॥።။។]["'”’)」』»]*$/.test(text);

// Written without spaces between words; there a word with a space after it says so ("gap").
const SPACELESS = ["ja", "zh", "yue", "th", "lo", "bo", "my", "km"];

// Width in average Latin letters; Chinese, Japanese and Korean characters are about twice as wide,
// and accents and vowel signs sit on another letter.
const width = (text) => [...text].reduce((n, c) => n + (c >= "\u2e80" ? 1.8 : /\p{M}/u.test(c) ? 0 : 1), 0);

// How many letters After Effects sees: vowel signs and accents count with the letter they sit on.
const countShapes = (text) =>
  [...text.replace(/\s|(?![\u102b\u102c\u1038])[\p{M}\u0e33\u0eb3\u200c\u200d]/gu, "")].length;

// Words that belong to what follows, so a phrase should start with them, never end on them.
const LEADING = new Set(
  ("yang dan di ke dari untuk dengan pada dalam oleh karena atau tapi tetapi kalau jika agar supaya sebagai " +
    "tidak bukan akan sudah sedang bisa para " +
    "the a an and or but of to in on at for with from by as if that is are was were not your my our their " +
    "until when while because cause i i'm i'll i've you're you'll we're we'll").split(" ")
);
const bare = (text) => text.replace(/^[^\p{L}\p{M}\p{N}]+|[^\p{L}\p{M}\p{N}]+$/gu, "");
const leads = (word) => LEADING.has(bare(word.text).toLowerCase());

// Splits one line or unbroken run of speech into phrases of 2-5 words, choosing the cheapest set of breaks.
function smartParts(run) {
  if (run.length <= 5) return [run];
  const lengthCost = { 1: 6, 2: 1, 3: 0, 4: 0, 5: 1 };
  const breakCost = (i) => {
    if (i === run.length) return 0;
    const before = run[i - 1];
    const after = run[i];
    let cost = 2;
    const silence = Math.max(0, after.start - before.end);
    if (/[,;:—–、，；：،؛]$/.test(before.text) || silence > PAUSE) cost -= 4;
    if (leads(after)) cost -= 1.5;
    if (leads(before)) cost += 4;
    return cost - Math.min(2, silence * 8); // a small breath
  };
  const best = [{ cost: 0, from: 0 }];
  for (let end = 1; end <= run.length; end++) {
    best[end] = { cost: Infinity };
    for (let from = Math.max(0, end - 5); from < end; from++) {
      const cost = best[from].cost + lengthCost[end - from] + breakCost(end);
      if (cost < best[end].cost) best[end] = { cost, from };
    }
  }
  const parts = [];
  for (let end = run.length; end > 0; end = best[end].from) parts.unshift(run.slice(best[end].from, end));
  return parts;
}

// Cuts a run that is too long for one caption, if possible after a comma.
function sentenceParts(run) {
  const length = (words) => words.reduce((n, w) => n + width(w.text) + 1, -1);
  if (length(run) <= SENTENCE_LETTERS) return [run];
  const parts = [[]];
  for (const word of run) {
    const part = parts[parts.length - 1];
    const size = length([...part, word]);
    const atComma = part.length && /[,;:、，；：،؛]$/.test(part[part.length - 1].text) && size > SENTENCE_LETTERS / 2;
    if (part.length && (size > SENTENCE_LETTERS || atComma)) parts.push([word]);
    else part.push(word);
  }
  return parts;
}

// A group never goes past the end of a line of the song (or of what Whisper heard as one line).
function groupWords(words, mode, pause = PAUSE) {
  if (mode === "smart") return groupWords(words, Infinity, LONG_PAUSE).flatMap(smartParts);
  if (mode === "sentence") return groupWords(words, Infinity, LONG_PAUSE).flatMap(sentenceParts);
  const groups = [];
  let group = [];
  const close = () => {
    if (group.length) groups.push(group);
    group = [];
  };
  for (const word of words) {
    const previous = group[group.length - 1];
    if (previous && (word.segment !== previous.segment || word.start - previous.end > pause)) close();
    group.push(word);
    if (endsSentence(word.text) || group.length === mode) close();
  }
  close();
  return groups;
}

// mode: 1, 2, 3, "smart" or "sentence". first and last in a caption are the numbers of its words; a word
// with until is the last of a caption whose end the user chose.
function makeCaptions(words, mode, { language, punctuation = true } = {}) {
  const spaces = !SPACELESS.includes(language);
  const groups = groupWords(words, mode);
  let from = 0;
  return groups.map((group, i) => {
    const last = group[group.length - 1];
    const next = groups[i + 1] ? groups[i + 1][0].start : Infinity;
    const parts = group.map((w) => (punctuation ? w.text : bare(w.text) || w.text));
    let letters = 0;
    let shapes = 0;
    return {
      text: parts.map((p, k) => p + (spaces || group[k].gap ? " " : "")).join("").trim(),
      // For highlighting: when each word is spoken and what comes before it: characters, and letters as
      // After Effects counts them.
      words: group.map((w, k) => {
        const before = { letters, shapes };
        letters += parts[k].replace(/\s/g, "").length;
        shapes += countShapes(parts[k]);
        return { start: w.start, ...before };
      }),
      start: group[0].start,
      end: Math.min(last.until || last.end + HOLD, next),
      first: (from += group.length) - group.length,
      last: from - 1,
    };
  });
}

// The user corrected one word. Empty removes it; several words share its time by length.
function editWord(words, index, text) {
  const { start, end, ...rest } = words[index];
  const parts = text.split(/\s+/).filter(Boolean);
  const letters = parts.join("").length;
  let at = start;
  const replacement = parts.map((part) => {
    const from = at;
    at += ((end - start) * part.length) / letters;
    return { ...rest, text: part, start: from, end: at };
  });
  return [...words.slice(0, index), ...replacement, ...words.slice(index + 1)];
}

const ROOM = 0.05; // seconds that every word keeps
const shift = (w, by) => ({ ...w, start: w.start + by, end: w.end + by, ...(w.until && { until: w.until + by }) });

// Starts one word at another time; it still ends when it did, so a caption gets longer or shorter.
function setStart(words, index, seconds) {
  const word = words[index], before = words[index - 1], after = words[index + 1];
  const most = after ? after.start - ROOM : word.until ? word.until - ROOM : Infinity;
  const start = Math.max(before ? before.start + ROOM : 0, Math.min(seconds, most));
  if (Math.abs(start - word.start) < 0.001) return words;
  const result = [...words];
  result[index] = { ...word, start, end: Math.max(word.end, start + ROOM) };
  if (before) result[index - 1] = { ...before, end: Math.min(before.end, start) };
  return result;
}

// Keeps the caption that ends with this word on screen until another time.
function setEnd(words, index, seconds) {
  const word = words[index], after = words[index + 1];
  const until = Math.max(word.start + ROOM, Math.min(seconds, after ? after.start : Infinity));
  if (word.until && Math.abs(until - word.until) < 0.001) return words;
  const result = [...words];
  result[index] = { ...word, until };
  return result;
}

// Moves words[first..last] by some seconds, as far as the words around them leave room.
function moveWords(words, first, last, seconds) {
  const before = words[first - 1];
  const after = words[last + 1];
  const least = (before ? before.start + ROOM : 0) - words[first].start;
  const most = after ? after.start - ROOM - words[last].start : Infinity;
  const by = seconds < 0 ? Math.min(0, Math.max(seconds, least)) : Math.max(0, Math.min(seconds, most));
  if (!by) return words;
  const moved = words.slice(first, last + 1).map((w) => shift(w, by));
  const result = [...words.slice(0, first), ...moved, ...words.slice(last + 1)];
  // A word ends where the next one starts, at the latest.
  for (const i of [first - 1, last]) {
    if (i >= 0 && result[i + 1]) result[i] = { ...result[i], end: Math.min(result[i].end, result[i + 1].start) };
  }
  return result;
}

if (typeof module !== "undefined") module.exports = { makeCaptions, editWord, moveWords, setStart, setEnd };
