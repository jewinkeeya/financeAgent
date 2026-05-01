"use client";

import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Badge, Button, ConfirmationDialog } from "@keeya/ui";
import type {
  ApprovalTicketDetailResponseContract,
  AuthSessionContext,
} from "@keeya/contracts";

import { useAuth } from "@/auth/auth-provider";
import { StatusBadge } from "@/components/workspace/status-badge";
import { useWorkspaceAssistantArtifactContext } from "@/components/workspace/workspace-assistant-artifact-context";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { ApiError } from "@/lib/api-client";
import {
  type ApprovalDetailAction,
  type ApprovalDetailActionId,
  type ApprovalReturnTargetNode,
  approveApprovalTicket,
  // 旧 per-ticket WebSocket helper 已被全局单例替代；保留注释便于对照历史实现。
  // buildApprovalEventsWebSocketUrl,
  buildApprovalReturnTargetOptions,
  canCloseApprovalDetail,
  closeApprovalTicket,
  deleteApprovalDraftTicket,
  fetchApprovalDetail,
  getApprovalDetailActions,
  rejectApprovalTicket,
  returnApprovalTicket,
  saveApprovalDraftTicket,
  supplementApprovalTicket,
  submitApprovalDraftTicket,
} from "@/lib/approval-api";
import {
  formatApprovalCurrency,
  formatApprovalLabel,
  getApprovalTone,
  readWorkflowObjectList,
} from "@/lib/approvals-display";
import { subscribeApprovalMaterialUpdates } from "@/lib/approval-events-socket";
import { buildApprovalDetailHref } from "@/lib/approval-routes";
import { uploadSourceFile, validateUploadFile } from "@/lib/upload-task-api";
import { buildApprovalWorkspaceArtifactContext } from "@/lib/workspace-assistant-context";
import { NotFoundPage } from "@/pages/not-found-page";
import {
  buildVoucherInformationRows,
  type VoucherInformationRow,
} from "./approval-voucher-information";
import { renderApprovalDetailSkeleton } from "./approval-detail-skeleton";
import {
  type ApprovalSupplementUploadedFile,
  buildSupplementItems,
  renderApprovalSupplementActionPanel,
} from "./approval-supplement-actions";
import {
  renderApprovalAuditTrailSection,
  renderApprovalProcessProgressSection,
} from "./approval-timeline-sections";

const DETAIL_CARD_CLASS_NAME =
  "rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_16px_36px_rgba(56,86,151,0.09)]";
const DETAIL_FACT_FLOW_CLASS_NAME = "mt-4 grid grid-cols-1 gap-x-8 gap-y-4 sm:grid-cols-2";
const DETAIL_FACT_LABEL_CLASS_NAME =
  "text-xs font-semibold uppercase text-[color:var(--muted)]";

type ApprovalTranslator = ReturnType<typeof useTranslations>;
type ApprovalFactRow = { label: string; value: string };

