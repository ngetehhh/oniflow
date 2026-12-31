//! RIFE 4.25 on the graphics card through DirectML, so it runs on NVIDIA, AMD and Intel.
use half::f16;
use ort::{environment::Environment, ep::{DirectML, directml::PerformancePreference}, session::Session, value::TensorRef};
use rayon::prelude::*;
use std::{collections::HashMap, ffi::c_void, hash::{DefaultHasher, Hasher}, path::PathBuf, sync::Mutex};

/// A picture as the network wants it: red, green and blue apart, sides multiples of 64.
pub struct Picture {
    pub width: usize,
    pub height: usize,
    data: Vec<f16>,
}

fn padded(n: usize) -> usize {
    n.max(64).next_multiple_of(64)
}

impl Picture {
    /// `row(y, line)` fills three lines (red, green, blue) of `width` values.
    pub fn new(width: usize, height: usize, row: impl Fn(usize, [&mut [f16]; 3]) + Sync) -> Self {
        let (w, h) = (padded(width), padded(height));
        let mut data = vec![f16::ZERO; w * h * 3];
        let (red, rest) = data.split_at_mut(w * h);
        let (green, blue) = rest.split_at_mut(w * h);
        red.par_chunks_mut(w).zip(green.par_chunks_mut(w)).zip(blue.par_chunks_mut(w)).enumerate().for_each(|(y, ((r, g), b))| {
            row(y.min(height - 1), [&mut r[..width], &mut g[..width], &mut b[..width]]);
            for line in [r, g, b] {
                let last = line[width - 1];
                line[width..].fill(last);
            }
        });
        Self { width, height, data }
    }

    /// Mean difference to a frame of the same size, 0-1, from every 8th pixel each way.
    fn apart(&self, other: &Self) -> f32 {
        let w = padded(self.width);
        let lines = self.data.chunks_exact(w).zip(other.data.chunks_exact(w)).step_by(8);
        let pairs = lines.flat_map(|(a, b)| a.iter().zip(b).step_by(8));
        let (sum, n) = pairs.fold((0.0, 0), |(sum, n), (a, b)| (sum + (a.to_f32() - b.to_f32()).abs(), n + 1));
        sum / n as f32
    }

    /// Every 8th line is quick to read and enough to tell frames apart.
    fn add_to(&self, hasher: &mut DefaultHasher) {
        hasher.write_usize(self.width);
        for line in self.data.chunks_exact(padded(self.width)).step_by(8) {
            hasher.write(unsafe { std::slice::from_raw_parts(line.as_ptr().cast(), size_of_val(line)) });
        }
    }
}

struct Loaded {
    environment: Environment,
    /// One per picture size, with and without motion blur, the most recent last.
    sessions: Vec<((usize, usize, bool), Session)>,
    room: fn() -> Option<i64>,
    /// The share of lines that do not match halfway between two frames.
    halfway: HashMap<u64, f32>,
}

/// From this share on, it is measured halfway between the frames. It grows towards either frame, in
/// fast action by up to 0.2. Taken where the picture is, two frames were first one shot and then
/// two, and the motion jumped back.
const UNSURE: f32 = 0.38;
/// Frames this far apart are always measured halfway: close to one of them, the network sometimes
/// finds a match (0.24) for a shot that has none (0.71). Seen from 0.24 apart.
const UNLIKE: f32 = 0.08;

/// Gets the picture as three planes with this line length, and the share of lines that do not match.
type Take<'a> = &'a mut dyn FnMut([&[f16]; 3], usize, f32);

pub struct Engine(Mutex<Option<Loaded>>);

unsafe extern "system" {
    fn GetModuleHandleExW(flags: u32, address: *const c_void, module: *mut *mut c_void) -> i32;
    fn GetModuleFileNameW(module: *mut c_void, name: *mut u16, size: u32) -> u32;
}

/// The folder this plug-in was loaded from; the model and runtime lie next to it.
fn folder() -> PathBuf {
    let mut module = std::ptr::null_mut();
    let mut name = [0u16; 1024];
    // 4 | 2: find the module by an address inside it, without keeping it loaded.
    let length = unsafe {
        GetModuleHandleExW(6, folder as *const c_void, &mut module);
        GetModuleFileNameW(module, name.as_mut_ptr(), name.len() as u32)
    };
    let mut path = PathBuf::from(String::from_utf16_lossy(&name[..length as usize]));
    path.pop();
    path
}

