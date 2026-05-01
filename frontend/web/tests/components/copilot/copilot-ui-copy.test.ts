import { describe, expect, it } from "vitest";

import { getCopilotUiCopy } from "../../../src/components/copilot/copilot-ui-copy";

describe("copilot ui copy", () => {
  it("returns locale-specific composer labels", () => {
    expect(getCopilotUiCopy("en-US").labels.chatInputPlaceholder).toBe("Type a message...");
    expect(getCopilotUiCopy("fr-FR").labels.chatInputPlaceholder).toBe("Tapez un message...");

    expect(getCopilotUiCopy("fr-FR").composer.sendLabel).toBe("Envoyer le message");
    expect(getCopilotUiCopy("es-ES").composer.openFileLabel).toBe("Open file");
  });
});
