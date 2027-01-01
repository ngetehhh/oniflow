/* Oniflow panel: finds the Oniflow app, prepares each selected layer, runs the Oniflow
   engine through the app (`anime_vfi_gui --ae-job`) and places the result in the comp. */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const childProcess = require("child_process");
const crypto = require("crypto");

// fs.rmSync({ recursive, force }), which After Effects 2021 does not have yet.
function removePath(target) {
  if (!fs.existsSync(target)) return;
  if (!fs.lstatSync(target).isDirectory()) return fs.unlinkSync(target);
  fs.readdirSync(target).forEach((name) => removePath(path.join(target, name)));
  fs.rmdirSync(target);
}

const INSTALL_KEY = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{B12F8238-E924-4FE2-AC37-01F10A000001}_is1";
const LOCATION_FILE = "oniflow-location.json";
const DOWNLOAD_URL = "https://github.com/ngetehhh/oniflow/releases";
const MULTIPLIERS = ["2x", "4x", "6x", "8x", "10x"];
const MAX_RAMP_MULTIPLIER = 10;
const QUALITIES = ["Fast", "Normal", "Quality"];
const PROGRESS_RE = /VFI_PROGRESS\s+(\d+)\s+(\d+)/;
const DATA_FOLDER = path.join(process.env.LOCALAPPDATA || os.homedir(), "Oniflow");
const twoDigits = (value) => String(value).padStart(2, "0");
const dateStamp = (d) => `${d.getFullYear()}${twoDigits(d.getMonth() + 1)}${twoDigits(d.getDate())}`;
const clock = (d, separator) => [d.getHours(), d.getMinutes(), d.getSeconds()].map(twoDigits).join(separator);
const OPENED = new Date();
// Next to the app's own logs (oniflow-*.log); one file each time the panel is opened.
const LOG_FILE = path.join(DATA_FOLDER, "logs", `ae-panel-${dateStamp(OPENED)}-${clock(OPENED, "")}.log`);
const PANEL_SETTINGS_FILE = path.join(DATA_FOLDER, "ae_panel_settings.json");
// Every choice made in the panel is saved here and becomes the default next time.
const DEFAULT_PANEL_SETTINGS = {
  frameRate: "comp",
  backend: "", // "" = the app's default model
  rifeVersion: "", // last RIFE version picked, used again when RIFE is chosen
  customFps: "60",
  quality: "",
  useDuplicates: false, // off: the Duplicates row is hidden and nothing is removed
  duplicateFrames: "Off", // Off | Auto | Strong
  outputMode: "project",
  outputFolder: "",
  outputFormat: "mp4", // mp4 (H.264, small) | mov (ProRes 422 HQ, large)
  hideOriginal: true,
  // Panel background.
  bgMode: "color", // color | image | video
  bgColor: "#080c17",
  bgImage: "",
  bgVideo: "",
  bgTexture: "none", // none | grunge | contour | crystal (for a colour)
  bgEffect: "blur", // none | blur | glass (for image and video)
  bgAmount: 40,
  bgDim: 35,
  openFolder: false,
};
const RUNNING = ["preparing", "rendering", "loading", "interpolating", "placing"];

const $ = (id) => document.getElementById(id);
const state = {
  engine: null,
  settings: { ...DEFAULT_PANEL_SETTINGS },
  selection: null,
  showLayers: false, // the list of all selected clips is open
  selectionText: "",
  busy: false,
  process: null,
  cancelled: false,
  queue: [],
  started: 0,
  rate: 0, // source frames per second the engine gets through, measured on the running clip
  timer: null,
  bgSource: "", // the background file now shown, so sliders do not reload it
  bake: null, // { key, process } while a background video is being prepared
  bakeTimer: null,
};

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

function hostVersion() {
  try {
    return JSON.parse(window.__adobe_cep__.getHostEnvironment()).appVersion;
  } catch (error) {
    return "of an unknown version";
  }
}

const hostString = (value) => JSON.stringify(String(value));

// ---------- Finding Oniflow ----------

function extensionFolder() {
  const folder = decodeURI(window.__adobe_cep__.getSystemPath("extension"));
  return path.normalize(folder.replace(/^file:\/{2,3}/, ""));
}

function readJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (error) {
    return fallback;
  }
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

function readVersion(root) {
  try {
    return fs.readFileSync(path.join(root, "VERSION"), "utf8").trim();
  } catch (error) {
    return "";
  }
}

function findEngine() {
  // The app writes the location file when it installs the panel; fall back to the installer's record.
  const location = readJson(path.join(extensionFolder(), LOCATION_FILE), {});
  let root = location.root || "";
  if (!root || !fs.existsSync(root)) root = registryInstallFolder();
  if (!root) return null;
  const python = [path.join(root, "work", "python-runtime", "python.exe"), path.join(root, "work", "gmfss-venv", "Scripts", "python.exe")]
    .find((candidate) => fs.existsSync(candidate));
  const app = ["anime_vfi_gui.pyc", "anime_vfi_gui.py"].map((name) => path.join(root, name)).find((candidate) => fs.existsSync(candidate));
  if (!python || !app) return null;
  const bundledFfmpeg = path.join(root, "tools", "ffmpeg.exe");
  const launcher = path.join(root, "Oniflow.exe");
  return {
    root,
    python,
    app,
    ffmpeg: fs.existsSync(bundledFfmpeg) ? bundledFfmpeg : "ffmpeg",
    launcher: fs.existsSync(launcher) ? launcher : "",
    version: readVersion(root) || location.app_version || "",
    panelVersion: location.app_version || "",
  };
}

function copyFolder(source, target) {
  fs.mkdirSync(target, { recursive: true });
  for (const entry of fs.readdirSync(source, { withFileTypes: true })) {
    const from = path.join(source, entry.name);
    const to = path.join(target, entry.name);
    if (entry.isDirectory()) copyFolder(from, to);
    else fs.copyFileSync(from, to);
  }
}

// After Oniflow was updated, take the panel files from the app and reload, so the panel
// matches the app even before the app itself has been opened again.
function syncWithApp(engine) {
  if (!engine || !engine.version || engine.version === engine.panelVersion) return false;
  if (sessionStorage.getItem("oniflow-synced") === engine.version) return false;
  const source = path.join(engine.root, "ae-extension");
  const target = extensionFolder();
  if (!fs.existsSync(path.join(source, "CSXS", "manifest.xml")) || path.resolve(source) === path.resolve(target)) return false;
  try {
    copyFolder(source, target);
    fs.writeFileSync(path.join(target, LOCATION_FILE), JSON.stringify({ root: engine.root, app_version: engine.version }, null, 2));
  } catch (error) {
    return false; // keep running the installed copy
  }
  sessionStorage.setItem("oniflow-synced", engine.version);
  window.__adobe_cep__.evalScript(`$.evalFile(new File(${hostString(path.join(target, "host.jsx"))}))`, () => location.reload());
  return true;
}

const MODEL_LABELS = { gmfss: "GMFSS", rife425: "RIFE 4.25", rife46: "RIFE 4.6", rife46vulkan: "RIFE 4.6 Vulkan" };

// The models this Oniflow install has: an engine profile for both anime and live action.
function appModels(engine) {
  const config = engine ? readJson(path.join(engine.root, "config.json"), {}) : {};
  // Setup leaves PyTorch out on graphics cards that can only run RIFE Vulkan.
  const packages = engine ? path.join(engine.root, "work", "python-runtime", "Lib", "site-packages") : "";
  const vulkanOnly = packages && fs.existsSync(packages) && !fs.existsSync(path.join(packages, "torch"));
  const ids = Object.keys(config)
    .filter((key) => key.endsWith("_anime") && config[key.replace(/_anime$/, "_live_action")])
    .map((key) => key.replace(/_anime$/, ""))
    .filter((id) => !vulkanOnly || id.endsWith("vulkan"));
  return (ids.length ? ids : ["gmfss"]).map((id) => MODEL_LABELS[id] || id.toUpperCase());
}

