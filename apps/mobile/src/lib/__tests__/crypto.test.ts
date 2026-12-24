import { describe, expect, it } from 'vitest';
import {
  aesGcmDecrypt,
  aesGcmEncrypt,
  b64urlDecode,
  b64urlEncode,
  decryptFrame,
  decryptJson,
  decryptWithNoble,
  decryptWithWebCrypto,
  encodeFramePlaintext,
  encodePairingPayload,
  encryptFrame,
  encryptJson,
  encryptWithNoble,
  encryptWithWebCrypto,
  extractPairingCode,
  hasWebCrypto,
  jsonAad,
  makePairingProof,
  parseFramePlaintext,
  parsePairingInput,
  parsePairingPayload,
  sha256B64Url,
  type PairingPayload,
} from '../crypto';
import type { FrameHeader } from '../types';

const hex = (bytes: Uint8Array): string =>
  Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');

const bytes = (from: number, toExclusive: number): Uint8Array => {
  const out = new Uint8Array(toExclusive - from);
  for (let i = from; i < toExclusive; i += 1) out[i - from] = i;
  return out;
};

/* Reference values produced independently by Python `cryptography` (AESGCM) and hashlib. */
const KEY = bytes(0, 32);
const NONCE = bytes(0, 12);
const DEVICE = 'dev_12345678';
const PY_JSON_C = 'PCCiOf_Hqn7hLfipncsAT7n0V6sh-4_E6NU1MMzrIs-CeGmTAYuO7GgbHAurhf_T';
const PY_FRAME_C =
  'RwLWjr7Htjm3Y_H50IQdT6_09FGBWWVNFEWR9j9TMYUxIJ7Mn_EiqESUT8Gq8AoC3HVC5XjskfYd5ggjLdvZzJZMtVjp4BJNPjffHJzgfMoC8esaVFljRs_Isu4B0oO95c11xNIou3P8cFuQcgFTCt8aTomQplf_KJF19_nEGWffJmjkjubyYTjNaslYsyuqQtbZBAUpozfxoDCIIzss2ryFNFshsoIPKd8sQGA';
const PY_PROOF = 'pqV3LOcKjMyLOogTF8gmHuYyUR243u9RE8QqxNaC0fE';
const PY_PAIR_CODE =
  'eyJ2IjoxLCJkIjoiZGV2XzEyMzQ1Njc4IiwicCI6InBhaXJfMTIzNDU2NzgiLCJzIjoiQUFFQ0F3UUZCZ2NJQ1FvTERBME9EdyIsImsiOiJBQUVDQXdRRkJnY0lDUW9MREEwT0R4QVJFaE1VRlJZWEdCa2FHeHdkSGg4IiwibiI6IkRFU0tUT1AtVEVTVCJ9';

const NIST_KEY = new Uint8Array(32);
const NIST_NONCE = new Uint8Array(12);
const NIST_PLAINTEXT = new Uint8Array(16);
const NIST_EXPECTED = 'cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919';

const HEADER: FrameHeader = {
  t: 'frame',
  seq: 1,
  ts: 1700000000000,
  w: 2,
  h: 2,
  q: 58,
  fps: 14,
  cursor: { x: 0.25, y: 0.5, visible: true },
  screen: { width: 1920, height: 1080 },
};
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);

describe('base64url', () => {
  it('encodes without padding and matches the RFC 4648 alphabet', () => {
    expect(b64urlEncode(bytes(0, 16))).toBe('AAECAwQFBgcICQoLDA0ODw');
    expect(b64urlEncode(new Uint8Array([0xfb, 0xff, 0xfe]))).toBe('-__-');
    expect(b64urlEncode(new Uint8Array(0))).toBe('');
    expect(b64urlEncode(new TextEncoder().encode('Привет'))).not.toMatch(/[+/=]/);
  });

  it('round-trips every byte value and large buffers', () => {
    const all = new Uint8Array(256);
    for (let i = 0; i < 256; i += 1) all[i] = i;
    expect(Array.from(b64urlDecode(b64urlEncode(all)))).toEqual(Array.from(all));

    const large = new Uint8Array(100_000);
    for (let i = 0; i < large.length; i += 1) large[i] = (i * 31 + 7) & 0xff;
    const encoded = b64urlEncode(large);
    expect(encoded).not.toMatch(/[+/=]/);
    expect(Array.from(b64urlDecode(encoded))).toEqual(Array.from(large));
  });

  it('rejects invalid characters', () => {
    expect(() => b64urlDecode('ab$d')).toThrow();
    expect(() => b64urlDecode('a')).toThrow();
  });
});

