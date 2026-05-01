import type { AppMessages } from "../messages-types";
import { approvalMessagesFr } from "./fr/approval";
import { approvalsListMessagesFr } from "./fr/approvals-list";
import { artifactsMessagesFr } from "./fr/artifacts";
import { authMessagesFr } from "./fr/auth";
import { commonMessagesFr } from "./fr/common";
import { dashboardMessagesFr } from "./fr/dashboard";
import { errorsMessagesFr } from "./fr/errors";
import { invoiceCheckerReasonMessagesFr } from "./invoice-checker-reason";
import { mainChatMessagesFr } from "./fr/main-chat";
import { navigationMessagesFr } from "./fr/navigation";
import { pendingMessagesFr } from "./fr/pending";
import { routesMessagesFr } from "./fr/routes";
import { settingsMessagesFr } from "./fr/settings";
import { taskDetailMessagesFr } from "./fr/task-detail";
import { teamsMessagesFr } from "./fr/teams";
import { workspaceMessagesFr } from "./fr/workspace";

const frMessages = {
  auth: authMessagesFr,
  common: commonMessagesFr,
  navigation: navigationMessagesFr,
  workspace: workspaceMessagesFr,
  mainChat: mainChatMessagesFr,
  invoice_checker_reason: invoiceCheckerReasonMessagesFr,
  dashboard: dashboardMessagesFr,
  pending: pendingMessagesFr,
  approvalsList: approvalsListMessagesFr,
  taskDetail: taskDetailMessagesFr,
  approval: approvalMessagesFr,
  artifacts: artifactsMessagesFr,
  teams: teamsMessagesFr,
  routes: routesMessagesFr,
  errors: errorsMessagesFr,
  settings: settingsMessagesFr,
} satisfies AppMessages;

export default frMessages;
