import type { CopilotChatViewProps } from "@copilotkit/react-core/v2";

import type { MainChatViewModel } from "@/lib/workspace-runtime";

export type MainChatQuickAction = NonNullable<
  CopilotChatViewProps["suggestions"]
>[number];

/**
 * Converts the Keeya-owned main chat view model into composer quick actions.
 * These actions are stable entry points and are intentionally independent from
 * CopilotKit's runtime suggestion lifecycle.
 */
export function buildMainChatQuickActions(
  suggestions: MainChatViewModel["suggestions"],
): MainChatQuickAction[] {
  return suggestions.map((suggestion) => ({
    isLoading: false,
    message: suggestion.message,
    title: suggestion.label,
  }));
}
