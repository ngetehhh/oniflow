//! RIFE 4.25 on the graphics card through DirectML, so it runs on NVIDIA, AMD and Intel.
use half::f16;
use ort::{environment::Environment, ep::{DirectML, directml::PerformancePreference}, session::Session, value::TensorRef};
use rayon::prelude::*;
use std::{ffi::c_void, path::PathBuf, sync::Mutex};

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
}

struct Loaded {
    environment: Environment,
    /// One per picture size, with and without motion blur, the most recent last.
    sessions: Vec<((usize, usize, bool), Session)>,
}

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

/// Pixels of all kept sessions together, enough for two in Full HD: about 1.3 GB of graphics memory
/// for a million.
const KEPT: usize = 4_200_000;

type Failure = Box<dyn std::error::Error>;

impl Engine {
    pub const fn new() -> Self {
        Self(Mutex::new(None))
    }

    /// Makes the picture at `time` (0..1) between two frames, smeared by `shutter` times the
    /// movement from the first to the second. With `middle`, a clip frame between them and how far
    /// it still has to move (0..1), that is the picture and the two only give
    /// the movement. Hands it to `take` as three
    /// planes with this line length. `take` also gets the share of their lines that do not match.
    pub fn between(&self, first: &Picture, second: &Picture, time: f32, shutter: f32, middle: Option<(&Picture, f32)>, take: impl FnOnce([&[f16]; 3], usize, f32)) -> Result<(), Failure> {
        let mut guard = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if guard.is_none() {
            let environment = ort::init_from(folder().join("onnxruntime.dll"))?.with_telemetry(false).build()?;
            *guard = Some(Loaded { environment, sessions: Vec::new() });
        }
        let loaded = guard.as_mut().unwrap();
        let mut take = Some(take);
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
    fn run<F: FnOnce([&[f16]; 3], usize, f32)>(&mut self, first: &Picture, second: &Picture, time: f32, shutter: f32, middle: Option<(&Picture, f32)>, take: &mut Option<F>) -> Result<(), Failure> {
        let loaded = self;
        let (w, h) = (padded(first.width), padded(first.height));
        let kind = (w, h, shutter > 0.0);
        match loaded.sessions.iter().position(|s| s.0 == kind) {
            Some(at) => {
                let session = loaded.sessions.remove(at);
                loaded.sessions.push(session);
            }
            None => {
                while loaded.sessions.len() == 3 || !loaded.sessions.is_empty() && loaded.sessions.iter().map(|s| s.0.0 * s.0.1).sum::<usize>() + w * h > KEPT {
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
        if let Some(take) = take.take() {
            take([red, green, blue], w, rest[0]);
        }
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
            let failure = engine.0.lock().unwrap().as_mut().unwrap().run(&a, &b, 0.5, 0.0, None, &mut Some(|_: [&[f16]; 3], _, _| ())).unwrap_err();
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
}
