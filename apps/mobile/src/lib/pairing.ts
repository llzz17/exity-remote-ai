/** Pairing claim against the same-origin relay (docs/PROTOCOL.md §1, §4). */
import { makePairingProof, type PairingPayload } from './crypto';

export const PAIRING_EXPIRED_MESSAGE =
  'Срок действия кода истёк или ссылка недействительна. Нажмите «Подготовить привязку телефона по QR-коду» в панели агента на компьютере и отсканируйте новый код.';
export const PAIRING_NETWORK_MESSAGE =
  'Не удалось связаться с сервером EXITY. Проверьте подключение к интернету или локальной сети и попробуйте ещё раз.';
export const PAIRING_SERVER_MESSAGE =
  'Сервер привязки временно недоступен. Подождите немного и отсканируйте QR-код ещё раз.';

export interface ClaimResponse {
  ok: true;
  phoneToken: string;
  phoneId: string;
  deviceId: string;
  deviceName: string;
}

export class PairingError extends Error {
  readonly kind: 'expired' | 'network' | 'server';
  constructor(kind: 'expired' | 'network' | 'server', message: string) {
    super(message);
    this.name = 'PairingError';
    this.kind = kind;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/**
 * POST /api/pairing/claim {pairId, proof}.
 * Throws PairingError with a Russian, user-facing message.
 */
export async function claimPairing(
  payload: PairingPayload,
  fetchImpl: typeof fetch = fetch,
  timeoutMs = 15000,
): Promise<ClaimResponse> {
  let proof: string;
  try {
    proof = await makePairingProof(payload.s);
  } catch {
    throw new PairingError('server', PAIRING_SERVER_MESSAGE);
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let response: Response;
  try {
    response = await fetchImpl('/api/pairing/claim', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pairId: payload.p, proof }),
      signal: controller.signal,
      cache: 'no-store',
    });
  } catch {
    clearTimeout(timer);
    throw new PairingError('network', PAIRING_NETWORK_MESSAGE);
  }
  clearTimeout(timer);

  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (response.status === 404 || response.status === 400 || response.status === 401) {
    throw new PairingError('expired', PAIRING_EXPIRED_MESSAGE);
  }
  if (!response.ok) {
    throw new PairingError('server', PAIRING_SERVER_MESSAGE);
  }
  if (!isRecord(data) || data.ok !== true) {
    throw new PairingError('expired', PAIRING_EXPIRED_MESSAGE);
  }
  const { phoneToken, phoneId, deviceId, deviceName } = data;
  if (
    typeof phoneToken !== 'string' ||
    typeof phoneId !== 'string' ||
    typeof deviceId !== 'string' ||
    deviceId !== payload.d
  ) {
    throw new PairingError('server', PAIRING_SERVER_MESSAGE);
  }
  return {
    ok: true,
    phoneToken,
    phoneId,
    deviceId,
    deviceName: typeof deviceName === 'string' && deviceName ? deviceName : payload.n,
  };
}
