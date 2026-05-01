import type { AppRole } from "@keeya/contracts";

const APPROVAL_DETAIL_BASE_PATH = "/app/approvals";
const APPROVAL_DRAFT_STATUS = "draft";

export function buildApprovalDetailHref(
  ticketId: string | null | undefined,
  role?: AppRole | string | null,
  status?: string | null,
  basePath = APPROVAL_DETAIL_BASE_PATH,
) {
  const normalizedTicketId = ticketId?.trim();
  if (!normalizedTicketId) {
    return undefined;
  }
  // 审批单身份仍只来自 ticket id；草稿语义由 status 转成路径片段，
  // Web 与 Teams 只替换 basePath，不把运行入口或状态混进主键。
  const rolePath = role ? `/${encodeURIComponent(role)}` : "";
  const draftPath = status === APPROVAL_DRAFT_STATUS ? "/draft" : "";
  return `${basePath}${rolePath}${draftPath}/${encodeURIComponent(normalizedTicketId)}`;
}
