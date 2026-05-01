import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";
import { createElement, useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from "react";

import { Badge, Button } from "@keeya/ui";

import { MainChatApprovalEvidenceReviewDialog } from "@/components/copilot/main-chat-approval-evidence-review-dialog";
import { ApiError } from "@/lib/api-client";
import { reviewApprovalDraftEvidence } from "@/lib/approval-api";
import {
  buildEvidenceDisplayRiskReasons,
  buildEvidenceReviewReasons,
  buildReviewEvidenceDraft,
  buildReviewEvidencePayload,
  type MainChatApprovalEvidenceReviewDraft,
  type MainChatApprovalEvidenceReviewFieldKey,
  type MainChatApprovalEvidenceReviewReasonCopy,
} from "@/lib/main-chat-approval-evidence-review";
import type {
  MainChatApprovalEvidenceStatus,
  MainChatApprovalSubmitCardStatus,
  MainChatApprovalSubmitEntry,
  MainChatApprovalSubmitEvidenceRow,
  MainChatApprovalSubmitFieldKey,
  MainChatApprovalTicketType,
} from "@/lib/main-chat-approval-submit-card";
import {
  shouldPollMainChatApprovalCanonicalDetail,
  withMainChatApprovalCanonicalDetail,
  normalizeSubmittedEvidenceRows,
  shouldRequireMainChatApprovalConfirmation,
  withMainChatApprovalCanonicalTicket,
  withMainChatApprovalSubmitDraft,
} from "@/lib/main-chat-approval-submit-card";

type MainChatApprovalAccountStatus = "account_changed" | "identified" | "missing" | "pending" | "unknown" | "unverified" | "verified";
type MainChatApprovalEvidenceFieldKey =
  | "amount_ttc"
  | "category_id"
  | "confirmation_status"
  | "currency"
  | "document_type"
  | "invoice_date"
  | "invoice_number"
  | "pcg_account"
  | "supplier_name"
  | "verification_status";
type MainChatApprovalResultStatus =
  | "accepted"
  | "department_review"
  | "finance_review"
  | "owner_review"
  | "pending_department_head"
  | "pending_finance"
  | "pending_owner";

// AI 编辑注释：审批卡片渲染在白底确认面上，截图反馈 `--muted` 在当前主题里过浅。
// 卡片内部必须读清的 label / helper copy 改用 ink 色并通过透明度区分层级，
// 不再依赖全局 muted token，避免宿主主题把关键文字压到接近白色。
const APPROVAL_SUBMIT_LABEL_TEXT_CLASS_NAME = "text-[color:var(--ink)] opacity-80";
const APPROVAL_SUBMIT_HELPER_TEXT_CLASS_NAME = "text-[color:var(--ink)] opacity-75";
const APPROVAL_SUBMIT_META_TEXT_CLASS_NAME = "text-[color:var(--ink)] opacity-70";
const MAIN_CHAT_APPROVAL_CANONICAL_REFRESH_INTERVAL_MS = 3000;

export type MainChatApprovalSubmitCardCopy = {
  accountStatusLabels: Record<MainChatApprovalAccountStatus, string>;
  accountStatusFallback: string;
  cancel: string;
  cardStatusLabels: Record<MainChatApprovalSubmitCardStatus | "submit_failed" | "submitted", string>;
  confirmSubmit: string;
  confirmTitle: string;
  descriptionLabels: Record<MainChatApprovalTicketType, string>;
  detailLink: string;
  duplicateNoticeDescription: string;
  duplicateNoticeTitle: string;
  duplicateSummaryLabels: Record<"amount" | "applicant" | "evidenceCount" | "status" | "uploadedFile", string>;
  evidenceColumnLabels: Record<"fields" | "source" | "status", string>;
  evidenceDetailLabels: Record<"amount" | "date" | "merchant" | "name" | "type", string>;
  evidenceFieldLabels: Record<MainChatApprovalEvidenceFieldKey, string>;
  evidenceReviewActionsTitle: string;
  evidenceReviewClose: string;
  evidenceReviewDescription: string;
  evidenceReviewEmpty: string;
  evidenceReviewFieldsTitle: string;
  evidenceReviewOpen: string;
  evidenceReviewSave: string;
  evidenceReviewSaving: string;
  evidenceReviewError: string;
  evidenceReviewRisksTitle: string;
  evidenceReviewReasonLabels: MainChatApprovalEvidenceReviewReasonCopy["evidenceReviewReasonLabels"];
  invoiceCheckerReason: MainChatApprovalEvidenceReviewReasonCopy["invoiceCheckerReason"];
  evidenceReviewTitle: string;
  evidenceDescription: string;
  evidenceTitle: string;
  fieldEmptyValue: string;
  fieldLabels: Record<MainChatApprovalSubmitFieldKey, string>;
  locateOriginalCard: string;
  noSubmitAction: string;
  riskIntro: string;
  resultStatusLabels: Record<MainChatApprovalResultStatus, string>;
  stateDescriptions: Record<MainChatApprovalSubmitCardStatus | "submit_failed" | "submitted", string>;
  statusLabels: Record<MainChatApprovalEvidenceStatus, string>;
  submitApproval: string;
  submitting: string;
  ticketTitleFallbacks: Record<MainChatApprovalTicketType, string>;
  ticketTypeLabels: Record<MainChatApprovalTicketType, string>;
};

export type MainChatApprovalSubmitState =
  | { status: "idle" }
  | { status: "submitting" }
  | { approvalDetailHref?: string; approvalTicketId?: string; resultCurrentNode?: string | null; resultStatus: string; status: "submitted" }
  | { message: string; status: "failed"; statusCode?: number };

type MainChatApprovalSubmitCardProps = {
  applicantDisplayName?: string | null;
  amountValue?: string;
  confirmationOpen: boolean;
  copy: MainChatApprovalSubmitCardCopy;
  descriptionValue: string;
  entry: MainChatApprovalSubmitEntry;
  initialReviewEvidenceRowId?: string | null;
  onCancelConfirmation: () => void;
  onAmountChange?: (amountValue: string) => void;
  onDescriptionChange: (description: string) => void;
  onLocateOriginalCard?: (anchorMessageId: string) => void;
  onOpenApprovalDetail: () => void;
  onRequestSubmit: () => void;
  onReviewEvidence?: (row: MainChatApprovalSubmitEvidenceRow, fields: MainChatApprovalEvidenceReviewDraft) => Promise<void>;
  submitState: MainChatApprovalSubmitState;
  suppressSubmitAction?: boolean;
};

type MainChatApprovalSubmitCardControllerProps = {
  applicantDisplayName?: string | null;
  copy: MainChatApprovalSubmitCardCopy;
  entry: MainChatApprovalSubmitEntry;
  onLocateOriginalCard?: (anchorMessageId: string) => void;
  onOpenApprovalDetail: (href: string) => void;
  onResolveApprovalTicket?: (ticketId: string) => Promise<ApprovalTicketDetailResponseContract | null>;
  onSubmit: (entry: MainChatApprovalSubmitEntry) => Promise<{ approvalDetailHref?: string; approvalTicketId?: string; resultCurrentNode?: string | null; resultStatus: string }>;
};

export function MainChatApprovalSubmitCardController({
  applicantDisplayName,
  copy,
  entry,
  onLocateOriginalCard,
  onOpenApprovalDetail,
  onResolveApprovalTicket,
  onSubmit,
}: MainChatApprovalSubmitCardControllerProps) {
  const [confirmationOpen, setConfirmationOpen] = useState(false);
  const [resolvedEntry, setResolvedEntry] = useState(entry);
  const amountEditedRef = useRef(false);
  const descriptionEditedRef = useRef(false);
  const [canonicalResolution, setCanonicalResolution] = useState<{
    status: "done" | "pending";
    ticketId: string;
  }>(() => ({
    status:
      onResolveApprovalTicket &&
      entry.canonicalHydrationStatus === "snapshot" &&
      entry.cardStatus !== "stale"
        ? "pending"
        : "done",
    ticketId: entry.ticketId,
  }));
  const [amountDraft, setAmountDraft] = useState(entry.amountInputValue ?? "");
  const [descriptionDraft, setDescriptionDraft] = useState(entry.description);
  const [submitState, setSubmitState] = useState<MainChatApprovalSubmitState>({ status: "idle" });
  const amountMinorDraft = parseApprovalAmountMinor(amountDraft);
  const entryWithDescriptionDraft = useMemo(
    () =>
      withMainChatApprovalSubmitDraft(resolvedEntry, {
        amountMinor: amountMinorDraft,
        description: descriptionDraft,
      }) ?? resolvedEntry,
    [amountMinorDraft, descriptionDraft, resolvedEntry],
  );

  useEffect(() => {
    setResolvedEntry(entry);
    setAmountDraft(entry.amountInputValue ?? "");
    setDescriptionDraft(entry.description);
    amountEditedRef.current = false;
    descriptionEditedRef.current = false;
  }, [entry]);

  const syncEditableDraftsFromEntry = useCallback((nextEntry: MainChatApprovalSubmitEntry) => {
    // OCR 完成后的 canonical detail 会把金额/供应商等回填进卡片。
    // 但如果申请人已经手动改过金额或用途，就不能再被轮询结果覆盖，否则会丢失用户草稿。
    if (!amountEditedRef.current) {
      setAmountDraft(nextEntry.amountInputValue ?? "");
    }
    if (!descriptionEditedRef.current) {
      setDescriptionDraft(nextEntry.description);
    }
  }, []);

  useEffect(() => {
    if (
      !onResolveApprovalTicket ||
      entry.canonicalHydrationStatus !== "snapshot" ||
      entry.cardStatus === "stale"
    ) {
      setCanonicalResolution({ status: "done", ticketId: entry.ticketId });
      return;
    }

    let didCancel = false;
    let refreshTimerId: number | null = null;
    setCanonicalResolution({ status: "pending", ticketId: entry.ticketId });

    const refreshCanonicalDetail = async ({
      isInitialLoad,
    }: {
      isInitialLoad: boolean;
    }) => {
      try {
        // AI 编辑注释：Main Chat 历史里的审批卡可能是提交前的旧 draft payload，
        // 且 OCR/证据处理会在卡片生成后继续推进。
        // 这里统一回源 canonical approval detail，不只刷新 ticket.status，
        // 也把 `workflow_context.ocr_evidence_items` 重建成最新的凭证处理结果。
        const detail = await onResolveApprovalTicket(entry.ticketId);
        if (didCancel || !detail) {
          return;
        }

        let nextEntry: MainChatApprovalSubmitEntry | null = null;
        setResolvedEntry((currentEntry) => {
          const refreshedFromDetail =
            withMainChatApprovalCanonicalDetail(currentEntry, detail)
            ?? withMainChatApprovalCanonicalTicket(currentEntry, detail.ticket)
            ?? currentEntry;
          nextEntry = refreshedFromDetail;
          syncEditableDraftsFromEntry(refreshedFromDetail);
          return refreshedFromDetail;
        });

        if (shouldPollMainChatApprovalCanonicalDetail(nextEntry ?? entry)) {
          refreshTimerId = window.setTimeout(() => {
            void refreshCanonicalDetail({ isInitialLoad: false });
          }, MAIN_CHAT_APPROVAL_CANONICAL_REFRESH_INTERVAL_MS);
        }
      } catch {
        // AI 编辑注释：后台刷新失败不能把整张审批卡打成错误态；
        // 这里保留上一次成功同步到的展示结果，等待下一次进入页面或手动刷新时再重新对齐。
      } finally {
        if (!didCancel && isInitialLoad) {
          setCanonicalResolution({ status: "done", ticketId: entry.ticketId });
        }
      }
    };

    void refreshCanonicalDetail({ isInitialLoad: true });

    return () => {
      didCancel = true;
      if (refreshTimerId !== null) {
        window.clearTimeout(refreshTimerId);
      }
      setCanonicalResolution((currentResolution) =>
        currentResolution.ticketId === entry.ticketId ? { status: "done", ticketId: entry.ticketId } : currentResolution,
      );
    };
  }, [entry, onResolveApprovalTicket, syncEditableDraftsFromEntry]);

  const suppressSubmitAction =
    Boolean(onResolveApprovalTicket) &&
    (canonicalResolution.ticketId !== entry.ticketId || canonicalResolution.status === "pending");

  const handleRequestSubmit = useCallback(() => {
    // AI 编辑注释：入口刷新 canonical ticket 期间，提交按钮可以保留占位但必须禁止触发。
    // 这样即使未来接入快捷键或外部动作，也不会绕过“先判定是否已提交”的门禁。
    if (suppressSubmitAction) {
      return;
    }

    if (shouldRequireMainChatApprovalConfirmation(entryWithDescriptionDraft) && !confirmationOpen) {
      setConfirmationOpen(true);
      return;
    }

    if (!entryWithDescriptionDraft.submitAction || submitState.status === "submitting") {
      return;
    }

    setSubmitState({ status: "submitting" });
    void onSubmit(entryWithDescriptionDraft)
      .then((result) => {
        // AI 编辑注释：submitted 只来自后端 submit response。
        // 本地 loading、二次确认展开或路由跳转都不能把卡片推进为业务已提交。
        setSubmitState({
          approvalDetailHref: result.approvalDetailHref,
          approvalTicketId: result.approvalTicketId,
          resultCurrentNode: result.resultCurrentNode,
          resultStatus: result.resultStatus,
          status: "submitted",
        });
        setConfirmationOpen(false);
      })
      .catch((error: unknown) => {
        setSubmitState({
          message: error instanceof Error && error.message ? error.message : copy.stateDescriptions.submit_failed,
          status: "failed",
          // AI 编辑注释：409 等后端业务拒绝需要在卡片里影响动作可见性。
          // 这里只保存 HTTP 状态码，不把错误对象透传到 UI，避免组件依赖 fetch / Response 实现细节。
          statusCode: error instanceof ApiError ? error.status : undefined,
        });
      });
  }, [
    confirmationOpen,
    copy.stateDescriptions.submit_failed,
    entryWithDescriptionDraft,
    onSubmit,
    suppressSubmitAction,
    submitState.status,
  ]);

  const handleAmountChange = useCallback((nextAmountDraft: string) => {
    amountEditedRef.current = true;
    setAmountDraft(nextAmountDraft);
  }, []);

  const handleDescriptionChange = useCallback((nextDescriptionDraft: string) => {
    descriptionEditedRef.current = true;
    setDescriptionDraft(nextDescriptionDraft);
  }, []);

  const handleReviewEvidence = useCallback(
    async (
      row: MainChatApprovalSubmitEvidenceRow,
      fields: MainChatApprovalEvidenceReviewDraft,
    ) => {
      const sourceFileId = row.sourceFileId ?? row.id;
      if (!entryWithDescriptionDraft.ticketVersion || !sourceFileId) {
        throw new Error(copy.evidenceReviewError);
      }
      await reviewApprovalDraftEvidence(entryWithDescriptionDraft.ticketId, sourceFileId, {
        reviewed_fields: buildReviewEvidencePayload(fields),
        ticket_version: entryWithDescriptionDraft.ticketVersion,
      });
      if (!onResolveApprovalTicket) {
        return;
      }
      const detail = await onResolveApprovalTicket(entryWithDescriptionDraft.ticketId);
      if (!detail) {
        return;
      }
      const refreshedEntry =
        withMainChatApprovalCanonicalDetail(entryWithDescriptionDraft, detail)
        ?? withMainChatApprovalCanonicalTicket(entryWithDescriptionDraft, detail.ticket)
        ?? entryWithDescriptionDraft;
      setResolvedEntry(refreshedEntry);
      syncEditableDraftsFromEntry(refreshedEntry);
    },
    [copy.evidenceReviewError, entryWithDescriptionDraft, onResolveApprovalTicket, syncEditableDraftsFromEntry],
  );

  return createElement(MainChatApprovalSubmitCard, {
    applicantDisplayName,
    amountValue: amountDraft,
    confirmationOpen,
    copy,
    descriptionValue: descriptionDraft,
    entry: entryWithDescriptionDraft,
    onCancelConfirmation: () => setConfirmationOpen(false),
    onAmountChange: handleAmountChange,
    onDescriptionChange: handleDescriptionChange,
    onLocateOriginalCard,
    onOpenApprovalDetail: () => {
      const href = readApprovalDetailHref(submitState) ?? entry.approvalDetailHref;
      if (href) {
        onOpenApprovalDetail(href);
      }
    },
    onRequestSubmit: handleRequestSubmit,
    onReviewEvidence: handleReviewEvidence,
    suppressSubmitAction,
    submitState,
  });
}

export function MainChatApprovalSubmitCard({
  applicantDisplayName,
  amountValue,
  confirmationOpen,
  copy,
  descriptionValue,
  entry,
  initialReviewEvidenceRowId,
  onCancelConfirmation,
  onAmountChange,
  onDescriptionChange,
  onLocateOriginalCard,
  onOpenApprovalDetail,
  onRequestSubmit,
  onReviewEvidence,
  suppressSubmitAction = false,
  submitState,
}: MainChatApprovalSubmitCardProps) {
  const [reviewEvidenceRowId, setReviewEvidenceRowId] = useState<string | null>(
    initialReviewEvidenceRowId ?? null,
  );
  const [reviewDraft, setReviewDraft] = useState<MainChatApprovalEvidenceReviewDraft>(() =>
    buildReviewEvidenceDraft(
      entry.evidenceRows.find((row) => row.id === initialReviewEvidenceRowId) ?? null,
    ),
  );
  const [reviewSubmitState, setReviewSubmitState] = useState<{
    message?: string;
    status: "failed" | "idle" | "saving";
  }>({ status: "idle" });
  const stateKey = resolveStateDescriptionKey(entry.cardStatus, submitState);
  const isSubmitted = submitState.status === "submitted" || entry.cardStatus === "submitted";
  const isSubmitting = submitState.status === "submitting";
  const isNoLongerEditable = isApprovalDraftNoLongerEditableFailure(submitState);
  const canSubmit =
    (entry.cardStatus === "draft" || entry.cardStatus === "ocr_pending_confirmation") &&
    Boolean(entry.submitAction) &&
    !isSubmitted &&
    !isNoLongerEditable &&
    !suppressSubmitAction;
  const submitDisabled = !canSubmit || isSubmitting;
  const showSubmitAction =
    (
      entry.cardStatus === "draft" ||
      entry.cardStatus === "ocr_pending" ||
      entry.cardStatus === "ocr_pending_confirmation" ||
      // AI 编辑注释：`stale` 表示当前历史卡已不是可提交的最新草稿，但仍属于 P05-A
      // 审批提交确认卡。这里保留底部唯一主动作的视觉锚点，并依赖 canSubmit=false
      // 禁用点击，避免用户滚动历史时误以为卡片结构或提交入口凭空消失。
      entry.cardStatus === "stale"
    ) &&
    !isSubmitted &&
    !isNoLongerEditable;
  const reviewEvidenceRow = isSubmitted
    ? null
    : entry.evidenceRows.find((row) => row.id === reviewEvidenceRowId) ?? null;
  const submitMessage =
    !entry.submitAction && entry.cardStatus === "draft" && !isSubmitted
      ? copy.noSubmitAction
      : submitState.status === "failed"
        ? `${entry.cardStatus === "draft" ? copy.stateDescriptions.submit_failed : copy.stateDescriptions[entry.cardStatus]} ${submitState.message}`
        : copy.stateDescriptions[stateKey];
  const approvalDetailHref = readApprovalDetailHref(submitState) ?? entry.approvalDetailHref;
  const ticketTitle = resolveTicketTitle(copy, entry);

  useEffect(() => {
    setReviewDraft(buildReviewEvidenceDraft(reviewEvidenceRow));
    setReviewSubmitState({ status: "idle" });
  }, [reviewEvidenceRow]);

  const handleReviewFieldChange = useCallback(
    (key: MainChatApprovalEvidenceReviewFieldKey, value: string) => {
      setReviewDraft((currentDraft) => ({ ...currentDraft, [key]: value }));
    },
    [],
  );

  const handleReviewSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      if (!reviewEvidenceRow || !onReviewEvidence || reviewSubmitState.status === "saving") {
        return;
      }
      setReviewSubmitState({ status: "saving" });
      void onReviewEvidence(reviewEvidenceRow, reviewDraft)
        .then(() => {
          setReviewSubmitState({ status: "idle" });
          setReviewEvidenceRowId(null);
        })
        .catch((error: unknown) => {
          setReviewSubmitState({
            message: error instanceof Error && error.message ? error.message : copy.evidenceReviewError,
            status: "failed",
          });
        });
    },
    [copy.evidenceReviewError, onReviewEvidence, reviewDraft, reviewEvidenceRow, reviewSubmitState.status],
  );

  if (entry.duplicateExistingApproval) {
    return renderDuplicateExistingApprovalNotice({
      applicantDisplayName,
      approvalDetailHref,
      copy,
      entry,
      onLocateOriginalCard,
      onOpenApprovalDetail,
      ticketTitle,
    });
  }

  // AI 编辑注释：P05-A 原型把审批提交卡当作对话流里的独立确认面，而不是普通聊天气泡。
  // 因此这里把卡片收束到接近原型的最大宽度，并把 padding 放在卡片本体；
  // 外层 Main Chat rail 仍可承载宽表格，审批卡自己负责保持紧凑表单比例。
  return createElement(
    "article",
    {
      "aria-label": ticketTitle,
      "data-keeya-approval-card-anchor": entry.anchorMessageId,
      className:
        "keeya-main-chat-approval-submit-card mt-6 w-full max-w-[980px] rounded-[8px] border border-white/90 bg-white px-6 py-6 text-[color:var(--ink)] sm:px-10 sm:py-8",
    },
    renderHeader({ copy, entry, isSubmitted, submitMessage, submitState, ticketTitle }),
    createElement(
      "div",
      { className: "grid gap-5 pt-6" },
      renderTopFields({ applicantDisplayName, amountValue, copy, entry, isSubmitted, onAmountChange }),
      renderDescription(copy, entry, descriptionValue, onDescriptionChange, isSubmitted),
      renderEvidence(copy, entry, setReviewEvidenceRowId, isSubmitted),
      reviewEvidenceRow
        ? renderEvidenceReviewDialog({
            copy,
            draft: reviewDraft,
            onChange: handleReviewFieldChange,
            onClose: () => setReviewEvidenceRowId(null),
            onSubmit: handleReviewSubmit,
            row: reviewEvidenceRow,
            submitState: reviewSubmitState,
          })
        : null,
      confirmationOpen
        ? renderConfirmation({
            copy,
            entry,
            isSubmitting,
            onCancelConfirmation,
            onRequestSubmit,
            submitDisabled,
          })
        : null,
      renderActions({
        approvalDetailHref,
        confirmationOpen,
        copy,
        isSubmitted,
        isSubmitting,
        onOpenApprovalDetail,
        onRequestSubmit,
        showSubmitAction,
        submitDisabled,
      }),
    ),
  );
}

