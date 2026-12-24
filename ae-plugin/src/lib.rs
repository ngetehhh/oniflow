//! Oniflow Ramp: put on a layer with Time Remap, it makes the pictures between the clip's frames.
//! The effect reads the layer's own Time Remap curve, so no precomp is needed.
mod engine;
mod pixels;
mod repeats;

use after_effects as ae;
use ae::aegp::{self, LayerFlags, LayerStream, StreamValue, TimeMode};
use engine::Engine;
use pixels::Channel;

#[derive(Eq, PartialEq, Hash, Clone, Copy, Debug)]
enum Params {
    SkipRepeats,
}

#[derive(Default)]
struct Plugin {}

ae::define_effect!(Plugin, (), Params);

static ENGINE: Engine = Engine::new();

const SCALE: u32 = 120_000;
/// The panel's Time Remap expression shows the clip at normal speed this many seconds ahead of
/// the layer's start, which gives the effect every clip frame.
const FAR: f64 = 10_000.0;
/// Closer than this to a clip frame, the frame itself is shown, untouched.
const EXACT: f64 = 0.01;
/// Frames that stay further apart than this belong to different shots (Oniflow's own limit).
const SCENE_CUT: f32 = 0.12;

fn time(seconds: f64) -> ae::Time {
    ae::Time { value: (seconds * SCALE as f64).round() as i32, scale: SCALE }
}

fn seconds(t: ae::Time) -> f64 {
    t.value as f64 / t.scale as f64
}

/// Checkout ids next to the clip frames: the layer as it is now, and only its size.
const NOW: u32 = 100;
const SIZE: u32 = 101;

struct Curve {
    layer: aegp::LayerHandle,
    streams: aegp::suites::Stream,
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
        Ok(Self { layer, streams: aegp::suites::Stream::new()?, remapped, step, last, inside })
    }

    /// Clip position in frames at a layer time: the user's own keys, or with the expression.
    fn value(&self, at: f64, own_keys: bool) -> Result<f64, Error> {
        if !self.remapped {
            return Ok(at / self.step);
        }
        match self.streams.layer_stream_value(&self.layer, LayerStream::TimeRemap, TimeMode::LayerTime, time(at), own_keys)? {
            StreamValue::OneD(v) => Ok(v / self.step),
            _ => Err(Error::Generic),
        }
    }

    /// The layer time that shows a clip frame. Without the panel's expression only frames that
    /// the curve passes near `now` can be found.
    fn time_of(&self, frame: i32, now: f64, tick: f64) -> Result<Option<f64>, Error> {
        let target = frame as f64 + self.inside;
        if !self.remapped {
            return Ok(Some(target * self.step));
        }
        let far = FAR + target * self.step;
        if (self.value(far, false)? - target).abs() < 0.1 {
            return Ok(Some(far));
        }
        let here = self.value(now, true)?;
        if self.inside == 0.5 && here.floor() as i32 == frame {
            return Ok(Some(now));
        }
        for direction in [1.0, -1.0] {
            let (mut a, mut at_a) = (now, here);
            for _ in 0..240 {
                let b = a + direction * tick;
                let at_b = self.value(b, true)?;
                if (at_a < target) != (at_b < target) {
                    let (mut low, mut high) = (a, b);
                    for _ in 0..20 {
                        let middle = (low + high) / 2.0;
                        if (self.value(middle, true)? < target) == (at_a < target) { low = middle } else { high = middle }
                    }
                    return Ok(Some((low + high) / 2.0));
                }
                (a, at_a) = (b, at_b);
            }
        }
        Ok(None)
    }
}

/// Where the curve is, and which clip frames were checked out for it: `first + id`, where `found`.
#[derive(Clone, Default)]
struct Plan {
    at: f64,
    first: i32,
    found: Vec<bool>,
}

impl Plan {
    fn id(&self, frame: i32) -> Option<u32> {
        let id = usize::try_from(frame - self.first).ok()?;
        self.found.get(id)?.then_some(id as u32)
    }
}

/// The plan, and the layer times that show its frames.
fn plan(in_data: &InData, now: f64, tick: f64, skip_repeats: bool) -> Result<(Vec<Option<f64>>, Plan), Error> {
    let curve = Curve::read(in_data)?;
    let mut at = curve.value(now, true)?.clamp(0.0, curve.last as f64);
    if (at - at.round()).abs() < EXACT {
        at = at.round();
    }
    let frame = at.floor() as i32;
    let (first, last) = if skip_repeats {
        (frame - repeats::LONGEST, frame + repeats::LONGEST)
    } else {
        (frame, if at > frame as f64 { frame + 1 } else { frame })
    };
    let times = (first.max(0)..=last.min(curve.last)).map(|f| curve.time_of(f, now, tick)).collect::<Result<Vec<_>, _>>()?;
    let found = times.iter().map(Option::is_some).collect();
    Ok((times, Plan { at, first: first.max(0), found }))
}