// Model is GMFSS or RIFE; with RIFE a second row picks the version. The saved value is the
// app's model label ("GMFSS", "RIFE 4.25"), or "" for the app's default model.
function splitModel(label) {
  const match = /^RIFE (.+)$/.exec(label || "");
  return match ? ["RIFE", match[1]] : [label || "", ""];
}

function fillModels() {
  const select = $("model");
  const models = appModels(state.engine);
  const families = [...new Set(models.map((label) => splitModel(label)[0]))];
  const versions = models.map(splitModel).filter(([family]) => family === "RIFE").map(([, version]) => version);
  const appDefault = readAppSettings().default_backend;
  select.innerHTML = "";
  for (const [value, label] of [["", `App: ${models.includes(appDefault) ? appDefault : models[0]}`], ...families.map((f) => [f, f])]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
  }
  const saved = models.includes(state.settings.backend) ? state.settings.backend : "";
  const [family, version] = splitModel(saved);
  select.value = family;
  const row = $("rife-version");
  row.innerHTML = "";
  for (const each of versions) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = each;
    button.classList.toggle("on", each === (version || state.settings.rifeVersion || versions[0]));
    button.addEventListener("click", () => {
      state.settings.rifeVersion = each;
      setSetting("backend", `RIFE ${each}`);
      fillModels();
    });
    row.appendChild(button);
  }
  $("rife-row").classList.toggle("hidden", family !== "RIFE");
}

function pickModelFamily(family) {
  if (family !== "RIFE") {
    setSetting("backend", family);
  } else {
    const versions = appModels(state.engine).map(splitModel).filter(([f]) => f === "RIFE").map(([, v]) => v);
    const version = versions.includes(state.settings.rifeVersion) ? state.settings.rifeVersion : versions[0];
    setSetting("backend", `RIFE ${version}`);
  }
  fillModels();
}

function readAppSettings() {
  return readJson(path.join(DATA_FOLDER, "user_settings.json"), {});
}

// ---------- Log ----------

// Follows the app's "Save process logs" setting. A log that cannot be written never stops a job.
function log(text) {
  if (readAppSettings().save_logs === false) return;
  try {
    fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });
    fs.appendFileSync(LOG_FILE, `[${clock(new Date(), ":")}] ${text}\n`);
  } catch (error) {
    // No room or no access: go on without it.
  }
}

// ---------- Panel settings ----------

function loadPanelSettings(saved = readJson(PANEL_SETTINGS_FILE, {})) {
  state.settings = { ...DEFAULT_PANEL_SETTINGS, ...saved };
  if (!QUALITIES.includes(state.settings.quality)) {
    const quality = readAppSettings().default_interpolation_quality;
    state.settings.quality = QUALITIES.includes(quality) ? quality : "Normal";
  }
}

function savePanelSettings() {
  try {
    fs.mkdirSync(DATA_FOLDER, { recursive: true });
    fs.writeFileSync(PANEL_SETTINGS_FILE, JSON.stringify(state.settings, null, 2));
  } catch (error) {
    // The settings then only last for this session.
  }
}

// The first click asks, the second resets: everything set in this panel goes back to its default.
let resetTimer = 0;
function resetPanelSettings() {
  const button = $("reset-settings");
  if (!button.classList.contains("confirm")) {
    button.classList.add("confirm");
    button.textContent = "Click again to reset everything";
    resetTimer = setTimeout(() => {
      button.classList.remove("confirm");
      button.textContent = "Reset to default";
    }, 4000);
    return;
  }
  clearTimeout(resetTimer);
  button.classList.remove("confirm");
  button.textContent = "Reset to default";
  loadPanelSettings({});
  savePanelSettings();
  $("custom-fps").value = state.settings.customFps;
  fillFrameRates();
  $("custom-fps").classList.toggle("hidden", $("frame-rate").value !== "custom");
  fillModels();
  renderSettings();
  renderSummary();
}

function setSetting(key, value) {
  state.settings[key] = value;
  savePanelSettings();
  renderSettings();
  renderSummary();
}

function buildSegmented(id, key) {
  const box = $(id);
  box.innerHTML = "";
  for (const entry of box.dataset.values.split(",")) {
    const [value, label] = entry.includes(":") ? entry.split(":") : [entry, entry];
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.value = value;
    button.textContent = label;
    button.addEventListener("click", () => setSetting(key, value));
    box.appendChild(button);
  }
}

function markSegmented(id, value) {
  for (const button of $(id).children) button.classList.toggle("on", button.dataset.value === value);
}

function projectOutputFolder() {
  const base = state.selection && state.selection.projectFolder ? state.selection.projectFolder : path.join(os.homedir(), "Documents");
  return path.join(base, "Oniflow Renders");
}

function outputFolder() {
  const custom = state.settings.outputMode === "custom" && state.settings.outputFolder;
  return custom || projectOutputFolder();
}

// ---------- Background ----------

// Colour themes in the Oniflow style: a plain background with one soft glow, and the panel's
// surfaces and accent in the same colour. [background, name, glow, accent stops, field, line]
const BG_COLORS = [
  ["#080c17", "Oniflow", "#6d5dfc", ["#6d5dfc", "#3b82f6", "#22d3ee"], "#0f1729", "#1f2c47"],
  ["#0a0a0d", "Midnight", "#8b7cf6", ["#7c6cf0", "#a78bfa"], "#141418", "#26262e"],
  ["#16181c", "Graphite", "#cbd5e1", ["#64748b", "#94a3b8"], "#1f2228", "#30343c"],
  ["#120e2e", "Indigo", "#a855f7", ["#8b5cf6", "#d946ef"], "#1c1640", "#2e2560"],
  ["#05202c", "Ocean", "#22d3ee", ["#0891b2", "#22d3ee"], "#0b2c3a", "#134457"],
  ["#081d14", "Forest", "#34d399", ["#059669", "#34d399"], "#0f2a1e", "#1a4030"],
  ["#220a16", "Wine", "#fb7185", ["#e11d48", "#fb7185"], "#311221", "#4a1d33"],
  ["#1f1406", "Amber", "#f59e0b", ["#d97706", "#f59e0b"], "#2c1e0c", "#463013"],
];

// Pictures and videos come in every colour, so their theme is neutral: white see-through surfaces.
const FROST_THEME = {
  "--bg": "#000",
  "--glow": "transparent",
  "--field": "rgba(255, 255, 255, 0.10)",
  "--panel": "rgba(255, 255, 255, 0.08)",
  "--line": "rgba(255, 255, 255, 0.22)",
  "--line-hover": "rgba(255, 255, 255, 0.42)",
  "--line-soft": "rgba(255, 255, 255, 0.14)",
  "--accent": "#ffffff",
  "--accent-soft": "rgba(255, 255, 255, 0.22)",
  "--link": "#ffffff",
  "--gradient": "linear-gradient(120deg, rgba(255, 255, 255, 0.40), rgba(255, 255, 255, 0.24))",
  "--selected": "rgba(255, 255, 255, 0.26)",
  "--title": "linear-gradient(120deg, #ffffff, #e2e8f0)",
};

function rgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgba(hex, alpha) {
  return `rgba(${rgb(hex).join(", ")}, ${alpha})`;
}

function toHex(values) {
  return "#" + values.map((v) => Math.round(Math.min(255, Math.max(0, v))).toString(16).padStart(2, "0")).join("");
}

function mix(hex, other, amount) {
  const a = rgb(hex), b = rgb(other);
  return toHex(a.map((v, i) => v + (b[i] - v) * amount));
}

