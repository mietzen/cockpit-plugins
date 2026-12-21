import React from "react";
import {
  Alert,
  Button,
  EmptyState,
  EmptyStateBody,
  EmptyStateFooter,
  EmptyStateHeader,
  EmptyStateIcon,
} from "@patternfly/react-core";
import { ExclamationTriangleIcon, RedoIcon } from "@patternfly/react-icons";

export interface SessionUnavailableProps {
  /** Backend `error` text or the thrown error message, when there is one. */
  error?: string;
  /** Backend `code`, e.g. "user-unresolved". */
  code?: string;
  isLoading: boolean;
  onRetry: () => void;
}

/**
 * Fail-closed state: the backend did not tell us which account this workbench
 * belongs to. We render this instead of the iframe so no guessed (i.e. another
 * user's) instance is ever loaded.
 */
export const SessionUnavailable: React.FC<SessionUnavailableProps> = ({
  error,
  code,
  isLoading,
  onRetry,
}) => {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "1.5rem",
        alignItems: "center",
        justifyContent: "center",
        minHeight: "80vh",
        padding: "1.5rem",
      }}
    >
      <div style={{ width: "100%", maxWidth: "54rem" }}>
        <Alert variant="danger" isInline title="Failed to load VS Code Server status">
          <p>
            The backend did not return a session user, so no workbench was loaded.
            {code === "user-unresolved" ? " The account for this Cockpit session could not be resolved." : null}
          </p>
          {error ? (
            <p>
              <strong>Backend error:</strong> <code>{error}</code>
            </p>
          ) : null}
          {code ? (
            <p>
              <strong>Code:</strong> <code>{code}</code>
            </p>
          ) : null}
          <p>
            Check the plugin and service logs (<code>journalctl -u cockpit</code>,{" "}
            <code>journalctl -u code-server@&lt;user&gt;</code>), then retry.
          </p>
        </Alert>
      </div>

      <EmptyState>
        <EmptyStateHeader
          titleText="Could not determine the VS Code Server instance"
          headingLevel="h2"
          icon={<EmptyStateIcon icon={ExclamationTriangleIcon} />}
        />
        <EmptyStateBody>
          The backend did not return a session user. Guessing one would load another
          user's VS Code Server, so nothing was loaded here.
          <br />
          Sign in again to refresh your Cockpit session, or check the plugin/service logs
          if the problem persists.
        </EmptyStateBody>
        <EmptyStateFooter>
          <Button
            variant="primary"
            icon={<RedoIcon />}
            onClick={onRetry}
            isLoading={isLoading}
            isDisabled={isLoading}
          >
            Retry
          </Button>
        </EmptyStateFooter>
      </EmptyState>
    </div>
  );
};
