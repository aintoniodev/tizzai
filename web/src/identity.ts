// This device's identity: a P-256 keypair kept in IndexedDB. The private key is
// non-extractable and signs the server's challenge on every live connection; the
// public JWK goes to the server when pairing. The server keeps the device's
// capability token in an HttpOnly cookie.

export interface DeviceInfo {
  device_id: string;
  name: string;
  capabilities: string[];
  owner: string;
}

interface StoredIdentity {
  privateKey: CryptoKey;
  publicJwk: JsonWebKey;
}

const DB_NAME = "tizzai-identity";
const STORE_NAME = "keys";
const RECORD_KEY = "device";

let cached: Promise<StoredIdentity> | null = null;

function openDB(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME);
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("no pude abrir IndexedDB"));
  });
}

async function getStored(): Promise<StoredIdentity | undefined> {
  const db = await openDB();
  try {
    return await new Promise<StoredIdentity | undefined>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readonly");
      const request = tx.objectStore(STORE_NAME).get(RECORD_KEY);
      request.onsuccess = () => resolve(request.result as StoredIdentity | undefined);
      request.onerror = () => reject(request.error ?? new Error("no pude leer la identidad"));
      tx.onerror = () => reject(tx.error ?? new Error("no pude leer la identidad"));
    });
  } finally {
    db.close();
  }
}

async function putStored(value: StoredIdentity): Promise<void> {
  const db = await openDB();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(value, RECORD_KEY);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error ?? new Error("no pude guardar la identidad"));
      tx.onabort = () => reject(tx.error ?? new Error("no pude guardar la identidad"));
    });
  } finally {
    db.close();
  }
}

function publicJwk(jwk: JsonWebKey): JsonWebKey {
  return { kty: jwk.kty, crv: jwk.crv, x: jwk.x, y: jwk.y };
}

async function newIdentity(): Promise<StoredIdentity> {
  // WebCrypto makes the public key exportable only if the pair is generated
  // extractable; the private key is immediately re-imported non-extractable and
  // only that CryptoKey is kept.
  const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, [
    "sign",
    "verify",
  ]);
  const exportedPublic = await crypto.subtle.exportKey("jwk", pair.publicKey);
  const exportedPrivate = await crypto.subtle.exportKey("jwk", pair.privateKey);
  const privateKey = await crypto.subtle.importKey(
    "jwk",
    exportedPrivate,
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["sign"],
  );
  return { privateKey, publicJwk: publicJwk(exportedPublic) };
}

function isStored(value: unknown): value is StoredIdentity {
  if (typeof value !== "object" || value === null) return false;
  const stored = value as Partial<StoredIdentity>;
  return (
    stored.privateKey instanceof CryptoKey &&
    stored.privateKey.extractable === false &&
    typeof stored.publicJwk === "object" &&
    stored.publicJwk !== null &&
    typeof stored.publicJwk.x === "string" &&
    typeof stored.publicJwk.y === "string"
  );
}

/** Loads the device keypair from IndexedDB, creating and saving one the first time. */
export function loadIdentity(): Promise<StoredIdentity> {
  if (!cached) {
    cached = (async () => {
      const existing = await getStored();
      if (isStored(existing)) return existing;
      const created = await newIdentity();
      await putStored(created);
      return created;
    })().catch((error) => {
      cached = null;
      throw error;
    });
  }
  return cached;
}

/** The device's public JWK, reused when pairing again after a cookie is lost. */
export async function publicKeyJwk(): Promise<JsonWebKey> {
  return (await loadIdentity()).publicJwk;
}

async function responseError(response: Response, fallback: string): Promise<Error> {
  try {
    const body = (await response.json()) as { error?: unknown };
    if (typeof body?.error === "string" && body.error) return new Error(body.error);
  } catch {
    // Not JSON: keep the status message.
  }
  return new Error(fallback);
}

/** The paired device from the capability cookie, or null when this browser is unpaired. */
export async function me(): Promise<DeviceInfo | null> {
  const response = await fetch("/api/me", { credentials: "same-origin" });
  if (response.status === 401) return null;
  if (!response.ok) throw await responseError(response, `GET /api/me: ${response.status}`);
  return (await response.json()) as DeviceInfo;
}

/** Claims a one-time pairing token with this device's existing public key. */
export async function claimPairing(token: string, name = "Dispositivo"): Promise<DeviceInfo> {
  const jwk = await publicKeyJwk();
  const response = await fetch("/api/pair/claim", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, name, public_key_jwk: jwk }),
  });
  if (!response.ok) throw await responseError(response, `POST /api/pair/claim: ${response.status}`);
  return (await response.json()) as DeviceInfo;
}

export function base64Url(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Signs the UTF-8 nonce bytes with ECDSA SHA-256; raw 64-byte r||s as base64url. */
export async function signNonce(nonce: string): Promise<string> {
  const { privateKey } = await loadIdentity();
  const signature = await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" },
    privateKey,
    new TextEncoder().encode(nonce),
  );
  return base64Url(new Uint8Array(signature));
}

/** Removes this browser's stored identity (tests only). */
export async function resetLocal(): Promise<void> {
  cached = null;
  await new Promise<void>((resolve, reject) => {
    const request = indexedDB.deleteDatabase(DB_NAME);
    request.onsuccess = () => resolve();
    request.onerror = () => reject(request.error ?? new Error("no pude borrar la identidad"));
    request.onblocked = () => resolve();
  });
}