export default function ApprovalDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const locale = useLocale();
  const { authContext } = useAuth();
  const t = useTranslations("approval");
  const tList = useTranslations("approvalsList");
  const isTeamsSurface = location.pathname.startsWith("/teams/");
  const approvalDetailBasePath = isTeamsSurface ? "/teams/approvals" : "/app/approvals";
  const approvalsListHref = approvalDetailBasePath;

  const [detail, setDetail] = useState<ApprovalTicketDetailResponseContract | null>(null);
  const [comment, setComment] = useState("");
  const [returnTargetNode, setReturnTargetNode] =
    useState<ApprovalReturnTargetNode>("applicant_supplement");
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [hasPendingMaterialUpdate, setHasPendingMaterialUpdate] = useState(false);
  const [pendingConfirmationActionId, setPendingConfirmationActionId] =
    useState<ApprovalDetailActionId | null>(null);
  const [pendingDraftDeletionConfirmation, setPendingDraftDeletionConfirmation] =
    useState(false);
  const [draftAmountInput, setDraftAmountInput] = useState("");
  const [draftPurposeInput, setDraftPurposeInput] = useState("");
  const [draftSaveStatus, setDraftSaveStatus] = useState<"idle" | "saved" | "saving">("idle");
  const [supplementUploadedFiles, setSupplementUploadedFiles] = useState<ApprovalSupplementUploadedFile[]>([]);
  const [isSupplementUploading, setIsSupplementUploading] = useState(false);
  const [pendingSupplementCloseConfirmation, setPendingSupplementCloseConfirmation] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const currentTicketVersionRef = useRef<number | null>(null);
  const assistantArtifactContext = useMemo(
    () =>
      detail
        ? buildApprovalWorkspaceArtifactContext({
            detail,
            locale,
          })
        : null,
    [detail, locale],
  );

  // AI 编辑注释：审批详情页把当前票据状态、节点、金额和证据引用发布给 workspace shell。
  // 右侧助手只读取这个只读摘要，不接触 comment、草稿输入或可执行审批动作参数。
  useWorkspaceAssistantArtifactContext(assistantArtifactContext);

  useEffect(() => {
    setDraftSaveStatus("idle");
  }, [id]);

  useEffect(() => {
    if (!detail) {
      return;
    }
    const returnTargetOptions = buildApprovalReturnTargetOptions(detail);
    if (!returnTargetOptions.some((option) => option.value === returnTargetNode)) {
      setReturnTargetNode("applicant_supplement");
    }
  }, [detail, returnTargetNode]);

  useEffect(() => {
    if (!detail || !isApplicantEditableApproval(detail, authContext)) {
      return;
    }
    // draft 与退回补件详情都允许申请人修正金额和用途说明。
    // 输入框初始值只从后端 detail 版本同步；用户编辑后不会被本地格式化函数重新解释成业务事实。
    setDraftAmountInput(formatDraftAmountInput(detail.ticket.amount_minor));
    setDraftPurposeInput(readDraftPurposeInput(detail));
  }, [
    authContext?.actor.id,
    authContext?.user.id,
    detail?.ticket.amount_minor,
    detail?.ticket.current_node,
    detail?.ticket.id,
    detail?.ticket.status,
    detail?.ticket.ticket_version,
    detail,
  ]);

  useEffect(() => {
    if (detail?.ticket.status !== "pending_supplemental") {
      setSupplementUploadedFiles([]);
      setPendingSupplementCloseConfirmation(false);
    }
  }, [detail?.ticket.id, detail?.ticket.status]);

  useEffect(() => {
    currentTicketVersionRef.current = detail?.ticket.ticket_version ?? null;
  }, [detail?.ticket.ticket_version]);

  useEffect(() => {
    if (!id) {
      setNotFound(true);
      return;
    }
    const ticketId = id;
    let active = true;

    async function loadDetail() {
      // 审批详情页统一以后端 detail 聚合结果为准。
      // 页面上看到的审批单、凭证摘要、时间线和动作入口必须来自同一次读取，避免跨版本拼装。
      setIsLoading(true);

      try {
        const nextDetail = await fetchApprovalDetail(ticketId);
        if (!active) {
          return;
        }
        setDetail(nextDetail);
        setHasPendingMaterialUpdate(false);
        setError(null);
        setNotFound(false);
      } catch (loadError) {
        if (!active) {
          return;
        }
        if (loadError instanceof ApiError && loadError.status === 404) {
          setNotFound(true);
        } else {
          setError(getErrorMessage(loadError, t("noWorkflowContext")));
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadDetail();

    return () => {
      active = false;
    };
  }, [id, t]);

  useEffect(() => {
    // 详情页允许从无角色旧入口进入，但加载到后端状态后会立即收敛到 canonical path。
    // canonical path 只在展示层带 role/draft 语义，后端读取仍使用干净的 ticket id。
    const nextHref = buildApprovalDetailHref(
      detail?.ticket.id,
      authContext?.actor.role,
      detail?.ticket.status,
      approvalDetailBasePath,
    );
    if (nextHref && location.pathname !== nextHref) navigate(nextHref, { replace: true });
  }, [approvalDetailBasePath, authContext?.actor.role, detail?.ticket.id, detail?.ticket.status, location.pathname, navigate]);

  async function reloadDetail() {
    if (!id) {
      return;
    }
    const ticketId = id;
    const nextDetail = await fetchApprovalDetail(ticketId);
    setDetail(nextDetail);
    setHasPendingMaterialUpdate(false);
  }

  useEffect(() => {
    if (!id) {
      return;
    }
    // 详情页不创建 WebSocket 连接，只把当前 ticket 注册到全局事件通道。
    // 收到更高 ticket_version 时先阻止继续审批，用户刷新后再按最新详情操作。
    return subscribeApprovalMaterialUpdates(id, (payload) => {
      const currentTicketVersion = currentTicketVersionRef.current;
      if (currentTicketVersion !== null && payload.ticketVersion <= currentTicketVersion) {
        return;
      }
      setHasPendingMaterialUpdate(true);
      setError(payload.changeSummary);
    });
  }, [id]);

  // 旧实现保留为注释：它会在详情页 mount 时直接创建 per-ticket WebSocket，
  // 并触发后端完整详情校验。当前已改为 workspace 全局单例 + subscribe 授权。
  // useEffect(() => {
  //   if (!id) {
  //     return;
  //   }
  //   const websocket = new WebSocket(buildApprovalEventsWebSocketUrl(id));
  //   websocket.onmessage = (event) => {
  //     const payload = parseMaterialUpdatedEvent(event.data);
  //     if (!payload) {
  //       return;
  //     }
  //     setDetail((current) => {
  //       if (!current) {
  //         return current;
  //       }
  //       if (payload.ticketVersion <= current.ticket.ticket_version) {
  //         return current;
  //       }
  //       return current;
  //     });
  //     setHasPendingMaterialUpdate(true);
  //     setError(payload.changeSummary);
  //   };
  //   return () => {
  //     websocket.close();
  //   };
  // }, [id]);

  async function handleAction(action: ApprovalDetailActionId | "close") {
    if (!id) {
      return;
    }
    const ticketId = id;
    const ticketVersion = detail?.ticket.ticket_version ?? 1;
    if (hasPendingMaterialUpdate) {
      setError(t("reloadDetail"));
      return;
    }

    // 页面按钮只负责准确发送动作与补充参数。
    // 当前节点是否允许、角色是否可操作、动作后会迁移到哪里，全部继续以后端审批状态机判定为准。
    setIsSubmitting(true);
    try {
      if (action === "approve") {
        await approveApprovalTicket(ticketId, {
          comment: comment.trim() || undefined,
          ticket_version: ticketVersion,
        });
      } else if (action === "reject") {
        await rejectApprovalTicket(ticketId, {
          comment: comment.trim() || undefined,
          ticket_version: ticketVersion,
        });
      } else if (action === "return") {
        await returnApprovalTicket(ticketId, {
          comment: comment.trim() || undefined,
          return_target_node: returnTargetNode,
          ticket_version: ticketVersion,
        });
      } else {
        await closeApprovalTicket(ticketId, { comment: comment.trim() || undefined });
      }
      await reloadDetail();
      setComment("");
      setReturnTargetNode("applicant_supplement");
      setError(null);
    } catch (actionError) {
      setError(getErrorMessage(actionError, t("decision")));
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleDraftSubmit() {
    if (!id || !detail) {
      return;
    }
    const payload = buildDraftEditPayload({
      amountInput: draftAmountInput,
      purposeInput: draftPurposeInput,
      ticketVersion: detail.ticket.ticket_version ?? 1,
    });
    if (!payload) {
      setError(t("draftAmountInvalid"));
      return;
    }

    // draft 详情页只负责把“提交申请”动作发给后端；金额、凭证状态、
    // 申请人和版本门禁都继续由 canonical draft submit API 判断。
    setIsSubmitting(true);
    try {
      await submitApprovalDraftTicket(id, payload);
      await reloadDetail();
      setError(null);
    } catch (draftError) {
      setError(getErrorMessage(draftError, t("submitDraftApproval")));
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleDraftSave() {
    if (!id || !detail || draftSaveStatus === "saving") {
      return;
    }
    const payload = buildDraftEditPayload({
      amountInput: draftAmountInput,
      purposeInput: draftPurposeInput,
      ticketVersion: detail.ticket.ticket_version ?? 1,
    });
    if (!payload) {
      setError(t("draftAmountInvalid"));
      return;
    }

    // 保存草稿复用后端 draft save API，只持久化申请人可编辑字段。
    // 审批状态推进、证据校验和审计动作仍留给正式提交接口处理。
    setDraftSaveStatus("saving");
    try {
      await saveApprovalDraftTicket(id, payload);
      await reloadDetail();
      setDraftSaveStatus("saved");
      setError(null);
    } catch (draftError) {
      setDraftSaveStatus("idle");
      setError(getErrorMessage(draftError, t("saveDraft")));
    }
  }

  async function handleDraftDelete() {
    if (!id || !detail) {
      return;
    }
    const ticketVersion = detail.ticket.ticket_version ?? 1;

    // 删除草稿走后端软删除：页面只在成功后回到列表，不在本地伪造删除结果。
    setIsSubmitting(true);
    try {
      await deleteApprovalDraftTicket(id, { ticket_version: ticketVersion });
      navigate("/app/approvals", { replace: true });
    } catch (draftError) {
      setPendingDraftDeletionConfirmation(false);
      setError(getErrorMessage(draftError, t("deleteDraft")));
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleSupplementUploadFiles(files: File[]) {
    if (!authContext) {
      setError(t("supplementUploadAuthRequired"));
      return;
    }
    setIsSupplementUploading(true);
    try {
      const uploadedFiles: ApprovalSupplementUploadedFile[] = [];
      for (const file of files) {
        const validation = validateUploadFile(file, "voucher");
        if (!validation.ok) {
          setError(
            validation.reason === "file_too_large"
              ? t("supplementUploadFileTooLarge")
              : t("supplementUploadUnsupportedFormat"),
          );
          return;
        }
        // 只把 SourceFile 引用绑定到补件请求；本地文件内容不进入审批状态或聊天上下文。
        const sourceFile = await uploadSourceFile({ authContext, file });
        uploadedFiles.push({
          fileName: sourceFile.original_filename ?? file.name,
          sourceFileId: sourceFile.source_file_id,
        });
      }
      setSupplementUploadedFiles((current) => [...current, ...uploadedFiles]);
      setError(null);
    } catch (uploadError) {
      setError(getErrorMessage(uploadError, t("supplementUploadFailed")));
    } finally {
      setIsSupplementUploading(false);
    }
  }

  async function handleSupplementResubmit() {
    if (!id || !detail) {
      return;
    }
    const payload = buildDraftEditPayload({
      amountInput: draftAmountInput,
      purposeInput: draftPurposeInput,
      ticketVersion: detail.ticket.ticket_version ?? 1,
    });
    if (!payload) {
      setError(t("draftAmountInvalid"));
      return;
    }
    setIsSubmitting(true);
    try {
      await supplementApprovalTicket(id, {
        ...payload,
        evidence_source_file_ids: supplementUploadedFiles.map((file) => file.sourceFileId),
        supplement_items: buildSupplementItems({
          currentAmountMinor: detail.ticket.amount_minor,
          currentPurpose: readDraftPurposeInput(detail),
          nextAmountMinor: payload.amount_minor,
          nextPurpose: payload.purpose_description,
          uploadedFileCount: supplementUploadedFiles.length,
        }),
      });
      await reloadDetail();
      setSupplementUploadedFiles([]);
      setError(null);
    } catch (supplementError) {
      setError(getErrorMessage(supplementError, t("resubmitApproval")));
    } finally {
      setIsSubmitting(false);
    }
  }

  if (notFound) {
    return <NotFoundPage />;
  }

  if (isLoading && !detail) {
    return renderApprovalDetailSkeleton(t);
  }

  if (!detail) {
    return (
      <div className="space-y-4">
        <ApprovalDetailHeader
          approvalsListHref={approvalsListHref}
          meta={t("noWorkflowContext")}
          t={t}
          title={t("approvalDetails")}
        />
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <p className="text-sm font-bold text-rose-700">{error ?? t("noWorkflowContext")}</p>
        </section>
      </div>
    );
  }

  const ocrEvidenceItems = readWorkflowObjectList(detail.workflow_context, "ocr_evidence_items");
  const approvalActions = getApprovalDetailActions(detail);
  const returnTargetOptions = buildApprovalReturnTargetOptions(detail);
  const canClose = canCloseApprovalDetail(detail);
  const pendingConfirmationAction =
    approvalActions.find((action) => action.id === pendingConfirmationActionId) ?? null;
  const isSubmittedByCurrentUser = isApprovalSubmittedByCurrentUser(detail, authContext);
  const applicantLabel = buildApprovalApplicantLabel(detail, authContext, isSubmittedByCurrentUser);
  const purposeDescription = buildApprovalPurposeDescription(detail);
  const informationRows = buildApprovalInformationRows(detail, t, tList, locale, applicantLabel);
  const approvalDetailHref = buildApprovalDetailHref(
    detail.ticket.id,
    authContext?.actor.role,
    detail.ticket.status,
    approvalDetailBasePath,
  );
  const voucherInformationRows = buildVoucherInformationRows({
    approvalId: detail.ticket.id,
    approvalDetailHref,
    detail,
    items: ocrEvidenceItems,
    locale,
    t,
  });
  const shouldShowSupplementPanel = isApplicantEditableApproval(detail, authContext)
    && detail.ticket.status === "pending_supplemental";
  const shouldShowActionPanel = !shouldShowSupplementPanel && (approvalActions.length > 0 || canClose);
  const isDraftBusy = isSubmitting || draftSaveStatus === "saving";

  if (detail.ticket.status === "draft") {
    // draft 是申请人保存后的待提交审批单，现在允许从 Approvals 详情进入。
    // 页面只提供提交和软删除两个申请人动作；正式审批的 approve/reject/return 面板仍隐藏，
    // 避免把未提交草稿误呈现成已经进入审批流的决策任务。
    return (
      <div className="space-y-4">
        <ApprovalDetailHeader
          action={
            <StatusBadge tone={getApprovalTone(detail.ticket.status)}>
              {formatApprovalLabel(detail.ticket.status)}
            </StatusBadge>
          }
          meta={buildApprovalDetailHeaderMeta(detail, locale, applicantLabel)}
          t={t}
          title={buildApprovalDetailTitle(detail, t, tList)}
        />

        {error ? (
          <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
            <p className="text-sm font-bold text-rose-700">{error}</p>
          </section>
        ) : null}

        <section className={DETAIL_CARD_CLASS_NAME}>
          <h2 className="text-base font-extrabold text-[color:var(--ink)]">
            {t("approvalInformation")}
          </h2>
          {renderApprovalDraftEditableFields({
            amountInput: draftAmountInput,
            disabled: isDraftBusy,
            onAmountChange: (nextValue) => {
              setDraftAmountInput(nextValue);
              setDraftSaveStatus("idle");
            },
            onPurposeChange: (nextValue) => {
              setDraftPurposeInput(nextValue);
              setDraftSaveStatus("idle");
            },
            purposeInput: draftPurposeInput,
            t,
            ticketCurrency: detail.ticket.currency,
          })}
          <div className={DETAIL_FACT_FLOW_CLASS_NAME}>
            {buildDraftReadOnlyInformationRows(detail, t, tList, applicantLabel).map((row) => (
              <div key={row.label}>
                <p className={DETAIL_FACT_LABEL_CLASS_NAME}>{row.label}</p>
                <p className="mt-1 break-words text-sm font-bold text-[color:var(--ink)]">
                  {row.value}
                </p>
              </div>
            ))}
          </div>
        </section>

        {renderVoucherInformationSection({
          rows: voucherInformationRows,
          t,
        })}

        {renderApprovalDraftActionPanel({
          draftSaveStatus,
          isSubmitting,
          onCancelDelete: () => setPendingDraftDeletionConfirmation(false),
          onDelete: handleDraftDelete,
          onRequestDelete: () => setPendingDraftDeletionConfirmation(true),
          onSave: handleDraftSave,
          onSubmit: handleDraftSubmit,
          pendingDraftDeletionConfirmation,
          t,
        })}
      </div>
    );
  }

  function handleRequestConfirmation(actionId: ApprovalDetailActionId | null) {
    if (!actionId) {
      setPendingConfirmationActionId(null);
      return;
    }
    const action = approvalActions.find((item) => item.id === actionId);
    if (!action) {
      return;
    }
    if (action.requiresComment && !comment.trim()) {
      // AI 编辑注释：Return 是正式退回动作，必须在提交前收集可审计原因。
      // 这里在前端先阻断一次，后端仍保留非空 comment 的最终门禁。
      setError(t("returnCommentRequired"));
      setPendingConfirmationActionId(null);
      return;
    }
    setPendingConfirmationActionId(action.id);
  }

  return (
    <div className="space-y-4">
      <ApprovalDetailHeader
        action={
          <StatusBadge tone={getApprovalTone(detail.ticket.status)}>
            {formatApprovalLabel(detail.ticket.status)}
          </StatusBadge>
        }
        approvalsListHref={approvalsListHref}
        meta={buildApprovalDetailHeaderMeta(detail, locale, applicantLabel)}
        t={t}
        title={buildApprovalDetailTitle(detail, t, tList)}
      />

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error}</p>
            <Button
              onClick={() => {
                void reloadDetail();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              {t("reloadDetail")}
            </Button>
          </div>
        </section>
      ) : null}

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">
          {t("approvalInformation")}
        </h2>
        {shouldShowSupplementPanel
          ? renderApprovalDraftEditableFields({
              amountInput: draftAmountInput,
              disabled: isSubmitting || isSupplementUploading,
              onAmountChange: setDraftAmountInput,
              onPurposeChange: setDraftPurposeInput,
              purposeInput: draftPurposeInput,
              t,
              ticketCurrency: detail.ticket.currency,
            })
          : null}
        <div className={DETAIL_FACT_FLOW_CLASS_NAME}>
          {(shouldShowSupplementPanel
            ? buildDraftReadOnlyInformationRows(detail, t, tList, applicantLabel)
            : informationRows
          ).map((row) => (
            <div key={row.label}>
              <p className={DETAIL_FACT_LABEL_CLASS_NAME}>{row.label}</p>
              <p className="mt-1 break-words text-sm font-bold text-[color:var(--ink)]">
                {row.value}
              </p>
            </div>
          ))}
        </div>
        {shouldShowSupplementPanel ? null : (
          <div className="mt-5">
            <p className={DETAIL_FACT_LABEL_CLASS_NAME}>{t("purposeDescription")}</p>
            <div className="mt-2 min-h-28 rounded-[8px] border border-[color:var(--line)] bg-[#f7f9fe] px-4 py-3 text-sm font-semibold leading-6 text-[color:var(--ink)]">
              {purposeDescription}
            </div>
          </div>
        )}
      </section>

      {renderVoucherInformationSection({
        rows: voucherInformationRows,
        t,
      })}

      {shouldShowSupplementPanel
        ? renderApprovalSupplementActionPanel({
            disabled: isSubmitting,
            isUploading: isSupplementUploading,
            onCancelClose: () => setPendingSupplementCloseConfirmation(false),
            onClose: () => handleAction("close"),
            onRequestClose: () => setPendingSupplementCloseConfirmation(true),
            onResubmit: handleSupplementResubmit,
            onUploadFiles: handleSupplementUploadFiles,
            pendingCloseConfirmation: pendingSupplementCloseConfirmation,
            t,
            uploadedFiles: supplementUploadedFiles,
          })
        : null}

      {shouldShowActionPanel
        ? renderApprovalActionPanel({
            approvalActions,
            canClose,
            comment,
            hasPendingMaterialUpdate,
            isSubmitting,
            onAction: handleAction,
            onCancelConfirmation: () => setPendingConfirmationActionId(null),
            onCommentChange: setComment,
            onRequestConfirmation: handleRequestConfirmation,
            onReturnTargetChange: setReturnTargetNode,
            pendingConfirmationAction,
            returnTargetNode,
            returnTargetOptions,
            t,
          })
        : null}

      {renderApprovalProcessProgressSection({ applicantLabel, detail, locale, t })}

      {renderApprovalAuditTrailSection({ applicantLabel, detail, locale, t })}
    </div>
  );
}

function ApprovalDetailHeader({
  action,
  approvalsListHref = "/app/approvals",
  meta,
  t,
  title,
}: {
  action?: ReactNode;
  approvalsListHref?: string;
  meta: string;
  t: ApprovalTranslator;
  title: string;
}) {
  // AI 编辑注释：审批详情标题区复用凭证详情的视觉语义：返回入口、主标题和一行摘要元信息。
  // 它不再使用卡片容器，避免详情页首屏看起来像嵌套表单，也避免把状态和业务主体割裂。
  return (
    <div className="space-y-3 px-1">
      <Link
        className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
        to={approvalsListHref}
      >
        <span aria-hidden="true" className="text-xl leading-none">
          ←
        </span>
        <span>{t("backToApprovals")}</span>
      </Link>

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-2">
          <h1 className="min-w-0 break-words text-[20px] font-extrabold text-[color:var(--ink)]">
            {title}
          </h1>
          <p className="text-[13px] font-semibold text-[color:var(--muted)]">{meta}</p>
        </div>
        {action ? <div className="shrink-0 pt-1">{action}</div> : null}
      </div>
    </div>
  );
}

function buildApprovalDetailTitle(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTranslator,
  tList: ApprovalTranslator,
) {
  // AI 编辑注释：审批详情标题应表达“这是什么审批单”，而不是供应商名或 UUID。
  // 这里复用列表页的 ticket type fallback，保证列表和详情对同一审批类型命名一致。
  const title = tList(`titleFallbacks.${detail.ticket.ticket_type}`);
  return title.includes("titleFallbacks.") ? t("defaultApprovalTitle") : title;
}

function buildApprovalDetailHeaderMeta(
  detail: ApprovalTicketDetailResponseContract,
  locale: string,
  applicantLabel: string,
) {
  return [
    applicantLabel,
    formatApprovalCurrency(detail.ticket.amount_minor, detail.ticket.currency, locale),
    formatApprovalLabel(detail.ticket.current_node),
  ].join(" · ");
}

function buildApprovalInformationRows(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTranslator,
  tList: ApprovalTranslator,
  locale: string,
  applicantLabel: string,
): ApprovalFactRow[] {
  const sourceDocumentLabel = buildApprovalSourceDocumentLabel(detail);
  return [
    { label: t("applicant"), value: applicantLabel },
    {
      label: t("amount"),
      value: formatApprovalCurrency(detail.ticket.amount_minor, detail.ticket.currency, locale),
    },
    { label: t("ticketType"), value: buildApprovalTicketTypeLabel(detail, tList) },
    { label: t("status"), value: formatApprovalLabel(detail.ticket.status) },
    { label: t("currentNode"), value: formatApprovalLabel(detail.ticket.current_node) },
    ...buildExternalServicePurchaseRows(detail, t),
    { label: t("sourceDocument"), value: sourceDocumentLabel },
  ];
}

function buildExternalServicePurchaseRows(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTranslator,
): ApprovalFactRow[] {
  if (detail.ticket.ticket_type !== "external_service_purchase") {
    return [];
  }
  const rows: Array<[Parameters<ApprovalTranslator>[0], string | null | undefined]> = [
    ["supplier", detail.ticket.counterparty_name],
    ["payeeAccountNumber", readWorkflowText(detail.workflow_context, ["payee_account_number"])],
    ["payeeBankCode", readWorkflowText(detail.workflow_context, ["payee_bank_code"])],
    ["contractRef", readWorkflowText(detail.workflow_context, ["contract_ref"])],
    ["quoteRef", readWorkflowText(detail.workflow_context, ["quote_ref"])],
    ["serviceType", readWorkflowText(detail.workflow_context, ["service_type"])],
  ];
  // 外采字段来自后端 workflow context；空值不占详情行，避免展示伪造占位事实。
  return rows.flatMap(([labelKey, value]) => (value ? [{ label: t(labelKey), value }] : []));
}

function buildDraftReadOnlyInformationRows(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTranslator,
  tList: ApprovalTranslator,
  applicantLabel: string,
): ApprovalFactRow[] {
  return [
    { label: t("applicant"), value: applicantLabel },
    { label: t("ticketType"), value: buildApprovalTicketTypeLabel(detail, tList) },
    { label: t("status"), value: formatApprovalLabel(detail.ticket.status) },
    { label: t("currentNode"), value: formatApprovalLabel(detail.ticket.current_node) },
    { label: t("sourceDocument"), value: buildApprovalSourceDocumentLabel(detail) },
  ];
}

function buildApprovalSourceDocumentLabel(detail: ApprovalTicketDetailResponseContract) {
  const evidenceItems = readWorkflowObjectList(detail.workflow_context, "ocr_evidence_items");
  const firstEvidence = evidenceItems[0];
  if (firstEvidence) {
    const sourceName = readString(firstEvidence.source_name);
    const invoiceNumber = readString(firstEvidence.invoice_number);
    const documentType = readString(firstEvidence.document_type);
    const visibleParts = detail.ticket.ticket_type === "customer_collection"
      ? [
          sourceName,
          readString(firstEvidence.customer_name),
          invoiceNumber,
          readString(firstEvidence.contract_number),
          readString(firstEvidence.bank_reference),
          readString(firstEvidence.material_type) ?? documentType,
        ]
      : [sourceName, invoiceNumber, documentType];
    // AI 编辑注释：回款审批的来源引用优先展示客户、发票/合同和银行引用等业务字段。
    // source_file_id 仍只用于追踪，不进入主展示，避免审批人把技术 ID 当成回款对象。
    const readableParts = visibleParts.filter(
      (value): value is string => Boolean(value),
    );
    if (readableParts.length > 0) {
      return readableParts.join(" · ");
    }
  }
  // AI 编辑注释：审批详情应优先展示文件名/发票号等业务可读引用；
  // 只有历史数据缺少 OCR evidence 或 external reference 时，才退回 source_doc_id，
  // 并且这个 UUID 只作为兜底追踪信息，不再是正常审批主字段。
  return detail.ticket.external_reference ?? detail.ticket.source_doc_id;
}

function buildApprovalTicketTypeLabel(
  detail: ApprovalTicketDetailResponseContract,
  tList: ApprovalTranslator,
) {
  // AI 编辑注释：详情页的类型行复用 Approvals 列表文案表，确保列表标题、详情标题
  // 和详情事实区对 `customer_collection` 使用同一回款语义；缺失键时才回退枚举格式化。
  const label = tList(`ticketTypeLabels.${detail.ticket.ticket_type}`);
  return label.includes("ticketTypeLabels.") ? formatApprovalLabel(detail.ticket.ticket_type) : label;
}

function buildApprovalApplicantLabel(
  detail: ApprovalTicketDetailResponseContract,
  authContext: AuthSessionContext | null,
  isSubmittedByCurrentUser: boolean,
) {
  // AI 编辑注释：detail contract 目前只稳定提供 applicant_id。
  // 如果申请人就是当前登录人，优先显示当前 session 的姓名/邮箱；否则退回后端上下文里可能存在的展示名。
  if (isSubmittedByCurrentUser) {
    return authContext?.user.name ?? authContext?.user.email ?? authContext?.actor.id ?? "—";
  }
  return (
    readWorkflowText(detail.workflow_context, ["applicant_label", "applicant_name", "applicant_email"])
    ?? detail.ticket.applicant_id
    ?? "—"
  );
}

function isApprovalSubmittedByCurrentUser(
  detail: ApprovalTicketDetailResponseContract,
  authContext: AuthSessionContext | null,
) {
  const applicantId = detail.ticket.applicant_id;
  return Boolean(
    applicantId
      && (applicantId === authContext?.actor.id || applicantId === authContext?.user.id),
  );
}

function isApplicantEditableApproval(
  detail: ApprovalTicketDetailResponseContract,
  authContext: AuthSessionContext | null,
) {
  if (!isApprovalSubmittedByCurrentUser(detail, authContext)) {
    return false;
  }
  if (detail.ticket.status === "draft") {
    return true;
  }
  return (
    detail.ticket.status === "pending_supplemental"
    && detail.ticket.current_node === "applicant_supplement"
  );
}

function buildApprovalPurposeDescription(detail: ApprovalTicketDetailResponseContract) {
  return (
    readWorkflowText(detail.workflow_context, ["purpose_description", "approval_intent"])
    ?? "—"
  );
}

function renderApprovalDraftEditableFields({
  amountInput,
  disabled,
  onAmountChange,
  onPurposeChange,
  purposeInput,
  t,
  ticketCurrency,
}: {
  amountInput: string;
  disabled: boolean;
  onAmountChange: (value: string) => void;
  onPurposeChange: (value: string) => void;
  purposeInput: string;
  t: ApprovalTranslator;
  ticketCurrency: string;
}) {
  return (
    <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-[minmax(220px,0.4fr)_minmax(0,1fr)]">
      <label className="min-w-0">
        <span className={DETAIL_FACT_LABEL_CLASS_NAME}>
          {buildDraftAmountLabel(t("amount"), ticketCurrency)}
        </span>
        <input
          className="mt-2 min-h-11 w-full rounded-[8px] border border-[color:var(--line)] bg-white px-4 text-sm font-extrabold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] disabled:cursor-not-allowed disabled:bg-[color:var(--surface)]"
          disabled={disabled}
          inputMode="decimal"
          onChange={(event) => onAmountChange(event.target.value)}
          value={amountInput}
        />
      </label>
      <label className="min-w-0">
        <span className={DETAIL_FACT_LABEL_CLASS_NAME}>{t("purposeDescription")}</span>
        <textarea
          className="mt-2 min-h-28 w-full resize-y rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-semibold leading-6 text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] disabled:cursor-not-allowed disabled:bg-[color:var(--surface)]"
          disabled={disabled}
          onChange={(event) => onPurposeChange(event.target.value)}
          value={purposeInput}
        />
      </label>
    </div>
  );
}

function renderVoucherInformationSection({
  rows,
  t,
}: {
  rows: VoucherInformationRow[];
  t: ApprovalTranslator;
}) {
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-extrabold text-[color:var(--ink)]">
            {t("voucherInformation")}
          </h2>
          <p className="mt-1 text-sm font-semibold text-[color:var(--muted)]">
            {t("voucherInformationDescription")}
          </p>
        </div>
      </div>
      {rows.length ? (
        <div className="mt-4 grid gap-3">
          {rows.map((row) => renderVoucherInformationItem(row, t))}
        </div>
      ) : (
        <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">
          {t("noVoucherInformation")}
        </p>
      )}
    </section>
  );
}

function renderVoucherInformationItem(row: VoucherInformationRow, t: ApprovalTranslator) {
  return (
    <div
      className="grid gap-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)] px-4 py-3 md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1.35fr)_auto] md:items-center"
      key={row.key}
    >
      <div className="min-w-0">
        <span
          aria-label={row.iconLabel}
          className="inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-[8px] bg-[color:var(--ink)] text-[11px] font-extrabold text-white"
        >
          {row.iconLabel}
        </span>
      </div>
      <div className="min-w-0">
        <p className="break-words text-[14px] font-extrabold leading-5 text-[color:var(--ink)]">
          {row.sourceTitle}
        </p>
        <p className="mt-1 break-words text-[12px] font-bold leading-5 text-[color:var(--muted)]">
          {row.sourceMeta}
        </p>
        {row.tagLabels.length ? (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {row.tagLabels.map((label) => (
              // AI 编辑注释：风险标签属于当前凭证的辅助决策信息，
              // 不能再以 SYS 行撑成另一条凭证数据；这里保持小号 badge，避免抢过文件名主信息。
              <Badge className="px-2 py-0.5 text-[11px]" key={label} variant="warning">
                {label}
              </Badge>
            ))}
          </div>
        ) : null}
      </div>
      <div className="min-w-0">
        <p className="break-words text-[14px] font-extrabold leading-5 text-[color:var(--ink)]">
          {row.primaryLine}
        </p>
        <p className="mt-1 break-words text-[12px] font-bold leading-5 text-[color:var(--muted)]">
          {row.secondaryLine}
        </p>
      </div>
      <div className="flex flex-wrap items-center justify-start gap-2 md:justify-end">
        {row.voucherDetailHref ? (
          <Button asChild className="min-w-[92px] px-4 py-1.5 text-[13px]" size="sm" variant="outline">
            <Link to={row.voucherDetailHref}>{t("voucherViewAction")}</Link>
          </Button>
        ) : (
          <Badge className="min-w-[92px] justify-center px-4 py-1.5 text-[13px]" variant={row.tone}>
            {row.statusLabel}
          </Badge>
        )}
      </div>
    </div>
  );
}

function renderApprovalDraftActionPanel({
  draftSaveStatus,
  isSubmitting,
  onCancelDelete,
  onDelete,
  onRequestDelete,
  onSave,
  onSubmit,
  pendingDraftDeletionConfirmation,
  t,
}: {
  draftSaveStatus: "idle" | "saved" | "saving";
  isSubmitting: boolean;
  onCancelDelete: () => void;
  onDelete: () => Promise<void>;
  onRequestDelete: () => void;
  onSave: () => Promise<void>;
  onSubmit: () => Promise<void>;
  pendingDraftDeletionConfirmation: boolean;
  t: ApprovalTranslator;
}) {
  const isBusy = isSubmitting || draftSaveStatus === "saving";
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("draftActions")}</h2>
      <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">
        {t("draftActionsDescription")}
      </p>
      <div className="mt-4 flex flex-wrap gap-3">
        <Button
          disabled={isBusy}
          onClick={() => {
            void onSave();
          }}
          type="button"
          variant="outline"
        >
          {draftSaveStatus === "saving" ? t("savingDraft") : t("saveDraft")}
        </Button>
        <Button
          disabled={isBusy}
          onClick={() => {
            void onSubmit();
          }}
          type="button"
        >
          {isSubmitting ? t("runningAction") : t("submitDraftApproval")}
        </Button>
        <Button
          disabled={isBusy}
          onClick={onRequestDelete}
          type="button"
          variant="outline"
        >
          {t("deleteDraft")}
        </Button>
      </div>
      {draftSaveStatus === "saved" ? (
        <p className="mt-3 text-sm font-bold text-emerald-700">{t("draftSaved")}</p>
      ) : null}
      <ConfirmationDialog
        cancelLabel={t("common.cancel")}
        confirmLabel={t("deleteDraft")}
        description={t("deleteDraftConfirmDescription")}
        onCancel={onCancelDelete}
        onConfirm={() => {
          onCancelDelete();
          void onDelete();
        }}
        open={pendingDraftDeletionConfirmation}
        title={t("deleteDraftConfirmTitle")}
      />
    </section>
  );
}

function buildDraftEditPayload({
  amountInput,
  purposeInput,
  ticketVersion,
}: {
  amountInput: string;
  purposeInput: string;
  ticketVersion: number;
}) {
  const amountMinor = parseDraftAmountMinor(amountInput);
  if (amountMinor === null) {
    return null;
  }
  return {
    amount_minor: amountMinor,
    purpose_description: purposeInput.trim(),
    ticket_version: ticketVersion,
  };
}

function formatDraftAmountInput(amountMinor: number) {
  return (amountMinor / 100).toFixed(2);
}

function readDraftPurposeInput(detail: ApprovalTicketDetailResponseContract) {
  return readWorkflowText(detail.workflow_context, ["purpose_description", "approval_intent"]) ?? "";
}

function buildDraftAmountLabel(baseLabel: string, currency: string | null) {
  return currency ? `${baseLabel} (${currency})` : baseLabel;
}

function parseDraftAmountMinor(value: string) {
  const normalized = normalizeDraftAmountInput(value);
  if (!normalized) {
    return null;
  }
  const amount = Number(normalized);
  if (!Number.isFinite(amount) || amount <= 0) {
    return null;
  }
  return Math.round(amount * 100);
}

function normalizeDraftAmountInput(value: string) {
  // 金额输入只在前端做十进制形态归一化，输出 cent 级整数给后端契约。
  // 是否能成为正式审批金额仍由 draft submit/save API 重新校验。
  const compactValue = value.trim().replace(/\s/g, "");
  if (!compactValue) {
    return null;
  }
  if (compactValue.includes(".") && compactValue.includes(",")) {
    return compactValue.replace(/,/g, "");
  }
  return compactValue.replace(",", ".");
}

function renderApprovalActionPanel({
  approvalActions,
  canClose,
  comment,
  hasPendingMaterialUpdate,
  isSubmitting,
  onAction,
  onCancelConfirmation,
  onCommentChange,
  onRequestConfirmation,
  onReturnTargetChange,
  pendingConfirmationAction,
  returnTargetNode,
  returnTargetOptions,
  t,
}: {
  approvalActions: ApprovalDetailAction[];
  canClose: boolean;
  comment: string;
  hasPendingMaterialUpdate: boolean;
  isSubmitting: boolean;
  onAction: (action: ApprovalDetailActionId | "close") => Promise<void>;
  onCancelConfirmation: () => void;
  onCommentChange: (value: string) => void;
  onRequestConfirmation: (action: ApprovalDetailActionId | null) => void;
  onReturnTargetChange: (value: ApprovalReturnTargetNode) => void;
  pendingConfirmationAction: ApprovalDetailAction | null;
  returnTargetNode: ApprovalReturnTargetNode;
  returnTargetOptions: ReturnType<typeof buildApprovalReturnTargetOptions>;
  t: ApprovalTranslator;
}) {
  const hasReturnAction = approvalActions.some((action) => action.id === "return");
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("approvalActions")}</h2>
      <div className="mt-4 grid gap-3">
        <label className="grid gap-2">
          <span className={DETAIL_FACT_LABEL_CLASS_NAME}>{t("decision")}</span>
          <textarea
            className="min-h-28 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-semibold leading-6 text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)]"
            onChange={(event) => onCommentChange(event.target.value)}
            placeholder={t("commentPlaceholder")}
            value={comment}
          />
        </label>
      </div>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        {approvalActions.map((actionConfig) => {
          const isDisabled = isSubmitting || hasPendingMaterialUpdate;
          const label = t(actionConfig.labelKey);
          return (
            <Button
              disabled={isDisabled}
              key={actionConfig.id}
              onClick={() => {
                // AI 编辑注释：审批详情页的二次确认必须使用产品内弹层，
                // 这样 Web/Desktop 能复用同一套视觉和文案，也避免浏览器原生 confirm 打断页面上下文。
                // Return 动作需要先校验通用评论框，目标节点则由右侧下拉框随请求一起提交。
                onRequestConfirmation(actionConfig.id);
              }}
              type="button"
              variant={actionConfig.variant}
            >
              {isSubmitting ? t("runningAction") : label}
            </Button>
          );
        })}
        {hasReturnAction ? (
          <label className="grid min-w-[220px] gap-2">
            <span className={DETAIL_FACT_LABEL_CLASS_NAME}>{t("returnTo")}</span>
            <select
              className="min-h-10 rounded-[8px] border border-[color:var(--line)] bg-white px-3 text-sm font-bold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] disabled:cursor-not-allowed disabled:bg-[color:var(--surface)]"
              disabled={isSubmitting || hasPendingMaterialUpdate}
              onChange={(event) => {
                onReturnTargetChange(event.target.value as ApprovalReturnTargetNode);
              }}
              value={returnTargetNode}
            >
              {returnTargetOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {t(option.labelKey)}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        {canClose ? (
          <Button
            disabled={isSubmitting || hasPendingMaterialUpdate}
            onClick={() => {
              void onAction("close");
            }}
            type="button"
            variant="outline"
          >
            {isSubmitting ? t("runningAction") : t("closeApproval")}
          </Button>
        ) : null}
      </div>
      <ConfirmationDialog
        cancelLabel={t("common.cancel")}
        confirmLabel={t("confirmActionConfirmButton")}
        description={t("confirmActionDescription")}
        onCancel={onCancelConfirmation}
        onConfirm={() => {
          if (!pendingConfirmationAction) {
            return;
          }
          // AI 编辑注释：确认按钮先收起弹层再触发正式动作，
          // 这样即使后端返回错误，页面也会回到统一的错误提示区，而不是把弹层停在半提交状态。
          onCancelConfirmation();
          void onAction(pendingConfirmationAction.id);
        }}
        open={Boolean(pendingConfirmationAction)}
        title={t("confirmActionTitle", {
          action: pendingConfirmationAction ? t(pendingConfirmationAction.labelKey) : "",
        })}
      />
    </section>
  );
}

function readWorkflowText(
  workflowContext: ApprovalTicketDetailResponseContract["workflow_context"],
  keys: string[],
) {
  for (const key of keys) {
    const value = workflowContext?.[key];
    if (typeof value === "string" && value.trim()) {
      return value;
    }
  }
  return null;
}

function getErrorMessage(error: unknown, fallback: string) {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

function readString(value: unknown) {
  return typeof value === "string" && value.trim() ? value : null;
}

// 旧 per-ticket WebSocket 事件解析逻辑保留为注释，方便和全局单例实现对照。
// type MaterialUpdatedEvent = {
//   changeSummary: string;
//   ticketVersion: number;
// };
//
// function parseMaterialUpdatedEvent(rawData: string): MaterialUpdatedEvent | null {
//   try {
//     const payload = JSON.parse(rawData) as {
//       change_summary?: unknown;
//       event_type?: unknown;
//       ticket_version?: unknown;
//     };
//     if (payload.event_type !== "approval.material_updated") {
//       return null;
//     }
//     if (typeof payload.ticket_version !== "number" || payload.ticket_version < 1) {
//       return null;
//     }
//     const changeSummary =
//       typeof payload.change_summary === "string" && payload.change_summary.trim()
//         ? payload.change_summary
//         : "Approval materials were updated. Please reload detail before deciding.";
//     return {
//       changeSummary,
//       ticketVersion: payload.ticket_version,
//     };
//   } catch {
//     return null;
//   }
// }
