//! Oniflow Ramp: put on a layer with Time Remap, it makes the pictures between the clip's frames.
//! The effect reads the layer's own Time Remap curve, so no precomp is needed.
mod engine;
mod pixels;
mod repeats;

use after_effects as ae;
use ae::{AsPtr, aegp::{self, LayerFlags, LayerStream, TimeMode}, sys};
use engine::Engine;
use pixels::Channel;
use std::{cell::Cell, sync::OnceLock};

#[derive(Eq, PartialEq, Hash, Clone, Copy, Debug)]
enum Params {
    RemoveDuplicates,
    MotionBlur,
}

#[derive(Default)]
struct Plugin {}

ae::define_effect!(Plugin, (), Params);

static ENGINE: Engine = Engine::new();

const SCALE: u32 = 120_000;
/// Closer than this to a clip frame, the frame itself is shown, untouched.
const EXACT: f64 = 0.01;
/// Frames whose lines match less than this belong to different shots.
const SCENE_CUT: f32 = 0.435;

fn time(seconds: f64) -> ae::Time {
    ae::Time { value: (seconds * SCALE as f64).round() as i32, scale: SCALE }
}

fn seconds(t: ae::Time) -> f64 {
    t.value as f64 / t.scale as f64
}

/// How far around the shown frame the frames are checked out when looking for repeats. Drawings
/// held longer are rare; those frames come straight from the source when needed.
const NEAR: i32 = 4;

/// Checkout ids next to the clip frames: the layer as it is now, and only its size.
const NOW: u32 = 100;
const SIZE: u32 = 101;
/// What is made around the part that is asked for, in pixels at full resolution: movement and motion
/// blur (at most 160) reach in from outside.
const AROUND: f64 = 160.0;

/// AEGP Stream Suite 5. The bindings ask for version 6, which After Effects 2021 does not have.
struct Streams {
    basic: *const sys::SPBasicSuite,
    suite: *const sys::AEGP_StreamSuite5,
}

impl Streams {
    fn new(in_data: &InData) -> Result<Self, Error> {
        let basic = in_data.pica_basic_suite_ptr() as *const sys::SPBasicSuite;
        let mut suite = std::ptr::null();
        unsafe {
            let acquire = (*basic).AcquireSuite.ok_or(Error::MissingSuite)?;
            if acquire(sys::kAEGPStreamSuite.as_ptr().cast(), sys::kAEGPStreamSuiteVersion5 as i32, &mut suite) != 0 || suite.is_null() {
                return Err(Error::MissingSuite);
            }
        }
        Ok(Self { basic, suite: suite.cast() })
    }

    /// The layer's Time Remap in seconds at a layer time.
    fn time_remap(&self, layer: &aegp::LayerHandle, at: ae::Time) -> Result<f64, Error> {
        let at = sys::A_Time { value: at.value, scale: at.scale };
        let mut value = std::mem::MaybeUninit::<sys::AEGP_StreamVal2>::zeroed();
        let mut kind = 0;
        unsafe {
            let read = (*self.suite).AEGP_GetLayerStreamValue.ok_or(Error::MissingSuite)?;
            match read(layer.as_ptr(), LayerStream::TimeRemap.into(), TimeMode::LayerTime.into(), &at, 0, value.as_mut_ptr(), &mut kind) {
                0 if kind as i64 == sys::AEGP_StreamType_OneD as i64 => Ok(value.assume_init().one_d),
                _ => Err(Error::Generic),
            }
        }
    }
}

impl Drop for Streams {
    fn drop(&mut self) {
        unsafe {
            if let Some(release) = (*self.basic).ReleaseSuite {
                release(sys::kAEGPStreamSuite.as_ptr().cast(), sys::kAEGPStreamSuiteVersion5 as i32);
            }
        }
    }
}

struct Curve {
    layer: aegp::LayerHandle,
    source: aegp::ItemHandle,
    streams: Streams,
    remapped: bool,
    /// Length of one clip frame in seconds.
    step: f64,
    /// Last clip frame.
    last: i32,
    /// Where in a frame to ask for it. The middle is safe from rounding, but a comp also has
    /// pictures there, so it is asked right after the start of the frame.
    inside: f64,
}

