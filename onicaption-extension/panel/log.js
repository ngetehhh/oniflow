// A log for bug reports. Users send it to others, so no account name, lyrics or typed hints go in.
const fs = require("fs");
const path = require("path");
const MOST = 1e6; // bytes; then it is kept once as .old and a new one begins

const clean = (text) => String(text).replace(/\b[a-z]:[\\/]+users[\\/]+[^\\/"']+/gi, "~");

// Gives a function that adds a line to a file. It never fails: the log must not break the panel.
function openLog(file) {
  let last = "";
  return (text) => {
    if (text === last) return; // the same problem again, such as from something asked all the time
    last = text;
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      if (fs.existsSync(file) && fs.statSync(file).size > MOST) fs.renameSync(file, file + ".old");
      fs.appendFileSync(file, `${new Date().toISOString()} ${clean(text).trim().replace(/\r?\n/g, "\n    ")}\n`);
    } catch (e) {
      // no log then
    }
  };
}

// The arguments of an engine program as one line.
const command = (args) =>
  args.map((arg, i) => (i ? arg.replace(/^--prompt=.+/s, "--prompt=(hidden)") : path.basename(arg))).join(" | ");

module.exports = { openLog, command };