// The same hue as a bright accent (for a custom colour): saturation at least 60%, given lightness.
function bright(hex, lightness) {
  const [r, g, b] = rgb(hex).map((v) => v / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
  let h = 0;
  if (d) h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  const sat = d ? d / (1 - Math.abs(max + min - 1)) : 0;
  const s = d ? Math.max(sat, 0.6) : 0, l = lightness;
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(((h % 6) + 6) % 2 - 1)), m = l - c / 2;
  const k = Math.floor(((h % 6) + 6) % 6);
  const [r1, g1, b1] = [[c, x, 0], [x, c, 0], [0, c, x], [0, x, c], [x, 0, c], [c, 0, x]][k];
  return toHex([r1 + m, g1 + m, b1 + m].map((v) => v * 255));
}

function themeFor(color) {
  const preset = BG_COLORS.find(([value]) => value === color);
  const [, , glow, accents, field, line] = preset ||
    [color, "", bright(color, 0.62), [bright(color, 0.48), bright(color, 0.66)], mix(color, "#ffffff", 0.05), mix(color, "#ffffff", 0.13)];
  const first = accents[0], last = accents[accents.length - 1], middle = accents[Math.floor(accents.length / 2)];
  const gradient = `linear-gradient(120deg, ${accents.join(", ")})`;
  return {
    "--bg": color,
    "--glow": rgba(glow, 0.16),
    "--field": field,
    "--panel": rgba(field, 0.65),
    "--line": line,
    "--line-hover": mix(line, "#ffffff", 0.18),
    "--line-soft": rgba(mix(line, "#ffffff", 0.25), 0.25),
    "--accent": middle,
    "--accent-soft": rgba(middle, 0.24),
    "--link": mix(last, "#ffffff", 0.35),
    "--gradient": gradient,
    "--selected": `linear-gradient(120deg, ${rgba(first, 0.55)}, ${rgba(last, 0.5)})`,
    "--title": gradient,
  };
}

// A swatch shows its theme small: the background with its glow.
function swatchBackground(color) {
  const preset = BG_COLORS.find(([value]) => value === color);
  return `radial-gradient(circle at 30% 25%, ${rgba(preset ? preset[2] : bright(color, 0.62), 0.55)}, ${color} 70%)`;
}

// Textures over a colour theme, drawn in the theme's own colours: Grunge (mottled, like suede or
// stone), Contour (map lines) and Crystal (snowflake line art). They show at the edges and
// corners and fade out towards the middle, so they never sit behind the controls.
const TEXTURE_NAMES = ["none", "grunge", "contour", "crystal"];

function seededRandom(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Smooth noise in 0..1: random grids of several sizes, scaled up and averaged.
function fractalNoise(width, height, cells, seed) {
  const random = seededRandom(seed);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  let weight = 1, total = 0;
  for (const cell of cells) {
    const w = Math.ceil(width / cell) + 2, h = Math.ceil(height / cell) + 2;
    const small = document.createElement("canvas");
    small.width = w;
    small.height = h;
    const pixels = small.getContext("2d").createImageData(w, h);
    for (let i = 0; i < w * h; i++) {
      const v = random() * 255;
      pixels.data[i * 4] = pixels.data[i * 4 + 1] = pixels.data[i * 4 + 2] = v;
      pixels.data[i * 4 + 3] = 255;
    }
    small.getContext("2d").putImageData(pixels, 0, 0);
    ctx.globalAlpha = weight / (total + weight);
    ctx.drawImage(small, -cell, -cell, w * cell, h * cell);
    total += weight;
    weight *= 0.55;
  }
  const data = ctx.getImageData(0, 0, width, height).data;
  const out = new Float32Array(width * height);
  let low = 1, high = 0;
  for (let i = 0; i < out.length; i++) {
    out[i] = data[i * 4] / 255;
    low = Math.min(low, out[i]);
    high = Math.max(high, out[i]);
  }
  for (let i = 0; i < out.length; i++) out[i] = (out[i] - low) / Math.max(1e-6, high - low);
  return out;
}

function drawGrunge(ctx, width, height, glow) {
  const noise = fractalNoise(width, height, [110, 48, 18, 6, 2], 11);
  const image = ctx.createImageData(width, height);
  const [r, g, b] = rgb(glow);
  for (let i = 0; i < noise.length; i++) {
    const d = noise[i] - 0.5;
    const o = i * 4;
    if (d < 0) {
      image.data[o + 3] = Math.min(1, -d * 2.4) * 0.85 * 255; // dark blotches
    } else {
      image.data[o] = r; image.data[o + 1] = g; image.data[o + 2] = b;
      image.data[o + 3] = Math.min(1, d * 2.4) * 0.6 * 255; // lighter patches in the theme colour
    }
  }
  ctx.putImageData(image, 0, 0);
}

function drawContour(ctx, width, height, glow) {
  const field = fractalNoise(width, height, [300, 150, 80], 23);
  const image = ctx.createImageData(width, height);
  const [r, g, b] = rgb(glow);
  const levels = 13;
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const i = y * width + x;
      const f = field[i] * levels;
      const gx = (field[i + 1] - field[i - 1]) * 0.5 * levels;
      const gy = (field[i + width] - field[i - width]) * 0.5 * levels;
      const slope = Math.hypot(gx, gy);
      if (slope < 0.03) continue; // flat spots would draw blobs instead of lines
      const pixels = Math.abs(f - Math.round(f)) / slope; // distance to the nearest line, in pixels
      const line = Math.max(0, 1 - pixels / 0.9);
      if (!line) continue;
      const strong = Math.round(f) % 4 === 0 ? 0.75 : 0.4;
      const o = i * 4;
      image.data[o] = r; image.data[o + 1] = g; image.data[o + 2] = b;
      image.data[o + 3] = line * strong * 255;
    }
  }
  ctx.putImageData(image, 0, 0);
}

function drawSnowflake(ctx, size, random) {
  const branchAt = [0.38, 0.6, 0.8];
  for (let arm = 0; arm < 6; arm++) {
    ctx.save();
    ctx.rotate((arm * Math.PI) / 3);
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(0, -size);
    branchAt.forEach((t, k) => {
      const length = size * (0.34 - k * 0.08);
      for (const side of [-1, 1]) {
        ctx.moveTo(0, -size * t);
        ctx.lineTo(side * length * Math.sin(Math.PI / 3), -size * t - length * Math.cos(Math.PI / 3));
      }
    });
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(0, -size - size * 0.07, size * 0.07, 0, Math.PI * 2);
    if (random() < 0.5) ctx.arc(size * 0.2, -size * 0.52, size * 0.04, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }
}

function drawCrystal(ctx, width, height, glow) {
  const random = seededRandom(37);
  const count = Math.round((width * height) / 26000) + 6;
  ctx.lineCap = "round";
  for (let n = 0; n < count; n++) {
    // Mostly near the edges, where the texture shows.
    let x, y;
    do {
      x = random() * width;
      y = random() * height;
    } while (Math.hypot((x - width / 2) / (width / 2), (y - height / 2) / (height / 2)) < 0.55 && random() < 0.85);
    const size = 30 + random() * 90;
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(random() * Math.PI);
    if (random() < 0.5) {
      ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
      ctx.lineWidth = size * 0.09;
    } else {
      ctx.strokeStyle = rgba(glow, 0.55);
      ctx.lineWidth = 1.2;
    }
    drawSnowflake(ctx, size, random);
    ctx.restore();
  }
}

// Strong at the edges and corners, faint in the middle.
const TEXTURE_STRENGTH = 0.45; // textures stay a quiet backdrop, never brighter than this

function fadeTowardsMiddle(ctx, width, height) {
  ctx.save();
  ctx.globalCompositeOperation = "destination-in";
  ctx.translate(width / 2, height / 2);
  ctx.scale(width / 2, height / 2);
  const mask = ctx.createRadialGradient(0, 0, 0, 0, 0, Math.SQRT2);
  for (const [at, alpha] of [[0, 0.1], [0.3, 0.12], [0.75, 0.85], [1, 1]]) {
    mask.addColorStop(at, `rgba(0, 0, 0, ${alpha * TEXTURE_STRENGTH})`);
  }
  ctx.fillStyle = mask;
  ctx.fillRect(-2, -2, 4, 4);
  ctx.restore();
}

const textureCache = { key: "", url: "" };

function textureLayer(name, color) {
  if (!TEXTURE_NAMES.includes(name) || name === "none") return "none";
  const width = Math.max(1, window.innerWidth), height = Math.max(1, window.innerHeight);
  const key = `${name}:${color}:${width}x${height}`;
  if (textureCache.key !== key) {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    const preset = BG_COLORS.find(([value]) => value === color);
    const glow = preset ? preset[2] : bright(color, 0.62);
    ({ grunge: drawGrunge, contour: drawContour, crystal: drawCrystal })[name](ctx, width, height, glow);
    fadeTowardsMiddle(ctx, width, height);
    textureCache.key = key;
    textureCache.url = `url(${canvas.toDataURL("image/png")}) 0 0 / 100% 100% no-repeat`;
  }
  return textureCache.url;
}

let textureResizeTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(textureResizeTimer);
  textureResizeTimer = setTimeout(() => {
    if (state.settings && state.settings.bgTexture !== "none") applyBackground();
  }, 250);
});

