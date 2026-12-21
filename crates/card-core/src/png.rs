//! Accept only a single complete RGB8 PNG with a bounded zlib stream.
use crate::{Error, Pixels};
use flate2::{Decompress, FlushDecompress, Status};
use std::io::Cursor;

pub const MAX_FILE: usize = 16 * 1024 * 1024;
const MAGIC: &[u8] = b"\x89PNG\r\n\x1a\n";

pub fn encode(p: &Pixels) -> Result<Vec<u8>, Error> {
    if p.width == 0
        || p.height == 0
        || (p.width as usize)
            .checked_mul(p.height as usize)
            .and_then(|n| n.checked_mul(3))
            != Some(p.rgb.len())
    {
        return Err(Error("invalid pixels"));
    }
    let mut bytes = Vec::new();
    let mut encoder = png::Encoder::new(&mut bytes, p.width, p.height);
    encoder.set_color(png::ColorType::Rgb);
    encoder.set_depth(png::BitDepth::Eight);
    let mut writer = encoder.write_header().map_err(|_| Error("PNG header"))?;
    writer
        .write_image_data(&p.rgb)
        .map_err(|_| Error("PNG data"))?;
    writer.finish().map_err(|_| Error("PNG end"))?;
    Ok(bytes)
}

fn u32be(bytes: &[u8]) -> u32 {
    u32::from_be_bytes(bytes[..4].try_into().unwrap())
}

fn inspect(bytes: &[u8], width: u32, height: u32) -> Result<Vec<u8>, Error> {
    if bytes.len() > MAX_FILE || !bytes.starts_with(MAGIC) {
        return Err(Error("container:signature-or-size"));
    }
    let mut rest = &bytes[8..];
    let mut compressed = Vec::new();
    for i in 0..4096 {
        if rest.len() < 12 {
            return Err(Error("container:truncated"));
        }
        let n = u32be(rest) as usize;
        if n > rest.len() - 12 {
            return Err(Error("container:length"));
        }
        let kind = &rest[4..8];
        let data = &rest[8..8 + n];
        if crc32fast::hash(&rest[4..8 + n]) != u32be(&rest[8 + n..]) {
            return Err(Error("container:crc"));
        }
        rest = &rest[12 + n..];
        if i == 0 {
            if kind != b"IHDR"
                || n != 13
                || u32be(data) != width
                || u32be(&data[4..]) != height
                || data[8..] != [8, 2, 0, 0, 0]
            {
                return Err(Error("container:header"));
            }
        } else if kind == b"IDAT" {
            compressed.extend_from_slice(data);
        } else if kind == b"IEND" {
            if n != 0 || compressed.is_empty() {
                return Err(Error("container:IEND"));
            }
            if !rest.is_empty() {
                return Err(Error("container:trailing"));
            }
            return Ok(compressed);
        } else {
            return Err(Error("container:unexpected-chunk"));
        }
    }
    Err(Error("container:chunk-limit"))
}

pub fn decode(bytes: &[u8], (width, height): (u32, u32)) -> Result<Pixels, Error> {
    if !matches!((width, height), (1500, 2100) | (750, 1050) | (1500, 1050)) {
        return Err(Error("container:header"));
    }
    let stream = inspect(bytes, width, height)?;
    // PNG readers may stop at the last row, before checking the stream end.
    let stride = 3 * width as usize + 1;
    let size = stride * height as usize;
    let mut raw = vec![0; size + 1];
    let mut z = Decompress::new(true);
    let status = z
        .decompress(&stream, &mut raw, FlushDecompress::Finish)
        .map_err(|_| Error("container:deflate"))?;
    if z.total_out() as usize != size {
        return Err(Error("container:extra-or-missing-data"));
    }
    if status != Status::StreamEnd {
        return Err(Error("container:deflate-incomplete"));
    }
    if z.total_in() as usize != stream.len() {
        return Err(Error("container:deflate-trailing"));
    }
    if raw[..size].iter().step_by(stride).any(|&f| f > 4) {
        return Err(Error("container:filter"));
    }
    drop(raw);
    let mut reader = png::Decoder::new(Cursor::new(bytes))
        .read_info()
        .map_err(|_| Error("decode"))?;
    let mut rgb = vec![0; size - height as usize];
    reader.next_frame(&mut rgb).map_err(|_| Error("decode"))?;
    Ok(Pixels { width, height, rgb })
}