describe('AES-256-GCM (NIST vector: key=0^32, nonce=0^12, pt=0^16, aad="")', () => {
  it('noble path produces ciphertext||tag', () => {
    const sealed = encryptWithNoble(NIST_KEY, NIST_NONCE, NIST_PLAINTEXT, new Uint8Array(0));
    expect(hex(sealed)).toBe(NIST_EXPECTED);
    expect(sealed.length).toBe(32);
    const opened = decryptWithNoble(NIST_KEY, NIST_NONCE, sealed, new Uint8Array(0));
    expect(hex(opened)).toBe(hex(NIST_PLAINTEXT));
  });

  it('WebCrypto path (when available) produces identical bytes', async () => {
    if (!hasWebCrypto()) {
      expect(true).toBe(true);
      return;
    }
    const sealed = await encryptWithWebCrypto(NIST_KEY, NIST_NONCE, NIST_PLAINTEXT, new Uint8Array(0));
    expect(hex(sealed)).toBe(NIST_EXPECTED);
    const opened = await decryptWithWebCrypto(NIST_KEY, NIST_NONCE, sealed, new Uint8Array(0));
    expect(hex(opened)).toBe(hex(NIST_PLAINTEXT));
  });

  it('both implementations are byte-for-byte interoperable', async () => {
    if (!hasWebCrypto()) return;
    const plaintext = new TextEncoder().encode('EXITY interop — проверка');
    const aad = new TextEncoder().encode('exity-remote-ai/json/v1/dev_12345678');
    const nobleSealed = encryptWithNoble(KEY, NONCE, plaintext, aad);
    const webSealed = await encryptWithWebCrypto(KEY, NONCE, plaintext, aad);
    expect(hex(nobleSealed)).toBe(hex(webSealed));
    expect(new TextDecoder().decode(await decryptWithWebCrypto(KEY, NONCE, nobleSealed, aad))).toBe(
      'EXITY interop — проверка',
    );
    expect(new TextDecoder().decode(decryptWithNoble(KEY, NONCE, webSealed, aad))).toBe('EXITY interop — проверка');
  });

  it('generic helpers round-trip and reject tampering', async () => {
    const plaintext = new TextEncoder().encode('secret payload');
    const aad = jsonAad(DEVICE);
    const sealed = await aesGcmEncrypt(KEY, NONCE, plaintext, aad);
    const opened = await aesGcmDecrypt(KEY, NONCE, sealed, aad);
    expect(new TextDecoder().decode(opened)).toBe('secret payload');

    const tampered = sealed.slice();
    tampered[0] ^= 0x01;
    await expect(aesGcmDecrypt(KEY, NONCE, tampered, aad)).rejects.toThrow();
    await expect(aesGcmDecrypt(KEY, NONCE, sealed, jsonAad('other_device'))).rejects.toThrow();
    await expect(aesGcmDecrypt(bytes(1, 33), NONCE, sealed, aad)).rejects.toThrow();
    await expect(aesGcmEncrypt(bytes(0, 16), NONCE, plaintext, aad)).rejects.toThrow();
  });

  it('noble rejects a wrong AAD / wrong key / truncated tag', () => {
    const plaintext = new TextEncoder().encode('hello');
    const aad = new TextEncoder().encode('aad-one');
    const sealed = encryptWithNoble(KEY, NONCE, plaintext, aad);
    expect(() => decryptWithNoble(KEY, NONCE, sealed, new TextEncoder().encode('aad-two'))).toThrow(
      'AES-GCM authentication failed',
    );
    expect(() => decryptWithNoble(bytes(1, 33), NONCE, sealed, aad)).toThrow();
    expect(() => decryptWithNoble(KEY, NONCE, sealed.subarray(0, 15), aad)).toThrow();
  });
});