function applyTheme(theme) {
  const root = document.documentElement;
  for (const [name, value] of Object.entries(theme)) root.style.setProperty(name, value);
}

function fileUrl(file) {
  const parts = file.replace(/\\/g, "/").split("/");
  return "file:///" + [parts[0], ...parts.slice(1).map(encodeURIComponent)].join("/");
}

function backgroundFile() {
  const s = state.settings;
  const file = s.bgMode === "image" ? s.bgImage : s.bgMode === "video" ? s.bgVideo : "";
  return file && fs.existsSync(file) ? file : "";
}

function applyBackground() {
  const s = state.settings;
  const root = document.documentElement;
  const media = $("backdrop-media");
  const file = backgroundFile();
  const video = s.bgMode === "video" && Boolean(file);
  const baked = video ? bakedVideo(file) : "";
  const source = file ? `${s.bgMode}:${file}` : "";
  // Rebuild the picture/video only when the file changes, not on every slider step.
  if (source !== state.bgSource) {
    state.bgSource = source;
    media.innerHTML = "";
    if (file) {
      const element = document.createElement(s.bgMode === "video" ? "video" : "img");
      element.src = baked || fileUrl(file);
      element.dataset.source = baked || fileUrl(file);
      if (s.bgMode === "video") Object.assign(element, { autoplay: true, loop: true, muted: true, playsInline: true });
      element.addEventListener("error", () => setMessage(`The background ${s.bgMode} could not be shown:\n${file}`, "error"));
      media.appendChild(element);
    }
  }
  showVideoSource(baked || (video ? fileUrl(file) : ""));
  if (video && !baked) scheduleBake(file);
  applyTheme(file ? FROST_THEME : themeFor(s.bgColor || "#080c17"));
  root.style.setProperty("--texture", file ? "none" : textureLayer(s.bgTexture, s.bgColor || "#080c17"));
  const amount = Number(s.bgAmount) || 0;
  document.body.classList.toggle("has-media", Boolean(file));
  document.body.classList.toggle("glass", Boolean(file) && s.bgEffect === "glass");
  document.body.classList.toggle("has-video", video);
  document.body.classList.toggle("textured", !file && (s.bgTexture || "none") !== "none");
  // A baked video already carries its blur and darkening; the live filters are only a preview.
  const live = file && !baked;
  media.style.filter = live && s.bgEffect === "blur" ? `blur(${(amount * 0.4).toFixed(1)}px)` : "";
  media.style.transform = live && s.bgEffect === "blur" && amount ? "scale(1.08)" : "";
  // Liquid Glass: the background stays sharp; the panel's surfaces blur and bend what is behind them.
  root.style.setProperty("--glass-blur", `${(2 + amount * 0.18).toFixed(1)}px`);
  $("liquid-glass-map").setAttribute("scale", String(Math.round(amount * 0.6)));
  $("backdrop-dim").style.opacity = live ? String((Number(s.bgDim) || 0) / 100) : "0";
  pauseBackgroundVideo();
}

// After Effects copies every frame the panel draws into its own window, so a video with live
// CSS blur slows After Effects down. Instead ffmpeg prepares the video once: panel-sized, at the
// video's own frame rate, with the blur and darkening already in it. The panel then only plays it.
const BAKE_FOLDER = path.join(os.tmpdir(), "oniflow-ae-background");
const BAKE_HEIGHT = 540;
const BAKE_SECONDS = 60; // a background loop; longer clips are cut here

function bakeKey(file) {
  const s = state.settings;
  const stat = fs.statSync(file);
  const effect = s.bgEffect === "blur" ? `blur${Number(s.bgAmount) || 0}` : "sharp";
  return crypto.createHash("sha1")
    .update([file, stat.size, stat.mtimeMs, effect, Number(s.bgDim) || 0, BAKE_HEIGHT].join("|"))
    .digest("hex").slice(0, 16);
}

function bakedVideo(file) {
  try {
    const target = path.join(BAKE_FOLDER, `${bakeKey(file)}.webm`);
    return fs.existsSync(target) ? fileUrl(target) : "";
  } catch (error) {
    return "";
  }
}

function scheduleBake(file) {
  clearTimeout(state.bakeTimer);
  state.bakeTimer = setTimeout(() => bake(file), 700); // wait until the slider rests
}

function bake(file) {
  if (!state.engine || !fs.existsSync(file)) return;
  const key = bakeKey(file);
  if (state.bake && state.bake.key === key) return;
  if (state.bake) state.bake.process.kill();
  const s = state.settings;
  const keep = (1 - (Number(s.bgDim) || 0) / 100).toFixed(3);
  const sigma = s.bgEffect === "blur" ? (Number(s.bgAmount) || 0) * 0.4 * 0.6 : 0;
  const filters = [`scale=-2:'min(${BAKE_HEIGHT},ih)'`, `lutrgb=r=val*${keep}:g=val*${keep}:b=val*${keep}`];
  if (sigma > 0.3) filters.push(`gblur=sigma=${sigma.toFixed(1)}`);
  fs.mkdirSync(BAKE_FOLDER, { recursive: true });
  const target = path.join(BAKE_FOLDER, `${key}.webm`);
  const partial = path.join(BAKE_FOLDER, `${key}.part.webm`);
  const child = childProcess.spawn(state.engine.ffmpeg, [
    "-v", "error", "-y", "-i", file, "-t", String(BAKE_SECONDS), "-an", "-vf", filters.join(","),
    "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1500k", partial,
  ], { windowsHide: true, stdio: "ignore" });
  state.bake = { key, process: child };
  child.on("close", (code) => {
    if (state.bake && state.bake.process === child) state.bake = null;
    if (code !== 0) return removePath(partial);
    fs.renameSync(partial, target);
    removeOldBakes(target);
    applyBackground();
  });
}

function removeOldBakes(keep) {
  for (const name of fs.readdirSync(BAKE_FOLDER)) {
    const file = path.join(BAKE_FOLDER, name);
    if (file !== keep && !name.endsWith(".part.webm")) removePath(file);
  }
}

// Swap what the video plays without jumping back to its start.
function showVideoSource(url) {
  const video = document.querySelector("#backdrop-media video");
  if (!video || !url || video.dataset.source === url) return;
  const time = video.currentTime;
  video.dataset.source = url;
  video.src = url;
  video.addEventListener("loadedmetadata", () => { video.currentTime = time % (video.duration || 1); }, { once: true });
}

// A playing video costs time, so it rests while Oniflow interpolates or the panel is hidden.
function pauseBackgroundVideo() {
  const video = document.querySelector("#backdrop-media video");
  if (!video) return;
  if (state.busy || document.hidden) video.pause();
  else video.play().catch(() => {});
}