/// Pixels of all kept sessions together, enough for two in Full HD.
const KEPT: usize = 4_200_000;
/// Graphics memory a session takes for each pixel.
const BYTES: usize = 1500;

#[link(name = "dxgi")]
unsafe extern "system" {
    fn CreateDXGIFactory1(id: *const u128, factory: *mut *mut c_void) -> i32;
}

/// Graphics memory After Effects can still use, of what Windows grants it at the moment, less a part
/// left for its own work. Beyond that Windows moves memory around, slowly enough to reset the card.
fn room() -> Option<i64> {
    // IDXGIFactory6 and IDXGIAdapter3, both in every Windows 10 since 1803.
    const FACTORY: u128 = u128::from_le_bytes([0x4f, 0x69, 0xb6, 0xc1, 0x09, 0xff, 0xa9, 0x44, 0xb0, 0x3c, 0x77, 0x90, 0x0a, 0x0a, 0x1d, 0x17]);
    const ADAPTER: u128 = u128::from_le_bytes([0xa4, 0x67, 0x59, 0x64, 0x92, 0x13, 0x10, 0x43, 0xa7, 0x98, 0x80, 0x53, 0xce, 0x3e, 0x93, 0xfd]);
    type Release = extern "system" fn(*mut c_void) -> u32;
    type Adapter = extern "system" fn(*mut c_void, u32, u32, *const u128, *mut *mut c_void) -> i32;
    type Memory = extern "system" fn(*mut c_void, u32, u32, *mut [u64; 4]) -> i32;
    unsafe {
        let method = |object: *mut c_void, at: usize| *(*(object as *const *const *const c_void)).add(at);
        let release = |object| std::mem::transmute::<_, Release>(method(object, 2))(object);
        let (mut factory, mut adapter, mut memory) = (std::ptr::null_mut(), std::ptr::null_mut(), [0u64; 4]);
        if CreateDXGIFactory1(&FACTORY, &mut factory) < 0 {
            return None;
        }
        // EnumAdapterByGpuPreference: the first with high performance, as the sessions use.
        let found = std::mem::transmute::<_, Adapter>(method(factory, 29))(factory, 0, 2, &ADAPTER, &mut adapter);
        release(factory);
        if found < 0 {
            return None;
        }
        // QueryVideoMemoryInfo: granted, in use.
        let known = std::mem::transmute::<_, Memory>(method(adapter, 14))(adapter, 0, 0, &mut memory);
        release(adapter);
        (known >= 0 && memory[0] > 0).then(|| (memory[0] - memory[0] / 8) as i64 - memory[1] as i64)
    }
}

type Failure = Box<dyn std::error::Error>;

impl Engine {
    pub const fn new() -> Self {
        Self(Mutex::new(None))
    }

