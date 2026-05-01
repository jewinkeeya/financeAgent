import { createI18nFormatters } from "@/i18n/formatters";
import type { LocaleCode } from "@/i18n/locales";

export type WorkItemPriority = "urgent" | "high" | "normal" | "low";

export type WorkItemObjectType =
  | "approval_ticket"
  | "invoice"
  | "report_artifact"
  | "team_task"
  | "transaction";

export type RequiredActionType =
  | "approve"
  | "choose_reconciliation"
  | "confirm_fields"
  | "review_warning"
  | "upload_missing_file";

export type WorkItem = {
  assignee: string;
  businessState: string;
  description: string;
  dueAt: string;
  id: string;
  objectId: string;
  objectType: WorkItemObjectType;
  priority: WorkItemPriority;
  requiredActionType: RequiredActionType;
  sourceChannel: "desktop" | "teams" | "web";
  taskState: "completed" | "processing" | "requires_user_action";
  title: string;
};

export type MainChatViewModel = {
  agentContext: {
    boundaries: string[];
    currentArtifacts: {
      latestReportId?: string;
      latestReportPeriod?: string;
      pendingInvoiceIds: string[];
      reviewTransactionIds: string[];
    };
    workspace: {
      openWorkItems: null | number;
      pendingApprovals: null | number;
      reportWarnings: null | number;
    };
  };
  currentUser: {
    displayName: string;
  };
  locale: LocaleCode;
  suggestions: Array<{
    href: string;
    label: string;
    message: string;
  }>;
  welcomeMessage: string;
};

export function getWorkItemRoute(item: WorkItem): string {
  switch (item.objectType) {
    case "approval_ticket":
      return `/app/approvals/${item.objectId}`;
    case "invoice":
      return `/app/artifacts/invoices/${item.objectId}`;
    case "report_artifact":
      return `/app/artifacts/reports/${item.objectId}`;
    case "team_task":
      return `/teams/tasks/${item.objectId}`;
    case "transaction":
      return `/app/artifacts/transactions/${item.objectId}`;
  }
}

export function formatDueDate(value: string, locale: LocaleCode) {
  // AI 编辑注释：共享的任务 due date 格式化从历史临时模块抽离后，
  // 继续统一走项目的 i18n formatter，避免组件各自手写日期口径。
  return createI18nFormatters(locale).dueDate(value);
}
