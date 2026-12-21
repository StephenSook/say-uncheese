//! Pillow's centered crop and separable RGB8 filters. Round each pass to
//! bytes, using the smaller intermediate on reductions.
use crate::Pixels;
use std::f64::consts::PI;

const SHIFT: u32 = 22;
fn sinc(x: f64) -> f64 {
    if x == 0. {
        1.
    } else {
        libm::sin(PI * x) / (PI * x)
    }
}

fn kernel(x: f64, cubic: bool) -> f64 {
    let x = x.abs();
    if cubic {
        if x < 1. {
            ((1.5 * x - 2.5) * x) * x + 1.
        } else if x < 2. {
            -0.5 * (((x - 5.) * x + 8.) * x - 4.)
        } else {
            0.
        }
    } else if x < 3. {
        sinc(x) * sinc(x / 3.)
    } else {
        0.
    }
}

struct Filter {
    first: usize,
    weights: Vec<i32>,
}
fn filters(input: u32, output: u32, crop: f64, cubic: bool) -> Vec<Filter> {
    // The resize API passes the four crop coordinates as single precision.
    let left = ((input as f64 - crop) * 0.5) as f32;
    let right = ((input as f64 - crop) * 0.5 + crop) as f32;
    let scale = (right - left) as f64 / output as f64;
    let stretch = scale.max(1.);
    let support = stretch * if cubic { 2. } else { 3. };
    (0..output)
        .map(|i| {
            let center = left as f64 + (i as f64 + 0.5) * scale;
            let first = ((center - support + 0.5) as usize).min(input as usize - 1);
            let end = ((center + support + 0.5) as usize).min(input as usize);
            let values: Vec<_> = (first..end)
                .map(|j| kernel((j as f64 - center + 0.5) * (1. / stretch), cubic))
                .collect();
            let sum: f64 = values.iter().sum();
            let weights = values
                .iter()
                .map(|v| libm::round(v / sum * (1 << SHIFT) as f64) as i32)
                .collect();
            Filter { first, weights }
        })
        .collect()
}

fn sample(source: &[u8], stride: usize, weights: &[i32], out: &mut [u8]) {
    let mut sum = [1 << (SHIFT - 1); 3];
    for (i, &weight) in weights.iter().enumerate() {
        let index = i * stride;
        for j in 0..3 {
            sum[j] += weight * source[index + j] as i32;
        }
    }
    for j in 0..3 {
        out[j] = (sum[j] >> SHIFT).clamp(0, 255) as u8;
    }
}

impl Pixels {
    pub(crate) fn fit(&self, width: u32, height: u32, cubic: bool) -> Pixels {
        let (w, h) = (self.width as f64, self.height as f64);
        let ratio = width as f64 / height as f64;
        let (cw, ch) = if cubic {
            (w, h)
        } else if w / h > ratio {
            (ratio * h, h)
        } else if w / h < ratio {
            (w, w / ratio)
        } else {
            (w, h)
        };
        let xs = filters(self.width, width, cw, cubic);
        let ys = filters(self.height, height, ch, cubic);
        if height < self.height
            && width as u64 * self.height as u64 > height as u64 * self.width as u64
        {
            let left = xs[0].first;
            let last = xs.last().unwrap();
            let cols = last.first + last.weights.len() - left;
            let mut row = vec![0; 3 * cols];
            let mut out = Pixels::new(width, height, 0);
            for (f, dst) in ys.iter().zip(out.rgb.chunks_exact_mut(width as usize * 3)) {
                let stride = self.width as usize * 3;
                for (i, p) in row.chunks_exact_mut(3).enumerate() {
                    sample(
                        &self.rgb[f.first * stride + (left + i) * 3..],
                        stride,
                        &f.weights,
                        p,
                    );
                }
                for (f, p) in xs.iter().zip(dst.chunks_exact_mut(3)) {
                    sample(&row[(f.first - left) * 3..], 3, &f.weights, p);
                }
            }
            return out;
        }
        // Bound the intermediate image even for very tall, narrow inputs.
        let top = ys[0].first;
        let last = ys.last().unwrap();
        let end = last.first + last.weights.len();
        let stride = 3 * width as usize;
        let mut rows = vec![0; stride * (end - top)];
        for (row, dst) in rows.chunks_exact_mut(stride).enumerate() {
            let src = &self.rgb[(top + row) * 3 * self.width as usize..];
            for (f, p) in xs.iter().zip(dst.chunks_exact_mut(3)) {
                sample(&src[f.first * 3..], 3, &f.weights, p);
            }
        }
        let mut out = Pixels::new(width, height, 0);
        for (f, dst) in ys.iter().zip(out.rgb.chunks_exact_mut(stride)) {
            let src = &rows[(f.first - top) * stride..];
            for (i, p) in dst.chunks_exact_mut(3).enumerate() {
                sample(&src[i * 3..], stride, &f.weights, p);
            }
        }
        out
    }
}
