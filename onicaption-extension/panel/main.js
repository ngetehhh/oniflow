const { spawn } = require("child_process");
const { createHash } = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

const ROOT = path.dirname(path.dirname(decodeURIComponent(location.pathname).replace(/^\/(?=[A-Za-z]:)/, "")));
const HOME = path.join(os.homedir(), ".katapas");
const PYTHON = path.join(HOME, "venv", "Scripts", "python.exe");
const TRANSCRIPTS = path.join(HOME, "transcripts");
const { saveTranscript, loadTranscripts, sameProject, best, answers } = require(path.join(ROOT, "panel", "transcripts.js"));
const { addTimes, songTitle, pickSongs, searchSongs } = require(path.join(ROOT, "panel", "lyrics.js"));

const { openLog, command } = require(path.join(ROOT, "panel", "log.js"));

const LOG = path.join(HOME, "logs", "onicaption.log");
const log = openLog(LOG);
window.addEventListener("error", (e) => log(`PANEL ERROR ${e.error ? e.error.stack : e.message}`));
window.addEventListener("unhandledrejection", (e) => log(`PANEL ERROR ${(e.reason && e.reason.stack) || e.reason}`));

const $ = (id) => document.getElementById(id);
for (const [group, languages] of Object.entries(LANGUAGES)) {
  const options = Object.entries(languages).map(([code, name]) => new Option(name, code));
  const list = group ? document.createElement("optgroup") : $("language");
  if (group) $("language").append(Object.assign(list, { label: group }));
  list.append(...options);
}
let source = null; // the transcribed layer, from kpSource(), and how it was transcribed
let words = [];
let current = null; // number of the transcript on screen
let saved = loadTranscripts(TRANSCRIPTS);
let engine = null; // running transcription
let keep = null; // the sound being separated for: "vocals", "music" or "both"
let busy = false; // After Effects is working for the panel
let style = "none";
let strengths = {}; // in percent, of the styles where it was changed
let mode = "smart"; // the card used last
let page = "captions";
let styleGroup = Object.keys(STYLES)[0];

// Shows a message that goes away by itself: after the work it is about, and when there was time to read it.
function status(text, isError = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", isError);
  $("openLog").hidden = !isError;
  $("oni").classList.remove("glad", "sad");
  void $("oni").getBoundingClientRect(); // makes the animation start over
  $("oni").classList.add(isError ? "sad" : "glad");
  $("message").classList.toggle("shown", Boolean(text));
  clearTimeout(status.timer);
  const leave = () => {
    if (busy || engine) status.timer = setTimeout(leave, 1500);
    else $("message").classList.remove("shown");
  };
  status.timer = setTimeout(leave, isError ? 10000 : 2000 + 45 * text.length);
  if (isError) log(`SHOWN ${text}`);
}

