#![cfg(all(feature = "picture", not(feature = "wasm")))]
use card_core::{Recipe, render_clean, render_with_picture};
use image::{
    ExtendedColorType, ImageEncoder,
    codecs::{jpeg::JpegEncoder, png::PngEncoder},
};
use sha2::{Digest, Sha256};

fn hash(data: &[u8]) -> String {
    Sha256::digest(data)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn grant(name: &str, data: &[u8]) -> Recipe {
    let raw = include_str!("../../../services/renderer_py/recipes/globe.json");
    Recipe::parse(
        &raw.replace("globe-v1", name)
            .replace("{}", &format!("{{\"photo\":\"{}\"}}", hash(data))),
    )
    .unwrap()
}

fn oriented(encoder: impl ImageEncoder) {
    let mut encoder = encoder;
    encoder
        .set_exif_metadata(
            b"II*\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0\x06\0\0\0\0\0\0\0".to_vec(),
        )
        .unwrap();
    encoder
        .write_image(
            &[
                240, 10, 20, 20, 200, 30, 30, 40, 220, 245, 50, 80, 180, 110, 25, 233, 55, 101,
            ],
            3,
            2,
            ExtendedColorType::Rgb8,
        )
        .unwrap();
}

#[test]
fn oriented_png_matches_pillow_center_crops() {
    let mut data = Vec::new();
    oriented(PngEncoder::new(&mut data));
    for (name, y, expected) in [
        (
            "globe-v1",
            1060,
            "a96eb5a76e29a18d68429eb2ab611a8696210e1a65202789d26367c0b4f8dfc8",
        ),
        (
            "foil-v1",
            800,
            "0e9e2c62fa3bd82821fc8d357c50a2cd3a97ba8a5305ac89cf3369cdbebadb1d",
        ),
        (
            "post-v1",
            1023,
            "9a71f7785567ea05be9dd64bdcf4bcdd77fe4d871f8ada1b666353215f4464c8",
        ),
    ] {
        let r = grant(name, &data);
        assert!(render_clean(&r).is_err());
        assert!(render_with_picture(&r, b"wrong").is_err());
        let p = render_with_picture(&r, &data).unwrap();
        let mut crop = Vec::new();
        for row in y - 80..y + 80 {
            crop.extend_from_slice(&p.rgb[3 * (row * 1500 + 670)..3 * (row * 1500 + 830)]);
        }
        assert_eq!(hash(&crop), expected, "{name}");
    }
}

#[test]
fn jpeg_and_input_limits() {
    let mut data = Vec::new();
    oriented(JpegEncoder::new(&mut data));
    assert!(render_with_picture(&grant("globe-v1", &data), &data).is_ok());
    assert!(render_with_picture(&Recipe::bundled("globe-v1").unwrap(), &data).is_err());
    assert!(render_with_picture(&grant("post-v1", b"other"), b"other").is_err());
    let mut png = Vec::new();
    oriented(PngEncoder::new(&mut png));
    png[16..20].copy_from_slice(&6000u32.to_be_bytes());
    png[20..24].copy_from_slice(&4001u32.to_be_bytes());
    let crc = crc32fast::hash(&png[12..29]);
    png[29..33].copy_from_slice(&crc.to_be_bytes());
    assert_eq!(
        render_with_picture(&grant("post-v1", &png), &png)
            .unwrap_err()
            .0,
        "photo too large"
    );
}