describe('JSON envelopes', () => {
  it('matches the Python reference: AAD exity-remote-ai/json/v1/<deviceId>, UTF-8 JSON', async () => {
    const envelope = await encryptJson(KEY, DEVICE, { t: 'hello', x: 'Привет' }, NONCE);
    expect(envelope).toEqual({ n: 'AAECAwQFBgcICQoL', c: PY_JSON_C });
    const decoded = await decryptJson<{ t: string; x: string }>(KEY, DEVICE, { n: 'AAECAwQFBgcICQoL', c: PY_JSON_C });
    expect(decoded).toEqual({ t: 'hello', x: 'Привет' });
  });

  it('round-trips nested objects with random nonces', async () => {
    const obj = {
      t: 'chat_message',
      requestId: 'ai_1',
      message: { id: 'm_1', role: 'assistant', content: 'Готово ✅\n```js\nconsole.log(1)\n```', ts: 1735000000000 },
    };
    const envelope = await encryptJson(KEY, DEVICE, obj);
    expect(b64urlDecode(envelope.n).length).toBe(12);
    const decoded = await decryptJson(KEY, DEVICE, envelope);
    expect(decoded).toEqual(obj);
    const envelope2 = await encryptJson(KEY, DEVICE, obj);
    expect(envelope2.n).not.toBe(envelope.n);
  });

  it('fails when deviceId (AAD) or ciphertext does not match', async () => {
    const envelope = await encryptJson(KEY, DEVICE, { t: 'ping', ts: 1 });
    await expect(decryptJson(KEY, 'other_device', envelope)).rejects.toThrow();
    const tampered = envelope.c.slice(0, -2) + (envelope.c.endsWith('AA') ? 'BB' : 'AA');
    await expect(decryptJson(KEY, DEVICE, { n: envelope.n, c: tampered })).rejects.toThrow();
    await expect(decryptJson(KEY, DEVICE, { n: envelope.n.slice(0, 8), c: envelope.c })).rejects.toThrow();
    await expect(decryptJson(KEY, DEVICE, null as unknown as { n: string; c: string })).rejects.toThrow();
  });
});

describe('binary frames', () => {
  it('matches the Python reference frame (nonce || ciphertext || tag)', async () => {
    const pythonFrame = new Uint8Array(12 + b64urlDecode(PY_FRAME_C).length);
    pythonFrame.set(NONCE, 0);
    pythonFrame.set(b64urlDecode(PY_FRAME_C), 12);

    const decoded = await decryptFrame(KEY, DEVICE, pythonFrame.buffer as ArrayBuffer);
    expect(decoded.header).toEqual(HEADER);
    expect(Array.from(decoded.data)).toEqual(Array.from(JPEG));

    const sealed = await encryptFrame(KEY, DEVICE, HEADER, JPEG, NONCE);
    expect(b64urlEncode(sealed.subarray(12))).toBe(PY_FRAME_C);
    expect(Array.from(sealed)).toEqual(Array.from(pythonFrame));
  });

  it('round-trips through both backends and rejects tampering / wrong device', async () => {
    const data = new Uint8Array(4096);
    for (let i = 0; i < data.length; i += 1) data[i] = (i * 13) & 0xff;
    const header: FrameHeader = { ...HEADER, seq: 42, w: 960, h: 540, cursor: { x: 0.9, y: 0.1, visible: false } };

    const sealed = await encryptFrame(KEY, DEVICE, header, data);
    const opened = await decryptFrame(KEY, DEVICE, sealed);
    expect(opened.header).toEqual(header);
    expect(opened.data.length).toBe(data.length);
    expect(opened.data[1234]).toBe(data[1234]);

    const tampered = sealed.slice();
    tampered[sealed.length - 5] ^= 0x80;
    await expect(decryptFrame(KEY, DEVICE, tampered)).rejects.toThrow();
    await expect(decryptFrame(KEY, 'other_device', sealed)).rejects.toThrow();
    await expect(decryptFrame(KEY, DEVICE, sealed.subarray(0, 20))).rejects.toThrow();
  });

  it('parses the length-prefixed plaintext and validates the header', () => {
    const plaintext = encodeFramePlaintext(HEADER, JPEG);
    expect(plaintext[3]).toBe(new TextEncoder().encode(JSON.stringify(HEADER)).length & 0xff);
    const parsed = parseFramePlaintext(plaintext);
    expect(parsed.header).toEqual(HEADER);
    expect(Array.from(parsed.data)).toEqual(Array.from(JPEG));

    expect(() => parseFramePlaintext(new Uint8Array([0, 0, 0]))).toThrow();
    expect(() => parseFramePlaintext(new Uint8Array([0, 0, 0, 0, 0]))).toThrow();
    expect(() => parseFramePlaintext(new Uint8Array([0, 0, 1, 0, 0x7b]))).toThrow();
    const badJson = new Uint8Array([0, 0, 0, 3, 0x7b, 0x7b, 0x7b]);
    expect(() => parseFramePlaintext(badJson)).toThrow();
    const noDims = encodeFramePlaintext({ ...HEADER, w: 0, h: 0 }, JPEG);
    expect(() => parseFramePlaintext(noDims)).toThrow();
  });

  it('normalizes missing cursor/screen fields defensively', () => {
    const raw = { t: 'frame', seq: 3, ts: 5, w: 640, h: 360, q: 58, fps: 14 };
    const headerBytes = new TextEncoder().encode(JSON.stringify(raw));
    const plain = new Uint8Array(4 + headerBytes.length + 2);
    plain[2] = (headerBytes.length >> 8) & 0xff;
    plain[3] = headerBytes.length & 0xff;
    plain.set(headerBytes, 4);
    plain[4 + headerBytes.length] = 0xff;
    plain[5 + headerBytes.length] = 0xd8;
    const parsed = parseFramePlaintext(plain);
    expect(parsed.header.cursor).toEqual({ x: 0, y: 0, visible: true });
    expect(parsed.header.screen).toEqual({ width: 640, height: 360 });
    expect(parsed.data.length).toBe(2);
  });
});