function host(name, ...args) {
  const literal = args
    .map((a) => JSON.stringify(a))
    .join(",")
    .replace(/[\u007f-\uffff]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  return new Promise((resolve, reject) => {
    window.__adobe_cep__.evalScript(`${name}(${literal})`, (reply) => {
      let value;
      try {
        value = JSON.parse(reply);
      } catch (e) {
        log(`AFTER EFFECTS ${name}: ${reply}`);
        return reject(new Error("Unexpected reply from After Effects: " + reply));
      }
      if (value.error) {
        log(`AFTER EFFECTS ${name}, line ${value.line}: ${value.error}`);
        reject(new Error(value.error));
      }
      else resolve(value);
    });
  });
}

const choices = () => ({
  language: $("language").value,
  english: $("subtitles").value === "english",
  prompt: $("prompt").value.trim(),
});

// lyrics: the words, if they are known already
function transcribe(layer, { language, english, prompt }, lyrics) {
  const out = path.join(os.tmpdir(), `onicaption-${process.pid}-${Date.now()}.json`);
  const args = [
    path.join(ROOT, "engine", "transcribe.py"), layer.path, out,
    "--start", String(layer.start), "--duration", String(layer.duration),
    "--language", language, `--prompt=${prompt}`,
  ];
  if (english) args.push("--english");
  const pasted = `${out}.txt`;
  if (lyrics) {
    fs.writeFileSync(pasted, lyrics);
    args.push("--lyrics", pasted);
  }
  return runEngine(args)
    .then((done) => (done ? JSON.parse(fs.readFileSync(out, "utf8")) : null))
    .finally(() => {
      fs.unlink(out, () => {});
      if (lyrics) fs.unlink(pasted, () => {});
    });
}

function startPython(args) {
  const child = spawn(PYTHON, args, { windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" } });
  const begun = Date.now();
  let card = "", errors = "";
  child.stdout.on("data", (data) => (card = card || (/^INFO (.+)/m.exec(data) || [])[1]));
  child.stderr.on("data", (data) => (errors = (errors + data).slice(-6000)));
  child.on("error", (e) => log(`ENGINE did not start: ${e.message}`));
  child.on("close", (code, signal) => {
    const end = signal ? "canceled" : code ? `FAILED, code ${code}` : "done";
    log(`ENGINE ${command(args)}\n${end} after ${((Date.now() - begun) / 1000).toFixed(1)} s${card ? `, ${card}` : ""}${code ? `\n${errors}` : ""}`);
  });
  return child;
}

const NO_ENGINE = "Open Oniflow > Settings > Application > OniCaption to install or repair the engine.";
// What to tell the user when a Python program did not start (e: the error) or failed (what it wrote).
const notStarted = (e) => new Error(e.code === "ENOENT" ? NO_ENGINE : "Could not start the engine: " + e.message);
const noEngine = (errors) => /No Python at|No module named|No such file.*\.katapas/.test(errors);
const failed = (errors, otherwise) => new Error(noEngine(errors) ? NO_ENGINE : errors.trim().split("\n").pop() || otherwise);

// Runs one of the Python programs. Gives false if it was canceled.
function runEngine(args) {
  $("progress").value = 0;
  return new Promise((resolve, reject) => {
    let errors = "";
    engine = startPython(args);
    // Let After Effects and other programs go first.
    if (engine.pid) os.setPriority(engine.pid, os.constants.priority.PRIORITY_BELOW_NORMAL);
    engine.stdout.on("data", (data) => {
      const found = String(data).match(/PROGRESS (\d+)/g);
      if (found) $("progress").value = Number(found.pop().slice(9));
    });
    engine.stderr.on("data", (data) => (errors = (errors + data).slice(-4000)));
    engine.on("error", (e) => reject(notStarted(e)));
    engine.on("close", (code, signal) => {
      if (signal) resolve(false);
      else if (code === 0) resolve(true);
      else reject(failed(errors, `The engine failed (code ${code}).`));
    });
  });
}

const STEP = 0.05; // seconds an arrow key moves
let spans = []; // the words on screen
let lines = []; // {first, last, time}: the lines they are in
let shown = []; // the captions as After Effects has them
let told = new Set(); // the numbers of those that were surely sent, not only remembered
let past = []; // the words at each change, for Undo in After Effects
let track = null; // what the small timeline shows, see showTrack()

const captionsNow = (list = words) =>
  makeCaptions(list, Number(mode) || mode, { language: source.language, punctuation: $("punctuation").checked });

function showWords() {
  $("words").textContent = "";
  spans = [];
  lines = [];
  track = null;
  $("track").hidden = true;
  words.forEach((word, i) => {
    if (!i || word.segment !== words[i - 1].segment) lines.push({ first: i });
    lines[lines.length - 1].last = i;
  });
  $("words").append(...lines.map(showLine));
  showTimes();
}

const clock = (seconds, digits = 1) => {
  const unit = 10 ** digits;
  const all = Math.round(seconds * unit);
  return `${Math.floor(all / (60 * unit))}:${((all % (60 * unit)) / unit).toFixed(digits).padStart(3 + digits, "0")}`;
};

function showTimes() {
  for (const line of lines) line.time.textContent = clock(words[line.first].start);
  if (track) track.paint();
}

// The same words with other times.
function retime(changed) {
  if (changed === words) return status("The words next to it are in the way. Move those first.", true);
  words = changed;
  showTimes();
}

// Keeps the new times and shows them in After Effects.
async function commit() {
  save();
  while (busy) await new Promise((resolve) => setTimeout(resolve, 50));
  await run(async () => {
    const next = captionsNow();
    const moved = next
      .map((caption, k) => ({ ...caption, was: shown[k] && shown[k].start, before: shown[k] }))
      .filter(({ before, was, ...caption }) => !before || JSON.stringify(caption) !== JSON.stringify(before));
    if (!moved.length) return;
    const same = next.length === shown.length && moved.every((c) => c.text === c.before.text);
    if (!same && track) showTrack(track.word); // the words may be in other captions now
    if (!same || $("single").checked) return status("Click Create captions to see it.");
    const { count } = await host("kpRetime", source, moved.map(({ before, ...caption }) => caption), styleSettings());
    shown = next;
    past.push(words);
    for (const caption of moved) told.add(next.findIndex((c) => c.first === caption.first));
    if (count < moved.length) status("Some of these captions are not in the composition. Click Create captions.", true);
    else status("Changed in After Effects.");
  });
}

function showLine(line) {
  const { first, last } = line;
  const row = document.createElement("div");
  line.time = document.createElement("time");
  const text = document.createElement("p");
  text.append(
    ...words.slice(first, last + 1).flatMap((word, n) => {
      const i = first + n;
      const span = document.createElement("span");
      spans.push(span);
      span.textContent = word.text;
      span.contentEditable = "plaintext-only";
      span.spellcheck = false;
      span.onfocus = () => showTrack(i);
      span.onkeydown = (e) => {
        if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
          e.preventDefault(); // Alt + arrow would leave the page
          retime(setStart(words, i, words[i].start + (e.key === "ArrowLeft" ? -STEP : STEP)));
          return void commit();
        }
        if (e.key === "Escape") span.textContent = words[i].text;
        if (e.key !== "Enter" && e.key !== "Escape") return;
        e.preventDefault();
        span.blur();
      };
      span.onblur = () => {
        const text = span.textContent.trim();
        if (text === words[i].text) return;
        const count = words.length;
        words = editWord(words, i, text);
        save();
        status("Click Create captions to see it.");
        if (words.length === count) span.textContent = text;
        // The words after it get other numbers. Let a click that caused this blur land first.
        else setTimeout(() => {
          showWords();
          if (words.length) showTrack(Math.min(i, words.length - 1));
        }, 0);
      };
      return [span, document.createTextNode(" ")];
    })
  );
  row.append(line.time, text);
  return row;
}

// The small timeline: the caption that a word is in, its words and the sound around it. Everything in
// it can be dragged.
let zoom = 1;
function showTrack(i, whole = false) {
  const captions = captionsNow();
  const caption = captions.find((c) => c.first <= i && i <= c.last);
  const { first, last } = caption;
  const mine = () => captionsNow().find((c) => c.first === first) || caption;
  let lineEnd = last; // with Shift, everything up to here moves too
  while (words[lineEnd + 1] && words[lineEnd + 1].segment === words[last].segment) lineEnd++;

  $("track").hidden = false;
  const view = $("view"), strip = $("strip");
  const from = Math.max(0, caption.start - 1), to = caption.end + 1;
  const scale = (view.clientWidth / (to - from)) * zoom; // pixels for a second
  const width = Math.floor((to - from) * scale);
  // Showing the same caption again keeps the place.
  const same = track && track.first === first;
  strip.textContent = "";
  strip.style.width = `${width}px`;
  strip.classList.toggle("short", first === last);
  const wave = Object.assign(document.createElement("canvas"), { width, height: 56, title: "Click to play from here" });
  const line = Object.assign(document.createElement("i"), { hidden: true });
  strip.append(wave, line);

  const blocks = [];
  // times: gives {start, end}; move: gives the words after moving it, from the words before
  const block = (className, text, label, times, move, pick) => {
    const box = Object.assign(document.createElement("button"), { type: "button", className, textContent: text, title: text });
    box.setAttribute("aria-label", label);
    blocks.push({ box, times });
    box.onfocus = pick;
    box.onkeydown = (e) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      retime(move(words, e.key === "ArrowLeft" ? -STEP : STEP, e.shiftKey));
      void commit();
    };
    box.onpointerdown = (e) => {
      if (e.button) return;
      pick();
      drag(e, box, move);
    };
    strip.append(box);
    return box;
  };
  const drag = (down, box, move) => {
    const before = words;
    let far = 0;
    box.setPointerCapture(down.pointerId);
    box.classList.add("dragging");
    box.onpointermove = (e) => {
      far = e.clientX - down.clientX;
      words = Math.abs(far) < 3 ? before : move(before, far / scale, e.shiftKey);
      showTimes();
    };
    box.onpointerup = box.onpointercancel = (e) => {
      box.onpointermove = box.onpointerup = box.onpointercancel = null;
      box.classList.remove("dragging");
      if (e.type === "pointercancel") words = before;
      showTimes();
      if (words !== before) void commit().then(() => track && track.first === first && showTrack(track.word, track.whole));
      else if (Math.abs(far) > 3) status("The caption or word next to it is in the way. Move that first.", true);
    };
  };
  const edge = (side, set) => {
    const handle = Object.assign(document.createElement("span"), { className: side, title: "Drag to make it longer or shorter" });
    handle.onpointerdown = (e) => {
      if (e.button) return;
      e.stopPropagation(); // not the whole caption
      choose(first, true);
      drag(e, handle, set);
    };
    return handle;
  };

  for (const other of captions) {
    if (other.first === first || other.end <= from || other.start >= to) continue;
    const box = Object.assign(document.createElement("button"), { type: "button", className: "other", textContent: other.text, title: other.text });
    box.onclick = () => showTrack(other.first, true);
    blocks.push({ box, times: () => other });
    strip.append(box);
  }
  const moveWhole = (list, by, rest) => moveWords(list, first, rest ? lineEnd : last, by);
  const sentence = block("whole", caption.text, `Caption: ${caption.text}`, mine, moveWhole, () => choose(first, true));
  sentence.append(
    edge("left", (list, by) => setStart(list, first, list[first].start + by)),
    edge("right", (list, by) => setEnd(list, last, caption.end + by))
  );
  const moveWord = (n) => (list, by, rest) => moveWords(list, n, rest ? lineEnd : n, by);
  const own = [];
  for (let n = first; n <= last && first !== last; n++) {
    own[n] = block("word", words[n].text, `Word: ${words[n].text}`, () => words[n], moveWord(n), () => choose(n, false));
  }

  function choose(n, all) {
    Object.assign(track, { word: n, whole: all || first === last });
    sentence.classList.toggle("picked", track.whole);
    own.forEach((box, k) => box.classList.toggle("picked", !track.whole && k === n));
    spans.forEach((span, k) => {
      span.classList.toggle("caption", k >= first && k <= last);
      span.classList.toggle("picked", !track.whole && k === n);
    });
    track.paint();
  }
  track = {
    first, line, from,
    paint() {
      for (const { box, times } of blocks) {
        const { start, end } = times();
        box.style.left = `${(start - from) * scale}px`;
        box.style.width = `${Math.max(6, (end - start) * scale - 1)}px`;
      }
      const { text, start, end } = track.whole ? mine() : words[track.word];
      $("chosen").textContent = track.whole ? "Caption" : `“${text}”`;
      $("times").textContent = `${clock(start, 2)} – ${clock(end, 2)}`;
    },
    // Moves what was chosen so that it starts at a time.
    startAt(seconds) {
      const n = track.word;
      return track.whole ? moveWhole(words, seconds - words[first].start) : moveWord(n)(words, seconds - words[n].start);
    },
    // The line that runs along while it plays; null hides it.
    at(seconds) {
      line.hidden = seconds === null;
      if (seconds !== null) line.style.left = `${(seconds - from) * scale}px`;
      own.forEach((box, k) => {
        const next = own[k + 1] ? words[k + 1].start : Infinity;
        box.classList.toggle("now", seconds !== null && seconds >= words[k].start && seconds < next);
      });
    },
  };
  choose(i, whole);
  quiet();
  wave.onclick = (e) => hear(from + e.offsetX / scale, to);
  if (!same) view.scrollLeft = zoom > 1 ? (words[i].start - from) * scale - view.clientWidth / 3 : 0;
  const shownNow = track;
  draw(wave, from, scale, null);
  loadSound().then((file) => track === shownNow && draw(wave, from, scale, readSound(file, from, to)), (e) => status(e.message, true));
}

function draw(canvas, from, scale, sound) {
  const ink = canvas.getContext("2d"), { width, height } = canvas;
  ink.clearRect(0, 0, width, height);
  ink.fillStyle = "#322d3c";
  for (let second = Math.ceil(from); (second - from) * scale < width; second++) ink.fillRect((second - from) * scale, 0, 1, height);
  if (!sound) return;
  const { drawn, rate } = sound;
  const loudest = Math.max(1500, drawn.reduce((most, v) => Math.max(most, Math.abs(v)), 0));
  ink.fillStyle = "#8d84a0";
  for (let x = 0; x < width; x++) {
    let most = 0;
    for (let k = Math.floor((x / scale) * rate); k < ((x + 1) / scale) * rate && k < drawn.length; k++) most = Math.max(most, Math.abs(drawn[k]));
    const tall = Math.max(1, (most / loudest) * (height - 4));
    ink.fillRect(x, (height - tall) / 2, 1, tall);
  }
}

// The sound of the layer on screen as a WAV (engine/sound.py), made once.
const sounds = new Map();
function loadSound() {
  const voice = soundPlaces(source).map((place) => place.vocals).find((file) => modified(file) > modified(source.path));
  const { path: media, start, duration } = source;
  const key = JSON.stringify([media, source.modified, start, duration, voice && modified(voice)]);
  if (!sounds.has(key)) {
    const made = new Promise((resolve, reject) => {
      const out = path.join(os.tmpdir(), `onicaption-sound-${process.pid}-${Date.now()}.wav`);
      const args = [path.join(ROOT, "engine", "sound.py"), media, out, "--start", String(start), "--duration", String(duration)];
      const child = startPython(voice ? [...args, "--voice", voice] : args);
      let errors = "";
      child.stderr.on("data", (data) => (errors += data));
      child.on("error", (e) => reject(notStarted(e)));
      child.on("close", (code) => (code === 0 ? resolve(out) : reject(new Error(noEngine(errors) ? NO_ENGINE : "The sound of this file could not be read."))));
    });
    made.catch(() => sounds.delete(key)); // try again next time
    sounds.set(key, made);
  }
  return sounds.get(key);
}

// One part of that WAV, in seconds of the original file.
function readSound(file, from, to) {
  const rate = 22050, frame = 4, head = 44;
  const first = Math.round((from - source.start) * rate), count = Math.round((to - from) * rate);
  const skip = Math.max(0, -first); // the part before the layer's sound is silent
  const bytes = new Uint8Array(count * frame);
  const open = fs.openSync(file, "r");
  try {
    if (skip < count) fs.readSync(open, bytes, skip * frame, (count - skip) * frame, head + (first + skip) * frame);
  } finally {
    fs.closeSync(open);
  }
  const both = new Int16Array(bytes.buffer);
  return { rate, heard: both.filter((v, k) => k % 2 === 0), drawn: both.filter((v, k) => k % 2 === 1) };
}

let speaker = null;
let playing = null;
function quiet() {
  if (!playing) return;
  playing.onended = null;
  playing.stop();
  playing = null;
  $("play").textContent = "▶ Play";
  if (track) track.at(null);
}
async function hear(from, to) {
  quiet();
  const shownNow = track;
  let sound;
  try {
    sound = readSound(await loadSound(), from, to);
  } catch (e) {
    return status(e.message, true);
  }
  if (track !== shownNow) return;
  quiet(); // a second click while the sound was being read
  speaker = speaker || new AudioContext();
  await speaker.resume();
  const buffer = speaker.createBuffer(1, sound.heard.length, sound.rate);
  buffer.copyToChannel(Float32Array.from(sound.heard, (v) => v / 32768), 0);
  const mine = (playing = speaker.createBufferSource());
  mine.buffer = buffer;
  mine.connect(speaker.destination);
  mine.onended = quiet;
  const began = speaker.currentTime;
  mine.start();
  $("play").textContent = "■ Stop";
  const step = () => {
    if (playing !== mine) return;
    track.at(from + speaker.currentTime - began);
    requestAnimationFrame(step);
  };
  step();
}
$("play").onclick = () => {
  if (playing) return quiet();
  const caption = captionsNow().find((c) => c.first === track.first);
  hear(Math.max(0, caption.start - 0.3), caption.end + 0.3);
};
$("here").onclick = () =>
  run(async () => {
    const { seconds } = await host("kpPlayhead", source, null);
    retime(track.startAt(seconds));
    void commit().then(() => track && showTrack(track.word, track.whole)); // waits until this is done
  });
$("go").onclick = () => run(() => host("kpPlayhead", source, words[track.word].start));
for (const [id, by] of [["closer", 1.6], ["wider", 1 / 1.6]]) {
  $(id).onclick = () => {
    zoom = Math.max(1, Math.min(7, zoom * by));
    const { word, whole } = track;
    track = null; // show the chosen word again
    showTrack(word, whole);
  };
}

// Follows the timeline: a caption selected there is shown here, and one moved there keeps its time.
let selected = null; // number of the layer
let looking = false;
const NEAR = 0.04; // seconds, about a frame
async function look() {
  if (looking || busy || document.hidden) return;
  looking = true;
  try {
    const now = await host("kpProject");
    if (busy) return;
    if (!sameProject(project, now, Object.keys(kept.settings))) return void startProject(now);
    if (now.file !== project.file || now.items !== project.items) {
      project = now;
      saveSettings();
    }
    if (page === "audio" && !engine) {
      const layer = await host("kpClip");
      if (!busy && !engine) showClip(layer);
    }
    if (engine || page !== "captions" || !saved.length) return;
    const layer = await host("kpSelected", source);
    if (busy || engine) return;
    if (!layer.id) return void (selected = null);
    if (!source || layer.path !== source.path) {
      const found = best(saved.filter(({ source: s }) => s.path === layer.path && s.modified === modified(s.path)), current);
      if (!found) return;
      open(found);
    }
    const captions = captionsNow();
    const near = (c) => Math.abs(c.start - layer.placed);
    let caption = captions.filter((c) => c.text === layer.text).sort((a, b) => near(a) - near(b))[0];
    // Undone in After Effects counts as moved there too.
    const k = captions.indexOf(caption), was = shown[k];
    const undone = told.has(k) && was && was.text === layer.text && !fits(was, layer);
    if (caption && !playing && undone && !layer.moved) undo(k, layer);
    else if (caption && !playing && layer.moved) adopt(caption, layer);
    // Made with another mode or other words: the one at that time.
    if (!caption) caption = captions.filter((c) => c.start < layer.end).pop() || captions[0];
    if (!caption || layer.id === selected) return;
    selected = layer.id;
    $("result").open = true;
    showTrack(caption.first, true);
    const list = $("words"), span = spans[caption.first]; // only the list, then the page
    list.scrollTop += span.getBoundingClientRect().top - list.getBoundingClientRect().top - 40;
    $("track").scrollIntoView({ block: "nearest" });
  } catch (e) {
    // After Effects is busy, or has no composition open: the next look may work.
  } finally {
    looking = false;
  }
}
setInterval(look, 400);

const fits = (caption, layer) => Math.abs(caption.start - layer.start) < NEAR && Math.abs(caption.end - layer.end) < NEAR;

// The user moved or trimmed the layer.
function adopt({ first, last }, layer) {
  const from = layer.start - layer.placed, to = layer.end - layer.placedEnd;
  let changed = words;
  if (Math.abs(from - to) < NEAR) changed = moveWords(words, first, last, layer.start - words[first].start);
  else if (Math.abs(from) > NEAR) changed = setStart(words, first, layer.start);
  const end = captionsNow(changed).find((c) => c.first === first).end;
  if (Math.abs(end - layer.end) > NEAR) changed = setEnd(changed, last, layer.end);
  take(changed, first, layer);
}

// A change from here was undone in After Effects: the words of that time come back.
function undo(k, layer) {
  const before = past.slice().reverse().find((list) => list.length === words.length && captionsNow(list)[k] && fits(captionsNow(list)[k], layer));
  if (!before) return;
  const { first, last } = captionsNow()[k];
  take(words.map((word, i) => (i >= first && i <= last ? before[i] : word)), first, layer);
}

function take(changed, first, layer) {
  if (changed === words) return;
  retime(changed);
  save();
  shown = captionsNow(); // After Effects has it already
  past.push(words);
  showTrack(first, true);
  status(`Took the time of “${layer.text}” from the timeline.`);
}

function open(transcript) {
  ({ id: current, source, words } = transcript);
  quiet();
  showWords();
  shown = captionsNow();
  told = new Set();
  past = [words];
  $("result").hidden = false;
  if (!source.choices) return;
  // The choices it was made with, so Create captions uses these words again.
  $("language").value = source.choices.language;
  $("subtitles").value = source.choices.english ? "english" : "same";
  $("prompt").value = source.choices.prompt;
}

function save() {
  try {
    saveTranscript(TRANSCRIPTS, current, { source, words });
  } catch (e) {
    status("The transcript could not be saved: " + e.message, true);
  }
  saved = loadTranscripts(TRANSCRIPTS);
}

function modified(file) {
  try {
    return fs.statSync(file).mtimeMs;
  } catch (e) {
    return null;
  }
}

// The transcripts of this layer, made from the file as it is now.
function savedFor(layer) {
  const time = modified(layer.path);
  return saved.filter(({ source: s }) =>
    s.path === layer.path && s.modified === time &&
    s.start < layer.start + 0.05 && s.start + s.duration > layer.start + layer.duration - 0.05);
}

// With no words on screen yet, shows the latest transcript of a file in the open composition.
function restore() {
  if (!project || current || engine || busy || !saved.length) return;
  run(async () => {
    const { paths } = await host("kpPaths");
    const found = best(saved.filter(({ source: s }) => paths.includes(s.path) && s.modified === modified(s.path)), current);
    if (!found) return;
    open(found);
    status(`Your words of "${source.name}" are back.`);
  });
}

function showButtons() {
  for (const button of document.querySelectorAll("#modes button")) {
    button.disabled = busy || Boolean(engine);
  }
  for (const button of document.querySelectorAll("#sounds button")) {
    button.disabled = busy || Boolean(engine);
    button.classList.toggle("working", Boolean(engine) && button.dataset.keep === keep);
  }
  for (const id of ["apply", "again", "useLyrics", "findLyrics", "addReverb", "removeReverb"]) $(id).disabled = busy || Boolean(engine);
  $("delete").disabled = busy;
  $("progress").hidden = $("cancel").hidden = !engine;
  $("oni").classList.toggle("busy", Boolean(engine));
}

async function run(work) {
  if (busy) return;
  busy = true;
  showButtons();
  try {
    await work();
  } catch (e) {
    status(e.message, true);
  } finally {
    busy = false;
    showButtons();
    if (changes.size) update();
  }
}

const layers = (count) => `${count} caption layer${count === 1 ? "" : "s"}`;

async function listen(layer, lyrics, again) {
  keep = null;
  status(`Listening to "${layer.name}"...`);
  const made = { choices: choices(), modified: modified(layer.path), lyrics, again };
  try {
    const transcription = transcribe(layer, made.choices, lyrics);
    showButtons();
    const result = await transcription;
    if (!result) return status("Canceled.");
    if (!result.words.length) throw new Error("No speech was found in this layer.");
    open({ id: Date.now(), source: { ...layer, ...made, language: result.language }, words: result.words });
    save();
  } catch (e) {
    return status(e.message, true);
  } finally {
    engine = null;
    showButtons();
  }
  while (busy) await new Promise((resolve) => setTimeout(resolve, 50)); // a style is being applied
  run(async () => {
    await create(layer);
    if (!lyrics) status(`${$("status").textContent} Wrong words? Try “Use lyrics or a script”.`);
  });
}

// layer: where the words are heard now; it may have moved since it was transcribed
async function create(layer) {
  status("Creating captions...");
  changes.clear(); // the new captions get all settings
  const { startTime, inPoint } = layer || source;
  const captions = captionsNow();
  const made = await host("kpCreate", { ...source, startTime, inPoint }, captions, $("single").checked, styleSettings());
  shown = captions;
  told = new Set(captions.keys());
  past = [words];
  selected = null; // the layers are new
  if (track) showTrack(track.word, track.whole);
  status($("single").checked ? `${made.count} captions created in one layer.` : `${layers(made.count)} created.`);
}

for (const button of document.querySelectorAll("#modes button")) {
  button.onclick = () => {
    mode = button.dataset.mode;
    turn = 0;
    showLive();
    saveSettings();
    showSettings();
    if (!current) return;
    const word = track ? track.word : 0;
    showWords();
    showTrack(word, true);
    status("Click Create captions to see it.");
  };
}
$("apply").onclick = () =>
  run(async () => {
    let layer;
    try {
      layer = await host("kpSource");
    } catch (e) {
      if (!current) throw e;
      return create(); // a caption is selected: the sound on screen is meant
    }
    const known = savedFor(layer);
    const found = best(known.filter((one) => answers(one, choices())), current);
    // Lyrics given before, now wanted in the other language. Not awaited: styles can be changed meanwhile.
    const given = known.find((one) => one.source.lyrics);
    if (!found) return void listen(layer, given && given.source.lyrics);
    if (found.id !== current) open(found);
    await create(layer);
  });
$("again").onclick = () => run(async () => void listen(await host("kpSource"), undefined, true));
$("useLyrics").onclick = () =>
  run(async () => {
    const lyrics = $("lyrics").value.trim();
    if (!lyrics) return status("Paste the words first.", true);
    void listen(await host("kpSource"), addTimes(lyrics, timed));
  });
// Python asks the site: After Effects itself may be kept off the internet.
function askSite(text) {
  return new Promise((resolve, reject) => {
    const child = startPython([path.join(ROOT, "engine", "find_lyrics.py"), text]);
    let answer = "", errors = "";
    child.stdout.on("data", (data) => (answer += data)); // plain ASCII
    child.stderr.on("data", (data) => (errors += data));
    child.on("error", (e) => reject(notStarted(e)));
    child.on("close", (code) => {
      if (code) return reject(failed(errors, "The lyrics search failed."));
      try {
        resolve(JSON.parse(answer));
      } catch (e) {
        reject(new Error("The lyrics site gave an unknown answer. Try again later, or paste the lyrics."));
      }
    });
  });
}

let timed = ""; // the chosen song with a time for each line, as a guide for the engine
let guessed = ""; // the song name that came from a file
$("find").onsubmit = (event) => {
  event.preventDefault();
  run(async () => {
    const layer = await host("kpSource").catch(() => null); // lyrics can be found without it too
    // Empty, or still the name of a layer looked up before: take it from this layer.
    if (layer && ["", guessed].includes($("song").value.trim())) {
      $("song").value = guessed = songTitle(path.basename(layer.path));
    }
    const wanted = $("song").value.trim();
    if (!wanted) return status("Type the name of the song first.", true);
    status(`Looking for "${wanted}"...`);
    $("songs").textContent = "";
    const songs = pickSongs(await searchSongs(wanted, askSite), layer ? layer.duration : 0);
    if (!songs.length) return status("No lyrics were found. Try only the song's name and the artist.", true);
    $("songs").append(...songs.map((song) => {
      const button = document.createElement("button");
      button.type = "button";
      const title = document.createElement("b");
      title.textContent = song.title;
      button.append(title, `${song.artist} · ${clock(song.duration).split(".")[0]}${song.timed ? " · timed" : ""}`);
      button.onclick = () => {
        $("lyrics").value = song.lyrics;
        timed = song.timed;
        for (const other of $("songs").children) other.setAttribute("aria-pressed", String(other === button));
        status("Found it. Now click Create from this text.");
      };
      return button;
    }));
    status("Choose the right song.");
  });
};
$("cancel").onclick = () => engine && engine.kill();

const SOUNDS = "OniCaption audio";
let soundFolder = localStorage.getItem("onicaption-sounds"); // the one the user chose, for all projects

// Where the separated sound of a layer can be: in the chosen folder, next to its file, or in Documents
// if that place is read-only.
function soundPlaces(layer) {
  const name = `${path.basename(layer.path)} ${layer.start.toFixed(1)}-${(layer.start + layer.duration).toFixed(1)}s`;
  // v2: made by the second separator. The files of the first one stay as they are, projects use them.
  const files = (folder, name) =>
    ({ folder, vocals: path.join(folder, `${name} vocals v2.wav`), music: path.join(folder, `${name} music v2.wav`), whole: path.join(folder, `${name}.wav`) });
  const places = [path.dirname(layer.path), path.join(os.homedir(), "Documents")]
    .map((place) => files(path.basename(place) === SOUNDS ? place : path.join(place, SOUNDS), name));
  if (!soundFolder) return places;
  // Files of the same name from different folders meet there.
  const origin = createHash("md5").update(path.dirname(layer.path).toLowerCase()).digest("hex").slice(0, 6);
  return [files(soundFolder, `${name} ${origin}`), ...places];
}

function soundFiles(layer) {
  const places = soundPlaces(layer);
  for (const { folder, ...files } of soundFolder ? places.slice(0, 1) : places) {
    try {
      fs.mkdirSync(folder, { recursive: true });
      fs.accessSync(folder, fs.constants.W_OK);
      return files;
    } catch (e) {
      // try the next one
    }
  }
  if (soundFolder) throw new Error(`The sound could not be saved in ${soundFolder}. Change the folder below.`);
  throw new Error("The separated sound could not be saved next to your file or in Documents.");
}

// Runs the engine's programs in turn, then puts the sound in the composition.
async function makeSound(layer, files, jobs, done) {
  try {
    for (const [text, program, ...args] of jobs) {
      status(text);
      const running = runEngine([path.join(ROOT, "engine", program), ...args]);
      showButtons();
      if (!(await running)) return status("Canceled.");
    }
  } catch (e) {
    return status(e.message, true);
  } finally {
    engine = null;
    showButtons();
  }
  while (busy) await new Promise((resolve) => setTimeout(resolve, 50));
  await run(() => useSound(layer, files, true, done));
}

async function useSound(layer, files, fresh, done) {
  await host("kpUseSound", layer, files, fresh);
  status(done);
}

// Changes what is heard of a layer. heard: how much reverb each part has, such as {vocals: 70, music: 0};
// "whole" is the sound without separating.
async function changeSound(layer, heard, done) {
  const places = soundFiles(layer);
  const range = ["--start", String(layer.start), "--duration", String(layer.duration)];
  const files = {}, jobs = [];
  const separate = !("whole" in heard) && ![places.vocals, places.music].every((file) => modified(file) > modified(layer.path));
  if (separate) jobs.push([`Separating "${layer.name}"...`, "split.py", layer.path, places.vocals, places.music, ...range]);
  for (const [part, amount] of Object.entries(heard)) {
    const whole = part === "whole";
    if (amount) {
      const from = whole ? layer.path : places[part];
      files[part] = places[part].replace(/\.wav$/, ` reverb ${amount}.wav`);
      if (separate || !(modified(files[part]) > modified(from))) {
        jobs.push(["Adding reverb...", "reverb.py", from, files[part], "--amount", String(amount), ...(whole ? range : [])]);
      }
    } else if (!whole) files[part] = places[part];
  }
  if (!jobs.length) return useSound(layer, files, false, done);
  void makeSound(layer, files, jobs, done); // not awaited, like listen()
}

const SEPARATED = {
  vocals: [{ vocals: 0 }, "Now you hear only the vocals."],
  music: [{ music: 0 }, "Now you hear only the music."],
  both: [{ vocals: 0, music: 0 }, "Vocals and music are on their own layers."],
};
for (const button of document.querySelectorAll("#sounds button")) {
  button.onclick = () =>
    run(async () => {
      keep = button.dataset.keep;
      await changeSound(await host("kpSource", true), ...SEPARATED[keep]);
    });
}

// What is heard of a layer now, as changeSound() takes it, and the part that reverb goes on: the one of the
// selected layer, or else the vocals.
function soundNow(layer) {
  const heard = {};
  const read = (file) => /(?: (vocals|music)(?: v\d+)?)?(?: reverb (\d+))?\.wav$/.exec(file) || [];
  for (const file of layer.sounds) heard[read(file)[1] || "whole"] = Number(read(file)[2] || 0);
  if (!layer.sounds.length) heard.whole = 0;
  const chosen = layer.sounds.includes(layer.chosen) && read(layer.chosen)[1];
  return { heard, part: chosen || ("vocals" in heard ? "vocals" : Object.keys(heard)[0]) };
}

function setReverb(amount, done) {
  return run(async () => {
    keep = null;
    const layer = await host("kpSource", true);
    const { heard, part } = soundNow(layer);
    await changeSound(layer, { ...heard, [part]: amount }, done);
  });
}
$("addReverb").onclick = () => setReverb(number("reverbAmount"), "Reverb added.");
$("removeReverb").onclick = () => setReverb(0, "Reverb removed.");

// Shows the reverb of the selected clip. The slider goes to it when another clip is selected.
let clip = "";
function showClip(layer) {
  const { heard, part } = layer.path ? soundNow(layer) : { heard: {} };
  const amount = heard[part] || 0;
  const now = JSON.stringify([layer.path, layer.startTime, part, amount]);
  if (now === clip) return;
  clip = now;
  $("clipName").textContent = layer.path ? layer.name : "No clip selected";
  $("clipReverb").textContent = !layer.path ? "" : amount ? `${{ vocals: "Vocals ", music: "Music ", whole: "Reverb " }[part]}${amount}%` : "No reverb";
  $("clipReverb").classList.toggle("on", amount > 0);
  $("addReverb").textContent = amount ? "Update" : "Add reverb";
  $("removeReverb").hidden = !amount;
  if (!layer.path) return;
  $("reverbAmount").value = amount || $("reverbAmount").defaultValue;
  showSettings();
}

$("openSounds").onclick = () =>
  run(async () => {
    const layer = await host("kpSource", true).catch((e) => {
      if (!soundFolder) throw e; // it is known without a layer
    });
    const separated = layer && / \d+\.\d-\d+\.\ds( \w{6})?( (vocals|music)( v\d+)?)?( reverb \d+)?\.wav$/.test(layer.path);
    const folders = separated ? [path.dirname(layer.path)] : layer ? soundPlaces(layer).map((place) => place.folder) : [soundFolder];
    const folder = folders.find((f) => fs.existsSync(f));
    if (!folder) return status("There are no separated sounds of this layer yet. Choose Vocals, Music or Both first.", true);
    spawn("explorer.exe", [folder]);
    status("");
  });

function showSoundFolder() {
  $("soundFolder").textContent = soundFolder || `${SOUNDS}, next to your file`;
  $("resetSounds").hidden = !soundFolder;
}
showSoundFolder();
$("pickSounds").onclick = () =>
  run(async () => {
    const { path: chosen } = await host("kpPickFolder", soundFolder || "");
    if (!chosen) return;
    localStorage.setItem("onicaption-sounds", (soundFolder = chosen));
    showSoundFolder();
    status("New sound files go there. Files made before stay where they are.");
  });
$("resetSounds").onclick = () => {
  localStorage.removeItem("onicaption-sounds");
  soundFolder = null;
  showSoundFolder();
  status("New sound files are saved next to your file again.");
};

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

const number = (id) => Number($(id).value);

function styleSettings() {
  return {
    name: style,
    strength: strengths[style] === undefined ? 100 : strengths[style],
    color: rgb($("color").value),
    fadeIn: $("fadeIn").checked && number("fadeInTime"),
    fadeOut: $("fadeOut").checked && number("fadeOutTime"),
    shadow: $("shadow").checked,
    layout: { size: number("size"), x: number("x"), y: number("y") },
    background: $("background").checked && {
      color: rgb($("backgroundColor").value),
      width: number("backgroundWidth"),
      height: number("backgroundHeight"),
      corners: number("backgroundCorners"),
      size: number("size"),
    },
  };
}

function showSettings() {
  document.documentElement.style.setProperty("--accent", $("color").value);
  for (const button of document.querySelectorAll("#styles button")) {
    button.setAttribute("aria-pressed", String(button.dataset.style === style));
  }
  for (const button of document.querySelectorAll("#modes button")) {
    button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  }
  $("modes").style.setProperty("--at", [...$("modes").children].findIndex((button) => button.dataset.mode === mode));
  document.querySelector("nav").style.setProperty("--at", [...document.querySelectorAll("nav button")].findIndex((button) => button.dataset.page === page));
  for (const button of document.querySelectorAll("nav button")) {
    button.setAttribute("aria-pressed", String(button.dataset.page === page));
    $(button.dataset.page).hidden = button.dataset.page !== page;
  }
  for (const button of document.querySelectorAll("#groups button")) {
    button.setAttribute("aria-pressed", String(button.textContent === styleGroup));
  }
  for (const grid of document.querySelectorAll("#styles .grid")) grid.hidden = grid.dataset.group !== styleGroup;
  $("strength").value = styleSettings().strength;
  $("strength").disabled = STEADY.includes(style);
  for (const extra of ["fadeIn", "fadeOut", "background"]) $(`${extra}Look`).hidden = !$(extra).checked;
  for (const range of document.querySelectorAll("[type=range]")) {
    range.nextElementSibling.textContent = range.value + (range.dataset.unit || "%");
    range.style.setProperty("--fill", `${((range.value - range.min) / (range.max - range.min)) * 100}%`);
  }
  // The more reverb, the longer it stays.
  for (const [i, bar] of [...$("echo").children].entries()) {
    bar.style.height = `${Math.max(8, 100 * Math.exp((-i * 9) / number("reverbAmount")))}%`;
    bar.style.animationDelay = `${i * 45}ms`;
  }
  showStage();
}

// The small picture in Adjust: roughly what the captions will look like.
let picture = { width: 1920, height: 1080 };
function showStage() {
  const room = Math.min(360, document.documentElement.clientWidth - 24);
  const scale = Math.min(room / picture.width, 150 / picture.height);
  const look = styleSettings(), text = $("sample"), box = look.background;
  const size = Math.min(picture.width, picture.height) * 0.075 * (look.layout.size / 100) * scale;
  $("stage").style.width = `${picture.width * scale}px`;
  $("stage").style.height = `${picture.height * scale}px`;
  $("stage").classList.toggle("middleX", look.layout.x === 50);
  $("stage").classList.toggle("middleY", look.layout.y === 50);
  document.querySelector(".hint").textContent =
    look.layout.x === 50 && look.layout.y === 50 ? "Exactly in the middle." : "Drag the text to place it.";
  text.textContent = words.slice(0, 3).map((word) => word.text).join(" ") || "Your caption";
  text.style.left = `${look.layout.x}%`;
  text.style.top = `${look.layout.y}%`;
  text.style.fontSize = `${size}px`;
  text.style.textShadow = look.shadow ? "0 1px 2px #000" : "none";
  text.style.background = box ? $("backgroundColor").value : "none";
  text.style.padding = box ? `${(size * box.height) / 100}px ${(size * box.width) / 100}px` : 0;
  text.style.borderRadius = box ? `${(text.offsetHeight / 2) * (box.corners / 100)}px` : 0;
}

$("sample").onpointerdown = (down) => {
  const text = $("sample"), frame = $("stage").getBoundingClientRect(), from = { x: number("x"), y: number("y") };
  const moved = (now, axis, start, length) => Math.round(Math.max(0, Math.min(100, from[axis] + ((now - start) / length) * 100)));
  text.setPointerCapture(down.pointerId);
  $("stage").classList.add("dragging");
  text.onpointermove = (e) => {
    const x = moved(e.clientX, "x", down.clientX, frame.width);
    const y = moved(e.clientY, "y", down.clientY, frame.height);
    $("x").value = Math.abs(x - 50) < 3 ? 50 : x; // the middle is easy to hit
    $("y").value = Math.abs(y - 50) < 3 ? 50 : y;
    showSettings();
  };
  text.onpointerup = text.onpointercancel = () => {
    text.onpointermove = text.onpointerup = text.onpointercancel = null;
    $("stage").classList.remove("dragging");
    if (number("x") !== from.x || number("y") !== from.y) change("layout");
  };
};
window.addEventListener("resize", showStage);

// Captions that already exist change at once; otherwise the settings wait for the next ones.
const changes = new Set(); // what After Effects does not know yet: "style", "layout", "background"
function update() {
  run(async () => {
    const what = {};
    for (const change of changes) what[change] = true;
    changes.clear();
    const { count, single, others } = await host("kpUpdate", styleSettings(), what, source);
    if (engine) return; // keep showing what is being transcribed
    if (!count && others) status("Set for the next captions. To change existing ones, select their audio or video layer.");
    else if (!count) status("Set for the next captions.");
    else if (single && what.style) status("Captions updated. In one layer they have no styles or fades.");
    else status(`${layers(count)} updated.`);
  });
}

function change(what) {
  showSettings();
  saveSettings();
  changes.add(what);
  update();
}

const inputs = [...document.querySelectorAll("input:not(#song), select")];
const DEFAULTS = { size: 100, x: 50, y: 50 };
const NORMAL = {
  style, strengths, mode,
  inputs: inputs.map((input) => [input.id, input.type === "checkbox" ? input.checked : input.value]),
};
const HELLO = $("status").textContent;

// Every project has its own settings; a new one starts with the normal ones.
let kept = { last: null, settings: {} }; // last: the project that was open; settings: by file, "" without one
try {
  const read = JSON.parse(localStorage.getItem("onicaption"));
  if (read && read.settings) kept = read;
} catch (e) {
  // start afresh
}
let project = kept.last;

function saveSettings() {
  if (!project) return;
  const values = inputs.map((input) => [input.id, input.type === "checkbox" ? input.checked : input.value]);
  kept.last = project;
  kept.settings[project.file || ""] = { style, strengths, mode, inputs: values };
  localStorage.setItem("onicaption", JSON.stringify(kept));
}

// Another project was opened: nothing of the one before stays on screen.
function startProject(now) {
  project = now;
  if (engine) engine.kill();
  quiet();
  source = current = selected = keep = null;
  words = shown = past = [];
  told = new Set();
  changes.clear();
  showWords();
  $("result").hidden = true;
  $("song").value = $("lyrics").value = $("songs").textContent = timed = guessed = "";
  picture = { width: 1920, height: 1080 };
  if (!now.file) delete kept.settings[""];
  loadSettings(kept.settings[now.file || ""] || NORMAL);
  saveSettings();
  showSettings();
  status(HELLO);
  restore();
}

function loadSettings(from) {
  mode = from.mode;
  strengths = { ...from.strengths };
  for (const [id, value] of [...NORMAL.inputs, ...from.inputs]) { // older settings lack newer inputs
    if (!$(id)) continue;
    if ($(id).type === "checkbox") $(id).checked = value;
    else $(id).value = value;
  }
  for (const [group, styles] of Object.entries(STYLES)) {
    if (!styles.some(([name]) => name === from.style)) continue;
    style = from.style;
    styleGroup = group;
  }
}

const SAMPLE = "Your text"; // in the previews
function preview(sample) {
  const text = document.createElement("b");
  // Separate letters, so the styles can move them one by one.
  for (const [i, letter] of [...sample].entries()) {
    const span = document.createElement("i");
    span.textContent = letter;
    span.style.setProperty("--i", i);
    span.style.setProperty("--w", sample.slice(0, i).split(" ").length - 1);
    text.append(span);
  }
  const box = document.createElement("span");
  box.className = "preview";
  box.setAttribute("aria-hidden", "true");
  box.append(text);
  return box;
}
for (const [group, styles] of Object.entries(STYLES)) {
  const tab = document.createElement("button");
  tab.textContent = group;
  tab.onclick = () => {
    styleGroup = group;
    showSettings();
  };
  $("groups").append(tab);

  const grid = document.createElement("div");
  grid.className = "grid";
  grid.dataset.group = group;
  for (const [name, label] of styles) {
    const button = document.createElement("button");
    button.dataset.style = name;
    const box = preview(SAMPLE);
    button.append(box, label);
    button.onclick = () => {
      style = name;
      change("style");
    };
    grid.append(button);
  }
  $("styles").append(grid);
}

for (const input of inputs) input.onchange = saveSettings;
for (const id of ["color", "fadeIn", "fadeInTime", "fadeOut", "fadeOutTime", "shadow"]) $(id).onchange = () => change("style");
for (const id of ["size", "x", "y"]) $(id).onchange = () => change("layout");
for (const id of ["background", "backgroundColor", "backgroundWidth", "backgroundHeight", "backgroundCorners"]) {
  $(id).onchange = () => change("background");
}
for (const range of document.querySelectorAll("[type=range]")) range.oninput = showSettings;
$("strength").oninput = () => {
  strengths[style] = number("strength");
  showSettings();
};
$("strength").onchange = () => change("style");
$("reset").onclick = () => {
  for (const id in DEFAULTS) $(id).value = DEFAULTS[id];
  change("layout");
};
for (const button of document.querySelectorAll("nav button")) {
  button.onclick = () => {
    page = button.dataset.page;
    showSettings();
    scrollTo(0, 0);
    play();
    if (page === "adjust") run(async () => {
      const found = await host("kpPicture");
      if (found.width) picture = found;
      showStage();
    });
  };
}

// The previews of styles that enter play again and again; the other ones never stop (style.css).
const calm = matchMedia("(prefers-reduced-motion: reduce)");
function play() {
  if (page !== "stylesPage" || document.hidden || calm.matches) return;
  $("styles").classList.remove("play");
  void $("styles").offsetWidth; // makes the animations start over
  $("styles").classList.add("play");
  const letters = [...document.querySelectorAll("[data-style=scramble] i")];
  for (let step = 0; step <= 12; step++) {
    setTimeout(() => letters.forEach((span, i) => {
      const done = i < step * 0.75 || SAMPLE[i] === " ";
      span.textContent = done ? SAMPLE[i] : SAMPLE.replace(" ", "")[Math.floor(Math.random() * (SAMPLE.length - 1))];
    }), step * 60);
  }
}
setInterval(play, 2200);

// The picture on the first page shows the captions as they will be: how many words at a time, in which style.
const DEMO = "Say it out loud and watch every word land right on the beat.".split(" ")
  .map((text, i) => ({ text, start: i * 0.38, end: i * 0.38 + 0.34, segment: 0 }));
let turn = 0;
function showLive() {
  const list = makeCaptions(DEMO, Number(mode) || mode, { language: "en", punctuation: $("punctuation").checked });
  const one = list[turn++ % list.length];
  if (page === "captions" && !document.hidden) {
    const box = preview(one.text);
    box.dataset.style = style;
    $("live").className = calm.matches ? "" : "play";
    $("live").textContent = "";
    $("live").append(box);
  }
  clearTimeout(showLive.timer);
  showLive.timer = setTimeout(showLive, calm.matches ? 3000 : Math.max(650, (one.end - one.start) * 1000 + 250));
}
showLive();

$("message").onclick = () => !engine && $("message").classList.remove("shown");
$("openLog").onclick = () => spawn("explorer.exe", [path.dirname(LOG)]);
try {
  const [, version] = /ExtensionBundleVersion="([^"]+)"/.exec(fs.readFileSync(path.join(ROOT, "CSXS", "manifest.xml"), "utf8"));
  const { appVersion } = JSON.parse(window.__adobe_cep__.getHostEnvironment());
  log(`START OniCaption ${version}, After Effects ${appVersion}, Windows ${os.release()}, ${Math.round(os.totalmem() / 2 ** 30)} GB memory`);
} catch (e) {
  log(`START, ${e.message}`);
}

if (project) loadSettings(kept.settings[project.file || ""] || NORMAL);
showSettings();
showButtons();
status(HELLO);
look().then(restore);
// After Effects may open the panel before the project.
document.documentElement.addEventListener("mouseenter", restore);

$("delete").onclick = () =>
  run(async () => {
    const { count } = await host("kpDelete");
    status(count ? `${layers(count)} deleted. Press Ctrl+Z to undo.` : "There are no captions in this composition.");
  });

window.addEventListener("unload", () => {
  if (engine) engine.kill();
  for (const made of sounds.values()) made.then((file) => fs.unlinkSync(file), () => {});
});
