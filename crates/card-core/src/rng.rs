//! MT19937 with Python's little-endian integer seed and rejection sampling.
const N: usize = 624;
pub(crate) struct Random {
    state: [u32; N],
    index: usize,
}

impl Random {
    pub fn new(seed: i64) -> Self {
        let seed = seed.unsigned_abs();
        let words = [seed as u32, (seed >> 32) as u32];
        let len = if words[1] == 0 { 1 } else { 2 };
        let mut s = [0u32; N];
        s[0] = 19650218;
        let mix = |v: u32, m: u32| (v ^ (v >> 30)).wrapping_mul(m);
        for i in 1..N {
            s[i] = mix(s[i - 1], 1812433253).wrapping_add(i as u32);
        }
        let mut i = 1;
        for k in 0..N + N - 1 {
            s[i] = if k < N {
                let j = k % len;
                (s[i] ^ mix(s[i - 1], 1664525))
                    .wrapping_add(words[j])
                    .wrapping_add(j as u32)
            } else {
                (s[i] ^ mix(s[i - 1], 1566083941)).wrapping_sub(i as u32)
            };
            i += 1;
            if i == N {
                s[0] = s[N - 1];
                i = 1;
            }
        }
        s[0] = 1 << 31;
        Self { state: s, index: N }
    }

    fn word(&mut self) -> u32 {
        if self.index == N {
            let s = &mut self.state;
            for i in 0..N {
                let y = (s[i] & 0x80000000) | (s[(i + 1) % N] & 0x7fffffff);
                s[i] = s[(i + 397) % N] ^ (y >> 1) ^ if y & 1 != 0 { 0x9908b0df } else { 0 };
            }
            self.index = 0;
        }
        let mut y = self.state[self.index];
        self.index += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c5680;
        y ^= (y << 15) & 0xefc60000;
        y ^ (y >> 18)
    }

    pub fn randrange(&mut self, low: i32, high: i32) -> i32 {
        let n = (high - low) as u32;
        loop {
            let x = self.word() >> n.leading_zeros();
            if x < n {
                return low + x as i32;
            }
        }
    }
}

// This artwork currently uses only randrange.
#[allow(dead_code)]
impl Random {
    pub fn random(&mut self) -> f64 {
        let a = self.word() >> 5;
        let b = self.word() >> 6;
        (a as f64 * 67108864. + b as f64) / 9007199254740992.
    }
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }
    pub fn randint(&mut self, a: i32, b: i32) -> i32 {
        self.randrange(a, b + 1)
    }
    pub fn choice<'a, T>(&mut self, items: &'a [T]) -> &'a T {
        &items[self.randrange(0, items.len() as i32) as usize]
    }
}
