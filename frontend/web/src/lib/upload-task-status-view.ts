import type { ProjectTranslator } from "@/i18n/translator";
import type { UploadTaskFlowErrorCode, UploadTaskFlowPhase, UploadTaskFlowState } from "@/lib/upload-task-flow";

export type UploadTaskBadgeVariant = "default" | "destructive" | "success" | "warning";

export type UploadTaskStatusView = {
  badgeVariant: UploadTaskBadgeVariant;
  detailRows: Array<[string, string]>;
  errorMessage: string | null;
  idleDescription: string | null;
  longRunningMessage: string | null;
  phaseLabel: string;
  queueTitle: string;
  title: string;
};

export function buildUploadTaskStatusView(
  state: UploadTaskFlowState,
  t: ProjectTranslator,
): UploadTaskStatusView {
  const detailRows = [
    [t("upload.fileName"), state.fileName],
    [t("upload.sourceFileId"), state.sourceFileId],
    [t("upload.jobId"), state.jobId],
    [t("upload.jobType"), state.jobType],
    [t("upload.taskState"), state.taskState],
    [t("upload.verificationStatus"), state.verificationStatus],
    [t("upload.requiredAction"), state.requiredActionType],
    [t("upload.backendStatus"), state.status],
  ].filter((row): row is [string, string] => typeof row[1] === "string" && row[1].length > 0);

  return {
    badgeVariant: getStatusBadgeVariant(state),
    detailRows,
    errorMessage: state.errorCode ? getUploadErrorMessage(state.errorCode, state.errorDetail, t) : null,
    idleDescription: state.phase === "idle" ? t("upload.idleDescription") : null,
    longRunningMessage:
      state.isLongRunning && state.taskState ? t("upload.longRunning", { taskState: state.taskState }) : null,
    phaseLabel: getPhaseLabel(state.phase, t),
    queueTitle: t("upload.queueTitle"),
    title: getStatusTitle(state, t),
  };
}

function getStatusTitle(state: UploadTaskFlowState, t: ProjectTranslator) {
  if (state.phase === "terminal") {
    if (state.taskState === "succeeded") {
      return t("upload.succeededTitle");
    }
    if (state.taskState === "failed" || state.taskState === "cancelled" || state.taskState === "expired") {
      return t("upload.failedTitle");
    }
    return t("upload.actionRequiredTitle");
  }

  if (state.phase === "accepted") {
    return t("upload.acceptedTitle");
  }
  if (state.phase === "polling") {
    return t("upload.pollingTitle");
  }
  if (state.phase === "submitting") {
    return t("upload.submittingTitle");
  }
  if (state.phase === "uploading") {
    return t("upload.uploadingTitle");
  }
  if (state.phase === "error") {
    return t("upload.errorTitle");
  }
  return t("upload.idleTitle");
}

function getPhaseLabel(phase: UploadTaskFlowPhase, t: ProjectTranslator) {
  switch (phase) {
    case "accepted":
      return t("upload.phaseAccepted");
    case "error":
      return t("upload.phaseError");
    case "polling":
      return t("upload.phasePolling");
    case "submitting":
      return t("upload.phaseSubmitting");
    case "terminal":
      return t("upload.phaseTerminal");
    case "uploading":
      return t("upload.phaseUploading");
    case "idle":
      return t("upload.phaseIdle");
  }
}

function getStatusBadgeVariant(state: UploadTaskFlowState): UploadTaskBadgeVariant {
  if (state.phase === "error" || state.taskState === "failed") {
    return "destructive";
  }
  if (state.taskState === "succeeded") {
    return "success";
  }
  if (state.phase === "accepted" || state.phase === "polling" || state.taskState === "requires_user_action") {
    return "warning";
  }
  return "default";
}

function getUploadErrorMessage(
  errorCode: UploadTaskFlowErrorCode,
  errorDetail: string | null,
  t: ProjectTranslator,
) {
  // 错误态只展示后端或本地校验返回的结构化原因，不推断
  // 财务处理结果；扫描 PDF、格式拒绝和任务失败都由真实接口状态驱动。
  const message = t(`upload.errors.${errorCode}`);
  if (!errorDetail) {
    return message;
  }
  return `${message} ${t("upload.errorDetail", { detail: errorDetail })}`;
}
