/*
 * Phone pairing (plan Task 5 + spec §P2).
 *
 * The Settings screen shows a QR embedding `https://<host>/app/#token=…`;
 * the phone scans it, the app opens, adopts the token from the fragment,
 * and scrubs it from the URL so it never lingers in history.
 *
 * Staged-not-flipped: when the app is reached via loopback only, the
 * remote serving path isn't active yet, so Settings shows
 * «Accès téléphone : en attente d'activation» instead of a QR that
 * couldn't work from a phone.
 */

import qrcode from 'qrcode-generator';
import { setToken } from './api';

/** True when `hostname` can only ever be reached from this machine. */
export function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  return (
    h === 'localhost' ||
    h === '127.0.0.1' ||
    h === '::1' ||
    h === '[::1]' ||
    h.endsWith('.localhost')
  );
}

/** The URL the QR encodes: origin + app base + token fragment. */
export function pairingUrl(origin: string, token: string): string {
  return `${origin}/app/#token=${encodeURIComponent(token)}`;
}

/** Extract the pairing token from a location hash, or null when absent. */
export function parseTokenFromHash(hash: string): string | null {
  const raw = hash.startsWith('#') ? hash.slice(1) : hash;
  if (raw.length === 0) return null;
  const token = new URLSearchParams(raw).get('token');
  return token !== null && token.length > 0 ? token : null;
}

/**
 * Phone side of pairing, called once before first render: adopt
 * `#token=…` into the transport's storage, then replace the URL so the
 * secret leaves the address bar and history. Returns whether a token
 * was adopted.
 */
export function adoptTokenFromHash(): boolean {
  const token = parseTokenFromHash(window.location.hash);
  if (token === null) return false;
  setToken(token);
  window.history.replaceState(null, '', window.location.pathname + window.location.search);
  return true;
}

/**
 * Dark-module matrix for `text` — QR encoded locally (tiny dep, zero
 * transitive deps; nothing leaves the device). EC level M, auto version.
 * Pure and deterministic: same text, same matrix.
 */
export function qrModules(text: string): boolean[][] {
  const qr = qrcode(0, 'M');
  qr.addData(text, 'Byte');
  qr.make();
  const count = qr.getModuleCount();
  const rows: boolean[][] = [];
  for (let r = 0; r < count; r += 1) {
    const row: boolean[] = [];
    for (let c = 0; c < count; c += 1) row.push(qr.isDark(r, c));
    rows.push(row);
  }
  return rows;
}
