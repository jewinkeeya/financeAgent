import { useCallback, useEffect, useRef, useState } from "react";

export type QueuedChatSubmission = {
  displayText: string;
  id: string;
  submitText: string;
};

/**
 *  * 提交队列必须保持 FIFO，后续消息只能追加到尾部，不能插队或覆盖前面的待发送项。
 * 这里把最基础的入队操作抽成纯函数，方便前端测试直接校验顺序不被破坏。
 */
export function enqueueQueuedChatSubmission(
  queue: QueuedChatSubmission[],
  submission: QueuedChatSubmission,
) {
  return [...queue, submission];
}

/**
 *  * 队列项允许用户在真正发送前手动移除，因此这里必须按 `id` 精确删除，
 * 同时保留其他排队项的原始相对顺序，避免出现“删掉第二条，第三条跳到第一条前面”的问题。
 */
export function removeQueuedChatSubmission(
  queue: QueuedChatSubmission[],
  submissionId: string,
) {
  return queue.filter((submission) => submission.id !== submissionId);
}

/**
 *  * 串行提交要求永远只消费队首元素。返回值同时带上剩余队列，
 * 这样调用方可以在同一个状态更新里完成“弹出队首 + 保留剩余待发送项”。
 */
export function dequeueQueuedChatSubmission(queue: QueuedChatSubmission[]) {
  const [nextSubmission, ...remainingQueue] = queue;
  return {
    nextSubmission,
    remainingQueue,
  };
}

/**
 *  * 只有当上一条请求真实经历过 `running -> idle` 的收敛时，才允许自动发送下一条。
 * 这能保证“连续两次点击发送”不会并发触发两次 `runAgent`。
 */
export function shouldDispatchQueuedChatSubmission(
  previouslyRunning: boolean,
  isRunning: boolean,
  queueLength: number,
) {
  return previouslyRunning && !isRunning && queueLength > 0;
}

type UseChatSubmissionQueueInput = {
  isRunning: boolean;
  onSubmitMessage?: (value: string) => void;
};

/**
 *  * 这个 hook 专门负责把 CopilotKit 默认的“立刻提交”改成“运行中则排队、完成后自动续发”：
 * 1. 空闲态直接提交当前消息；
 * 2. 运行态把后续消息放入本地待发送队列；
 * 3. 仅在检测到上一轮运行结束时，自动弹出队首继续发送。
 *
 * 这里不接管后端任务状态，只做前端输入序列化，符合仓库“前端不承接业务计算，
 * 但可以负责用户交互节流与状态呈现”的边界要求。
 */
export function useChatSubmissionQueue({
  isRunning,
  onSubmitMessage,
}: UseChatSubmissionQueueInput) {
  const [queuedSubmissions, setQueuedSubmissions] = useState<
    QueuedChatSubmission[]
  >([]);
  const [hasActiveSubmission, setHasActiveSubmission] = useState(isRunning);
  const [pendingDispatchSubmission, setPendingDispatchSubmission] =
    useState<QueuedChatSubmission | null>(null);
  const previousRunningRef = useRef(isRunning);
  const queueSequenceRef = useRef(0);

  const queueSubmission = useCallback(
    (submitText: string, displayText?: string) => {
      const trimmedSubmitText = submitText.trim();
      const normalizedDisplayText = (displayText ?? submitText).trim();

      if (!trimmedSubmitText) {
        return;
      }

      queueSequenceRef.current += 1;

      setQueuedSubmissions((currentQueue) =>
        enqueueQueuedChatSubmission(currentQueue, {
          displayText: normalizedDisplayText || trimmedSubmitText,
          id: `queued-chat-submission-${queueSequenceRef.current}`,
          submitText: trimmedSubmitText,
        }),
      );
    },
    [],
  );

  const submitOrQueue = useCallback(
    (submitText: string, displayText?: string) => {
      const trimmedSubmitText = submitText.trim();

      if (!trimmedSubmitText) {
        return false;
      }

      if (!onSubmitMessage) {
        return false;
      }

      /**
       *        * 这里额外维护一个本地“活动提交锁”，用来覆盖 `onSubmitMessage` 调用到
       * `isRunning` 真正翻转之间的短暂空窗。这样即使用户连续点击两次发送，
       * 第二条也会进入队列，而不是抢在状态刷新前并发打到 CopilotKit。
       */
      if (isRunning || hasActiveSubmission || pendingDispatchSubmission) {
        queueSubmission(trimmedSubmitText, displayText);
        return false;
      }

      setHasActiveSubmission(true);
      onSubmitMessage(trimmedSubmitText);
      return true;
    },
    [
      hasActiveSubmission,
      isRunning,
      onSubmitMessage,
      pendingDispatchSubmission,
      queueSubmission,
    ],
  );

  const removeSubmission = useCallback((submissionId: string) => {
    setQueuedSubmissions((currentQueue) =>
      removeQueuedChatSubmission(currentQueue, submissionId),
    );
  }, []);

  useEffect(() => {
    const wasRunning = previousRunningRef.current;
    const shouldDispatchNextSubmission = shouldDispatchQueuedChatSubmission(
      wasRunning,
      isRunning,
      queuedSubmissions.length,
    );

    previousRunningRef.current = isRunning;

    /**
     *      * 外部状态一旦进入 running，就把本地提交锁同步为开启状态；
     * 这样无论当前轮次是用户手动发起，还是队列自动续发，都统一受这把锁保护。
     */
    if (isRunning) {
      setHasActiveSubmission(true);
      return;
    }

    /**
     *      * 只有在上一轮真实完成之后，才允许释放锁并决定是否续发队首消息。
     * 如果没有发生 `running -> idle` 收敛，就保持现状，避免在处理中途提前出队。
     */
    if (!wasRunning) {
      return;
    }

    if (!shouldDispatchNextSubmission || pendingDispatchSubmission) {
      setHasActiveSubmission(false);
      return;
    }

    if (!onSubmitMessage) {
      setHasActiveSubmission(false);
      return;
    }

    const { nextSubmission, remainingQueue } =
      dequeueQueuedChatSubmission(queuedSubmissions);

    if (!nextSubmission) {
      setHasActiveSubmission(false);
      return;
    }

    setQueuedSubmissions(remainingQueue);
    setPendingDispatchSubmission(nextSubmission);
  }, [
    isRunning,
    onSubmitMessage,
    pendingDispatchSubmission,
    queuedSubmissions,
  ]);

  useEffect(() => {
    if (!pendingDispatchSubmission || !onSubmitMessage) {
      return;
    }

    /**
     *      * 队列续发和手动首发必须共享同一把串行锁，因此自动出队发送前不先解锁，
     * 等待外部 `isRunning` 结束后再统一释放，才能保证后续消息继续 FIFO 串行流转。
     */
    setHasActiveSubmission(true);
    onSubmitMessage(pendingDispatchSubmission.submitText);
    setPendingDispatchSubmission(null);
  }, [onSubmitMessage, pendingDispatchSubmission]);

  return {
    queuedSubmissions,
    removeQueuedSubmission: removeSubmission,
    submitOrQueue,
  };
}
