use super::{Error, Pixels, Recipe};
use crate::{
    draw::{Color, Point, Rect},
    rng::Random,
    text::greeting,
};
use libm::{cos, sin};
use std::f64::consts::PI;

const PAPER: Color = 0xfff4d9;
const GOLD: Color = 0xefbf6b;
const INK: Color = 0x102b42;
const RED: Color = 0xd54236;
const PINE: Color = 0x105355;
const ICE: Color = 0xa3ded5;

pub(crate) fn draw(r: &Recipe, photo: Option<&Pixels>) -> Result<Pixels, Error> {
    let (w, h) = r.size();
    let bg = match r.template.as_str() {
        "globe-v1" => INK,
        "foil-v1" => 0x59172b,
        "tag-v1" => PINE,
        _ => PAPER,
    };
    let mut d = Pixels::new(w, h, bg);
    let (y, c) = match r.template.as_str() {
        "globe-v1" => {
            globe(&mut d, r, photo);
            (1884, INK)
        }
        "foil-v1" => {
            foil(&mut d, r, photo);
            (1890, PAPER)
        }
        "post-v1" => {
            post(&mut d, r, photo);
            (1820, PINE)
        }
        "envelope-v1" => {
            envelope(&mut d, r);
            (245 + r.offset, PINE)
        }
        "tag-v1" => {
            tag(&mut d, r);
            (747, PAPER)
        }
        _ => return Err(Error("unknown template")),
    };
    greeting(&mut d, r, y, c)?;
    Ok(d)
}

fn dot(d: &mut Pixels, x: i32, y: i32, r: i32, c: Color) {
    d.ellipse([x - r, y - r, x + r, y + r], c);
}
fn star(d: &mut Pixels, x: i32, y: i32, r: i32, c: Color) {
    star_points(d, x, y, r, c, 4);
}
fn star_points(d: &mut Pixels, x: i32, y: i32, r: i32, c: Color, n: i32) {
    let points: Vec<_> = (0..2 * n)
        .map(|i| {
            let a = i as f64 * PI / n as f64;
            let len = r as f64 * if i % 2 == 0 { 1. } else { 0.26 };
            (
                (x as f64 + len * sin(a)) as i32,
                (y as f64 - len * cos(a)) as i32,
            )
        })
        .collect();
    d.poly(&points, c);
}
fn sky(d: &mut Pixels, [x, y, w, h]: Rect, seed: i64, c: Color, count: i32) {
    let mut rng = Random::new(seed);
    for _ in 0..count {
        dot(
            d,
            rng.randrange(x, x + w),
            rng.randrange(y, y + h),
            rng.randrange(2, 6),
            c,
        );
    }
    for _ in 0..count / 9 {
        star(
            d,
            rng.randrange(x, x + w),
            rng.randrange(y, y + h),
            rng.randrange(12, 32),
            c,
        );
    }
}

fn tree(d: &mut Pixels, x: i32, y: i32, h: i32, c: Color, snow: bool) {
    let (x, y, h) = (x as f64, y as f64, h as f64);
    d.rect(
        [
            (x - h * 0.026) as i32,
            (y - h * 0.28) as i32,
            (x + h * 0.026) as i32,
            y as i32,
        ],
        c,
    );
    for i in [2., 1., 0.] {
        let w = h * (0.14 + i * 0.058);
        let top = y - h + i * h * 0.208;
        let bottom = top + h * 0.448;
        let tip = (x as i32, top as i32);
        d.poly(
            &[
                ((x - w) as i32, bottom as i32),
                tip,
                ((x + w) as i32, bottom as i32),
            ],
            c,
        );
        if snow {
            d.poly(
                &[
                    tip,
                    ((x - w * 0.78) as i32, (bottom - h * 0.09) as i32),
                    (x as i32, (bottom - h * 0.20) as i32),
                    ((x + w * 0.7) as i32, (bottom - h * 0.12) as i32),
                ],
                PAPER,
            );
        }
    }
}

