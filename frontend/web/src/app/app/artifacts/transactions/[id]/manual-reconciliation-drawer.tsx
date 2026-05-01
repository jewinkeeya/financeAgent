"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "@iconify/react/dist/offline";
import plus from "@iconify-icons/lucide/plus";
import trash2 from "@iconify-icons/lucide/trash-2";
import x from "@iconify-icons/lucide/x";
import { Button } from "@keeya/ui";
import type {
  AllocationDirection,
  ManualReconciliationAllocationCandidateContract,
  ManualReconciliationAllocationResponseContract,
  ManualReconciliationVoucherLineContract,
  PcgCategoryListItemContract,
  ReconciliationAllocationContract,
} from "@keeya/contracts";

import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import type { LocaleCode } from "@/i18n/locales";
import { ApiError } from "@/lib/api-client";
import { fetchTransactionAllocationDraft, submitTransactionAllocations, type TransactionDetailRecord } from "@/lib/transactions-api";
import { formatTransactionAmount, formatTransactionDate } from "@/lib/transactions-display";

type ManualReconciliationDrawerProps = {
  open: boolean;
  pcgCatalog: PcgCategoryListItemContract[];
  transaction: TransactionDetailRecord;
  onClose: () => void;
  onSaved: (response: ManualReconciliationAllocationResponseContract) => void;
};

type DraftLine = {
  id: string;
  candidateKey: string;
  approvalTicketId: string;
  sourceLineId: string;
  invoiceId: string | null;
  sourceFileId: string | null;
  pcgCode: string;
  applyPcgToFuture: boolean;
  amountValue: string;
  currency: string;
};

type CandidateOption = {
  key: string;
  approval_ticket_id: string;
  source_line_id: string;
  invoice_id: string | null;
  source_file_id: string | null;
  amount_minor: number | null;
  currency: string;
  suggested_pcg_code: string | null;
  label: string;
  meta: string;
};

const FIELD_LABEL_CLASS_NAME = "text-[12px] font-extrabold uppercase tracking-normal text-[color:var(--muted)]";
const FIELD_INPUT_CLASS_NAME =
  "mt-2 min-h-10 w-full rounded-control border border-[color:var(--line)] bg-white px-3 text-[14px] font-semibold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] focus:ring-2 focus:ring-[color:var(--accent)]/20";
const WORKBENCH_PANEL_CLASS_NAME =
  "absolute left-1/2 top-1/2 flex w-[min(1180px,calc(100vw-32px))] max-h-[calc(100vh-32px)] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-[8px] border border-[color:var(--line)] bg-[color:var(--page)] shadow-[0_30px_80px_rgba(15,23,42,0.24)]";
const LINE_ROW_CLASS_NAME = "rounded-[8px] border border-[color:var(--line)] bg-white px-3 py-3";
const LINE_GRID_CLASS_NAME =
  "grid gap-3 lg:grid-cols-[minmax(280px,1.4fr)_minmax(240px,1fr)_160px_44px] lg:items-end";

