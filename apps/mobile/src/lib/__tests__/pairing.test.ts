import { describe, expect, it, vi } from 'vitest';
import { b64urlEncode, makePairingProof, type PairingPayload } from '../crypto';
import {
  claimPairing,
  PairingError,
  PAIRING_EXPIRED_MESSAGE,
  PAIRING_NETWORK_MESSAGE,
} from '../pairing';

const payload: PairingPayload = {
  v: 1,
  d: 'dev_12345678',
  p: 'pair_12345678',
  s: 'AAECAwQFBgcICQoLDA0ODw',
  k: b64urlEncode(new Uint8Array(32).fill(9)),
  n: 'DESKTOP-TEST',
};

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('claimPairing', () => {
  it('POSTs {pairId, proof} and returns the phone credentials', async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, {
      ok: true,
      phoneToken: 'phone_token_abcdefghijklmnop',
      phoneId: 'phone_1',
      deviceId: 'dev_12345678',
      deviceName: 'DESKTOP-REAL',
    }));
    const result = await claimPairing(payload, fetchImpl as unknown as typeof fetch);
    expect(result).toEqual({
      ok: true,
      phoneToken: 'phone_token_abcdefghijklmnop',
      phoneId: 'phone_1',
      deviceId: 'dev_12345678',
      deviceName: 'DESKTOP-REAL',
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/pairing/claim');
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({ 'Content-Type': 'application/json' });
    expect(init.cache).toBe('no-store');
    const body = JSON.parse(String(init.body)) as { pairId: string; proof: string };
    expect(body.pairId).toBe(payload.p);
    expect(body.proof).toBe(await makePairingProof(payload.s));
  });

  it('maps 404 pairing_invalid to the Russian "expired" message', async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(404, { ok: false, error: 'pairing_invalid' }));
    const error = await claimPairing(payload, fetchImpl as unknown as typeof fetch).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(PairingError);
    expect((error as PairingError).kind).toBe('expired');
    expect((error as PairingError).message).toBe(PAIRING_EXPIRED_MESSAGE);
    expect(PAIRING_EXPIRED_MESSAGE).toContain('Подготовить привязку телефона по QR-коду');
    expect(PAIRING_EXPIRED_MESSAGE).not.toMatch(/iPhone|Safari/);
    expect(PAIRING_EXPIRED_MESSAGE).toContain('Срок действия кода истёк');
  });

  it('maps 200 {ok:false} to expired as well', async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, { ok: false, error: 'pairing_invalid' }));
    const error = await claimPairing(payload, fetchImpl as unknown as typeof fetch).catch((e: unknown) => e);
    expect((error as PairingError).kind).toBe('expired');
  });

  it('maps network failures to a human-readable network error', async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    });
    const error = await claimPairing(payload, fetchImpl as unknown as typeof fetch).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(PairingError);
    expect((error as PairingError).kind).toBe('network');
    expect((error as PairingError).message).toBe(PAIRING_NETWORK_MESSAGE);
  });

  it('maps 5xx and inconsistent device ids to a server error', async () => {
    const server = vi.fn(async () => jsonResponse(503, { ok: false, error: 'busy' }));
    const e1 = await claimPairing(payload, server as unknown as typeof fetch).catch((e: unknown) => e);
    expect((e1 as PairingError).kind).toBe('server');

    const mismatch = vi.fn(async () =>
      jsonResponse(200, {
        ok: true,
        phoneToken: 'phone_token_abcdefghijklmnop',
        phoneId: 'phone_1',
        deviceId: 'other_device',
        deviceName: 'X',
      }),
    );
    const e2 = await claimPairing(payload, mismatch as unknown as typeof fetch).catch((e: unknown) => e);
    expect((e2 as PairingError).kind).toBe('server');
  });

  it('falls back to the QR device name when the relay omits it', async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse(200, {
        ok: true,
        phoneToken: 'phone_token_abcdefghijklmnop',
        phoneId: 'phone_2',
        deviceId: 'dev_12345678',
      }),
    );
    const result = await claimPairing(payload, fetchImpl as unknown as typeof fetch);
    expect(result.deviceName).toBe('DESKTOP-TEST');
  });
});