fn illustration(kind: &str) -> Pixels {
    let bg = match kind {
        "village" => 0x295774,
        "fir" => 0x072f35,
        _ => 0xf8b895,
    };
    let mut im = Pixels::new(1200, 1200, bg);
    let d = &mut im;
    sky(d, [0, 0, 1200, 1050], 41, PAPER, 180);
    if kind == "alpine" {
        dot(d, 798, 415, 143, RED);
        for (x, y, w, c) in [
            (840, 443, 440, 0x4c8390),
            (330, 336, 550, 0x286478),
            (625, 523, 395, INK),
        ] {
            d.poly(&[(x - w, 940), (x, y), (x + w, 940)], c);
            d.poly(&[(x, y), (x + w, 940), (x + 48, 940)], 0x76b7b3);
            let slope = |u: f64| {
                (
                    (x as f64 + w as f64 * u) as i32,
                    (y as f64 + u.abs() * (940 - y) as f64) as i32,
                )
            };
            d.poly(
                &[
                    (x, y),
                    slope(0.36),
                    (x + 32, y + 82),
                    (x, y + 150),
                    (x - 26, y + 94),
                    slope(-0.32),
                ],
                PAPER,
            );
        }
    } else {
        if kind == "village" {
            dot(d, 815, 318, 141, GOLD);
            dot(d, 755, 270, 130, bg);
        }
        d.ellipse([-500, 605, 1350, 1450], 0x498a94);
        d.ellipse([160, 548, 1740, 1450], 0x397481);
    }
    for x in (0..1250).step_by(44) {
        tree(d, x, 858, 155 + (x * 13) % 117, PINE, false);
    }
    d.ellipse([-520, 757, 1520, 1500], ICE);
    d.ellipse([135, 810, 2010, 1530], PAPER);
    match kind {
        "village" => village(d),
        "fir" => fir(d),
        _ => {
            for (x, h) in [(78, 460), (208, 310), (1060, 293), (1160, 397)] {
                tree(d, x, 902, h, INK, false);
            }
        }
    }
    d.ellipse([-553, 958, 1270, 1615], 0xe9f9eb);
    for (x, y, r) in [(366, 377, 28), (936, 479, 39), (513, 278, 20)] {
        star(d, x, y, r, PAPER);
    }
    im
}

fn village(d: &mut Pixels) {
    for (x, y, h) in [(255, 843, 490), (920, 830, 370), (115, 888, 312)] {
        tree(d, x, y, h, INK, true);
    }
    for i in 0..18 {
        let i = i as f64;
        let (x, y, r) = (
            679. - i * 9. + 25. * sin(i * 0.4),
            514. - 13. * i,
            8. + i * 0.55,
        );
        d.ellipse(
            [
                (x - r) as i32,
                (y - r) as i32,
                (x + r) as i32,
                (y + r) as i32,
            ],
            ICE,
        );
    }
    d.rect([650, 498, 707, 619], 0x9b2931);
    d.rect([643, 488, 714, 510], PAPER);
    d.rect([395, 642, 793, 859], RED);
    d.poly(&[(373, 651), (518, 488), (674, 651)], RED);
    d.poly(&[(516, 489), (711, 489), (836, 652), (664, 652)], ICE);
    d.line(&[(361, 657), (514, 480), (712, 480), (838, 651)], PAPER, 29);
    d.line(&[(514, 480), (666, 657)], PAPER, 23);
    d.rect([467, 704, 566, 860], 0x82283b);
    dot(d, 516, 615, 35, GOLD);
    dot(d, 544, 790, 6, GOLD);
    for x in [618, 712] {
        d.rect([x, 702, x + 55, 776], GOLD);
        d.line(&[(x + 28, 702), (x + 28, 776)], RED, 6);
        d.line(&[(x, 740), (x + 55, 740)], RED, 6);
    }
    tree(d, 925, 920, 260, PINE, true);
}

