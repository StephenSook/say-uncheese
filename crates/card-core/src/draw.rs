//! Aliased RGB primitives adapted from Pillow's Draw.c and ImageDraw.py.
//! Bounds are inclusive. The Python wrapper truncates coordinates toward zero.
use crate::Pixels;
use libm::{atan2, ceil, cos, hypot, round, roundf, sin};
use std::f64::consts::PI;

pub type Point = (i32, i32);
pub type Rect = [i32; 4];
pub type Color = u32;
pub fn rgb(c: Color) -> [u8; 3] {
    [(c >> 16) as u8, (c >> 8) as u8, c as u8]
}

struct Edge {
    x: i32,
    y: i32,
    low: i32,
    high: i32,
    slope: f32,
}
impl Edge {
    fn at(&self, y: i32) -> f32 {
        // Fix the single rounding used by the arm64 Pillow build on every target.
        libm::fmaf((y - self.y) as f32, self.slope, self.x as f32)
    }
    fn end(&self, y: i32) -> bool {
        (y == self.low || y == self.high) && self.slope != 0.
    }
}
fn down(x: f64) -> i32 {
    (ceil(x.abs() - 0.5) as i32) * if x < 0. { -1 } else { 1 }
}

impl Pixels {
    pub(crate) fn new(width: u32, height: u32, color: Color) -> Self {
        Self {
            width,
            height,
            rgb: rgb(color).repeat(width as usize * height as usize),
        }
    }
    fn span(&mut self, left: i32, y: i32, right: i32, c: Color) {
        let l = left.max(0);
        let r = right.min(self.width as i32 - 1);
        if y < 0 || y >= self.height as i32 || l > r {
            return;
        }
        let row = y as usize * self.width as usize;
        let color = rgb(c);
        for pixel in
            self.rgb[3 * (row + l as usize)..3 * (row + r as usize + 1)].chunks_exact_mut(3)
        {
            pixel.copy_from_slice(&color);
        }
    }
    pub fn rect(&mut self, [l, t, r, b]: Rect, c: Color) {
        for y in t.max(0)..=b.min(self.height as i32 - 1) {
            self.span(l, y, r, c);
        }
    }
    pub fn border(&mut self, [l, t, r, b]: Rect, c: Color, w: i32) {
        self.rect([l, t, r, t + w - 1], c);
        self.rect([l, b - w + 1, r, b], c);
        self.rect([l, t, l + w - 1, b], c);
        self.rect([r - w + 1, t, r, b], c);
    }
    pub fn poly(&mut self, points: &[Point], c: Color) {
        let mut edges = Vec::with_capacity(points.len());
        let mut top = self.height as i32;
        let mut bottom = 0;
        for (i, &(x, y)) in points.iter().enumerate() {
            let (u, v) = points[(i + 1) % points.len()];
            top = top.min(y);
            bottom = bottom.max(y);
            if y == v {
                self.span(x.min(u), y, x.max(u), c);
            } else {
                edges.push(Edge {
                    x,
                    y,
                    low: y.min(v),
                    high: y.max(v),
                    slope: (u - x) as f32 / (v - y) as f32,
                });
            }
        }
        let mut xs = Vec::with_capacity(edges.len() * 2);
        let bottom = bottom.min(self.height as i32);
        for y in top.max(0)..=bottom {
            xs.clear();
            for (i, e) in edges.iter().enumerate() {
                if y < e.low || y > e.high {
                    continue;
                }
                let mut x = e.at(y);
                if y == e.high && y < bottom {
                    xs.push(x);
                } else if e.end(y) {
                    // Join shallow edges at a shared corner using the adjacent row.
                    let next = if y == e.high { y - 1 } else { y + 1 };
                    for other in &edges[..i] {
                        if other.end(y)
                            && roundf(x) == roundf(other.at(y))
                            && (other.low..=other.high).contains(&next)
                        {
                            let (a, b) = (e.at(next), other.at(next));
                            if x > a.max(b) + 1. {
                                x = roundf(a.max(b)) + 1.;
                            } else if x < a.min(b) - 1. {
                                x = roundf(a.min(b)) - 1.;
                            }
                            break;
                        }
                    }
                }
                xs.push(x);
            }
            xs.sort_unstable_by(f32::total_cmp);
            for pair in xs.chunks_exact(2) {
                self.span(roundf(pair[0]) as i32, y, down(pair[1] as f64), c);
            }
        }
    }
    fn segment(&mut self, (x, y): Point, (u, v): Point, c: Color, w: i32) {
        let (dx, dy) = ((u - x) as f64, (v - y) as f64);
        let length = hypot(dx, dy);
        if length == 0. {
            self.span(x, y, x, c);
            return;
        }
        let min = ((w - 1) / 2) as f64 / length;
        let max = (w / 2) as f64 / length;
        let (a, b, d, e) = (
            down(min * dy),
            down(max * dy),
            down(min * dx),
            down(max * dx),
        );
        self.poly(
            &[
                (x - a, y + e),
                (u - a, v + e),
                (u + b, v - d),
                (x + b, y - d),
            ],
            c,
        );
    }
    pub fn line(&mut self, points: &[Point], c: Color, w: i32) {
        for p in points.windows(2) {
            self.segment(p[0], p[1], c, w);
        }
        if w <= 4 {
            return;
        }
        let bearing = |(x, y): Point, (u, v): Point| {
            (atan2((u - x) as f64, (y - v) as f64) * (180. / PI)).rem_euclid(360.)
        };
        for p in points.windows(3) {
            let a = bearing(p[0], p[1]);
            let b = bearing(p[1], p[2]);
            if a == b {
                continue;
            }
            let (start, end) = if b - a > 180. || (b < a && b - a > -180.) {
                (b, a)
            } else {
                (a - 180., b - 180.)
            };
            let (x, y) = p[1];
            let r = w as f64 / 2. - 1.;
            let bounds = [
                (x as f64 - r) as i32,
                (y as f64 - r) as i32,
                (x as f64 + r) as i32,
                (y as f64 + r) as i32,
            ];
            self.oval(bounds, c, 0, Some(Clip::new(bounds, start, end, true)));
            if w > 8 {
                for angle in [start, end] {
                    let rad = angle * (PI / 180.);
                    let tip = (x + (r * cos(rad)) as i32, y + (r * sin(rad)) as i32);
                    self.segment(tip, p[1], c, 3);
                }
            }
        }
    }
    pub fn ellipse(&mut self, bounds: Rect, c: Color) {
        self.oval(bounds, c, 0, None);
    }
    pub fn ring(&mut self, bounds: Rect, c: Color, w: i32) {
        self.oval(bounds, c, w, None);
    }
    pub fn arc(&mut self, bounds: Rect, start: f64, end: f64, c: Color, w: i32) {
        self.oval(bounds, c, w, Some(Clip::new(bounds, start, end, false)));
    }
    fn oval(&mut self, [x, y, r, bottom]: Rect, c: Color, w: i32, clip: Option<Clip>) {
        let (a, b) = (r - x, bottom - y);
        let outer = quarter(a, b);
        let inner = if w == 0 {
            vec![]
        } else {
            quarter(a - 2 * (w - 1), b - 2 * (w - 1))
        };
        for (i, &(right, _)) in outer.iter().enumerate() {
            let left = inner.get(i).map_or(a % 2, |&(_, l)| l);
            let dy = i as i32 * 2 + b % 2;
            for yy in [-dy, dy] {
                let mut paint = |l: i32, r: i32| {
                    self.span(x + (l + a) / 2, y + (yy + b) / 2, x + (r + a) / 2, c)
                };
                for (l, r) in [(-right, -left), (if left == 0 { 2 } else { left }, right)] {
                    if l > r {
                        continue;
                    }
                    if let Some(clip) = &clip {
                        clip.paint(l, r, yy, &mut paint);
                    } else {
                        paint(l, r);
                    }
                }
                if dy == 0 {
                    break;
                }
            }
        }
    }
    // The two filled rounded rectangles in the artwork join at the sides.
    pub fn capsule(&mut self, [l, t, r, b]: Rect, c: Color) {
        let d = b - t;
        self.ellipse([l, t, l + d, b], c);
        self.ellipse([r - d, t, r, b], c);
        self.rect([l + d / 2 + 1, t, r - d / 2 - 1, b], c);
    }
    pub fn rounded_border(&mut self, [l, t, r, b]: Rect, radius: i32, c: Color, w: i32) {
        let d = radius * 2;
        for (x, y, a) in [
            (l, t, 180.),
            (r - d, t, 270.),
            (r - d, b - d, 0.),
            (l, b - d, 90.),
        ] {
            self.arc([x, y, x + d, y + d], a, a + 90., c, w);
        }
        for x in [l, r - w + 1] {
            self.rect([x, t + radius + 1, x + w - 1, b - radius - 1], c);
        }
        for y in [t, b - w + 1] {
            self.rect([l + radius + 1, y, r - radius - 1, y + w - 1], c);
        }
    }
}