impl Curve {
    fn read(in_data: &InData) -> Result<Self, Error> {
        let layers = aegp::suites::Layer::new()?;
        let layer = aegp::suites::PFInterface::new()?.effect_layer(in_data.effect_ref())?;
        let source = layers.layer_source_item(&layer)?;
        let items = aegp::suites::Item::new()?;
        // Asking for the comp of any other item makes After Effects show an error on screen.
        let comps = aegp::suites::Comp::new()?;
        let comp = if items.item_type(&source)? == aegp::ItemType::Comp { comps.comp_from_item(&source)? } else { None };
        let (step, inside) = match comp {
            Some(comp) => (seconds(comps.comp_frame_duration(&comp)?), 0.01),
            None => {
                let clip = aegp::suites::Footage::new()?.footage_interpretation(&source, false)?;
                (1.0 / if clip.conform_fpsF > 0.0 { clip.conform_fpsF } else { clip.native_fpsF }, 0.5)
            }
        };
        let last = (seconds(items.item_duration(&source)?) / step).round() as i32 - 1;
        if !step.is_finite() || last < 1 {
            return Err(Error::Generic); // a still picture
        }
        let remapped = layers.layer_flags(&layer)?.contains(LayerFlags::TIME_REMAPPING);
        Ok(Self { layer, source, streams: Streams::new(in_data)?, remapped, step, last, inside })
    }

    /// Clip position in frames at a layer time.
    fn value(&self, at: f64) -> Result<f64, Error> {
        if !self.remapped {
            return Ok(at / self.step);
        }
        Ok(self.streams.time_remap(&self.layer, time(at))? / self.step)
    }

    /// Clip position in frames where the cut begins, from the ends of the layer.
    fn begin(&self) -> Result<f64, Error> {
        let layers = aegp::suites::Layer::new()?;
        let start = seconds(layers.layer_in_point(&self.layer, TimeMode::LayerTime)?);
        let length = seconds(layers.layer_duration(&self.layer, TimeMode::LayerTime)?);
        Ok(self.value(start)?.min(self.value(start + length)?).max(0.0))
    }

    /// The layer time near `now` at which the curve passes a clip frame, if it does.
    fn time_of(&self, frame: i32, now: f64, tick: f64) -> Result<Option<f64>, Error> {
        let target = frame as f64 + self.inside;
        if !self.remapped {
            return Ok(Some(target * self.step));
        }
        let here = self.value(now)?;
        for direction in [1.0, -1.0] {
            let (mut a, mut at_a) = (now, here);
            for _ in 0..60 {
                let b = a + direction * tick;
                let at_b = self.value(b)?;
                if (at_a < target) != (at_b < target) {
                    let (mut low, mut high) = (a, b);
                    for _ in 0..20 {
                        let middle = (low + high) / 2.0;
                        if (self.value(middle)? < target) == (at_a < target) { low = middle } else { high = middle }
                    }
                    // The same for every picture that needs this frame, so After Effects finds it in its cache.
                    let at = ((low + high) / 2.0 * 4000.0).round() / 4000.0;
                    let near = (self.value(at)? - target).abs();
                    return Ok(Some(if self.inside == 0.5 && near < 0.4 { at } else { (low + high) / 2.0 }));
                }
                (a, at_a) = (b, at_b);
            }
        }
        // The curve turns or ends inside this frame. At its very edge After Effects may still
        // show the one next to it.
        Ok((self.inside == 0.5 && (here - target).abs() < 0.4).then_some(now))
    }
}

static PLUGIN: OnceLock<aegp::PluginId> = OnceLock::new();

/// Clip frames the curve does not pass, rendered from the layer's source. They stay valid until
/// this is dropped.
struct Direct<'a> {
    in_data: &'a InData,
    render: aegp::suites::Render,
    receipts: Vec<sys::AEGP_FrameReceiptH>,
}

