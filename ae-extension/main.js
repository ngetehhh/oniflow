/* Oniflow panel: finds the Oniflow app, prepares each selected layer, runs the Oniflow
   engine through the app (`anime_vfi_gui --ae-job`) and places the result in the comp. */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const childProcess = require("child_process");

const INSTALL_KEY = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{B12F8238-E924-4FE2-AC37-01F10A000001}_is1";
const MULTIPLIERS = ["2x", "4x", "6x", "8x", "10x"];
const PROGRESS_RE = /VFI_PROGRESS\s+(\d+)\s+(\d+)/;

const $ = (id) => document.getElementById(id);
const state = { engine: null, selection: null, selectionText: "", busy: false, process: null, cancelled: false };

// ---------- After Effects bridge ----------

function evalHost(script) {
  return new Promise((resolve, reject) => {
    window.__adobe_cep__.evalScript(script, (result) => {
      if (result === "EvalScript error.") {
        reject(new Error("After Effects could not run the Oniflow script."));
        return;
      }
      let data;
      try {
        data = JSON.parse(result);
      } catch (error) {
        reject(new Error(`Unexpected answer from After Effects: ${result}`));
        return;
      }
      if (data && data.error) reject(new Error(data.error));
      else resolve(data);
    });
  });
}

const hostString = (value) => JSON.stringify(String(value));

// ---------- Finding Oniflow ----------

function extensionFolder() {
  let folder = decodeURI(window.__adobe_cep__.getSystemPath("extension"));
  return folder.replace(/^file:\/{2,3}/, "");
}

function registryInstallFolder() {
  for (const hive of ["HKLM", "HKCU"]) {
    try {
      const output = childProcess.execFileSync("reg", ["query", `${hive}\\${INSTALL_KEY}`, "/v", "InstallLocation"], {
        encoding: "utf8",
        windowsHide: true,
      });
      const match = output.match(/InstallLocation\s+REG_SZ\s+(.+)/);
      if (match) return match[1].trim();
    } catch (error) {
      // Not installed for this hive.
    }
  }
  return "";
}

function findEngine() {
  let root = "";
  let version = "";
  try {
    const location = JSON.parse(fs.readFileSync(path.join(extensionFolder(), "oniflow-location.json"), "utf8"));
    root = location.root || "";
    version = location.app_version || "";
  } catch (error) {
    // The app writes this file when it installs the panel; fall back to the installer's record.
  }
  if (!root || !fs.existsSync(root)) root = registryInstallFolder();
  if (!root) return null;
  const python = [path.join(root, "work", "python-runtime", "python.exe"), path.join(root, "work", "gmfss-venv", "Scripts", "python.exe")]
    .find((candidate) => fs.existsSync(candidate));
  const app = ["anime_vfi_gui.pyc", "anime_vfi_gui.py"].map((name) => path.join(root, name)).find((candidate) => fs.existsSync(candidate));
  if (!python || !app) return null;
  const bundledFfmpeg = path.join(root, "tools", "ffmpeg.exe");
  if (!version) {
    try {
      version = fs.readFileSync(path.join(root, "VERSION"), "utf8").trim();
    } catch (error) {
      version = "";
    }
  }
  return { root, python, app, ffmpeg: fs.existsSync(bundledFfmpeg) ? bundledFfmpeg : "ffmpeg", version };
}

function readAppSettings() {
  try {
    const file = path.join(process.env.LOCALAPPDATA || os.homedir(), "Oniflow", "user_settings.json");
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (error) {
    return {};
  }
}

// ---------- UI ----------

function setMessage(text, kind) {
  const box = $("message");
  box.textContent = text || "";
  box.className = `message ${kind || ""}${text ? "" : " hidden"}`;
}

function formatFps(fps) {
  return String(Math.round(fps * 1000) / 1000);
}

function fillFrameRates() {
  const select = $("frame-rate");
  const previous = select.value;
  const compFps = state.selection && state.selection.comp ? state.selection.comp.fps : null;
  const options = [];
  if (compFps) options.push(["comp", `Match comp (${formatFps(compFps)} fps)`]);
  for (const multiplier of MULTIPLIERS) options.push([multiplier, multiplier]);
  options.push(["custom", "Custom"]);
  select.innerHTML = "";
  for (const [value, label] of options) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
  }
  // Follow the comp until the user picks a frame rate themselves.
  const keep = state.frameRatePicked && options.some(([value]) => value === previous);
  select.value = keep ? previous : options[0][0];
  $("custom-row").classList.toggle("hidden", select.value !== "custom");
}

function describeKind(layer) {
  if (layer.kind === "footage") return `Video · ${formatFps(layer.fps)} fps`;
  if (layer.kind === "render") return `Rendered by AE first · ${formatFps(layer.fps)} fps`;
  return "Not a video layer · skipped";
}

