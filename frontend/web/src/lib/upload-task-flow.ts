import type { AuthSessionContext, RequiredActionType, TaskState, VerificationStatus } from "@keeya/contracts";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";

import {
  fetchTaskSummary,
  isActionableOrTerminalTaskState,
  submitBankStatementParseTask,
  submitInvoiceOcrTask,
  uploadSourceFile,
  validateUploadFile,
  type UploadTaskKind,
  type UploadTaskResponse,
} from "@/lib/upload-task-api";

export type UploadTaskFlowErrorCode =
  | "auth_required"
  | "file_too_large"
  | "poll_failed"
  | "task_submit_failed"
  | "unsupported_format"
  | "upload_failed";

export type UploadTaskFlowPhase =
  | "accepted"
  | "error"
  | "idle"
  | "polling"
  | "submitting"
  | "terminal"
  | "uploading";

export type UploadTaskFlowState = {
  errorCode: UploadTaskFlowErrorCode | null;
  errorDetail: string | null;
  fileName: string | null;
  isLongRunning: boolean;
  jobId: string | null;
  jobType: string | null;
  message: string | null;
  phase: UploadTaskFlowPhase;
  requiredActionType: RequiredActionType | null;
  sourceFileId: string | null;
  status: string | null;
  taskState: TaskState | null;
  updatedAt: string | null;
  verificationStatus: VerificationStatus | null;
};

type UseUploadTaskFlowInput = {
  authContext: AuthSessionContext | null;
  bankAccountId?: string | null;
  locale: string;
  taskKind: UploadTaskKind;
};

const INITIAL_UPLOAD_TASK_FLOW_STATE: UploadTaskFlowState = {
  errorCode: null,
  errorDetail: null,
  fileName: null,
  isLongRunning: false,
  jobId: null,
  jobType: null,
  message: null,
  phase: "idle",
  requiredActionType: null,
  sourceFileId: null,
  status: null,
  taskState: null,
  updatedAt: null,
  verificationStatus: null,
};

export function useUploadTaskFlow({
  authContext,
  bankAccountId,
  locale,
  taskKind,
}: UseUploadTaskFlowInput) {
  const [state, setState] = useState<UploadTaskFlowState>(INITIAL_UPLOAD_TASK_FLOW_STATE);
  const activeAbortControllerRef = useRef<AbortController | null>(null);
  const activeRunIdRef = useRef(0);
  // 该 hook 只在浏览器端运行，`window.setTimeout` 返回数字句柄；
  // 项目 tsconfig 同时加载 Node 类型时 `ReturnType` 会漂到 `Timeout`，导致
  // 前端 typecheck 误判。这里把 ref 收窄为浏览器 timer id，不改变运行时行为。
  const longRunningTimerRef = useRef<number | null>(null);

  const clearLongRunningTimer = useCallback(() => {
    if (longRunningTimerRef.current !== null) {
      window.clearTimeout(longRunningTimerRef.current);
      longRunningTimerRef.current = null;
    }
  }, []);

  const abortActiveFlow = useCallback(() => {
    activeAbortControllerRef.current?.abort();
    activeAbortControllerRef.current = null;
    clearLongRunningTimer();
  }, [clearLongRunningTimer]);

  useEffect(() => {
    return () => {
      activeRunIdRef.current += 1;
      abortActiveFlow();
    };
  }, [abortActiveFlow]);

  const startUploadTask = useCallback(
    async (file: File) => {
      const validation = validateUploadFile(file, taskKind);
      if (!validation.ok) {
        activeRunIdRef.current += 1;
        abortActiveFlow();
        setState({
          ...INITIAL_UPLOAD_TASK_FLOW_STATE,
          errorCode: validation.reason,
          fileName: file.name,
          phase: "error",
          updatedAt: new Date().toISOString(),
        });
        return;
      }

      if (!authContext) {
        activeRunIdRef.current += 1;
        abortActiveFlow();
        setState({
          ...INITIAL_UPLOAD_TASK_FLOW_STATE,
          errorCode: "auth_required",
          fileName: file.name,
          phase: "error",
          updatedAt: new Date().toISOString(),
        });
        return;
      }

      abortActiveFlow();
      const runId = activeRunIdRef.current + 1;
      activeRunIdRef.current = runId;
      const abortController = new AbortController();
      activeAbortControllerRef.current = abortController;
      let failureCode: UploadTaskFlowErrorCode = "upload_failed";

      setState({
        ...INITIAL_UPLOAD_TASK_FLOW_STATE,
        fileName: file.name,
        phase: "uploading",
        updatedAt: new Date().toISOString(),
      });

      try {
        const sourceFile = await uploadSourceFile({
          authContext,
          file,
          signal: abortController.signal,
        });
        if (!isCurrentRun(runId, activeRunIdRef.current)) {
          return;
        }

        failureCode = "task_submit_failed";
        setState((current) => ({
          ...current,
          phase: "submitting",
          sourceFileId: sourceFile.source_file_id,
          updatedAt: new Date().toISOString(),
        }));

        const acceptedTask =
          taskKind === "bank_statement"
            ? await submitBankStatementParseTask({
                authContext,
                bankAccountId,
                locale,
                sourceFileId: sourceFile.source_file_id,
              })
            : await submitInvoiceOcrTask({
                authContext,
                locale,
                sourceFileId: sourceFile.source_file_id,
              });
        if (!isCurrentRun(runId, activeRunIdRef.current)) {
          return;
        }

        // 任务被后端受理后立即落入页面状态，页面可在 1 秒内显示
        // job_id / task_state；后续轮询只更新状态，不把浏览器中的文件内容当作业务事实。
        setState((current) => ({
          ...current,
          ...readTaskSummaryFields(acceptedTask),
          phase: "accepted",
          sourceFileId: sourceFile.source_file_id,
          updatedAt: new Date().toISOString(),
        }));
        startLongRunningTimer(runId, activeRunIdRef, longRunningTimerRef, setState);
        void pollTaskUntilActionableOrTerminal({
          abortSignal: abortController.signal,
          activeRunIdRef,
          authContext,
          clearLongRunningTimer,
          jobId: acceptedTask.job_id,
          runId,
          setState,
          taskKind,
        });
      } catch (error) {
        if (abortController.signal.aborted || !isCurrentRun(runId, activeRunIdRef.current)) {
          return;
        }
        clearLongRunningTimer();
        setState((current) => ({
          ...current,
          errorCode: failureCode,
          errorDetail: getErrorMessage(error),
          isLongRunning: false,
          phase: "error",
          updatedAt: new Date().toISOString(),
        }));
      }
    },
    [abortActiveFlow, authContext, bankAccountId, clearLongRunningTimer, locale, taskKind],
  );

  return {
    abortActiveFlow,
    startUploadTask,
    state,
  };
}

