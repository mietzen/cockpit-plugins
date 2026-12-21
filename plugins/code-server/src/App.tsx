import React, { useState, useEffect, useCallback, useRef } from "react";
import "@patternfly/react-core/dist/styles/base.css";
import "@cockpit-plugins/common/src/styles/cockpit-theme.css";
import {
  Page,
  Alert,
  AlertGroup,
  AlertActionCloseButton,
  Spinner,
} from "@patternfly/react-core";
import { useCockpitTheme } from "@cockpit-plugins/common";

import { CodeServerStatus, SessionError, hasResolvedSession } from "./types";
import { codeServerApi, DEFAULT_MOCK_STATUS } from "./api/codeServerClient";
import { CodeServerIframe } from "./components/CodeServerIframe";
import { InstallPrompt } from "./components/InstallPrompt";
import { SessionUnavailable } from "./components/SessionUnavailable";

/** One-line detail for a failed or partial status refresh. */
const describeFailure = (
  detail?: { error?: string; code?: string } | string | null
): string => {
  if (typeof detail === "string") {
    return detail;
  }
  const parts = [detail?.error, detail?.code].filter(Boolean) as string[];
  return parts.length ? parts.join(" — ") : "The backend did not return a session user.";
};

export const App: React.FC = () => {
  useCockpitTheme();

  const [status, setStatus] = useState<CodeServerStatus>(DEFAULT_MOCK_STATUS);
  const [sessionError, setSessionError] = useState<SessionError | null>(null);
  const [refreshWarning, setRefreshWarning] = useState<string | null>(null);
  // Did this mount ever get a session we could actually render (uid + token)?
  // Only then may a later failure be treated as transient.
  const everResolved = useRef<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [initialLoaded, setInitialLoaded] = useState<boolean>(false);

  const [alerts, setAlerts] = useState<
    Array<{ id: string; variant: "success" | "danger" | "warning" | "info"; title: string; message?: string }>
  >([]);

  const addAlert = (
    variant: "success" | "danger" | "warning" | "info",
    title: string,
    message?: string
  ) => {
    const id = `alert-${Date.now()}-${Math.random()}`;
    setAlerts((prev) => [...prev, { id, variant, title, message }]);
    setTimeout(() => {
      setAlerts((prev) => prev.filter((a) => a.id !== id));
    }, 6000);
  };

  const loadStatus = useCallback(async (isSilent = false, autoStart = false) => {
    if (!isSilent) setIsLoading(true);
    try {
      let data = await codeServerApi.getStatus();
      if (autoStart && data?.binary?.installed && !data?.service?.active) {
        await codeServerApi.serviceAction("start");
        data = await codeServerApi.getStatus();
      }
      if (!hasResolvedSession(data)) {
        // No fallback uid, ever: guessing one (previously `data.uid ?? 1000`)
        // embedded ANOTHER USER's code-server, whose socket runs with
        // `auth: none`. A response without a session user never yields a cookie
        // or an iframe.
        //
        // loadStatus() also runs on focus/visibilitychange, so a failure after a
        // verified session must NOT tear down the editor the user is typing in
        // (that would lose unsaved state). Keep the mounted workbench and warn;
        // the fail-closed panel is reserved for the never-resolved case, which
        // is the cross-user protection.
        if (everResolved.current) {
          setRefreshWarning(describeFailure(data));
          return;
        }
        setSessionError({ error: data?.error, code: data?.code });
        return;
      }

      // Normal path — the helper named the session user, so cookie and URL keep
      // exactly the shape main uses (including Max-Age=604800).
      everResolved.current = true;
      document.cookie = `cs_token=${encodeURIComponent(data.token)}; path=/code-server/${data.uid}/; SameSite=Lax; Secure; Max-Age=604800`;
      setSessionError(null);
      setRefreshWarning(null);
      setStatus(data);
    } catch (err: any) {
      // Same rule for a thrown status call. Tearing the iframe down here would
      // kill a live workbench on a transient helper/network error, so a session
      // that was already verified stays mounted and only a warning appears.
      // Without any verified session there is no safe uid -> fail closed.
      const message = err?.message || String(err);
      if (everResolved.current) {
        setRefreshWarning(describeFailure(message));
      } else {
        setSessionError({ error: message });
        addAlert("danger", "Failed to load VS Code Server status", message);
      }
    } finally {
      setIsLoading(false);
      setInitialLoaded(true);
    }
  }, []);

  useEffect(() => {
    loadStatus(false, true);

    const handleRefresh = () => {
      loadStatus(true, false);
    };

    window.addEventListener("focus", handleRefresh);
    const handleVisibility = () => {
      if (document.visibilityState === "visible") {
        handleRefresh();
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      window.removeEventListener("focus", handleRefresh);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [loadStatus]);

  const handleServiceAction = async (action: "start" | "stop" | "restart") => {
    setIsLoading(true);
    try {
      const res = await codeServerApi.serviceAction(action);
      if (res.status === "error") {
        addAlert("danger", `Failed to ${action} service`, res.error);
      } else {
        addAlert("success", `Service ${action} succeeded`);
        await loadStatus(true);
      }
    } catch (err: any) {
      addAlert("danger", `Service ${action} error`, err.message || String(err));
    } finally {
      setIsLoading(false);
    }
  };

  const handleInstall = async () => {
    setIsLoading(true);
    try {
      const res = await codeServerApi.install();
      if (res.status === "error") {
        addAlert("danger", "Failed to install code-server", res.error);
      } else {
        addAlert("success", "code-server installed successfully");
        await loadStatus(false, true);
      }
    } catch (err: any) {
      addAlert("danger", "Installation error", err.message || String(err));
    } finally {
      setIsLoading(false);
    }
  };

  if (!initialLoaded) {
    return (
      <Page>
        <div style={{ display: "flex", justifyContent: "center", alignItems: "center", minHeight: "80vh" }}>
          <Spinner size="xl" aria-label="Loading VS Code Server plugin" />
        </div>
      </Page>
    );
  }

  return (
    <Page>
      <AlertGroup isToast isLiveRegion>
        {alerts.map((a) => (
          <Alert
            key={a.id}
            variant={a.variant}
            title={a.title}
            actionClose={
              <AlertActionCloseButton
                onClose={() => setAlerts((prev) => prev.filter((item) => item.id !== a.id))}
              />
            }
          >
            {a.message}
          </Alert>
        ))}
      </AlertGroup>

      {!sessionError && refreshWarning ? (
        // Transient refresh failure after a verified session: the workbench stays
        // mounted (src untouched) and this dismissible warning explains it.
        <Alert
          variant="warning"
          isInline
          title="Could not refresh the VS Code Server session — the running workbench was kept"
          actionClose={<AlertActionCloseButton onClose={() => setRefreshWarning(null)} />}
          style={{ marginBottom: "1rem" }}
        >
          {refreshWarning}
        </Alert>
      ) : null}

      {sessionError ? (
        // No session user -> no workbench. Rendering CodeServerIframe here is
        // exactly the bug: it would fall back to a guessed uid.
        <SessionUnavailable
          error={sessionError.error}
          code={sessionError.code}
          isLoading={isLoading}
          onRetry={() => loadStatus(false, true)}
        />
      ) : status.binary.installed ? (
        <CodeServerIframe
          status={status}
          isLoading={isLoading}
          onStartService={() => handleServiceAction("start")}
        />
      ) : (
        <InstallPrompt isLoading={isLoading} onInstall={handleInstall} />
      )}
    </Page>
  );
};
