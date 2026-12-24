/**
 * EXITY Remote AI — end-to-end crypto (docs/PROTOCOL.md §3–§4).
 *
 * AES-256-GCM, 12-byte nonce, 16-byte tag appended to the ciphertext.
 * WebCrypto is used when `crypto.subtle` exists (HTTPS / localhost); on
 * plain-HTTP LAN origins (mobile Safari/Chrome without HTTPS) we transparently
 * fall back to @noble/ciphers, which is pure JS and produces byte-identical
 * output. SHA-256 always goes through @noble/hashes for the same reason.
 */
import { gcm } from '@noble/ciphers/aes';
import { sha256 } from '@noble/hashes/sha2';
import { randomBytes as nobleRandomBytes } from '@noble/hashes/utils';
import type { Envelope, FrameHeader } from './types';

export const NONCE_LEN = 12;
export const TAG_LEN = 16;
export const KEY_LEN = 32;

const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: false });

/* ------------------------------ UTF-8 ------------------------------ */

export function utf8Encode(text: string): Uint8Array {
  return encoder.encode(text);
}

export function utf8Decode(bytes: Uint8Array): string {
  return decoder.decode(bytes);
}

export function asciiBytes(text: string): Uint8Array {
  const out = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i += 1) out[i] = text.charCodeAt(i) & 0xff;
  return out;
}

/* ----------------------------- base64url ---------------------------- */

