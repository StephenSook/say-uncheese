//! The host owns both buffers and frees each once with its original length.
use crate::{Recipe, render_clean};
use std::io::Cursor;
use std::{ptr, slice, str};

/// A delivered card larger than this is not one of ours.
const MAX_PNG: usize = 16 * 1024 * 1024;

enum Delivered {
    Pixels(u32, u32, Vec<u8>),
    /// A card we draw is opaque. Any transparent pixel already differs.
    Translucent,
}

/// Read any 8-bit PNG into packed RGB. The decoder here is ours, so no browser privacy noise
/// (canvas readback farbling) can change a pixel.
fn read_png(bytes: &[u8]) -> Option<Delivered> {
    if bytes.len() > MAX_PNG {
        return None;
    }
    let limits = png::Limits {
        bytes: 64 * 1024 * 1024,
    };
    let mut decoder = png::Decoder::new_with_limits(Cursor::new(bytes), limits);
    decoder.set_transformations(png::Transformations::EXPAND);
    let mut reader = decoder.read_info().ok()?;
    let mut buffer = vec![0; reader.output_buffer_size()?];
    let frame = reader.next_frame(&mut buffer).ok()?;
    if frame.bit_depth != png::BitDepth::Eight {
        return None;
    }
    let channels = frame.color_type.samples();
    let data = buffer.get(..frame.buffer_size())?;
    if data.len() != frame.width as usize * frame.height as usize * channels {
        return None;
    }
    let mut rgb = Vec::with_capacity(data.len() / channels * 3);
    for pixel in data.chunks_exact(channels) {
        match *pixel {
            [g] => rgb.extend_from_slice(&[g, g, g]),
            [g, 255] => rgb.extend_from_slice(&[g, g, g]),
            [r, g, b] => rgb.extend_from_slice(&[r, g, b]),
            [r, g, b, 255] => rgb.extend_from_slice(&[r, g, b]),
            [_, _] | [_, _, _, _] => return Some(Delivered::Translucent),
            _ => return None,
        }
    }
    Some(Delivered::Pixels(frame.width, frame.height, rgb))
}

/// 1: the PNG holds exactly the clean card's pixels. 0: it decodes, but its size or pixels
/// differ. -1: no verdict, because the recipe is not a clean card or the file is not a PNG
/// this check can read.
pub fn check(raw: &str, delivered: &[u8]) -> i32 {
    let Ok(recipe) = Recipe::parse(raw) else {
        return -1;
    };
    if !recipe.is_clean() {
        return -1;
    }
    let Ok(expected) = render_clean(&recipe) else {
        return -1;
    };
    match read_png(delivered) {
        None => -1,
        Some(Delivered::Translucent) => 0,
        Some(Delivered::Pixels(width, height, rgb)) => {
            i32::from(width == expected.width && height == expected.height && rgb == expected.rgb)
        }
    }
}

/// # Safety
/// Both inputs must remain readable for their lengths until this call returns.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn card_check(
    recipe: *const u8,
    recipe_len: usize,
    delivered: *const u8,
    delivered_len: usize,
) -> i32 {
    let raw = unsafe { slice::from_raw_parts(recipe, recipe_len) };
    let delivered = unsafe { slice::from_raw_parts(delivered, delivered_len) };
    str::from_utf8(raw).map_or(-1, |raw| check(raw, delivered))
}

#[unsafe(no_mangle)]
pub extern "C" fn card_alloc(len: usize) -> *mut u8 {
    Box::into_raw(vec![0u8; len].into_boxed_slice()).cast()
}

/// # Safety
/// Pass a live allocation from card_alloc or card_render and its exact length.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn card_free(data: *mut u8, len: usize) {
    unsafe { drop(Box::from_raw(ptr::slice_from_raw_parts_mut(data, len))) }
}

/// Return little-endian u32 width, u32 height, then packed RGBA8. Zero means failure.
///
/// # Safety
/// The input must remain readable for len bytes until this call returns.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn card_render(data: *const u8, len: usize) -> *mut u8 {
    let input = unsafe { slice::from_raw_parts(data, len) };
    let Some(pixels) = str::from_utf8(input)
        .ok()
        .and_then(|raw| Recipe::parse(raw).ok())
        .and_then(|recipe| render_clean(&recipe).ok())
    else {
        return ptr::null_mut();
    };
    let mut out = Vec::with_capacity(8 + pixels.rgb.len() / 3 * 4);
    out.extend_from_slice(&pixels.width.to_le_bytes());
    out.extend_from_slice(&pixels.height.to_le_bytes());
    for rgb in pixels.rgb.chunks_exact(3) {
        out.extend_from_slice(rgb);
        out.push(255);
    }
    Box::into_raw(out.into_boxed_slice()).cast()
}

#[cfg(test)]
mod tests {
    use super::{card_check, check};
    use crate::{Pixels, Recipe, png::encode, render_clean};

    fn recipe(name: &str) -> String {
        let cases: serde_json::Value =
            serde_json::from_str(include_str!("../tests/vectors/cases.json")).unwrap();
        let case = cases
            .as_array()
            .unwrap()
            .iter()
            .find(|case| case["name"] == name)
            .unwrap();
        case["recipe"].to_string()
    }

    fn clean() -> (String, Pixels) {
        let raw = recipe("bundle-globe-v1");
        let pixels = render_clean(&Recipe::parse(&raw).unwrap()).unwrap();
        (raw, pixels)
    }

    fn rgba(p: &Pixels, alpha: impl Fn(usize) -> u8) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, p.width, p.height);
        encoder.set_color(png::ColorType::Rgba);
        encoder.set_depth(png::BitDepth::Eight);
        let mut data = Vec::new();
        for (i, px) in p.rgb.chunks_exact(3).enumerate() {
            data.extend_from_slice(px);
            data.push(alpha(i));
        }
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&data).unwrap();
        writer.finish().unwrap();
        bytes
    }

    #[test]
    fn the_clean_card_passes_in_any_8_bit_encoding() {
        let (raw, pixels) = clean();
        assert_eq!(check(&raw, &encode(&pixels).unwrap()), 1);
        assert_eq!(check(&raw, &rgba(&pixels, |_| 255)), 1);
    }

    #[test]
    fn one_changed_pixel_or_a_transparent_pixel_differs() {
        let (raw, mut pixels) = clean();
        let last = pixels.rgb.len() - 1;
        assert_eq!(
            check(&raw, &rgba(&pixels, |i| if i == 0 { 254 } else { 255 })),
            0
        );
        pixels.rgb[last] ^= 1;
        assert_eq!(check(&raw, &encode(&pixels).unwrap()), 0);
    }

    #[test]
    fn a_card_of_another_size_differs() {
        let (raw, _) = clean();
        let small = Pixels {
            width: 1,
            height: 1,
            rgb: vec![0, 0, 0],
        };
        assert_eq!(check(&raw, &encode(&small).unwrap()), 0);
    }

    #[test]
    fn no_verdict_without_a_readable_png_or_a_clean_recipe() {
        let (raw, pixels) = clean();
        let png = encode(&pixels).unwrap();
        assert_eq!(check(&raw, b"broken"), -1);
        assert_eq!(check(&raw, &png[..png.len() - 20]), -1);
        assert_eq!(check("{}", &png), -1);
        assert_eq!(check(&recipe("globe-v1-snowman"), &png), -1);
        let bad = [0xff, 0xfe];
        assert_eq!(
            unsafe { card_check(bad.as_ptr(), 2, png.as_ptr(), png.len()) },
            -1
        );
    }
}
