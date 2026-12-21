//! The host owns both buffers and frees each once with its original length.
use crate::{Recipe, render_clean};
use std::io::Cursor;
use std::{ptr, slice, str};

/// A delivered card larger than this is not one of ours.
const MAX_PNG: usize = 16 * 1024 * 1024;
const SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";

/// Some(true) when the file holds only IHDR, an optional PLTE, contiguous IDAT chunks and a
/// final IEND. Some(false) when it carries anything else: a text, colour, metadata or
/// animation chunk, or bytes after IEND. Any of those could hold a picture, or show one, while
/// the decoded pixels match. None when the chunk layout cannot be read.
fn only_pixels(bytes: &[u8]) -> Option<bool> {
    let mut rest = bytes.strip_prefix(SIGNATURE)?;
    let mut last: Option<[u8; 4]> = None;
    loop {
        if rest.len() < 12 {
            return None;
        }
        let length = u32::from_be_bytes(rest[..4].try_into().ok()?) as usize;
        if length > rest.len() - 12 {
            return None;
        }
        let kind: [u8; 4] = rest[4..8].try_into().ok()?;
        rest = &rest[12 + length..];
        match (&kind, last.as_ref()) {
            (b"IHDR", None) => {}
            (b"PLTE", Some(b"IHDR")) => {}
            (b"IDAT", Some(b"IHDR" | b"PLTE" | b"IDAT")) => {}
            (b"IEND", Some(b"IDAT")) => return Some(length == 0 && rest.is_empty()),
            _ => return Some(false),
        }
        last = Some(kind);
    }
}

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

/// 1: the PNG holds exactly the clean card's pixels and nothing else. 0: its size or pixels
/// differ, or it carries more than pixels. -1: no verdict, because the recipe is not a clean
/// card or the file is not a PNG this check can read.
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
    match only_pixels(delivered) {
        None => return -1,
        Some(false) => return 0,
        Some(true) => {}
    }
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

    /// Insert one chunk after IHDR (8-byte signature plus a 25-byte IHDR chunk).
    fn with_chunk(png: &[u8], kind: &[u8; 4], data: &[u8]) -> Vec<u8> {
        let mut chunk = (data.len() as u32).to_be_bytes().to_vec();
        chunk.extend_from_slice(kind);
        chunk.extend_from_slice(data);
        let crc = crc32fast::hash(&chunk[4..]);
        chunk.extend_from_slice(&crc.to_be_bytes());
        [&png[..33], &chunk[..], &png[33..]].concat()
    }

    #[test]
    fn a_file_that_carries_more_than_pixels_differs() {
        let (raw, pixels) = clean();
        let png = encode(&pixels).unwrap();
        assert_eq!(check(&raw, &png), 1);
        // An animated PNG can show other frames while its default image is the clean card.
        let actl = [0, 0, 0, 2, 0, 0, 0, 0];
        assert_eq!(check(&raw, &with_chunk(&png, b"acTL", &actl)), 0);
        // Text and bytes after IEND can carry a picture without changing a pixel.
        assert_eq!(
            check(&raw, &with_chunk(&png, b"tEXt", b"Comment\0photo")),
            0
        );
        assert_eq!(check(&raw, &[&png[..], b"photo"].concat()), 0);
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