impl Direct<'_> {
    fn frame<T: Channel>(&mut self, frame: i32) -> Result<Layer, Error> {
        let plugin = *PLUGIN.get().ok_or(Error::Generic)?;
        let curve = Curve::read(self.in_data)?;
        // The source has no masks; the frames next to it would not match.
        if frame < 0 || frame > curve.last || aegp::suites::Mask::new()?.layer_num_masks(&curve.layer)? > 0 {
            return Err(Error::Generic);
        }
        let suite = aegp::suites::RenderOptions::new()?;
        let options = suite.new_from_item(&curve.source, plugin)?;
        suite.set_time(&options, time((frame as f64 + curve.inside) * curve.step))?;
        suite.set_world_type(&options, T::WORLD)?;
        suite.set_matte_mode(&options, aegp::MatteMode::PremulBlack)?;
        let (x, y) = (self.in_data.downsample_x(), self.in_data.downsample_y());
        suite.set_downsample_factor(&options, (x.den as i32 / x.num.max(1)) as i16, (y.den as i32 / y.num.max(1)) as i16)?;
        let receipt = self.render.render_and_checkout_frame(&options, None::<fn() -> bool>)?;
        self.receipts.push(receipt);
        Layer::from_aegp_world(self.in_data, self.render.receipt_world(receipt)?)
    }
}

impl Drop for Direct<'_> {
    fn drop(&mut self) {
        for receipt in self.receipts.drain(..) {
            let _ = self.render.checkin_frame(receipt);
        }
    }
}

/// The part from `from` to `to` that is worked on, of a side with `whole`: what is asked for and
/// `around` it. Its length goes in large steps, because the graphics card prepares every new size, and
/// so does its place: while a layer moves, After Effects can use the clip frames again.
fn part(from: i32, to: i32, whole: (i32, i32), around: i32) -> (i32, i32) {
    let length = ((to - from + 2 * around + 128) as u32).next_multiple_of(256) as i32;
    if length >= whole.1 - whole.0 {
        return whole;
    }
    let start = ((from - around).div_euclid(128) * 128).clamp(whole.0, whole.1 - length);
    (start, start + length)
}

/// What the user set in the effect.
#[derive(Clone, Copy, Default)]
struct Wanted {
    skip_repeats: bool,
    /// How long the shutter is open, in frames of the comp.
    blur: f64,
}

/// Where the curve is, and which clip frames were checked out for it.
#[derive(Clone, Default)]
struct Plan {
    at: f64,
    /// The clip frame that is shown when none is made.
    shown: i32,
    /// Where the cut begins in the clip.
    begin: f64,
    /// The checkout id of a frame is its place here.
    frames: Vec<Option<i32>>,
    /// Clip frames that pass while the shutter is open.
    shutter: f64,
    /// The first and last of them, when they are not next to each other.
    passing: Option<(i32, i32)>,
}

impl Plan {
    fn id(&self, frame: i32) -> Option<u32> {
        self.frames.iter().position(|f| *f == Some(frame)).map(|id| id as u32)
    }
}