/// Shows the clip at `plan.at`: a clip frame as it is, or the picture made between two of them.
fn render<T: Channel>(plan: &Plan, skip_repeats: bool, callbacks: &SmartRenderCallbacks) -> Result<Result<(), String>, Error> {
    let frame = plan.at.floor() as i32;
    // After Effects hands out each frame once.
    let mut layers = HashMap::<i32, Option<Rc<Layer>>>::new();
    let mut layer = |frame: i32| -> Result<Option<Rc<Layer>>, Error> {
        if let Some(layer) = layers.get(&frame) {
            return Ok(layer.clone());
        }
        let layer = match plan.id(frame) {
            Some(id) => callbacks.checkout_layer_pixels(id)?.map(Rc::new),
            None => None,
        };
        layers.insert(frame, layer.clone());
        Ok(layer)
    };
    let Some(shown) = layer(frame)? else {
        // Without the panel's expression the curve may not pass this frame: show what there is.
        return match callbacks.checkout_layer_pixels(NOW)? {
            Some(now) => match callbacks.checkout_output()? {
                Some(mut output) => output.copy_from(&now, None, None).map(Ok),
                None => Ok(Ok(())),
            },
            None => Ok(Ok(())),
        };
    };
    let (mut start, mut end) = (frame, frame + 1);
    if skip_repeats {
        let mut known = HashMap::new();
        (start, end) = repeats::drawing(frame, |k| {
            for f in [k - 1, k] {
                if !known.contains_key(&f) {
                    known.insert(f, pixels::small::<T>(&*layer(f).ok()??));
                }
            }
            Some(repeats::is_repeat(&known[&(k - 1)], &known[&k]))
        });
    }
    let between = (plan.at - start as f64) / (end - start) as f64;
    let pair = if between > 0.0 { layer(start)?.zip(layer(end)?) } else { None };
    // After Effects wants the output asked for after the frames.
    let Some(mut output) = callbacks.checkout_output()? else { return Ok(Ok(())) };
    let size = |l: &Layer| (l.width(), l.height());
    let mut made = Ok(false);
    if let Some((first, second)) = pair {
        if size(&first) == size(&second) && size(&first) == size(&output) {
            made = make::<T>(&first, &second, &mut output, between);
        }
    }
    if made != Ok(true) {
        output.copy_from(&shown, None, None)?;
    }
    Ok(made.map(|_| ()))
}

/// Returns false when the frames belong to different shots, between which there is no picture.
fn make<T: Channel>(first: &Layer, second: &Layer, output: &mut Layer, between: f64) -> Result<bool, String> {
    // Returns whether the two frames belong to different shots.
    let run = |alpha: bool, output: &mut Layer| {
        let (a, b) = (pixels::read::<T>(first, alpha), pixels::read::<T>(second, alpha));
        let mut cut = false;
        ENGINE
            .between(&a, &b, between as f32, |planes, stride, rest| {
                cut = !alpha && rest >= SCENE_CUT;
                if !cut {
                    pixels::write::<T>(output, planes, stride, alpha);
                }
            })
            .map_err(|e| format!("Oniflow Ramp could not start the graphics card: {e}"))?;
        Ok::<bool, String>(cut)
    };
    if run(false, output)? {
        return Ok(false);
    }
    if !pixels::is_solid::<T>(first) || !pixels::is_solid::<T>(second) {
        run(true, output)?;
    }
    Ok(true)
}

impl AdobePluginGlobal for Plugin {
    fn params_setup(&self, params: &mut ae::Parameters<Params>, _: InData, _: OutData) -> Result<(), Error> {
        params.add(Params::SkipRepeats, "Skip repeated frames", ae::CheckBoxDef::setup(|p| {
            p.set_default(false);
        }))
    }

    fn handle_command(&self, command: ae::Command, in_data: InData, mut out_data: OutData, params: &mut ae::Parameters<Params>) -> Result<(), Error> {
        match command {
            ae::Command::About => out_data.set_return_msg("Oniflow Ramp 0.1\rSmooth slow motion and speed ramps.\rUses RIFE 4.6 (MIT, hzwer)."),
            ae::Command::SmartPreRender { mut extra } => {
                let scale = in_data.time_scale() as f64;
                let now = in_data.current_time() as f64 / scale;
                let tick = in_data.time_step().unsigned_abs() as f64 / scale;
                let skip_repeats = params.checkout(Params::SkipRepeats)?.as_checkbox()?.value();
                let (times, plan) = plan(&in_data, now, tick, skip_repeats).unwrap_or_default();
                extra.callbacks().guid_mix_in_ptr(&[plan.at, plan.first as f64])?;
                let mut request = extra.output_request();
                let tick = (tick * SCALE as f64) as i32;
                let checkout = |id: u32, at: f64, request: &_| extra.callbacks().checkout_layer(0, id as i32, request, time(at).value, tick, SCALE);
                // The network needs the whole picture, also when only a part is asked for.
                let shown = plan.id(plan.at.floor() as i32).and_then(|id| times[id as usize]);
                let whole = checkout(SIZE, shown.unwrap_or(now), &request)?.max_result_rect;
                request.rect = whole;
                if shown.is_none() {
                    checkout(NOW, now, &request)?;
                }
                for (id, at) in times.iter().enumerate() {
                    if let Some(at) = at {
                        checkout(id as u32, *at, &request)?;
                    }
                }
                extra.set_result_rect(whole.into());
                extra.set_max_result_rect(whole.into());
                extra.set_returns_extra_pixels(true);
                extra.set_pre_render_data((plan, skip_repeats));
            }
            ae::Command::SmartRender { extra } => {
                let Some((plan, skip_repeats)) = extra.pre_render_data::<(Plan, bool)>() else { return Ok(()) };
                let callbacks = extra.callbacks();
                let made = match extra.bit_depth() {
                    8 => render::<u8>(plan, *skip_repeats, &callbacks),
                    16 => render::<u16>(plan, *skip_repeats, &callbacks),
                    _ => render::<f32>(plan, *skip_repeats, &callbacks),
                }?;
                if let Err(message) = made {
                    out_data.set_error_msg(&message.chars().take(250).collect::<String>());
                }
            }
            _ => {}
        }
        Ok(())
    }
}