export function ManualReconciliationDrawer({
  open,
  pcgCatalog,
  transaction,
  onClose,
  onSaved,
}: ManualReconciliationDrawerProps) {
  const locale = useLocale();
  const t = useTranslations("artifacts.transactions");
  const tRules = useTranslations("settings.rulesDrawer");
  const [mounted, setMounted] = useState(false);
  const [existingLines, setExistingLines] = useState<ReconciliationAllocationContract[]>([]);
  const [candidates, setCandidates] = useState<ManualReconciliationAllocationCandidateContract[]>([]);
  const [lines, setLines] = useState<DraftLine[]>([]);
  const [reasoning, setReasoning] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [draftReloadKey, setDraftReloadKey] = useState(0);
  const preserveNextDraftLoadErrorRef = useRef(false);
  const titleId = "manual-reconciliation-workbench-title";
  const descriptionId = "manual-reconciliation-workbench-description";

  useEffect(() => {
    // AI 编辑注释：人工对账工作台通过 portal 挂到 body，避免被详情页滚动容器裁切；
    // 首次客户端挂载前不访问 document，保证 Vite CSR 和测试环境都不会在 hydration 前读 DOM。
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!open) {
      return;
    }

    let active = true;
    async function loadDraft() {
      // AI 编辑注释：工作台每次打开都重新读取 draft，确保候选审批单的“已审批且未确认对账”
      // 过滤结果来自后端当前 allocation truth，而不是复用详情页上一次的页面缓存。
      // 409 后的重读仍要保留后端冲突提示，因此只有普通加载才主动清空 error。
      const preserveExistingError = preserveNextDraftLoadErrorRef.current;
      preserveNextDraftLoadErrorRef.current = false;
      setIsLoading(true);
      if (!preserveExistingError) {
        setError(null);
      }
      try {
        const draft = await fetchTransactionAllocationDraft(transaction.id);
        if (!active) {
          return;
        }
        setExistingLines(draft.existing_lines);
        setCandidates(draft.candidates);
        setLines(buildInitialLines(draft.existing_lines, transaction));
        setReasoning("");
      } catch (loadError) {
        if (!active) {
          return;
        }
        setError(getErrorMessage(loadError, t("emptyList")));
        setExistingLines([]);
        setCandidates([]);
        setLines([createEmptyLine(transaction)]);
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadDraft();
    return () => {
      active = false;
    };
  }, [draftReloadKey, open, t, transaction]);

  useEffect(() => {
    if (!open) {
      return;
    }

    // AI 编辑注释：宽工作台打开时锁住底层交易详情页滚动，并保留 Esc 关闭能力；
    // 这里只影响前端交互层，不改任何 allocation 业务状态，保存仍必须走后端正式接口。
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [onClose, open]);

  const candidateOptions = useMemo(
    () => buildCandidateOptions(candidates, existingLines, locale),
    [candidates, existingLines, locale],
  );
  const pcgOptions = useMemo(
    () => pcgCatalog.filter((category) => category.allow_manual_classification),
    [pcgCatalog],
  );
  const hadExistingLines = existingLines.length > 0;
  const hasSubmittedLines = lines.length > 0;
  const selectedCandidateKeys = new Set(lines.map((line) => line.candidateKey).filter(Boolean));
  const submittedLinesAreValid = lines.every(
    (line) => line.approvalTicketId && line.pcgCode && amountInputToMinor(line.amountValue) > 0,
  );
  const canSave =
    !isLoading
    && !isSaving
    && ((hasSubmittedLines && submittedLinesAreValid) || (hadExistingLines && !hasSubmittedLines));

  function onAddLine() {
    setLines((currentLines) => [...currentLines, createEmptyLine(transaction)]);
  }

  function onRemoveLine(lineId: string) {
    setLines((currentLines) => currentLines.filter((line) => line.id !== lineId));
  }

  function updateVoucherSelection(lineId: string, candidateKey: string) {
    setLines((currentLines) =>
      currentLines.map((line) => {
        if (line.id !== lineId) {
          return line;
        }
        const option = candidateOptions.find((candidate) => candidate.key === candidateKey);
        if (!option) {
          return {
            ...line,
            approvalTicketId: "",
            candidateKey: "",
            invoiceId: null,
            pcgCode: "",
            applyPcgToFuture: false,
            sourceFileId: null,
            sourceLineId: "",
          };
        }
        const nextAmountValue =
          !line.amountValue && option?.amount_minor != null
            ? minorToInputValue(option.amount_minor)
            : line.amountValue;
        const candidateChanged = line.candidateKey !== option.key;
        return {
          ...line,
          approvalTicketId: option.approval_ticket_id,
          candidateKey: option.key,
          invoiceId: option.invoice_id,
          amountValue: nextAmountValue,
          currency: option?.currency ?? line.currency,
          // AI 编辑注释：凭证切换意味着“科目建议来源”也切换。
          // 若继续保留旧行的 `pcgCode`，用户从 A 凭证切到 B 凭证时会把 A 的手工科目
          // 悄悄提交到 B 凭证，破坏 PRD09 要求的凭证级 PCG 分类边界。
          pcgCode: candidateChanged
            ? (option.suggested_pcg_code ?? "")
            : line.pcgCode || option.suggested_pcg_code || "",
          applyPcgToFuture: false,
          sourceFileId: option.source_file_id,
          sourceLineId: option.source_line_id,
        };
      }),
    );
  }

  function updatePcgCode(lineId: string, pcgCode: string) {
    setLines((currentLines) =>
      currentLines.map((line) =>
        line.id === lineId
          ? { ...line, applyPcgToFuture: pcgCode ? line.applyPcgToFuture : false, pcgCode }
          : line,
      ),
    );
  }

  function updateApplyPcgToFuture(lineId: string, applyPcgToFuture: boolean) {
    setLines((currentLines) =>
      currentLines.map((line) =>
        line.id === lineId ? { ...line, applyPcgToFuture } : line,
      ),
    );
  }

  function updateAmount(lineId: string, amountValue: string) {
    setLines((currentLines) =>
      currentLines.map((line) => (line.id === lineId ? { ...line, amountValue } : line)),
    );
  }

  async function handleSave() {
    if (!canSave) {
      return;
    }

    setIsSaving(true);
    setError(null);
    try {
      const direction = transaction.amount_minor < 0 ? "outbound" : "inbound";
      const response = await submitTransactionAllocations(transaction.id, {
        // AI 编辑注释：`apply_pcg_to_future` 只跟随当前凭证行的 PCG 选择提交；
        // 金额仍作为本次 allocation truth，不进入任何 memory 写回。
        lines: lines.map((line) => ({
          allocated_amount_minor: amountInputToMinor(line.amountValue),
          allocation_direction: direction as AllocationDirection,
          allocated_pcg_code: line.pcgCode || null,
          apply_pcg_to_future: line.applyPcgToFuture,
          approval_ticket_id: line.approvalTicketId,
          bank_transaction_id: transaction.id,
          currency: line.currency || transaction.currency,
          invoice_id: line.invoiceId,
          source_file_id: line.sourceFileId,
          source_line_id: line.sourceLineId || line.approvalTicketId,
        })),
        reasoning: reasoning.trim() ? reasoning.trim() : null,
      });
      onSaved(response);
    } catch (saveError) {
      setError(getErrorMessage(saveError, t("emptyList")));
      if (saveError instanceof ApiError && saveError.status === 409) {
        // AI 编辑注释：409 表示候选或 allocation truth 已被别人更新。
        // 工作台保持打开，但立即重读 draft，避免用户继续基于 stale candidate 重试提交。
        preserveNextDraftLoadErrorRef.current = true;
        setDraftReloadKey((value) => value + 1);
      }
    } finally {
      setIsSaving(false);
    }
  }

  if (!mounted || !open) {
    return null;
  }

  return createPortal(
    <div className="fixed inset-0 z-[80]">
      <button
        aria-label={t("common.close")}
        className="absolute inset-0 bg-slate-950/35 backdrop-blur-[2px]"
        onClick={onClose}
        type="button"
      />
      <section
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className={WORKBENCH_PANEL_CLASS_NAME}
        role="dialog"
      >
        <div className="flex items-start justify-between gap-4 border-b border-[color:var(--line)] px-4 py-4 sm:px-5">
          <div className="min-w-0 space-y-2">
            <p className="text-[13px] font-extrabold leading-5 text-[color:var(--accent)]">
              {formatTransactionAmount(transaction.amount_minor, transaction.currency, locale)}
            </p>
            <h3 className="text-[18px] font-extrabold leading-6 text-[color:var(--ink)]" id={titleId}>
              {t("manualReconciliationDrawerTitle")}
            </h3>
            <p className="max-w-3xl text-[13px] font-semibold leading-5 text-[color:var(--muted)]" id={descriptionId}>
              {t("manualReconciliationDrawerDescription")}
            </p>
          </div>
          <Button
            aria-label={t("common.close")}
            className="min-h-9 shrink-0 px-3"
            onClick={onClose}
            size="sm"
            title={t("common.close")}
            type="button"
            variant="outline"
          >
            <Icon aria-hidden height={16} icon={x} ssr width={16} />
          </Button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-5">
          <div className="space-y-4">
            <div className="grid gap-3 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/55 px-4 py-3 sm:grid-cols-[minmax(0,1fr)_180px]">
              <div className="min-w-0">
                <p className={FIELD_LABEL_CLASS_NAME}>{t("bankReference")}</p>
                <p className="mt-1 truncate text-[14px] font-extrabold leading-5 text-[color:var(--ink)]">
                  {transaction.bank_reference ?? transaction.id}
                </p>
              </div>
              <div>
                <p className={FIELD_LABEL_CLASS_NAME}>{t("date")}</p>
                <p className="mt-1 text-[14px] font-semibold leading-5 text-[color:var(--ink)]">
                  {formatTransactionDate(transaction.booked_at, locale)}
                </p>
              </div>
            </div>

            {error ? (
              <p className="rounded-[8px] border border-rose-200 bg-rose-50/80 px-4 py-3 text-[13px] font-semibold leading-5 text-rose-700">
                {error}
              </p>
            ) : null}

            {isLoading ? (
              <div aria-busy="true" className="space-y-3">
                <div className="h-16 animate-pulse rounded-[8px] bg-[color:var(--surface)]" />
                <div className="h-16 animate-pulse rounded-[8px] bg-[color:var(--surface)]" />
                <p className="text-[13px] font-semibold text-[color:var(--muted)]">
                  {t("manualReconciliationLoading")}
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {lines.length === 0 ? (
                  <p className="rounded-[8px] border border-[color:var(--line)] bg-white/80 px-4 py-4 text-[13px] font-semibold leading-5 text-[color:var(--muted)]">
                    {t("manualReconciliationNoCandidates")}
                  </p>
                ) : null}

                <div className="overflow-x-auto">
                  <div className="space-y-2 lg:min-w-[900px]">
                    {lines.length > 0 ? (
                      <div className="hidden gap-3 px-3 text-[12px] font-extrabold uppercase tracking-normal text-[color:var(--muted)] lg:grid lg:grid-cols-[minmax(280px,1.4fr)_minmax(240px,1fr)_160px_44px]">
                        <span>{t("manualReconciliationVoucher")}</span>
                        <span>{t("manualReconciliationPcg")}</span>
                        <span>{t("amount")}</span>
                        <span aria-hidden />
                      </div>
                    ) : null}

                    {lines.map((line) => (
                      <div className={LINE_ROW_CLASS_NAME} key={line.id}>
                        <div className={LINE_GRID_CLASS_NAME}>
                          <label className="block min-w-0">
                            <span className={`${FIELD_LABEL_CLASS_NAME} lg:sr-only`}>
                              {t("manualReconciliationVoucher")}
                            </span>
                            <select
                              className={FIELD_INPUT_CLASS_NAME}
                              onChange={(event) => updateVoucherSelection(line.id, event.target.value)}
                              value={line.candidateKey}
                            >
                              <option value="">{t("manualReconciliationVoucherPlaceholder")}</option>
                              {candidateOptions.map((candidate) => {
                                const selectedElsewhere =
                                  selectedCandidateKeys.has(candidate.key)
                                  && candidate.key !== line.candidateKey;
                                return (
                                  <option
                                    disabled={selectedElsewhere}
                                    key={candidate.key}
                                    value={candidate.key}
                                  >
                                    {candidate.label}
                                  </option>
                                );
                              })}
                            </select>
                            {line.approvalTicketId ? (
                              <p className="mt-1 truncate text-[12px] font-semibold leading-4 text-[color:var(--muted)]">
                                {candidateOptions.find((candidate) => candidate.key === line.candidateKey)?.meta}
                              </p>
                            ) : null}
                          </label>

                          <div className="block min-w-0">
                            <span className={`${FIELD_LABEL_CLASS_NAME} lg:sr-only`}>
                              {t("manualReconciliationPcg")}
                            </span>
                            <select
                              aria-label={t("manualReconciliationPcg")}
                              className={FIELD_INPUT_CLASS_NAME}
                              onChange={(event) => updatePcgCode(line.id, event.target.value)}
                              value={line.pcgCode}
                            >
                              <option value="">{t("manualReconciliationPcgPlaceholder")}</option>
                              {pcgOptions.map((category) => (
                                <option key={category.pcg_code} value={category.pcg_code}>
                                  {category.pcg_code} · {category.label}
                                </option>
                              ))}
                            </select>
                            {/* AI 编辑注释：这是凭证级 PCG 记忆开关，不是金额分摊记忆；
                                每行独立提交，避免审批单整单 PCG 污染多凭证场景。 */}
                            <label className="mt-2 flex items-start gap-2 text-[12px] font-semibold leading-4 text-[color:var(--muted)]">
                              <input
                                checked={line.applyPcgToFuture}
                                className="mt-0.5 h-4 w-4 shrink-0 rounded border-[color:var(--line)] text-[color:var(--accent)]"
                                disabled={!line.pcgCode}
                                onChange={(event) => updateApplyPcgToFuture(line.id, event.target.checked)}
                                type="checkbox"
                              />
                              <span>{t("manualReconciliationApplyPcgToFuture")}</span>
                            </label>
                          </div>

                          <label className="block">
                            <span className={`${FIELD_LABEL_CLASS_NAME} lg:sr-only`}>{t("amount")}</span>
                            <input
                              className={FIELD_INPUT_CLASS_NAME}
                              inputMode="decimal"
                              min="0"
                              onChange={(event) => updateAmount(line.id, event.target.value)}
                              placeholder={t("manualReconciliationAmountPlaceholder")}
                              step="0.01"
                              type="number"
                              value={line.amountValue}
                            />
                          </label>

                          <Button
                            aria-label={t("manualReconciliationRemoveLine")}
                            className="min-h-10 px-3"
                            onClick={() => onRemoveLine(line.id)}
                            size="sm"
                            title={t("manualReconciliationRemoveLine")}
                            type="button"
                            variant="outline"
                          >
                            <Icon aria-hidden height={16} icon={trash2} ssr width={16} />
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                <label className="block">
                  <span className={FIELD_LABEL_CLASS_NAME}>{tRules("reasoning")}</span>
                  <textarea
                    className={`${FIELD_INPUT_CLASS_NAME} min-h-[112px] resize-y py-3`}
                    onChange={(event) => setReasoning(event.target.value)}
                    value={reasoning}
                  />
                </label>

                <Button
                  className="min-h-9 px-4 text-[13px]"
                  disabled={candidateOptions.length === 0 && lines.every((line) => !line.approvalTicketId)}
                  onClick={onAddLine}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <Icon aria-hidden height={16} icon={plus} ssr width={16} />
                  {t("manualReconciliationAddLine")}
                </Button>
              </div>
            )}
          </div>
        </div>

        <div className="sticky bottom-0 flex flex-wrap items-center justify-end gap-3 border-t border-[color:var(--line)] bg-white/95 px-4 py-4 sm:px-5">
          <Button disabled={isSaving} onClick={onClose} size="sm" type="button" variant="outline">
            {t("common.cancel")}
          </Button>
          <Button disabled={!canSave} onClick={handleSave} size="sm" type="button">
            {isSaving ? t("manualReconciliationSubmitting") : t("manualReconciliationSave")}
          </Button>
        </div>
      </section>
    </div>,
    document.body,
  );
}

function buildInitialLines(
  existingLines: ReconciliationAllocationContract[],
  transaction: TransactionDetailRecord,
): DraftLine[] {
  if (existingLines.length === 0) {
    return [createEmptyLine(transaction)];
  }
  return existingLines.map((line) => ({
    id: `existing-${line.id}`,
    candidateKey: buildCandidateKey(line.source_object_id, line.source_line_id ?? line.source_object_id),
    approvalTicketId: line.source_object_id,
    applyPcgToFuture: false,
    invoiceId: line.invoice_id ?? null,
    pcgCode: line.allocated_pcg_code ?? "",
    sourceFileId: line.source_file_id ?? null,
    sourceLineId: line.source_line_id ?? line.source_object_id,
    amountValue: minorToInputValue(line.allocated_amount_minor),
    currency: line.currency || transaction.currency,
  }));
}

function createEmptyLine(transaction: TransactionDetailRecord): DraftLine {
  return {
    amountValue: "",
    approvalTicketId: "",
    candidateKey: "",
    currency: transaction.currency,
    id: `draft-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    applyPcgToFuture: false,
    invoiceId: null,
    pcgCode: "",
    sourceFileId: null,
    sourceLineId: "",
  };
}

function buildCandidateOptions(
  candidates: ManualReconciliationAllocationCandidateContract[],
  existingLines: ReconciliationAllocationContract[],
  locale: LocaleCode,
): CandidateOption[] {
  const options = new Map<string, CandidateOption>();
  for (const candidate of candidates) {
    const voucherLines = candidate.voucher_lines?.length
      ? candidate.voucher_lines
      : [fallbackVoucherLine(candidate)];
    for (const voucherLine of voucherLines) {
      const option = buildCandidateOption(candidate, voucherLine, locale);
      options.set(option.key, option);
    }
  }
  for (const line of existingLines) {
    const sourceLineId = line.source_line_id ?? line.source_object_id;
    const key = buildCandidateKey(line.source_object_id, sourceLineId);
    if (options.has(key)) {
      continue;
    }
    options.set(key, {
      amount_minor: line.allocated_amount_minor,
      approval_ticket_id: line.source_object_id,
      currency: line.currency,
      invoice_id: line.invoice_id ?? null,
      key,
      label: [
        line.source_object_id,
        formatTransactionAmount(line.allocated_amount_minor, line.currency, locale),
      ].join(" · "),
      meta: line.status,
      source_file_id: line.source_file_id ?? null,
      source_line_id: sourceLineId,
      suggested_pcg_code: line.allocated_pcg_code ?? null,
    });
  }
  return [...options.values()];
}

function buildCandidateOption(
  candidate: ManualReconciliationAllocationCandidateContract,
  voucherLine: ManualReconciliationVoucherLineContract,
  locale: LocaleCode,
): CandidateOption {
  const sourceLineId = voucherLine.source_line_id || candidate.approval_ticket_id;
  return {
    amount_minor: voucherLine.amount_minor,
    approval_ticket_id: candidate.approval_ticket_id,
    currency: voucherLine.currency || candidate.currency,
    invoice_id: voucherLine.invoice_id ?? null,
    key: buildCandidateKey(candidate.approval_ticket_id, sourceLineId),
    label: [
      candidate.title ?? candidate.approval_ticket_id,
      voucherLine.label,
      formatTransactionAmount(voucherLine.amount_minor, voucherLine.currency || candidate.currency, locale),
    ]
      .filter(Boolean)
      .join(" · "),
    meta: [
      candidate.counterparty_name,
      voucherLine.suggested_pcg_code ? `PCG ${voucherLine.suggested_pcg_code}` : null,
      candidate.expected_date ? formatTransactionDate(candidate.expected_date, locale) : null,
    ]
      .filter(Boolean)
      .join(" · "),
    source_file_id: voucherLine.source_file_id ?? null,
    source_line_id: sourceLineId,
    suggested_pcg_code: voucherLine.suggested_pcg_code ?? null,
  };
}

function fallbackVoucherLine(
  candidate: ManualReconciliationAllocationCandidateContract,
): ManualReconciliationVoucherLineContract {
  return {
    amount_minor: candidate.amount_minor,
    currency: candidate.currency,
    invoice_id: null,
    label: candidate.title ?? candidate.approval_ticket_id,
    source_file_id: null,
    source_line_id: candidate.approval_ticket_id,
    suggested_pcg_code: null,
  };
}

function buildCandidateKey(approvalTicketId: string, sourceLineId: string) {
  return `${approvalTicketId}:${sourceLineId}`;
}

function minorToInputValue(amountMinor: number) {
  return (Math.abs(amountMinor) / 100).toFixed(2);
}

function amountInputToMinor(value: string) {
  const parsedValue = Number(value);
  if (!Number.isFinite(parsedValue)) {
    return 0;
  }
  return Math.round(parsedValue * 100);
}

function getErrorMessage(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.message) {
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}