/// The plan, and the layer times that show its frames.
fn plan(in_data: &InData, now: f64, tick: f64, wanted: Wanted) -> Result<(Vec<Option<f64>>, Plan), Error> {
    let curve = Curve::read(in_data)?;
    let mut at = curve.value(now)?.clamp(0.0, curve.last as f64);
    if (at - at.round()).abs() < EXACT {
        at = at.round();
    }
    let frame = at.floor() as i32;
    let (mut shutter, mut passing) = (0.0, None);
    if wanted.blur > 0.0 {
        let half = tick * wanted.blur / 2.0;
        let ends = [curve.value(now - half)?, curve.value(now + half)?].map(|v| v.clamp(0.0, curve.last as f64));
        let (low, high) = (ends[0].min(ends[1]), ends[0].max(ends[1]));
        // Where the curve stands still, nothing moves and nothing is smeared.
        if high - low > 1e-4 {
            shutter = high - low;
            let (a, b) = (low.round().min(at.round()) as i32, high.round().max(at.round()) as i32);
            passing = (b - a > 1).then_some((a, b));
        }
    }
    let shown = if passing.is_some() && !wanted.skip_repeats { at.round() as i32 } else { frame };
    let (first, last) = if wanted.skip_repeats {
        (frame - NEAR, frame + NEAR)
    } else if passing.is_some() {
        (shown, shown)
    } else {
        (frame, if at > frame as f64 || shutter > 0.0 { frame + 1 } else { frame })
    };
    let mut near: Vec<i32> = (first.max(0)..=last.min(curve.last)).collect();
    for f in passing.iter().flat_map(|p| [p.0, p.1]) {
        if !near.contains(&f) {
            near.push(f);
        }
    }
    // In the order of the clip, so that a long-GOP video is read forwards.
    near.sort_unstable();
    let times = near.iter().map(|f| curve.time_of(*f, now, tick)).collect::<Result<Vec<_>, _>>()?;
    let frames = near.iter().zip(&times).map(|(f, t)| t.map(|_| *f)).collect();
    let begin = if wanted.skip_repeats { curve.begin().unwrap_or(0.0) } else { 0.0 };
    Ok((times, Plan { at, shown, begin, frames, shutter, passing }))
}

/// Shows the clip at `plan.at`: a clip frame as it is, or the picture made between two of them.
fn render<T: Channel>(in_data: &InData, plan: &Plan, skip_repeats: bool, callbacks: &SmartRenderCallbacks) -> Result<Result<(), String>, Error> {
    let frame = plan.shown;
    let mut direct = Direct { in_data, render: aegp::suites::Render::new()?, receipts: Vec::new() };
    // After Effects stops a picture that is no longer needed, for example when the user goes to
    // another time. It must not be asked for anything after that: it would show an error.
    let stopped = Cell::new(None::<Error>);
    // After Effects hands out each frame once.
    let mut layers = HashMap::<i32, Option<Rc<Layer>>>::new();
    let mut layer = |frame: i32| -> Result<Option<Rc<Layer>>, Error> {
        if let Some(layer) = layers.get(&frame) {
            return Ok(layer.clone());
        }
        if let Some(e) = stopped.get() {
            return Err(e);
        }
        let layer = match plan.id(frame) {
            Some(id) => callbacks.checkout_layer_pixels(id).inspect_err(|e| stopped.set(Some(*e)))?.map(Rc::new),
            // It has no effects on it; a layer that Motion Tile made larger does not match it.
            None => match direct.frame::<T>(frame) {
                Err(Error::InterruptCancel) => {
                    stopped.set(Some(Error::InterruptCancel));
                    return Err(Error::InterruptCancel);
                }
                got => got.ok().map(Rc::new).filter(|l| {
                    layers.get(&plan.shown).and_then(Option::as_ref).is_none_or(|s| (s.width(), s.height()) == (l.width(), l.height()))
                }),
            },
        };
        layers.insert(frame, layer.clone());
        Ok(layer)
    };
    let Some(shown) = layer(frame)? else {
        // Not a video, or a frame that could not be had: show what there is.
        return match callbacks.checkout_layer_pixels(NOW)? {
            Some(now) => match callbacks.checkout_output()? {
                Some(mut output) => output.copy_from(&now, None, None).map(Ok),
                None => Ok(Ok(())),
            },
            None => Ok(Ok(())),
        };
    };
    let (mut start, mut end) = (frame, frame + 1);
    let mut moves = false;
    if skip_repeats {
        let mut known = HashMap::new();
        let mut change = |k| {
            for f in [k - 1, k] {
                if !known.contains_key(&f) {
                    known.insert(f, pixels::small::<T>(&*layer(f).ok()??));
                }
            }
            Some(repeats::change(&known[&(k - 1)], &known[&k]))
        };
        (start, end) = repeats::drawing(frame, plan.begin.floor() as i32, |k| repeats::repeats(k, &mut change));
        moves = end - start > 1 && plan.at > frame as f64 && change(frame + 1).is_some_and(|c| c.kind != repeats::Kind::None);
        if let Some(e) = stopped.get() {
            return Err(e);
        }
    }
    // A cut often begins inside a frame: its first drawing is shown whole and moves on from there.
    let mut from = if skip_repeats { plan.begin.min(plan.at).max(start as f64) } else { start as f64 };
    let mut middle = None;
    if let Some((a, b)) = plan.passing.filter(|_| !skip_repeats || plan.shutter > (end - start) as f64) {
        let nearest = if skip_repeats && plan.at - start as f64 > end as f64 - plan.at { end } else if skip_repeats { start } else { frame };
        middle = layer(nearest)?.map(|l| (l, (nearest as f64 - plan.at) / (b - a) as f64));
        if middle.is_some() {
            (start, end, from) = (a, b, a as f64);
        }
    }
    let mut between = (plan.at - from) / (end as f64 - from);
    let shutter = plan.shutter / (end as f64 - from);
    let mut pair = if between > 0.0 || shutter > 0.0 { layer(start)?.zip(layer(end)?) } else { None };
    if pair.is_none() && between == 0.0 && shutter > 0.0 && frame > 0 {
        // The last clip frame moves on as it came.
        middle = None;
        between = 1.0;
        pair = layer(frame - 1)?.zip(Some(shown.clone()));
    }
    // Up to a cut the last drawing has nothing to move to, but the camera behind it moves on.
    let beside = if moves { layer(frame + 1)? } else { None };
    // After Effects wants the output asked for after the frames.
    let Some(mut output) = callbacks.checkout_output()? else { return Ok(Ok(())) };
    let size = |l: &Layer| (l.width(), l.height());
    let mut made = Ok(false);
    if let Some((first, second)) = pair {
        if size(&first) == size(&second) && size(&first) == size(&output) {
            made = make::<T>(&first, &second, &mut output, between, shutter, middle.as_ref().map(|(l, shift)| (&**l, *shift)));
        }
    }
    if let (Ok(false), Some(next)) = (&made, &beside) {
        if size(&shown) == size(next) && size(next) == size(&output) {
            made = make::<T>(&shown, next, &mut output, plan.at - frame as f64, plan.shutter, None);
        }
    }
    if made != Ok(true) {
        output.copy_from(&shown, None, None)?;
    }
    Ok(made.map(|_| ()))
}

