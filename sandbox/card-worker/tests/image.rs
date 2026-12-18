#[test]
fn image_builds_and_checks_both_static_binaries() {
    let image = include_str!("../../Dockerfile");
    assert!(image.contains("cargo build --release --locked --bins"));
    assert!(image.contains("for binary in card-worker card-sealed"));
    assert!(image.contains("readelf -l /$binary"));
    assert!(image.contains("INTERP"));
    for (name, mode) in [("card-worker", "0755"), ("card-sealed", "0711")] {
        assert!(image.contains(&format!(
            "COPY --from=worker --chown=0:0 --chmod={mode} /{name} /usr/local/libexec/say-uncheese/{name}"
        )));
    }
}
