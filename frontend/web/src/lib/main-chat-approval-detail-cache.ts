import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";

import { ApiError } from "@/lib/api-client";
import { fetchApprovalDetail } from "@/lib/approval-api";

const NEGATIVE_CACHE_TTL_MS = 30_000;

type CacheEntry = {
  expiresAt: number;
  promise: Promise<ApprovalTicketDetailResponseContract | null>;
};

const inFlightOrNegativeCache = new Map<string, CacheEntry>();

export function clearMainChatApprovalDetailCache() {
  inFlightOrNegativeCache.clear();
}

export async function resolveMainChatApprovalDetail(ticketId: string) {
  const now = Date.now();
  const cached = inFlightOrNegativeCache.get(ticketId);
  if (cached && cached.expiresAt > now) {
    return cached.promise;
  }
  if (cached) {
    inFlightOrNegativeCache.delete(ticketId);
  }

  // AI 编辑注释：Main Chat 历史页会同时挂载多张旧审批卡，且同一 ticket
  // 可能在历史里重复出现。这里做 Main Chat 局部 in-flight 去重和短期 403/404
  // negative cache，避免滚动历史时把失效审批单反复打到详情 API。
  const request = fetchApprovalDetail(ticketId)
    .then((detail) => detail)
    .catch((error: unknown) => {
      if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
        return null;
      }
      throw error;
    })
    .finally(() => {
      const current = inFlightOrNegativeCache.get(ticketId);
      if (current?.promise === request && current.expiresAt === Number.POSITIVE_INFINITY) {
        inFlightOrNegativeCache.delete(ticketId);
      }
    });

  inFlightOrNegativeCache.set(ticketId, {
    expiresAt: Number.POSITIVE_INFINITY,
    promise: request,
  });

  void request.then(
    (detail) => {
      if (detail !== null) {
        return;
      }
      inFlightOrNegativeCache.set(ticketId, {
        expiresAt: Date.now() + NEGATIVE_CACHE_TTL_MS,
        promise: Promise.resolve(null),
      });
    },
    () => undefined,
  );

  return request;
}
