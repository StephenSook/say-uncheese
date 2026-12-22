//! The host owns every buffer and frees each once with its original length.
use crate::{Recipe, png::encode, render_clean};
use std::{ptr, slice, str};

/// The clean card file for a recipe: card-core's own PNG encoding of the clean drawing. The
/// server releases exactly these bytes, so a check can compare whole files.
fn clean_png(raw: &str) -> Option<Vec<u8>> {
    let recipe = Recipe::parse(raw).ok()?;
    if !recipe.is_clean() {
        return None;
    }
    encode(&render_clean(&recipe).ok()?).ok()
}

const SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";

/// 1: the delivered file is byte for byte the clean card file, so it can hold nothing else.
/// 0: any other PNG bytes, even a copy re-saved with the same pixels. -1: no verdict, because
/// the recipe is not a clean card or the file is not a PNG at all (an error page, say).
pub fn check(raw: &str, delivered: &[u8]) -> i32 {
    match clean_png(raw) {
        Some(png) if delivered.starts_with(SIGNATURE) => i32::from(png == delivered),
        _ => -1,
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
/// Pass a live allocation from card_alloc, card_render or card_png and its exact length.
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

/// Return a little-endian u32 length, then the clean card file. Zero means the recipe is not a
/// clean card. The server draws every replacement with this, through the same module.
///
/// # Safety
/// The input must remain readable for len bytes until this call returns.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn card_png(data: *const u8, len: usize) -> *mut u8 {
    let input = unsafe { slice::from_raw_parts(data, len) };
    let Some(png) = str::from_utf8(input).ok().and_then(clean_png) else {
        return ptr::null_mut();
    };
    let Ok(size) = u32::try_from(png.len()) else {
        return ptr::null_mut();
    };
    let mut out = size.to_le_bytes().to_vec();
    out.extend_from_slice(&png);
    Box::into_raw(out.into_boxed_slice()).cast()
}

#[cfg(test)]
mod tests {
    use super::{card_check, card_free, card_png, check, clean_png};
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

    fn rgba(p: &Pixels) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, p.width, p.height);
        encoder.set_color(png::ColorType::Rgba);
        encoder.set_depth(png::BitDepth::Eight);
        let data: Vec<u8> = p
            .rgb
            .chunks_exact(3)
            .flat_map(|px| [px[0], px[1], px[2], 255])
            .collect();
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&data).unwrap();
        writer.finish().unwrap();
        bytes
    }

    #[test]
    fn only_the_clean_card_file_itself_passes() {
        let (raw, pixels) = clean();
        let png = encode(&pixels).unwrap();
        assert_eq!(check(&raw, &png), 1);
        // The same pixels in another file still differ: a file has room besides its pixels.
        assert_eq!(check(&raw, &rgba(&pixels)), 0);
        assert_eq!(check(&raw, &[&png[..], b"photo"].concat()), 0);
        assert_eq!(check(&raw, &png[..png.len() - 1]), 0);
        assert_eq!(check(&raw, &png[..8]), 0);
        // One flipped byte anywhere, at the same length.
        let mut flipped = png.clone();
        flipped[png.len() / 2] ^= 1;
        assert_eq!(check(&raw, &flipped), 0);
    }

    #[test]
    fn one_changed_pixel_differs() {
        let (raw, mut pixels) = clean();
        let last = pixels.rgb.len() - 1;
        pixels.rgb[last] ^= 1;
        assert_eq!(check(&raw, &encode(&pixels).unwrap()), 0);
    }

    #[test]
    fn no_verdict_without_a_clean_recipe() {
        let (raw, pixels) = clean();
        let png = encode(&pixels).unwrap();
        assert_eq!(check("{}", &png), -1);
        assert_eq!(check(&raw, b""), -1);
        assert_eq!(check(&raw, b"<html>busy</html>"), -1);
        assert_eq!(check(&recipe("globe-v1-snowman"), &png), -1);
        let bad = [0xff, 0xfe];
        assert_eq!(
            unsafe { card_check(bad.as_ptr(), 2, png.as_ptr(), png.len()) },
            -1
        );
        assert_eq!(check(&raw, &png), 1);
    }

    #[test]
    fn card_png_returns_the_file_check_accepts() {
        let raw = recipe("bundle-foil-v1");
        let out = unsafe { card_png(raw.as_ptr(), raw.len()) };
        assert!(!out.is_null());
        let size = u32::from_le_bytes(unsafe { *out.cast::<[u8; 4]>() }) as usize;
        let png = unsafe { std::slice::from_raw_parts(out.add(4), size) }.to_vec();
        unsafe { card_free(out, 4 + size) };
        assert_eq!(Some(png.clone()), clean_png(&raw));
        assert_eq!(check(&raw, &png), 1);
        let picture = recipe("globe-v1-snowman");
        assert!(unsafe { card_png(picture.as_ptr(), picture.len()) }.is_null());
    }
}