function renderSelection() {
  const list = $("selection");
  list.innerHTML = "";
  const layers = state.selection && state.selection.layers ? state.selection.layers : [];
  if (!layers.length) {
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = state.selection && state.selection.error ? state.selection.error : "Select a layer in a composition.";
    list.appendChild(item);
  }
  for (const layer of layers) {
    const item = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = `dot ${layer.kind === "unsupported" ? "skip" : layer.kind}`;
    const text = document.createElement("div");
    text.className = "text";
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = layer.name;
    name.title = layer.name;
    const kind = document.createElement("div");
    kind.className = layer.kind === "unsupported" ? "kind skip" : "kind";
    kind.textContent = describeKind(layer);
    text.append(name, kind);
    item.append(dot, text);
    list.appendChild(item);
  }
  fillFrameRates();
  updateButton();
}

function updateButton() {
  const usable = state.selection && state.selection.layers ? state.selection.layers.some((layer) => layer.kind !== "unsupported") : false;
  $("interpolate").disabled = state.busy || !state.engine || !usable;
}

async function refreshSelection() {
  if (state.busy) return;
  let selection;
  try {
    selection = await evalHost("oni_selection()");
  } catch (error) {
    selection = { error: error.message, layers: [] };
  }
  const text = JSON.stringify(selection);
  if (text === state.selectionText) return;
  state.selectionText = text;
  state.selection = selection;
  renderSelection();
}

function showJob(title, detail, fraction) {
  $("job").classList.remove("hidden");
  $("job-title").textContent = title;
  $("job-detail").textContent = detail || "";
  if (fraction !== undefined) $("bar-fill").style.width = `${Math.round(Math.max(0, Math.min(1, fraction)) * 100)}%`;
}

// ---------- Jobs ----------

function frameRateChoice(layer) {
  const mode = $("frame-rate").value;
  let fps;
  if (mode === "comp") fps = state.selection.comp.fps;
  else if (mode === "custom") fps = Number(String($("custom-fps").value).replace(",", "."));
  else return { choice: mode, label: mode };
  if (!(fps > 1 && fps <= 1000)) throw new Error("Enter a frame rate between 1 and 1000 fps.");
  if (fps <= layer.fps + 0.01) {
    throw new Error(`${layer.name}: ${formatFps(fps)} fps is not higher than the layer's ${formatFps(layer.fps)} fps. Pick a multiplier or a higher frame rate.`);
  }
  const rounded = formatFps(fps);
  return { choice: `${rounded} fps`, label: `${rounded}fps` };
}

function run(command, args, onLine) {
  return new Promise((resolve, reject) => {
    const child = childProcess.spawn(command, args, {
      cwd: state.engine.root,
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
    });
    state.process = child;
    const tail = [];
    let pending = "";
    const consume = (chunk) => {
      pending += chunk.toString("utf8");
      const lines = pending.split(/\r?\n|\r/);
      pending = lines.pop();
      for (const raw of lines) {
        const line = raw.trim();
        if (!line) continue;
        tail.push(line);
        if (tail.length > 40) tail.shift();
        if (onLine) onLine(line);
      }
    };
    child.stdout.on("data", consume);
    child.stderr.on("data", consume);
    child.on("error", reject);
    child.on("close", (code) => {
      state.process = null;
      if (state.cancelled) reject(new Error("Cancelled."));
      else if (code === 0) resolve();
      else reject(new Error(explainFailure(tail)));
    });
  });
}

function explainFailure(lines) {
  const important = lines.filter((line) => /error|failed|license|activate|access|not enough|out of memory/i.test(line));
  const shown = (important.length ? important : lines).slice(-4);
  return shown.join("\n") || "The Oniflow engine stopped without a message.";
}

function uniquePath(folder, stem, extension) {
  let candidate = path.join(folder, `${stem}${extension}`);
  for (let index = 2; fs.existsSync(candidate); index += 1) candidate = path.join(folder, `${stem}_${index}${extension}`);
  return candidate;
}

function outputFolder() {
  const base = state.selection.projectFolder || path.join(os.homedir(), "Documents");
  const folder = path.join(base, "Oniflow Renders");
  fs.mkdirSync(folder, { recursive: true });
  return folder;
}

