use super::*;

#[test]
fn python_random_sequence() {
    let mut rng = rng::Random::new((1 << 40) + 21);
    assert_eq!(rng.random(), 0.24081724819529637);
    assert_eq!(rng.uniform(-3., 7.), -1.0695087367170104);
    assert_eq!(rng.randint(2, 6), 3);
    assert_eq!(rng.choice(b"xyz"), &b'x');
    assert_eq!(
        std::array::from_fn(|_| rng.randrange(50, 1450)),
        [378, 1431, 914, 867, 317]
    );
}

#[test]
fn pillow_shapes() {
    let mut image = Pixels::new(120, 100, 0);
    image.poly(
        &[(-12, 35), (44, 0), (83, 37), (52, 18), (32, 82)],
        0xabcdef,
    );
    image.arc([1, 5, 90, 85], 28., 152., 0xff0000, 7);
    image.line(&[(4, 80), (50, 30), (96, 81)], 255, 13);
    image.ellipse([64, 12, 113, 45], 0xffffff);
    assert_eq!(
        image.sha256(),
        "6b389938bff3caf78e682a36b6780f8447ddfc09008a4bcd9e060098d8b16ca4"
    );
    assert_eq!(
        image.fit(83, 115, false).sha256(),
        "57f411674cd59c981fb3981d66265b634a02c0b0b7a0420a25da01765131d4db"
    );
    assert_eq!(
        image.fit(18, 18, true).sha256(),
        "c945c6d2f20efd3e5facb0b96010b610ba360d0502c6498e8db111a59a9c5739"
    );
}

#[test]
fn validate_before_drawing() {
    let raw = include_str!("../../../services/renderer_py/recipes/tag.json");
    assert_eq!(
        Recipe::parse(raw).unwrap(),
        Recipe::bundled("tag-v1").unwrap()
    );
    for input in [
        raw.replace("\"offset\": 0", "\"offset\": 0, \"offset\": 1"),
        raw.replace("With love", " "),
        raw.replace("\"assets\": {}", "\"assets\": []"),
    ] {
        assert!(Recipe::parse(&input).is_err());
    }
    let raw = include_str!("../../../services/renderer_py/recipes/post.json");
    let grant = raw.replace("{}", &format!("{{\"photo\":\"{}\"}}", "a".repeat(64)));
    assert!(render_clean(&Recipe::parse(&grant).unwrap()).is_err());
}
