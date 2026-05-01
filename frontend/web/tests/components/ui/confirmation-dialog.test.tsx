import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ConfirmationDialog } from "@keeya/ui";

describe("ConfirmationDialog", () => {
  it("renders a product dialog shell with cancel and confirm actions when open", () => {
    // 中文注释：这里锁住共享确认弹层的最小可见语义：
    // 必须是页面内 dialog，有遮罩、有标题/说明、有取消与确认按钮，避免未来又退回系统原生 confirm。
    const html = renderToStaticMarkup(
      createElement(ConfirmationDialog, {
        cancelLabel: "Cancel",
        confirmLabel: "Confirm",
        description: "The approval workflow will be updated immediately.",
        onCancel: () => undefined,
        onConfirm: () => undefined,
        open: true,
        title: "Return for supplement?",
      }),
    );

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-modal="true"');
    expect(html).toContain("fixed inset-0");
    expect(html).toContain("Return for supplement?");
    expect(html).toContain("The approval workflow will be updated immediately.");
    expect(html).toContain(">Cancel<");
    expect(html).toContain(">Confirm<");
  });

  it("renders nothing while closed", () => {
    // 中文注释：关闭态不能残留不可见遮罩或占位 DOM，
    // 否则审批详情页即使未触发二次确认，也会凭空吞掉点击或影响布局。
    const html = renderToStaticMarkup(
      createElement(ConfirmationDialog, {
        cancelLabel: "Cancel",
        confirmLabel: "Confirm",
        description: "The approval workflow will be updated immediately.",
        onCancel: () => undefined,
        onConfirm: () => undefined,
        open: false,
        title: "Return for supplement?",
      }),
    );

    expect(html).toBe("");
  });
});
