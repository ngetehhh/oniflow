// Runs inside After Effects (ExtendScript, ES3). Every kp* function returns a JSON string.

// The comment of a layer made by this panel starts with this. A layer per caption also lists
// its words there, as "seconds after the layer starts:characters before the word" (see kpCurrentWord),
// and ":letters before the word" where After Effects counts fewer letters, as in Thai or Hindi.
var KP_TAG = "OniCaption";
var KP_MARK = "// OniCaption\n"; // first line of the panel's expressions

function kpQuote(s) {
    return '"' + String(s).replace(/[\\"\u0000-\u001f\u007f-\uffff]/g, function (c) {
        return "\\u" + ("0000" + c.charCodeAt(0).toString(16)).slice(-4);
    }) + '"';
}

function kpRun(work) {
    try {
        return work();
    } catch (e) {
        return '{"error":' + kpQuote(e.message || e) + ',"line":' + (e.line || 0) + "}";
    }
}

function kpComp() {
    var comp = app.project.activeItem;
    if (!(comp instanceof CompItem)) throw new Error("Open a composition first.");
    return comp;
}

function kpCheckTiming(layer) {
    if (layer.timeRemapEnabled) throw new Error("This layer uses Time Remap. Render its audio to a file first.");
    if (layer.stretch <= 0) throw new Error("Reversed layers are not supported.");
}

// The selected (or only) audio/video layer and the part of its file that is audible in the comp.
// own: for a layer made by kpUseSound, take the one it was made from.
function kpSource(own) {
    return kpRun(function () {
        return kpDescribe(own);
    });
}

// The same for the panel to look at all the time: {} if there is none.
function kpClip() {
    try {
        return kpDescribe(true);
    } catch (e) {
        return "{}";
    }
}

function kpDescribe(own) {
    var comp = kpComp();
    var picked = comp.selectedLayers, layer = picked.length === 1 ? picked[0] : null, i;
    if (!layer || !kpPath(layer)) { // nothing useful selected: fine when there is only one choice
        var heard = [];
        for (i = 1; i <= comp.numLayers; i++) {
            var made = comp.layer(i).comment.indexOf("OniSound") === 0; // by kpUseSound
            if (kpPath(comp.layer(i)) && comp.layer(i).hasAudio && !made) heard.push(comp.layer(i));
        }
        if (heard.length !== 1) throw new Error("Select one audio or video layer in the timeline.");
        layer = heard[0];
    }
    var chosen = kpPath(layer);
    for (i = 1; own && i <= comp.numLayers; i++) {
        if (!kpReplaces(layer, comp.layer(i))) continue;
        layer = comp.layer(i);
        i = 0; // that one may be made from another
    }
    if (!layer.hasAudio) throw new Error("The selected layer has no audio.");
    if (layer.source.footageMissing) throw new Error("The source file of this layer is missing.");
    kpCheckTiming(layer);
    var speed = 100 / layer.stretch;
    var start = Math.max(0, (Math.max(0, layer.inPoint) - layer.startTime) * speed);
    var end = (Math.min(comp.duration, layer.outPoint) - layer.startTime) * speed;
    if (end <= start) throw new Error("This layer is outside the composition's duration.");
    var sounds = [];
    for (i = 1; i <= comp.numLayers; i++) {
        if (kpReplaces(comp.layer(i), layer)) sounds.push(kpQuote(kpPath(comp.layer(i))));
    }
    return "{" + [
        '"path":' + kpQuote(layer.source.file.fsName),
        '"name":' + kpQuote(layer.name),
        '"startTime":' + layer.startTime,
        '"inPoint":' + layer.inPoint,
        '"start":' + start,
        '"duration":' + (end - start),
        '"chosen":' + kpQuote(chosen), // the file of the selected layer itself
        '"sounds":[' + sounds.join(",") + "]" // the files heard in its place now
    ].join(",") + "}";
}

// Whether a layer was made by kpUseSound to be heard in place of another one.
function kpReplaces(layer, audio) {
    return kpPath(audio) !== "" && layer.comment === "OniSound @" + audio.source.id && layer.inPoint < audio.outPoint && layer.outPoint > audio.inPoint;
}

// Removes the layers heard in place of one, and those in place of them, such as the reverb of its vocals.
function kpRemoveSounds(comp, audio) {
    var found = [], i;
    for (i = 1; i <= comp.numLayers; i++) if (kpReplaces(comp.layer(i), audio)) found.push(comp.layer(i));
    for (i = 0; i < found.length; i++) {
        kpRemoveSounds(comp, found[i]);
        found[i].locked = false;
        found[i].remove();
    }
}

function kpPath(layer) {
    return layer instanceof AVLayer && layer.source && layer.source.file ? layer.source.file.fsName : "";
}

// Lets the user choose a folder, beginning at start. An empty path if they cancel.
function kpPickFolder(start) {
    return kpRun(function () {
        var title = "Choose where OniCaption saves sound files";
        var from = start ? new Folder(start) : null;
        var chosen = from && from.exists ? from.selectDlg(title) : Folder.selectDialog(title);
        return '{"path":' + kpQuote(chosen ? chosen.fsName : "") + "}";
    });
}

// Uses other sound in place of a layer's own. files: the path for "vocals", "music" or "whole", of what lies
// between source.start and source.start + source.duration. With none the layer is heard itself again.
// fresh: whether they were just made.
function kpUseSound(source, files, fresh) {
    return kpRun(function () {
        var comp = kpComp(), audio = kpFindLayer(comp, source), slow = audio.stretch / 100, i;
        app.beginUndoGroup("OniCaption: separate sound");
        try {
            var picked = comp.selectedLayers, chosen = picked.length === 1 ? picked[0].name : "", selected = audio;
            kpRemoveSounds(comp, audio);
            var all = ["whole", "music", "vocals"], kinds = [];
            for (i = 0; i < all.length; i++) if (files[all[i]]) kinds.push(all[i]);
            var names = {vocals: " (vocals)", music: " (instrumental)", whole: " (reverb)"};
            for (i = 0; i < kinds.length; i++) {
                var layer = comp.layers.add(kpFootage(files[kinds[i]], audio.source.parentFolder, fresh));
                layer.name = audio.name + names[kinds[i]];
                layer.comment = "OniSound @" + audio.source.id;
                layer.stretch = audio.stretch;
                layer.startTime = audio.startTime + source.start * slow;
                layer.inPoint = Math.max(layer.inPoint, audio.inPoint);
                layer.outPoint = Math.min(layer.outPoint, audio.outPoint);
                layer.moveAfter(audio);
                if (layer.name === chosen) selected = layer; // made again: stays the selected one
            }
            audio.audioEnabled = kinds.length === 0;
            picked = comp.selectedLayers;
            for (i = 0; i < picked.length; i++) picked[i].selected = false;
            selected.selected = true;
        } finally {
            app.endUndoGroup();
        }
        return '{"count":' + kinds.length + "}";
    });
}

// Where the playhead is, in seconds of the file; with seconds, moves it there first.
function kpPlayhead(source, seconds) {
    return kpRun(function () {
        var comp = kpComp(), audio = kpFindLayer(comp, source), slow = audio.stretch / 100;
        if (seconds !== null) comp.time = Math.max(0, Math.min(comp.duration - comp.frameDuration,
            Math.round((audio.startTime + seconds * slow) / comp.frameDuration) * comp.frameDuration));
        return '{"seconds":' + (comp.time - audio.startTime) / slow + "}";
    });
}

// The project's item for a file, imported if it is not there yet.
function kpFootage(path, folder, fresh) {
    var file = new File(path);
    for (var i = 1; i <= app.project.numItems; i++) {
        var item = app.project.item(i);
        if (!(item instanceof FootageItem) || !item.file || item.file.fsName !== file.fsName) continue;
        if (fresh) item.mainSource.reload();
        return item;
    }
    var added = app.project.importFile(new ImportOptions(file));
    added.parentFolder = folder;
    return added;
}

// What tells one project from another: its file, the run of After Effects it is open in, how much is in it.
function kpProject() {
    return kpRun(function () {
        if (!$.global.kpRunning) $.global.kpRunning = new Date().getTime();
        var project = app.project;
        return '{"file":' + (project.file ? kpQuote(project.file.fsName) : "null") +
            ',"session":' + $.global.kpRunning + ',"items":' + project.numItems + "}";
    });
}

// The files with captions in the open comp, to find their saved transcripts.
function kpPaths() {
    return kpRun(function () {
        var comp = app.project.activeItem, paths = [];
        for (var i = 1; comp instanceof CompItem && i <= comp.numLayers; i++) {
            var layer = comp.layer(i);
            if (kpPath(layer) && layer.hasAudio && kpMade(comp, layer).length) paths.push(kpQuote(kpPath(layer)));
        }
        return '{"paths":[' + paths.join(",") + "]}";
    });
}

// The shape of the open comp, for the small picture in the panel.
function kpPicture() {
    return kpRun(function () {
        var comp = app.project.activeItem;
        if (!(comp instanceof CompItem)) return "{}";
        return '{"width":' + comp.width * comp.pixelAspect + ',"height":' + comp.height + "}";
    });
}

// The layer may have moved since it was transcribed: take the closest use of the same file.
function kpClosest(comp, source) {
    var best = null, bestGap = Infinity;
    for (var i = 1; i <= comp.numLayers; i++) {
        var layer = comp.layer(i);
        if (kpPath(layer) !== source.path) continue;
        var gap = Math.abs(layer.startTime - source.startTime) + Math.abs(layer.inPoint - source.inPoint);
        if (gap < bestGap) { best = layer; bestGap = gap; }
    }
    return best;
}