/// The render queue only says that something failed; the reason goes to the logs of the app.
fn log(message: &str) {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetLocalTime(time: *mut [u16; 8]);
    }
    let Some(local) = std::env::var_os("LOCALAPPDATA") else { return };
    let folder = std::path::Path::new(&local).join("Oniflow").join("logs");
    let mut time = [0; 8];
    unsafe { GetLocalTime(&mut time) };
    let [year, month, _, day, hour, minute, second, _] = time;
    let _ = std::fs::create_dir_all(&folder);
    if let Ok(mut file) = std::fs::File::options().append(true).create(true).open(folder.join("ae-effect.log")) {
        let _ = std::io::Write::write_all(&mut file, format!("{year}-{month:02}-{day:02} {hour:02}:{minute:02}:{second:02} {message}\n").as_bytes());
    }
}

/// Returns false when the frames belong to different shots, between which there is no picture.
fn make<T: Channel>(first: &Layer, second: &Layer, output: &mut Layer, between: f64, shutter: f64, middle: Option<(&Layer, f64)>) -> Result<bool, String> {
    // Returns whether the two frames belong to different shots.
    let run = |alpha: bool, output: &mut Layer| {
        let (a, b) = (pixels::read::<T>(first, alpha), pixels::read::<T>(second, alpha));
        let middle = middle.map(|(layer, shift)| (pixels::read::<T>(layer, alpha), shift as f32));
        let mut cut = false;
        ENGINE
            .between(&a, &b, between as f32, shutter as f32, middle.as_ref().map(|(p, shift)| (p, *shift)), |planes, stride, rest| {
                cut = !alpha && rest >= SCENE_CUT;
                if !cut {
                    pixels::write::<T>(output, planes, stride, alpha);
                }
            })
            .map_err(|e| format!("Oniflow Ramp could not use the graphics card: {e}"))?;
        Ok::<bool, String>(cut)
    };
    if run(false, output)? {
        return Ok(false);
    }
    if [Some(first), Some(second), middle.map(|m| m.0)].into_iter().flatten().any(|l| !pixels::is_solid::<T>(l)) {
        run(true, output)?;
    }
    Ok(true)
}

