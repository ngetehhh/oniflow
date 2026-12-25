//! Finds repeated drawings, also while the camera moves behind or with a held drawing.
//! Anime is often drawn on twos or threes; between two real drawings the motion should run evenly.
use rayon::prelude::*;
use std::{collections::HashMap, hash::{DefaultHasher, Hash, Hasher}, sync::Mutex};

/// Most frames from one drawing to the next. Held longer, it is a pause the animator wanted.
pub const LONGEST: i32 = 12;
/// Largest mean difference of any tile between repeats, 0-1.
const SAME: f32 = 0.0022;
const TILE: usize = 20;

/// A copy about 640 wide, to compare; averaging hides compression noise.
pub struct Small {
    width: usize,
    height: usize,
    colors: Vec<[f32; 3]>,
    gray: Vec<f32>,
    /// The drawn lines: `gray` without its soft light and shade.
    lines: Vec<f32>,
    hash: u64,
}

impl Small {
    /// `row(y, line)` fills a line of the picture with colours from 0 to 1.
    pub fn new(width: usize, height: usize, row: impl Fn(usize, &mut [[f32; 3]]) + Sync) -> Self {
        let block = width.div_ceil(640).max(1);
        let (w, h) = (width / block, height / block);
        let mut colors = vec![[0f32; 3]; w * h];
        colors.par_chunks_mut(w).enumerate().for_each_init(|| vec![[0f32; 3]; width], |line, (y, out)| {
            for from in 0..block {
                row(y * block + from, line);
                for (sum, pixels) in out.iter_mut().zip(line.chunks_exact(block)) {
                    for p in pixels {
                        for c in 0..3 {
                            sum[c] += p[c];
                        }
                    }
                }
            }
            for sum in out {
                *sum = sum.map(|v| v / (block * block) as f32);
            }
        });
        let gray: Vec<f32> = colors.iter().map(|c| 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]).collect();
        let soft = soften(&soften(&gray, w, h), w, h);
        let lines = gray.iter().zip(&soft).map(|(g, s)| g - s).collect();
        let mut hasher = DefaultHasher::new();
        (w, h).hash(&mut hasher);
        colors.iter().for_each(|c| c.map(f32::to_bits).hash(&mut hasher));
        Self { width: w, height: h, colors, gray, lines, hash: hasher.finish() }
    }
}

/// The mean of the 7x7 pixels around each one.
fn soften(from: &[f32], w: usize, h: usize) -> Vec<f32> {
    const REACH: usize = 3;
    let run = |from: &[f32], count: usize, length: usize, next: usize, line: usize| {
        let mut out = vec![0f32; from.len()];
        for l in 0..count {
            let at = |i: usize| l * line + i * next;
            let mut sum: f32 = (0..REACH.min(length)).map(|i| from[at(i)]).sum();
            let mut n = REACH.min(length);
            for i in 0..length {
                if i + REACH < length {
                    sum += from[at(i + REACH)];
                    n += 1;
                }
                if i > REACH {
                    sum -= from[at(i - REACH - 1)];
                    n -= 1;
                }
                out[at(i)] = sum / n as f32;
            }
        }
        out
    };
    run(&run(from, h, w, 1, w), w, h, w, 1)
}

/// Mean difference to `b` after moving `a`; large differences count as one size, so that a
/// character does not outweigh the background. Skips the edges, where nothing moves in.
fn cost(a: &[f32], b: &[f32], w: usize, h: usize, (dx, dy): (f32, f32), every: usize) -> f32 {
    let edge = 28.min(w / 4).min(h / 4) as isize;
    let (fx, fy) = ((-dx).floor(), (-dy).floor());
    let (ix, iy) = (fx as isize, fy as isize);
    let (rx, ry) = (-dx - fx, -dy - fy);
    let (mut sum, mut n) = (0.0, 0);
    let mut y = edge;
    while y < h as isize - edge {
        let at = |row: isize| (row * w as isize + edge + ix) as usize;
        let length = w - 2 * edge as usize;
        let (top, under) = (&a[at(y + iy)..][..length + 1], &a[at(y + iy + 1)..][..length + 1]);
        let to = &b[(y * w as isize + edge) as usize..][..length];
        let mut x = 0;
        while x < length {
            let moved = (top[x] * (1.0 - rx) + top[x + 1] * rx) * (1.0 - ry) + (under[x] * (1.0 - rx) + under[x + 1] * rx) * ry;
            sum += (moved - to[x]).abs().min(0.094);
            n += 1;
            x += every;
        }
        y += every as isize;
    }
    sum / n.max(1) as f32
}