async function prepareInput(layer, workFolder, step) {
  if (layer.kind === "footage") {
    showJob(step, `Reading ${layer.name}…`, 0);
    const clip = path.join(workFolder, "source.mkv");
    // Start on the source frame After Effects shows at the in point (it rounds down), and
    // shift the result by the remainder so every in-between lands at its true time.
    const firstFrame = Math.floor(layer.sourceStart * layer.fps + 1e-6);
    const offset = Math.max(0, layer.sourceStart - firstFrame / layer.fps);
    // One extra source frame past the out point so the last in-betweens can be made.
    const duration = layer.outPoint - layer.inPoint + offset + 1 / layer.fps;
    await run(state.engine.ffmpeg, [
      "-v", "error", "-y",
      // Half a frame early, so the seek can't skip the first frame on rounding.
      "-ss", Math.max(0, (firstFrame - 0.5) / layer.fps).toFixed(6), "-i", layer.file,
      "-t", (duration + 0.5 / layer.fps).toFixed(6),
      "-map", "0:v:0", "-an", "-sn", "-dn",
      "-c:v", "ffv1", "-level", "3",
      clip,
    ]);
    return { file: clip, offset };
  }
  showJob(step, `After Effects is rendering ${layer.name}…`, 0);
  // Let the panel repaint before After Effects blocks while it renders.
  await new Promise((resolve) => setTimeout(resolve, 50));
  const rendered = await evalHost(`oni_renderLayer(${layer.id}, ${hostString(path.join(workFolder, "render"))})`);
  return { file: rendered.file, offset: 0 };
}

async function interpolateLayer(layer, step) {
  const target = frameRateChoice(layer);
  const workFolder = fs.mkdtempSync(path.join(os.tmpdir(), "oniflow-ae-"));
  try {
    const { file: input, offset } = await prepareInput(layer, workFolder, step);
    if (state.cancelled) throw new Error("Cancelled.");
    const safeName = layer.name.replace(/\.[a-z0-9]{2,4}$/i, "").replace(/[\\/:*?"<>|]+/g, "_").trim() || "layer";
    const output = uniquePath(outputFolder(), `${safeName}_oniflow-${target.label}`, ".mov");
    const job = path.join(workFolder, "job.json");
    fs.writeFileSync(job, JSON.stringify({ input, output, frame_rate: target.choice, quality: $("quality").value }));
    showJob(step, `Interpolating ${layer.name} to ${target.choice}…`, 0);
    await run(state.engine.python, [state.engine.app, "--ae-job", job], (line) => {
      const match = line.match(PROGRESS_RE);
      if (match) {
        const current = Number(match[1]);
        const total = Math.max(Number(match[2]), 1);
        showJob(step, `Interpolating ${layer.name} to ${target.choice}… ${current}/${total}`, current / total);
      }
    });
    if (!fs.existsSync(output)) throw new Error("Oniflow finished but the output file is missing.");
    showJob(step, "Adding the result to the composition…", 1);
    await evalHost(`oni_placeResult(${layer.id}, ${hostString(output)}, ${hostString(layer.kind)}, ${hostString(target.label)}, ${offset})`);
    return output;
  } finally {
    fs.rmSync(workFolder, { recursive: true, force: true });
  }
}

async function interpolate() {
  if (state.busy) return;
  await refreshSelection();
  const layers = (state.selection.layers || []).filter((layer) => layer.kind !== "unsupported");
  if (!layers.length) return;
  state.busy = true;
  state.cancelled = false;
  updateButton();
  setMessage("");
  $("cancel").disabled = false;
  const done = [];
  try {
    for (let index = 0; index < layers.length; index += 1) {
      const step = layers.length > 1 ? `Layer ${index + 1} of ${layers.length}` : "Working";
      done.push(await interpolateLayer(layers[index], step));
    }
    setMessage(`Done. ${done.length} layer${done.length > 1 ? "s" : ""} added above the original${done.length > 1 ? "s" : ""}, which ${done.length > 1 ? "are" : "is"} now hidden.\nSaved in ${path.dirname(done[0])}`, "ok");
  } catch (error) {
    setMessage(error.message, state.cancelled ? "" : "error");
  } finally {
    state.busy = false;
    $("job").classList.add("hidden");
    $("bar-fill").style.width = "0";
    state.selectionText = "";
    await refreshSelection();
    updateButton();
  }
}

function cancel() {
  state.cancelled = true;
  $("cancel").disabled = true;
  if (state.process) {
    childProcess.execFile("taskkill", ["/PID", String(state.process.pid), "/T", "/F"], { windowsHide: true }, () => {});
  }
}

// ---------- Start ----------

function start() {
  state.engine = findEngine();
  const status = $("engine-status");
  if (state.engine) {
    status.textContent = state.engine.version ? `v${state.engine.version}` : "Ready";
  } else {
    status.textContent = "Not found";
    status.classList.add("bad");
    setMessage("Install Oniflow, then open Settings > Application > After Effects Panel > Install Panel.", "error");
  }
  const quality = readAppSettings().default_interpolation_quality;
  $("quality").value = ["Fast", "Normal", "Quality"].includes(quality) ? quality : "Normal";
  $("frame-rate").addEventListener("change", () => {
    state.frameRatePicked = true;
    $("custom-row").classList.toggle("hidden", $("frame-rate").value !== "custom");
  });
  $("interpolate").addEventListener("click", interpolate);
  $("cancel").addEventListener("click", cancel);
  fillFrameRates();
  refreshSelection();
  setInterval(refreshSelection, 1500);
}

start();
