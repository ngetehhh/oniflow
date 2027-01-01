// Saved transcripts: one JSON file each, {source, words}, named after the time it was made.
const fs = require("fs");
const path = require("path");
const KEEP = 50;

const fileOf = (folder, id) => path.join(folder, `${id}.json`);

function saveTranscript(folder, id, transcript) {
  fs.mkdirSync(folder, { recursive: true });
  // Written aside first, so a crash halfway cannot damage the saved one.
  fs.writeFileSync(fileOf(folder, id) + ".new", JSON.stringify(transcript));
  fs.renameSync(fileOf(folder, id) + ".new", fileOf(folder, id));
  for (const old of ids(folder).slice(KEEP)) fs.unlinkSync(fileOf(folder, old));
}

// Newest first.
function ids(folder) {
  if (!fs.existsSync(folder)) return [];
  return fs
    .readdirSync(folder)
    .filter((name) => /^\d+\.json$/.test(name))
    .map((name) => parseInt(name, 10))
    .sort((a, b) => b - a);
}

// [{id, source, words}], newest first. A file that cannot be read is left out.
function loadTranscripts(folder) {
  return ids(folder).flatMap((id) => {
    try {
      const { source, words } = JSON.parse(fs.readFileSync(fileOf(folder, id), "utf8"));
      return source.path && Array.isArray(words) ? [{ id, source, words }] : [];
    } catch (e) {
      return [];
    }
  });
}

// Older versions did not keep the lyrics; their language then stayed "auto".
const fromLyrics = ({ source }) => Boolean(source.lyrics) || source.language === "auto";

// The best of several transcripts of one sound, newest first. Words that the user gave, or asked for
// with Listen again, go before words that were only heard.
function best(found, current) {
  const wanted = (one) => fromLyrics(one) || one.source.again;
  const shown = found.find((one) => one.id === current);
  return shown && wanted(shown) ? shown : found.find(wanted) || shown || found[0];
}

// Whether a transcript answers these choices: {language, english, prompt}.
function answers(one, choices) {
  const made = one.source.choices || {};
  // Given words do not depend on the language heard, only on whether they were translated.
  if (fromLyrics(one)) return made.english === choices.english || (one.source.language === "auto" && !choices.english);
  return JSON.stringify(made) === JSON.stringify(choices);
}

// Whether After Effects still has the same project open. last, now: from kpProject(); known: the files
// that settings are kept for.
function sameProject(last, now, known) {
  if (!last) return false;
  if (now.file && now.file === last.file) return true;
  // Another file: the same project saved under that name, or a different one that was opened.
  if (now.file) return !known.includes(now.file) && now.session === last.session && now.items === last.items && now.items > 0;
  // No file yet: a new one starts empty.
  return !last.file && now.session === last.session && !(now.items === 0 && last.items > 0);
}

module.exports = { saveTranscript, loadTranscripts, sameProject, best, answers, KEEP };
