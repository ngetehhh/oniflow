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
        comp: { name: comp.name, fps: comp.frameRate, width: comp.width, height: comp.height },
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
function oni_rampRange(layerId) {
    var comp = oni_activeComp();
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
    // Every keyframe must stay inside the new file. An expression can point anywhere.
    for (var k = 1; k <= remap.numKeys; k++) {
        low = Math.min(low, remap.keyValue(k));
        high = Math.max(high, remap.keyValue(k));
    }
    if (remap.expressionEnabled) {
        low = 0;
        high = duration;
    }
    return oni_json({ start: Math.max(0, low), end: Math.min(duration, high), speed: slowest || 1 });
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
function oni_renderLayer(layerId, outputBase) {
    var comp = oni_activeComp();
    if (!comp) return oni_json({ error: "The composition is no longer active." });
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
        comp.openInViewer(); // rendering switches the timeline to the Render Queue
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
function oni_placeResult(layerId, file, kind, label, offset, hideOriginal) {
    var comp = oni_activeComp();
    if (!comp) return oni_json({ error: "The composition is no longer active." });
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
            result.replaceSource(footage, false);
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

// Put an interpolated video under a copy of a speed-changed layer: its Time Remap keyframes,
// easing, stretch, masks and effects stay. start: source time of the new file's first frame.
function oni_placeRamp(layerId, file, label, start, hideOriginal) {
    var comp = oni_activeComp();
    if (!comp) return oni_json({ error: "The composition is no longer active." });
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
            // Moving every value by the same amount leaves speeds and easing as they are.
            var remap = result.property("ADBE Time Remapping");
            for (var k = 1; start > 0 && k <= remap.numKeys; k++) {
                remap.setValueAtKey(k, Math.max(0, remap.keyValue(k) - start));
            }
            result.replaceSource(footage, false);
        } else {
            result.replaceSource(footage, false);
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
    // The versions the effect was tested in (AE_EFFECT_VERSIONS in the app).
    var version = parseInt(app.version, 10);
    return oni_json({ installed: false, possible: version === 18 || (version >= 24 && version <= 26) });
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