function buildSwatches() {
  const box = $("bg-swatches");
  box.innerHTML = "";
  for (const [color, name] of BG_COLORS) {
    const swatch = document.createElement("button");
    swatch.type = "button";
    swatch.className = "swatch";
    swatch.title = name;
    swatch.dataset.color = color;
    swatch.style.background = swatchBackground(color);
    swatch.addEventListener("click", () => setSetting("bgColor", color));
    box.appendChild(swatch);
  }
  // The last swatch opens the system colour picker for any colour.
  const custom = document.createElement("label");
  custom.className = "swatch custom";
  custom.title = "Custom colour";
  const input = document.createElement("input");
  input.type = "color";
  input.id = "bg-custom-color";
  input.addEventListener("input", () => {
    state.settings.bgColor = input.value;
    applyBackground();
    markSwatches();
  });
  input.addEventListener("change", () => setSetting("bgColor", input.value));
  custom.appendChild(input);
  box.appendChild(custom);
}

function markSwatches() {
  const color = (state.settings.bgColor || "").toLowerCase();
  let preset = false;
  for (const swatch of $("bg-swatches").querySelectorAll(".swatch[data-color]")) {
    const on = swatch.dataset.color === color;
    swatch.classList.toggle("on", on);
    preset = preset || on;
  }
  const custom = $("bg-swatches").querySelector(".swatch.custom");
  custom.classList.toggle("on", !preset);
  custom.style.background = preset ? "" : swatchBackground(color);
  $("bg-custom-color").value = /^#[0-9a-f]{6}$/.test(color) ? color : "#080c17";
}

function renderBackgroundSettings() {
  const s = state.settings;
  const media = s.bgMode !== "color";
  markSegmented("bg-mode", s.bgMode);
  markSegmented("bg-effect", s.bgEffect);
  markSegmented("bg-texture", s.bgTexture);
  markSwatches();
  $("bg-color-row").classList.toggle("hidden", media);
  $("bg-media-row").classList.toggle("hidden", !media);
  const file = s.bgMode === "image" ? s.bgImage : s.bgVideo;
  const text = !file ? `Pick ${s.bgMode === "image" ? "an image" : "a video"}…` : fs.existsSync(file) ? file : `Not found: ${file}`;
  $("bg-path").textContent = text;
  $("bg-path").title = text;
  $("bg-amount-row").classList.toggle("hidden", s.bgEffect === "none");
  $("bg-amount-label").textContent = s.bgEffect === "glass" ? "Glass" : "Blur";
  $("bg-amount").value = s.bgAmount;
  $("bg-amount-value").textContent = `${s.bgAmount}%`;
  $("bg-dim").value = s.bgDim;
  $("bg-dim-value").textContent = `${s.bgDim}%`;
}

async function browseBackground() {
  const kind = state.settings.bgMode === "video" ? "video" : "image";
  try {
    const picked = await evalHost(`oni_chooseFile(${hostString(kind)})`);
    if (picked.file) setSetting(kind === "video" ? "bgVideo" : "bgImage", picked.file);
  } catch (error) {
    setMessage(error.message, "error");
  }
}

function bindSlider(id, key) {
  const slider = $(id);
  slider.addEventListener("input", () => {
    state.settings[key] = Number(slider.value);
    applyBackground();
    renderBackgroundSettings();
  });
  slider.addEventListener("change", savePanelSettings);
}

function renderSettings() {
  const s = state.settings;
  renderBackgroundSettings();
  applyBackground();
  $("quality").value = s.quality;
  markSegmented("duplicate-frames", s.duplicateFrames);
  $("duplicate-row").classList.toggle("hidden", !s.useDuplicates);
  $("use-duplicates").checked = s.useDuplicates;
  markSegmented("output-mode", s.outputMode);
  markSegmented("output-format", s.outputFormat);
  $("hide-original").checked = s.hideOriginal;
  $("open-folder").checked = s.openFolder;
  const custom = s.outputMode === "custom";
  $("browse").classList.toggle("hidden", !custom);
  let text = custom && !s.outputFolder ? "Pick a folder…" : outputFolder();
  if (!custom && !(state.selection && state.selection.projectFolder)) text += "  (until the project is saved)";
  $("output-path").textContent = text;
  $("output-path").title = text;
}

async function browseFolder() {
  try {
    const picked = await evalHost(`oni_chooseFolder(${hostString(state.settings.outputFolder)})`);
    if (picked.folder) setSetting("outputFolder", picked.folder);
  } catch (error) {
    setMessage(error.message, "error");
  }
}

// ---------- UI ----------

let messageTimer = 0;

function setMessage(text, kind) {
  if (kind === "error") log(text);
  const box = $("message");
  box.textContent = text || "";
  box.className = `message ${kind || ""}${text ? "" : " hidden"}`;
  clearTimeout(messageTimer);
}

function formatFps(fps) {
  return String(Math.round(fps * 1000) / 1000);
}

function formatTime(seconds) {
  if (!isFinite(seconds) || seconds < 0) return "—";
  seconds = Math.round(seconds);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

function showTab(name) {
  $("settings-toggle").classList.toggle("on", name === "settings");
  $("tab-interpolate").classList.toggle("hidden", name !== "interpolate");
  $("tab-settings").classList.toggle("hidden", name !== "settings");
}

function fillFrameRates() {
  const select = $("frame-rate");
  const compFps = state.selection && state.selection.comp ? state.selection.comp.fps : null;
  const options = [];
  if (compFps) options.push(["comp", `Comp: ${formatFps(compFps)} fps`]);
  for (const multiplier of MULTIPLIERS) options.push([multiplier, `${multiplier} frames`]);
  options.push(["custom", "Custom fps"]);
  select.innerHTML = "";
  for (const [value, label] of options) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
  }
  // The saved choice; "Match comp" falls back to the first option while no comp is open.
  const saved = state.settings.frameRate;
  select.value = options.some(([value]) => value === saved) ? saved : options[0][0];
  $("custom-fps").classList.toggle("hidden", select.value !== "custom");
}

function usableLayers() {
  const layers = state.selection && state.selection.layers ? state.selection.layers : [];
  return layers.filter((layer) => layer.kind !== "unsupported");
}

function describeKind(layer) {
  if (layer.kind === "footage") return `${formatFps(layer.fps)} fps · ${formatTime(layer.outPoint - layer.inPoint)}`;
  if (layer.kind === "ramp") return `${formatFps(layer.fps)} fps · speed ramp`;
  if (layer.kind === "render") return `${formatFps(layer.fps)} fps · ${layer.project ? `whole comp · ${formatTime(layer.outPoint)}` : "AE render"}`;
  return "Skipped";
}

function describeLayer(layer) {
  if (layer.kind === "footage") return `${layer.name}
Video, read straight from the file.`;
  if (layer.kind === "ramp") return `${layer.name}
Its speed is changed in After Effects. The video is interpolated and keeps your Time Remap keyframes.`;
  if (layer.project && layer.kind === "render") return `${layer.name}
From the Project panel: After Effects renders the whole comp, then Oniflow interpolates it and imports the result into the Oniflow Renders folder.`;
  if (layer.project && layer.kind === "footage") return `${layer.name}
From the Project panel: the whole video is interpolated and the result is imported into the Oniflow Renders folder.`;
  if (layer.kind === "render") return `${layer.name}
After Effects renders this layer first, then Oniflow interpolates it.`;
  return `${layer.name}
Not a video, so it is skipped.`;
}

