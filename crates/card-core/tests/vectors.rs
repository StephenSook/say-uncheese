#[path = "vectors/check.rs"]
mod check;

#[test]
fn all_recipes_and_hashes() {
    check::all();
}