fn fir(d: &mut Pixels) {
    d.ellipse([234, 904, 966, 988], 0x669699);
    d.rect([561, 716, 639, 946], 0x794441);
    for i in 0..4 {
        let w = 334 - i * 60;
        let top = 495 - i * 86;
        let bottom = 881 - i * 122;
        d.poly(
            &[(600, top), (600 - w, bottom), (600 + w, bottom)],
            0x0b5953,
        );
        d.poly(&[(600, top), (600 - w, bottom), (600, bottom)], 0x148475);
        d.arc(
            [600 - w, top + 35, 600 + w, bottom - 29],
            28.,
            152.,
            GOLD,
            7,
        );
        for j in 0..7 - i {
            let a = (33. + 114. * j as f64 / (6 - i) as f64) * (PI / 180.);
            dot(
                d,
                (600. + w as f64 * cos(a)) as i32,
                ((top + bottom) as f64 / 2. + (bottom - top - 64) as f64 / 2. * sin(a)) as i32,
                16,
                [RED, PAPER, GOLD][((i + j) % 3) as usize],
            );
        }
    }
    star_points(d, 600, 224, 93, GOLD, 5);
}

enum Shape {
    Circle,
    Arch,
    Rect,
    Stamp,
}
fn window(
    d: &mut Pixels,
    r: &Recipe,
    photo: Option<&Pixels>,
    [x, y, right, bottom]: Rect,
    shape: Shape,
) {
    let (w, h) = (right - x, bottom - y);
    let print;
    let source = match photo {
        Some(p) => p,
        None => {
            print = illustration(&r.fallback);
            &print
        }
    };
    let filling = source.fit(w as u32, h as u32, matches!(shape, Shape::Stamp));
    let mut mask = Pixels::new(w as u32, h as u32, 0);
    match shape {
        Shape::Circle => mask.ellipse([0, 0, w - 1, h - 1], 1),
        Shape::Arch => {
            mask.ellipse([0, 0, w - 1, w - 1], 1);
            mask.rect([0, w / 2, w - 1, h - 1], 1);
        }
        Shape::Rect | Shape::Stamp => mask.rect([0, 0, w - 1, h - 1], 1),
    }
    for j in 0..h {
        let start = 3 * ((y + j) * d.width as i32 + x) as usize;
        for i in 0..w as usize {
            let src = 3 * (j as usize * w as usize + i);
            if mask.rgb[src + 2] != 0 {
                let dst = start + i * 3;
                d.rgb[dst..dst + 3].copy_from_slice(&filling.rgb[src..src + 3]);
            }
        }
    }
}

fn title(d: &mut Pixels, text: &str, y: i32, h: i32, c: Color, t: i32) {
    let w = (0.80 * h as f64) as i32;
    let gap = (h as f64 * 0.30) as i32;
    let left = 750 - (text.len() as i32 * (w + gap) - gap) / 2;
    let ext = t as f64 / (2 * h) as f64;
    for (i, letter) in text.chars().enumerate() {
        let x = left + i as i32 * (w + gap);
        let stroke = |d: &mut Pixels, points: &[(f64, f64)]| {
            let path: Vec<Point> = points
                .iter()
                .map(|&(a, b)| (x + (a * w as f64) as i32, y + (b * h as f64) as i32))
                .collect();
            d.line(&path, c, t);
        };
        let bounds = [x - t / 2, y - t / 2, x + w + t / 2, y + h + t / 2];
        match letter {
            'O' => d.ring(bounds, c, t),
            'J' => {
                stroke(d, &[(0.25, 0.), (1.12, 0.)]);
                stroke(d, &[(1., 0.), (1., 0.62)]);
                d.arc(
                    [
                        bounds[0],
                        y + (0.22 * h as f64) as i32 - t / 2,
                        bounds[2],
                        bounds[3],
                    ],
                    0.,
                    180.,
                    c,
                    t,
                );
            }
            'Y' => {
                stroke(d, &[(0., 0.), (0.5, 0.53), (1., 0.)]);
                stroke(d, &[(0.5, 0.49), (0.5, 1.08)]);
            }
            'N' => stroke(d, &[(0., 1.04), (0., -0.04), (1., 1.04), (1., -0.04)]),
            'E' | 'L' => {
                stroke(d, &[(0., -ext), (0., 1. + ext)]);
                stroke(d, &[(0., 1.), (1., 1.)]);
                if letter == 'E' {
                    stroke(d, &[(0., 0.), (1., 0.)]);
                    stroke(d, &[(0., 0.5), (0.83, 0.5)]);
                }
            }
            'P' => {
                stroke(d, &[(0., 1.06), (0., -ext)]);
                stroke(d, &[(0., 0.), (0.62, 0.)]);
                d.arc(
                    [
                        x + (w as f64 * 0.2) as i32 - t / 2,
                        bounds[1],
                        bounds[2],
                        y + (0.55 * h as f64) as i32 + t / 2,
                    ],
                    -90.,
                    90.,
                    c,
                    t,
                );
                stroke(d, &[(0., 0.55), (0.62, 0.55)]);
            }
            'A' => {
                stroke(d, &[(0., 1.04), (0.5, -0.02), (1., 1.04)]);
                stroke(d, &[(0.17, 0.71), (0.83, 0.71)]);
            }
            'C' => d.arc(bounds, 40., 320., c, t),
            _ => unreachable!(),
        }
    }
}