function renderDuplicateExistingApprovalNotice({
  applicantDisplayName,
  approvalDetailHref,
  copy,
  entry,
  onLocateOriginalCard,
  onOpenApprovalDetail,
  ticketTitle,
}: {
  applicantDisplayName?: string | null;
  approvalDetailHref: string | undefined;
  copy: MainChatApprovalSubmitCardCopy;
  entry: MainChatApprovalSubmitEntry;
  onLocateOriginalCard?: (anchorMessageId: string) => void;
  onOpenApprovalDetail: () => void;
  ticketTitle: string;
}) {
  const fieldValues = approvalSubmitFieldValueMap(entry, applicantDisplayName);
  const approvalStatusLabel = resolveResultStatusLabel(copy, {
    currentNode: entry.approvalCurrentNode,
    status: entry.approvalStatus,
  });
  const amountLabel =
    fieldValues.get("amount") ??
    (entry.amountInputValue && entry.currency
      ? `${entry.currency} ${entry.amountInputValue}`
      : copy.fieldEmptyValue);
  const applicantLabel = fieldValues.get("applicant") ?? copy.fieldEmptyValue;
  const uploadedFileLabel =
    entry.evidenceRows[0]?.fileName ??
    entry.evidenceRows[0]?.sourceName ??
    copy.fieldEmptyValue;
  const canLocateOriginal = Boolean(entry.originalCardAnchorMessageId);

  // AI 编辑注释：重复上传已提交凭证时，当前聊天位置只需要解释“不会重复创建/提交”
  // 并给出查看和定位入口。这里不渲染完整审批表单、金额输入或 evidence 复核表，
  // 避免用户误以为这是一张新的待提交草稿。
  return createElement(
    "article",
    {
      "aria-label": copy.duplicateNoticeTitle,
      "data-keeya-approval-card-anchor": entry.anchorMessageId,
      className:
        "keeya-main-chat-approval-submit-card mt-4 w-full max-w-[760px] rounded-[8px] border border-[#d9e4f2] bg-white px-5 py-5 text-[color:var(--ink)] shadow-[0_12px_30px_rgba(47,68,99,0.08)] sm:px-6",
    },
    createElement(
      "div",
      { className: "flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between" },
      createElement(
        "div",
        { className: "min-w-0" },
        createElement(
          "p",
          { className: "break-words text-[18px] font-extrabold leading-6" },
          copy.duplicateNoticeTitle,
        ),
        createElement(
          "p",
          {
            className: `mt-2 break-words text-[13px] font-bold leading-5 ${APPROVAL_SUBMIT_HELPER_TEXT_CLASS_NAME}`,
          },
          copy.duplicateNoticeDescription,
        ),
        createElement(
          "p",
          {
            className: `mt-1 break-words text-[12px] font-bold leading-5 ${APPROVAL_SUBMIT_META_TEXT_CLASS_NAME}`,
          },
          ticketTitle,
        ),
      ),
      createElement(
        Badge,
        {
          className: "min-w-[92px] justify-center px-4 py-1.5 text-[13px]",
          style: { fontSize: "13px", lineHeight: "18px" },
          variant: "success",
        },
        approvalStatusLabel,
      ),
    ),
    createElement(
      "dl",
      { className: "mt-4 grid gap-3 border-t border-[color:var(--line)] pt-4 sm:grid-cols-2" },
      renderDuplicateSummaryField(copy.duplicateSummaryLabels.status, approvalStatusLabel),
      renderDuplicateSummaryField(copy.duplicateSummaryLabels.amount, amountLabel),
      renderDuplicateSummaryField(copy.duplicateSummaryLabels.applicant, applicantLabel),
      renderDuplicateSummaryField(
        copy.duplicateSummaryLabels.evidenceCount,
        String(entry.evidenceRows.length),
      ),
      renderDuplicateSummaryField(copy.duplicateSummaryLabels.uploadedFile, uploadedFileLabel),
    ),
    createElement(
      "div",
      { className: "mt-5 flex flex-wrap items-center gap-2" },
      approvalDetailHref
        ? createElement(
            Button,
            {
              className: "min-h-10 rounded-[12px] px-4 text-[14px] font-bold",
              onClick: onOpenApprovalDetail,
              size: "sm",
              style: { borderRadius: "12px", fontSize: "14px", lineHeight: "20px" },
              type: "button",
              variant: "outline",
            },
            copy.detailLink,
          )
        : null,
      canLocateOriginal
        ? createElement(
            Button,
            {
              className: "min-h-10 rounded-[12px] px-4 text-[14px] font-bold",
              onClick: () => {
                if (entry.originalCardAnchorMessageId) {
                  onLocateOriginalCard?.(entry.originalCardAnchorMessageId);
                }
              },
              size: "sm",
              style: { borderRadius: "12px", fontSize: "14px", lineHeight: "20px" },
              type: "button",
              variant: "outline",
            },
            copy.locateOriginalCard,
          )
        : null,
    ),
  );
}

