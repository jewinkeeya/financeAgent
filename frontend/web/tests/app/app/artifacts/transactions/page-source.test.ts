import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));
const repoRoot = fileURLToPath(new URL("../../../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function readRepoFile(path: string) {
  return readFileSync(`${repoRoot}${path}`, "utf8");
}

describe("transactions page source contract", () => {
  it("keeps the list page on the real transactions API flow instead of workspace demo data", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // 列表页仍然要命中真实交易接口，
    // 这次改版只改结构，不允许把页面重新退回 demo fixture。
    expect(pageSource).toContain("fetchTransactions");
    expect(pageSource).not.toContain("workspace-demo-data");
  });

  it("keeps the detail page on the real transaction detail API flow instead of workspace demo data", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");

    // AI 编辑注释：流水详情页继续读取真实 detail API，并把人工分类提交收口到正式写接口。
    // PCG 目录只作为下拉展示元数据，不允许页面回退到 demo fixture 或本地规则。
    expect(detailSource).toContain("fetchTransactionDetail");
    expect(detailSource).toContain("fetchPcgCategories");
    expect(detailSource).toContain("saveTransactionClassification");
    expect(detailSource).not.toContain("TransactionDetailClassificationPanel");
    expect(detailSource).not.toContain("workspace-demo-data");
  });

  it("renders the transactions workspace as title, toolbar, summary, and ledger with immediate skeleton states", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");
    const displaySource = readProjectFile("src/lib/transactions-display.ts");

    // 列表页这次直接对齐参考图：顶部时间范围、右侧导入动作、四张汇总卡、
    // 以及带对账状态与操作入口的台账表格；是否有附件不能再被误当成对账完成度。
    // 顶部动作还要和其他 artifacts 列表页保持同一套头部组件，
    // 让“Import records”固定挂在标题右侧，而不是继续塞在筛选胶囊的同一行里。
    expect(pageSource).toContain("ArtifactCatalogHeader");
    expect(pageSource).toContain("TRANSACTION_RANGE_PRESETS");
    expect(pageSource).toContain("fetchPcgCategories");
    expect(pageSource).not.toContain("fetchTransactionDetail");
    expect(pageSource).toContain('t("columnCategory")');
    expect(pageSource).toContain('t("columnReconciliation")');
    expect(pageSource).toContain('t("columnAction")');
    expect(pageSource).not.toContain('t("columnAttachment")');
    expect(pageSource).not.toContain("TransactionClassificationCard");
    expect(pageSource).not.toContain('eyebrow={t("pageEyebrow")}');
    expect(pageSource).not.toContain("PageHeader");
    expect(pageSource).toContain('variant={isActive ? "toolbarActive" : "toolbar"}');
    expect(pageSource).toContain('variant="toolbarAction"');
    expect(pageSource).toContain("actions={(");
    expect(pageSource).not.toContain("transactions-page-toolbar-section");
    expect(pageSource).not.toContain('t("filterButton")');
    expect(pageSource).not.toContain("showAdvancedFilters");
    expect(pageSource).not.toContain("runClassificationForPeriod");
    expect(pageSource).toContain("transactions-page-summary-section");
    expect(pageSource).toContain("transactions-ledger-panel-section");
    expect(pageSource).not.toContain("transactions-page-legend-section");
    expect(pageSource).toContain("renderTransactionsPageSkeleton");
    expect(pageSource).toContain("colSpan={6}");
    expect(pageSource).toContain("buildTransactionOverviewMetrics");
    expect(displaySource).toContain("buildCategoryLookup");
    expect(displaySource).toContain("buildTransactionReconciliationPresentation");
    expect(displaySource).not.toContain("buildTransactionAttachmentState");
    expect(displaySource).not.toContain('"custom",');
  });

  it("keeps Transactions as a bank-line ledger instead of owning the Reconciliation sidebar route", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：Transactions 可以保留自身的对账状态筛选，但左侧 Reconciliation
    // 已经是 approval_transaction_matches 工作台，不能再靠 transactions query 参数
    // 把流水台账伪装成对账队列页面。
    expect(pageSource).toContain("useSearchParams");
    expect(pageSource).toContain("CLASSIFICATION_QUEUE_STATUS = \"pending\"");
    expect(pageSource).toContain("ALLOCATION_QUEUE_STATUS = \"Partial_Match\"");
    expect(pageSource).toContain("RECONCILIATION_QUEUE_STATUS = \"Missing_Approval\"");
    expect(pageSource).toContain("classification_status: CLASSIFICATION_QUEUE_STATUS");
    expect(pageSource).toContain("reconciliation_status: RECONCILIATION_QUEUE_STATUS");
    expect(pageSource).toContain('title={t("title")}');
    expect(pageSource).not.toContain("isReconciliationQueue");
    expect(pageSource).not.toContain('t("reconciliationQueueTitle")');
    expect(pageSource).not.toContain("/app/artifacts/reconciliation");
  });

  it("keeps the desktop ledger as a fixed workspace region with internal scrolling and pinned paging controls", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // 桌面端交易页要把台账区当成主要工作区：
    // 页面主体占满剩余高度，台账中部自己滚动，表头和分页栏固定在卡片内。
    expect(pageSource).toContain("transactions-ledger-scroll-region");
    expect(pageSource).toContain("transactions-ledger-pagination-footer");
    expect(pageSource).toContain("lg:min-h-[calc(100vh-56px)]");
    expect(pageSource).toContain("lg:flex-1 lg:min-h-0");
    expect(pageSource).toContain("overflow-y-auto");
    expect(pageSource).toContain("sticky top-0");
  });

  it("keeps the transactions summary card typography at the requested compact 16 and 24 pixel scale", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：交易汇总卡第一屏只需要快速扫读当前页收入、支出、净额和笔数；
    // 这里用源码守护固定标题 16px、金额 24px，避免后续响应式大字号再次放大卡片重心。
    expect(pageSource).toContain('className="text-[16px] font-semibold text-[#6d6457]"');
    expect(pageSource).toContain("mt-3 text-right text-[24px] font-extrabold tabular-nums tracking-normal");
    expect(pageSource).not.toContain("text-[15px] font-semibold text-[#6d6457]");
    expect(pageSource).not.toContain("sm:text-[34px]");
  });

  it("keeps transactions summary values right aligned with tabular numerals", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：交易汇总卡是财务数字的快速比较区，收入、支出、净额和笔数必须共享同一条右侧扫描线；
    // `tabular-nums` 固定数字字宽，`text-right` 对齐小数位，避免欧元符号或位数差异让金额看起来参差。
    expect(pageSource).toContain("text-right text-[24px] font-extrabold tabular-nums");
    expect(pageSource).not.toContain("mt-3 text-[24px] font-extrabold tracking-normal ${SUMMARY_CARD_TONE_CLASS_NAMES[metric.tone]}");
  });

  it("keeps the transactions workspace rectangular surfaces at an 8 pixel radius", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：用户正在微调 Transactions 第一屏的设计语言。
    // 这里把 KPI 卡片、台账主容器、错误提示和骨架块统一守护为 8px 小圆角；
    // `rounded-full` 的对账状态点和分类 pill 属于语义控件，不纳入这个矩形容器合同。
    expect(pageSource).toContain('SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#efe8dc]"');
    expect(pageSource).toContain('className="rounded-[8px] border border-rose-200 bg-rose-50/80 p-4 shadow-[var(--shadow-card)]"');
    expect(pageSource).toContain("overflow-hidden rounded-[8px] lg:flex");
    expect(pageSource).toContain("rounded-[8px] px-5 py-4");
    expect(pageSource).not.toContain("rounded-[14px]");
    expect(pageSource).not.toContain("rounded-[20px]");
    expect(pageSource).not.toContain("rounded-[24px]");
    expect(pageSource).not.toContain("rounded-[28px]");
  });

  it("keeps the transactions toolbar buttons aligned to the 8 pixel radius surface language", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");
    const globalStyles = readProjectFile("src/app/globals.css");

    // AI 编辑注释：Transactions 当前页把主容器收敛为 8px 后，
    // 顶部导入按钮、时间范围筛选和分页按钮应当继承全局控件 token，
    // 不能再靠页面 inline style 兜底，否则按钮、输入框和分页控件会出现两套圆角来源。
    expect(globalStyles).toContain("--radius-control: 8px;");
    expect(globalStyles).not.toContain("--radius-control: 14px;");
    expect(pageSource).not.toContain("TRANSACTION_BUTTON_RADIUS_STYLE");
    expect(pageSource).not.toContain("style={TRANSACTION_BUTTON_RADIUS_STYLE}");
    expect(pageSource).toContain('className="min-h-8 px-4 text-[13px]"');
    expect(pageSource).toContain('className="min-h-8 px-3.5 text-[13px]"');
    expect(pageSource).not.toContain('className="rounded-[8px]"');
    expect(pageSource).not.toContain('className="rounded-[8px] px-4"');
    expect(pageSource).not.toContain('className="min-h-8 rounded-[8px]');
  });

  it("keeps the transactions overview vertical rhythm at a unified 16 pixel step", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：筛选、KPI 和台账属于同一个 Transactions 工作区，
    // 相关区块之间统一使用 16px，避免出现 16px 和 20px 混用后节奏不齐。
    expect(pageSource).toContain('className="flex flex-col gap-4 lg:min-h-[calc(100vh-56px)]"');
    expect(pageSource).toContain('className="flex flex-col gap-4 lg:flex-1 lg:min-h-0"');
    expect(pageSource).not.toContain('className="flex flex-col gap-6 lg:min-h-[calc(100vh-56px)]"');
    expect(pageSource).not.toContain('className="flex flex-col gap-5 lg:flex-1 lg:min-h-0"');
  });

  it("keeps the transactions ledger rows compact for financial table scanning", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：交易台账是重复扫读的工作区，不应继续使用接近展示卡片的 18px 字号和 24px 横向内边距。
    // 这条源码守护把表头、日期、描述、金额、分类 pill 和对账圆标压到更接近财务表格的密度。
    expect(pageSource).toContain(
      'LEDGER_HEADER_CELL_CLASS_NAME =\n  "sticky top-0 z-10 border-b border-[#ece5d9] bg-[#f6f2e9]/92 px-5 py-3 text-[13px] font-semibold text-[#7d7469]"',
    );
    expect(pageSource).toContain('className="px-5 py-4 align-middle"');
    expect(pageSource).toContain('className="whitespace-nowrap text-[16px] font-bold text-[color:var(--ink)]"');
    expect(pageSource).toContain('className="text-[16px] font-extrabold leading-6 text-[color:var(--ink)] transition hover:text-[color:var(--accent)]"');
    expect(pageSource).toContain('className="mt-1 text-[14px] font-medium text-[#8c8376]"');
    expect(pageSource).toContain('text-[16px] font-extrabold tracking-normal text-[#eb5a43]');
    expect(pageSource).toContain('text-[16px] font-extrabold tracking-normal text-[#2ca44f]');
    expect(pageSource).toContain('className="inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-[14px] font-semibold"');
    expect(pageSource).toContain("inline-flex h-7 w-7 items-center justify-center rounded-full text-sm font-extrabold");
    expect(pageSource).not.toContain("px-6 py-5 align-middle");
    expect(pageSource).not.toContain("text-[18px] font-bold");
    expect(pageSource).not.toContain("text-[17px] font-extrabold leading-7");
  });

  it("renders the category column as category text without review status dots", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/transactions/page.tsx");

    // AI 编辑注释：Category 列只表示交易分类本身，未分类时也应显示明确文字兜底；
    // 置信度、待复核、人工修正等流程状态不能混在分类标签里，避免用户把状态误读成分类。
    expect(pageSource).toContain('uncategorizedLabel={t("categoryUncategorized")}');
    expect(pageSource).not.toContain("reviewState={reviewState}");
    expect(pageSource).not.toContain("REVIEW_STATE_DOT_CLASS_NAMES");
    expect(pageSource).not.toContain("LegendItem className=\"bg-[#26b33e]\" kind=\"dot\"");
    expect(pageSource).not.toContain("LegendItem className=\"bg-[#f6c332]\" kind=\"dot\"");
    expect(pageSource).not.toContain("LegendItem className=\"bg-[#ef4444]\" kind=\"dot\"");
  });

  it("renders the transaction detail page as statement facts, classification workspace, and linked approval evidence", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");
    const displaySource = readProjectFile("src/lib/transactions-display.ts");

    // AI 编辑注释：交易详情页现在需要在同一对象页里承接“流水事实 -> 分类工作台 -> 关联审批/票据证据”。
    // 分类编辑仍必须走统一人工分类接口，不能让前端本地派生第二套规则。
    expect(detailSource).toContain("buildTransactionDetailFacts");
    expect(detailSource).toContain("buildTransactionLinkedEvidenceCards");
    expect(detailSource).toContain("buildTransactionManualActionItems");
    expect(detailSource).toContain("getTransactionPrimaryStatusMeta");
    expect(detailSource).toContain('t("classificationDetail")');
    expect(detailSource).toContain('t("classificationNote")');
    expect(detailSource).toContain('tRules("applyToFuture")');
    expect(detailSource).toContain('t("reclassify")');
    expect(detailSource).toContain("fetchPcgCategories");
    expect(detailSource).toContain("saveTransactionClassification");
    expect(detailSource).not.toContain("buildTransactionReconciliationDetails");
    expect(detailSource).not.toContain("RECONCILIATION_DETAIL_LIST_CLASS_NAME");
    expect(detailSource).not.toContain("buildTransactionReviewAnchors");
    expect(detailSource).not.toContain("reviewAnchors");
    expect(detailSource).not.toContain('t("reviewTimeline")');
    expect(detailSource).not.toContain('t("reviewTimelineDescription")');
    expect(detailSource).not.toContain("REVIEW_STEP_DOT_CLASS_NAME");
    expect(detailSource).not.toContain("TransactionClassificationCard");
    expect(detailSource).not.toContain('t("classificationWorkspace")');
    expect(detailSource).not.toContain('t("pcgCode")');
    expect(displaySource).toContain("buildTransactionDetailFacts");
    expect(displaySource).toContain("buildTransactionLinkedEvidenceCards");
    expect(displaySource).toContain("buildTransactionManualActionItems");
  });

  it("keeps the transaction detail modules in a vertical evidence flow", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");

    // AI 编辑注释：流水详情页的主语是“这条银行流水”，关联审批和票据证据是下游解释。
    // 因此桌面端也应保持从上到下的阅读顺序，不能把关联证据做成并排 inspector，
    // 否则用户会误以为流水事实和业务归因是两个同级工作区。
    expect(detailSource).toContain('DETAIL_PAGE_STACK_CLASS_NAME = "grid gap-4"');
    expect(detailSource).toContain("className={DETAIL_PAGE_STACK_CLASS_NAME}");
    expect(detailSource).not.toContain("xl:grid-cols-[minmax(0,1fr)_minmax(340px,0.58fr)]");
    expect(detailSource).not.toContain("xl:col-start-1");
    expect(detailSource).not.toContain("xl:col-start-2");
    expect(detailSource).not.toContain("xl:row-start-2");
    expect(detailSource).not.toContain("xl:self-start");
  });

  it("renders linked approval evidence as object cards with a view action", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");

    // AI 编辑注释：关联审批/凭证区参考凭证列表卡片样式：
    // 左侧对象类型标识，中间业务摘要，右侧只放查看动作，不再展示 Confirmed pill 或字段表格。
    expect(detailSource).toContain("LINKED_EVIDENCE_CARD_CLASS_NAME");
    expect(detailSource).toContain("linkedEvidenceCards.map");
    expect(detailSource).toContain('t("viewEvidence")');
    expect(detailSource).toContain('variant="outline"');
    expect(detailSource).toContain("to={card.href}");
    expect(detailSource).not.toContain("<dl className={RECONCILIATION_DETAIL_LIST_CLASS_NAME}>");
    expect(detailSource).not.toContain("reconciliationDetails.map");
  });

  it("aligns the transaction detail header with the invoice detail object header", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");

    // AI 编辑注释：流水详情页的顶部标题区要参考当前凭证详情页：
    // 返回入口、流水编号标题、入账时间说明和右侧状态胶囊同屏出现，
    // 不再套通用 PageHeader，也不再把交易对手当成对象主编号。
    expect(detailSource).not.toContain("PageHeader");
    expect(detailSource).toContain('to="/app/artifacts/transactions"');
    expect(detailSource).toContain('snapshot.transaction.bank_reference ?? snapshot.transaction.id');
    expect(detailSource).toContain("primaryStatus.statusLabel");
    expect(detailSource).not.toContain("tracking-[-0.03em]");
    expect(detailSource).not.toContain(
      "detailTitle = snapshot.transaction.counterparty_name ?? snapshot.transaction.description ?? snapshot.transaction.id",
    );
  });

  it("keeps transaction detail modules compact with 16px headings and 14px content", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");
    // AI 编辑注释：流水详情页是重复查看的工作区，不是展示型 landing。
    // 模块标题收敛到 16px、正文和值收敛到 14px，Statement information 用紧凑行列布局，
    // 分类工作台也必须沿用同一组紧凑节奏，不能突然升级成 marketing 式大卡片。
    expect(detailSource).toContain("DETAIL_SECTION_TITLE_CLASS_NAME");
    expect(detailSource).toContain('text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]');
    expect(detailSource).toContain("STATEMENT_FACT_LIST_CLASS_NAME");
    expect(detailSource).toContain("STATEMENT_FACT_ROW_CLASS_NAME");
    expect(detailSource).toContain("DETAIL_FIELD_VALUE_CLASS_NAME");
    expect(detailSource).toContain("text-[14px] font-semibold leading-5 text-[color:var(--ink)]");
    expect(detailSource).not.toContain("text-xl font-extrabold tracking-normal text-[color:var(--ink)]");
    expect(detailSource).not.toContain("tracking-[0.18em]");
    expect(detailSource).not.toContain("rounded-[8px] bg-[color:var(--surface)]/55 px-4 py-4");
  });

  it("renders transaction detail loading as skeleton and keeps manual reconciliation reachable", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/transactions/[id]/page.tsx");
    const drawerSource = readProjectFile(
      "src/app/app/artifacts/transactions/[id]/manual-reconciliation-drawer.tsx",
    );
    const apiSource = readProjectFile("src/lib/transactions-api.ts");

    // AI 编辑注释：P08-A 详情页首屏不能退回一行 loading 文案；
    // 未确认对账的流水进入详情后也必须能打开手工 allocation 抽屉，
    // 让财务选择 approved 审批单并录入金额，而不是继续启动异步自动匹配任务。
    expect(detailSource).toContain("renderTransactionDetailSkeleton");
    expect(detailSource).toContain("SKELETON_BLOCK_CLASS_NAME");
    expect(detailSource).not.toContain('t("common.loading")');
    expect(detailSource).toContain("isTransactionManualReconciliationAvailable");
    expect(detailSource).toContain("ManualReconciliationDrawer");
    expect(detailSource).toContain('t("manualReconciliationAction")');
    expect(detailSource).toContain("snapshot.transaction.id");
    expect(detailSource).toContain('permissions.allowed_actions.includes("reconciliation.run")');
    expect(drawerSource).toContain("fetchTransactionAllocationDraft");
    expect(drawerSource).toContain("submitTransactionAllocations");
    expect(drawerSource).toContain("existing_lines");
    expect(drawerSource).toContain("candidates");
    expect(drawerSource).toContain("onAddLine");
    expect(drawerSource).toContain("onRemoveLine");
    expect(drawerSource).toContain("hadExistingLines");
    expect(drawerSource).toContain('tRules("reasoning")');
    expect(drawerSource).toContain("draftReloadKey");
    expect(drawerSource).toContain("preserveNextDraftLoadErrorRef");
    expect(drawerSource).toContain("if (!preserveExistingError)");
    expect(drawerSource).toContain("reasoning");
    expect(drawerSource).not.toContain("&& lines.length > 0");
    expect(drawerSource).toContain("allocated_amount_minor");
    expect(apiSource).toContain("buildTransactionAllocationDraftPath");
    expect(apiSource).toContain("buildTransactionAllocationsPath");
    expect(apiSource).not.toContain("buildReconciliationMatchTaskPath");
    expect(apiSource).not.toContain("submitTransactionReconciliationTask");
    expect(detailSource).not.toContain("submitTransactionReconciliationTask");
    expect(detailSource).not.toContain("manualReconciliationMatched");
    expect(detailSource).not.toContain("manualReconciliationConfirmed");
    expect(detailSource).not.toContain("manualReconciliationAccepted");
    expect(detailSource).not.toContain("successfully reconciled");
  });

  it("keeps transactions and upload task schema construction in shared API modules", () => {
    // AI 编辑注释：三端展示只能消费共享 API 类型与请求 helper。
    // 这个源码守护用例阻断页面、Teams tab 或 desktop shell 自行声明交易/上传任务 schema。
    const sharedTransactionsApi = readProjectFile("src/lib/transactions-api.ts");
    const sharedUploadTaskApi = readProjectFile("src/lib/upload-task-api.ts");
    const uploadTaskFlow = readProjectFile("src/lib/upload-task-flow.ts");
    const transactionsList = readProjectFile("src/app/app/artifacts/transactions/page.tsx");
    const transactionDetail = readProjectFile(
      "src/app/app/artifacts/transactions/[id]/page.tsx",
    );
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");
    const teamsList = readProjectFile("src/app/teams/tasks/page.tsx");
    const teamsDetail = readProjectFile("src/app/teams/tasks/[id]/page.tsx");
    const desktopShell = readRepoFile("frontend/desktop/src/index.ts");

    expect(sharedTransactionsApi).toContain("TransactionListItemContract");
    expect(sharedTransactionsApi).toContain("export type TransactionDetailSnapshot");
    expect(sharedUploadTaskApi).toContain("export type UploadTaskResponse");
    expect(uploadTaskFlow).toContain("@/lib/upload-task-api");
    expect(transactionsList).toContain("@/lib/transactions-api");
    expect(transactionDetail).toContain("@/lib/transactions-api");
    expect(transactionsList).toContain("useUploadTaskFlow");
    expect(desktopShell).toContain("ownsBusinessUi: false");

    const displaySurfaces = [
      pendingPage,
      teamsList,
      teamsDetail,
      transactionsList,
      transactionDetail,
      desktopShell,
    ];
    for (const source of displaySurfaces) {
      expect(source).not.toMatch(/export type UploadTaskResponse\b/);
      expect(source).not.toMatch(/export type TransactionDetailSnapshot\b/);
      expect(source).not.toContain('"/ocr/parse-invoice"');
      expect(source).not.toContain('"/bank-statements/parse"');
    }
  });
});