function startLongRunningTimer(
  runId: number,
  activeRunIdRef: RefObject<number>,
  longRunningTimerRef: RefObject<number | null>,
  setState: Dispatch<SetStateAction<UploadTaskFlowState>>,
) {
  if (longRunningTimerRef.current !== null) {
    window.clearTimeout(longRunningTimerRef.current);
  }

  longRunningTimerRef.current = window.setTimeout(() => {
    if (!isCurrentRun(runId, activeRunIdRef.current)) {
      return;
    }
    setState((current) => {
      if (current.phase !== "accepted" && current.phase !== "polling") {
        return current;
      }
      return {
        ...current,
        isLongRunning: true,
        updatedAt: new Date().toISOString(),
      };
    });
  }, 10_000);
}

async function pollTaskUntilActionableOrTerminal({
  abortSignal,
  activeRunIdRef,
  authContext,
  clearLongRunningTimer,
  jobId,
  runId,
  setState,
  taskKind,
}: {
  abortSignal: AbortSignal;
  activeRunIdRef: RefObject<number>;
  authContext: AuthSessionContext;
  clearLongRunningTimer: () => void;
  jobId: string;
  runId: number;
  setState: Dispatch<SetStateAction<UploadTaskFlowState>>;
  taskKind: UploadTaskKind;
}) {
  try {
    let attempt = 0;
    while (!abortSignal.aborted && isCurrentRun(runId, activeRunIdRef.current)) {
      await waitForPoll(attempt === 0 ? 1_500 : 2_000, abortSignal);
      const taskSummary = await fetchTaskSummary({
        authContext,
        jobId,
        signal: abortSignal,
        taskKind,
      });
      if (!isCurrentRun(runId, activeRunIdRef.current)) {
        return;
      }

      const isFinished = isActionableOrTerminalTaskState(taskSummary.task_state);
      if (isFinished) {
        clearLongRunningTimer();
      }

      setState((current) => ({
        ...current,
        ...readTaskSummaryFields(taskSummary),
        isLongRunning: isFinished ? false : current.isLongRunning,
        phase: isFinished ? "terminal" : "polling",
        updatedAt: new Date().toISOString(),
      }));

      if (isFinished) {
        return;
      }
      attempt += 1;
    }
  } catch (error) {
    if (abortSignal.aborted || !isCurrentRun(runId, activeRunIdRef.current)) {
      return;
    }
    clearLongRunningTimer();
    setState((current) => ({
      ...current,
      errorCode: "poll_failed",
      errorDetail: getErrorMessage(error),
      isLongRunning: false,
      phase: "error",
      updatedAt: new Date().toISOString(),
    }));
  }
}

function readTaskSummaryFields(taskSummary: UploadTaskResponse) {
  return {
    jobId: taskSummary.job_id,
    jobType: taskSummary.job_type,
    message: taskSummary.message ?? null,
    requiredActionType: taskSummary.required_action_type ?? null,
    status: taskSummary.status ?? null,
    taskState: taskSummary.task_state,
    verificationStatus: taskSummary.verification_status,
  };
}

function waitForPoll(ms: number, abortSignal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (abortSignal.aborted) {
      reject(new DOMException("Task polling was aborted.", "AbortError"));
      return;
    }

    const timeoutId = window.setTimeout(() => {
      abortSignal.removeEventListener("abort", abort);
      resolve();
    }, ms);

    function abort() {
      window.clearTimeout(timeoutId);
      abortSignal.removeEventListener("abort", abort);
      reject(new DOMException("Task polling was aborted.", "AbortError"));
    }

    abortSignal.addEventListener("abort", abort, { once: true });
  });
}

function isCurrentRun(runId: number, activeRunId: number) {
  return runId === activeRunId;
}

function getErrorMessage(error: unknown) {
  if (error instanceof Error) {
    return error.message;
  }
  return null;
}
