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
  /** The helper's uid; number from JSON, string only in fixtures. */
  uid?: number | string;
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
