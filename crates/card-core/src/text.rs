//! Pillow's BASIC layout uses whole-pixel advances and an "mm" anchor.
//! Use Aileron's em size for the scale. ab_glyph measures height instead.
use crate::{
    Error, Pixels, Recipe,
    draw::{Color, rgb},
};
use ab_glyph::{Font, FontRef, OutlinedGlyph, point};
use libm::{ceilf, floorf, roundf};

struct Line {
    length: i32,
    glyphs: Vec<OutlinedGlyph>,
}
fn layout(font: &FontRef, text: &str, size: i32) -> Line {
    let scale = size as f32 / font.units_per_em().unwrap();
    let height = font.height_unscaled() * scale;
    let mut length = 0;
    let mut glyphs = Vec::new();
    for ch in text.chars() {
        let id = font.glyph_id(ch);
        // Approximate vertical hinting by fitting the outline's top and
        // bottom to the nearest grid lines. Keep horizontal metrics intact.
        if let Some(outline) = font.outline(id) {
            let top = -outline.bounds.min.y * scale;
            let bottom = -outline.bounds.max.y * scale;
            let span = roundf(bottom) - roundf(top);
            let ratio = if span > 0. { span / (bottom - top) } else { 1. };
            let position = point(length as f32, roundf(top) - ratio * top);
            let glyph = id.with_scale_and_position(
                ab_glyph::PxScale {
                    x: height,
                    y: height * ratio,
                },
                position,
            );
            glyphs.push(OutlinedGlyph::new(
                glyph,
                outline,
                ab_glyph::PxScaleFactor {
                    horizontal: scale,
                    vertical: scale * ratio,
                },
            ));
        }
        length += roundf(font.h_advance_unscaled(id) * scale) as i32;
    }
    Line { length, glyphs }
}
impl Line {
    fn fits(&self, half: i32) -> bool {
        let middle = (self.length + 1) / 2;
        middle <= half
            && self.glyphs.iter().all(|g| {
                let b = g.px_bounds();
                b.min.x as i32 >= middle - half && b.max.x as i32 <= middle + half
            })
    }
}

pub(crate) fn greeting(d: &mut Pixels, r: &Recipe, y: i32, c: Color) -> Result<(), Error> {
    let font = FontRef::try_from_slice(include_bytes!("../fonts/Aileron-Regular.ttf"))
        .map_err(|_| Error("invalid bundled font"))?;
    let mut size = r.text_size;
    let mut line = layout(&font, &r.greeting, size);
    if r.template == "tag-v1" {
        while size > 1 && !line.fits(688 / 2) {
            size -= 1;
            line = layout(&font, &r.greeting, size);
        }
    } else if line.length > 1210 {
        size = size * 1200 / line.length;
        line = layout(&font, &r.greeting, size);
    }
    let scale = size as f32 / font.units_per_em().unwrap();
    let ascent = ceilf(font.ascent_unscaled() * scale) as i32;
    let descent = floorf(font.descent_unscaled() * scale) as i32;
    let baseline = y + (ascent + descent + 1) / 2;
    let start = d.width as i32 / 2 - (line.length + 1) / 2;
    let ink = rgb(c);
    for glyph in line.glyphs {
        let b = glyph.px_bounds();
        glyph.draw(|x, y, alpha| {
            let x = start + b.min.x as i32 + x as i32;
            let y = baseline + b.min.y as i32 + y as i32;
            if x < 0 || y < 0 || x >= d.width as i32 || y >= d.height as i32 {
                return;
            }
            let offset = 3 * (y as usize * d.width as usize + x as usize);
            let a = roundf(alpha.clamp(0., 1.) * 255.) as u32;
            for (v, color) in d.rgb[offset..offset + 3].iter_mut().zip(ink) {
                *v = ((a * color as u32 + (255 - a) * *v as u32 + 127) / 255) as u8;
            }
        });
    }
    Ok(())
}
