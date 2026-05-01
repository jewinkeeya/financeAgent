import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

/**
 * Reads a source file relative to the web app root.
 * The test intentionally checks source and CSS contracts because this project
 * does not currently ship a browser test environment for visual regressions.
 */
function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

/**
 * Returns a single CSS rule body so token regressions can be checked without
 * relying on a DOM renderer.
 */
function getCssRule(css: string, selector: string) {
  const selectorIndex = css.indexOf(selector);
  expect(selectorIndex).toBeGreaterThanOrEqual(0);

  const ruleEndIndex = css.indexOf("}", selectorIndex);
  expect(ruleEndIndex).toBeGreaterThan(selectorIndex);

  return css.slice(selectorIndex, ruleEndIndex);
}

describe("main chat UI contract", () => {
  const mainChatSource = readProjectFile("src/components/copilot/main-chat-copilot.tsx");
  const workspacePanelSource = readProjectFile("src/components/copilot/workspace-copilot-panel.tsx");
  const workspaceShellSource = readProjectFile("src/components/workspace/workspace-shell.tsx");
  const globalCss = readProjectFile("src/app/globals.css");

  it("keeps the chat surface full-height with an internal scroll area", () => {
    expect(mainChatSource).toContain("keeya-main-chat");
    expect(mainChatSource).toContain("h-full min-h-0");
    expect(mainChatSource).toContain("keeya-main-chat-scroll");
    expect(mainChatSource).toContain("flex-1 overflow-hidden");
    expect(mainChatSource).not.toContain("min-h-[calc(100vh-138px)]");
  });

  it("limits file drag and drop affordance to the composer area", () => {
    const frameStartIndex = mainChatSource.indexOf("keeya-main-chat");
    const composerStartIndex = mainChatSource.indexOf("keeya-main-chat-composer");

    expect(frameStartIndex).toBeGreaterThanOrEqual(0);
    expect(composerStartIndex).toBeGreaterThan(frameStartIndex);

    const frameBeforeComposer = mainChatSource.slice(frameStartIndex, composerStartIndex);
    const composerBlock = mainChatSource.slice(composerStartIndex, composerStartIndex + 1400);

    expect(frameBeforeComposer).not.toContain("onDragOver={onDragOver}");
    expect(frameBeforeComposer).not.toContain("onDrop={onDrop}");
    expect(composerBlock).toContain("onDragOver={onDragOver}");
    expect(composerBlock).toContain("onDrop={onDrop}");
    expect(composerBlock).toContain("KeeyaDropOverlay");
  });

  it("keeps the workspace assistant chat on the same internal surface as main chat", () => {
    const chatStartIndex = workspacePanelSource.indexOf("keeya-workspace-chat keeya-main-chat");
    const composerStartIndex = workspacePanelSource.indexOf("keeya-main-chat-composer");

    expect(chatStartIndex).toBeGreaterThanOrEqual(0);
    expect(composerStartIndex).toBeGreaterThan(chatStartIndex);

    const workspaceBeforeComposer = workspacePanelSource.slice(chatStartIndex, composerStartIndex);
    const workspaceComposerBlock = workspacePanelSource.slice(composerStartIndex, composerStartIndex + 1600);

    expect(workspacePanelSource).toContain("keeya-main-chat-scroll");
    expect(workspacePanelSource).toContain("welcomeMessage");
    expect(workspacePanelSource).toContain("KeeyaUserMessage");
    expect(workspacePanelSource).not.toContain("useConfigureSuggestions");
    expect(workspacePanelSource).not.toContain("shouldShowStarterPrompts");
    expect(workspacePanelSource).not.toContain("min-h-[320px] flex-1 overflow-hidden rounded-[20px]");
    expect(workspacePanelSource).not.toContain("AI Assistant");
    expect(workspacePanelSource).not.toContain("workspaceDisclosure");
    expect(workspacePanelSource).not.toContain("KeeyaSuggestionList");
    expect(workspacePanelSource).not.toContain("quickActions");
    expect(workspacePanelSource).not.toContain("chatInputPlaceholder: context.input");
    expect(workspaceShellSource).not.toContain("Ask Keeya about");
    expect(workspaceBeforeComposer).not.toContain("onDragOver={onDragOver}");
    expect(workspaceBeforeComposer).not.toContain("onDrop={onDrop}");
    expect(workspaceComposerBlock).toContain("onDragOver={onDragOver}");
    expect(workspaceComposerBlock).toContain("KeeyaDropOverlay");
    expect(workspaceComposerBlock).not.toContain("KeeyaSuggestionList");
  });

  it("keeps the workspace assistant side rail flat and denser than the main chat", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");
    const sidebarComposerRule = getCssRule(globalCss, ".keeya-composer-shell-sidebar .keeya-composer-main");
    const sidebarActionsRule = getCssRule(globalCss, ".keeya-composer-sidebar-actions");
    const sidebarWelcomeRule = getCssRule(globalCss, ".keeya-workspace-welcome");
    const noAvatarMessageRule = getCssRule(globalCss, ".keeya-main-chat-user-message-no-avatar");

    expect(workspaceShellSource).toContain("_420px");
    expect(workspaceShellSource).not.toContain("_336px");
    expect(workspacePanelSource).toContain("lg:h-screen");
    expect(workspacePanelSource).toContain("top-0");
    expect(workspacePanelSource).not.toContain("py-[70px]");
    expect(workspacePanelSource).not.toContain("top-[70px]");
    expect(workspacePanelSource).not.toContain("rounded-[24px]");
    expect(workspacePanelSource).not.toContain("shadow-[0_20px_55px");
    expect(workspacePanelSource).toContain("keeya-workspace-welcome");
    expect(workspacePanelSource).not.toContain("grid h-9 w-9");
    expect(workspacePanelSource).not.toContain("rounded-lg border border-[#dbe4ef] bg-white px-4 py-3");
    expect(workspacePanelSource).toContain("showAvatar={false}");
    expect(workspacePanelSource).toContain('layout: "sidebar"');
    expect(workspacePanelSource).toContain("hidePlaceholder: false");
    expect(workspacePanelSource).not.toContain("hidePlaceholder: true");
    expect(composerSource).toContain("hidePlaceholder");
    expect(composerSource).toContain("keeya-composer-sidebar-actions");
    expect(sidebarComposerRule).toContain("grid-template-columns: minmax(0, 1fr)");
    expect(sidebarActionsRule).toContain("justify-content: space-between");
    // AI 编辑注释：侧栏聊天输入框的输入区和工具区属于同一个连续输入面，
    // 不应再保留横向分隔线，否则会把窄侧栏里的 composer 视觉切成两块。
    expect(sidebarActionsRule).not.toMatch(/^\s*border-top\s*:/m);
    expect(sidebarWelcomeRule).toContain("background: transparent");
    expect(noAvatarMessageRule).toContain("justify-content: flex-end");
  });

  it("uses project tokens that are not overwritten by CopilotKit internals", () => {
    const placeholderRule = getCssRule(globalCss, ".keeya-composer-textarea::placeholder");
    const suggestionIconRule = getCssRule(globalCss, ".keeya-main-chat-suggestion svg");

    expect(placeholderRule).toContain("var(--text-secondary)");
    expect(placeholderRule).not.toContain("var(--muted)");
    expect(suggestionIconRule).toContain("var(--text-secondary)");
    expect(suggestionIconRule).not.toContain("var(--muted)");
  });

  it("removes the default CopilotKit white stripe and keeps message bubbles dense", () => {
    const copilotBackgroundRule = getCssRule(globalCss, ".keeya-main-chat [data-copilotkit]");
    const userContentRule = getCssRule(globalCss, ".keeya-main-chat-user-content");
    const userMessageRule = getCssRule(globalCss, ".keeya-main-chat-user-message-renderer");

    expect(copilotBackgroundRule).toContain("background-color: transparent");
    expect(userContentRule).toContain("max-width: min(920px, calc(100% - 52px))");
    expect(userMessageRule).toContain("font-size: 14px");
    expect(userMessageRule).toContain("max-width: 100%");
  });

  it("removes the CopilotKit scroll fade layer from the main chat surface", () => {
    const scrollFadeRule = getCssRule(
      globalCss,
      '.keeya-main-chat [class*="cpk:bg-gradient-to-t"][class*="cpk:pointer-events-none"]',
    );

    expect(scrollFadeRule).toContain("display: none");
  });

  it("renders main chat user messages without the right-side avatar", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");
    const userMessageRule = getCssRule(globalCss, ".keeya-main-chat-user-message");
    const noAvatarRule = getCssRule(globalCss, ".keeya-main-chat-user-message-no-avatar");
    const noAvatarContentRule = getCssRule(
      globalCss,
      ".keeya-main-chat-user-message-no-avatar .keeya-main-chat-user-content",
    );
    const attachmentRule = getCssRule(globalCss, ".keeya-main-chat-message-attachment-list");

    expect(mainChatSource).toContain("showAvatar={false}");
    expect(userMessageRule).toContain("justify-content: flex-end");
    expect(noAvatarRule).toContain("gap: 0");
    expect(noAvatarContentRule).toContain("max-width: min(920px, 100%)");
    expect(attachmentRule).toContain("max-width: 100%");
    expect(composerSource).toContain("CopilotKit 的用户消息 toolbar 内置复制按钮");
    expect(composerSource).toContain("{renderedToolbar}");
  });

  it("keeps message copy buttons visible and close to their content", () => {
    const assistantMarkdownFirstChildRule = getCssRule(
      globalCss,
      ".keeya-main-chat-assistant-markdown > :first-child",
    );
    const assistantMarkdownLastChildRule = getCssRule(
      globalCss,
      ".keeya-main-chat-assistant-markdown > :last-child",
    );
    const toolbarSpacingRule = getCssRule(
      globalCss,
      ".keeya-main-chat-assistant-toolbar,\n.keeya-main-chat-user-toolbar",
    );
    const userToolbarRule = getCssRule(
      globalCss,
      ".keeya-main-chat-user-content .keeya-main-chat-user-toolbar",
    );
    const copyButtonRule = getCssRule(
      globalCss,
      '.keeya-main-chat-assistant-toolbar [data-testid="copilot-copy-button"],\n.keeya-main-chat-user-toolbar [data-testid="copilot-user-copy-button"]',
    );
    const copyIconHideRule = getCssRule(
      globalCss,
      '.keeya-main-chat-assistant-toolbar [data-testid="copilot-copy-button"]:has(svg rect) svg',
    );
    const copyIconShapeRule = getCssRule(
      globalCss,
      '.keeya-main-chat-assistant-toolbar [data-testid="copilot-copy-button"]:has(svg rect)::before',
    );
    const copyIconBackOffsetRule = getCssRule(
      globalCss,
      '.keeya-main-chat-assistant-toolbar [data-testid="copilot-copy-button"]:has(svg rect)::before,\n.keeya-main-chat-user-toolbar [data-testid="copilot-user-copy-button"]:has(svg rect)::before',
    );
    const copyIconFrontOffsetRule = getCssRule(
      globalCss,
      '.keeya-main-chat-assistant-toolbar [data-testid="copilot-copy-button"]:has(svg rect)::after,\n.keeya-main-chat-user-toolbar [data-testid="copilot-user-copy-button"]:has(svg rect)::after',
    );

    // AI 编辑注释：这条 contract 保护两个用户可见细节：
    // 用户消息复制按钮不能再被 CopilotKit 默认 hover 样式藏住；助手和用户复制按钮都应紧跟消息正文。
    expect(assistantMarkdownFirstChildRule).toContain("margin-top: 0");
    expect(assistantMarkdownLastChildRule).toContain("margin-bottom: 0");
    expect(toolbarSpacingRule).toContain("margin-top: 0");
    expect(toolbarSpacingRule).toContain("line-height: 1");
    expect(userToolbarRule).toContain("visibility: visible");
    expect(copyButtonRule).toContain("height: 26px");
    expect(copyButtonRule).toContain("padding: 0");
    expect(copyIconHideRule).toContain("opacity: 0");
    expect(copyIconShapeRule).toContain("width: 11px");
    expect(copyIconShapeRule).toContain("height: 11px");
    expect(copyIconBackOffsetRule).toContain("left: 6px");
    expect(copyIconBackOffsetRule).toContain("top: 6.5px");
    expect(copyIconFrontOffsetRule).toContain("left: 9.9px");
    expect(copyIconFrontOffsetRule).toContain("top: 8.6px");
  });

  it("renders the main chat welcome message like a plain assistant reply inside the scroll flow", () => {
    const welcomeRule = getCssRule(globalCss, ".keeya-main-chat-welcome");
    const scrollSlotSource = readProjectFile("src/components/copilot/stable-main-chat-scroll-view-slot.tsx");
    const fixedWelcomeStartIndex = mainChatSource.indexOf(
      '<section className="keeya-main-chat-rail flex shrink-0"',
    );
    const slotWelcomeIndex = scrollSlotSource.indexOf("keeya-main-chat-welcome");
    const topAnchorIndex = scrollSlotSource.indexOf("StableMainChatHistoryTopAnchor");
    const childrenIndex = scrollSlotSource.indexOf("{scrollViewProps.children}");

    expect(mainChatSource).not.toContain("keeya-main-chat-welcome");
    expect(fixedWelcomeStartIndex).toBe(-1);
    expect(slotWelcomeIndex).toBeGreaterThanOrEqual(0);
    expect(topAnchorIndex).toBeLessThan(slotWelcomeIndex);
    expect(slotWelcomeIndex).toBeLessThan(childrenIndex);
    expect(mainChatSource).not.toContain(">K</div>");
    expect(mainChatSource).not.toContain("grid h-9 w-9");
    expect(mainChatSource).not.toContain("rounded-lg border border-[#dbe4ef] bg-white px-4 py-3");
    expect(scrollSlotSource).not.toContain("CopilotChatAssistantMessage");
    expect(scrollSlotSource).not.toContain("agent.setMessages");
    expect(welcomeRule).toContain("background: transparent");
    expect(welcomeRule).toContain("box-shadow: none");
    expect(welcomeRule).not.toContain("border:");
    expect(welcomeRule).not.toContain("background: var(--bg-card)");
    expect(scrollSlotSource).toContain("text-[14px]");
    expect(mainChatSource).not.toContain("text-[16px]");
  });

  it("keeps a small bottom inset below the main chat composer", () => {
    expect(workspaceShellSource).toContain("px-4 pt-4 pb-4 md:px-5 md:pt-5 md:pb-5");
    expect(workspaceShellSource).not.toContain("pb-0");
  });

  it("keeps restored messages and composer on one responsive conversation rail", () => {
    const railRule = getCssRule(globalCss, ".keeya-main-chat-rail");
    const scrollRule = getCssRule(globalCss, ".keeya-main-chat-scroll");
    const scrollGutterRule = getCssRule(globalCss, ".keeya-main-chat-scroll .cpk\\:overflow-y-auto");
    const messageListRule = getCssRule(globalCss, ".keeya-main-chat-message-list");

    expect(mainChatSource).not.toContain("keeya-main-chat-rail flex shrink-0");
    expect(mainChatSource).toContain("welcomeMessage");
    expect(mainChatSource).toContain("keeya-main-chat-composer keeya-main-chat-rail");
    // AI 编辑注释：滚动条属于整块 Main Chat 画布，而不是正文 rail。
    // 这样大屏下滚动条会贴在对话区域右边，消息内容仍与 composer 共用同一条阅读宽度。
    expect(mainChatSource).toContain("keeya-main-chat-scroll flex min-h-0 flex-1 overflow-hidden");
    expect(mainChatSource).not.toContain("keeya-main-chat-scroll keeya-main-chat-rail");
    expect(railRule).toContain("width: 100%");
    expect(railRule).toContain("max-width: 1280px");
    expect(railRule).toContain("margin-inline: auto");
    expect(scrollRule).toContain("max-width: 100%");
    expect(scrollGutterRule).toContain("scrollbar-gutter: stable");
    expect(messageListRule).toContain("max-width: 1280px");
    expect(messageListRule).toContain("margin-inline: auto");
  });

  it("lets assistant restored content use the full result rail for tables and spreadsheets", () => {
    const assistantMessageRule = getCssRule(globalCss, ".keeya-main-chat-assistant-message");
    const assistantMarkdownRule = getCssRule(globalCss, ".keeya-main-chat-assistant-markdown");
    const assistantTableRule = getCssRule(globalCss, ".keeya-main-chat-assistant-markdown table");
    const scrollSlotSource = readProjectFile("src/components/copilot/stable-main-chat-scroll-view-slot.tsx");

    expect(scrollSlotSource).toContain("keeya-main-chat-welcome min-w-0 text-[14px]");
    expect(mainChatSource).not.toContain("min-w-0 flex-1 rounded-lg");
    expect(mainChatSource).not.toContain("w-full max-w-[920px] rounded-lg");
    expect(assistantMessageRule).toContain("width: 100%");
    expect(assistantMessageRule).toContain("max-width: 100%");
    expect(assistantMarkdownRule).toContain("overflow-x: auto");
    expect(assistantTableRule).toContain("min-width: 720px");
  });

  it("opens report artifact links from assistant markdown in the current workspace tab", () => {
    const reportResultCardSource = readProjectFile("src/components/copilot/main-chat-report-result-card.tsx");

    expect(mainChatSource).toContain('document.addEventListener("click", handleInternalReportLinkClick, true)');
    expect(mainChatSource).toContain('document.removeEventListener("click", handleInternalReportLinkClick, true)');
    expect(mainChatSource).toContain("normalizeMainChatInternalReportHref");
    expect(mainChatSource).toContain('appHref.startsWith("/app/artifacts/reports/")');
    expect(mainChatSource).toContain("navigate(internalHref)");
    expect(mainChatSource).toContain("MainChatReportResultCard");
    expect(mainChatSource).toContain("reportResultEntriesByMessageId");
    expect(reportResultCardSource).toContain('import { Link } from "react-router-dom"');
    expect(reportResultCardSource).toContain("to={report.detailUrl}");
  });

  it("keeps report result cards compact while showing full-row report summaries and export actions", () => {
    const reportResultCardSource = readProjectFile("src/components/copilot/main-chat-report-result-card.tsx");

    expect(reportResultCardSource).toContain("text-[22px]");
    expect(reportResultCardSource).toContain("lg:grid-cols-[minmax(200px,0.8fr)_minmax(0,2fr)_auto]");
    expect(reportResultCardSource).toContain("prepareReportExportNow(report.artifactId, exportFormat)");
    expect(reportResultCardSource).toContain("downloadReportExportFile(prepared.export_file)");
    expect(reportResultCardSource).toContain('exportFormat="pdf"');
    expect(reportResultCardSource).toContain('exportFormat="xlsx"');
    expect(reportResultCardSource).toContain("isMultiReport\n    ? copy.combinedReportTitleLabel");
    expect(reportResultCardSource).toContain("formatPeriodTitle(entry, report.label, entry.reports.length > 1)");
    expect(reportResultCardSource).toContain("lg:grid-cols-[minmax(200px,0.8fr)_minmax(0,2fr)_auto] lg:items-start");
    expect(reportResultCardSource).toContain("alignWithSummaryValues");
    expect(reportResultCardSource).toContain("mt-1 flex min-h-8 items-center break-all");
    expect(reportResultCardSource).toContain("alignWithSummaryValues ? \"lg:pt-5\" : \"\"");
    expect(reportResultCardSource).toContain("flex flex-col");
    expect(reportResultCardSource).toContain("text-sm font-black leading-5 text-[#15235a]");
    expect(reportResultCardSource).toContain("rounded-none border border-[#e3ebf6]");
    expect(reportResultCardSource).not.toContain("flex min-h-[74px] flex-col justify-center rounded-[8px] bg-white");
    expect(reportResultCardSource).not.toContain("@iconify-icons/lucide/external-link");
    expect(reportResultCardSource).not.toContain("@iconify-icons/lucide/download");
    expect(reportResultCardSource).not.toContain("@iconify-icons/lucide/file-spreadsheet");
    expect(reportResultCardSource).not.toContain("lg:grid-cols-3\">\n            {entry.reports.map");
  });

  it("keeps suggestion chips visually secondary to the input area", () => {
    const composerMainRule = getCssRule(globalCss, ".keeya-composer-main");
    const suggestionRule = getCssRule(globalCss, ".keeya-main-chat-suggestion {");

    expect(composerMainRule).toContain("min-height: 64px");
    expect(suggestionRule).toContain("min-height: 32px");
    expect(suggestionRule).toContain("font-size: 11px");
  });

  it("aligns composer icons with text without an excessive left gap", () => {
    const composerMainRule = getCssRule(globalCss, ".keeya-composer-main");
    const inputAreaRule = getCssRule(globalCss, ".keeya-composer-input-area");
    const textareaRule = getCssRule(globalCss, ".keeya-composer-textarea");
    const toolButtonRule = getCssRule(globalCss, ".keeya-composer-tool-button {");

    expect(composerMainRule).toContain("gap: 4px");
    expect(inputAreaRule).toContain("display: flex");
    expect(inputAreaRule).toContain("align-items: center");
    expect(textareaRule).toContain("padding: 8px 0");
    expect(toolButtonRule).toContain("width: 36px");
  });

  it("keeps composer text visually aligned with message text while allowing ten visible rows", () => {
    const textareaRule = getCssRule(globalCss, ".keeya-composer-textarea");
    const sidebarTextareaRule = getCssRule(
      globalCss,
      ".keeya-composer-shell-sidebar .keeya-composer-textarea",
    );
    const imeGuardSource = readProjectFile("src/components/copilot/composer-ime-guard.tsx");

    // AI 编辑注释：CopilotKit 默认 textarea 带有 `cpk:text-[16px]`，
    // Main Chat 输入正文必须以 14px 强覆盖，避免截图中的输入文字回退到第三方默认字号。
    expect(textareaRule).toContain("font-size: 14px !important");
    expect(textareaRule).toContain("max-height: 226px");
    expect(sidebarTextareaRule).toContain("font-size: 14px");
    expect(sidebarTextareaRule).toContain("max-height: 219px");
    expect(imeGuardSource).toContain("COMPOSER_TEXTAREA_MAX_VISIBLE_ROWS = 10");
    expect(imeGuardSource).toContain("resolveComposerTextareaAutosizeStyle");
  });

  it("uses softer corners for the main composer surface", () => {
    const composerOuterRule = getCssRule(globalCss, ".keeya-main-chat-composer {");

    // AI 编辑注释：主聊天输入面现在跟随全站矩形 8px 基准；
    // 附件 pill 仍在全局 CSS 中走 --radius-pill，不把输入容器继续保留为旧的 16px 大圆角。
    expect(mainChatSource).toContain("overflow-hidden rounded-[8px] border border-[#d6e0ec]");
    expect(mainChatSource).not.toContain("overflow-hidden rounded-lg border border-[#d6e0ec]");
    expect(composerOuterRule).toContain("background: var(--bg-card)");
  });

  it("renders attachments as compact previewable chips above the input", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");
    const chipListRule = getCssRule(globalCss, ".keeya-main-chat-attachment-chips");
    const chipRule = getCssRule(globalCss, ".keeya-main-chat-attachment-chip {");

    expect(mainChatSource).toContain("KeeyaAttachmentChips");
    expect(mainChatSource).not.toContain("CopilotChatAttachmentQueue");
    expect(composerSource).toContain("keeya-main-chat-attachment-preview-backdrop");
    expect(composerSource).toContain("setPreviewAttachment(attachment)");
    expect(composerSource).toContain("onRemoveAttachment?.(attachment.id)");
    // AI 编辑注释：用户移除附件后再次选择同名文件时，浏览器只有在原生
    // file input 的 value 被清空后才会重新触发 change；这里守住附件入口
    // 在打开系统选择器前必须重置 input，避免同名凭证无法再次上传。
    expect(composerSource).toContain('input.value = ""');
    expect(composerSource).toContain('role="dialog"');
    expect(chipListRule).toContain("flex-wrap: wrap");
    expect(chipRule).toContain("max-width: 240px");
    expect(chipRule).toContain("min-height: 34px");
  });

  it("keeps failed uploads visible in the composer instead of letting them disappear silently", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");
    const failureStateSource = readProjectFile("src/components/copilot/chat-attachment-failure-state.ts");
    const failedChipRule = getCssRule(globalCss, ".keeya-main-chat-failed-attachment-chip {");

    expect(mainChatSource).toContain("KeeyaFailedAttachmentChips");
    expect(workspacePanelSource).toContain("KeeyaFailedAttachmentChips");
    expect(composerSource).toContain("failedUploadsLabel");
    expect(composerSource).toContain("uploadFailedFallbackLabel");
    expect(failureStateSource).toContain("registerFailedAttachment");
    expect(failureStateSource).toContain("clearFailureForSuccessfulUpload");
    expect(failedChipRule).toContain("linear-gradient(180deg, #fff8f6 0%, #fff3ef 100%)");
  });

  it("renders sent attachments as previewable file pills and image thumbnails", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");
    const messageAttachmentRule = getCssRule(globalCss, ".keeya-main-chat-message-attachment-list");
    const filePillRule = getCssRule(globalCss, ".keeya-main-chat-message-file-pill");
    const imagePreviewRule = getCssRule(globalCss, ".keeya-main-chat-message-image-preview");

    expect(mainChatSource).toContain("KeeyaUserMessage");
    expect(composerSource).toContain("export function KeeyaUserMessage");
    expect(composerSource).toContain("setPreviewAttachment(attachment)");
    expect(composerSource).toContain("emptyContentLabel");
    expect(messageAttachmentRule).toContain("justify-content: flex-end");
    expect(filePillRule).toContain("border-radius: var(--radius-pill)");
    expect(imagePreviewRule).toContain("width: 128px");
    expect(imagePreviewRule).toContain("height: 92px");
  });

  it("uses the generic task-action namespace and shared Button for main task card actions", () => {
    const taskActionCardSource = readProjectFile("src/components/copilot/main-chat-task-action-card.tsx");
    const sharedButtonSource = readProjectFile("../ui/src/components/ui/button.tsx");

    expect(mainChatSource).toContain('useTranslations("mainChat.taskAction")');
    expect(mainChatSource).not.toContain("mainChat.ocrAction");
    expect(taskActionCardSource).toContain('import { Button } from "@keeya/ui"');
    expect(taskActionCardSource).toContain("Button,");
    expect(sharedButtonSource).toContain("focus-visible:ring");
    expect(sharedButtonSource).toContain("hover:");
    expect(taskActionCardSource).not.toContain("bg-[#243656]");
    expect(taskActionCardSource).not.toContain("hover:bg-[#1b2942]");
  });
});