function renderSelection() {
  const list = $("selection");
  list.innerHTML = "";
  const layers = state.selection && state.selection.layers ? state.selection.layers : [];
  // One line for the selection; a click on it opens the list of all clips.
  const summary = $("selection-summary");
  const usable = usableLayers().length;
  const many = layers.length > 1;
  let text = state.selection && state.selection.error ? state.selection.error : "Select layers or Project items";
  if (layers.length === 1) text = layers[0].name;
  if (many) text = `${usable} clip${usable === 1 ? "" : "s"}${usable < layers.length ? ` · ${layers.length - usable} skipped` : ""}`;
  summary.querySelector(".name").textContent = text;
  summary.querySelector(".kind").textContent = many ? (state.showLayers ? "Hide ▴" : "Show ▾") : layers.length ? describeKind(layers[0]) : "";
  summary.classList.toggle("empty", !layers.length);
  summary.classList.toggle("many", many);
  summary.setAttribute("aria-expanded", String(many && state.showLayers));
  summary.title = layers.length === 1 ? describeLayer(layers[0]) : layers.map((layer) => layer.name).join("\n");
  list.classList.toggle("hidden", !many || !state.showLayers);
  for (const layer of layers) {
    const item = document.createElement("li");
    const badge = document.createElement("span");
    badge.className = `badge ${layer.kind}`;
    badge.textContent = layer.kind === "footage" || layer.kind === "ramp" ? "VID" : layer.kind === "render" ? "AE" : "—";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = layer.name;
    const kind = document.createElement("span");
    kind.className = layer.kind === "unsupported" ? "kind skip" : "kind";
    kind.textContent = describeKind(layer);
    item.title = describeLayer(layer);
    item.append(badge, name, kind);
    list.appendChild(item);
  }
  fillFrameRates();
  renderSettings();
  renderSummary();
}

function targetText() {
  const mode = $("frame-rate").value;
  if (mode === "comp") return state.selection && state.selection.comp ? `${formatFps(state.selection.comp.fps)} fps` : "";
  if (mode === "custom") return `${$("custom-fps").value} fps`;
  return `${mode} frames`;
}

function renderSummary() {
  const count = usableLayers().length;
  const parts = [`${count} layer${count > 1 ? "s" : ""} → ${targetText()}`, state.settings.backend || ($("model").selectedOptions[0] || {}).textContent || "", state.settings.quality];
  $("interpolate").title = count ? parts.join(" · ") : "";
  $("controls").classList.toggle("hidden", state.busy);
  pauseBackgroundVideo();
  $("interpolate").disabled = state.busy || !state.engine || !count;
}

// Smooth Time Remap (the Oniflow Ramp effect) on the selected clips, in one click.
async function addRamp(button, duplicates) {
  if (state.effectMissing) {
    setMessage("Add the effect first: in Oniflow, open Settings > Application and press Add the Time Remap effect. Then restart After Effects.", "error");
    return;
  }
  button.disabled = true;
  try {
    const result = await evalHost(`oni_ramp(${duplicates})`);
    const skipped = result.skipped.length ? ` Skipped: ${result.skipped.join(", ")}.` : "";
    if (result.done) {
      setMessage(`${button.dataset.name} is on for ${result.done} clip${result.done > 1 ? "s" : ""}.${skipped}`, "ok");
      if (!skipped) messageTimer = setTimeout(setMessage, 4000);
    } else {
      setMessage(skipped.trim(), "error");
    }
  } catch (error) {
    setMessage(error.message, "error");
  } finally {
    button.disabled = false;
    refreshSelection();
  }
}

async function refreshSelection() {
  if (state.busy || document.hidden || state.checking) return; // each check runs a script inside After Effects
  state.checking = true;
  let selection;
  try {
    selection = await evalHost("oni_selection()");
  } catch (error) {
    selection = { error: error.message, layers: [] };
  } finally {
    state.checking = false;
  }
  const text = JSON.stringify(selection);
  if (text === state.selectionText) return;
  state.selectionText = text;
  state.selection = selection;
  renderSelection();
}

// ---------- Progress ----------

const STATUS_TEXT = {
  waiting: "Waiting",
  preparing: "Reading",
  rendering: "AE render",
  loading: "Loading model",
  placing: "Adding",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};
const STATUS_ICON = { waiting: "○", done: "✓", failed: "✕", cancelled: "–" };

function itemFraction(item) {
  if (item.status === "done" || item.status === "failed") return 1;
  if (item.status === "cancelled") return 0;
  return item.total ? item.frames / item.total : 0;
}

function remainingSeconds(active) {
  if (!state.rate) return NaN;
  return state.queue.reduce((sum, item) => {
    if (item.status === "waiting") return sum + item.expected / state.rate;
    if (item === active) return sum + Math.max(0, (item.total || item.expected) - item.frames) / state.rate;
    return sum;
  }, 0);
}

function renderJob() {
  const queue = state.queue;
  const active = queue.find((item) => RUNNING.includes(item.status));
  // Weight each clip by its source frames so long clips count for more.
  const weights = queue.map((item) => item.total || item.expected || 1);
  const totalWeight = weights.reduce((a, b) => a + b, 0) || 1;
  const done = queue.reduce((sum, item, index) => sum + weights[index] * itemFraction(item), 0);
  const fraction = done / totalWeight;
  $("job-percent").textContent = `${Math.floor(fraction * 100)}%`;
  $("bar-fill").style.width = `${(fraction * 100).toFixed(1)}%`;
  if (state.busy) {
    $("job-title").textContent = queue.length > 1 && active ? `Layer ${queue.indexOf(active) + 1} of ${queue.length}` : "Interpolating";
    $("job-step").textContent = active && active.detail ? `· ${active.detail}` : "";
    const remaining = remainingSeconds(active);
    $("stat-remaining").textContent = isFinite(remaining) ? `~${formatTime(remaining)}` : "Estimating…";
  } else {
    $("job-title").textContent = state.cancelled ? "Cancelled" : "Finished";
    $("job-step").textContent = `· ${queue.filter((item) => item.status === "done").length} of ${queue.length} done`;
    $("stat-remaining").textContent = "0:00";
  }
  $("stat-elapsed").textContent = formatTime((Date.now() - state.started) / 1000);
  $("stat-speed").textContent = state.rate ? `${state.rate.toFixed(1)} fps` : "—";
  $("cancel").classList.toggle("hidden", !state.busy);
  renderQueue();
}

function renderQueue() {
  const list = $("queue");
  list.innerHTML = "";
  // A single clip already shows everything in the header and bar.
  list.classList.toggle("hidden", state.queue.length < 2);
  for (const item of state.queue) {
    const li = document.createElement("li");
    const running = RUNNING.includes(item.status);
    li.className = running ? "active" : item.status;
    li.title = item.error || item.layer.name;
    const icon = document.createElement("span");
    icon.className = "icon";
    icon.textContent = STATUS_ICON[item.status] || "●";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.layer.name;
    const status = document.createElement("span");
    status.className = "state";
    status.textContent = item.status === "interpolating" ? `${item.frames}/${item.total}` : STATUS_TEXT[item.status];
    li.append(icon, name, status);
    list.appendChild(li);
  }
}

function setItem(item, status, detail) {
  item.status = status;
  if (detail !== undefined) item.detail = detail;
  renderJob();
}

// ---------- Jobs ----------

function frameRateChoice(layer) {
  const mode = $("frame-rate").value;
  let fps;
  if (mode === "comp") fps = state.selection.comp.fps;
  else if (mode === "custom") fps = Number(String($("custom-fps").value).replace(",", "."));
  else return { choice: mode, label: mode };
  if (!(fps > 1 && fps <= 1000)) throw new Error("Enter a frame rate between 1 and 1000 fps.");
  if (mode === "comp" && layer.kind === "ramp") return { choice: "2x", label: "2x" }; // set in prepareInput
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
    let progressLogged = 0;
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
        // Progress comes for every frame: one line in ten seconds is enough to see where it stopped.
        if (!PROGRESS_RE.test(line)) log(line);
        else if (Date.now() - progressLogged >= 10000) {
          progressLogged = Date.now();
          log(line);
        }
        if (onLine) onLine(line);
      }
    };
    child.stdout.on("data", consume);
    child.stderr.on("data", consume);
    child.on("error", reject);
    child.on("close", (code) => {
      state.process = null;
      log(`${path.basename(command)} ended with code ${code}`);
      if (state.cancelled) reject(new Error("Cancelled."));
      else if (code === 0) resolve();
      else reject(new Error(explainFailure(tail)));
    });
  });
}

