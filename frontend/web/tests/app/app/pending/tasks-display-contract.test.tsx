import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));
const repoRoot = fileURLToPath(new URL("../../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function readRepoFile(path: string) {
  return readFileSync(`${repoRoot}${path}`, "utf8");
}

describe("pending transaction and upload display contract", () => {
  it("keeps teams, pending, transactions, and desktop shell on shared adapters", () => {
    const sharedTransactionsApi = readProjectFile("src/lib/transactions-api.ts");
    const sharedUploadTaskApi = readProjectFile("src/lib/upload-task-api.ts");
    const teamsList = readProjectFile("src/app/teams/tasks/page.tsx");
    const teamsDetail = readProjectFile("src/app/teams/tasks/[id]/page.tsx");
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");
    const transactionsPage = readProjectFile("src/app/app/artifacts/transactions/page.tsx");
    const transactionDetail = readProjectFile(
      "src/app/app/artifacts/transactions/[id]/page.tsx",
    );
    const desktopShell = readRepoFile("frontend/desktop/src/index.ts");

    expect(sharedTransactionsApi).toContain("TransactionListItemContract");
    expect(sharedUploadTaskApi).toContain("UploadTaskResponse");
    expect(transactionsPage).toContain("@/lib/transactions-api");
    expect(transactionDetail).toContain("@/lib/transactions-api");
    expect(transactionsPage).toContain("@/lib/upload-task-flow");
    expect(desktopShell).toContain("ownsBusinessUi: false");

    for (const source of [teamsList, teamsDetail, pendingPage, desktopShell]) {
      expect(source).not.toContain("type UploadTaskResponse");
      expect(source).not.toContain("type TransactionDetailSnapshot");
      expect(source).not.toContain('"/ocr/parse-invoice"');
      expect(source).not.toContain('"/bank-statements/parse"');
      expect(source).not.toContain("file_text");
    }
  });

  it("uses a dedicated page skeleton instead of spinner-only loading", () => {
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");

    expect(taskQueueContent).toContain("renderTaskQueueSkeleton");
    expect(taskQueueContent).not.toContain("animate-spin");
    expect(taskQueueContent).toContain('aria-busy={true}');
  });

  it("renders the empty Pending state inside the queue table chrome", () => {
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");

    // AI 编辑注释：P07 Pending 的空态仍然应该让用户看到这是一个已加载的工作队列，
    // 而不是页面左上角的一张独立说明卡。这里锁住“表格外壳 + 空行”的结构，
    // 后续即使视觉细节调整，也不能把空队列退回成脱离表头的小卡片。
    expect(taskQueueContent).toContain("TaskQueueEmptyTable");
    expect(taskQueueContent).toContain("colSpan={5}");
    expect(taskQueueContent).not.toContain('t("list.title")');
    expect(taskQueueContent).toContain("min-h-[360px]");
    expect(taskQueueContent).toContain("text-center");
    expect(taskQueueContent).toContain('t("states.emptyTitle")');
    expect(taskQueueContent).toContain('t("states.emptyDescription")');
  });

  it("keeps Pending focused on actionable work instead of searchable task history", () => {
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");
    const messagesEn = readProjectFile("src/i18n/messages/en.ts");
    const messageTypes = readProjectFile("src/i18n/messages-types.ts");
    const pendingMessages = messagesEn.match(/  pending: \{[\s\S]*?  approvalsList:/)?.[0] ?? "";
    const pendingTypes = messageTypes.match(/  pending: \{[\s\S]*?  approvalsList:/)?.[0] ?? "";

    // AI 编辑注释：Pending 是当前可处理待办，不是任务日志检索页。
    // 搜索、类型筛选和责任人筛选都会暗示这是可检索的任务池；
    // 当前页面只能展示“我现在可处理”的有效待办，所以筛选表单必须整体移除。
    expect(pendingPage).not.toContain('type="search"');
    expect(pendingPage).not.toContain("<select");
    expect(pendingPage).not.toContain('t("filters.');
    expect(pendingPage).not.toContain("PendingFilters");
    expect(pendingPage).not.toContain("handleResetFilters");
    expect(pendingPage).not.toContain("handleTaskTypeChange");
    expect(pendingPage).not.toContain("handleAssigneeScopeChange");
    expect(pendingPage).not.toContain("TaskInboxAssigneeScope");
    expect(pendingPage).not.toContain('t("table.status")');
    // AI 编辑注释：同步约束 Pending 的翻译契约，防止页面删了控件但文案层继续暴露筛选条件。
    expect(pendingMessages).not.toContain("filters:");
    expect(pendingTypes).not.toContain("filters:");
  });

  it("keeps Pending on standalone detail routes while allowing role-aware queue grouping", () => {
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");
    const teamsTasksPage = readProjectFile("src/app/teams/tasks/page.tsx");
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");
    const taskInboxViewModel = readProjectFile("src/lib/task-inbox-view-model.ts");
    const desktopTaskDetail = readProjectFile("src/app/app/tasks/[id]/page.tsx");

    // AI 编辑注释：Web Pending 和 Teams Tasks 现在要共用同一个底层页面组件，
    // 差异只保留在 route wrapper 传入的 `surface` 与宿主样式参数，避免页面语义再分叉。
    expect(pendingPage).toContain("TaskInboxPage");
    expect(pendingPage).toContain('surface="desktop"');
    expect(teamsTasksPage).toContain("TaskInboxPage");
    expect(teamsTasksPage).toContain('surface="teams"');
    expect(taskQueueContent).toContain("summaryCards.length > 0");
    expect(taskQueueContent).toContain("if (rows.length === 0)");
    expect(taskQueueContent).toContain(
      '{summaryCards.length > 0 ? <TaskQueueSummaryStrip cards={summaryCards} t={t} /> : null}',
    );
    expect(pendingPage).not.toContain("buildDesktopInboxDetail");
    expect(pendingPage).not.toContain("confirmTaskInboxOcrCandidate");
    expect(pendingPage).not.toContain("selectedTaskId");
    expect(pendingPage).not.toContain("PendingDetailPanel");
    expect(pendingPage).not.toContain('homeHref="/app"');
    expect(pendingPage).not.toContain("workspaceHome");
    expect(desktopTaskDetail).toContain("buildDesktopInboxDetail");

    // AI 编辑注释：Pending 和 Approvals 已拆成同一个一级入口下的两个分支。
    // Pending 只保留非审批任务队列，不再按 approval_ticket 拆“待审批 / 其他待处理”。
    expect(taskInboxViewModel).toContain("buildPendingQueueSections");
    expect(taskInboxViewModel).toContain("buildPendingSummaryCards");
    expect(taskInboxViewModel).not.toContain("sections.approvals.description");
    expect(taskInboxViewModel).not.toContain("isApprovalTask");
    expect(taskInboxViewModel).toContain("filterPendingInboxDisplayItems(items)");
  });

  it("removes due-based queue chrome and keeps summary counts visually separated", () => {
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");
    const taskInboxViewModel = readProjectFile("src/lib/task-inbox-view-model.ts");

    // AI 编辑注释：Pending 现在只展示任务队列自身的处理原因和负责人，
    // 不再混入审批提交时间、Due/Due Soon 或 approval-aware summary 口径。
    expect(taskQueueContent).not.toContain('t("table.due")');
    expect(taskQueueContent).not.toContain('t("list.noDue")');
    expect(taskQueueContent).not.toContain("row.dueLabel");
    expect(taskInboxViewModel).not.toContain('id: "dueSoon"');
    expect(taskInboxViewModel).not.toContain('id: "approvals"');
    expect(taskQueueContent).not.toContain("t(item.descriptionKey");
  });

  it("does not render approval submitter-time columns inside Pending", () => {
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");

    // AI 编辑注释：审批单提交时间属于 Approvals 分支。Pending 表格只展示任务 owner，
    // 不再根据 approval rows 动态切换成 Submitter/Submitted time。
    expect(taskQueueContent).not.toContain('t("submittedAt"');
    expect(taskQueueContent).not.toContain("formatSubmittedAt(row.assigneeMetaLabel)");
    expect(taskQueueContent).not.toContain("usesApprovalColumns");
  });

  it("avoids all-caps Pending labels so the queue stays easy to read", () => {
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");

    expect(pendingPage).not.toContain("uppercase tracking-[0.16em]");
    expect(pendingPage).not.toContain("uppercase tracking-[0.12em]");
  });

  it("keeps Teams tasks on the same list-first workspace chrome as web", () => {
    const teamsList = readProjectFile("src/app/teams/tasks/page.tsx");
    const teamsDetail = readProjectFile("src/app/teams/tasks/[id]/page.tsx");

    // AI 编辑注释：Teams `/tasks` 不能再直接重导出 desktop Pending 页面，
    // 否则页面内部会继续用 `surface=desktop` 请求 inbox；正确做法是通过共享底层页面
    // 传入 `surface="teams"`，只复用内容逻辑，不复用错误的宿主参数。
    expect(teamsList).toContain("TaskInboxPage");
    expect(teamsList).toContain('surface="teams"');
    expect(teamsList).not.toContain('export { default } from "@/app/app/pending/page";');
    expect(teamsList).not.toContain('export { default } from "@/app/teams/approvals/page";');
    expect(teamsDetail).toContain("PageHeader");
    expect(teamsDetail).not.toContain('>K<');
  });

  it("keeps the Pending list full-width and drives summary layout from container width", () => {
    const workspaceShell = readProjectFile("src/components/workspace/workspace-shell.tsx");
    const taskQueueContent = readProjectFile("src/components/workspace/task-queue-content.tsx");
    const globalsCss = readProjectFile("src/app/globals.css");

    // AI 编辑注释：这次用户明确指出 Pending 列表页右侧 chat 没有必要保留，
    // 因为它会直接挤占主队列宽度。这里用源码契约锁住 `/app/pending`
    // 进入工作区壳层时不再命中 workspace assistant。
    expect(workspaceShell).toContain("shouldShowWorkspaceAssistant");
    expect(workspaceShell).toContain('pathname === "/app/pending"');

    // AI 编辑注释：summary 卡片的列数应该跟随 Pending 内容列的真实可用宽度，
    // 会同时受左侧导航折叠和右侧助手显示与否影响。用户确认 150px 最小宽度
    // 继续保留，但单个统计单元不能再被 `1fr` 拉成整行三等分的大卡片；
    // 因此这里同时锁住 150px 下限、280px 上限和左对齐策略，防止宽屏下
    // summary 卡片重新撑满整行。
    expect(taskQueueContent).toContain("task-queue-summary-container");
    expect(taskQueueContent).toContain("task-queue-summary-grid");
    expect(taskQueueContent).not.toContain("md:grid-cols-2");
    expect(taskQueueContent).not.toContain("xl:grid-cols-4");
    expect(globalsCss).toContain("container-type: inline-size");
    expect(globalsCss).toContain("repeat(auto-fit, minmax(");
    expect(globalsCss).toContain("150px");
    expect(globalsCss).toContain("280px");
    expect(globalsCss).toContain("max-width: 280px");
    expect(globalsCss).toContain("justify-content: start");
    expect(globalsCss).toContain(".task-queue-summary-container");
    expect(globalsCss).toContain(".task-queue-summary-grid");
  });
});
