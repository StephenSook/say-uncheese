use card_core::{Recipe, render_clean};
use serde::Deserialize;
use serde_json::value::RawValue;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Vector<'a> {
    name: String,
    #[serde(borrow)]
    recipe: &'a RawValue,
    valid: bool,
    sha256: Option<String>,
    raw: Option<String>,
}

pub fn all() {
    let cases: Vec<Vector> = serde_json::from_str(include_str!("cases.json")).unwrap();
    let mut bundles = 0;
    let mut refused = 0;
    for case in cases {
        let input = case.raw.as_deref().unwrap_or(case.recipe.get());
        let parsed = Recipe::parse(input);
        assert_eq!(parsed.is_ok(), case.valid, "{}", case.name);
        let Ok(r) = parsed else {
            refused += 1;
            assert!(case.sha256.is_none());
            println!("{} invalid", case.name);
            continue;
        };
        if let Some(key) = case.name.strip_prefix("bundle-") {
            assert_eq!(r, Recipe::bundled(key).unwrap());
            bundles += 1;
        }
        if r.is_clean() {
            let hash = render_clean(&r).unwrap().sha256();
            println!("{} {hash}", case.name);
            assert_eq!(case.sha256.as_deref(), Some(hash.as_str()), "{}", case.name);
        } else {
            assert!(render_clean(&r).is_err() && case.sha256.is_none());
            println!("{} picture", case.name);
        }
    }
    assert_eq!(bundles, 5);
    assert!(refused > 0);
}