function explainFailure(lines) {
  // Said after the lighter tries failed too; the lines before it are PyTorch's own.
  const memory = lines.filter((line) => /does not have enough memory for/.test(line));
  if (memory.length) return memory.pop().replace(/^ERROR:\s*/, "");
  const important = lines.filter((line) => /error|failed|license|activate|access|not enough|out of memory/i.test(line));
  const shown = (important.length ? important : lines).slice(-4);
  return shown.join("\n") || "The Oniflow engine stopped without a message.";
}

function uniquePath(folder, stem, extension) {
  let candidate = path.join(folder, `${stem}${extension}`);
  for (let index = 2; fs.existsSync(candidate); index += 1) candidate = path.join(folder, `${stem}_${index}${extension}`);
  return candidate;
}

// Cut a video file from start to end (source seconds) without quality loss.
async function cutClip(item, start, end, workFolder) {
  const layer = item.layer;
  setItem(item, "preparing", `Reading ${layer.name}…`);
  const clip = path.join(workFolder, "source.mkv");
  // Start on the source frame After Effects shows at the in point (it rounds down), and
  // shift the result by the remainder so every in-between lands at its true time.
  const firstFrame = Math.floor(start * layer.fps + 1e-6);
  const clipStart = firstFrame / layer.fps;
  // One extra source frame past the out point so the last in-betweens can be made.
  const duration = end - clipStart + 1 / layer.fps;
  const filters = [];
  if (!layer.project) {
    // At the end of the file there is no such frame: repeat the last one, or the result would
    // stop early and leave the end of the layer empty. "-t" drops what isn't needed.
    filters.push("tpad=stop_mode=clone:stop=2");
    const fit = await evalHost(`oni_fitSize(${state.selection.comp.id}, ${layer.id})`).catch((error) => ({ reason: error.message }));
    if (fit.width) filters.push(`scale=${fit.width}:${fit.height}:flags=lanczos+accurate_rnd+full_chroma_int`);
    log(fit.width ? `Size: ${fit.width}x${fit.height}, as shown in the composition` : `Size: as the video, ${fit.reason}`);
  }
  await run(state.engine.ffmpeg, [
    "-v", "error", "-y",
    // Half a frame early, so the seek can't skip the first frame on rounding.
    "-ss", Math.max(0, (firstFrame - 0.5) / layer.fps).toFixed(6), "-i", layer.file,
    "-t", (duration + 0.5 / layer.fps).toFixed(6),
    "-map", "0:V:0", "-an", "-sn", "-dn", // V: not the cover art of a downloaded video
    ...(filters.length ? ["-vf", filters.join(",")] : []),
    "-c:v", "ffv1", "-level", "3",
    clip,
  ]);
  return { file: clip, clipStart, offset: Math.max(0, start - clipStart) };
}

async function prepareInput(item, workFolder) {
  const layer = item.layer;
  if (layer.kind === "footage") {
    return cutClip(item, layer.sourceStart, layer.sourceStart + layer.outPoint - layer.inPoint, workFolder);
  }
  if (layer.kind === "ramp") {
    const range = await evalHost(`oni_rampRange(${state.selection.comp.id}, ${layer.id})`);
    if (state.settings.frameRate === "comp") {
      // Enough frames for the slowest part of the ramp to have a new one on every comp frame.
      const needed = Math.ceil(state.selection.comp.fps / (range.speed * layer.fps) - 0.01);
      const multiplier = `${Math.min(MAX_RAMP_MULTIPLIER, Math.max(2, needed))}x`;
      item.target = { choice: multiplier, label: multiplier };
    }
    return cutClip(item, range.start, range.end, workFolder);
  }
  setItem(item, "rendering", `After Effects is rendering ${layer.name}…`);
  // Let the panel repaint before After Effects blocks while it renders.
  await new Promise((resolve) => setTimeout(resolve, 80));
  const renderer = layer.project ? `oni_renderItem(${layer.id}` : `oni_renderLayer(${state.selection.comp.id}, ${layer.id}`;
  const rendered = await evalHost(`${renderer}, ${hostString(path.join(workFolder, "render"))})`);
  return { file: rendered.file, offset: 0 };
}