function kpFindLayer(comp, source) {
    var best = kpClosest(comp, source);
    if (!best) throw new Error("Open a composition that uses \"" + source.name + "\".");
    kpCheckTiming(best);
    return best;
}

// What a layer made by this panel is: "caption" (one of many), "single" (all in one), "background"
// or "" for every other layer.
function kpKind(layer) {
    if (layer.comment.indexOf(KP_TAG) !== 0) return "";
    var rest = layer.comment.slice(KP_TAG.length).replace(/ @\d+$/, "");
    if (rest === "") return "single"; // no chained "? :", which ExtendScript reads from the left
    if (rest === " background") return "background";
    return "caption";
}

// Captions end their comment with " =start:end @number": where the panel put them, in seconds of the
// file, and the project's number of that file, so a composition can hold captions of several files.
function kpSetOwner(layer, audio) {
    var placed = "", at = kpInFile(layer, audio);
    if (kpKind(layer) === "caption") placed = " =" + at.start.toFixed(3) + ":" + at.end.toFixed(3);
    layer.comment = layer.comment.replace(/( =\S+)?( @\d+)?$/, "") + placed + " @" + audio.source.id;
}

function kpInFile(layer, audio) {
    var slow = audio.stretch / 100;
    return { start: (layer.inPoint - audio.startTime) / slow, end: (layer.outPoint - audio.startTime) / slow };
}

// Where the panel last put a caption; null for captions of older versions.
function kpPlaced(layer) {
    var placed = / =([\d.\-]+):([\d.\-]+) @\d+$/.exec(layer.comment);
    return placed && { start: Number(placed[1]), end: Number(placed[2]) };
}

// The selected caption, for the panel to show. moved: whether the user moved or trimmed it.
function kpSelected(source) {
    return kpRun(function () {
        var comp = app.project.activeItem;
        if (!(comp instanceof CompItem) || comp.selectedLayers.length !== 1) return "{}";
        var layer = comp.selectedLayers[0], owner = / @(\d+)$/.exec(layer.comment), audio = null;
        if (kpKind(layer) !== "caption" || !owner) return "{}";
        for (var i = 1; i <= comp.numLayers; i++) {
            var other = comp.layer(i);
            if (!other.source || other.source.id !== Number(owner[1])) continue;
            // The file may be used more than once: the caption lies within the right one.
            if (!audio || (layer.inPoint >= other.inPoint && layer.inPoint < other.outPoint)) audio = other;
        }
        if (!audio || !audio.stretch) return "{}";
        var at = kpInFile(layer, audio), placed = kpPlaced(layer) || at, near = comp.frameDuration / 2;
        return "{" + [
            '"id":' + layer.id,
            '"path":' + kpQuote(kpPath(audio)),
            '"text":' + kpQuote(layer.name.replace(/^\[KP\] /, "")),
            '"start":' + at.start,
            '"end":' + at.end,
            '"placed":' + placed.start,
            '"placedEnd":' + placed.end,
            '"moved":' + (Math.abs(at.start - placed.start) > near || Math.abs(at.end - placed.end) > near)
        ].join(",") + "}";
    });
}

// New times for captions that are there already. captions: as for kpCreate, each with was, its start
// in the file before. Everything but the time stays as it is.
function kpRetime(source, captions, style) {
    return kpRun(function () {
        var comp = kpComp(), audio = kpFindLayer(comp, source), made = kpMade(comp, audio), frame = comp.frameDuration;
        var found = [], i, k;
        for (i = 0; i < captions.length; i++) { // all before anything moves
            var best = null, bestGap = Infinity;
            for (k = 0; k < made.length; k++) {
                if (kpKind(made[k]) !== "caption" || made[k].name !== "[KP] " + captions[i].text) continue;
                var gap = Math.abs((kpPlaced(made[k]) || kpInFile(made[k], audio)).start - captions[i].was);
                if (gap < bestGap) { best = made[k]; bestGap = gap; }
            }
            found.push(best);
        }
        var count = 0;
        app.beginUndoGroup("OniCaption: change timing");
        try {
            for (i = 0; i < captions.length; i++) {
                var layer = found[i];
                if (!layer) continue;
                var timed = kpFrames(captions[i], audio, frame);
                kpPrepare(timed, captions[i], audio, comp);
                var locked = layer.locked;
                layer.locked = false;
                layer.startTime = timed.inPoint;
                layer.inPoint = timed.inPoint;
                layer.outPoint = timed.outPoint;
                layer.comment = KP_TAG + " " + timed.words;
                kpSetOwner(layer, audio);
                kpClearStyle(layer, style.shadow);
                kpApplyStyle(layer, style);
                layer.locked = locked;
                count++;
            }
        } finally {
            app.endUndoGroup();
        }
        return '{"count":' + count + "}";
    });
}

// The layers made by this panel in the comp; with audio, only those that belong to this layer,
// or with wholeFile, to any use of its file.
function kpMade(comp, audio, wholeFile) {
    var made = [], uses = {}, files = 0, i, layer;
    for (i = 1; i <= comp.numLayers; i++) {
        layer = comp.layer(i);
        if (!kpPath(layer) || !layer.hasAudio) continue;
        files++;
        uses[layer.source.id] = (uses[layer.source.id] || 0) + 1;
    }
    for (i = 1; i <= comp.numLayers; i++) {
        layer = comp.layer(i);
        var kind = kpKind(layer);
        if (!kind) continue;
        if (audio) {
            var owner = / @(\d+)$/.exec(layer.comment), id = owner && Number(owner[1]);
            var known = Boolean(id && uses[id]);
            if (known && id !== audio.source.id) continue;
            // Made by an older version, or the file is used more than once: go by the time.
            var alone = known ? wholeFile || uses[id] === 1 : files === 1;
            if (!alone && kind !== "background" &&
                (layer.inPoint < audio.inPoint - comp.frameDuration || layer.inPoint >= audio.outPoint)) continue;
        }
        made.push(layer);
    }
    return made;
}

function kpRemoveCaptions(comp, audio) {
    var made = kpMade(comp, audio), removed = 0;
    for (var i = made.length - 1; i >= 0; i--) {
        if (kpKind(made[i]) !== "background") removed++;
        made[i].locked = false;
        made[i].remove();
    }
    return removed;
}

// percent: the size chosen in the panel
function kpFontSize(comp, percent) {
    return Math.round(Math.min(comp.width, comp.height) * 0.075 * percent / 100);
}

function kpTextProperty(layer) {
    return layer.property("ADBE Text Properties").property("ADBE Text Document");
}

// Fonts of Windows that together cover nearly every language.
var KP_FONTS = ["SegoeUI-Bold", "YuGothic-Bold", "MicrosoftYaHei-Bold", "MalgunGothicBold", "NirmalaUI-Bold",
    "LeelawadeeUI-Bold", "MyanmarText-Bold", "Ebrima-Bold"];

