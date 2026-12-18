//! One HTTP/1.0 exchange on an existing stream. No redirects or connection reuse.
use ::http::{HeaderName, HeaderValue};
use std::{
    io::{self, BufRead, BufReader, ErrorKind, Read, Write},
    net::TcpStream,
    time::{Duration, Instant},
};

/// Keep one clock below TLS so the handshake and all short reads share it.
pub(crate) struct Deadline {
    stream: TcpStream,
    end: Instant,
}

impl Deadline {
    pub fn new(stream: TcpStream, timeout: Duration) -> Self {
        Self {
            stream,
            end: Instant::now() + timeout,
        }
    }

    fn remaining(&self) -> io::Result<Duration> {
        self.end
            .checked_duration_since(Instant::now())
            .filter(|d| !d.is_zero())
            .ok_or(ErrorKind::TimedOut.into())
    }
}

impl Read for Deadline {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.stream.set_read_timeout(Some(self.remaining()?))?;
        let n = self.stream.read(buf)?;
        self.remaining()?;
        Ok(n)
    }
}

impl Write for Deadline {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.stream.set_write_timeout(Some(self.remaining()?))?;
        let n = self.stream.write(buf)?;
        self.remaining()?;
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> {
        self.remaining()?;
        self.stream.flush()
    }
}

const INVALID: ErrorKind = ErrorKind::InvalidData;

pub(crate) fn head(input: &mut impl BufRead) -> io::Result<(u16, Option<u64>)> {
    let mut input = input.take(16 * 1024);
    let mut line = Vec::new();
    let mut length = None;
    let mut status = 0;
    // Status, up to 64 fields, then the empty line.
    for index in 0..=65 {
        line.clear();
        input.read_until(b'\n', &mut line)?;
        let bytes = line.strip_suffix(b"\r\n").ok_or(INVALID)?;
        if index == 0 {
            let text = std::str::from_utf8(bytes).map_err(|_| INVALID)?;
            let mut parts = text.splitn(3, ' ');
            let version = parts.next().ok_or(INVALID)?;
            let code = parts.next().ok_or(INVALID)?;
            if !matches!(version, "HTTP/1.0" | "HTTP/1.1")
                || code.len() != 3
                || !code.bytes().all(|b| b.is_ascii_digit())
                || text.bytes().any(|b| b.is_ascii_control())
            {
                return Err(INVALID.into());
            }
            status = code.parse().map_err(|_| INVALID)?;
        } else if bytes.is_empty() {
            return Ok((status, length));
        } else {
            let colon = bytes.iter().position(|&b| b == b':').ok_or(INVALID)?;
            let name = HeaderName::from_bytes(&bytes[..colon]).map_err(|_| INVALID)?;
            let value = HeaderValue::from_bytes(&bytes[colon + 1..]).map_err(|_| INVALID)?;
            match name.as_str() {
                "transfer-encoding" => return Err(INVALID.into()),
                "content-length" => {
                    let digits = value.to_str().map_err(|_| INVALID)?.trim_ascii();
                    if length.is_some() || !digits.bytes().all(|b| b.is_ascii_digit()) {
                        return Err(INVALID.into());
                    }
                    length = Some(digits.parse().map_err(|_| INVALID)?);
                }
                _ => {}
            }
        }
    }
    Err(INVALID.into())
}

pub(crate) struct Response<S> {
    pub code: u16,
    pub length: Option<u64>,
    pub body: BufReader<S>,
}

pub(crate) fn exchange<S: Read + Write>(
    mut stream: S,
    authority: &str,
    path: &str,
    headers: &[(&str, &str)],
    body: Option<&[u8]>,
) -> io::Result<Response<S>> {
    let method = if body.is_some() { "POST" } else { "GET" };
    let mut request =
        format!("{method} {path} HTTP/1.0\r\nHost: {authority}\r\nConnection: close\r\n");
    for (name, value) in headers {
        HeaderValue::from_str(value).map_err(|_| INVALID)?;
        request.push_str(&format!("{name}: {value}\r\n"));
    }
    if let Some(bytes) = body {
        request.push_str(&format!("Content-Length: {}\r\n", bytes.len()));
    }
    request.push_str("\r\n");
    stream.write_all(request.as_bytes())?;
    if let Some(bytes) = body {
        stream.write_all(bytes)?;
    }
    stream.flush()?;
    let mut body = BufReader::new(stream);
    let (code, length) = head(&mut body)?;
    Ok(Response { code, length, body })
}