async function interpolateLayer(item, folder) {
  const layer = item.layer;
  log(`Interpolating ${layer.name} (${layer.kind}, ${formatFps(layer.fps)} fps)`);
  const workFolder = fs.mkdtempSync(path.join(os.tmpdir(), "oniflow-ae-"));
  try {
    const { file: input, offset, clipStart } = await prepareInput(item, workFolder);
    const target = item.target; // a speed ramp picks its frame rate while it is read
    if (state.cancelled) throw new Error("Cancelled.");
    const safeName = layer.name.replace(/\.[a-z0-9]{2,4}$/i, "").replace(/[\\/:*?"<>|]+/g, "_").trim() || "layer";
    const format = state.settings.outputFormat === "mov" ? "mov" : "mp4";
    const output = uniquePath(folder, `${safeName}_oniflow-${target.label}`, `.${format}`);
    const job = path.join(workFolder, "job.json");
    fs.writeFileSync(job, JSON.stringify({
      input,
      output,
      format,
      frame_rate: target.choice,
      quality: state.settings.quality,
      duplicate_frames: state.settings.useDuplicates ? state.settings.duplicateFrames : "Off",
      backend: state.settings.backend,
    }));
    log(`Settings: ${target.choice}, model ${state.settings.backend || "of the app"}, ${format}, TensorRT ${readAppSettings().tensorrt ? "on" : "off"}`);
    setItem(item, "loading", `Starting the Oniflow engine for ${layer.name}…`);
    let started = 0;
    await run(state.engine.python, [state.engine.app, "--ae-job", job], (line) => {
      // The frames wait for these; preparing is only needed the first time for every video size.
      if (line.includes("loading TensorRT")) setItem(item, item.status, "Loading TensorRT, can take a minute…");
      if (line.includes("preparing TensorRT")) setItem(item, item.status, "First time: preparing TensorRT, can take a few minutes…");
      if (line.includes("interpolating at half size")) item.halfSize = true;
      const match = line.match(PROGRESS_RE);
      if (!match) return;
      const now = Date.now();
      item.frames = Number(match[1]);
      item.total = Math.max(Number(match[2]), 1);
      // Measure speed from the first progress line, so loading the model doesn't count.
      if (!started) started = now - 1;
      else if (item.frames > 1) state.rate = item.frames / ((now - started) / 1000);
      setItem(item, "interpolating", `${layer.name} → ${target.choice}`);
    });
    if (!fs.existsSync(output)) throw new Error("Oniflow finished but the output file is missing.");
    if (layer.project) {
      setItem(item, "placing", "Importing the result into the project…");
      await evalHost(`oni_importResult(${hostString(output)})`);
    } else {
      setItem(item, "placing", "Adding the result to the composition…");
      const hide = state.settings.hideOriginal ? "true" : "false";
      if (layer.kind === "ramp") {
        await evalHost(`oni_placeRamp(${state.selection.comp.id}, ${layer.id}, ${hostString(output)}, ${hostString(target.label)}, ${clipStart}, ${hide})`);
      } else await evalHost(`oni_placeResult(${state.selection.comp.id}, ${layer.id}, ${hostString(output)}, ${hostString(layer.kind)}, ${hostString(target.label)}, ${offset}, ${hide})`);
    }
    setItem(item, "done");
    log(`Finished: ${output}`);
  } finally {
    removePath(workFolder);
  }
}

async function interpolate() {
  if (state.busy) return;
  await refreshSelection();
  const layers = usableLayers();
  if (!layers.length) return;
  setMessage("");
  if (state.settings.outputMode === "custom" && !state.settings.outputFolder) {
    setMessage("Pick a folder for the results in Settings, or save them in the project folder.", "error");
    return;
  }
  let queue;
  try {
    queue = layers.map((layer) => {
      const target = frameRateChoice(layer);
      // The engine reports progress in source frames (plus the extra frame past the out point).
      const expected = Math.max(1, Math.round((layer.outPoint - layer.inPoint) * layer.fps) + 1);
      return { layer, target, expected, frames: 0, total: 0, status: "waiting", detail: "" };
    });
  } catch (error) {
    setMessage(error.message, "error");
    return;
  }
  const folder = outputFolder();
  try {
    fs.mkdirSync(folder, { recursive: true });
  } catch (error) {
    setMessage(`The output folder could not be created:\n${folder}`, "error");
    return;
  }
  state.queue = queue;
  state.busy = true;
  log(`Oniflow ${state.engine.version}, After Effects ${hostVersion()}: ${queue.length} layer(s), saving in ${folder}`);
  state.cancelled = false;
  state.rate = 0;
  state.started = Date.now();
  $("cancel").disabled = false;
  $("job").classList.remove("hidden");
  renderSummary();
  renderJob();
  state.timer = setInterval(renderJob, 1000);
  const failures = [];
  // One clip at a time: the clips share the GPU, so running them side by side is not faster.
  for (const item of queue) {
    if (state.cancelled) {
      item.status = "cancelled";
      continue;
    }
    try {
      await interpolateLayer(item, folder);
    } catch (error) {
      item.error = error.message;
      log(`${state.cancelled ? "Cancelled" : "Failed"}: ${item.layer.name}: ${error.message}`);
      item.status = state.cancelled ? "cancelled" : "failed";
      if (!state.cancelled) failures.push(`${item.layer.name}: ${error.message}`);
    }
  }
  clearInterval(state.timer);
  state.busy = false;
  // The message below sums up the run, so the progress box can go.
  $("job").classList.add("hidden");
  const done = queue.filter((item) => item.status === "done").length;
  const elapsed = formatTime((Date.now() - state.started) / 1000);
  if (done) {
    const hidden = state.settings.hideOriginal ? " The originals are hidden." : "";
    const halves = queue.filter((item) => item.status === "done" && item.halfSize).map((item) => item.layer.name);
    const softer = halves.length ? `\nToo large for this graphics card's memory, so made at half size and enlarged: ${halves.join(", ")}` : "";
    const problems = failures.length ? `\n\n${failures.join("\n")}` : "";
    setMessage(`${done} layer${done > 1 ? "s" : ""} interpolated in ${elapsed}.${hidden}\nSaved in ${folder}${softer}${problems}`, failures.length ? "error" : "ok");
    if (state.settings.openFolder) childProcess.spawn("explorer", [folder], { detached: true }).unref();
  } else if (state.cancelled) {
    setMessage("Cancelled.");
  } else {
    setMessage(failures.join("\n\n"), "error");
  }
  state.selectionText = "";
  await refreshSelection();
  renderSummary();
}

function cancel() {
  state.cancelled = true;
  log("Cancel was pressed.");
  $("cancel").disabled = true;
  if (state.process) {
    childProcess.execFile("taskkill", ["/PID", String(state.process.pid), "/T", "/F"], { windowsHide: true }, () => {});
  }
}

// The panel only drives the Oniflow app (engine, models, license), so without the app it
// explains how to get it instead of showing controls that cannot work.
function showMissingApp() {
  $("tab-interpolate").classList.add("hidden");
  $("tab-settings").classList.add("hidden");
  $("settings-toggle").classList.add("hidden");
  $("missing").classList.remove("hidden");
  $("get-oniflow").addEventListener("click", () => {
    childProcess.spawn("explorer", [DOWNLOAD_URL], { detached: true, stdio: "ignore" }).unref();
  });
  $("check-again").addEventListener("click", () => {
    if (findEngine()) location.reload();
    else $("missing-hint").textContent = "Still not found. Finish installing Oniflow, then try again.";
  });
}

function openApp() {
  if (!state.engine || !state.engine.launcher) return;
  childProcess.spawn(state.engine.launcher, [], { cwd: state.engine.root, detached: true, stdio: "ignore" }).unref();
}

function openLogs() {
  const folder = path.dirname(LOG_FILE);
  // Explorer opens Documents instead of a folder that does not exist yet.
  try { fs.mkdirSync(folder, { recursive: true }); } catch (error) { /* Explorer shows what it can */ }
  childProcess.spawn("explorer", [folder], { detached: true }).unref();
}

// ---------- Start ----------

function start() {
  state.engine = findEngine();
  if (syncWithApp(state.engine)) return;
  const status = $("engine-status");
  if (state.engine) {
    status.querySelector("b").textContent = state.engine.version ? state.engine.version : "Connected";
    status.title = `Connected to the Oniflow app in ${state.engine.root}`;
  } else {
    status.querySelector("b").textContent = "Not connected";
    status.classList.add("bad");
    showMissingApp();
    return;
  }
  $("open-app").classList.toggle("hidden", !(state.engine && state.engine.launcher));
  loadPanelSettings();
  $("quality").addEventListener("change", () => setSetting("quality", $("quality").value));
  $("selection-summary").addEventListener("click", () => {
    state.showLayers = !state.showLayers;
    renderSelection();
  });
  buildSegmented("duplicate-frames", "duplicateFrames");
  buildSegmented("output-mode", "outputMode");
  buildSegmented("output-format", "outputFormat");
  $("settings-back").addEventListener("click", () => showTab("interpolate"));
  $("settings-toggle").addEventListener("click", () => showTab($("tab-settings").classList.contains("hidden") ? "settings" : "interpolate"));
  $("frame-rate").addEventListener("change", () => {
    $("custom-fps").classList.toggle("hidden", $("frame-rate").value !== "custom");
    setSetting("frameRate", $("frame-rate").value);
  });
  $("custom-fps").value = state.settings.customFps;
  fillModels();
  $("model").addEventListener("change", () => pickModelFamily($("model").value));
  $("custom-fps").addEventListener("input", () => setSetting("customFps", $("custom-fps").value.trim()));
  buildSegmented("bg-mode", "bgMode");
  buildSegmented("bg-effect", "bgEffect");
  buildSegmented("bg-texture", "bgTexture");
  buildSwatches();
  bindSlider("bg-amount", "bgAmount");
  bindSlider("bg-dim", "bgDim");
  $("bg-browse").addEventListener("click", browseBackground);
  $("use-duplicates").addEventListener("change", (event) => setSetting("useDuplicates", event.target.checked));
  $("hide-original").addEventListener("change", (event) => setSetting("hideOriginal", event.target.checked));
  $("open-folder").addEventListener("change", (event) => setSetting("openFolder", event.target.checked));
  $("browse").addEventListener("click", browseFolder);
  $("open-app").addEventListener("click", openApp);
  $("open-logs").addEventListener("click", openLogs);
  $("reset-settings").addEventListener("click", resetPanelSettings);
  $("interpolate").addEventListener("click", interpolate);
  $("smooth-remap").addEventListener("click", (event) => addRamp(event.currentTarget, false));
  $("smooth-remap-duplicates").addEventListener("click", (event) => addRamp(event.currentTarget, true));
  evalHost("oni_hasRamp()").then((found) => {
    state.effectMissing = !found.installed;
    $("live-tools").classList.toggle("hidden", !found.installed && !found.possible);
  }, () => {});
  $("cancel").addEventListener("click", cancel);
  $("message").addEventListener("click", () => setMessage());
  fillFrameRates();
  renderSettings();
  renderSummary();
  refreshSelection();
  // After Effects has no selection event, so ask while the panel is shown. (Pointer events
  // can't gate this: After Effects doesn't pass them to a panel that hasn't been clicked.)
  // The check is a tiny script, and a slow one is never stacked on top of another.
  setInterval(refreshSelection, 1200);
  window.addEventListener("focus", refreshSelection);
  document.documentElement.addEventListener("mousedown", refreshSelection);
  document.addEventListener("visibilitychange", () => {
    pauseBackgroundVideo();
    if (!document.hidden) refreshSelection();
  });
}

start();