function renderDuplicateSummaryField(label: string, value: string) {
  return createElement(
    "div",
    { className: "min-w-0" },
    createElement("dt", { className: `text-[12px] font-extrabold leading-4 ${APPROVAL_SUBMIT_LABEL_TEXT_CLASS_NAME}` }, label),
    createElement(
      "dd",
      { className: "mt-1 break-words text-[14px] font-extrabold leading-5" },
      value,
    ),
  );
}

function renderHeader({
  copy,
  entry,
  isSubmitted,
  submitMessage,
  submitState,
  ticketTitle,
}: {
  copy: MainChatApprovalSubmitCardCopy;
  entry: MainChatApprovalSubmitEntry;
  isSubmitted: boolean;
  submitMessage: string;
  submitState: MainChatApprovalSubmitState;
  ticketTitle: string;
}) {
  return createElement(
    "header",
    {
      className:
        "flex flex-col gap-5 border-b border-[color:var(--line)] pb-5 sm:flex-row sm:items-start sm:justify-between",
    },
    createElement(
      "div",
      { className: "min-w-0" },
      createElement(
        "h3",
        {
          className: "break-words text-[24px] font-extrabold leading-8",
          // AI 编辑注释：P05-A 卡片标题需要在 Main Chat 的浅色背景里成为清晰锚点。
          // 部分宿主样式会覆盖 heading 默认权重，因此这里给标题补内联 fontWeight 兜底，
          // 只影响当前卡片标题，不改变全局 h3 或聊天 markdown 标题样式。
          style: { fontWeight: 800 },
        },
        ticketTitle,
      ),
      createElement(
        "p",
        {
          className: `mt-2 text-[14px] font-bold leading-5 ${APPROVAL_SUBMIT_HELPER_TEXT_CLASS_NAME}`,
        },
        submitMessage,
      ),
    ),
    createElement(
      Badge,
      {
        className: "min-w-[92px] justify-center px-5 py-1.5 text-[13px]",
        // AI 编辑注释：`待提交` / `已提交` 等 badge 在原型里是只读状态标识，
        // 不能因为共享 Badge 的默认字号或宿主消息样式被放大成接近操作按钮。
        // 这里显式锁定 13px/18px，让状态标签继续保持“可读但克制”的信息层级。
        style: { fontSize: "13px", lineHeight: "18px" },
        // AI 编辑注释：右上角 badge 只表达审批单当前处于“待提交”还是“已进入审批流”，
        // 不承载版本冲突、无权限、OCR 阻断或 submit failed 这些提示性原因。
        // 否则会把一次性错误/冲突提示误渲染成业务状态，用户会误以为审批单真的进入了新状态。
        variant: isSubmitted ? "success" : "warning",
      },
      resolveHeaderBadgeLabel(copy, entry, submitState),
    ),
  );
}

