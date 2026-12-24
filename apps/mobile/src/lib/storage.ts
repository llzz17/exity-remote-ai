/**
 * Persistent credentials for the paired phone (`localStorage`).
 * Stored under `exity.creds.v1`: {deviceId, deviceName, e2eKey, phoneToken, phoneId, relayOrigin?}.
 */
import { b64urlDecode, KEY_LEN } from './crypto';

export const CREDS_KEY = 'exity.creds.v1';
export const DEVICE_MODE_KEY = 'exity.desktop.mode';

export interface StoredCreds {
  deviceId: string;
  deviceName: string;
  /** base64url(32 bytes) */
  e2eKey: string;
  phoneToken: string;
  phoneId: string;
  relayOrigin?: string;
}

export class CredentialsStorageError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'CredentialsStorageError';
  }
}

function defaultStorage(): Storage | null {
  try {
    if (typeof window === 'undefined') return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/** Validates an unknown value as StoredCreds; returns a clean copy or null. */
export function validateCreds(raw: unknown): StoredCreds | null {
  if (!isRecord(raw)) return null;
  const { deviceId, deviceName, e2eKey, phoneToken, phoneId, relayOrigin } = raw;
  if (typeof deviceId !== 'string' || !/^[A-Za-z0-9_-]{8,64}$/.test(deviceId)) return null;
  if (typeof e2eKey !== 'string') return null;
  try {
    if (b64urlDecode(e2eKey).length !== KEY_LEN) return null;
  } catch {
    return null;
  }
  if (typeof phoneToken !== 'string' || !/^[A-Za-z0-9_-]{16,256}$/.test(phoneToken)) return null;
  if (typeof phoneId !== 'string' || phoneId.length === 0 || phoneId.length > 128) return null;
  const creds: StoredCreds = {
    deviceId,
    deviceName: typeof deviceName === 'string' ? deviceName.slice(0, 64) : deviceId,
    e2eKey,
    phoneToken,
    phoneId,
  };
  if (typeof relayOrigin === 'string' && relayOrigin.length > 0) creds.relayOrigin = relayOrigin;
  return creds;
}

export function loadCreds(storage: Storage | null = defaultStorage()): StoredCreds | null {
  if (!storage) return null;
  try {
    const text = storage.getItem(CREDS_KEY);
    if (!text) return null;
    return validateCreds(JSON.parse(text));
  } catch {
    return null;
  }
}

/** Saves credentials. Throws CredentialsStorageError (e.g. quota exceeded). */
export function saveCreds(creds: StoredCreds, storage: Storage | null = defaultStorage()): void {
  const clean = validateCreds(creds);
  if (!clean) throw new CredentialsStorageError('Некорректные данные привязки.');
  if (!storage) throw new CredentialsStorageError('Хранилище устройства недоступно. Закройте режим инкогнито в браузере и повторите.');
  try {
    storage.setItem(CREDS_KEY, JSON.stringify(clean));
  } catch (error) {
    const name = error instanceof Error ? error.name : '';
    if (name === 'QuotaExceededError' || name === 'NS_ERROR_DOM_QUOTA_REACHED') {
      throw new CredentialsStorageError('Недостаточно места в хранилище браузера. Освободите память и повторите привязку.');
    }
    throw new CredentialsStorageError('Не удалось сохранить привязку: хранилище браузера недоступно.');
  }
}

export function clearCreds(storage: Storage | null = defaultStorage()): void {
  if (!storage) return;
  try {
    storage.removeItem(CREDS_KEY);
  } catch {
    /* ignore */
  }
}
