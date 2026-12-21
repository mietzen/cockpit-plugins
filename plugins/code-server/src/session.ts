/**
 * Pure session logic for the VS Code Server plugin: no React, no DOM.
 *
 * Kept separate from `types.ts` (interfaces) so it can be unit-tested in plain
 * Node, and so there is exactly ONE place that decides whether a status answer
 * names a usable session.
 */
import type { CodeServerStatus, SessionError } from "./types";

/** A token is only usable when it is a non-blank string. */
const isUsableToken = (token?: string | null): token is string =>
  typeof token === "string" && token.trim() !== "";

/**
 * Normalise a uid to the decimal string used in every URL/cookie path.
 *
 * FAIL CLOSED: there is deliberately no fallback (older code used
 * `uid ?? 1000`, which silently addressed whichever account owns uid 1000 —
 * another user's code-server, whose socket runs with `auth: none`). Anything
 * that is not a non-negative decimal integer normalises to `null`, and the
 * callers refuse to render or write a cookie.
 */
export const normalizeUid = (uid?: number | string | null): string | null => {
  if (uid === null || uid === undefined) {
    return null;
  }
  if (typeof uid === "number" && !Number.isSafeInteger(uid)) {
    // NaN, Infinity, 1001.5 and unsafe integers (>= 2^53) are not uids.
    return null;
  }
  const raw = typeof uid === "number" ? String(uid) : String(uid).trim();

  return /^\d+$/.test(raw) ? raw : null;
};

/**
 * Proxied workbench URL for an explicit session user, or `null` when the
 * backend did not name one. Never invents a uid and never builds a URL without
 * the token the Caddy matcher requires.
 */
export const getCodeServerUrl = (
  uid?: number | string | null,
  token?: string | null,
): string | null => {
  const rawUid = normalizeUid(uid);
  if (rawUid === null) {
    return null;
  }
  if (!isUsableToken(token)) {
    return null;
  }

  return `/code-server/${rawUid}/?token=${encodeURIComponent(token)}`;
};

/** The status answer, narrowed to what the UI may render. */
export type ResolvedStatus = CodeServerStatus & {
  uid: number | string;
  token: string;
};

/**
 * True when the status answer names a session we may render: not an error, a
 * normalisable uid and a non-empty token. Both checks use `normalizeUid`, so
 * the cookie path and the iframe URL can never disagree.
 */
export const hasResolvedSession = (
  data?: CodeServerStatus | null,
): data is ResolvedStatus => {
  if (!data || data.status === "error") {
    return false;
  }
  if (normalizeUid(data.uid) === null) {
    return false;
  }

  return isUsableToken(data.token);
};

/**
 * The `cs_token` cookie for a resolved session, or `null` when there is none.
 * Attribute order/values mirror the Caddy-emitted cookie (Path scoped to the
 * uid, SameSite=Lax, Secure, Max-Age=604800); asserted by
 * tools/tests/test_caddyfile.py.
 */
export const buildSessionCookie = (
  uid?: number | string | null,
  token?: string | null,
): string | null => {
  const rawUid = normalizeUid(uid);
  if (rawUid === null || !isUsableToken(token)) {
    return null;
  }

  // Max-Age must stay 604800 (30 days) - the value the Caddyfile emits; the
  // literal is asserted by tools/tests/test_caddyfile.py.
  return `cs_token=${encodeURIComponent(token)}; path=/code-server/${rawUid}/; SameSite=Lax; Secure; Max-Age=604800`;
};

/** One-line detail for a failed or partial status refresh. */
export const describeFailure = (
  detail?: Pick<SessionError, "error" | "code"> | string | null,
): string => {
  if (typeof detail === "string") {
    return detail;
  }
  const parts = [detail?.error, detail?.code].filter(Boolean) as string[];

  return parts.length ? parts.join(" — ") : "The backend did not return a session user.";
};