function renderTopFields({
  applicantDisplayName,
  amountValue,
  copy,
  entry,
  isSubmitted,
  onAmountChange,
}: {
  applicantDisplayName?: string | null;
  amountValue?: string;
  copy: MainChatApprovalSubmitCardCopy;
  entry: MainChatApprovalSubmitEntry;
  isSubmitted: boolean;
  onAmountChange?: (amountValue: string) => void;
}) {
  const fieldValues = approvalSubmitFieldValueMap(entry, applicantDisplayName);
  // AI 编辑注释：回款卡第三列是客户，不是外部服务购买的供应商。
  // 字段顺序在渲染层固定，避免后端缺字段时卡片布局漂移或回退到供应商文案。
  const fieldOrder: MainChatApprovalSubmitFieldKey[] =
    entry.ticketType === "expense_claim"
      ? ["applicant", "amount"]
      : entry.ticketType === "customer_collection"
        ? ["applicant", "amount", "customer"]
        : ["applicant", "amount", "supplier"];
  const fieldGridClassName =
    entry.ticketType === "expense_claim" ? "grid gap-5 md:grid-cols-2" : "grid gap-5 md:grid-cols-3";

  return createElement(
    "div",
    { className: "grid gap-5" },
    createElement(
      "dl",
      { className: fieldGridClassName },
      fieldOrder.map((fieldKey) => {
        const isApplicantField = fieldKey === "applicant";
        const fieldLabel =
          fieldKey === "amount" ? buildAmountFieldLabel(copy.fieldLabels.amount, entry.currency) : copy.fieldLabels[fieldKey];
        // AI 编辑注释：申请人来自登录上下文或后端草稿，不允许用户在 Main Chat 卡片内修改。
        // 这里用灰底和只读 aria 标识表达不可编辑，避免用户把它误认为可输入字段；
        // 金额仍是唯一允许在卡片里编辑并提交给后端重新校验的顶层字段。
        return createElement(
          "div",
          {
            className: "min-w-0",
            key: fieldKey,
          },
          createElement(
            "dt",
            { className: `text-[12px] font-extrabold leading-4 ${APPROVAL_SUBMIT_LABEL_TEXT_CLASS_NAME}` },
            fieldLabel,
          ),
          fieldKey === "amount"
            ? renderAmountInput({
                amountValue: amountValue ?? entry.amountInputValue ?? "",
                amountLabel: fieldLabel,
                isReadonly: isSubmitted,
                onAmountChange,
              })
            : createElement(
                "dd",
                {
                  "aria-readonly": true,
                  className:
                    [
                      "mt-2 flex min-h-[42px] min-w-0 items-center rounded-[8px] border border-[color:var(--line)] px-4 text-[14px] font-extrabold leading-5",
                      isApplicantField
                        ? "cursor-not-allowed bg-[color:var(--surface)] text-[color:var(--ink)] opacity-90"
                        : "bg-white",
                    ].join(" "),
                },
                createElement("span", { className: "break-words" }, fieldValues.get(fieldKey) ?? copy.fieldEmptyValue),
              ),
        );
      }),
    ),
  );
}

