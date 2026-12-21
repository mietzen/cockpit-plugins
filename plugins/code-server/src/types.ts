export interface BinaryInfo {
  installed: boolean;
  version: string | null;
  path: string | null;
}

export interface ServiceInfo {
  unit: string;
  active: boolean;
  state: string;
  enabled: boolean;
  pid: number | null;
  started_at: string | null;
}

export interface CodeServerConfigData {
  bind_addr?: string;
  socket?: string;
  socket_mode?: string;
  host: string;
  port: number;
  auth: "password" | "none" | string;
  password?: string;
  cert: boolean | string;
  disable_telemetry?: boolean;
}

export interface CodeServerStatus {
  status: "ok" | "error";
  user?: string;
  uid?: number;
  token?: string;
  /**
   * Machine-readable failure code from the helper (e.g. "user-unresolved" when
   * the backend could not identify the session account and refused to guess).
   */
  code?: string;
  binary: BinaryInfo;
  service: ServiceInfo;
  config: CodeServerConfigData;
  config_path: string;
  error?: string;
}

export interface CommandResult {
  status: "ok" | "error";
  message?: string;
  error?: string;
  output?: string;
}

/** Reason why the UI refused to load a workbench. */
export interface SessionError {
  /** Backend `error` text or the thrown error message. */
  error?: string;
  /** Backend `code`, e.g. "user-unresolved". */
  code?: string;
}

/**
 * Build the proxied workbench URL for an explicit session user.
 *
 * FAIL CLOSED: there is deliberately no fallback uid here. This used to default
 * to `uid ?? 1000`, which silently rendered whichever account owns uid 1000 —
 * i.e. ANOTHER USER's code-server (its unix socket runs with `auth: none`), with
 * their files, shell and credentials. If the backend did not name the session
 * user and hand us its token, the caller must render an error state; returning
 * `null` makes that impossible to get wrong by accident.
 */
export const getCodeServerUrl = (
  uid?: number | string | null,
  token?: string | null,
): string | null => {
  const rawUid = typeof uid === "number" ? String(uid) : (uid ?? "").toString().trim();

  // No uid -> no target. Never invent one.
  if (!/^\d+$/.test(rawUid)) {
    return null;
  }

  // No token -> the proxy would reject the request anyway; and without a
  // resolved session user a bare base URL would hit a guessed account.
  if (!token) {
    return null;
  }

  return `/code-server/${rawUid}/?token=${encodeURIComponent(token)}`;
};

/** True when the status response names a session user we may render. */
export const hasResolvedSession = (
  data?: CodeServerStatus | null,
): data is CodeServerStatus & { uid: number; token: string } =>
  !!data &&
  data.status !== "error" &&
  data.uid !== undefined &&
  data.uid !== null &&
  !!data.token;
