/**
 * Unit tests for the pure session logic (src/session.ts) and the status
 * fallback contract (src/api/codeServerClient.ts).
 *
 * Run with `npm --prefix plugins/code-server run test:unit` (esbuild bundles
 * this file, node runs it). It is a CI gate for the code-server build leg, so
 * the fail-closed invariants from #164 cannot regress silently:
 *
 *   - a mock/fixture is NEVER returned for a missing backend answer;
 *   - a uid that is not a plain decimal has no URL and no cookie;
 *   - the cookie Path and the iframe URL come from the SAME normaliser, so a
 *     cookie can never be scoped to a different account than the workbench;
 *   - the valid path stays byte-identical to what main shipped (Max-Age etc.).
 */
import assert from "node:assert/strict";

import {
  buildSessionCookie,
  describeFailure,
  getCodeServerUrl,
  hasResolvedSession,
  normalizeUid,
} from "../src/session";
import { DEFAULT_MOCK_STATUS, codeServerApi } from "../src/api/codeServerClient";
import type { CodeServerStatus } from "../src/types";

// ---------------------------------------------------------------- tiny runner
const failures: string[] = [];
let passed = 0;

async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try {
    await fn();
    passed++;
    console.log(`PASS ${name}`);
  } catch (err) {
    const detail = (err instanceof Error ? err.message : String(err))
      .split("\n")
      .join("\n     ");
    failures.push(name);
    console.log(`FAIL ${name}\n     ${detail}`);
  }
}

// ------------------------------------------------------------------- fixtures
const validStatus: CodeServerStatus = {
  status: "ok",
  user: "larissa",
  uid: 1001,
  token: "tok-abc",
  binary: { installed: true, version: "4.96.4", path: "/usr/bin/code-server" },
  service: {
    unit: "code-server@larissa.service",
    active: true,
    state: "active",
    enabled: true,
    pid: 42,
    started_at: null,
  },
  config: { host: "127.0.0.1", port: 8080, auth: "none", cert: false },
  config_path: "/home/larissa/.config/code-server/config.yaml",
};

const VALID_URL = "/code-server/1001/?token=tok-abc";
const VALID_COOKIE =
  "cs_token=tok-abc; path=/code-server/1001/; SameSite=Lax; Secure; Max-Age=604800";

/** uid values that must never reach a URL path or a cookie Path. */
const GARBAGE_UIDS: unknown[] = [
  "",
  "   ",
  "1000abc",
  "..",
  "1001/x",
  "../1001",
  "-1",
  "-1001",
  "0x3E8",
  NaN,
  Infinity,
  -Infinity,
  1001.5,
  -1,
  1e21,
  Number.MAX_SAFE_INTEGER + 2,
  {},
  [],
  true,
  false,
  null,
  undefined,
];

/** Swap the cockpit bridge a test sees; `undefined` deletes it (dev mode). */
const setCockpit = (spawn: (...args: unknown[]) => unknown): void => {
  (globalThis as Record<string, unknown>).cockpit = {
    spawn,
    user: async () => ({ name: "test-user" }),
  };
};
const clearCockpit = (): void => {
  delete (globalThis as Record<string, unknown>).cockpit;
};