function buildAmountFieldLabel(baseLabel: string, currency: string | null) {
  // AI 编辑注释：金额字段把币种信息收束到 label，而不是塞进输入框主体。
  // 这样用户在编辑时只看到纯数字，视觉扫描会和“申请人”这类普通表单字段保持一致，
  // 同时继续保留币种上下文，避免把 EUR 误读成第二个可编辑字段。
  return currency ? `${baseLabel}（${currency}）` : baseLabel;
}

function renderAmountInput({
  amountValue,
  amountLabel,
  isReadonly,
  onAmountChange,
}: {
  amountValue: string;
  amountLabel: string;
  isReadonly: boolean;
  onAmountChange?: (amountValue: string) => void;
}) {
  // AI 编辑注释：金额字段在草稿态是允许用户改写并提交给后端重新校验的字段；
  // 但卡片一旦进入 submitted，就只代表已提交审批单的历史快照。这里同时设置
  // disabled/readOnly/aria-readonly，保证鼠标、键盘和辅助技术都不会把它当成可编辑草稿。
  return createElement(
    "dd",
    {
      className:
        [
          "mt-2 flex min-h-[42px] min-w-0 items-center rounded-[8px] border border-[color:var(--line)] px-4",
          isReadonly ? "cursor-not-allowed bg-[color:var(--surface)]" : "bg-white",
        ].join(" "),
    },
    createElement("input", {
      "aria-label": amountLabel,
      "aria-readonly": isReadonly || undefined,
      className:
        [
          "min-h-8 min-w-0 flex-1 border-0 bg-transparent text-left text-[14px] font-extrabold leading-5 text-[color:var(--ink)] outline-none focus:ring-0",
          isReadonly ? "cursor-not-allowed opacity-90" : "",
        ].join(" "),
      disabled: isReadonly,
      inputMode: "decimal",
      name: "approval-amount",
      onChange: isReadonly
        ? undefined
        : (event: ChangeEvent<HTMLInputElement>) => onAmountChange?.(event.currentTarget.value),
      readOnly: isReadonly,
      // AI 编辑注释：宿主全局样式会让表单元素继承父级字体。
      // 金额输入必须稳定为 14px，并与申请人字段保持同级加粗和左对齐，
      // 避免浏览器或 Copilot 宿主样式把数值改成偏轻、偏中间的“展示态”观感。
      style: { fontSize: "14px", fontWeight: 800, textAlign: "left" },
      type: "text",
      value: amountValue,
    }),
  );
}