impl AdobePluginGlobal for Plugin {
    fn params_setup(&self, params: &mut ae::Parameters<Params>, _: InData, _: OutData) -> Result<(), Error> {
        params.add(Params::RemoveDuplicates, "Remove duplicates", ae::CheckBoxDef::setup(|p| {
            p.set_default(false);
        }))?;
        // As in RSMB: 0.5 is a normal camera (180 degrees), 1 smears from one frame to the next.
        params.add(Params::MotionBlur, "Motion blur", ae::FloatSliderDef::setup(|p| {
            p.set_valid_min(0.0);
            p.set_valid_max(4.0);
            p.set_slider_min(0.0);
            p.set_slider_max(4.0);
            p.set_default(0.0);
            p.set_precision(2);
        }))
    }

    fn handle_command(&self, command: ae::Command, in_data: InData, mut out_data: OutData, params: &mut ae::Parameters<Params>) -> Result<(), Error> {
        match command {
            ae::Command::About => out_data.set_return_msg("Oniflow Ramp 0.1\rSmooth slow motion and speed ramps.\rUses RIFE 4.25 (MIT, hzwer)."),
            ae::Command::GlobalSetup => {
                let _ = PLUGIN.set(aegp::suites::Utility::new()?.register_with_aegp("Oniflow Ramp")?);
            }
            ae::Command::SmartPreRender { mut extra } => {
                let scale = in_data.time_scale() as f64;
                let now = in_data.current_time() as f64 / scale;
                let tick = in_data.time_step().unsigned_abs() as f64 / scale;
                let wanted = Wanted {
                    skip_repeats: params.checkout(Params::RemoveDuplicates)?.as_checkbox()?.value(),
                    blur: params.checkout(Params::MotionBlur)?.as_float_slider()?.value(),
                };
                let (times, plan) = plan(&in_data, now, tick, wanted).unwrap_or_default();
                extra.callbacks().guid_mix_in_ptr(&[plan.at, plan.shown as f64, plan.begin, plan.shutter])?;
                let mut request = extra.output_request();
                let tick = (tick * SCALE as f64) as i32;
                let checkout = |id: u32, at: f64, request: &_| extra.callbacks().checkout_layer(0, id as i32, request, time(at).value, tick, SCALE);
                // The network sees more in the whole picture than in the part that is asked for.
                let shown = plan.id(plan.shown).and_then(|id| times[id as usize]);
                let whole = checkout(SIZE, shown.unwrap_or(now), &request)?.max_result_rect;
                // But Motion Tile makes a layer many times the size of the comp, too much for the
                // memory of the graphics card. Frames read from the source itself are always whole,
                // so where they can be needed the area is only cut when they do not fit anyway.
                let mut area = whole;
                let (x, y) = (in_data.downsample_x(), in_data.downsample_y());
                let larger = |side: i32, source: i32, num: i32, den: u32| side as f64 > source as f64 * num as f64 / den.max(1) as f64 + 1.0;
                if times.iter().all(Option::is_some)
                    || larger(whole.right - whole.left, in_data.width(), x.num, x.den)
                    || larger(whole.bottom - whole.top, in_data.height(), y.num, y.den)
                {
                    let asked = request.rect;
                    let around = |num: i32, den: u32| (AROUND * num as f64 / den.max(1) as f64).ceil() as i32;
                    let (left, right) = part(asked.left, asked.right, (whole.left, whole.right), around(x.num, x.den));
                    let (top, bottom) = part(asked.top, asked.bottom, (whole.top, whole.bottom), around(y.num, y.den));
                    let size = |r: &sys::PF_LRect| (r.right - r.left) as i64 * (r.bottom - r.top) as i64;
                    let some = sys::PF_LRect { left, top, right, bottom };
                    if asked.right > asked.left && asked.bottom > asked.top && size(&some) * 2 < size(&whole) {
                        area = some;
                    }
                }
                request.rect = area;
                if shown.is_none() {
                    checkout(NOW, now, &request)?;
                }
                for (id, at) in times.iter().enumerate() {
                    if let Some(at) = at {
                        checkout(id as u32, *at, &request)?;
                    }
                }
                extra.set_result_rect(area.into());
                extra.set_max_result_rect(whole.into());
                extra.set_returns_extra_pixels(true);
                extra.set_pre_render_data((plan, wanted.skip_repeats));
            }
            ae::Command::SmartRender { extra } => {
                let Some((plan, skip_repeats)) = extra.pre_render_data::<(Plan, bool)>() else { return Ok(()) };
                let callbacks = extra.callbacks();
                let made = match extra.bit_depth() {
                    8 => render::<u8>(&in_data, plan, *skip_repeats, &callbacks),
                    16 => render::<u16>(&in_data, plan, *skip_repeats, &callbacks),
                    _ => render::<f32>(&in_data, plan, *skip_repeats, &callbacks),
                }?;
                if let Err(message) = made {
                    out_data.set_error_msg(&message.chars().take(250).collect::<String>());
                    log(&message);
                    // An error, so that no picture without the effect ends up in a finished video.
                    return Err(Error::Generic);
                }
            }
            _ => {}
        }
        Ok(())
    }
}

