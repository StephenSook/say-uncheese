//! The host owns both buffers and frees each once with its original length.
use crate::{Recipe, render_clean};
use flate2::{Decompress, FlushDecompress, Status};
use std::io::Cursor;
use std::{ptr, slice, str};

/// A delivered card larger than this is not one of ours.
const MAX_PNG: usize = 16 * 1024 * 1024;
const SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";

fn u32be(bytes: &[u8]) -> u32 {
    u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]])
}

enum Layout {
    /// IHDR, contiguous IDAT, an empty final IEND, and a stream of exactly the promised rows.
    Pixels,
    /// Another size, or room for something besides the card: any other chunk (text, palette,
    /// colour, metadata, animation), bytes after IEND, bytes after the end of the compressed
    /// stream, or rows beyond the height. Any of those could hold or show a picture while the
    /// decoded pixels match.
    Differs,
}

/// Some(true) when the stream inflates to exactly the rows IHDR promises, ends where the last
/// IDAT ends, and uses only defined row filters. None when it is not a zlib stream.
fn exact_rows(stream: &[u8], width: u32, height: u32, channels: usize) -> Option<bool> {
    let stride = 1 + width as usize * channels;
    let size = stride * height as usize;
    let mut raw = vec![0; size + 1];
    let mut z = Decompress::new(true);
    let status = z
        .decompress(stream, &mut raw, FlushDecompress::Finish)
        .ok()?;
    Some(
        status == Status::StreamEnd
            && z.total_out() as usize == size
            && z.total_in() as usize == stream.len()
            && raw[..size]
                .iter()
                .step_by(stride)
                .all(|&filter| filter <= 4),
    )
}

/// Walk the file before decoding it. Only 8-bit RGB or RGBA without interlacing is read.
fn layout(bytes: &[u8], (width, height): (u32, u32)) -> Option<Layout> {
    let mut rest = bytes.strip_prefix(SIGNATURE)?;
    let mut channels = 0;
    let mut stream = Vec::new();
    loop {
        if rest.len() < 12 {
            return None;
        }
        let length = u32be(rest) as usize;
        if length > rest.len() - 12 {
            return None;
        }
        let kind = &rest[4..8];
        let data = &rest[8..8 + length];
        rest = &rest[12 + length..];
        if channels == 0 {
            if kind != b"IHDR" || length != 13 {
                return None;
            }
            if u32be(data) != width || u32be(&data[4..]) != height {
                return Some(Layout::Differs);
            }
            channels = match data[8..] {
                [8, 2, 0, 0, 0] => 3,
                [8, 6, 0, 0, 0] => 4,
                _ => return None,
            };
        } else if kind == b"IDAT" {
            stream.extend_from_slice(data);
        } else if kind == b"IEND" && !stream.is_empty() {
            let exact =
                length == 0 && rest.is_empty() && exact_rows(&stream, width, height, channels)?;
            return Some(if exact {
                Layout::Pixels
            } else {
                Layout::Differs
            });
        } else {
            return Some(Layout::Differs);
        }
    }
}

/// Decode a file whose layout already passed. The decoder here is ours, so no browser privacy
/// noise (canvas readback farbling) can change a pixel. None if a card pixel is transparent,
/// since a card we draw is opaque.
fn read_rgb(bytes: &[u8]) -> Option<Option<Vec<u8>>> {
    let limits = png::Limits {
        bytes: 64 * 1024 * 1024,
    };
    let decoder = png::Decoder::new_with_limits(Cursor::new(bytes), limits);
    let mut reader = decoder.read_info().ok()?;
    let mut buffer = vec![0; reader.output_buffer_size()?];
    let frame = reader.next_frame(&mut buffer).ok()?;
    let channels = frame.color_type.samples();
    let data = buffer.get(..frame.buffer_size())?;
    let mut rgb = Vec::with_capacity(data.len() / channels * 3);
    for pixel in data.chunks_exact(channels) {
        match *pixel {
            [r, g, b] | [r, g, b, 255] => rgb.extend_from_slice(&[r, g, b]),
            [_, _, _, _] => return Some(None),
            _ => return None,
        }
    }
    Some(Some(rgb))
}

/// 1: the PNG holds exactly the clean card's pixels and nothing else. 0: its size or pixels
/// differ, or it has room for more than the card. -1: no verdict, because the recipe is not a
/// clean card or the file is not a PNG this check can read.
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
    if delivered.len() > MAX_PNG {
        return -1;
    }
    match layout(delivered, (expected.width, expected.height)) {
        None => -1,
        Some(Layout::Differs) => 0,
        Some(Layout::Pixels) => match read_rgb(delivered) {
            None => -1,
            Some(None) => 0,
            Some(Some(rgb)) => i32::from(rgb == expected.rgb),
        },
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
    fn the_clean_card_passes_as_rgb_or_opaque_rgba() {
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

    /// Rebuild the file as IHDR, one IDAT holding the edited stream, and IEND.
    fn with_stream(png: &[u8], edit: impl Fn(Vec<u8>) -> Vec<u8>) -> Vec<u8> {
        let (mut rest, mut stream) = (&png[33..], Vec::new());
        while !rest.is_empty() {
            let n = u32::from_be_bytes(rest[..4].try_into().unwrap()) as usize;
            if &rest[4..8] == b"IDAT" {
                stream.extend_from_slice(&rest[8..8 + n]);
            }
            rest = &rest[12 + n..];
        }
        let iend = [0, 0, 0, 0, b'I', b'E', b'N', b'D', 0xae, 0x42, 0x60, 0x82];
        let mut out = with_chunk(&png[..33], b"IDAT", &edit(stream));
        out.extend_from_slice(&iend);
        out
    }

    #[test]
    fn data_hidden_in_the_pixel_stream_or_a_palette_differs() {
        use flate2::{Compression, read::ZlibDecoder, write::ZlibEncoder};
        use std::io::{Read, Write};
        let (raw, pixels) = clean();
        let png = encode(&pixels).unwrap();
        assert_eq!(check(&raw, &with_stream(&png, |s| s)), 1);
        // Bytes after the end of the compressed stream, inside the last IDAT.
        assert_eq!(
            check(
                &raw,
                &with_stream(&png, |s| [s, b"photo".to_vec()].concat())
            ),
            0
        );
        // One more row than IHDR promises.
        let extra_row = |s: Vec<u8>| {
            let mut rows = Vec::new();
            ZlibDecoder::new(&s[..]).read_to_end(&mut rows).unwrap();
            rows.extend(vec![0; 1 + 3 * pixels.width as usize]);
            let mut z = ZlibEncoder::new(Vec::new(), Compression::default());
            z.write_all(&rows).unwrap();
            z.finish().unwrap()
        };
        assert_eq!(check(&raw, &with_stream(&png, extra_row)), 0);
        // A palette is only a suggestion on an RGB image, so it can carry 768 free bytes.
        assert_eq!(check(&raw, &with_chunk(&png, b"PLTE", &[7; 768])), 0);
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