    /// Makes the picture at `time` (0..1) between two frames, smeared by `shutter` times the
    /// movement from the first to the second. With `middle`, a clip frame between them and how far
    /// it still has to move (0..1), that is the picture and the two only give
    /// the movement. Hands it to `take` as three
    /// planes with this line length. `take` also gets the share of their lines that do not match,
    /// the same at every time.
    pub fn between(&self, first: &Picture, second: &Picture, time: f32, shutter: f32, middle: Option<(&Picture, f32)>, mut take: impl FnMut([&[f16]; 3], usize, f32)) -> Result<(), Failure> {
        let mut guard = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if guard.is_none() {
            let environment = ort::init_from(folder().join("onnxruntime.dll"))?.with_telemetry(false).build()?;
            *guard = Some(Loaded { environment, sessions: Vec::new(), room, halfway: HashMap::new() });
        }
        let loaded = guard.as_mut().unwrap();
        let Err(failure) = loaded.run(first, second, time, shutter, middle, &mut take) else { return Ok(()) };
        // Windows resets a graphics card whose driver crashed or hung. Sessions from before that never
        // work again, and hold the lost device so that a new one gets it too: let go of all of them.
        // After running out of memory, that leaves room.
        loaded.sessions.clear();
        if is_lost(&*failure) {
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
        let again = loaded.run(first, second, time, shutter, middle, &mut take);
        if again.is_err() {
            loaded.sessions.clear();
        }
        again.map_err(|e| if is_lost(&*e) {
            "Windows reset the graphics card (its driver crashed, or it was overloaded). Save your project and restart After Effects.".into()
        } else {
            e
        })
    }
}

/// DXGI_ERROR_DEVICE_REMOVED, _HUNG, _RESET and _DRIVER_INTERNAL_ERROR.
fn is_lost(failure: &dyn std::error::Error) -> bool {
    let text = failure.to_string().to_uppercase();
    ["887A0005", "887A0006", "887A0007", "887A0020"].iter().any(|code| text.contains(code))
}

impl Loaded {
    fn run(&mut self, first: &Picture, second: &Picture, time: f32, shutter: f32, middle: Option<(&Picture, f32)>, take: Take) -> Result<(), Failure> {
        let loaded = self;
        let (w, h) = (padded(first.width), padded(first.height));
        let kind = (w, h, shutter > 0.0);
        let full = |needed: usize| (loaded.room)().is_some_and(|room| room < (needed * BYTES) as i64);
        match loaded.sessions.iter().position(|s| s.0 == kind) {
            Some(at) => {
                let session = loaded.sessions.remove(at);
                while !loaded.sessions.is_empty() && full(0) {
                    loaded.sessions.remove(0);
                }
                loaded.sessions.push(session);
            }
            None => {
                while !loaded.sessions.is_empty()
                    && (loaded.sessions.len() == 3 || loaded.sessions.iter().map(|s| s.0.0 * s.0.1).sum::<usize>() + w * h > KEPT || full(w * h))
                {
                    loaded.sessions.remove(0);
                }
                let session = Session::builder(&loaded.environment)?
                    .with_dimension_override("height", h as i64)?
                    .with_dimension_override("width", w as i64)?
                    .with_memory_pattern(false)?
                    .with_parallel_execution(false)?
                    .with_execution_providers([DirectML::default()
                        .with_performance_preference(PerformancePreference::HighPerformance)
                        .build()
                        .error_on_failure()])?
                    .commit_from_file(folder().join(if kind.2 { "rife425-blur.onnx" } else { "rife425.onnx" }))?;
                loaded.sessions.push((kind, session));
            }
        }
        let session = &mut loaded.sessions.last_mut().unwrap().1;
        let (ready, (middle, shift)) = (middle.is_some(), middle.unwrap_or((first, 0.0)));
        let (time, shutter, shift, ready) = ([time], [shutter], [shift], [ready as u8 as f32]);
        let shape = [1, 3, h, w];
        let mut inputs = ort::inputs![
            "first" => TensorRef::from_array_view((shape, &first.data[..]))?,
            "second" => TensorRef::from_array_view((shape, &second.data[..]))?,
            "time" => TensorRef::from_array_view(([1usize, 1, 1, 1], &time[..]))?
        ];
        if kind.2 {
            inputs.push(("middle".into(), TensorRef::from_array_view((shape, &middle.data[..]))?.into()));
            for (name, value) in [("shutter", &shutter), ("shift", &shift), ("ready", &ready)] {
                inputs.push((name.into(), TensorRef::from_array_view(([1usize, 1, 1, 1], &value[..]))?.into()));
            }
        }
        let made = session.run(inputs)?;
        let (_, picture) = made["between"].try_extract_tensor::<f16>()?;
        let (_, rest) = made["rest"].try_extract_tensor::<f32>()?;
        let (red, others) = picture.split_at(w * h);
        let (green, blue) = others.split_at(w * h);
        let rest = rest[0];
        if time[0] == 0.5 || rest < UNSURE && first.apart(second) < UNLIKE {
            take([red, green, blue], w, rest);
            return Ok(());
        }
        let mut hasher = DefaultHasher::new();
        first.add_to(&mut hasher);
        second.add_to(&mut hasher);
        let key = hasher.finish();
        if let Some(rest) = loaded.halfway.get(&key) {
            take([red, green, blue], w, *rest);
            return Ok(());
        }
        let [red, green, blue] = [red, green, blue].map(<[f16]>::to_vec);
        drop(made);
        let mut rest = 0.0;
        loaded.run(first, second, 0.5, shutter[0], None, &mut |_, _, halfway| rest = halfway)?;
        loaded.halfway.insert(key, rest);
        take([&red, &green, &blue], w, rest);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[link(name = "d3d12")]
    unsafe extern "system" {
        fn D3D12CreateDevice(adapter: *mut c_void, level: u32, id: *const [u8; 16], device: *mut *mut c_void) -> i32;
    }

    /// This process's own graphics device, the one the sessions use. Losing it does not touch other programs.
    fn device() -> *mut c_void {
        // ID3D12Device5, 8b4f173b-2fea-4b80-8f58-4307191ab95d
        let id = [0x3b, 0x17, 0x4f, 0x8b, 0xea, 0x2f, 0x80, 0x4b, 0x8f, 0x58, 0x43, 0x07, 0x19, 0x1a, 0xb9, 0x5d];
        let mut device = std::ptr::null_mut();
        assert_eq!(unsafe { D3D12CreateDevice(std::ptr::null_mut(), 0xb000, &id, &mut device) }, 0);
        device
    }

    fn call(device: *mut c_void, method: usize) {
        unsafe {
            let table = *(device as *const *const extern "system" fn(*mut c_void) -> i32);
            (*table.add(method))(device);
        }
    }
    const RELEASE: usize = 2;
    const REMOVE_DEVICE: usize = 58;

    /// Needs a graphics card, and the runtime and models next to the test program.
    #[test]
    #[ignore]
    fn goes_on_after_the_graphics_card_was_reset() {
        let picture = |shift: usize| Picture::new(256, 256, move |y, lines| {
            for line in lines {
                for (x, v) in line.iter_mut().enumerate() {
                    *v = f16::from_f32(((x + shift) / 16 + y / 16) as f32 % 2.0);
                }
            }
        });
        let (a, b) = (picture(0), picture(4));
        let engine = Engine::new();
        let make = || {
            let mut out = Vec::new();
            engine.between(&a, &b, 0.5, 0.0, None, |planes, _, _| out = planes[0].to_vec()).map(|_| out).map_err(|e| e.to_string())
        };
        let before = make().unwrap();

        let lost = device();
        call(lost, REMOVE_DEVICE);
        call(lost, RELEASE);
        // What the effect did until now: every picture fails.
        for _ in 0..2 {
            let failure = engine.0.lock().unwrap().as_mut().unwrap().run(&a, &b, 0.5, 0.0, None, &mut |_, _, _| ()).unwrap_err();
            assert!(is_lost(&*failure), "{failure}");
        }
        assert_eq!(make().unwrap(), before);

        // Another part of the program holds on to the lost device: say what to do.
        let lost = device();
        call(lost, REMOVE_DEVICE);
        let message = make().unwrap_err();
        println!("held by others: {message}");
        assert!(message.contains("restart After Effects"));
        call(lost, RELEASE);
        assert_eq!(make().unwrap(), before);
    }

    /// Needs a graphics card, and the runtime and models next to the test program.
    #[test]
    #[ignore]
    fn lets_go_of_sessions_when_graphics_memory_runs_out() {
        let picture = |width: usize, height: usize| Picture::new(width, height, |y, lines| {
            for line in lines {
                line.fill(f16::from_f32((y / 16) as f32 % 2.0));
            }
        });
        let sizes = [(1280, 704), (704, 1280), (640, 640)];
        let engine = Engine::new();
        let run = |(w, h): (usize, usize)| {
            let a = picture(w, h);
            let start = std::time::Instant::now();
            engine.between(&a, &a, 0.5, 0.0, None, |_, _, _| ()).unwrap();
            (engine.0.lock().unwrap().as_ref().unwrap().sessions.len(), start.elapsed().as_millis(), room().unwrap() >> 20)
        };
        println!("room before: {} MB", room().unwrap() >> 20);
        let start = std::time::Instant::now();
        (0..100).for_each(|_| assert!(room().is_some()));
        println!("asking takes {:?}", start.elapsed() / 100);
        // Enough memory: all are kept.
        for (n, size) in sizes.into_iter().enumerate() {
            let made = run(size);
            println!("{size:?}: {} kept, {} ms, room {} MB", made.0, made.1, made.2);
            assert_eq!(made.0, n + 1);
        }
        println!("again: {:?}", run(sizes[0]));
        // Overcommitted: only the one in use stays, and its picture is still made.
        engine.0.lock().unwrap().as_mut().unwrap().room = || Some(-1);
        for size in sizes {
            let made = run(size);
            println!("full, {size:?}: {} kept, {} ms, room {} MB", made.0, made.1, made.2);
            assert_eq!(made.0, 1);
        }
    }
}
