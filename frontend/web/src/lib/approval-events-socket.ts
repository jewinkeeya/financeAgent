import { buildApiUrl, readStoredSessionId } from "@/lib/api-client";

const APPROVAL_EVENTS_PATH = "/api/approvals/events";
const APPROVAL_EVENTS_ENABLED = isEnabledEnvValue(
  import.meta.env.VITE_KEEYA_APPROVAL_EVENTS_ENABLED,
);
const OPEN_DEBOUNCE_MS = 120;
const CLOSE_DEBOUNCE_MS = 500;
const RECONNECT_DELAY_MS = 1500;

export type ApprovalMaterialUpdatedEvent = {
  changeSummary: string;
  ticketId: string;
  ticketVersion: number;
  updatedAt: string;
  updatedBy: string;
};

type ApprovalMaterialUpdatedHandler = (event: ApprovalMaterialUpdatedEvent) => void;

let approvalEventsSocket: WebSocket | null = null;
let activeSessionId: string | null = null;
let closeTimer: number | null = null;
let openTimer: number | null = null;
let reconnectTimer: number | null = null;
let shouldKeepConnectionOpen = false;

const handlersByTicketId = new Map<string, Set<ApprovalMaterialUpdatedHandler>>();
const subscribedTicketIds = new Set<string>();

export function startApprovalEventsSocket(sessionId: string | null = readStoredSessionId()) {
  if (typeof window === "undefined") {
    return;
  }
  if (!APPROVAL_EVENTS_ENABLED) {
    // 当前阶段审批详情首屏性能优先，默认不主动建立实时通道。
    // 需要恢复实时材料提醒时，只要把 Vite 环境变量打开并重启前端服务。
    closeApprovalEventsSocket();
    return;
  }
  if (!sessionId) {
    stopApprovalEventsSocket();
    return;
  }

  shouldKeepConnectionOpen = true;
  const isSameSession = activeSessionId === sessionId;
  activeSessionId = sessionId;
  clearCloseTimer();
  if (
    isSameSession
    && approvalEventsSocket
    && approvalEventsSocket.readyState !== WebSocket.CLOSING
    && approvalEventsSocket.readyState !== WebSocket.CLOSED
  ) {
    return;
  }

  if (approvalEventsSocket) {
    closeApprovalEventsSocket();
  }
  scheduleSocketOpen(sessionId);
}

export function stopApprovalEventsSocket() {
  shouldKeepConnectionOpen = false;
  activeSessionId = null;
  clearOpenTimer();
  clearReconnectTimer();
  if (!readStoredSessionId()) {
    closeApprovalEventsSocket();
    return;
  }
  scheduleSocketClose();
}

export function subscribeApprovalMaterialUpdates(
  ticketId: string,
  handler: ApprovalMaterialUpdatedHandler,
) {
  if (!APPROVAL_EVENTS_ENABLED) {
    return () => undefined;
  }
  const normalizedTicketId = ticketId.trim();
  if (!normalizedTicketId) {
    return () => undefined;
  }

  const handlers = handlersByTicketId.get(normalizedTicketId) ?? new Set();
  handlers.add(handler);
  handlersByTicketId.set(normalizedTicketId, handlers);

  // 页面只登记“我关心哪张审批单”；真正连接由全局单例统一维护。
  // 如果连接正在建立中，onopen 会补发当前所有订阅，避免详情页自己重连。
  startApprovalEventsSocket();
  sendSubscribeIfReady(normalizedTicketId);

  return () => {
    const currentHandlers = handlersByTicketId.get(normalizedTicketId);
    if (!currentHandlers) {
      return;
    }
    currentHandlers.delete(handler);
    if (currentHandlers.size > 0) {
      return;
    }
    handlersByTicketId.delete(normalizedTicketId);
    sendUnsubscribeIfReady(normalizedTicketId);
  };
}

function openApprovalEventsSocket(sessionId: string) {
  clearCloseTimer();
  clearOpenTimer();
  if (!shouldKeepConnectionOpen || activeSessionId !== sessionId) {
    return;
  }
  const websocket = new WebSocket(buildApprovalEventsWebSocketUrl(sessionId));
  approvalEventsSocket = websocket;

  websocket.onopen = () => {
    subscribedTicketIds.clear();
    for (const ticketId of handlersByTicketId.keys()) {
      sendSubscribeIfReady(ticketId);
    }
  };

  websocket.onmessage = (message) => {
    const materialUpdatedEvent = parseMaterialUpdatedEvent(message.data);
    if (!materialUpdatedEvent) {
      return;
    }
    for (const handler of handlersByTicketId.get(materialUpdatedEvent.ticketId) ?? []) {
      handler(materialUpdatedEvent);
    }
  };

  websocket.onclose = () => {
    if (approvalEventsSocket === websocket) {
      approvalEventsSocket = null;
      subscribedTicketIds.clear();
    }
    if (shouldKeepConnectionOpen && activeSessionId === sessionId) {
      scheduleReconnect();
    }
  };

  websocket.onerror = () => {
    // 浏览器会随后触发 onclose；这里不主动抛错，避免实时提醒通道影响详情页读取。
    websocket.close();
  };
}

