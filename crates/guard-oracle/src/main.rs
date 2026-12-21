use serde_json::{Value, json};
use std::io::{self, BufRead, Write};

fn main() -> io::Result<()> {
    let mut out = io::stdout().lock();
    for line in io::stdin().lock().lines() {
        let answer = match serde_json::from_str::<Value>(&line?) {
            Ok(case) => guard_oracle::check(&case),
            Err(_) => json!({"id":null,"result":"cannot_check","detail":"invalid JSON"}),
        };
        writeln!(out, "{answer}")?;
    }
    Ok(())
}
