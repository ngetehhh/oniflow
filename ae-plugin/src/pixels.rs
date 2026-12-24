//! After Effects pixels (alpha, red, green, blue in 8, 16 or 32 bits) to and from the network's.
use crate::{engine::Picture, repeats::Small};
use after_effects::{Layer, aegp::WorldType};
use half::f16;
use rayon::prelude::*;
use std::sync::LazyLock;

pub trait Channel: Copy + PartialEq + Send + Sync + 'static {
    const FULL: Self;
    const WORLD: WorldType;
    fn to_half(self) -> f16;
    /// 0-1, as the network's values.
    fn to_float(self) -> f32;
    fn from_half(value: f16) -> Self;
}

static FROM_8: LazyLock<Vec<f16>> = LazyLock::new(|| (0..256).map(|v| f16::from_f32(v as f32 / 255.0)).collect());
static TO_8: LazyLock<Vec<u8>> = LazyLock::new(|| (0..=u16::MAX).map(|b| (f16::from_bits(b).to_f32() * 255.0).round() as u8).collect());
static FROM_16: LazyLock<Vec<f16>> = LazyLock::new(|| (0..=u16::MAX).map(|v| f16::from_f32(v as f32 / 32768.0)).collect());
static TO_16: LazyLock<Vec<u16>> = LazyLock::new(|| (0..=u16::MAX).map(|b| (f16::from_bits(b).to_f32() * 32768.0).round().clamp(0.0, 32768.0) as u16).collect());

impl Channel for u8 {
    const FULL: u8 = 255;
    const WORLD: WorldType = WorldType::U8;
    fn to_half(self) -> f16 { FROM_8[self as usize] }
    fn to_float(self) -> f32 { self as f32 / 255.0 }
    fn from_half(value: f16) -> u8 { TO_8[value.to_bits() as usize] }
}
impl Channel for u16 {
    const FULL: u16 = 32768;
    const WORLD: WorldType = WorldType::U15;
    fn to_half(self) -> f16 { FROM_16[self as usize] }
    fn to_float(self) -> f32 { self as f32 / 32768.0 }
    fn from_half(value: f16) -> u16 { TO_16[value.to_bits() as usize] }
}
impl Channel for f32 {
    const FULL: f32 = 1.0;
    const WORLD: WorldType = WorldType::F32;
    fn to_half(self) -> f16 { f16::from_f32(self) }
    fn to_float(self) -> f32 { self }
    fn from_half(value: f16) -> f32 { value.to_f32() }
}

fn line<T: Channel>(layer: &Layer, y: usize) -> &[[T; 4]] {
    let bytes = &layer.buffer()[y * layer.buffer_stride()..];
    debug_assert!(bytes.len() >= layer.width() * size_of::<[T; 4]>());
    // After Effects aligns its rows for the pixel type.
    unsafe { std::slice::from_raw_parts(bytes.as_ptr().cast(), layer.width()) }
}

/// The colours of a frame; or its alpha three times over, for frames with see-through parts.
pub fn read<T: Channel>(layer: &Layer, alpha: bool) -> Picture {
    let layer = Shared(layer);
    Picture::new(layer.get().width(), layer.get().height(), |y, planes| {
        let from = line::<T>(layer.get(), y);
        for (c, plane) in planes.into_iter().enumerate() {
            let channel = if alpha { 0 } else { c + 1 };
            for (to, pixel) in plane.iter_mut().zip(from) {
                *to = pixel[channel].to_half();
            }
        }
    })
}

/// A small copy, to find repeated drawings.
pub fn small<T: Channel>(layer: &Layer) -> Small {
    let layer = Shared(layer);
    Small::new(layer.get().width(), layer.get().height(), |y, to| {
        for (to, from) in to.iter_mut().zip(line::<T>(layer.get(), y)) {
            *to = [from[1], from[2], from[3]].map(T::to_float);
        }
    })
}

pub fn is_solid<T: Channel>(layer: &Layer) -> bool {
    let layer = Shared(layer);
    (0..layer.get().height()).into_par_iter().all(|y| line::<T>(layer.get(), y).iter().all(|p| p[0] == T::FULL))
}

/// Write the colours (alpha becomes solid), or only the alpha.
pub fn write<T: Channel>(output: &mut Layer, planes: [&[f16]; 3], stride: usize, alpha: bool) {
    let (width, height, row) = (output.width(), output.height(), output.buffer_stride());
    output.buffer_mut().par_chunks_mut(row).take(height).enumerate().for_each(|(y, bytes)| {
        let to: &mut [[T; 4]] = unsafe { std::slice::from_raw_parts_mut(bytes.as_mut_ptr().cast(), width) };
        for (x, pixel) in to.iter_mut().enumerate() {
            let value = |c: usize| T::from_half(planes[c][y * stride + x]);
            if alpha {
                pixel[0] = value(0);
            } else {
                *pixel = [T::FULL, value(0), value(1), value(2)];
            }
        }
    });
}

/// Frames are only read while the threads of one call share them.
struct Shared<'a>(&'a Layer);
unsafe impl Sync for Shared<'_> {}
unsafe impl Send for Shared<'_> {}
impl Shared<'_> {
    fn get(&self) -> &Layer {
        self.0
    }
}
