import * as React from "react";

import { Button } from "./button";

type ConfirmationDialogProps = {
  cancelLabel: string;
  confirmLabel: string;
  description?: React.ReactNode;
  onCancel: () => void;
  onConfirm: () => void;
  open: boolean;
  title: string;
};

function ConfirmationDialog({
  cancelLabel,
  confirmLabel,
  description,
  onCancel,
  onConfirm,
  open,
  title,
}: ConfirmationDialogProps) {
  const titleId = React.useId();
  const descriptionId = React.useId();

  React.useEffect(() => {
    if (!open || typeof document === "undefined") {
      return undefined;
    }

    // AI 编辑注释：确认弹层打开时要冻结页面滚动，并允许用户用 Escape 退出，
    // 这样它才能表现成真正的产品内 modal，而不是“页面上多了一块浮层”。
    const previousOverflow = document.body.style.overflow;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCancel();
      }
    };

    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", handleKeyDown);

    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [onCancel, open]);

  if (!open) {
    return null;
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#0b1020]/45 px-4 py-6"
      onClick={onCancel}
    >
      <div
        aria-describedby={description ? descriptionId : undefined}
        aria-labelledby={titleId}
        aria-modal="true"
        className="w-full max-w-md rounded-[16px] border border-line bg-panel p-5 shadow-[0_24px_60px_rgba(16,24,40,0.18)]"
        onClick={(event) => {
          event.stopPropagation();
        }}
        role="dialog"
      >
        <div className="space-y-2">
          <h2 className="text-lg font-extrabold text-ink" id={titleId}>
            {title}
          </h2>
          {description ? (
            <div className="text-sm font-semibold leading-6 text-muted" id={descriptionId}>
              {description}
            </div>
          ) : null}
        </div>

        <div className="mt-6 flex flex-wrap justify-end gap-3">
          <Button onClick={onCancel} type="button" variant="outline">
            {cancelLabel}
          </Button>
          <Button onClick={onConfirm} type="button">
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  );
}

export { ConfirmationDialog };