// The font for these captions: the one from the Character panel, unless it lacks the letters of more
// than a tenth of them. After Effects would leave gaps or mix fonts then.
function kpFont(wanted, captions) {
    if (!app.fonts || !app.fonts.getFontsByPostScriptName) return wanted; // before After Effects 24
    function missing(name) {
        var font = app.fonts.getFontsByPostScriptName(name)[0], count = 0;
        if (!font || !font.hasGlyphsFor) return captions.length;
        for (var i = 0; i < captions.length; i++) {
            var letters = captions[i].text.replace(/[\s!-@\[-`{-~\u00a0-\u00bf\u200b-\u206f\u2e80-\u303f\uff00-\uff20]/g, "");
            if (letters && !font.hasGlyphsFor(letters)) count++;
        }
        return count;
    }
    var best = wanted, fewest = missing(wanted);
    if (fewest <= captions.length / 10) return wanted;
    for (var i = 0; i < KP_FONTS.length && fewest; i++) {
        var count = missing(KP_FONTS[i]);
        if (count < fewest) {
            best = KP_FONTS[i];
            fewest = count;
        }
    }
    return best;
}

// A new text layer for these captions, still with only a dot: After Effects has drawn the letters of
// a longer text wrongly in the captions copied from it (small ones, or from another font, with All
// Caps on).
function kpAddText(comp, captions) {
    var layer = comp.layers.addText(".");
    var prop = kpTextProperty(layer);
    var doc = prop.value, font = kpFont(doc.font, captions); // style comes from the Character panel
    if (font !== doc.font) doc.font = font;
    doc.applyFill = true;
    doc.fillColor = [1, 1, 1];
    doc.justification = ParagraphJustification.CENTER_JUSTIFY;
    prop.setValue(doc);
    layer.comment = KP_TAG;
    layer.startTime = 0; // After Effects starts new layers at the current time
    return layer;
}

var KP_WIDE = /[\u1100-\u11ff\u2e80-\uffff]/; // Chinese, Japanese, Korean: about twice as wide
// Written without spaces between words: Thai, Lao, Tibetan, Burmese, Khmer, Chinese and Japanese.
var KP_SPACELESS = /[\u0e00-\u109f\u1780-\u17ff\u2e80-\u312f\u31f0-\u9fff\uf900-\ufaff\uff00-\uffef]/;

// Cuts a caption into the pieces between which a line may break. letters: how many letters come
// before each word, which only text without spaces needs; when unknown, its lines stay whole.
function kpPieces(text, letters) {
    var lines = text.split(/[\r\n]+/), joined = lines[0], i;
    for (i = 1; i < lines.length; i++) {
        var close = KP_SPACELESS.test(joined.slice(-1)) || KP_SPACELESS.test(lines[i].charAt(0));
        joined += (close ? "" : " ") + lines[i];
    }
    if (!KP_SPACELESS.test(joined)) return joined.match(/\S+\s*/g) || [""];
    if (!letters) return lines;
    var pieces = [], count = 0, word = 1;
    for (i = 0; i < joined.length; i++) {
        var c = joined.charAt(i);
        if (/\S/.test(c)) {
            while (word < letters.length && letters[word] < count) word++;
            if (!pieces.length || letters[word] === count) pieces.push("");
            count++;
        }
        if (pieces.length) pieces[pieces.length - 1] += c;
    }
    return pieces.length ? pieces : [""];
}

// The length of a text, in average Latin letters.
function kpUnits(text) {
    var units = 0;
    for (var i = 0; i < text.length; i++) units += KP_WIDE.test(text.charAt(i)) ? 1.8 : 1;
    return units;
}

// perLine: how many average Latin letters fit on a line
function kpWrap(pieces, perLine) {
    var lines = [""], used = 0;
    for (var i = 0; i < pieces.length; i++) {
        var piece = pieces[i].replace(/\s+$/, ""), width = kpUnits(piece);
        if (used && used + width > perLine) {
            lines.push("");
            used = 0;
        }
        lines[lines.length - 1] += pieces[i];
        used += width + pieces[i].length - piece.length;
    }
    for (i = 0; i < lines.length; i++) lines[i] = lines[i].replace(/\s+$/, "");
    return lines;
}

// The Character panel can also scale letters; line spacing and effects have to follow that.
function kpTextHeight(doc) {
    return doc.fontSize * (doc.verticalScale || 1);
}

var KP_LINE = 0.72; // how much of the picture's width a line may take before it breaks

// Breaks a caption into lines and shrinks it if it still would not fit the picture. Returns its
// position. layout: {size, x, y} in percent; write(doc) sets the text, measure() gives its box.
function kpFit(comp, doc, pieces, layout, write, measure) {
    var perLine = Infinity, widest = comp.width * 0.9, narrowed = false, lines, box, height;
    doc.fontSize = kpFontSize(comp, layout.size);
    for (var attempt = 0; attempt < 7; attempt++) {
        lines = kpWrap(pieces, perLine);
        height = kpTextHeight(doc);
        doc.text = lines.join("\r");
        doc.leading = height * 1.2;
        write(doc);
        box = measure();
        if (perLine === Infinity && box.width > comp.width * KP_LINE && pieces.length > 1) {
            perLine = kpUnits(lines[0]) * comp.width * KP_LINE / box.width; // now the font is known
            continue;
        }
        var over = Math.max(box.width / widest, lines.length * height * 1.2 / (comp.height * 0.9));
        if (over <= 1) break;
        if (!narrowed && box.width > widest && pieces.length > 1) {
            narrowed = true;
            perLine *= 0.95 * widest / box.width; // this line has wide letters
        } else {
            doc.fontSize /= over * 1.01;
            perLine *= over;
        }
    }
    var edge = 0.04, block = (lines.length - 1) * height * 1.2;
    var x = Math.min(comp.width * (1 - edge) - box.left - box.width, comp.width * layout.x / 100);
    x = Math.max(comp.width * edge - box.left, x);
    // The middle of the lines, not of the letters in them: "aku" and "ayo" share a baseline.
    var y = comp.height * layout.y / 100 + height * 0.35 - block / 2;
    y = Math.max(comp.height * edge + height * 0.8, Math.min(comp.height * (1 - edge) - block - height * 0.25, y));
    return [x, y];
}

// Gives captions the size and position from the panel. Captions the user animated stay as they are.
// caption: its text, if that is not on the layer yet
function kpPlace(layer, layout, caption) {
    var comp = layer.containingComp, text = kpTextProperty(layer);
    var transform = layer.property("ADBE Transform Group");
    var anchor = transform.property("ADBE Anchor Point"), position = transform.property("ADBE Position");
    if (kpKind(layer) === "single") return kpPlaceSingle(comp, layer, text, position, layout);
    if (text.numKeys || anchor.numKeys || position.numKeys || position.dimensionsSeparated) return;
    var doc = text.value;
    var at = kpFit(comp, doc, kpPieces(caption || doc.text, kpWords(layer).letters), layout,
        function (doc) { text.setValue(doc); },
        function () { return layer.sourceRectAtTime(0, false); });
    // Centre the anchor point, so scaling and shaking happen around the middle of the text.
    var box = layer.sourceRectAtTime(0, false);
    var x = box.left + box.width / 2, y = box.top + box.height / 2;
    anchor.setValue([x, y]);
    position.setValue([at[0] + x, at[1] + y]);
}

// words: per text keyframe, the letters before each word, if known
function kpPlaceSingle(comp, layer, text, position, layout, words) {
    if (position.dimensionsSeparated) return;
    for (var i = 1; i <= text.numKeys; i++) {
        var doc = text.keyValue(i), time = text.keyTime(i);
        if (!doc.text) continue;
        var at = kpFit(comp, doc, kpPieces(doc.text, words && words[i]), layout,
            function (doc) { text.setValueAtKey(i, doc); },
            function () { return layer.sourceRectAtTime(time, false); });
        position.setValueAtTime(time, at);
        var key = position.nearestKeyIndex(time);
        position.setInterpolationTypeAtKey(key, KeyframeInterpolationType.HOLD, KeyframeInterpolationType.HOLD);
    }
}

// The layer that kpAddCaption copies, because After Effects copies far faster than it adds. It has
// the shadow, and the whole style unless that changes the text, which has to be measured first.
function kpTemplate(comp, captions, style) {
    var layer = kpAddText(comp, captions);
    layer.name = "OniCaption";
    // Off the screen: After Effects gets very slow when all new captions show at the current time.
    layer.inPoint = comp.duration - comp.frameDuration;
    layer.comment = KP_TAG + " 0:0";
    kpPlace(layer, style.layout);
    kpApplyStyle(layer, style);
    var copyable = !kpTextProperty(layer).expression &&
        !layer.property("ADBE Text Properties").property("ADBE Text Animators").numProperties;
    if (!copyable) kpClearStyle(layer, style.shadow);
    return { layer: layer, copyable: copyable, size: kpTextProperty(layer).value.fontSize };
}

function kpAddCaption(template, caption, style) {
    var layer = template.layer.duplicate(); // lands right above the template, below the earlier ones
    layer.startTime = caption.inPoint; // before anything else, see kpTemplate
    layer.inPoint = caption.inPoint;
    layer.outPoint = caption.outPoint;
    layer.name = "[KP] " + caption.text;
    layer.comment = KP_TAG + " " + caption.words;
    kpPlace(layer, style.layout, caption.text);
    if (template.copyable && kpTextProperty(layer).value.fontSize === template.size) return layer;
    kpClearStyle(layer, style.shadow);
    kpApplyStyle(layer, style);
    return layer;
}

// The words listed in a caption layer's comment.
function kpWords(layer) {
    var starts = [], letters = [], shapes = [], items = layer.comment.slice(KP_TAG.length + 1).replace(/ [=@].*$/, "").split(",");
    for (var i = 0; i < items.length; i++) {
        var pair = items[i].split(":");
        starts.push(Number(pair[0]));
        letters.push(Number(pair[1]));
        shapes.push(Number(pair[2] || pair[1]));
    }
    return { starts: starts, letters: letters, shapes: shapes };
}

// Start of an expression: finds i, the word being spoken, and letters, where each word begins.
function kpCurrentWord(layer) {
    var words = kpWords(layer);
    words.letters.push(9999); // the last word runs to the end
    // Counted from the layer's start, which stays when its in point is trimmed. Captions of older
    // versions all start at 0.
    var from = / @\d+$/.test(layer.comment) && !kpPlaced(layer) ? "inPoint" : "startTime";
    return KP_MARK + "var from = " + from + ", starts = [" + words.starts.join(", ") + "];\n" +
        "var letters = [" + words.letters.join(", ") + "];\n" +
        "var i = 0;\nwhile (i < starts.length - 1 && time - " + from + " >= starts[i + 1] - 0.001) i++;\n";
}

// keepShadow: leave the shadow, which is slow to add
function kpClearStyle(layer, keepShadow) {
    var transform = layer.property("ADBE Transform Group"), i;
    var names = ["ADBE Position", "ADBE Scale", "ADBE Rotate Z", "ADBE Opacity"];
    for (i = 0; i < names.length; i++) {
        var prop = transform.property(names[i]);
        if (prop.expression.indexOf(KP_MARK.slice(0, -1)) === 0) prop.expression = "";
    }
    var source = kpTextProperty(layer);
    if (source.expression.indexOf(KP_MARK.slice(0, -1)) === 0) source.expression = "";
    var groups = [
        layer.property("ADBE Effect Parade"),
        layer.property("ADBE Text Properties").property("ADBE Text Animators")
    ];
    for (var g = 0; g < groups.length; g++) {
        for (i = groups[g].numProperties; i >= 1; i--) {
            var name = groups[g].property(i).name;
            if (name.indexOf(KP_TAG) === 0 && !(keepShadow && /DropShadow$|Drop Shadow$/.test(name))) {
                groups[g].property(i).remove();
            }
        }
    }
}

// Start of the expressions that move a whole caption. They count from the layer's own in point,
// so captions can be moved and trimmed freely, and they get shorter on short captions.
// p goes from 0 to 1 while the caption enters; u does the same more slowly, for bounces.
var KP_ENTER = KP_MARK + "var t = time - inPoint, lasts = outPoint - inPoint;\n" +
    "var d = Math.min(0.25, lasts * 0.4), p = Math.min(1, Math.max(0, t / d));\n" +
    "var u = Math.min(1, Math.max(0, t / Math.min(0.6, lasts * 0.8)));\n";
// The same for single letters: q goes from 0 to 1 for each letter, one after another.
var KP_LETTER = KP_MARK + "var t = time - inPoint + thisComp.frameDuration;\n" +
    "var d = Math.min(0.6, (outPoint - inPoint) * 0.6);\n" +
    "var q = Math.min(1, Math.max(0, (t / d - (textIndex - 1) / textTotal * 0.6) / 0.4));\n";
var KP_SOFT = "(0.15 + 0.85 * p)"; // opacity of text that moves in; a full fade in replaces it
// Letters turn solid early in their move: while they are see-through, the shadow darkens them.
var KP_APPEAR = "100 * (1 - Math.min(1, q * 4));";

// For styles that also leave: e goes from 0 to 1 while the caption goes away, and "away" from 1 to 0
// while it enters and on to -1 while it leaves.
var KP_LEAVE = "var e = Math.min(1, Math.max(0, 1 - (outPoint - time) / d));\n" +
    "var away = Math.pow(1 - p, 3) - Math.pow(e, 3), part = Math.abs(away);\n";
var KP_SOFT_BOTH = "(1 - Math.max(Math.pow(1 - p, 2), Math.pow(Math.max(0, 1 - (outPoint - time) / d), 2)))";
// For words that enter when they are spoken: q goes from 0 to 1.
var KP_WORD = "var q = Math.min(1, Math.max(0, (time - from - (k ? starts[k] : 0) + thisComp.frameDuration) / 0.2));\n";

// How strong the style being applied is: 1 is normal, 0 takes the movement away.
var kpStrength = 1;

// value: lines of code; the last one is the new value
function kpMove(layer, name, value) {
    if (kpStrength !== 1 && name !== "ADBE Opacity") {
        var cut = value.lastIndexOf("\n") + 1;
        value = value.slice(0, cut) + "var moved = " + value.slice(cut) +
            "\nvar result = value + (moved - value) * " + kpStrength + ";\n" +
            (name === "ADBE Scale" ? "[Math.max(0, result[0]), Math.max(0, result[1])];" : "result;");
    }
    layer.property("ADBE Transform Group").property(name).expression = KP_ENTER + value;
}

// A number, such as an opacity of 15 percent, moved closer to or further from normal.
function kpTowards(normal, value) {
    return Math.max(0, normal + (value - normal) * kpStrength);
}

function kpDim(factor) {
    return kpStrength === 1 ? factor : "Math.max(0, 1 - (1 - " + factor + ") * " + kpStrength + ")";
}

function kpText(layer, code) {
    kpTextProperty(layer).expression = code;
}

// Adds an effect. values: {number of the property: value, or expression text}
function kpEffect(layer, type, name, values) {
    var effect = layer.property("ADBE Effect Parade").addProperty(type);
    effect.name = KP_TAG + " " + name;
    for (var number in values) {
        var prop = effect.property(type + "-" + number);
        if (typeof values[number] === "string") prop.expression = KP_ENTER + values[number];
        else prop.setValue(values[number]);
    }
}

function kpDropShadow(layer, name, color, direction, distance, softness) {
    kpEffect(layer, "ADBE Drop Shadow", name, {
        "0001": color, "0002": 255, "0003": direction, "0004": distance, "0005": softness
    });
}

// Adds a text animator and returns its selector. looks: {property: value}
function kpAnimator(layer, looks, selector) {
    var animators = layer.property("ADBE Text Properties").property("ADBE Text Animators");
    var animator = animators.addProperty("ADBE Text Animator");
    animator.name = KP_TAG;
    var index = animator.propertyIndex;
    for (var look in looks) {
        // Adding a property invalidates earlier references, so look the animator up each time.
        animators.property(index).property("ADBE Text Animator Properties").addProperty(look).setValue(looks[look]);
    }
    return animators.property(index).property("ADBE Text Selectors").addProperty(selector);
}

// Applies the strength to the looks; of a color, letters get less or more instead. Opacity only
// hides letters that are still to come, except where a style uses kpTowards itself.
function kpScaleLooks(looks, amount) {
    if (kpStrength === 1) return amount;
    for (var look in looks) {
        var value = looks[look];
        if (look === "ADBE Text Fill Color") {
            var cut = amount.lastIndexOf("\n") + 1;
            amount = amount.slice(0, cut) + "var part = " + amount.slice(cut) + "\nMath.min(100, part * " + kpStrength + ");";
        } else if (look === "ADBE Text Scale 3D") {
            looks[look] = [kpTowards(100, value[0]), kpTowards(100, value[1]), 100];
        } else if (value instanceof Array) {
            looks[look] = [];
            for (var i = 0; i < value.length; i++) looks[look].push(value[i] * kpStrength);
        } else if (look === "ADBE Text Skew") {
            looks[look] = Math.min(70, value * kpStrength); // the most After Effects allows
        } else if (look === "ADBE Text Rotation" || look === "ADBE Text Tracking Amount") {
            looks[look] = value * kpStrength;
        }
    }
    return amount;
}

// amount: expression for how much of the looks each letter gets, from 0 to 100
function kpLetters(layer, looks, amount) {
    amount = kpScaleLooks(looks, amount);
    kpAnimator(layer, looks, "ADBE Text Expressible Selector")
        .property("ADBE Text Expressible Amount").expression = KP_LETTER + amount;
}

// The same with k, the word the letter is in, next to i, the word being spoken.
function kpSpoken(layer, looks, amount) {
    amount = kpScaleLooks(looks, amount);
    var selector = kpAnimator(layer, looks, "ADBE Text Expressible Selector");
    selector.property("ADBE Text Range Type2").setValue(2); // characters excluding spaces
    selector.property("ADBE Text Expressible Amount").expression = kpCurrentWord(layer) +
        "var shapes = [" + kpWords(layer).shapes.join(", ") + "], k = 0;\n" +
        "while (k < starts.length - 1 && textIndex - 1 >= shapes[k + 1]) k++;\n" + amount;
}

// Letter spacing like After Effects' Increase and Decrease Tracking presets, which use 40, over
// the whole caption and only as far as the picture is wide. Tracking ignores the letters' own
// scale, hence size / fontSize. part: expression from 0 to 1
function kpTrack(layer, size, part) {
    var comp = layer.containingComp, doc = kpTextProperty(layer).value, lines = doc.text.split("\r"), longest = 0;
    for (var i = 0; i < lines.length; i++) longest = Math.max(longest, lines[i].length + 1);
    var x = layer.property("ADBE Transform Group").property("ADBE Position").valueAtTime(layer.inPoint, true)[0];
    var room = 2 * (Math.min(x, comp.width - x) - comp.width * 0.04) - layer.sourceRectAtTime(layer.inPoint, false).width;
    var most = Math.max(0, Math.min(40 * size / doc.fontSize * kpStrength, room / (longest * doc.fontSize * 0.01)));
    var animators = layer.property("ADBE Text Properties").property("ADBE Text Animators");
    var animator = animators.addProperty("ADBE Text Animator");
    animator.name = KP_TAG;
    animator.property("ADBE Text Animator Properties").addProperty("ADBE Text Tracking Amount").expression =
        KP_ENTER + most.toFixed(2) + " * " + part + ";";
}

// Letters settle one by one; until then each shows a random letter from a pool.
function kpScramble(layer, pool) {
    kpText(layer, KP_MARK + "var full = value.toString(), letters = " + pool + ", out = '';\n" +
        "var done = (time - inPoint) / Math.min(0.5, (outPoint - inPoint) * 0.6) * full.length;\n" +
        "for (var k = 0; k < full.length; k++) {\n" +
        "  var c = full.charAt(k);\n" +
        "  if (k >= done && /\\S/.test(c)) {\n" +
        "    var r = Math.sin((k + 1) * 12.9898 + Math.floor(time * 20) * 78.233) * 43758.5453;\n" +
        "    c = letters.charAt(Math.floor((r - Math.floor(r)) * letters.length));\n" +
        "  }\n  out += c;\n}\nout;");
}

// strength: expression
function kpGlow(layer, color, strength) {
    kpDropShadow(layer, "Glow 1", color, 0, 0, 15 * kpStrength + " * " + strength);
    kpDropShadow(layer, "Glow 2", color, 0, 0, 60 * kpStrength + " * " + strength);
}

// Every style gets the layer, the chosen color, the size of the text and a list of opacity
// factors to add to. The names are the ones in panel/styles.js.
var KP_STYLES = {
    none: function () {},

    // The whole caption enters
    pop: function (layer) {
        kpMove(layer, "ADBE Scale", "value * (0.4 + 0.6 * (1 + 2.7 * Math.pow(p - 1, 3) + 1.7 * Math.pow(p - 1, 2)));");
    },
    bounce: function (layer) {
        kpMove(layer, "ADBE Scale", "u < 1 ? value * (1 - 0.7 * Math.exp(-7 * u) * Math.cos(15 * u)) : value;");
    },
    jelly: function (layer) {
        kpMove(layer, "ADBE Scale", "var j = u < 1 ? 0.35 * Math.exp(-4 * u) * Math.cos(19 * u) : 0;\n" +
            "[value[0] * (1 - j), value[1] * (1 + j)];");
    },
    slam: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "value * (1 + 1.3 * Math.pow(1 - p, 3));");
        kpMove(layer, "ADBE Position", "var hit = t > d ? thisComp.height * 0.012 * Math.exp(-12 * (t - d)) : 0;\n" +
            "value + [hit * Math.sin(t * 95), hit * Math.cos(t * 80)];");
        opacity.push(KP_SOFT);
    },
    zoomout: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "value * (1 + 0.4 * Math.pow(1 - u, 3));");
        opacity.push(KP_SOFT);
    },
    slowzoom: function (layer) {
        kpMove(layer, "ADBE Scale", "value * (1 + 0.12 * t / lasts);");
    },
    increase: function (layer, color, size) {
        kpTrack(layer, size, "Math.min(1, Math.max(0, t / lasts))");
    },
    decrease: function (layer, color, size) {
        kpTrack(layer, size, "(1 - Math.min(1, Math.max(0, t / lasts)))");
    },
    stretch: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "var s = Math.pow(1 - p, 3);\n[value[0] * (1 + 0.6 * s), value[1] * (1 - 0.8 * s)];");
        opacity.push(KP_SOFT);
    },
    // Only the width or height turns: a real 3D layer would come apart from the flat background.
    flip: function (layer) {
        kpMove(layer, "ADBE Scale", "[value[0] * Math.sin((0.1 + 0.9 * p) * Math.PI / 2), value[1]];");
    },
    flipup: function (layer) {
        kpMove(layer, "ADBE Scale", "[value[0], value[1] * Math.sin((0.1 + 0.9 * p) * Math.PI / 2)];");
    },
    rise: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value + [0, thisComp.height * 0.06 * Math.pow(1 - p, 3)];");
        opacity.push(KP_SOFT);
    },
    drop: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [0, thisComp.height * 0.12 * Math.pow(1 - p, 3)];");
        opacity.push(KP_SOFT);
    },
    ball: function (layer) {
        kpMove(layer, "ADBE Position", "value - [0, u < 1 ? thisComp.height * 0.16 * Math.exp(-3.5 * u) * " +
            "Math.abs(Math.cos(u * 3.5 * Math.PI)) : 0];");
    },
    slide: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [thisComp.width * 0.2 * Math.pow(1 - p, 3), 0];");
        kpMove(layer, "ADBE Scale", "value * (1 - 0.3 * Math.pow(1 - p, 3));");
        opacity.push(KP_SOFT);
    },
    slideright: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value + [thisComp.width * 0.2 * Math.pow(1 - p, 3), 0];");
        kpMove(layer, "ADBE Scale", "value * (1 - 0.3 * Math.pow(1 - p, 3));");
        opacity.push(KP_SOFT);
    },
    whip: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value + [thisComp.width * 0.5 * Math.pow(1 - p, 3), 0];");
        kpEffect(layer, "ADBE Motion Blur", "Motion Blur", {
            "0001": 90, "0002": kpStrength + " * thisComp.width * 0.08 * Math.pow(1 - p, 2);"
        });
        opacity.push(KP_SOFT);
    },
    spin: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Rotate Z", "value - 180 * Math.pow(1 - u, 3);");
        kpMove(layer, "ADBE Scale", "value * (1 - 0.9 * Math.pow(1 - u, 1.5));");
        opacity.push(KP_SOFT);
    },
    roll: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [thisComp.width * 0.25 * Math.pow(1 - u, 3), 0];");
        kpMove(layer, "ADBE Rotate Z", "value - 25 * Math.pow(1 - u, 3);");
        opacity.push(KP_SOFT);
    },
    swing: function (layer) {
        kpMove(layer, "ADBE Rotate Z", "u < 1 ? value + 14 * Math.exp(-4 * u) * Math.cos(15 * u) : value;");
    },
    blur: function (layer, color, size, opacity) {
        kpEffect(layer, "ADBE Gaussian Blur 2", "Blur", { "0001": kpStrength + " * thisComp.height * 0.05 * Math.pow(1 - p, 2);" });
        opacity.push(KP_SOFT);
    },
    pixel: function (layer, color, size) {
        var block = " / (1 + " + Math.round(size * 0.35 * kpStrength) + " * (1 - u));";
        kpEffect(layer, "ADBE Mosaic", "Pixel", { "0001": "thisComp.width" + block, "0002": "thisComp.height" + block });
    },
    tracking: function (layer, color, size, opacity) {
        kpLetters(layer, { "ADBE Text Tracking Amount": 40 * size / kpTextProperty(layer).value.fontSize }, "100 * Math.pow(1 - Math.min(1, t / d), 3);");
        opacity.push(KP_SOFT);
    },

    zoomin: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "value * (1 - 0.6 * Math.pow(1 - u, 3));");
        opacity.push(KP_SOFT);
    },
    elastic: function (layer) {
        kpMove(layer, "ADBE Scale", "u < 1 ? value * (1 - Math.exp(-5 * u) * Math.cos(24 * u)) : value;");
    },
    squash: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [0, thisComp.height * 0.15 * (1 - p * p)];");
        kpMove(layer, "ADBE Scale", "var s = t > d ? 0.35 * Math.exp(-9 * (t - d)) * Math.cos(22 * (t - d)) : 0;\n" +
            "[value[0] * (1 + s), value[1] * (1 - s)];");
        opacity.push(KP_SOFT);
    },
    launch: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [0, thisComp.height * 0.25 * (2.7 * Math.pow(p - 1, 3) + 1.7 * Math.pow(p - 1, 2))];");
        opacity.push(KP_SOFT);
    },
    diagonal: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "var s = Math.pow(1 - p, 3);\nvalue + [-thisComp.width * 0.15 * s, thisComp.height * 0.12 * s];");
        opacity.push(KP_SOFT);
    },
    arc: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "var s = Math.pow(1 - u, 2);\n" +
            "value + [-thisComp.width * 0.18 * s, -thisComp.height * 0.14 * Math.sin(s * Math.PI)];");
        kpMove(layer, "ADBE Rotate Z", "value - 20 * Math.pow(1 - u, 2);");
        opacity.push(KP_SOFT);
    },
    spiral: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "var s = Math.pow(1 - u, 2) * thisComp.height * 0.14, a = u * 2 * Math.PI;\n" +
            "value + [s * Math.cos(a), s * Math.sin(a)];");
        kpMove(layer, "ADBE Scale", "value * (1 - 0.7 * Math.pow(1 - u, 2));");
        opacity.push(KP_SOFT);
    },
    tilt: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Rotate Z", "value - 12 * Math.pow(1 - p, 3);");
        kpMove(layer, "ADBE Position", "value + [0, thisComp.height * 0.07 * Math.pow(1 - p, 3)];");
        opacity.push(KP_SOFT);
    },
    hinge: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Rotate Z", "u < 1 ? value - 45 * Math.exp(-5 * u) * Math.cos(17 * u) : value;");
        opacity.push(KP_SOFT);
    },
    twirl: function (layer) {
        kpMove(layer, "ADBE Rotate Z", "value + 360 * Math.pow(1 - u, 3);");
        kpMove(layer, "ADBE Scale", "value * Math.max(0, 1 + 2.7 * Math.pow(u - 1, 3) + 1.7 * Math.pow(u - 1, 2));");
    },
    skid: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value - [u < 1 ? thisComp.width * 0.25 * Math.exp(-6 * u) * Math.cos(12 * u) : 0, 0];");
        opacity.push(KP_SOFT);
    },
    spring: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", "value + [0, u < 1 ? thisComp.height * 0.1 * Math.exp(-4.5 * u) * Math.cos(18 * u) : 0];");
        opacity.push(KP_SOFT);
    },
    doublepop: function (layer) {
        kpMove(layer, "ADBE Scale", "value * (1 + 0.3 * Math.pow(1 - u, 1.5) * Math.sin(u * 4 * Math.PI) - 0.5 * Math.pow(1 - p, 3));");
    },
    squeeze: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "var s = Math.pow(1 - p, 3);\n[value[0] * (1 - 0.8 * s), value[1] * (1 + 0.6 * s)];");
        opacity.push(KP_SOFT);
    },
    dissolve: function (layer, color, size) {
        kpEffect(layer, "ADBE Block Dissolve", "Dissolve", {
            "0001": kpStrength + " * 100 * (1 - u);", "0002": Math.max(1, size * 0.08), "0003": Math.max(1, size * 0.08)
        });
    },
    focus: function (layer, color, size, opacity) {
        kpEffect(layer, "ADBE Gaussian Blur 2", "Blur", { "0001": kpStrength + " * thisComp.height * 0.04 * Math.pow(1 - u, 2);" });
        kpMove(layer, "ADBE Scale", "value * (1 + 0.35 * Math.pow(1 - u, 3));");
        opacity.push(KP_SOFT);
    },
    stamp: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", "value * (1 + 1.2 * (1 - p * p));");
        kpMove(layer, "ADBE Rotate Z", "value - 14 * (1 - p * p) + (t > d ? 3 * Math.exp(-10 * (t - d)) * Math.sin(40 * (t - d)) : 0);");
        opacity.push(KP_SOFT);
    },
    lean: function (layer, color, size, opacity) {
        kpLetters(layer, { "ADBE Text Skew": 45 }, "100 * Math.pow(1 - Math.min(1, t / d), 3);");
        kpMove(layer, "ADBE Position", "value - [thisComp.width * 0.15 * Math.pow(1 - u, 3), 0];");
        opacity.push(KP_SOFT);
    },

    // Enters and leaves
    popout: function (layer) {
        kpMove(layer, "ADBE Scale", KP_LEAVE + "value * (1 - part);");
    },
    slidethrough: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", KP_LEAVE + "value - [thisComp.width * 0.25 * away, 0];");
        opacity.push(KP_SOFT_BOTH);
    },
    risethrough: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", KP_LEAVE + "value + [0, thisComp.height * 0.12 * away];");
        opacity.push(KP_SOFT_BOTH);
    },
    dropthrough: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Position", KP_LEAVE + "value - [0, thisComp.height * 0.12 * away];");
        opacity.push(KP_SOFT_BOTH);
    },
    zoomthrough: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", KP_LEAVE + "value * (1 - 0.7 * Math.max(0, away) + 1.2 * Math.max(0, -away));");
        opacity.push(KP_SOFT_BOTH);
    },
    spinthrough: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Rotate Z", KP_LEAVE + "value - 120 * away;");
        kpMove(layer, "ADBE Scale", KP_LEAVE + "value * (1 - 0.8 * part);");
        opacity.push(KP_SOFT_BOTH);
    },
    blurthrough: function (layer, color, size, opacity) {
        kpEffect(layer, "ADBE Gaussian Blur 2", "Blur", { "0001": KP_LEAVE + kpStrength + " * thisComp.height * 0.05 * part;" });
        opacity.push(KP_SOFT_BOTH);
    },
    flipthrough: function (layer) {
        kpMove(layer, "ADBE Scale", KP_LEAVE + "[value[0], value[1] * Math.cos(part * Math.PI / 2)];");
    },
    squeezeout: function (layer, color, size, opacity) {
        kpMove(layer, "ADBE Scale", KP_LEAVE + "[value[0] * (1 + 0.6 * part), value[1] * (1 - 0.9 * part)];");
        opacity.push(KP_SOFT_BOTH);
    },

    // Letter by letter
    typing: function (layer) {
        var typed = kpAnimator(layer, { "ADBE Text Opacity": 0 }, "ADBE Text Selector");
        typed.property("ADBE Text Range Advanced").property("ADBE Text Selector Smoothness").setValue(0);
        typed.property("ADBE Text Percent Start").expression = KP_MARK +
            "var n = text.sourceText.length;\n" +
            "var d = Math.min(n * 0.045, (outPoint - inPoint) * 0.7);\n" +
            "100 * Math.min(1, (Math.floor((time - inPoint) / d * n) + 1) / n);";
    },
    cursor: function (layer) {
        kpText(layer, KP_MARK + "var full = value.toString(), n = full.length;\n" +
            "var shown = Math.floor((time - inPoint) / Math.min(n * 0.045, (outPoint - inPoint) * 0.7) * n) + 1;\n" +
            "shown < n ? full.substr(0, shown) + '|' : full;");
    },
    scramble: function (layer) {
        kpScramble(layer, "full.replace(/\\s/g, '')"); // its own letters, so it works in any script
    },
    letterfade: function (layer) {
        kpLetters(layer, { "ADBE Text Opacity": kpTowards(100, 0) }, "100 * (1 - q);");
    },
    letterpop: function (layer) {
        kpLetters(layer, { "ADBE Text Scale 3D": [0, 0, 100] },
            "-100 * (2.7 * Math.pow(q - 1, 3) + 1.7 * Math.pow(q - 1, 2));");
    },
    letterrise: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, size * 0.7, 0] }, "100 * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterdrop: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, -size, 0] }, "100 * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterspin: function (layer) {
        kpLetters(layer, { "ADBE Text Rotation": -180, "ADBE Text Scale 3D": [0, 0, 100] }, "100 * Math.pow(1 - q, 2);");
    },
    letterblur: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Blur": [size * 0.3, size * 0.3] }, "100 * Math.pow(1 - q, 2);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    scatter: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [size * 3, size * 3, 0] },
            "var a = Math.sin(textIndex * 12.9898) * 43758.5453, b = Math.sin(textIndex * 78.233) * 43758.5453;\n" +
            "var away = 200 * Math.pow(1 - Math.min(1, t / d), 3);\n" +
            "[away * (a - Math.floor(a) - 0.5), away * (b - Math.floor(b) - 0.5), 0];");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, "100 * Math.pow(1 - Math.min(1, t / d), 2);");
    },

    letterslide: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [size * 1.2, 0, 0] }, "100 * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterzoom: function (layer) {
        kpLetters(layer, { "ADBE Text Scale 3D": [300, 300, 100] }, "100 * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterbounce: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, -size * 0.9, 0] },
            "q < 1 ? 100 * Math.exp(-3.5 * q) * Math.abs(Math.cos(q * 2.5 * Math.PI)) : 0;");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterflip: function (layer) {
        kpLetters(layer, { "ADBE Text Scale 3D": [0, 100, 100] }, "100 * Math.cos(q * Math.PI / 2);");
    },
    letterstretch: function (layer) {
        kpLetters(layer, { "ADBE Text Scale 3D": [100, 0, 100] },
            "-100 * (2.7 * Math.pow(q - 1, 3) + 1.7 * Math.pow(q - 1, 2));");
    },
    lettertilt: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Rotation": 60, "ADBE Text Position 3D": [0, size * 0.6, 0] }, "100 * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    letterskew: function (layer) {
        kpLetters(layer, { "ADBE Text Skew": 60 }, "100 * Math.pow(1 - q, 2);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    zipper: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, size * 0.8, 0] }, "(textIndex % 2 ? 100 : -100) * Math.pow(1 - q, 3);");
        kpLetters(layer, { "ADBE Text Opacity": 0 }, KP_APPEAR);
    },
    sparkle: function (layer) {
        kpLetters(layer, { "ADBE Text Opacity": kpTowards(100, 0) },
            "var r = Math.sin(textIndex * 12.9898) * 43758.5453;\n" +
            "100 * (1 - Math.min(1, Math.max(0, (t / d - (r - Math.floor(r)) * 0.7) / 0.3)));");
    },

    // Word by word, in time with the voice
    build: function (layer) {
        // Cutting the centred text after the spoken word makes it grow from the middle.
        kpText(layer, kpCurrentWord(layer) + "var full = value.toString(), seen = 0, end = 0;\n" +
            "while (end < full.length && seen < letters[i + 1]) {\n" +
            "  if (/\\S/.test(full.charAt(end))) seen++;\n  end++;\n}\nfull.substr(0, end);");
    },
    highlight: function (layer, color) {
        kpSpoken(layer, { "ADBE Text Fill Color": color }, "k === i ? 100 : 0;");
    },
    karaoke: function (layer, color) {
        kpSpoken(layer, { "ADBE Text Fill Color": color }, "k <= i ? 100 : 0;");
    },
    spotlight: function (layer) {
        kpSpoken(layer, { "ADBE Text Opacity": kpTowards(100, 30) }, "k === i ? 0 : 100;");
    },
    wordrise: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Position 3D": [0, size * 0.6, 0] }, KP_WORD + "100 * Math.pow(1 - q, 3);");
        kpSpoken(layer, { "ADBE Text Opacity": 0 }, KP_WORD + KP_APPEAR);
    },
    worddrop: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Position 3D": [0, -size * 0.8, 0] }, KP_WORD + "100 * Math.pow(1 - q, 3);");
        kpSpoken(layer, { "ADBE Text Opacity": 0 }, KP_WORD + KP_APPEAR);
    },
    wordslide: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Position 3D": [size * 1.2, 0, 0] }, KP_WORD + "100 * Math.pow(1 - q, 3);");
        kpSpoken(layer, { "ADBE Text Opacity": 0 }, KP_WORD + KP_APPEAR);
    },
    wordpop: function (layer) {
        kpSpoken(layer, { "ADBE Text Scale 3D": [0, 0, 100] },
            KP_WORD + "-100 * (2.7 * Math.pow(q - 1, 3) + 1.7 * Math.pow(q - 1, 2));");
    },
    wordfade: function (layer) {
        kpSpoken(layer, { "ADBE Text Opacity": kpTowards(100, 0) }, KP_WORD + "100 * (1 - q);");
    },
    wordblur: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Blur": [size * 0.35, size * 0.35] }, KP_WORD + "100 * Math.pow(1 - q, 2);");
        kpSpoken(layer, { "ADBE Text Opacity": 0 }, KP_WORD + KP_APPEAR);
    },
    wordzoom: function (layer, color) {
        kpSpoken(layer, { "ADBE Text Scale 3D": [118, 118, 100] }, "k === i ? 100 : 0;");
        kpSpoken(layer, { "ADBE Text Fill Color": color }, "k === i ? 100 : 0;");
    },
    wordjump: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Position 3D": [0, -size * 0.28, 0] },
            KP_WORD + "k === i ? 100 * Math.sin(q * Math.PI) : 0;");
    },
    wordfocus: function (layer, color, size) {
        kpSpoken(layer, { "ADBE Text Blur": [size * 0.12, size * 0.12] }, "k === i ? 0 : 100;");
    },

    // Keeps moving
    wiggle: function (layer, color, size) {
        kpEffect(layer, "ADBE Turbulent Displace", "Wiggle", {
            "0002": 25 * kpStrength, "0003": Math.round(size * 0.3), "0005": 1, "0010": "Math.floor(t * 12);"
        });
    },
    shaky: function (layer) {
        kpMove(layer, "ADBE Position", "wiggle(9, Math.min(thisComp.width, thisComp.height) * 0.007);");
        kpMove(layer, "ADBE Rotate Z", "wiggle(9, 2.5);");
    },
    wave: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, size * 0.14, 0] }, "100 * Math.sin(t * 7 - textIndex * 0.55);");
    },
    hop: function (layer, color, size) {
        kpLetters(layer, { "ADBE Text Position 3D": [0, -size * 0.35, 0] },
            "100 * Math.pow(Math.max(0, Math.sin(t * 6 - textIndex * 0.45)), 2);");
    },
    floating: function (layer) {
        kpMove(layer, "ADBE Position", "value + [0, thisComp.height * 0.012 * Math.sin(t * 4)];");
    },
    sway: function (layer) {
        kpMove(layer, "ADBE Rotate Z", "value + 3 * Math.sin(t * 4.5);");
    },
    pulse: function (layer) {
        kpMove(layer, "ADBE Scale", "value * (1 + 0.09 * Math.pow(Math.max(0, Math.sin(t * 9)), 3));");
    },

    breathe: function (layer) {
        kpMove(layer, "ADBE Scale", "value * (1 + 0.04 * Math.sin(t * 3));");
    },
    jello: function (layer) {
        kpMove(layer, "ADBE Scale", "var j = 0.06 * Math.sin(t * 9);\n[value[0] * (1 + j), value[1] * (1 - j)];");
    },
    orbit: function (layer) {
        kpMove(layer, "ADBE Position", "var r = thisComp.height * 0.01;\nvalue + [r * Math.cos(t * 5) - r, r * Math.sin(t * 5)];");
    },
    pendulum: function (layer) {
        kpMove(layer, "ADBE Position", "value + [thisComp.width * 0.02 * Math.sin(t * 3.5), 0];");
        kpMove(layer, "ADBE Rotate Z", "value - 3 * Math.sin(t * 3.5);");
    },
    ripple: function (layer) {
        kpLetters(layer, { "ADBE Text Scale 3D": [130, 130, 100] },
            "100 * Math.pow(Math.max(0, Math.sin(t * 5 - textIndex * 0.5)), 4);");
    },
    dance: function (layer) {
        kpLetters(layer, { "ADBE Text Rotation": 10 }, "(textIndex % 2 ? 100 : -100) * (Math.sin(t * 9) < 0 ? -1 : 1);");
    },

    // Color and light
    fillup: function (layer, color) {
        kpLetters(layer, { "ADBE Text Fill Color": color },
            "var at = t / (outPoint - inPoint) * 1.1 * textTotal;\n100 * Math.min(1, Math.max(0, at - textIndex + 1));");
    },
    strobe: function (layer, color) {
        kpLetters(layer, { "ADBE Text Fill Color": color }, "Math.floor(t * 6) % 2 ? 100 : 0;");
    },
    longshadow: function (layer, color, size) {
        for (var i = 1; i <= 8; i++) kpDropShadow(layer, "Long " + i, color, 135, size * 0.045 * kpStrength, size * 0.02);
    },
    glow: function (layer, color) {
        kpGlow(layer, color, "1;");
    },
    neon: function (layer, color, size, opacity) {
        kpGlow(layer, color, "(0.75 + 0.35 * Math.sin(t * 7));");
        opacity.push(kpDim("(Math.sin(t * 23) + Math.sin(t * 37) > 1.75 ? 0.45 : 1)")); // a failing tube
    },
    flicker: function (layer, color, size, opacity) {
        // Dark often at first, then ever less until the light stays on.
        opacity.push(kpDim("(Math.sin(t * 61 + 4) < 0.3 - 1.8 * t / Math.min(0.5, lasts * 0.6) ? 0.15 : 1)"));
    },
    shimmer: function (layer, color) {
        kpLetters(layer, { "ADBE Text Fill Color": color }, "var at = (t / 1.2 % 1) * 1.6 - 0.3;\n" +
            "100 * Math.exp(-Math.pow((textIndex / textTotal - at) * 6, 2));");
    },
    rainbow: function (layer) {
        kpLetters(layer, { "ADBE Text Fill Color": [1, 0.3, 0.3] }, "100;");
        kpLetters(layer, { "ADBE Text Fill Hue": 360 }, "100 * ((textIndex * 0.06 + t * 0.5) % 1);");
    },
    block: function (layer, color, size) {
        for (var i = 1; i <= 6; i++) kpDropShadow(layer, "Block " + i, color, 135, size * 0.02 * kpStrength, 0);
    },
    glitch: function (layer) {
        var jump = "var r = Math.sin(Math.floor(t * 12) * 12.9898 + 1) * 43758.5453;\n" +
            kpStrength + " * thisComp.height * (0.002 + 0.008 * Math.pow(r - Math.floor(r), 2));";
        kpDropShadow(layer, "Glitch 1", [0, 1, 1], 90, jump, 0);
        kpDropShadow(layer, "Glitch 2", [1, 0, 0.25], 270, jump, 0);
    }
};

// After Effects' own shadow plus Sapphire's, where Sapphire is installed.
function kpAddShadow(layer) {
    kpDropShadow(layer, "Drop Shadow", [0, 0, 0], 110, 3, 1);
    var effects = layer.property("ADBE Effect Parade");
    if (!effects.canAddProperty("S_DropShadow")) return;
    var sapphire = effects.addProperty("S_DropShadow");
    sapphire.name = KP_TAG + " S_DropShadow";
    sapphire.property("Shadow Color").setValue([0, 0, 0]);
    sapphire.property("Shadow Opacity").setValue(1.8);
    sapphire.property("Shadow Blur").setValue(0);
    sapphire.property("Shift X").setValue(1);
    sapphire.property("Shift Y").setValue(1);
    sapphire.property("Fg Opacity").setValue(1);
    sapphire.property("Comp Premult").setValue(0);
}

// from: expression for the time since or until the edge of the caption; seconds: how long the
// fade takes, less on short captions
function kpFade(from, seconds) {
    return "Math.min(1, Math.max(0, " + from + " / Math.min(" + seconds + ", lasts * 0.4)))";
}

// style: {name, strength in percent, color: [r, g, b] from 0 to 1,
// fadeIn and fadeOut: false or the seconds they take, shadow,
// background}; everything after the color combines with any style. background is null or
// {color, width, height, corners, size}: the space beside and above the text, in percent of the
// text size, and how round the corners are, from 0 to 100
// The layer must not have a style yet, other than the shadow.
function kpApplyStyle(layer, style) {
    if (style.shadow && !layer.property("ADBE Effect Parade").property(KP_TAG + " Drop Shadow")) kpAddShadow(layer);
    var opacity = [];
    kpStrength = style.strength === undefined ? 1 : style.strength / 100;
    KP_STYLES[style.name](layer, style.color, kpTextHeight(kpTextProperty(layer).value), opacity);
    if (style.fadeIn) {
        if (opacity[0] === KP_SOFT) opacity.shift();
        opacity.push(kpFade("t", style.fadeIn));
    }
    if (style.fadeOut) opacity.push(kpFade("(outPoint - time)", style.fadeOut));
    if (opacity.length) kpMove(layer, "ADBE Opacity", "value * " + opacity.join(" * ") + ";");
}

// A layer that holds every caption can have the shadow, but no entrances or exits.
function kpSingleStyle(style) {
    return { name: "none", shadow: style.shadow };
}

// Start of expressions of the background: n, the number of the caption on screen.
var KP_CAPTION = KP_MARK + "var n = effect('Caption (automatic)')(1).value;\n";
// sourceRectAtTime counts from the start of the layer it measures, not of the composition.
var KP_BOX = "function box(l, t) { return l.sourceRectAtTime(t - l.startTime, false); }\n";

// One box under all captions. It finds the caption on screen and copies its size and
// transform, so it also follows moved, trimmed, edited and animated captions.
// reset: also give a box that already exists the look from the panel.
// audio: the layer whose captions get it; without it, all captions.
function kpUpdateBackground(comp, background, reset, audio) {
    var made = kpMade(comp, audio, true), lowest = null, box = null, names = [], i;
    for (i = 0; i < made.length; i++) {
        if (kpKind(made[i]) === "background") {
            box = made[i];
        } else {
            lowest = made[i];
            names.push(kpQuote(lowest.name));
        }
    }
    if (box && !background) {
        box.locked = false;
        box.remove();
    }
    if (!background || !lowest) return;
    var size = kpFontSize(comp, background.size) * (kpTextProperty(lowest).value.verticalScale || 1);
    if (box) {
        if (reset) kpBackgroundLook(box, background, size);
        return;
    }

    box = comp.layers.addShape();
    box.name = "OniCaption Background";
    box.comment = KP_TAG + " background";
    if (audio) kpSetOwner(box, audio);
    box.moveAfter(lowest);
    box.startTime = box.inPoint = 0; // not at the current time
    box.outPoint = comp.duration;

    var effects = box.property("ADBE Effect Parade");
    effects.addProperty("ADBE Color Control").name = "Background Color";
    var sliders = ["Padding X", "Padding Y", "Roundness", "Caption (automatic)"];
    for (i = 0; i < sliders.length; i++) {
        effects.addProperty("ADBE Slider Control").name = sliders[i];
    }
    // Searched once per frame here; everything else reads the layer number from this slider.
    effects.property("Caption (automatic)").property(1).expression = KP_MARK +
        "var names = [" + names.join(", ") + "]; // the captions it belongs to\n" +
        "var found = 0;\nfor (var i = 1; i <= thisComp.numLayers && !found; i++) {\n" +
        "  var l = thisComp.layer(i);\n" +
        "  if (l.name.indexOf('[KP]') === 0 && l.active && names.indexOf(l.name) >= 0) found = i;\n}\nfound;";
    var caption = KP_CAPTION;

    var group = box.property("ADBE Root Vectors Group").addProperty("ADBE Vector Group");
    var shapes = group.property("ADBE Vectors Group");
    shapes.addProperty("ADBE Vector Shape - Rect");
    shapes.addProperty("ADBE Vector Graphic - Fill").property("ADBE Vector Fill Color").expression =
        KP_MARK + "effect('Background Color')(1);";

    kpBackgroundLook(box, background, size);

    var transform = box.property("ADBE Transform Group");
    var copied = [
        ["ADBE Anchor Point", "anchorPoint"], ["ADBE Position", "position"],
        ["ADBE Scale", "scale"], ["ADBE Rotate Z", "rotation"]
    ];
    for (i = 0; i < copied.length; i++) {
        transform.property(copied[i][0]).expression = caption +
            "n ? thisComp.layer(n).transform." + copied[i][1] + ".value : value;";
    }
    // Nothing on screen, or an empty text keyframe: no box.
    transform.property("ADBE Opacity").expression = caption +
        KP_BOX + "n && box(thisComp.layer(n), time).width > 0 ? " +
        "thisComp.layer(n).transform.opacity.value : 0;";
}

function kpBackgroundLook(box, background, size) {
    var effects = box.property("ADBE Effect Parade");
    effects.property("Background Color").property(1).setValue(background.color);
    effects.property("Padding X").property(1).setValue(Math.round(size * background.width / 100));
    effects.property("Padding Y").property(1).setValue(Math.round(size * background.height / 100));
    effects.property("Roundness").property(1).setValue(background.corners);

    var rect = box.property("ADBE Root Vectors Group").property(1).property("ADBE Vectors Group")
        .property("ADBE Vector Shape - Rect");
    // "no" is lower than "by". While a caption grows word by word, the box takes its height from
    // the finished caption, so only the width changes, unless a line is still missing.
    var measure = KP_CAPTION + KP_BOX +
        "if (n) {\n  var l = thisComp.layer(n), r = box(l, time), v = r;\n" +
        "  var last = l.outPoint - thisComp.frameDuration;\n" +
        "  var lines = function (t) { return l.text.sourceText.valueAtTime(t).toString().split('\\r').length; };\n" +
        "  if (l.name !== '[KP] Caption' && lines(time) === lines(last)) v = box(l, last);\n  ";
    rect.property("ADBE Vector Rect Size").expression = measure +
        "[r.width + 2 * effect('Padding X')(1), v.height + 2 * effect('Padding Y')(1)];\n} else [0, 0];";
    rect.property("ADBE Vector Rect Position").expression = measure +
        "[r.left + r.width / 2, v.top + v.height / 2];\n} else [0, 0];";
    // 0 is sharp, 100 makes the short sides half circles.
    rect.property("ADBE Vector Rect Roundness").expression = KP_MARK + "var s = content(1).content(1).size;\n" +
        "Math.min(s[0], s[1]) / 2 * Math.max(0, Math.min(100, effect('Roundness')(1))) / 100;";
}

// Changes the captions already in the comp: those of the selected audio or video layer, otherwise
// those of source, whose words the panel shows. what: which settings the user touched, of
// {style, layout, background}. single: these captions share one layer, which takes no style.
// others: the comp has captions that were left alone.
function kpUpdate(style, what, source) {
    return kpRun(function () {
        var comp = app.project.activeItem, count = 0, single = false;
        if (!(comp instanceof CompItem)) return '{"count":0}';
        var picked = comp.selectedLayers, audio = null;
        if (picked.length === 1 && kpPath(picked[0]) && picked[0].hasAudio) audio = picked[0];
        else if (source) audio = kpClosest(comp, source);
        var made = kpMade(comp, audio);
        app.beginUndoGroup("OniCaption: change captions");
        try {
            for (var i = 0; i < made.length; i++) {
                var layer = made[i], kind = kpKind(layer);
                if (kind === "background") continue;
                count++;
                single = single || kind === "single";
                if (!what.style && !what.layout) continue;
                var locked = layer.locked;
                layer.locked = false;
                kpClearStyle(layer, style.shadow);
                if (what.layout) kpPlace(layer, style.layout);
                kpApplyStyle(layer, kind === "single" ? kpSingleStyle(style) : style);
                layer.locked = locked;
            }
            kpUpdateBackground(comp, style.background, what.background || what.layout, audio);
        } finally {
            app.endUndoGroup();
        }
        return '{"count":' + count + ',"single":' + single + ',"others":' + (kpMade(comp).length > made.length) + "}";
    });
}

// One layer whose Source Text changes at each caption; empty text fills the silences.
function kpAddSingle(comp, timed, layout) {
    var layer = kpAddText(comp, timed), text = kpTextProperty(layer);
    var doc = text.value, words = {}, i;
    for (i = 0; i < timed.length; i++) {
        doc.text = timed[i].text;
        text.setValueAtTime(timed[i].inPoint, doc);
        words[text.numKeys] = timed[i].letters;
        if (i + 1 < timed.length && timed[i].end < timed[i + 1].start) {
            doc.text = "";
            text.setValueAtTime(timed[i].outPoint, doc);
        }
    }
    kpPlaceSingle(comp, layer, text, layer.property("ADBE Transform Group").property("ADBE Position"), layout, words);
    layer.name = "[KP] Caption";
    layer.inPoint = timed[0].inPoint;
    layer.outPoint = timed[timed.length - 1].outPoint;
    return layer;
}

// The frames where a caption starts and ends.
function kpFrames(caption, audio, frame) {
    var slow = audio.stretch / 100, start = Math.round((audio.startTime + caption.start * slow) / frame);
    return { start: start, end: Math.max(start + 1, Math.round((audio.startTime + caption.end * slow) / frame)) };
}

// Adds what the layer needs to timed, {start, end} in frames: its times and those of its words.
function kpPrepare(timed, caption, audio, comp) {
    var slow = audio.stretch / 100, words = [], letters = [];
    timed.inPoint = timed.start * comp.frameDuration;
    timed.outPoint = Math.min(timed.end * comp.frameDuration, comp.duration);
    for (var w = 0; w < caption.words.length; w++) {
        var word = caption.words[w], at = audio.startTime + word.start * slow - timed.inPoint;
        words.push(Math.max(0, at).toFixed(3) + ":" + word.letters +
            (word.shapes === word.letters ? "" : ":" + word.shapes));
        letters.push(word.letters);
    }
    timed.letters = letters;
    timed.words = words.join(",");
}

// captions: [{text, start, end, words: [{start, letters}]}] in seconds of the source
// file. Replaces earlier captions.
// single: one layer with text keyframes instead of a layer per caption; of the style it takes the shadow.
function kpCreate(source, captions, single, style) {
    return kpRun(function () {
        var comp = kpComp();
        var audio = kpFindLayer(comp, source);
        var frame = comp.frameDuration;
        var limit = Math.min(comp.duration, audio.outPoint);
        var timed = [], last = -1, i;
        for (i = 0; i < captions.length; i++) {
            var at = kpFrames(captions[i], audio, frame), first = at.start, end = at.end;
            first = Math.max(first, last + 1); // one caption per frame at most
            if (first * frame < audio.inPoint - frame || first * frame >= limit) continue;
            if (timed.length) timed[timed.length - 1].end = Math.min(timed[timed.length - 1].end, first);
            timed.push({ text: captions[i].text, from: captions[i], start: first, end: Math.max(end, first + 1) });
            last = first;
        }
        if (!timed.length) throw new Error("There are no words in the visible part of the layer.");
        for (i = 0; i < timed.length; i++) kpPrepare(timed[i], timed[i].from, audio, comp);
        app.beginUndoGroup("OniCaption: create captions");
        try {
            kpRemoveCaptions(comp, audio);
            if (single) {
                var all = kpAddSingle(comp, timed, style.layout);
                kpApplyStyle(all, kpSingleStyle(style));
                kpSetOwner(all, audio);
            } else {
                var template = kpTemplate(comp, timed, style);
                // Each lands below the one before it: the first caption ends up at the bottom.
                for (i = timed.length - 1; i >= 0; i--) kpSetOwner(kpAddCaption(template, timed[i], style), audio);
                template.layer.remove();
            }
            kpUpdateBackground(comp, style.background, false, audio);
            var picked = comp.selectedLayers;
            for (i = 0; i < picked.length; i++) picked[i].selected = false;
            audio.selected = true; // ready for another try with other settings
        } finally {
            app.endUndoGroup();
        }
        return '{"count":' + timed.length + "}";
    });
}

function kpDelete() {
    return kpRun(function () {
        var comp = kpComp();
        app.beginUndoGroup("OniCaption: delete captions");
        try {
            return '{"count":' + kpRemoveCaptions(comp) + "}";
        } finally {
            app.endUndoGroup();
        }
    });
}