fn globe(d: &mut Pixels, r: &Recipe, photo: Option<&Pixels>) {
    sky(d, [50, 74, 1400, 1483], 7, ICE, 158);
    let y = 1060 + r.offset;
    for (radius, c) in [(598, ICE), (591, 0x205267), (557, PAPER)] {
        dot(d, 750, y, radius, c);
    }
    window(d, r, photo, [202, y - 548, 1298, y + 548], Shape::Circle);
    d.arc([175, y - 575, 1325, y + 575], 203., 252., PAPER, 13);
    for (x, dy, radius) in [
        (237, -300, 65),
        (1310, 130, 54),
        (176, 160, 28),
        (1210, -435, 39),
    ] {
        star(d, x, y + dy, radius, GOLD);
    }
    for (x, h) in [
        (44, 421),
        (148, 275),
        (282, 176),
        (1218, 176),
        (1352, 275),
        (1456, 421),
    ] {
        tree(d, x, y + 650, h, 0x26727b, true);
    }
    d.ellipse([-470, y + 581, 1970, y + 1230], ICE);
    d.rect([0, y + 685, 1500, 2100], ICE);
    d.ellipse([243, y + 628, 1257, y + 712], 0x60a8ac);
    d.poly(
        &[
            (411, y + 470),
            (1089, y + 470),
            (1178, y + 652),
            (322, y + 652),
        ],
        0xa53232,
    );
    d.capsule([384, y + 464, 1116, y + 505], GOLD);
    d.capsule([303, y + 624, 1197, y + 668], RED);
    for i in -4..=4 {
        star(
            d,
            750 + 74 * i,
            y + 565,
            if i % 2 == 0 { 31 } else { 14 },
            PAPER,
        );
    }
    title(d, "JOY", 129, 224, PAPER, 47);
    for x in [267, 1233] {
        star(d, x, 247, 61, GOLD);
    }
    for x in [685, 750, 815] {
        star(d, x, 2001, if x == 750 { 22 } else { 10 }, INK);
    }
}

fn foil(d: &mut Pixels, r: &Recipe, photo: Option<&Pixels>) {
    for (p, w) in [(52, 7), (77, 2)] {
        d.border([p, p, 1500 - p, 2100 - p], GOLD, w);
    }
    let y = 210 + r.offset;
    for radius in (494..=620).rev().step_by(18) {
        let c = if radius == 620 || radius == 494 {
            GOLD
        } else {
            0xb87a52
        };
        d.arc(
            [
                750 - radius,
                y + 490 - radius,
                750 + radius,
                y + 490 + radius,
            ],
            180.,
            360.,
            c,
            4,
        );
        for x in [750 - radius, 750 + radius] {
            d.line(&[(x, y + 490), (x, y + 1190)], c, 4);
        }
    }
    for side in [-1, 1] {
        for i in 0..6 {
            star(
                d,
                750 + side * (578 - 55 * i),
                169 + 14 * (5 - i) * (5 - i),
                38 - i * 4,
                GOLD,
            );
        }
    }
    window(d, r, photo, [260, y, 1240, y + 1180], Shape::Arch);
    for i in 0..3 {
        let row = y + 1182 + i * 14;
        d.line(&[(130, row), (1370, row)], GOLD, 4);
    }
    for x in [194, 1306] {
        for cy in (y + 560..y + 1160).step_by(98) {
            star(d, x, cy, 36, GOLD);
        }
    }
    title(d, "NOEL", 1550, 181, GOLD, 24);
    for x in [734, 800] {
        dot(d, x + 95, 1496, 12, GOLD);
    }
}

