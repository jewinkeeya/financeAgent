export type InvoiceDetailBackLinkSource = "approvals" | "invoices" | "transactions";

export type InvoiceDetailRouteSource =
  | { kind: "approvals"; returnTo: string }
  | { kind: "transactions"; returnTo: string };

export type InvoiceDetailBackLink = {
  href: string;
  source: InvoiceDetailBackLinkSource;
};

const INVOICE_DETAIL_DEFAULT_BACK_HREF = "/app/artifacts/invoices";
const INVOICE_DETAIL_APPROVAL_TICKET_QUERY_PARAM = "approval_ticket_id";
const INVOICE_DETAIL_SOURCE_QUERY_PARAM = "source";
const INVOICE_DETAIL_RETURN_TO_QUERY_PARAM = "return_to";
const INTERNAL_ORIGIN = "https://keeya.local";
// 发票详情只允许回到本项目内的审批详情入口；Web 和 Teams 共用同一张审批单，
// 因此 return_to 可以是两个 surface，但仍必须匹配 approvals detail 白名单。
const APPROVAL_RETURN_PATH_PATTERN =
  /^\/(?:app|teams)\/approvals\/(?:[^/?#]+\/)?(?:draft\/)?[^/?#]+$/;
const APPROVAL_RETURN_TICKET_PATTERN =
  /^\/(?:app|teams)\/approvals\/(?:[^/?#]+\/)?(?:draft\/)?([^/?#]+)$/;

export function buildInvoiceDetailRoute(
  invoiceId: string,
  source?: InvoiceDetailRouteSource,
) {
  const basePath = `/app/artifacts/invoices/${encodeURIComponent(invoiceId)}`;
  if (!source) {
    return basePath;
  }

  // AI 编辑注释：发票详情现在既会从发票列表进入，也会从审批/流水详情的“证据对象”入口进入。
  // 这里统一把允许回跳的来源路由编码到 query string，避免每个上游页面各自手写
  // `?source=...&return_to=...` 规则后再次出现一处漏带来源、一处参数名不一致的问题。
  const normalizedReturnTo = normalizeAllowedReturnTo(source.kind, source.returnTo);
  if (!normalizedReturnTo) {
    return basePath;
  }

  const params = new URLSearchParams();
  params.set(INVOICE_DETAIL_SOURCE_QUERY_PARAM, source.kind);
  params.set(INVOICE_DETAIL_RETURN_TO_QUERY_PARAM, normalizedReturnTo);
  if (source.kind === "approvals") {
    const approvalTicketId = readApprovalTicketIdFromReturnTo(normalizedReturnTo);
    if (approvalTicketId) {
      // 审批来源需要把 ticket id 明确带给发票详情 API，后端据此校验
      // “当前用户可见的审批单”与“当前发票”之间的证据绑定关系。
      params.set(INVOICE_DETAIL_APPROVAL_TICKET_QUERY_PARAM, approvalTicketId);
    }
  }

  return `${basePath}?${params.toString()}`;
}

export function resolveInvoiceDetailBackLink(searchParams: URLSearchParams): InvoiceDetailBackLink {
  const source = readInvoiceDetailBackSource(searchParams.get(INVOICE_DETAIL_SOURCE_QUERY_PARAM));
  if (!source) {
    return {
      href: INVOICE_DETAIL_DEFAULT_BACK_HREF,
      source: "invoices",
    };
  }

  // AI 编辑注释：详情页不能盲信 URL 里的任意 `return_to`，否则既会把用户带到错误对象，
  // 也可能把内部返回入口变成任意跳转。这里按来源类型做白名单校验，只接受仓库当前
  // 已实现的审批详情/流水详情路由；不合法时统一退回发票列表。
  const normalizedReturnTo = normalizeAllowedReturnTo(
    source,
    searchParams.get(INVOICE_DETAIL_RETURN_TO_QUERY_PARAM),
  );
  if (!normalizedReturnTo) {
    return {
      href: INVOICE_DETAIL_DEFAULT_BACK_HREF,
      source: "invoices",
    };
  }

  return {
    href: normalizedReturnTo,
    source,
  };
}

export function readInvoiceDetailApprovalTicketId(searchParams: URLSearchParams) {
  return normalizeApprovalTicketId(searchParams.get(INVOICE_DETAIL_APPROVAL_TICKET_QUERY_PARAM));
}

export function isApprovalOriginInvoiceDetailRoute(searchParams: URLSearchParams) {
  if (searchParams.get(INVOICE_DETAIL_SOURCE_QUERY_PARAM) !== "approvals") {
    return false;
  }
  if (!readInvoiceDetailApprovalTicketId(searchParams)) {
    return false;
  }
  return Boolean(
    normalizeAllowedReturnTo(
      "approvals",
      searchParams.get(INVOICE_DETAIL_RETURN_TO_QUERY_PARAM),
    ),
  );
}

function readInvoiceDetailBackSource(
  value: string | null,
): Exclude<InvoiceDetailBackLinkSource, "invoices"> | undefined {
  if (value === "approvals" || value === "transactions") {
    return value;
  }
  return undefined;
}

function normalizeAllowedReturnTo(
  source: Exclude<InvoiceDetailBackLinkSource, "invoices">,
  rawValue: string | null | undefined,
) {
  if (!rawValue || !rawValue.startsWith("/")) {
    return null;
  }

  const parsed = new URL(rawValue, INTERNAL_ORIGIN);
  const normalizedHref = `${parsed.pathname}${parsed.search}`;

  if (source === "approvals" && APPROVAL_RETURN_PATH_PATTERN.test(parsed.pathname)) {
    return normalizedHref;
  }

  if (source === "transactions" && /^\/app\/artifacts\/transactions\/[^/?#]+$/.test(parsed.pathname)) {
    return normalizedHref;
  }

  return null;
}

function readApprovalTicketIdFromReturnTo(returnTo: string) {
  const parsed = new URL(returnTo, INTERNAL_ORIGIN);
  const match = APPROVAL_RETURN_TICKET_PATTERN.exec(parsed.pathname);
  if (!match) {
    return null;
  }
  return normalizeApprovalTicketId(decodeURIComponent(match[1]));
}

function normalizeApprovalTicketId(value: string | null) {
  if (!value) {
    return null;
  }
  const normalized = value.trim();
  return normalized || null;
}
