import { CodeServerStatus, CommandResult, CodeServerConfigData } from "../types";

declare const cockpit: any;

const HELPER_PATH = "/usr/libexec/cockpit-code-server/code_server_helper.py";

/**
 * Dev-only session fixture. Injected exclusively by the `!isCockpitAvailable()`
 * branch of getStatus (i.e. `npm run dev`), never by a cockpit-path answer.
 */
const DEV_MOCK_SESSION = {
  user: "mock-user",
  uid: 4242,
  token: "mock-session-token",
} as const;

/**
 * UI fixture for the no-bridge case only (`npm run dev`, no cockpit object).
 *
 * It deliberately carries NO user/uid/token: a status fallback that names a
 * session is the #164 bug class - the UI would write `cs_token` and render an
 * iframe for an account the backend never named. A real cockpit answer is
 * mandatory (see getStatus), and without a session the UI fails closed.
 */
export const DEFAULT_MOCK_STATUS: CodeServerStatus = {
  status: "ok",
  binary: {
    installed: true,
    version: "4.96.4",
    path: "/usr/bin/code-server",
  },
  service: {
    unit: "code-server@test-user.service",
    active: true,
    state: "active",
    enabled: true,
    pid: 4128,
    started_at: "Sun 2026-09-27 10:00:00 UTC",
  },
  config: {
    bind_addr: "127.0.0.1:8080",
    host: "127.0.0.1",
    port: 8080,
    auth: "password",
    password: "mock-password-1234",
    cert: false,
    disable_telemetry: true,
  },
  config_path: "/home/test-user/.config/code-server/config.yaml",
};

export class CodeServerClient {
  private isCockpitAvailable(): boolean {
    return typeof cockpit !== "undefined" && typeof cockpit.spawn === "function";
  }

  private async executeHelper(
    args: string[],
    superuser: "require" | "try" = "require"
  ): Promise<any> {
    if (!this.isCockpitAvailable()) {
      return null;
    }

    try {
      const proc = cockpit.spawn([HELPER_PATH, ...args], {
        superuser,
        err: "message",
      });
      const output = await proc;
      return JSON.parse(output);
    } catch (err: any) {
      if (err?.message) {
        try {
          return JSON.parse(err.message);
        } catch {
          throw new Error(err.message);
        }
      }
      throw err;
    }
  }

  private async getCurrentUser(): Promise<string | undefined> {
    if (typeof cockpit !== "undefined" && typeof cockpit.user === "function") {
      try {
        const u = await cockpit.user();
        return u?.name || u?.user;
      } catch {}
    }
    return undefined;
  }

  async getStatus(username?: string): Promise<CodeServerStatus> {
    if (!this.isCockpitAvailable()) {
      // Dev-only: no bridge to ask, so hand the UI a fixture (with a fake
      // session) just so the layout can be previewed.
      return { ...DEFAULT_MOCK_STATUS, ...DEV_MOCK_SESSION };
    }

    const user = username || (await this.getCurrentUser());
    const args = ["status"];
    if (user) {
      args.push("--user", user);
    }

    const res = await this.executeHelper(args, "require");
    // Invariant: inside Cockpit the helper answer is authoritative. A missing or
    // non-object answer (null/0/""/false/[]) must THROW, never fall back to a
    // mock: a fixture carries uid+token, so returning one would write a
    // cs_token cookie and render an iframe for an account the backend never
    // named. Throwing makes App fail closed (or warn, when a session was
    // already resolved in this mount).
    if (!res || typeof res !== "object" || Array.isArray(res)) {
      throw new Error("code-server helper returned no status object");
    }

    return res as CodeServerStatus;
  }

  async serviceAction(
    verb: "start" | "stop" | "restart" | "enable" | "disable" | "reload",
    username?: string
  ): Promise<CommandResult> {
    if (!this.isCockpitAvailable()) {
      return { status: "ok", message: `Mock service ${verb} succeeded` };
    }

    const user = username || (await this.getCurrentUser());
    const args = ["service", verb];
    if (user) {
      args.push("--user", user);
    }

    return await this.executeHelper(args);
  }

  async saveConfig(config: Partial<CodeServerConfigData>, username?: string): Promise<CommandResult> {
    if (!this.isCockpitAvailable()) {
      return { status: "ok", message: "Mock config saved" };
    }

    const user = username || (await this.getCurrentUser());
    const args = ["save_config", "--data", JSON.stringify(config)];
    if (user) {
      args.push("--user", user);
    }

    return await this.executeHelper(args);
  }

  async install(username?: string): Promise<CommandResult> {
    if (!this.isCockpitAvailable()) {
      return { status: "ok", message: "Mock install complete" };
    }

    const user = username || (await this.getCurrentUser());
    const args = ["install"];
    if (user) {
      args.push("--user", user);
    }

    return await this.executeHelper(args);
  }
}

export const codeServerApi = new CodeServerClient();
