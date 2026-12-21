//! Run the same test on a WASI runtime without access to the file system.
#[path = "../tests/vectors/check.rs"]
mod check;
fn main() {
    check::all();
}
