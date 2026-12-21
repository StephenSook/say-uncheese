//! The caller supplies the trusted clean recipe separately from the candidate.
//! A successful comparison never returns the candidate bytes.
use crate::{Error, Recipe, png, render_clean};

#[derive(Debug, PartialEq, Eq)]
pub struct Verdict {
    pub accepted: bool,
    pub reason: &'static str,
}

fn compare(candidate: &[u8], recipe: &Recipe) -> Result<(), Error> {
    if !recipe.is_clean() {
        return Err(Error("expected a clean recipe"));
    }
    let actual = png::decode(candidate, recipe.size())?;
    if actual != render_clean(recipe)? {
        return Err(Error("pixels"));
    }
    Ok(())
}

pub fn verify(candidate: &[u8], recipe: &Recipe) -> Verdict {
    match compare(candidate, recipe) {
        Ok(()) => Verdict {
            accepted: true,
            reason: "release",
        },
        Err(Error(reason)) => Verdict {
            accepted: false,
            reason,
        },
    }
}

pub fn verify_json(candidate: &[u8], raw: &str) -> Verdict {
    match Recipe::parse(raw) {
        Ok(r) => verify(candidate, &r),
        Err(Error(reason)) => Verdict {
            accepted: false,
            reason,
        },
    }
}
