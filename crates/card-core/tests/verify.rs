use card_core::{Pixels, Recipe, png, render_clean, verify};

#[test]
fn reject_changed_pixel_and_bad_container() {
    let r = Recipe::bundled("tag-v1").unwrap();
    let mut p = render_clean(&r).unwrap();
    let bytes = png::encode(&p).unwrap();
    assert!(verify(&bytes, &r).accepted);
    assert!(!verify(&bytes, &Recipe::bundled("post-v1").unwrap()).accepted);
    p.rgb[0] ^= 1;
    assert_eq!(verify(&png::encode(&p).unwrap(), &r).reason, "pixels");
    let mut bad = bytes.clone();
    bad[30] ^= 1;
    assert_eq!(verify(&bad, &r).reason, "container:crc");
    assert_eq!(
        verify(&bytes[..bytes.len() - 1], &r).reason,
        "container:truncated"
    );
    assert!(!verify(&[bytes.as_slice(), b"!"].concat(), &r).accepted);
    assert!(
        png::encode(&Pixels {
            width: 1,
            height: 1,
            rgb: vec![]
        })
        .is_err()
    );
}

fn chunk(kind: &[u8; 4], data: &[u8]) -> Vec<u8> {
    let mut v = (data.len() as u32).to_be_bytes().to_vec();
    v.extend(kind);
    v.extend(data);
    v.extend(crc32fast::hash(&v[4..]).to_be_bytes());
    v
}

#[test]
fn require_one_complete_stream_and_only_rgb() {
    use flate2::{Compression, write::ZlibEncoder};
    use std::io::Write;
    let size = (750, 1050);
    let pixels = Pixels {
        width: 750,
        height: 1050,
        rgb: vec![0; 750 * 1050 * 3],
    };
    let bytes = png::encode(&pixels).unwrap();
    let build =
        |parts: &[Vec<u8>]| [&bytes[..33], &parts.concat(), &bytes[bytes.len() - 12..]].concat();
    let compress = |data: &[u8]| {
        let mut enc = ZlibEncoder::new(Vec::new(), Compression::fast());
        enc.write_all(data).unwrap();
        enc.finish().unwrap()
    };
    let mut lines = vec![0; 2251 * 1050];
    let z = compress(&lines);
    let split = build(&[chunk(b"IDAT", &z[..1]), chunk(b"IDAT", &z[1..])]);
    assert_eq!(png::decode(&split, size).unwrap(), pixels);
    let invalid = |data: &[u8]| assert!(png::decode(data, size).is_err());
    invalid(&build(&[
        chunk(b"tEXt", b"comment\0text"),
        chunk(b"IDAT", &z),
    ]));
    invalid(&build(&[chunk(b"IDAT", &z), chunk(b"IDAT", &z)]));
    invalid(&build(&[chunk(b"IDAT", &z[..z.len() - 1])]));
    invalid(&build(&[chunk(b"IDAT", &compress(&lines[1..]))]));
    lines[0] = 5;
    invalid(&build(&[chunk(b"IDAT", &compress(&lines))]));
    invalid(&build(&vec![chunk(b"IDAT", &[]); 4096]));
    let mut header = bytes[16..29].to_vec();
    for (index, value) in [(8, 16), (9, 6), (12, 1)] {
        header.copy_from_slice(&bytes[16..29]);
        header[index] = value;
        invalid(&[&bytes[..8], &chunk(b"IHDR", &header), &bytes[33..]].concat());
    }
    let mut oversized = bytes.clone();
    oversized.resize(png::MAX_FILE + 1, 0);
    invalid(&oversized);
    assert!(!verify::verify_json(&bytes, "{}").accepted);
}