// On Pillow's doubled grid each row has an outermost and innermost point.
// Prefer a vertical step, then diagonal, then horizontal on ties.
fn quarter(a: i32, b: i32) -> Vec<(i32, i32)> {
    if a < 0 || b < 0 {
        return vec![];
    }
    let (aa, bb) = ((a as i64).pow(2), (b as i64).pow(2));
    let delta =
        |(x, y): (i32, i32)| (aa * (y as i64).pow(2) + bb * (x as i64).pow(2) - aa * bb).abs();
    let (mut x, mut y) = (a, b % 2);
    let mut rows = vec![(x, x)];
    while x != a % 2 || y != b {
        let mut next = (x, y + 2);
        if x > 1 {
            for p in [(x - 2, y + 2), (x - 2, y)] {
                if delta(p) < delta(next) {
                    next = p;
                }
            }
        }
        if next.1 == y {
            rows.last_mut().unwrap().1 = next.0;
        } else {
            rows.push((next.0, next.0));
        }
        (x, y) = next;
    }
    rows
}

#[derive(Clone, Copy)]
struct Plane(f64, f64, f64);
impl Plane {
    fn cut(self, mut l: i32, mut r: i32, y: i32) -> (i32, i32) {
        let Plane(a, b, c) = self;
        let h = b * y as f64 + c;
        if a.abs() < 1e-9 {
            if h < -1e-9 {
                return (1, 0);
            }
        } else {
            let ix = round(-h / a) as i32;
            if a * l as f64 + h < 1e-9 {
                l = l.max(ix);
            }
            if a * r as f64 + h < 1e-9 {
                r = r.min(ix);
            }
        }
        (l, r)
    }
}

