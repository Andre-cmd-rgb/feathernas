// seal(key, text): closes a secret so that only the NAS can open it. This page comes without https, and there browsers
// offer no encryption of their own, so it is all here: X25519 (RFC 7748), HChaCha20 and ChaCha20-Poly1305 (RFC 8439, with
// a nonce of zeros). `key` is the answer to "vpn key" and works for one secret. The other half is in feather-tool, "unseal".
// It helps against somebody who only listens, not against somebody who changes this page on its way.
const seal = (key, text) => {
  const P = 2n ** 255n - 19n, zero = [0, 0, 0, 0];
  const big = b => b.reduceRight((n, x) => n << 8n | BigInt(x), 0n);
  const bytes = (n, len) => Uint8Array.from({ length: len }, () => { const b = Number(n & 255n); n >>= 8n; return b; });
  const mod = a => (a % P + P) % P;
  const curve = (secret, u) => {
    const k = Uint8Array.from(secret), x1 = mod(big(u) & (1n << 255n) - 1n);
    k[0] &= 248;
    k[31] = k[31] & 127 | 64;
    let x2 = 1n, z2 = 0n, x3 = x1, z3 = 1n;
    for (let t = 254n, n = big(k); t >= 0n; t--) {
      const swap = n >> t & 1n;
      if (swap) [x2, z2, x3, z3] = [x3, z3, x2, z2];
      const a = x2 + z2, b = x2 - z2, aa = mod(a * a), bb = mod(b * b), e = aa - bb, da = mod((x3 - z3) * a), cb = mod((x3 + z3) * b);
      [x3, z3, x2, z2] = [mod((da + cb) ** 2n), mod(x1 * mod((da - cb) ** 2n)), mod(aa * bb), mod(e * (aa + 121665n * e))];
      if (swap) [x2, z2, x3, z3] = [x3, z3, x2, z2];
    }
    let r = 1n;
    for (let e = P - 2n, a = z2; e; e >>= 1n, a = mod(a * a)) if (e & 1n) r = mod(r * a);
    return bytes(mod(x2 * r), 32);
  };
  // 20 rounds over constant, key and four more words. Returns the words before and after
  const chacha = (k, more) => {
    const w = Uint32Array.from([0x61707865, 0x3320646e, 0x79622d32, 0x6b206574, ...k, ...more]), s = w.slice();
    const quarter = (a, b, c, d) => [[a, b, d, 16], [c, d, b, 12], [a, b, d, 8], [c, d, b, 7]].forEach(([i, j, k, r]) => {
      s[i] += s[j];
      const x = s[k] ^ s[i];
      s[k] = x << r | x >>> 32 - r;
    });
    for (let i = 0; i < 80; i++) {
      const c = i & 3, d = i >> 2 & 1;
      quarter(c, 4 + (c + d & 3), 8 + (c + 2 * d & 3), 12 + (c + 3 * d & 3));
    }
    return [w, s];
  };
  const words = b => new Uint32Array(Uint8Array.from(b).buffer);
  const derive = k => { const s = chacha(k, zero)[1]; return [...s.slice(0, 4), ...s.slice(12)]; };
  const own = crypto.getRandomValues(new Uint8Array(32)), nas = Uint8Array.from(key.match(/../g), h => parseInt(h, 16));
  const base = Uint8Array.from({ length: 32 }, (_, i) => i ? 0 : 9), open = curve(own, base);
  const k = derive(derive(words(curve(own, nas))));
  const stream = n => { const [w, s] = chacha(k, [n, 0, 0, 0]); return new Uint8Array(s.map((x, i) => x + w[i]).buffer); };
  const box = new TextEncoder().encode(text);
  for (let at = 0; at < box.length; at += 64) stream(1 + at / 64).forEach((x, i) => { if (at + i < box.length) box[at + i] ^= x; });
  const one = stream(0), r = big(one.slice(0, 16)) & 0x0ffffffc0ffffffc0ffffffc0fffffffn;
  const all = [...open, ...nas, ...box, ...new Uint8Array(-box.length & 15), ...bytes(64n | BigInt(box.length) << 64n, 16)];
  let sum = 0n;
  for (let at = 0; at < all.length; at += 16) sum = (sum + big(all.slice(at, at + 16)) + (1n << 128n)) * r % (2n ** 130n - 5n);
  const whole = [...open, ...bytes(sum + big(one.slice(16, 32)), 16), ...box];
  // base64 for addresses: nothing in it needs an escape in a form
  return 's:' + btoa(whole.map(x => String.fromCharCode(x)).join('')).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
};