/// How the picture as a whole moved from one frame to the next, coarse to fine.
fn camera(a: &Small, b: &Small) -> (f32, f32) {
    let try_all = |moves: Vec<(f32, f32)>, every| {
        moves.into_par_iter().map(|m| (cost(&a.gray, &b.gray, a.width, a.height, m, every), m))
            .min_by(|x, y| x.0.total_cmp(&y.0)).unwrap().1
    };
    let around = |(x, y): (f32, f32), step: f32, reach: i32| -> Vec<_> {
        (-reach..=reach).flat_map(|i| (-reach..=reach).map(move |j| (x + i as f32 * step, y + j as f32 * step))).collect()
    };
    let mut best = try_all(around((0.0, 0.0), 2.0, 12), 4);
    for step in [1.0, 0.5, 0.25] {
        best = try_all(around(best, step, 1), 2);
    }
    best
}

fn moved(from: &Small, x: usize, y: usize, (dx, dy): (f32, f32)) -> [f32; 3] {
    let (px, py) = ((x as f32 - dx).clamp(0.0, from.width as f32 - 1.0), (y as f32 - dy).clamp(0.0, from.height as f32 - 1.0));
    let (x0, y0) = (px as usize, py as usize);
    let (x1, y1) = ((x0 + 1).min(from.width - 1), (y0 + 1).min(from.height - 1));
    let (rx, ry) = (px - x0 as f32, py - y0 as f32);
    let p = |x: usize, y: usize| from.colors[y * from.width + x];
    std::array::from_fn(|c| {
        (p(x0, y0)[c] * (1.0 - rx) + p(x1, y0)[c] * rx) * (1.0 - ry) + (p(x0, y1)[c] * (1.0 - rx) + p(x1, y1)[c] * rx) * ry
    })
}

fn apart(a: [f32; 3], b: [f32; 3]) -> f32 {
    ((a[0] - b[0]).abs() + (a[1] - b[1]).abs() + (a[2] - b[2]).abs()) / 3.0
}

/// Every part of the picture either stands still or moves along with the camera. Next to lines
/// a difference of half the contrast there is only rounding of the movement.
fn explained(a: &Small, b: &Small, camera: (f32, f32)) -> bool {
    let (w, h) = (a.width, a.height);
    let side = camera.0.abs() as usize + 1;
    (0..h / TILE).into_par_iter().all(|row| {
        let mut sums = vec![0f32; w / TILE];
        for y in row * TILE..(row + 1) * TILE {
            for x in side..(w - side).min(sums.len() * TILE) {
                let to = b.colors[y * w + x];
                let still = apart(a.colors[y * w + x], to);
                if still <= SAME {
                    continue;
                }
                let rest = still.min(apart(moved(a, x, y, camera), to));
                let (mut low, mut high) = (f32::MAX, f32::MIN);
                for ny in y.saturating_sub(2)..(y + 3).min(h) {
                    for v in &b.gray[ny * w + x.saturating_sub(2)..ny * w + (x + 3).min(w)] {
                        low = low.min(*v);
                        high = high.max(*v);
                    }
                }
                sums[x / TILE] += (rest - 0.5 * (high - low)).max(0.0);
            }
        }
        sums.iter().all(|s| s / (TILE * TILE) as f32 <= SAME)
    })
}

