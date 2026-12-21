//! A clean card is entirely determined by a validated recipe.
mod art;
#[cfg(all(
    feature = "browser",
    any(test, all(target_arch = "wasm32", target_os = "unknown"))
))]
mod browser;
mod draw;
pub mod png;
pub mod verify;
pub use verify::{Verdict, verify};
pub mod recipe;
mod resize;
mod rng;
#[cfg(test)]
mod tests;
mod text;

pub use recipe::Recipe;
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Error(pub &'static str);

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for Error {}

#[derive(Debug, PartialEq, Eq)]
pub struct Pixels {
    pub width: u32,
    pub height: u32,
    /// Packed RGB8, from the top left, one row at a time.
    pub rgb: Vec<u8>,
}

fn digest(data: &[u8]) -> String {
    Sha256::digest(data)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

impl Pixels {
    pub fn sha256(&self) -> String {
        digest(&self.rgb)
    }
}

/// The wasm interface must have no picture entry point.
#[cfg_attr(
    feature = "wasm",
    doc = r#"
```compile_fail,E0432
use card_core::render_with_picture;
```
"#
)]
pub fn render_clean(recipe: &Recipe) -> Result<Pixels, Error> {
    if recipe.photo.is_some() {
        return Err(Error("expected a clean recipe"));
    }
    art::draw(recipe, None)
}

/// Require one matching, content-addressed JPEG or PNG for a picture grant.
#[cfg(all(
    feature = "picture",
    not(feature = "wasm"),
    not(target_arch = "wasm32")
))]
pub fn render_with_picture(recipe: &Recipe, picture_bytes: &[u8]) -> Result<Pixels, Error> {
    use image::{DynamicImage, ImageDecoder, ImageFormat, ImageReader};
    use std::io::Cursor;
    let hash = recipe.photo.as_ref().ok_or(Error("unexpected picture"))?;
    if digest(picture_bytes) != *hash {
        return Err(Error("wrong asset bytes"));
    }
    let invalid = |_| Error("invalid picture");
    let format = image::guess_format(picture_bytes).map_err(invalid)?;
    if !matches!(format, ImageFormat::Png | ImageFormat::Jpeg) {
        return Err(Error("unsupported picture"));
    }
    let reader = ImageReader::with_format(Cursor::new(picture_bytes), format);
    let mut decoder = reader.into_decoder().map_err(invalid)?;
    let (w, h) = decoder.dimensions();
    if w as u64 * h as u64 > 24_000_000 {
        return Err(Error("photo too large"));
    }
    let orientation = decoder.orientation().map_err(invalid)?;
    let mut source = DynamicImage::from_decoder(decoder).map_err(invalid)?;
    source.apply_orientation(orientation);
    let rgb = source.into_rgb8();
    let photo = Pixels {
        width: rgb.width(),
        height: rgb.height(),
        rgb: rgb.into_raw(),
    };
    art::draw(recipe, Some(&photo))
}