fn post(d: &mut Pixels, r: &Recipe, photo: Option<&Pixels>) {
    for side in [0, 1] {
        for i in 0..21 {
            let (x, y) = (70 + 68 * i, 43 + 2014 * side);
            d.line(
                &[(x - 17, y + 15), (x + 10, y - 15)],
                [RED, PINE][i as usize % 2],
                22,
            );
        }
        for i in 0..28 {
            let (x, y) = (43 + 1414 * side, 130 + 68 * i);
            d.line(
                &[(x - 15, y - 12), (x + 15, y + 15)],
                [PINE, RED][i as usize % 2],
                22,
            );
        }
    }
    title(d, "PEACE", 207, 204, RED, 37);
    let y = 568 + r.offset;
    d.rect([105, y - 14, 1395, y + 924], PINE);
    window(d, r, photo, [119, y, 1381, y + 910], Shape::Rect);
    let base = y + 1040;
    for i in 0..13 {
        dot(d, 1228 - i * 28, base - 188 - i * 10, 13 + i * 2, 0xcee8df);
    }
    d.rect([105, base - 109, 1395, base + 12], ICE);
    d.line(&[(105, base), (1395, base)], INK, 13);
    for x in [184, 455, 726] {
        d.rect([x, base - 119, x + 240, base - 31], RED);
        d.rect([x - 10, base - 133, x + 250, base - 114], INK);
        for j in 0..5 {
            d.rect(
                [x + 17 + j * 44, base - 99, x + 47 + j * 44, base - 60],
                GOLD,
            );
        }
        for wx in [x + 46, x + 194] {
            dot(d, wx, base - 22, 22, INK);
            dot(d, wx, base - 22, 9, PAPER);
        }
    }
    d.rect([997, base - 173, 1118, base - 38], PINE);
    d.rect([982, base - 189, 1133, base - 170], INK);
    d.rect([1015, base - 149, 1098, base - 96], GOLD);
    d.rect([1118, base - 113, 1282, base - 33], RED);
    d.poly(
        &[
            (1212, base - 97),
            (1192, base - 171),
            (1265, base - 171),
            (1245, base - 97),
        ],
        INK,
    );
    for x in [1046, 1140, 1234] {
        dot(d, x, base - 41, 41, INK);
        dot(d, x, base - 41, 28, RED);
    }
    d.line(&[(1046, base - 41), (1234, base - 41)], PAPER, 9);
    for i in -2..=2 {
        star(d, 750 + i * 74, 1951, if i % 2 == 0 { 26 } else { 12 }, RED);
    }
}

fn envelope(d: &mut Pixels, r: &Recipe) {
    for i in 0..21 {
        let x = 60 + 69 * i;
        for y in [37, 1012] {
            d.line(
                &[(x - 14, y + 14), (x + 14, y - 14)],
                [PINE, RED][i as usize % 2],
                20,
            );
        }
    }
    d.border([1190, 95, 1400, 305], RED, 5);
    window(d, r, None, [1205, 110, 1385, 290], Shape::Stamp);
    for y in [175, 195, 215] {
        d.arc([1060, y, 1270, y + 72], 180., 360., INK, 4);
    }
    for y in [480, 625, 770] {
        d.line(&[(315, y), (1185, y)], 0xbe9470, 3);
    }
    for (x, h) in [(80, 230), (188, 320), (1312, 320), (1420, 230)] {
        tree(d, x, 938, h, PINE, true);
    }
    star(d, 750, 904, 46, RED);
}

fn tag(d: &mut Pixels, r: &Recipe) {
    d.rounded_border([26, 26, 723, 1023], 48, GOLD, 5);
    dot(d, 375, 96, 36, GOLD);
    dot(d, 375, 96, 23, PAPER);
    let y = 411 + r.offset;
    dot(d, 375, y, 235, GOLD);
    window(d, r, None, [147, y - 228, 603, y + 228], Shape::Circle);
    for x in [98, 652] {
        star(d, x, y, 35, GOLD);
    }
    d.line(&[(119, 909), (631, 909)], PAPER, 3);
}