export function b64urlEncode(bytes: Uint8Array): string {
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    const slice = bytes.subarray(i, Math.min(i + chunk, bytes.length));
    binary += String.fromCharCode.apply(null, slice as unknown as number[]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function b64urlDecode(text: string): Uint8Array {
  if (typeof text !== 'string') throw new Error('base64url: expected string');
  const normalized = text.replace(/-/g, '+').replace(/_/g, '/');
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(normalized)) throw new Error('base64url: invalid characters');
  const unpadded = normalized.replace(/=+$/, '');
  const pad = (4 - (unpadded.length % 4)) % 4;
  let binary: string;
  try {
    binary = atob(unpadded + '='.repeat(pad));
  } catch {
    throw new Error('base64url: invalid encoding');
  }
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

/* ----------------------------- random ------------------------------- */

export function randomBytes(length: number): Uint8Array {
  try {
    const webCrypto = (globalThis as { crypto?: Crypto }).crypto;
    if (webCrypto && typeof webCrypto.getRandomValues === 'function') {
      const out = new Uint8Array(length);
      // getRandomValues has a 65536-byte per-call limit; our sizes are tiny.
      webCrypto.getRandomValues(out);
      return out;
    }
  } catch {
    /* fall through to noble */
  }
  return nobleRandomBytes(length);
}

/* ------------------------------ AES-GCM ------------------------------ */

function assertKey(key: Uint8Array): void {
  if (!(key instanceof Uint8Array) || key.length !== KEY_LEN) {
    throw new Error('AES-256 requires a 32-byte key');
  }
}

function assertNonce(nonce: Uint8Array): void {
  if (!(nonce instanceof Uint8Array) || nonce.length !== NONCE_LEN) {
    throw new Error('AES-GCM requires a 12-byte nonce');
  }
}

function webCryptoSubtle(): SubtleCrypto | null {
  try {
    const webCrypto = (globalThis as { crypto?: Crypto }).crypto;
    return webCrypto && webCrypto.subtle ? webCrypto.subtle : null;
  } catch {
    return null;
  }
}

/** True when the WebCrypto subtle API is usable in this context. */
export function hasWebCrypto(): boolean {
  return webCryptoSubtle() !== null;
}

/* ---------- @noble/ciphers path (sync, pure JS) ---------- */

export function encryptWithNoble(
  key: Uint8Array,
  nonce: Uint8Array,
  plaintext: Uint8Array,
  aad: Uint8Array,
): Uint8Array {
  assertKey(key);
  assertNonce(nonce);
  // noble returns ciphertext || tag (tag length fixed at 16 bytes for GCM).
  return gcm(key, nonce, aad).encrypt(plaintext);
}

export function decryptWithNoble(
  key: Uint8Array,
  nonce: Uint8Array,
  ciphertext: Uint8Array,
  aad: Uint8Array,
): Uint8Array {
  assertKey(key);
  assertNonce(nonce);
  if (ciphertext.length < TAG_LEN) throw new Error('AES-GCM authentication failed');
  try {
    return gcm(key, nonce, aad).decrypt(ciphertext);
  } catch {
    throw new Error('AES-GCM authentication failed');
  }
}

/* ---------- WebCrypto path (async) ---------- */

async function importAesKey(subtle: SubtleCrypto, key: Uint8Array, usage: KeyUsage): Promise<CryptoKey> {
  return subtle.importKey('raw', key as unknown as BufferSource, { name: 'AES-GCM' }, false, [usage]);
}

export async function encryptWithWebCrypto(
  key: Uint8Array,
  nonce: Uint8Array,
  plaintext: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  assertKey(key);
  assertNonce(nonce);
  const subtle = webCryptoSubtle();
  if (!subtle) throw new Error('WebCrypto is unavailable');
  const cryptoKey = await importAesKey(subtle, key, 'encrypt');
  const algorithm: AesGcmParams = {
    name: 'AES-GCM',
    iv: nonce as unknown as BufferSource,
    tagLength: TAG_LEN * 8,
  };
  if (aad.length > 0) algorithm.additionalData = aad as unknown as BufferSource;
  const result = await subtle.encrypt(algorithm, cryptoKey, plaintext as unknown as BufferSource);
  return new Uint8Array(result);
}

export async function decryptWithWebCrypto(
  key: Uint8Array,
  nonce: Uint8Array,
  ciphertext: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  assertKey(key);
  assertNonce(nonce);
  const subtle = webCryptoSubtle();
  if (!subtle) throw new Error('WebCrypto is unavailable');
  if (ciphertext.length < TAG_LEN) throw new Error('AES-GCM authentication failed');
  const cryptoKey = await importAesKey(subtle, key, 'decrypt');
  const algorithm: AesGcmParams = {
    name: 'AES-GCM',
    iv: nonce as unknown as BufferSource,
    tagLength: TAG_LEN * 8,
  };
  if (aad.length > 0) algorithm.additionalData = aad as unknown as BufferSource;
  try {
    const result = await subtle.decrypt(algorithm, cryptoKey, ciphertext as unknown as BufferSource);
    return new Uint8Array(result);
  } catch {
    throw new Error('AES-GCM authentication failed');
  }
}

/** Encrypts with WebCrypto when available, noble otherwise. Returns ciphertext || tag. */
export async function aesGcmEncrypt(
  key: Uint8Array,
  nonce: Uint8Array,
  plaintext: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  if (hasWebCrypto()) return encryptWithWebCrypto(key, nonce, plaintext, aad);
  return encryptWithNoble(key, nonce, plaintext, aad);
}

/** Decrypts ciphertext || tag with WebCrypto when available, noble otherwise. */
export async function aesGcmDecrypt(
  key: Uint8Array,
  nonce: Uint8Array,
  ciphertext: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  if (hasWebCrypto()) return decryptWithWebCrypto(key, nonce, ciphertext, aad);
  return decryptWithNoble(key, nonce, ciphertext, aad);
}

/* --------------------------- JSON envelopes -------------------------- */

export function jsonAad(deviceId: string): Uint8Array {
  return utf8Encode(`exity-remote-ai/json/v1/${deviceId}`);
}

export function frameAad(deviceId: string): Uint8Array {
  return utf8Encode(`exity-remote-ai/frame/v1/${deviceId}`);
}

/**
 * Encrypts a JSON-serialisable object.
 * @param nonce optional nonce override (tests); random 12 bytes otherwise.
 */
export async function encryptJson(
  key: Uint8Array,
  deviceId: string,
  obj: unknown,
  nonce: Uint8Array = randomBytes(NONCE_LEN),
): Promise<Envelope> {
  const plaintext = utf8Encode(JSON.stringify(obj));
  const sealed = await aesGcmEncrypt(key, nonce, plaintext, jsonAad(deviceId));
  return { n: b64urlEncode(nonce), c: b64urlEncode(sealed) };
}

export async function decryptJson<T = unknown>(
  key: Uint8Array,
  deviceId: string,
  envelope: Envelope,
): Promise<T> {
  if (!envelope || typeof envelope.n !== 'string' || typeof envelope.c !== 'string') {
    throw new Error('Malformed envelope');
  }
  const nonce = b64urlDecode(envelope.n);
  if (nonce.length !== NONCE_LEN) throw new Error('Malformed envelope nonce');
  const sealed = b64urlDecode(envelope.c);
  const plaintext = await aesGcmDecrypt(key, nonce, sealed, jsonAad(deviceId));
  const text = utf8Decode(plaintext);
  return JSON.parse(text) as T;
}

/* ------------------------------ Frames ------------------------------- */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function num(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

/** Validates/coerces a decoded frame header (never trusts the wire). */
export function normalizeFrameHeader(raw: unknown): FrameHeader {
  if (!isRecord(raw)) throw new Error('frame: bad header');
  const w = num(raw.w, 0);
  const h = num(raw.h, 0);
  if (w <= 0 || h <= 0) throw new Error('frame: bad dimensions');
  const cursorRaw = isRecord(raw.cursor) ? raw.cursor : {};
  const screenRaw = isRecord(raw.screen) ? raw.screen : {};
  const sw = num(screenRaw.width, w);
  const sh = num(screenRaw.height, h);
  return {
    t: 'frame',
    seq: num(raw.seq, 0),
    ts: num(raw.ts, 0),
    w,
    h,
    q: num(raw.q, 0),
    fps: num(raw.fps, 0),
    cursor: {
      x: Math.min(1, Math.max(0, num(cursorRaw.x, 0))),
      y: Math.min(1, Math.max(0, num(cursorRaw.y, 0))),
      visible: cursorRaw.visible !== false,
    },
    screen: { width: sw > 0 ? sw : w, height: sh > 0 ? sh : h },
  };
}

/** Builds `uint32be(headerLen) || headerJson || jpegBytes`. */
export function encodeFramePlaintext(header: FrameHeader, jpeg: Uint8Array): Uint8Array {
  const headerBytes = utf8Encode(JSON.stringify(header));
  const out = new Uint8Array(4 + headerBytes.length + jpeg.length);
  const len = headerBytes.length;
  out[0] = (len >>> 24) & 0xff;
  out[1] = (len >>> 16) & 0xff;
  out[2] = (len >>> 8) & 0xff;
  out[3] = len & 0xff;
  out.set(headerBytes, 4);
  out.set(jpeg, 4 + headerBytes.length);
  return out;
}

/** Parses `uint32be(headerLen) || headerJson || jpegBytes`. */
export function parseFramePlaintext(plaintext: Uint8Array): { header: FrameHeader; data: Uint8Array } {
  if (!(plaintext instanceof Uint8Array) || plaintext.length < 4) throw new Error('frame: truncated');
  const headerLen = ((plaintext[0] << 24) | (plaintext[1] << 16) | (plaintext[2] << 8) | plaintext[3]) >>> 0;
  if (headerLen === 0 || 4 + headerLen > plaintext.length) throw new Error('frame: bad header length');
  const headerText = utf8Decode(plaintext.subarray(4, 4 + headerLen));
  let raw: unknown;
  try {
    raw = JSON.parse(headerText);
  } catch {
    throw new Error('frame: bad header json');
  }
  const header = normalizeFrameHeader(raw);
  return { header, data: plaintext.subarray(4 + headerLen) };
}

/** Encrypts a frame for tests / tooling: `nonce(12) || ciphertext || tag`. */
export async function encryptFrame(
  key: Uint8Array,
  deviceId: string,
  header: FrameHeader,
  jpeg: Uint8Array,
  nonce: Uint8Array = randomBytes(NONCE_LEN),
): Promise<Uint8Array> {
  const plaintext = encodeFramePlaintext(header, jpeg);
  const sealed = await aesGcmEncrypt(key, nonce, plaintext, frameAad(deviceId));
  const out = new Uint8Array(NONCE_LEN + sealed.length);
  out.set(nonce, 0);
  out.set(sealed, NONCE_LEN);
  return out;
}

/** Decrypts a binary frame `nonce(12) || ciphertext || tag`. */
export async function decryptFrame(
  key: Uint8Array,
  deviceId: string,
  buffer: ArrayBuffer | Uint8Array,
): Promise<{ header: FrameHeader; data: Uint8Array }> {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  if (bytes.length < NONCE_LEN + TAG_LEN + 5) throw new Error('frame: too short');
  const nonce = bytes.subarray(0, NONCE_LEN);
  const sealed = bytes.subarray(NONCE_LEN);
  const plaintext = await aesGcmDecrypt(key, nonce, sealed, frameAad(deviceId));
  return parseFramePlaintext(plaintext);
}

/* ------------------------------ Pairing ------------------------------ */

/** SHA-256 over UTF-8, base64url encoded (noble hashes: works on HTTP too). */
export function sha256B64Url(text: string): string {
  return b64urlEncode(sha256(utf8Encode(text)));
}

/** proof = base64url(SHA-256(UTF-8("exity-pair-v1:" + pairSecret))) */
export function makePairingProof(pairSecretB64: string): Promise<string> {
  try {
    return Promise.resolve(sha256B64Url(`exity-pair-v1:${pairSecretB64}`));
  } catch (error) {
    return Promise.reject(error instanceof Error ? error : new Error('proof failed'));
  }
}

export interface PairingPayload {
  v: 1;
  /** deviceId */
  d: string;
  /** pairId */
  p: string;
  /** pairSecret (base64url, 16 bytes) */
  s: string;
  /** e2e key (base64url, 32 bytes) */
  k: string;
  /** deviceName */
  n: string;
}

const PAIR_ID_RE = /^[A-Za-z0-9_-]{8,64}$/;
const BASE64URL_RE = /^[A-Za-z0-9_-]+$/;

/** Decodes and validates the base64url JSON payload of `#pair=<...>`. */
export function parsePairingPayload(code: string): PairingPayload {
  let raw: unknown;
  try {
    raw = JSON.parse(utf8Decode(b64urlDecode(code)));
  } catch {
    throw new Error('pairing: invalid payload');
  }
  if (!isRecord(raw)) throw new Error('pairing: invalid payload');
  const { v, d, p, s, k, n } = raw;
  if (v !== 1) throw new Error('pairing: unsupported version');
  if (typeof d !== 'string' || !PAIR_ID_RE.test(d)) throw new Error('pairing: bad device id');
  if (typeof p !== 'string' || !PAIR_ID_RE.test(p)) throw new Error('pairing: bad pair id');
  if (typeof s !== 'string' || !BASE64URL_RE.test(s) || b64urlDecode(s).length !== 16) {
    throw new Error('pairing: bad secret');
  }
  if (typeof k !== 'string' || !BASE64URL_RE.test(k) || b64urlDecode(k).length !== KEY_LEN) {
    throw new Error('pairing: bad key');
  }
  const name = typeof n === 'string' && n.trim().length > 0 ? n.trim().slice(0, 64) : 'Компьютер';
  return { v: 1, d, p, s, k, n: name };
}

export function encodePairingPayload(payload: PairingPayload): string {
  return b64urlEncode(utf8Encode(JSON.stringify(payload)));
}

/** Extracts the raw base64url payload from a scanned/opened `#pair=` link or fragment. */
export function extractPairingCode(input: string): string | null {
  if (typeof input !== 'string') return null;
  const text = input.trim();
  let raw: string;
  const marker = '#pair=';
  const idx = text.indexOf(marker);
  if (idx >= 0) {
    raw = text.slice(idx + marker.length);
  } else if (text.startsWith('pair=')) {
    raw = text.slice('pair='.length);
  } else {
    return null;
  }
  const end = raw.search(/[\s&#]/);
  if (end >= 0) raw = raw.slice(0, end);
  try {
    raw = decodeURIComponent(raw);
  } catch {
    /* keep raw */
  }
  return raw.length > 0 ? raw : null;
}

/** Parses arbitrary QR text (full URL, fragment, or bare payload) into a validated payload. */
export function parsePairingInput(text: string): { code: string; payload: PairingPayload } | null {
  const code = extractPairingCode(text);
  if (!code) return null;
  try {
    return { code, payload: parsePairingPayload(code) };
  } catch {
    return null;
  }
}