/// The drawn lines stayed the same (or moved along with the camera), and only something soft like
/// smoke, light or glitter moves over them. Measured on a face held for 3 frames behind smoke:
/// up to 0.017 per tile in the repeats; the faintest new drawings of three clips start at 0.055.
fn same_lines(a: &Small, b: &Small, camera: (f32, f32)) -> bool {
    const FAINT: f32 = 0.025;
    /// More than this is a flash or a fade, which has to stay.
    const LIGHT: f32 = 0.015;
    let (w, h) = (a.width, a.height);
    let side = camera.0.abs() as usize + 1;
    let still = camera == (0.0, 0.0);
    // Per tile: changed lines, all lines, changed light.
    let tiles: Vec<[f32; 3]> = (0..h / TILE).into_par_iter().flat_map_iter(|row| {
        let mut sums = vec![[0f32; 3]; w / TILE];
        for y in row * TILE..(row + 1) * TILE {
            for x in side..(w - side).min(sums.len() * TILE) {
                let i = y * w + x;
                let (mut line, mut light) = ((a.lines[i] - b.lines[i]).abs(), (a.gray[i] - b.gray[i]).abs());
                if !still {
                    let near = |from: &[f32]| {
                        let (px, py) = (x as f32 - camera.0, (y as f32 - camera.1).clamp(0.0, h as f32 - 1.001));
                        let (x0, y0) = (px as usize, py as usize);
                        let (rx, ry, at) = (px - x0 as f32, py - y0 as f32, y0 * w + x0);
                        (from[at] * (1.0 - rx) + from[at + 1] * rx) * (1.0 - ry) + (from[at + w] * (1.0 - rx) + from[at + w + 1] * rx) * ry
                    };
                    line = line.min((near(&a.lines) - b.lines[i]).abs());
                    light = light.min((near(&a.gray) - b.gray[i]).abs());
                }
                let sum = &mut sums[x / TILE];
                sum[0] += line;
                sum[1] += b.lines[i].abs();
                sum[2] += light;
            }
        }
        sums.into_iter().map(|s| s.map(|v| v / (TILE * TILE) as f32))
    }).collect();
    // In a dark or pale picture new drawings change less, too.
    let mut contrast: Vec<f32> = tiles.iter().map(|t| t[1]).collect();
    contrast.sort_unstable_by(f32::total_cmp);
    let limit = (0.3 * contrast[contrast.len() * 95 / 100]).min(FAINT).max(SAME);
    tiles.iter().all(|t| t[0] <= limit) && tiles.iter().map(|t| t[2]).sum::<f32>() / tiles.len() as f32 <= LIGHT
}

static KNOWN: Mutex<Option<HashMap<(u64, u64), bool>>> = Mutex::new(None);

/// Whether `b`, the frame after `a`, still shows the same drawings.
pub fn is_repeat(a: &Small, b: &Small) -> bool {
    if (a.width, a.height) != (b.width, b.height) || a.width < 128 || a.height < 128 {
        return false;
    }
    if a.hash == b.hash {
        return true;
    }
    let key = (a.hash, b.hash);
    if let Some(known) = KNOWN.lock().unwrap_or_else(|e| e.into_inner()).get_or_insert_default().get(&key) {
        return *known;
    }
    let still = |a, b, camera| explained(a, b, camera) || same_lines(a, b, camera);
    let repeat = still(a, b, (0.0, 0.0)) || still(a, b, camera(a, b));
    let mut guard = KNOWN.lock().unwrap_or_else(|e| e.into_inner());
    let known = guard.get_or_insert_default();
    if known.len() > 20_000 {
        known.clear();
    }
    known.insert(key, repeat);
    repeat
}

