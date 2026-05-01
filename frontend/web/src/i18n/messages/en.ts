import type { AppMessages } from "../messages-types";
import { approvalMessagesEn } from "./en/approval";
import { approvalsListMessagesEn } from "./en/approvals-list";
import { artifactsMessagesEn } from "./en/artifacts";
import { authMessagesEn } from "./en/auth";
import { commonMessagesEn } from "./en/common";
import { dashboardMessagesEn } from "./en/dashboard";
import { errorsMessagesEn } from "./en/errors";
import { invoiceCheckerReasonMessagesEn } from "./invoice-checker-reason";
import { mainChatMessagesEn } from "./en/main-chat";
import { navigationMessagesEn } from "./en/navigation";
import { pendingMessagesEn } from "./en/pending";
import { routesMessagesEn } from "./en/routes";
import { settingsMessagesEn } from "./en/settings";
import { taskDetailMessagesEn } from "./en/task-detail";
import { teamsMessagesEn } from "./en/teams";
import { workspaceMessagesEn } from "./en/workspace";

const enMessages = {
  auth: authMessagesEn,
  common: commonMessagesEn,
  navigation: navigationMessagesEn,
  workspace: workspaceMessagesEn,
  mainChat: mainChatMessagesEn,
  invoice_checker_reason: invoiceCheckerReasonMessagesEn,
  dashboard: dashboardMessagesEn,
  pending: pendingMessagesEn,
  approvalsList: approvalsListMessagesEn,
  taskDetail: taskDetailMessagesEn,
  approval: approvalMessagesEn,
  artifacts: artifactsMessagesEn,
  teams: teamsMessagesEn,
  routes: routesMessagesEn,
  errors: errorsMessagesEn,
  settings: settingsMessagesEn,
} satisfies AppMessages;

export default enMessages;
