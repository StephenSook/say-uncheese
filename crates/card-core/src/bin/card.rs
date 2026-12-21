use card_core::{Recipe, png, render_clean, verify};
use std::{
    env,
    fs::{self, File},
    io::{Read, Write},
    process::ExitCode,
};

type Failure = (u8, &'static str);
const INPUT: Failure = (
    2,
    "usage: card render --recipe FILE --out PNG | card verify --recipe FILE --candidate PNG",
);
const IO: Failure = (2, "cannot read or write file");

fn run() -> Result<String, Failure> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [cmd, k1, v1, k2, v2] = args.as_slice() else {
        return Err(INPUT);
    };
    let (path, key, file) = if k1 == "--recipe" {
        (v1, k2, v2)
    } else if k2 == "--recipe" {
        (v2, k1, v1)
    } else {
        return Err(INPUT);
    };
    let render = cmd == "render" && key == "--out";
    if !(render || cmd == "verify" && key == "--candidate") {
        return Err(INPUT);
    }
    let raw = fs::read_to_string(path).map_err(|_| IO)?;
    let recipe = Recipe::parse(&raw).map_err(|e| (1, e.0))?;
    if render {
        let pixels = render_clean(&recipe).map_err(|e| (1, e.0))?;
        let bytes = png::encode(&pixels).map_err(|e| (1, e.0))?;
        let mut out = File::create_new(file).map_err(|_| IO)?;
        out.write_all(&bytes).map_err(|_| IO)?;
        Ok(pixels.sha256())
    } else {
        let mut candidate = Vec::new();
        File::open(file)
            .map_err(|_| IO)?
            .take((png::MAX_FILE + 1) as u64)
            .read_to_end(&mut candidate)
            .map_err(|_| IO)?;
        let result = verify(&candidate, &recipe);
        if result.accepted {
            Ok(result.reason.into())
        } else {
            Err((1, result.reason))
        }
    }
}

fn main() -> ExitCode {
    let (code, line) = match run() {
        Ok(msg) => (0, msg),
        Err((code, reason)) => (code, reason.into()),
    };
    println!("{line}");
    ExitCode::from(code)
}
