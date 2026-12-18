#[test]
fn launcher_and_renderer_are_separate_targets() {
    let launcher = include_str!("../src/main.rs");
    assert!(!launcher.contains("PR_SET_DUMPABLE"));
    assert!(launcher.contains("clearenv()"));
}

#[test]
fn worker_guide_describes_both_programs() {
    let guide = include_str!("../README.md");
    for term in ["card-worker", "0755", "card-sealed", "0711", "HTTP/1.0"] {
        assert!(guide.contains(term), "missing {term}");
    }
}

#[test]
fn paths_are_fixed_by_default() {
    for binary in [
        env!("CARGO_BIN_EXE_card-worker"),
        env!("CARGO_BIN_EXE_card-sealed"),
    ] {
        let output = std::process::Command::new(binary)
            .args([
                "--test-config",
                "/missing",
                "--test-exec",
                "/missing",
                "job",
                "tag-v1",
            ])
            .output()
            .unwrap();
        let expected = if !cfg!(target_os = "linux") {
            "SEAL_FAILED"
        } else if cfg!(feature = "insecure-http-for-tests")
            && binary == env!("CARGO_BIN_EXE_card-worker")
        {
            "CONFIG_UNSAFE"
        } else {
            "BAD_INPUT"
        };
        assert_eq!(output.stdout, format!("{expected}\n").as_bytes());
    }
}