// The clips are a union of intersections of half planes. Clip before
// converting back to pixels, since an endpoint can fall between pixels.
struct Clip(Vec<Vec<Plane>>);
impl Clip {
    fn new([l, t, r, b]: Rect, start: f64, end: f64, pie: bool) -> Self {
        let (mut a, mut b) = ((r - l) as f64, (b - t) as f64);
        let transpose = a < b && !pie;
        let (start, end) = if transpose {
            std::mem::swap(&mut a, &mut b);
            (90. - end, 90. - start)
        } else {
            (start, end)
        };
        let al = (start as f32).rem_euclid(360.) as f64;
        let ar = (al as f32 + (end as f32 - al as f32).rem_euclid(360.)) as f64;
        let plane = |x, y, c| {
            if transpose {
                Plane(y, x, c)
            } else {
                Plane(x, y, c)
            }
        };
        let side = |angle: f64, s: f64| {
            let rad = angle * PI / 180.;
            if pie {
                plane(-s * b * sin(rad), s * a * cos(rad), 0.)
            } else {
                plane(
                    -s * a * sin(rad),
                    s * b * cos(rad),
                    s * (a * a - b * b) * sin(2. * rad) / 2.,
                )
            }
        };
        let (left, right) = (side(al, 1.), side(ar, -1.));
        let small = ar - al < 180.;
        let mut groups = if small {
            vec![vec![left, right]]
        } else {
            vec![vec![left], vec![right]]
        };
        if pie {
            if ar - al < 90. {
                groups[0].push(Plane((left.1 - right.1) / 2., (right.0 - left.0) / 2., 0.));
            }
        } else if al % 180. != 0. && ar % 180. != 0. {
            let half = |a: f64| plane(0., if (a as i32 / 180) % 2 == 0 { 1. } else { -1. }, 0.);
            if (al as i32 / 180 + ar as i32 / 180) % 2 == 1 {
                groups = vec![vec![left, half(al)], vec![right, half(ar)]];
            } else {
                let cap = plane(0., if ar < 180. || ar > 540. { 1. } else { -1. }, 0.);
                if small {
                    groups[0].push(cap);
                } else {
                    groups.push(vec![cap]);
                }
            }
        }
        Self(groups)
    }
    fn paint(&self, l: i32, r: i32, y: i32, paint: &mut impl FnMut(i32, i32)) {
        for planes in &self.0 {
            let (mut lo, mut hi) = (l, r);
            for p in planes {
                let (a, b) = p.cut(l, r, y);
                lo = lo.max(a);
                hi = hi.min(b);
            }
            if lo <= hi {
                paint(lo, hi);
            }
        }
    }
}
