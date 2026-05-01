import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import {
  applyTeamsThemeToDocument,
  connectTeamsHost,
  createBrowserTeamsHostContext,
  readTeamsHostBootstrap,
} from "@/lib/teams-host";

type TeamsShellProps = {
  children: ReactNode;
};

export function TeamsShell({ children }: TeamsShellProps) {
  const [hostContext, setHostContext] = useState(() => {
    if (typeof window === "undefined") {
      return null;
    }

    return createBrowserTeamsHostContext(
      readTeamsHostBootstrap(new URLSearchParams(window.location.search)),
    );
  });

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }

    const bootstrap = readTeamsHostBootstrap(new URLSearchParams(window.location.search));
    const browserContext = createBrowserTeamsHostContext(bootstrap);

    setHostContext(browserContext);
    applyTeamsThemeToDocument(browserContext.theme, document);

    void connectTeamsHost(bootstrap, {
      onContext(nextContext) {
        setHostContext(nextContext);
        applyTeamsThemeToDocument(nextContext.theme, document);
      },
      onUnavailable() {
        setHostContext((currentContext) => ({
          ...(currentContext ?? browserContext),
          status: bootstrap.isTeamsHostHint ? "bootstrap_only" : "sdk_unavailable",
        }));
      },
    });
  }, []);

  return (
    <main
      className="min-h-screen text-[color:var(--ink)]"
      data-teams-host-status={hostContext?.status ?? "browser"}
    >
      {children}
    </main>
  );
}
