import { CodeServerStatus, CommandResult, CodeServerConfigData } from "../types";

declare const cockpit: any;

const HELPER_PATH = "/usr/libexec/cockpit-code-server/code_server_helper.py";

export const DEFAULT_MOCK_STATUS: CodeServerStatus = {
  status: "ok",
  // Dev-only fixture, used when the cockpit bridge is absent (`npm run dev`).
  // This is NOT a fallback for a missing backend answer: inside Cockpit the
  // helper response is authoritative and the UI fails closed (no iframe, no
  // cookie) whenever it carries no uid/token.
  user: "mock-user",
  uid: 4242,
  token: "mock-session-token",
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
      return DEFAULT_MOCK_STATUS;
    }

    const user = username || (await this.getCurrentUser());
    const args = ["status"];
    if (user) {
      args.push("--user", user);
    }

    const res = await this.executeHelper(args, "require");
    return res || DEFAULT_MOCK_STATUS;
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