function renderDescription(
  copy: MainChatApprovalSubmitCardCopy,
  entry: MainChatApprovalSubmitEntry,
  descriptionValue: string,
  onDescriptionChange: (description: string) => void,
  isSubmitted: boolean,
) {
  // AI 编辑注释：用途说明和金额一样只在 draft / 待提交阶段承担编辑职责；
  // submitted 卡片中的文本必须冻结为后端已受理时的值，避免用户在历史消息里改出
  // 一个不会写回审批对象的“假草稿”，造成聊天卡片和审批详情事实不一致。
  return createElement(
    "label",
    { className: "grid gap-2" },
    createElement(
      "span",
      { className: `text-[12px] font-extrabold leading-4 ${APPROVAL_SUBMIT_LABEL_TEXT_CLASS_NAME}` },
      copy.descriptionLabels[entry.ticketType],
    ),
    createElement("textarea", {
      "aria-readonly": isSubmitted || undefined,
      className: [
        "min-h-[76px] resize-y rounded-[12px] border border-[color:var(--line)] px-4 py-3 text-[14px] font-extrabold leading-6 text-[color:var(--ink)] outline-none",
        isSubmitted
          ? "cursor-not-allowed bg-[color:var(--surface)] opacity-90"
          : "bg-white focus:border-[color:var(--accent)] focus:ring-2 focus:ring-[color:var(--accent)]/20",
      ].join(" "),
      disabled: isSubmitted,
      onChange: isSubmitted
        ? undefined
        : (event: ChangeEvent<HTMLTextAreaElement>) => onDescriptionChange(event.currentTarget.value),
      readOnly: isSubmitted,
      rows: 3,
      // AI 编辑注释：用途说明是用户可编辑的正文输入，字号需与金额输入保持 14px。
      // 使用内联字号和圆角作为兜底，防止 textarea 被浏览器默认或外层消息样式覆盖成直角。
      style: { borderRadius: "12px", fontSize: "14px" },
      value: descriptionValue,
    }),
  );
}

function renderEvidence(
  copy: MainChatApprovalSubmitCardCopy,
  entry: MainChatApprovalSubmitEntry,
  onReviewEvidenceRow: (rowId: string) => void,
  isSubmitted: boolean,
) {
  const evidenceRows = normalizeSubmittedEvidenceRows(
    isSubmitted ? "submitted" : entry.cardStatus,
    entry.evidenceRows,
  );
  // AI 编辑注释：凭证处理结果改为原型中的文件列表语义。
  // 表头只保留给读屏与既有 contract 测试，视觉层不再展示表格头，
  // 避免宽屏下退回“后台表格”观感。
  return createElement(
    "section",
    { className: "grid gap-4" },
    createElement(
      "div",
      null,
      createElement("h4", { className: "text-[18px] font-extrabold leading-6" }, copy.evidenceTitle),
      createElement(
        "p",
        { className: `mt-2 text-[12px] font-bold leading-5 ${APPROVAL_SUBMIT_HELPER_TEXT_CLASS_NAME}` },
        copy.evidenceDescription,
      ),
      createElement(
        "div",
        { className: "sr-only" },
        `${copy.evidenceColumnLabels.source} ${copy.evidenceColumnLabels.fields} ${copy.evidenceColumnLabels.status}`,
      ),
    ),
    createElement(
      "div",
      { className: "grid gap-3" },
      evidenceRows.map((row) => renderEvidenceRow(copy, row, onReviewEvidenceRow)),
    ),
  );
}

function renderEvidenceRow(
  copy: MainChatApprovalSubmitCardCopy,
  row: MainChatApprovalSubmitEvidenceRow,
  onReviewEvidenceRow: (rowId: string) => void,
) {
  const riskReasons = buildEvidenceDisplayRiskReasons(copy, row);
  const displayRiskReasons =
    row.status === "needs_review" ? buildEvidenceReviewReasons(copy, row) : riskReasons;
  return createElement(
    "div",
    {
      className:
        "grid gap-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)] px-4 py-3 md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1.2fr)_auto] md:items-center",
      key: row.id,
    },
    createElement(
      "span",
      {
        "aria-label": `${readEvidenceFileTypeIconLabel(row)} 凭证`,
        className:
          "inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-[8px] bg-[color:var(--ink)] text-[11px] font-extrabold text-white",
      },
      readEvidenceFileTypeIconLabel(row),
    ),
    createElement(
      "div",
      { className: "min-w-0" },
      createElement(
        "p",
        { className: "break-words text-[14px] font-extrabold leading-5" },
        row.fileName ?? row.sourceName,
      ),
      // AI 编辑注释：用户补充要求恢复文件类型图标，因此左侧重新保留一个紧凑图标块。
      // 这里仍让文件名占据主信息列，并且只在后端返回真实风险原因时补提示，
      // 避免为了恢复图标又把商户/类型或 OCR 过程文案重新塞回列表主展示。
      riskReasons.length > 0
        ? createElement(
            "p",
            {
              className: `mt-2 break-words text-[12px] font-bold leading-5 ${APPROVAL_SUBMIT_META_TEXT_CLASS_NAME}`,
            },
            displayRiskReasons.join(" · "),
          )
        : null,
    ),
    createElement(
      "div",
      { className: "min-w-0" },
      createElement(
        "p",
        { className: "break-words text-[14px] font-extrabold leading-5" },
        buildEvidencePrimaryLine(copy, row),
      ),
      createElement(
        "p",
        {
          className: `mt-1 break-words text-[12px] font-bold leading-5 ${APPROVAL_SUBMIT_META_TEXT_CLASS_NAME}`,
        },
        buildEvidenceSecondaryLine(copy, row),
      ),
      renderEvidenceCategoryMeta(copy, row),
    ),
    createElement(
      "div",
      { className: "flex flex-wrap items-center justify-start gap-2 md:justify-end" },
      row.status === "needs_review"
        ? createElement(
            "button",
            {
              className: `${evidenceBadgeButtonClassName(row.status)} min-w-[92px] justify-center px-5 py-1.5 text-[13px]`,
              onClick: () => onReviewEvidenceRow(row.id),
              style: {
                backgroundColor: "var(--warning-soft)",
                borderColor: "var(--warning-soft)",
                borderRadius: "var(--radius-pill)",
                color: "var(--warning-foreground)",
                fontSize: "13px",
                lineHeight: "18px",
              },
              type: "button",
            },
            row.statusLabel ?? resolveEvidenceStatusLabel(copy, row.status),
          )
        : createElement(
            Badge,
            {
              className: "min-w-[92px] justify-center px-4 py-1.5 text-[13px]",
              // AI 编辑注释：凭证状态 badge 需要和顶部 ticket 状态标签保持同一视觉尺度。
              // Review 状态本身就是动作入口，非 Review 状态才继续使用纯展示 Badge。
              style: { fontSize: "13px", lineHeight: "18px" },
              variant: evidenceBadgeVariant(row.status),
            },
            row.statusLabel ?? resolveEvidenceStatusLabel(copy, row.status),
          ),
    ),
  );
}

function renderEvidenceReviewDialog({
  copy,
  draft,
  onChange,
  onClose,
  onSubmit,
  row,
  submitState,
}: {
  copy: MainChatApprovalSubmitCardCopy;
  draft: MainChatApprovalEvidenceReviewDraft;
  onChange: (key: MainChatApprovalEvidenceReviewFieldKey, value: string) => void;
  onClose: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  row: MainChatApprovalSubmitEvidenceRow;
  submitState: { message?: string; status: "failed" | "idle" | "saving" };
}) {
  return createElement(MainChatApprovalEvidenceReviewDialog, {
    copy,
    draft,
    onChange,
    onClose,
    onSubmit,
    row,
    submitState,
  });
}

