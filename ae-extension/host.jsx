// Oniflow panel: the After Effects side. Every function returns a JSON string.

function oni_quote(text) {
    return '"' + String(text)
        .replace(/\\/g, "\\\\")
        .replace(/"/g, '\\"')
        .replace(/\r/g, "\\r")
        .replace(/\n/g, "\\n")
        .replace(/\t/g, "\\t") + '"';
}

// ExtendScript has no JSON object, so encode the plain objects the panel needs.
function oni_json(value) {
    if (value === null || value === undefined) return "null";
    if (typeof value === "number") return isFinite(value) ? String(value) : "null";
    if (typeof value === "boolean") return value ? "true" : "false";
    if (typeof value === "string") return oni_quote(value);
    var parts = [];
    if (value instanceof Array) {
        for (var i = 0; i < value.length; i++) parts.push(oni_json(value[i]));
        return "[" + parts.join(",") + "]";
    }
    for (var key in value) {
        if (value.hasOwnProperty(key)) parts.push(oni_quote(key) + ":" + oni_json(value[key]));
    }
    return "{" + parts.join(",") + "}";
}

function oni_activeComp() {
    var comp = app.project.activeItem;
    return comp && comp instanceof CompItem ? comp : null;
}

function oni_layerById(comp, id) {
    for (var i = 1; i <= comp.numLayers; i++) {
        if (comp.layer(i).id === id) return comp.layer(i);
    }
    return null;
}

function oni_itemById(id) {
    for (var i = 1; i <= app.project.numItems; i++) {
        if (app.project.item(i).id === id) return app.project.item(i);
    }
    return null;
}

// The comp a job started in. The user may open another one while a long batch runs.
function oni_compById(id) {
    var comp = oni_itemById(id);
    return comp instanceof CompItem ? comp : null;
}

function oni_isVideo(item) {
    return item instanceof FootageItem && item.file && item.hasVideo && !item.mainSource.isStill;
}

// Comps and video files selected in the Project panel, each interpolated whole. The result
// is only imported into the project, since there is no layer to put it above.
function oni_projectSelection() {
    var result = {
        projectFolder: app.project.file ? app.project.file.parent.fsName : "",
        project: true,
        layers: []
    };
    var selected = app.project.selection;
    for (var i = 0; i < selected.length; i++) {
        var item = selected[i];
        if (item instanceof FolderItem) continue;
        var info = { id: item.id, name: item.name, project: true, inPoint: 0, outPoint: item.duration || 0 };
        if (item instanceof CompItem) {
            info.kind = "render";
            info.fps = item.frameRate;
        } else if (oni_isVideo(item)) {
            info.kind = "footage";
            info.fps = item.frameRate;
            info.file = item.file.fsName;
            info.sourceStart = 0;
        } else {
            info.kind = "unsupported";
        }
        result.layers.push(info);
    }
    return result;
}

// Describe the selected layers. "footage": a video file used as is, interpolated straight
// from the file. "ramp": a video whose speed is changed with Time Remap or Stretch; its file
// is interpolated and the layer keeps its speed changes. "render": a precomp, conformed or
// reversed footage, which After Effects renders to a file first. With no layer selected in the active comp, the
// comps and videos selected in the Project panel are used instead.
function oni_selection() {
    var comp = oni_activeComp();
    if (!comp || comp.selectedLayers.length === 0) {
        var items = oni_projectSelection();
        if (items.layers.length) return oni_json(items);
    }
    if (!comp) return oni_json({ error: "Select layers in a composition, or comps and videos in the Project panel." });
    var result = {
        comp: { id: comp.id, name: comp.name, fps: comp.frameRate, width: comp.width, height: comp.height },
        projectFolder: app.project.file ? app.project.file.parent.fsName : "",
        layers: []
    };
    var selected = comp.selectedLayers;
    for (var i = 0; i < selected.length; i++) {
        var layer = selected[i];
        var info = { id: layer.id, name: layer.name, inPoint: layer.inPoint, outPoint: layer.outPoint };
        var source = layer instanceof AVLayer ? layer.source : null;
        if (source instanceof CompItem) {
            info.kind = "render";
            info.fps = source.frameRate;
        } else if (oni_isVideo(source)) {
            info.fps = source.frameRate;
            var main = source.mainSource;
            var conformed = main.conformFrameRate && Math.abs(main.conformFrameRate - main.nativeFrameRate) > 0.001;
            if (conformed || layer.stretch <= 0) {
                info.kind = "render";
            } else if (layer.timeRemapEnabled || layer.stretch !== 100) {
                info.kind = "ramp";
                info.file = source.file.fsName;
            } else {
                info.kind = "footage";
                info.file = source.file.fsName;
                info.sourceStart = layer.inPoint - layer.startTime;
            }
        } else {
            info.kind = "unsupported";
        }
        result.layers.push(info);
    }
    return oni_json(result);
}

// The part of the source a speed-changed layer uses, in source seconds, and its slowest
// speed (1 = normal). Holds and pauses do not count as slow.
function oni_rampRange(compId, layerId) {
    var comp = oni_compById(compId);
    var layer = comp ? oni_layerById(comp, layerId) : null;
    if (!layer) return oni_json({ error: "The selected layer was not found." });
    var duration = layer.source.duration;
    if (!layer.timeRemapEnabled) {
        var speed = 100 / layer.stretch;
        return oni_json({
            start: Math.max(0, (layer.inPoint - layer.startTime) * speed),
            end: Math.min(duration, (layer.outPoint - layer.startTime) * speed),
            speed: speed
        });
    }
    var remap = layer.property("ADBE Time Remapping");
    var low = duration, high = 0, slowest = 0, previous = null;
    var frames = Math.max(1, Math.round((layer.outPoint - layer.inPoint) / comp.frameDuration));
    for (var f = 0; f <= frames; f++) {
        var value = remap.valueAtTime(layer.inPoint + f * comp.frameDuration, false);
        low = Math.min(low, value);
        high = Math.max(high, value);
        if (previous !== null) {
            var step = Math.abs(value - previous) / comp.frameDuration;
            if (step > 0.02 && (slowest === 0 || step < slowest)) slowest = step;
        }
        previous = value;
    }
    // Only what the layer shows: a cut from a whole episode still has keyframes at the episode's
    // start and end (oni_trimRemap takes those away). An expression can point anywhere.
    if (remap.expressionEnabled) {
        low = 0;
        high = duration;
    }
    return oni_json({ start: Math.max(0, low), end: Math.min(duration, high), speed: slowest || 1 });
}

// The size a video is interpolated at: what its layer shows in the comp, so 2K in a 1080p comp does
// not cost 2K time. Never below the size that just fits in the comp or the layer's largest scale,
// so no visible detail is lost. Without width the video keeps its size, reason says why.
function oni_fitSize(compId, layerId) {
    var comp = oni_compById(compId);
    var layer = comp ? oni_layerById(comp, layerId) : null;
    if (!layer) return oni_json({ error: "The selected layer was not found." });
    var source = layer.source;
    var transform = layer.property("ADBE Transform Group");
    var anchor = transform.property("ADBE Anchor Point"), scale = transform.property("ADBE Scale");
    var styles = layer.property("ADBE Layer Styles");
    // These are measured in pixels of the video and would change with its size.
    if (layer.property("ADBE Effect Parade").numProperties) return oni_json({ reason: "the layer has effects" });
    if (layer.property("ADBE Mask Parade").numProperties) return oni_json({ reason: "the layer has masks" });
    if (styles && styles.canSetEnabled && styles.enabled) return oni_json({ reason: "the layer has layer styles" });
    if (anchor.numKeys || anchor.expressionEnabled) return oni_json({ reason: "the anchor point is animated" });
    if (scale.expressionEnabled) return oni_json({ reason: "the scale has an expression" });
    if (source.pixelAspect !== 1 || comp.pixelAspect !== 1) return oni_json({ reason: "the pixels are not square" });
    var shown = 1;
    for (var at = layer; at; at = at.parent) {
        if (at.threeDLayer) return oni_json({ reason: "the layer is 3D" });
        var size = at.property("ADBE Transform Group").property("ADBE Scale");
        var moves = size.numKeys || size.expressionEnabled;
        var frames = moves ? Math.ceil((layer.outPoint - layer.inPoint) / comp.frameDuration) : 0;
        var largest = 0;
        for (var f = 0; f <= frames; f++) {
            var value = size.valueAtTime(layer.inPoint + f * comp.frameDuration, false);
            largest = Math.max(largest, Math.abs(value[0]), Math.abs(value[1]));
        }
        shown *= largest / 100;
    }
    var part = Math.max(shown, Math.min(comp.width / source.width, comp.height / source.height));
    if (part > 0.98) return oni_json({ reason: "the comp shows the video at full size" });
    return oni_json({
        width: 2 * Math.ceil(source.width * part / 2 - 0.001),
        height: 2 * Math.ceil(source.height * part / 2 - 0.001)
    });
}

// Put footage under a layer. When it is smaller than the video before (oni_fitSize), the anchor
// point and scale follow, so the picture stays where it is and as large as it is.
function oni_replaceSource(layer, footage) {
    var ratio = [layer.source.width / footage.width, layer.source.height / footage.height];
    if (ratio[0] === 1 && ratio[1] === 1) {
        layer.replaceSource(footage, false);
        return;
    }
    var transform = layer.property("ADBE Transform Group");
    var anchor = transform.property("ADBE Anchor Point"), scale = transform.property("ADBE Scale");
    var point = anchor.value;
    var larger = function (value) {
        var result = [value[0] * ratio[0], value[1] * ratio[1]];
        if (value.length > 2) result.push(value[2]);
        return result;
    };
    var faster = function (eases) {
        var result = [];
        for (var d = 0; d < eases.length; d++) {
            result.push(new KeyframeEase(eases[d].speed * (d < 2 ? ratio[d] : 1), eases[d].influence));
        }
        return result;
    };
    var keys = [], still = scale.numKeys ? null : scale.value;
    for (var k = 1; k <= scale.numKeys; k++) {
        keys.push({
            value: scale.keyValue(k), into: scale.keyInTemporalEase(k), out: scale.keyOutTemporalEase(k),
            inType: scale.keyInInterpolationType(k), outType: scale.keyOutInterpolationType(k)
        });
    }
    layer.replaceSource(footage, false);
    anchor.setValue([point[0] / ratio[0], point[1] / ratio[1], point[2] || 0]);
    if (still) scale.setValue(larger(still));
    for (k = 1; k <= keys.length; k++) scale.setValueAtKey(k, larger(keys[k - 1].value));
    // After all values: the speed of an eased keyframe is in percent per second.
    for (k = 1; k <= keys.length; k++) {
        var key = keys[k - 1];
        scale.setTemporalEaseAtKey(k, faster(key.into), faster(key.out));
        scale.setInterpolationTypeAtKey(k, key.inType, key.outType);
    }
}

function oni_pickTemplate(outputModule) {
    var wanted = ["Lossless", "High Quality"];
    for (var w = 0; w < wanted.length; w++) {
        for (var t = 0; t < outputModule.templates.length; t++) {
            if (outputModule.templates[t] === wanted[w]) return wanted[w];
        }
    }
    return null;
}

// Render one layer, with its effects and transform, at the frame rate of its own content.
// The render covers the layer's in/out range plus one frame so the last in-betweens exist.
function oni_renderLayer(compId, layerId, outputBase) {
    var viewed = app.project.activeItem;
    var comp = oni_compById(compId);
    if (!comp) return oni_json({ error: "The composition was deleted." });
    var layer = oni_layerById(comp, layerId);
    if (!layer) return oni_json({ error: "The selected layer was not found." });
    var fps = layer.source && layer.source.frameRate ? layer.source.frameRate : comp.frameRate;
    var queue = app.project.renderQueue;
    var frame = 1 / fps;
    // Room for one frame past the out point, even when the layer ends with the comp.
    var temp = app.project.items.addComp("Oniflow render - " + layer.name, comp.width, comp.height,
        comp.pixelAspect, Math.max(comp.duration, layer.outPoint + 2 * frame), fps);
    var item = null;
    var states = [];
    try {
        layer.copyToComp(temp);
        var copy = temp.layer(1);
        copy.enabled = true;
        copy.parent = null;
        try { copy.outPoint = layer.outPoint + frame; } catch (ignored) {} // limited by the source's length
        var start = layer.inPoint;
        var span = Math.max(copy.outPoint, layer.outPoint) - start;
        return oni_json({ file: oni_render(temp, start, span, outputBase), fps: fps });
    } catch (error) {
        return oni_json({ error: "After Effects could not render the layer: " + error.toString() });
    } finally {
        temp.remove();
        if (viewed instanceof CompItem) viewed.openInViewer(); // rendering shows the Render Queue
    }
}

// Render a whole comp picked in the Project panel, at its own frame rate.
function oni_renderItem(itemId, outputBase) {
    var comp = oni_itemById(itemId);
    if (!(comp instanceof CompItem)) return oni_json({ error: "The selected composition was not found." });
    var viewed = app.project.activeItem;
    try {
        return oni_json({ file: oni_render(comp, 0, comp.duration, outputBase), fps: comp.frameRate });
    } catch (error) {
        return oni_json({ error: "After Effects could not render " + comp.name + ": " + error.toString() });
    } finally {
        if (viewed instanceof CompItem) viewed.openInViewer(); // rendering shows the Render Queue
    }
}

// Render span seconds of comp from start to outputBase on its own, leaving the user's own
// queued renders untouched. Returns the rendered file's path.
function oni_render(comp, start, span, outputBase) {
    var queue = app.project.renderQueue;
    var item = null;
    var states = [];
    try {
        for (var q = 1; q <= queue.numItems; q++) {
            states.push(queue.item(q).render);
            if (queue.item(q).status === RQItemStatus.QUEUED) queue.item(q).render = false;
        }
        item = queue.items.add(comp);
        item.timeSpanStart = start;
        item.timeSpanDuration = span;
        var module = item.outputModule(1);
        var template = oni_pickTemplate(module);
        if (template) module.applyTemplate(template);
        module.file = new File(outputBase);
        queue.render();
        return module.file.fsName;
    } finally {
        if (item) item.remove();
        for (var s = 0; s < states.length && s < queue.numItems; s++) {
            try { queue.item(s + 1).render = states[s]; } catch (ignored) {}
        }
    }
}

function oni_rendersFolder() {
    for (var i = 1; i <= app.project.numItems; i++) {
        var item = app.project.item(i);
        if (item instanceof FolderItem && item.name === "Oniflow Renders") return item;
    }
    return app.project.items.addFolder("Oniflow Renders");
}

// Put the result above the original layer with the same timing and turn the original off.
// offset: how far before the in point the result's first frame lies (footage clips start
// on a whole source frame). hideOriginal: turn the original layer off.
function oni_placeResult(compId, layerId, file, kind, label, offset, hideOriginal) {
    var comp = oni_compById(compId);
    if (!comp) return oni_json({ error: "The composition was deleted." });
    var layer = oni_layerById(comp, layerId);
    if (!layer) return oni_json({ error: "The original layer was not found." });
    app.beginUndoGroup("Oniflow Interpolate");
    try {
        var footage = app.project.importFile(new ImportOptions(new File(file)));
        footage.parentFolder = oni_rendersFolder();
        var result;
        if (kind === "footage") {
            // A duplicate keeps the layer's transform, masks and effects; only the footage changes.
            result = layer.duplicate();
            oni_replaceSource(result, footage);
        } else {
            result = comp.layers.add(footage);
            result.moveBefore(layer);
        }
        var inPoint = layer.inPoint;
        var outPoint = layer.outPoint;
        result.startTime = inPoint - (offset || 0);
        result.inPoint = inPoint;
        result.outPoint = Math.min(outPoint, result.startTime + footage.duration);
        result.name = layer.name + " [Oniflow " + label + "]";
        if (result.hasAudio) result.audioEnabled = false;
        if (hideOriginal !== false) layer.enabled = false;
        result.selected = true;
        layer.selected = false;
        return oni_json({ name: result.name });
    } catch (error) {
        return oni_json({ error: "The result could not be added: " + error.toString() });
    } finally {
        app.endUndoGroup();
    }
}

// A keyframe at this time that leaves the curve as it is: the eased part it falls in is split in two.
function oni_splitRemap(remap, time) {
    var next = 1;
    while (next <= remap.numKeys && remap.keyTime(next) < time - 0.0001) next++;
    if (next === 1 || next > remap.numKeys) {
        remap.setValueAtTime(time, remap.valueAtTime(time, true)); // before the first or after the last one
        return;
    }
    if (Math.abs(remap.keyTime(next) - time) <= 0.0001) return;
    var a = next - 1;
    var t0 = remap.keyTime(a), t3 = remap.keyTime(next), v0 = remap.keyValue(a), v3 = remap.keyValue(next);
    var outType = remap.keyOutInterpolationType(a), inType = remap.keyInInterpolationType(next);
    var hold = KeyframeInterpolationType.HOLD, linear = KeyframeInterpolationType.LINEAR;
    var bezier = KeyframeInterpolationType.BEZIER;
    var value = remap.valueAtTime(time, true);
    if (outType === hold || (outType === linear && inType === linear)) {
        var plain = remap.addKey(time);
        remap.setValueAtKey(plain, value);
        remap.setInterpolationTypeAtKey(plain, outType === hold ? hold : linear, outType === hold ? hold : linear);
        return;
    }
    var span = t3 - t0, straight = (v3 - v0) / span;
    var out = remap.keyOutTemporalEase(a)[0], into = remap.keyInTemporalEase(next)[0];
    // After Effects gives the linear side of a half-eased part a handle of a sixth.
    var aOut = outType === linear ? [1 / 6, straight] : [out.influence / 100, out.speed];
    var bIn = inType === linear ? [1 / 6, straight] : [into.influence / 100, into.speed];
    var points = [[t0, v0], [t0 + aOut[0] * span, v0 + aOut[1] * aOut[0] * span],
        [t3 - bIn[0] * span, v3 - bIn[1] * bIn[0] * span], [t3, v3]];
    function between(p, q, u) { return [p[0] + (q[0] - p[0]) * u, p[1] + (q[1] - p[1]) * u]; }
    function split(u) {
        var p = between(points[0], points[1], u), q = between(points[1], points[2], u), w = between(points[2], points[3], u);
        var l = between(p, q, u), m = between(q, w, u);
        return { l1: p, l2: l, middle: between(l, m, u), r1: m, r2: w };
    }
    var from = 0, to = 1, parts;
    for (var i = 0; i < 50; i++) {
        parts = split((from + to) / 2);
        if (parts.middle[0] < time) from = (from + to) / 2;
        else to = (from + to) / 2;
    }
    function ease(p, q, length) {
        var width = q[0] - p[0];
        return new KeyframeEase(width > 1e-9 ? (q[1] - p[1]) / width : 0, Math.min(100, Math.max(0.1, width / length * 100)));
    }
    var first = [remap.keyInTemporalEase(a), remap.keyInInterpolationType(a)];
    var last = [remap.keyOutTemporalEase(next), remap.keyOutInterpolationType(next)];
    var key = remap.addKey(time);
    remap.setValueAtKey(key, value);
    remap.setInterpolationTypeAtKey(key, bezier, bezier);
    remap.setTemporalContinuousAtKey(key, false);
    remap.setTemporalEaseAtKey(key, [ease(parts.l2, parts.middle, time - t0)], [ease(parts.middle, parts.r1, t3 - time)]);
    remap.setInterpolationTypeAtKey(a, first[1], bezier);
    remap.setTemporalEaseAtKey(a, first[0], [ease(points[0], parts.l1, time - t0)]);
    remap.setInterpolationTypeAtKey(a, first[1], bezier);
    remap.setInterpolationTypeAtKey(key + 1, bezier, last[1]);
    remap.setTemporalEaseAtKey(key + 1, [ease(parts.r2, points[3], t3 - time)], last[0]);
    remap.setInterpolationTypeAtKey(key + 1, bezier, last[1]);
}

// Take away the keyframes outside the layer's in and out point; the speeds in between stay.
function oni_trimRemap(remap, inPoint, outPoint) {
    if (remap.keyTime(1) < inPoint - 0.0001) oni_splitRemap(remap, inPoint);
    if (remap.keyTime(remap.numKeys) > outPoint + 0.0001) oni_splitRemap(remap, outPoint);
    for (var k = remap.numKeys; k >= 1; k--) {
        if (remap.keyTime(k) < inPoint - 0.0001 || remap.keyTime(k) > outPoint + 0.0001) remap.removeKey(k);
    }
}

// Put an interpolated video under a copy of a speed-changed layer: its Time Remap keyframes,
// easing, stretch, masks and effects stay. start: source time of the new file's first frame.
function oni_placeRamp(compId, layerId, file, label, start, hideOriginal) {
    var comp = oni_compById(compId);
    if (!comp) return oni_json({ error: "The composition was deleted." });
    var layer = oni_layerById(comp, layerId);
    if (!layer) return oni_json({ error: "The original layer was not found." });
    app.beginUndoGroup("Oniflow Interpolate");
    var result = null;
    try {
        var footage = app.project.importFile(new ImportOptions(new File(file)));
        footage.parentFolder = oni_rendersFolder();
        var inPoint = layer.inPoint;
        var outPoint = layer.outPoint;
        result = layer.duplicate();
        if (layer.timeRemapEnabled) {
            var remap = result.property("ADBE Time Remapping");
            if (!remap.expressionEnabled) oni_trimRemap(remap, inPoint, outPoint); // else the whole video was read
            // Moving every value by the same amount leaves speeds and easing as they are.
            for (var k = 1; start > 0 && k <= remap.numKeys; k++) {
                remap.setValueAtKey(k, Math.max(0, remap.keyValue(k) - start));
            }
            oni_replaceSource(result, footage);
        } else {
            oni_replaceSource(result, footage);
            result.startTime = layer.startTime + start * layer.stretch / 100;
        }
        result.inPoint = inPoint;
        result.outPoint = outPoint;
        result.name = layer.name + " [Oniflow " + label + "]";
        if (result.hasAudio) result.audioEnabled = false;
        if (hideOriginal !== false) layer.enabled = false;
        result.selected = true;
        layer.selected = false;
        return oni_json({ name: result.name });
    } catch (error) {
        if (result) result.remove();
        return oni_json({ error: "The result could not be added: " + error.toString() });
    } finally {
        app.endUndoGroup();
    }
}

// For a comp or video picked in the Project panel: import the result next to the others.
function oni_importResult(file) {
    app.beginUndoGroup("Oniflow Interpolate");
    try {
        var footage = app.project.importFile(new ImportOptions(new File(file)));
        footage.parentFolder = oni_rendersFolder();
        return oni_json({ name: footage.name });
    } catch (error) {
        return oni_json({ error: "The result could not be imported: " + error.toString() });
    } finally {
        app.endUndoGroup();
    }
}

// Picks a background image or video for the panel.
function oni_chooseFile(kind) {
    var filter = kind === "video"
        ? "Videos:*.mp4;*.webm;*.mov;*.m4v"
        : "Images:*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp";
    var picked = File.openDialog(kind === "video" ? "Choose a background video" : "Choose a background image", filter, false);
    return oni_json({ file: picked ? picked.fsName : "" });
}

// Folder picker for the panel's "Save results to" setting. Empty when cancelled.
function oni_chooseFolder(start) {
    var folder = new Folder(start || Folder.myDocuments.fsName);
    var picked = folder.exists ? folder.selectDlg("Save Oniflow results to") : Folder.selectDialog("Save Oniflow results to");
    return oni_json({ folder: picked ? picked.fsName : "" });
}

// Oniflow's own effect, which makes the pictures between the clip's frames on any Time Remap.
var ONI_RAMP = "ONIFLOW Ramp";

function oni_hasRamp() {
    var effects = app.effects; // each read builds the whole list, 0.1 s with 1400 effects
    for (var i = 0; i < effects.length; i++) {
        if (effects[i].matchName === ONI_RAMP) return oni_json({ installed: true });
    }
    // The versions the effect is offered in (AE_EFFECT_VERSIONS in the app).
    var version = parseInt(app.version, 10);
    return oni_json({ installed: false, possible: version === 18 || (version >= 22 && version <= 27) });
}

// Put Time Remap keyframes at the first and last visible frame of the cut. After Effects puts them
// at the start and end of the whole file, and a copied layer brings the ones of its old cut along.
// A curve that is not straight inside the cut is the user's own and stays as it is.
function oni_keysAtCut(layer, remap) {
    var comp = layer.containingComp;
    var half = comp.frameDuration / 2;
    var from = Math.max(layer.inPoint, 0);
    var to = Math.min(layer.outPoint, comp.duration) - comp.frameDuration;
    if (to - from < half) return;
    var first = remap.valueAtTime(from, true);
    var last = remap.valueAtTime(to, true);
    var straight = function (time, value) {
        return Math.abs(first + (last - first) * (time - from) / (to - from) - value) < half;
    };
    for (var i = 1; i < 20; i++) {
        var time = from + (to - from) * i / 20;
        if (!straight(time, remap.valueAtTime(time, true))) return;
    }
    var plain = true;
    for (var k = 1; k <= remap.numKeys; k++) plain = plain && straight(remap.keyTime(k), remap.keyValue(k));
    remap.setValuesAtTimes([from, to], [first, last]);
    for (var n = remap.numKeys; plain && n > 0; n--) {
        if (remap.keyTime(n) < from - half || remap.keyTime(n) > to + half) remap.removeKey(n);
    }
}

// Turn Time Remap on and open it in the timeline. After Effects only opens it when it is turned on
// (the command behind the U key closes it when it is already open), so a layer that has it already
// gets it again, with the same keyframes. With the user's own expression it stays as it is.
function oni_showTimeRemap(layer) {
    var remap = layer.property("ADBE Time Remapping");
    var before = layer.timeRemapEnabled;
    // The first version of this button used an expression.
    if (before && remap.expression.indexOf("Oniflow Ramp") >= 0) remap.expression = "";
    if (before && remap.expression) return;
    var inPoint = layer.inPoint;
    var outPoint = layer.outPoint;
    var times = [];
    var values = [];
    var shapes = [];
    for (var i = 1; before && i <= remap.numKeys; i++) {
        times.push(remap.keyTime(i));
        values.push(remap.keyValue(i));
        shapes.push({
            easeIn: remap.keyInTemporalEase(i),
            easeOut: remap.keyOutTemporalEase(i),
            typeIn: remap.keyInInterpolationType(i),
            typeOut: remap.keyOutInterpolationType(i),
            continuous: remap.keyTemporalContinuous(i),
            auto: remap.keyTemporalAutoBezier(i),
            label: remap.keyLabel ? remap.keyLabel(i) : 0
        });
    }
    if (before) layer.timeRemapEnabled = false;
    layer.timeRemapEnabled = true;
    layer.inPoint = inPoint;
    layer.outPoint = outPoint;
    if (!before) return;
    remap = layer.property("ADBE Time Remapping");
    remap.setValuesAtTimes(times, values);
    for (var n = remap.numKeys; n > 0; n--) {
        var kept = false;
        for (var t = 0; t < times.length; t++) kept = kept || Math.abs(times[t] - remap.keyTime(n)) < 0.0001;
        if (!kept) remap.removeKey(n);
    }
    for (var k = 1; k <= shapes.length; k++) {
        var shape = shapes[k - 1];
        remap.setTemporalEaseAtKey(k, shape.easeIn, shape.easeOut);
        remap.setInterpolationTypeAtKey(k, shape.typeIn, shape.typeOut);
        if (shape.typeIn === KeyframeInterpolationType.BEZIER && shape.typeOut === KeyframeInterpolationType.BEZIER) {
            remap.setTemporalContinuousAtKey(k, shape.continuous);
            remap.setTemporalAutoBezierAtKey(k, shape.auto);
        }
        if (shape.label) remap.setLabelAtKey(k, shape.label);
    }
}

// duplicates: also skip repeated frames, so the motion runs from drawing to drawing.
// Returns "" when done, otherwise why the layer was skipped.
function oni_rampLayer(layer, duplicates) {
    var source = layer instanceof AVLayer ? layer.source : null;
    if (!source || !source.hasVideo || !(source.duration > 0) || !layer.canSetTimeRemapEnabled) return "not a video";
    if (Math.abs(layer.stretch - 100) > 0.001) return "Stretch must be 100%";
    oni_showTimeRemap(layer);
    oni_keysAtCut(layer, layer.property("ADBE Time Remapping"));
    layer.frameBlendingType = FrameBlendingType.NO_FRAME_BLEND;
    var effects = layer.property("ADBE Effect Parade");
    var effect = null;
    for (var i = 1; i <= effects.numProperties && !effect; i++) {
        if (effects.property(i).matchName === ONI_RAMP) effect = effects.property(i);
    }
    if (!effect) effect = effects.addProperty(ONI_RAMP);
    effect.property(1).setValue(duplicates ? 1 : 0); // Remove duplicates
    if (effect.propertyIndex > 1) effect.moveTo(1); // before effects that change the picture
    return "";
}

function oni_ramp(duplicates) {
    var comp = oni_activeComp();
    if (!comp || !comp.selectedLayers.length) return oni_json({ error: "Select one or more clips in the timeline first." });
    var layers = comp.selectedLayers;
    var done = 0;
    var skipped = [];
    // After Effects opens Time Remap in the timeline only for a layer selected alone.
    var select = function (on) {
        for (var k = 0; k < layers.length; k++) layers[k].selected = on;
    };
    app.beginUndoGroup("Smooth Time Remap");
    try {
        for (var i = 0; i < layers.length; i++) {
            select(false);
            layers[i].selected = true;
            var reason = oni_rampLayer(layers[i], duplicates);
            if (reason) skipped.push(layers[i].name + ": " + reason);
            else done++;
        }
        return oni_json({ done: done, skipped: skipped });
    } catch (error) {
        return oni_json({ error: "Oniflow Ramp could not be added: " + error.toString() + " Press Ctrl+Z to undo." });
    } finally {
        select(true);
        app.endUndoGroup();
    }
}