// ---------------------------------------------------------------------- tests
async function main(): Promise<void> {
  // ---- the mock must never be a status fallback (finding 1) ----------------
  await test("DEFAULT_MOCK_STATUS carries no session (no user/uid/token)", () => {
    assert.equal(DEFAULT_MOCK_STATUS.user, undefined);
    assert.equal(DEFAULT_MOCK_STATUS.uid, undefined);
    assert.equal(DEFAULT_MOCK_STATUS.token, undefined);
    // ...therefore it can never be rendered as a workbench or write a cookie.
    assert.equal(hasResolvedSession(DEFAULT_MOCK_STATUS), false);
    assert.equal(getCodeServerUrl(DEFAULT_MOCK_STATUS.uid, DEFAULT_MOCK_STATUS.token), null);
    assert.equal(buildSessionCookie(DEFAULT_MOCK_STATUS.uid, DEFAULT_MOCK_STATUS.token), null);
  });

  for (const payload of ["null", "0", "false", '""']) {
    await test(`missing backend answer (${payload}) throws instead of returning the mock`, async () => {
      // The helper "answered", but with nothing usable: no session fallback,
      // no uid 4242, no cs_token cookie - App.tsx must fail closed on the throw.
      setCockpit(async () => payload);
      try {
        await assert.rejects(
          () => codeServerApi.getStatus(),
          /returned no status object/,
          `getStatus() must reject for payload ${payload}`,
        );
      } finally {
        clearCockpit();
      }
    });
  }

  await test("array answer throws instead of returning the mock", async () => {
    setCockpit(async () => "[]");
    try {
      await assert.rejects(() => codeServerApi.getStatus(), /returned no status object/);
    } finally {
      clearCockpit();
    }
  });

  await test("valid backend answer is passed through unchanged", async () => {
    setCockpit(async () => JSON.stringify(validStatus));
    try {
      const status = await codeServerApi.getStatus();
      assert.deepEqual(status, validStatus);
      assert.equal(hasResolvedSession(status), true);
    } finally {
      clearCockpit();
    }
  });

  await test("user-unresolved answer is passed through, and is not a session", async () => {
    const unresolved = {
      status: "error",
      code: "user-unresolved",
      error: "Could not resolve the session user",
    };
    setCockpit(async () => JSON.stringify(unresolved));
    try {
      const status = await codeServerApi.getStatus();
      assert.equal(status.code, "user-unresolved");
      assert.equal(hasResolvedSession(status), false);
      assert.equal(buildSessionCookie(status.uid, status.token), null);
    } finally {
      clearCockpit();
    }
  });

  await test("dev mode (no bridge) is the only source of a fixture session", async () => {
    clearCockpit();
    const status = await codeServerApi.getStatus();
    // Deliberately fake and unreachable inside Cockpit.
    assert.equal(status.uid, 4242);
    assert.equal(status.token, "mock-session-token");
    assert.equal(hasResolvedSession(status), true);
  });

  // ---- one uid normaliser, no split brain (finding 2) ---------------------
  await test("normalizeUid rejects every non-decimal uid", () => {
    for (const uid of GARBAGE_UIDS) {
      assert.equal(
        normalizeUid(uid as number | string | null),
        null,
        `normalizeUid(${String(uid)}) must be null`,
      );
    }
  });

  await test("normalizeUid accepts decimals and trims whitespace", () => {
    assert.equal(normalizeUid(1001), "1001");
    assert.equal(normalizeUid("1001"), "1001");
    assert.equal(normalizeUid(" 1001 "), "1001");
    assert.equal(normalizeUid(0), "0"); // root is a valid uid
    assert.equal(normalizeUid("0"), "0");
    assert.equal(normalizeUid(1123), "1123");
  });

  await test("garbage uids are refused by the guard, the URL and the cookie alike", () => {
    for (const uid of GARBAGE_UIDS) {
      const status = { ...validStatus, uid: uid as number } as CodeServerStatus;
      // Split brain would be: guard passes (cookie written) while the URL is
      // refused, leaving a cs_token scoped to an account nothing renders.
      assert.equal(hasResolvedSession(status), false, `guard accepted uid ${String(uid)}`);
      assert.equal(getCodeServerUrl(status.uid, status.token), null, `URL for uid ${String(uid)}`);
      assert.equal(buildSessionCookie(status.uid, status.token), null, `cookie for uid ${String(uid)}`);
    }
  });

  await test("hasResolvedSession rejects error status and unusable tokens", () => {
    assert.equal(hasResolvedSession(undefined), false);
    assert.equal(hasResolvedSession(null), false);
    assert.equal(hasResolvedSession({ ...validStatus, status: "error" }), false);
    assert.equal(hasResolvedSession({ ...validStatus, uid: undefined }), false);
    assert.equal(hasResolvedSession({ ...validStatus, token: undefined }), false);
    assert.equal(hasResolvedSession({ ...validStatus, token: "" }), false);
    assert.equal(hasResolvedSession({ ...validStatus, token: "   " }), false);
    assert.equal(hasResolvedSession({ ...validStatus, token: 42 as unknown as string }), false);
    assert.equal(hasResolvedSession(validStatus), true);
  });

  await test("no uid or no token yields no URL and no cookie", () => {
    const combos: Array<[number | string | null | undefined, string | null | undefined]> = [
      [undefined, undefined],
      [undefined, "tok-abc"],
      [1001, undefined],
      [null, "tok-abc"],
      [1001, null],
      [1001, ""],
      ["", "tok-abc"],
    ];
    for (const [uid, token] of combos) {
      assert.equal(getCodeServerUrl(uid, token), null, `URL for ${String(uid)}/${String(token)}`);
      assert.equal(buildSessionCookie(uid, token), null, `cookie for ${String(uid)}/${String(token)}`);
    }
  });

  // ---- cookie and URL agree, and the valid path is unchanged --------------
  await test("' 1001 ' normalises to the same uid in the cookie path and the URL", () => {
    const url = getCodeServerUrl(" 1001 ", "tok-abc");
    const cookie = buildSessionCookie(" 1001 ", "tok-abc");
    assert.equal(url, VALID_URL);
    assert.equal(cookie, VALID_COOKIE);

    const urlUid = /^\/code-server\/([^/]+)\//.exec(url as string)?.[1];
    const cookieUid = /path=\/code-server\/([^/]+)\//.exec(cookie as string)?.[1];
    assert.equal(urlUid, "1001");
    assert.equal(cookieUid, urlUid);
  });

  await test("valid session yields the byte-identical URL and cookie main produced", () => {
    assert.equal(getCodeServerUrl(1001, "tok-abc"), VALID_URL);
    assert.equal(buildSessionCookie(1001, "tok-abc"), VALID_COOKIE);
    // Token is URL-encoded in both places, never interpolated raw.
    assert.equal(getCodeServerUrl(1123, "a b&c"), "/code-server/1123/?token=a%20b%26c");
    assert.equal(
      buildSessionCookie(1123, "a b&c"),
      "cs_token=a%20b%26c; path=/code-server/1123/; SameSite=Lax; Secure; Max-Age=604800",
    );
  });

  await test("describeFailure surfaces the backend error/code", () => {
    assert.equal(describeFailure("Not permitted to perform this action"), "Not permitted to perform this action");
    assert.equal(describeFailure(undefined), "The backend did not return a session user.");
    assert.equal(
      describeFailure({ error: "Could not resolve the session user", code: "user-unresolved" }),
      "Could not resolve the session user — user-unresolved",
    );
    assert.equal(describeFailure({}), "The backend did not return a session user.");
  });

  console.log(
    failures.length === 0
      ? `\nALL PASS (${passed} tests)`
      : `\n${failures.length} FAILED of ${passed + failures.length}:\n - ${failures.join("\n - ")}`,
  );
  process.exit(failures.length === 0 ? 0 : 1);
}

void main();
