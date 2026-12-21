//! A clean card is entirely determined by a validated recipe.
mod art;
mod draw;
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