function renderConfirmation({
  copy,
  entry,
  isSubmitting,
  onCancelConfirmation,
  onRequestSubmit,
  submitDisabled,
}: {
  copy: MainChatApprovalSubmitCardCopy;
  entry: MainChatApprovalSubmitEntry;
  isSubmitting: boolean;
  onCancelConfirmation: () => void;
  onRequestSubmit: () => void;
  submitDisabled: boolean;
}) {
  return createElement(
    "section",
    { className: "rounded-[8px] border border-warning-soft bg-warning-soft px-3 py-3" },
    createElement("h4", { className: "text-[14px] font-extrabold text-warning-foreground" }, copy.confirmTitle),
    createElement(
      "p",
      { className: "mt-1 text-[12px] font-bold leading-5 text-warning-foreground" },
      copy.riskIntro,
    ),
    createElement(
      "ul",
      { className: "mt-2 grid gap-1 text-[12px] font-bold text-warning-foreground" },
      [...entry.riskReasons, ...entry.missingFields].map((reason) =>
        createElement("li", { className: "break-words", key: reason }, reason),
      ),
    ),
    createElement(
      "div",
      { className: "mt-3 flex flex-wrap justify-end gap-2" },
      createElement(Button, { onClick: onCancelConfirmation, size: "sm", type: "button", variant: "outline" }, copy.cancel),
      createElement(
        Button,
        { disabled: submitDisabled, onClick: onRequestSubmit, size: "sm", type: "button" },
        isSubmitting ? copy.submitting : copy.confirmSubmit,
      ),
    ),
  );
}

function renderActions({
  approvalDetailHref,
  confirmationOpen,
  copy,
  isSubmitted,
  isSubmitting,
  onOpenApprovalDetail,
  onRequestSubmit,
  showSubmitAction,
  submitDisabled,
}: {
  approvalDetailHref: string | undefined;
  confirmationOpen: boolean;
  copy: MainChatApprovalSubmitCardCopy;
  isSubmitted: boolean;
  isSubmitting: boolean;
  onOpenApprovalDetail: () => void;
  onRequestSubmit: () => void;
  showSubmitAction: boolean;
  submitDisabled: boolean;
}) {
  return createElement(
    "div",
    { className: "flex flex-wrap items-center gap-2" },
    showSubmitAction && !isSubmitted && !confirmationOpen
      ? createElement(
          Button,
          {
            // AI 编辑注释：提交按钮是卡片底部唯一主动作，但不应压过表单正文。
            // 这里显式使用 12px 圆角和 14px 正文字号，只保留足够点击面积；
            // 同时用 inline borderRadius 压过 toolbarActive 的胶囊圆角，避免视觉上看起来没有变化。
            // 再补 fontSize/lineHeight 兜底，是为了避免共享 Button 默认字号在宿主里把中文按钮文字放大。
            className: "min-h-11 min-w-[160px] rounded-[12px] px-5 text-[14px] font-bold text-white",
            disabled: submitDisabled,
            onClick: onRequestSubmit,
            size: "default",
            style: {
              backgroundColor: "var(--ink)",
              borderColor: "var(--ink)",
              borderRadius: "12px",
              color: "#fff",
              fontSize: "14px",
              lineHeight: "20px",
            },
            type: "button",
            variant: "toolbarActive",
          },
          isSubmitting ? copy.submitting : copy.submitApproval,
        )
      : null,
    isSubmitted && approvalDetailHref
        ? createElement(
          Button,
          {
            // AI 编辑注释：提交后只保留详情入口，它仍属于 P05-A 卡片的主操作区。
            // 显式 12px 圆角和 14px 字号让它与提交按钮、输入框保持同一控件语言，避免落回基础按钮的直角外观。
            // 这里继续加上内联 fontSize/lineHeight 兜底，是因为共享 Button 自带默认字号；
            // 一旦宿主样式或工具栏尺寸类覆盖 Tailwind 文本类，详情入口就会重新显得偏大，不符合审批卡 PRD 的 14px 要求。
            className: "min-h-11 rounded-[12px] px-5 text-[14px] font-bold",
            onClick: onOpenApprovalDetail,
            size: "sm",
            style: { borderRadius: "12px", fontSize: "14px", lineHeight: "20px" },
            type: "button",
            variant: "outline",
          },
          copy.detailLink,
        )
      : null,
  );
}

function isApprovalDraftNoLongerEditableFailure(submitState: MainChatApprovalSubmitState) {
  // AI 编辑注释：`approval draft is no longer editable` 表示同一审批单已经离开 draft，
  // 常见场景是用户重复点击或历史消息回放。它不是可重试的提交失败，
  // 因此前端必须收起提交按钮，避免用户继续对同一草稿重复发起正式提交。
  return (
    submitState.status === "failed" &&
    submitState.statusCode === 409 &&
    submitState.message.toLowerCase().includes("approval draft is no longer editable")
  );
}

function resolveStateDescriptionKey(
  cardStatus: MainChatApprovalSubmitCardStatus,
  submitState: MainChatApprovalSubmitState,
) {
  if (submitState.status === "submitted") {
    return "submitted";
  }
  if (submitState.status === "failed") {
    return "submit_failed";
  }
  return cardStatus;
}

function resolveHeaderBadgeLabel(
  copy: MainChatApprovalSubmitCardCopy,
  entry: MainChatApprovalSubmitEntry,
  submitState: MainChatApprovalSubmitState,
) {
  if (submitState.status === "submitted") {
    return resolveResultStatusLabel(copy, {
      currentNode: submitState.resultCurrentNode,
      status: submitState.resultStatus,
    });
  }
  if (entry.cardStatus === "submitted") {
    // AI 编辑注释：已提交卡片如果带有 current_node，必须优先按节点翻译 badge。
    // badge 的业务含义是“当前轮到哪个节点处理”，而不是展示底层状态编码。
    return resolveResultStatusLabel(copy, {
      currentNode: entry.approvalCurrentNode,
      status: entry.approvalStatus,
    });
  }
  // AI 编辑注释：其余 cardStatus 都还停留在同一张 draft 审批草稿上。
  // `stale` / `forbidden` / `ocr_failed` / `submit_failed` 表示“为什么当前不能继续提交”，
  // 这些原因应留在标题下方提示文案，不应覆盖 badge 的审批阶段语义。
  return copy.cardStatusLabels.draft;
}

function resolveTicketTitle(copy: MainChatApprovalSubmitCardCopy, entry: MainChatApprovalSubmitEntry) {
  const trimmedTitle = entry.ticketTitle.trim();
  // 后端 ticket id 是幂等与提交动作的内部标识，不能直接出现在
  // Main Chat 用户可见标题里；当后端暂未提供业务标题时，按卡片类型使用 PRD 原型标题。
  if (!trimmedTitle || trimmedTitle === entry.ticketId) {
    return copy.ticketTitleFallbacks[entry.ticketType];
  }
  return trimmedTitle;
}

function approvalSubmitFieldValueMap(
  entry: MainChatApprovalSubmitEntry,
  applicantDisplayName?: string | null,
) {
  const fieldValues = new Map<MainChatApprovalSubmitFieldKey, string>();
  // AI 编辑注释：P05-A 要求报销和外部服务购买卡保留固定字段位。
  // entry.topFields 仍只承接后端有值字段；渲染层用 map 补齐空位，避免缺字段时 UI 结构漂移。
  for (const field of entry.topFields) {
    fieldValues.set(field.key, field.value);
  }
  if (entry.paymentAccount) {
    fieldValues.set("paymentAccount", entry.paymentAccount);
  }
  const applicant = applicantDisplayName?.trim();
  if (applicant) {
    fieldValues.set("applicant", applicant);
  }
  return fieldValues;
}