describe('pairing (protocol §4)', () => {
  it('computes the proof exactly like the Python agent', async () => {
    const proof = await makePairingProof('AAECAwQFBgcICQoLDA0ODw');
    expect(proof).toBe(PY_PROOF);
    expect(proof).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(await makePairingProof('AAECAwQFBgcICQoLDA0ODw')).toBe(proof);
  });

  it('SHA-256 helper matches known vectors and works without WebCrypto', () => {
    expect(sha256B64Url('')).toBe('47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU');
    expect(sha256B64Url('abc')).toBe('ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0');
  });

  it('parses the Python reference pairing payload', () => {
    const payload = parsePairingPayload(PY_PAIR_CODE);
    expect(payload).toEqual({
      v: 1,
      d: 'dev_12345678',
      p: 'pair_12345678',
      s: 'AAECAwQFBgcICQoLDA0ODw',
      k: 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8',
      n: 'DESKTOP-TEST',
    } satisfies PairingPayload);
    expect(encodePairingPayload(payload)).toBe(PY_PAIR_CODE);
  });

  it('rejects malformed pairing payloads', async () => {
    const good = parsePairingPayload(PY_PAIR_CODE);
    const encode = (obj: unknown) => b64urlEncode(new TextEncoder().encode(JSON.stringify(obj)));
    expect(() => parsePairingPayload('not-a-payload')).toThrow();
    expect(() => parsePairingPayload(encode({ ...good, v: 2 }))).toThrow();
    expect(() => parsePairingPayload(encode({ ...good, k: b64urlEncode(bytes(0, 16)) }))).toThrow();
    expect(() => parsePairingPayload(encode({ ...good, s: 'short' }))).toThrow();
    expect(() => parsePairingPayload(encode({ ...good, d: 'bad id!' }))).toThrow();
    expect(() => parsePairingPayload(encode({ ...good, p: 'x' }))).toThrow();
    expect(() => parsePairingPayload(encode([1, 2, 3]))).toThrow();
    const noName = parsePairingPayload(encode({ ...good, n: undefined }));
    expect(noName.n).toBe('Компьютер');
  });

  it('extracts the pairing code from full URLs, fragments and raw text', () => {
    const url = `http://192.168.0.119:8787/#pair=${PY_PAIR_CODE}`;
    expect(extractPairingCode(url)).toBe(PY_PAIR_CODE);
    expect(extractPairingCode(`https://relay.example.com/app/#pair=${PY_PAIR_CODE}&utm=1`)).toBe(PY_PAIR_CODE);
    expect(extractPairingCode(`#pair=${PY_PAIR_CODE}`)).toBe(PY_PAIR_CODE);
    expect(extractPairingCode(`pair=${PY_PAIR_CODE}`)).toBe(PY_PAIR_CODE);
    expect(extractPairingCode(`  ${url}  `)).toBe(PY_PAIR_CODE);
    expect(extractPairingCode('https://relay.example.com/')).toBeNull();
    expect(extractPairingCode('hello world')).toBeNull();
    expect(extractPairingCode('')).toBeNull();
    expect(extractPairingCode('#pair=')).toBeNull();
  });

  it('parsePairingInput validates the payload behind the code', () => {
    const parsed = parsePairingInput(`http://relay.local:8787/#pair=${PY_PAIR_CODE}`);
    expect(parsed?.payload.d).toBe('dev_12345678');
    expect(parsed?.code).toBe(PY_PAIR_CODE);
    expect(parsePairingInput('http://relay.local/#pair=AAAA')).toBeNull();
    expect(parsePairingInput('no pairing here')).toBeNull();
  });
});