/// The drawings around a frame: from which frame to which frame the motion runs.
/// `repeats(k)` tells whether frame k repeats frame k - 1; None: there is no such frame.
/// `begin` is the first frame of the cut: what was held before it does not count.
pub fn drawing(frame: i32, begin: i32, mut repeats: impl FnMut(i32) -> Option<bool>) -> (i32, i32) {
    let single = (frame, frame + 1);
    let mut start = frame;
    while start > begin && repeats(start) == Some(true) {
        start -= 1;
        if frame - start >= LONGEST {
            return single;
        }
    }
    let mut end = frame + 1;
    loop {
        match repeats(end) {
            Some(false) => return (start, end),
            Some(true) if end + 1 - start <= LONGEST => end += 1,
            _ => return single,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn runs(new: &'static [i32], last: i32) -> impl Fn(i32) -> (i32, i32) {
        move |frame| drawing(frame, 0, |k| (k >= 0 && k <= last).then(|| !new.contains(&k)))
    }

    #[test]
    fn motion_runs_from_drawing_to_drawing() {
        let at = runs(&[0, 2, 5, 6, 21], 24);
        assert_eq!([at(0), at(1), at(2), at(4), at(5)], [(0, 2), (0, 2), (2, 5), (2, 5), (5, 6)]);
        // Held for fifteen frames: a pause, every frame stays where it is.
        assert_eq!([at(6), at(9), at(20)], [(6, 7), (9, 10), (20, 21)]);
        assert_eq!(at(23), (23, 24));
    }

    #[test]
    fn a_cut_inside_a_held_drawing_starts_moving_at_once() {
        let repeats = |k| Some(k != 20);
        assert_eq!([drawing(15, 14, repeats), drawing(19, 14, repeats)], [(14, 20), (14, 20)]);
        assert_eq!(drawing(19, 0, repeats), (19, 20));
    }

    /// A textured background that moves along while a box is held for two frames.
    fn scene(pan: f32, bx: usize) -> Small {
        Small::new(1920, 1080, |y, line| {
            for (x, p) in line.iter_mut().enumerate() {
                let u = x as f32 - pan;
                let v = 0.5 + 0.2 * (u / 23.0).sin() * (y as f32 / 31.0).cos() + 0.15 * (u / 71.0 + y as f32 / 47.0).sin();
                *p = if (400..800).contains(&y) && (bx..bx + 300).contains(&x) { [0.9, 0.2, 0.1] } else { [v; 3] };
            }
        })
    }

    #[test]
    fn repeats_are_found_behind_a_camera_move() {
        let frames = [scene(0.0, 700), scene(5.25, 700), scene(10.5, 730), scene(10.5, 730)];
        assert!(is_repeat(&frames[0], &frames[1]));
        assert!(!is_repeat(&frames[1], &frames[2]));
        assert!(is_repeat(&frames[2], &frames[3]));
    }

    /// Set ONIFLOW_REPEATS to a folder with clip.rgb (1920x1080 rgb24) and answers.txt (r or n per frame).
    #[test]
    #[ignore]
    fn real_clip() {
        use std::io::Read;
        let folder = std::path::PathBuf::from(std::env::var("ONIFLOW_REPEATS").unwrap());
        let answers = std::fs::read_to_string(folder.join("answers.txt")).unwrap();
        let mut clip = std::fs::File::open(folder.join("clip.rgb")).unwrap();
        let mut bytes = vec![0u8; 1920 * 1080 * 3];
        let (mut before, mut right, mut wrong, mut time) = (None::<Small>, 0, [0, 0], std::time::Duration::ZERO);
        for answer in answers.trim().chars() {
            clip.read_exact(&mut bytes).unwrap();
            let start = std::time::Instant::now();
            let small = Small::new(1920, 1080, |y, line| {
                for (p, b) in line.iter_mut().zip(bytes[y * 5760..].chunks_exact(3)) {
                    *p = [b[0], b[1], b[2]].map(|v| v as f32 / 255.0);
                }
            });
            if let Some(before) = &before {
                let found = is_repeat(before, &small);
                if found == (answer == 'r') { right += 1 } else { wrong[found as usize] += 1 }
            }
            time += start.elapsed();
            before = Some(small);
        }
        println!("right {right}, missed repeats {}, new drawings called repeats {}, {time:?}", wrong[0], wrong[1]);
    }
}