function parseApprovalAmountMinor(value: string) {
  const normalized = normalizeApprovalAmountInput(value);
  if (!normalized) {
    return null;
  }
  const amount = Number(normalized);
  if (!Number.isFinite(amount) || amount <= 0) {
    return null;
  }
  return Math.round(amount * 100);
}

function normalizeApprovalAmountInput(value: string) {
  // 中文注释：金额输入只做提交前的显示层归一化，保持同一币种下的十进制金额；
  // 是否能作为正式审批金额仍由后端 `amount_minor` 契约和提交校验决定。
  const compactValue = value.trim().replace(/\s/g, "");
  if (!compactValue) {
    return null;
  }
  if (compactValue.includes(".") && compactValue.includes(",")) {
    return compactValue.replace(/,/g, "");
  }
  return compactValue.replace(",", ".");
}

function buildEvidenceDetailValues(row: MainChatApprovalSubmitEvidenceRow) {
  return {
    amount: row.amountDisplay ?? readExtractedEvidenceValue(row.extractedFields, ["amount_ttc", "amount"]),
    date: row.dateLabel ?? readExtractedEvidenceValue(row.extractedFields, ["invoice_date", "date"]),
  };
}

function buildEvidencePrimaryLine(
  copy: MainChatApprovalSubmitCardCopy,
  row: MainChatApprovalSubmitEvidenceRow,
) {
  // AI 编辑注释：用户现在要求凭证列表主摘要只保留金额，不再展示商户或类型。
  // 这里继续只从后端 evidence row / extracted_fields 白名单拿金额，避免前端从
  // 文件名、聊天文案或其它非正式上下文推导财务事实，保证展示裁剪不改变真相源边界。
  const values = buildEvidenceDetailValues(row);
  return values.amount ?? copy.fieldEmptyValue;
}

function buildEvidenceSecondaryLine(
  copy: MainChatApprovalSubmitCardCopy,
  row: MainChatApprovalSubmitEvidenceRow,
) {
  const values = buildEvidenceDetailValues(row);
  // AI 编辑注释：第二行同步收口为“日期”单值展示，和 Teams 端保持一致。
  // 缺失时统一回退到“待补充”，避免继续拼出“日期/类型”标签造成视觉噪音。
  return values.date ?? copy.fieldEmptyValue;
}

function renderEvidenceCategoryMeta(
  copy: MainChatApprovalSubmitCardCopy,
  row: MainChatApprovalSubmitEvidenceRow,
) {
  const category = row.categoryId ?? row.suggestedCategoryId;
  const pcg = row.pcgAccount ?? row.suggestedPcgCode;
  const items = [
    category ? `${copy.evidenceFieldLabels.category_id} ${category}` : null,
    pcg ? `${copy.evidenceFieldLabels.pcg_account} ${pcg}` : null,
  ].filter(Boolean);
  if (items.length === 0) {
    return null;
  }
  // AI 编辑注释：这里仅展示后端返回的建议分类字段，避免前端自行推导 PCG。
  // 文案使用“建议”标签，防止用户把 OCR metadata 误读为已完成正式分类。
  return createElement(
    "p",
    {
      className: `mt-1 break-words text-[12px] font-bold leading-5 ${APPROVAL_SUBMIT_META_TEXT_CLASS_NAME}`,
    },
    items.join(" · "),
  );
}

function readEvidenceFileTypeIconLabel(row: MainChatApprovalSubmitEvidenceRow) {
  // AI 编辑注释：Web 卡片恢复的是“文件类型图标”而不是新的业务字段。
  // 因此优先复用后端已给出的 fileType；缺失时只从文件名后缀做最小显示兜底，
  // 不读取聊天文案，也不把后缀推导成新的审批或财务语义。
  const explicitFileType = row.fileType?.trim().toUpperCase();
  if (explicitFileType) {
    return explicitFileType;
  }
  const sourceName = (row.fileName ?? row.sourceName).trim();
  const dotIndex = sourceName.lastIndexOf(".");
  if (dotIndex >= 0 && dotIndex + 1 < sourceName.length) {
    return sourceName.slice(dotIndex + 1).toUpperCase();
  }
  return "FILE";
}

function readExtractedEvidenceValue(fields: string[], candidateKeys: string[]) {
  const normalizedCandidates = new Set(candidateKeys.map(normalizeEvidenceFieldKey));
  for (const field of fields) {
    const separatorIndex = field.indexOf(":");
    if (separatorIndex <= 0) {
      continue;
    }
    const key = normalizeEvidenceFieldKey(field.slice(0, separatorIndex));
    if (normalizedCandidates.has(key)) {
      const value = field.slice(separatorIndex + 1).trim();
      if (value) {
        return value;
      }
    }
  }
  return null;
}

function normalizeEvidenceFieldKey(value: string) {
  return value.trim().toLowerCase().replace(/\s+/g, "_");
}

function resolveEvidenceStatusLabel(copy: MainChatApprovalSubmitCardCopy, status: string) {
  if (Object.prototype.hasOwnProperty.call(copy.statusLabels, status)) {
    return copy.statusLabels[status as MainChatApprovalEvidenceStatus];
  }
  return copy.statusLabels.unknown;
}

function evidenceBadgeVariant(status: MainChatApprovalEvidenceStatus) {
  if (status === "confirmed" || status === "recognized") {
    return "success";
  }
  if (status === "failed" || status === "hint") {
    return "destructive";
  }
  if (status === "processing" || status === "pending") {
    return "warning";
  }
  if (status === "unknown") {
    return "default";
  }
  return "warning";
}

function evidenceBadgeButtonClassName(status: MainChatApprovalEvidenceStatus) {
  // AI 编辑注释：Review 状态既是状态标记也是唯一动作入口，视觉上必须沿用
  // Badge 的 warning pill，而不是另起一个右侧按钮，避免用户看到两个 Review。
  if (status === "confirmed" || status === "recognized") {
    return "inline-flex min-h-7 items-center rounded-pill border border-success-soft bg-success-soft font-extrabold text-success-foreground transition-colors hover:brightness-95";
  }
  if (status === "processing" || status === "pending" || status === "unknown") {
    return "inline-flex min-h-7 items-center rounded-pill border border-line bg-surface font-extrabold text-ink transition-colors hover:brightness-95";
  }
  return "appearance-none inline-flex min-h-7 items-center rounded-pill border border-warning-soft bg-warning-soft font-extrabold text-warning-foreground transition-colors hover:brightness-95";
}

function resolveResultStatusLabel(
  copy: MainChatApprovalSubmitCardCopy,
  result: {
    currentNode?: string | null;
    status?: string | null;
  },
) {
  const currentNode = normalizeApprovalResultLabelKey(result.currentNode);
  if (currentNode && Object.prototype.hasOwnProperty.call(copy.resultStatusLabels, currentNode)) {
    return copy.resultStatusLabels[currentNode as MainChatApprovalResultStatus];
  }

  const status = normalizeApprovalResultLabelKey(result.status);
  if (status && Object.prototype.hasOwnProperty.call(copy.resultStatusLabels, status)) {
    return copy.resultStatusLabels[status as MainChatApprovalResultStatus];
  }
  return copy.cardStatusLabels.submitted;
}

function normalizeApprovalResultLabelKey(value?: string | null) {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function readApprovalDetailHref(submitState: MainChatApprovalSubmitState) {
  return submitState.status === "submitted" ? submitState.approvalDetailHref : undefined;
}