function scheduleSocketOpen(sessionId: string) {
  if (openTimer !== null) {
    window.clearTimeout(openTimer);
  }
  // Vite development + React Strict Mode 会在 effect 首次执行后立刻 cleanup，
  // 再重新执行一次。延迟建连可以让这次“探测式挂载”只取消 timer，不真的触发
  // WebSocket 升级，从源头减少 Vite ws proxy 的 EPIPE 噪声。
  openTimer = window.setTimeout(() => {
    openTimer = null;
    openApprovalEventsSocket(sessionId);
  }, OPEN_DEBOUNCE_MS);
}

function scheduleSocketClose() {
  if (closeTimer !== null) {
    return;
  }
  // 关闭也保留一个很短的缓冲：如果是 Strict Mode 重放，下一次 start 会取消关闭；
  // 如果是真退出或离开工作区，500ms 后仍会正常断开连接。
  closeTimer = window.setTimeout(() => {
    closeTimer = null;
    closeApprovalEventsSocket();
  }, CLOSE_DEBOUNCE_MS);
}

function closeApprovalEventsSocket() {
  clearCloseTimer();
  clearOpenTimer();
  if (!approvalEventsSocket) {
    subscribedTicketIds.clear();
    return;
  }
  const websocket = approvalEventsSocket;
  approvalEventsSocket = null;
  websocket.onopen = null;
  websocket.onmessage = null;
  websocket.onclose = null;
  websocket.onerror = null;
  subscribedTicketIds.clear();
  websocket.close();
}

function scheduleReconnect() {
  if (reconnectTimer !== null) {
    return;
  }
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    if (!shouldKeepConnectionOpen || activeSessionId !== readStoredSessionId()) {
      return;
    }
    startApprovalEventsSocket(activeSessionId);
  }, RECONNECT_DELAY_MS);
}

function clearReconnectTimer() {
  if (reconnectTimer === null) {
    return;
  }
  window.clearTimeout(reconnectTimer);
  reconnectTimer = null;
}

function clearOpenTimer() {
  if (openTimer === null) {
    return;
  }
  window.clearTimeout(openTimer);
  openTimer = null;
}

function clearCloseTimer() {
  if (closeTimer === null) {
    return;
  }
  window.clearTimeout(closeTimer);
  closeTimer = null;
}

function sendSubscribeIfReady(ticketId: string) {
  if (!isSocketOpen() || subscribedTicketIds.has(ticketId)) {
    return;
  }
  if (sendJsonMessage({ type: "approval.subscribe", ticket_id: ticketId })) {
    subscribedTicketIds.add(ticketId);
  }
}

function sendUnsubscribeIfReady(ticketId: string) {
  if (!isSocketOpen() || !subscribedTicketIds.has(ticketId)) {
    return;
  }
  sendJsonMessage({ type: "approval.unsubscribe", ticket_id: ticketId });
  subscribedTicketIds.delete(ticketId);
}

function isSocketOpen() {
  return approvalEventsSocket?.readyState === WebSocket.OPEN;
}

function sendJsonMessage(payload: Record<string, string>) {
  try {
    approvalEventsSocket?.send(JSON.stringify(payload));
    return true;
  } catch {
    closeApprovalEventsSocket();
    return false;
  }
}

function buildApprovalEventsWebSocketUrl(sessionId: string) {
  const httpUrl = new URL(buildApiUrl(APPROVAL_EVENTS_PATH), window.location.href);
  httpUrl.protocol = httpUrl.protocol === "https:" ? "wss:" : "ws:";
  httpUrl.searchParams.set("session_id", sessionId);
  return httpUrl.toString();
}

function parseMaterialUpdatedEvent(data: unknown): ApprovalMaterialUpdatedEvent | null {
  if (typeof data !== "string") {
    return null;
  }
  let payload: Record<string, unknown>;
  try {
    const parsed = JSON.parse(data);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return null;
    }
    payload = parsed as Record<string, unknown>;
  } catch {
    return null;
  }

  if (payload.event_type !== "approval.material_updated") {
    return null;
  }
  const ticketId = readNonEmptyString(payload.ticket_id);
  const ticketVersion = readFiniteNumber(payload.ticket_version);
  if (!ticketId || ticketVersion === null) {
    return null;
  }

  return {
    changeSummary: readNonEmptyString(payload.change_summary) ?? "",
    ticketId,
    ticketVersion,
    updatedAt: readNonEmptyString(payload.updated_at) ?? "",
    updatedBy: readNonEmptyString(payload.updated_by) ?? "",
  };
}

function readNonEmptyString(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const text = value.trim();
  return text || null;
}

function readFiniteNumber(value: unknown) {
  const numberValue = typeof value === "number" ? value : Number(value);
  return Number.isFinite(numberValue) ? numberValue : null;
}

function isEnabledEnvValue(value: unknown) {
  return value === "1" || value === "true";
}