/// After Effects 2021 and older only know this way to ask a file which effect it holds.
#[unsafe(no_mangle)]
#[allow(non_snake_case)]
pub unsafe extern "C" fn PluginDataEntryFunction(
    plugin: sys::PF_PluginDataPtr,
    register: Option<unsafe extern "C" fn(sys::PF_PluginDataPtr, *const u8, *const u8, *const u8, *const u8, i32, i32, i32, i32) -> sys::PF_Err>,
    _suites: *const sys::SPBasicSuite,
    _host: *const std::ffi::c_char,
    _host_version: *const std::ffi::c_char,
) -> sys::PF_Err {
    let Some(register) = register else { return sys::PF_Err_INVALID_CALLBACK as sys::PF_Err };
    let number = |text: &str| text.parse().unwrap_or(0);
    unsafe {
        register(
            plugin,
            concat!(env!("PIPL_NAME"), "\0").as_ptr(),
            concat!(env!("PIPL_MATCH_NAME"), "\0").as_ptr(),
            concat!(env!("PIPL_CATEGORY"), "\0").as_ptr(),
            concat!(env!("PIPL_ENTRYPOINT"), "\0").as_ptr(),
            number(env!("PIPL_KIND")),
            number(env!("PIPL_AE_SPEC_VER_MAJOR")),
            number(env!("PIPL_AE_SPEC_VER_MINOR")),
            8, // AE_Reserved_Info
        )
    }
}

#[cfg(test)]
mod tests {
    use super::part;

    #[test]
    fn only_the_part_around_what_is_asked_for() {
        assert_eq!(part(0, 1080, (0, 1920), 160), (0, 1536)); // stays inside the layer
        assert_eq!(part(500, 1580, (-1920, 3840), 160), (256, 1792));
        assert_eq!(part(540, 1620, (-1920, 3840), 160), (256, 1792)); // the same while it moves
        assert_eq!(part(0, 1080, (0, 1200), 160), (0, 1200));
        assert_eq!(part(3000, 3840, (-1920, 3840), 160), (2304, 3840));
        for from in -1500..2500 {
            let (start, end) = part(from, from + 1080, (-1920, 3840), 160);
            assert!(start <= from - 160 && end >= (from + 1240).min(3840));
        }
    }
}
