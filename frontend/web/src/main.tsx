import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "@copilotkit/react-core/v2/styles.css";

import "@/app/globals.css";
import { AppRouter } from "@/router/app-router";

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <AppRouter />
  </StrictMode>,
);
