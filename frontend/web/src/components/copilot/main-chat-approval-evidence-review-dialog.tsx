import { createElement, type ChangeEvent, type FormEvent } from "react";

import { Button } from "@keeya/ui";

import {
  buildEvidenceReviewReasons,
  type MainChatApprovalEvidenceReviewDraft,
  type MainChatApprovalEvidenceReviewFieldKey,
} from "@/lib/main-chat-approval-evidence-review";
import type { MainChatApprovalSubmitEvidenceRow } from "@/lib/main-chat-approval-submit-card";
import type { MainChatApprovalSubmitCardCopy } from "@/components/copilot/main-chat-approval-submit-card";

export function MainChatApprovalEvidenceReviewDialog({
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
  const reviewReasons = buildEvidenceReviewReasons(copy, row, draft);
  return createElement(
    "form",
    {
      "aria-modal": "true",
      className:
        "rounded-[8px] border border-warning-soft bg-warning-soft px-3 py-3 text-warning-foreground",
      onSubmit,
      role: "dialog",
    },
    createElement(
      "div",
      { className: "flex flex-wrap items-start justify-between gap-3" },
      createElement(
        "div",
        null,
        createElement("h4", { className: "text-[14px] font-extrabold" }, copy.evidenceReviewTitle),
        createElement(
          "p",
          { className: "mt-1 text-[12px] font-bold leading-5" },
          copy.evidenceReviewDescription,
        ),
      ),
      createElement(
        Button,
        { onClick: onClose, size: "sm", type: "button", variant: "outline" },
        copy.evidenceReviewClose,
      ),
    ),
    createElement(
      "div",
      { className: "mt-3 grid gap-3 md:grid-cols-2" },
      renderEvidenceReviewInput(copy, "supplier_name", draft.supplier_name, onChange),
      renderEvidenceReviewInput(copy, "invoice_number", draft.invoice_number, onChange),
      renderEvidenceReviewInput(copy, "invoice_date", draft.invoice_date, onChange),
      renderEvidenceReviewInput(copy, "amount_ttc", draft.amount_ttc, onChange),
      renderEvidenceReviewInput(copy, "currency", draft.currency, onChange),
      // AI 编辑注释：分类字段仅保存 OCR/人工 Review 建议，不代表正式分类结果。
      // 与金额、日期同表单保存，是为了让提交审批后的凭证 projection 带上人工确认过的候选分类。
      renderEvidenceReviewInput(copy, "category_id", draft.category_id, onChange),
      renderEvidenceReviewInput(copy, "pcg_account", draft.pcg_account, onChange),
    ),
    submitState.status === "failed"
      ? createElement("p", { className: "mt-2 text-[12px] font-bold text-danger" }, submitState.message ?? copy.evidenceReviewError)
      : null,
    reviewReasons.length > 0
      ? createElement(
          "div",
          { className: "mt-3" },
          createElement("p", { className: "text-[12px] font-extrabold" }, copy.evidenceReviewRisksTitle),
          createElement(
            "ul",
            { className: "mt-2 grid gap-1 text-[12px] font-bold leading-5" },
            reviewReasons.map((reason) =>
              createElement("li", { className: "break-words", key: reason }, reason),
            ),
          ),
        )
      : null,
    createElement(
      "div",
      { className: "mt-3 flex justify-end" },
      createElement(
        Button,
        {
          className: "min-h-11 min-w-[120px] rounded-[12px] px-5 text-[14px] font-bold text-white",
          disabled: submitState.status === "saving",
          size: "default",
          style: {
            backgroundColor: "var(--ink)",
            borderColor: "var(--ink)",
            borderRadius: "12px",
            color: "#fff",
            fontSize: "14px",
            lineHeight: "20px",
          },
          type: "submit",
          variant: "toolbarActive",
        },
        submitState.status === "saving" ? copy.evidenceReviewSaving : copy.evidenceReviewSave,
      ),
    ),
  );
}

function renderEvidenceReviewInput(
  copy: MainChatApprovalSubmitCardCopy,
  key: MainChatApprovalEvidenceReviewFieldKey,
  value: string,
  onChange: (key: MainChatApprovalEvidenceReviewFieldKey, value: string) => void,
) {
  return createElement(
    "label",
    { className: "grid gap-1 text-[12px] font-extrabold" },
    copy.evidenceFieldLabels[key],
    createElement("input", {
      className:
        "h-10 rounded-[8px] border border-warning bg-white px-3 text-[13px] font-bold text-[color:var(--ink)] outline-none",
      name: key,
      onChange: (event: ChangeEvent<HTMLInputElement>) => onChange(key, event.target.value),
      value,
    }),
  );
}
