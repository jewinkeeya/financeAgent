export const errorsMessagesEn = {
    checkingSession: "Checking your session...",
    noPermission: {
      backToDashboard: "Back to dashboard",
      currentRoleLabel: "Current role",
      description:
        "Your session is valid, but the current account does not include the action or package required for this page.",
      eyebrow: "No permission",
      requiredAllActionsLabel: "Required actions (all)",
      requiredAnyActionsLabel: "Required actions (any one)",
      requiredRolesLabel: "Required role",
      roleLabels: {
        department_head: "Department Head",
        employee: "Employee",
        finance: "Finance",
        owner: "Boss",
        system: "System",
      },
      title: "This workspace area is not available for your role.",
    },
    teamsAccessDenied: {
      description:
        "This Teams account is not linked to a synced Keeya member. Ask your workspace owner to sync the member first, then reopen the tab.",
      eyebrow: "Teams access blocked",
      title: "This Teams user cannot enter the Keeya personal tab.",
    },
    teamsAuthUnavailable: {
      description:
        "Keeya could not finish Teams sign-in inside this tab. Reopen the Teams tab and complete any Microsoft consent prompt. If the issue continues, ask your administrator to confirm the Teams SSO app is approved for your organization.",
      diagnosticLabel: "Diagnostic: {detail}",
      eyebrow: "Teams sign-in unavailable",
      title: "This Teams tab could not restore your workspace session.",
    },
    notFound: {
      backToIndex: "Back to route index",
      eyebrow: "Not found",
      title: "This page is not part of the current workspace.",
    },
  } as const;
