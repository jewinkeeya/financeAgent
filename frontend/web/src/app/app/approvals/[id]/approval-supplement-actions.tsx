import { Button, ConfirmationDialog } from "@keeya/ui";

const DETAIL_CARD_CLASS_NAME =
  "rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_16px_36px_rgba(56,86,151,0.09)]";
const VOUCHER_UPLOAD_ACCEPT = ".pdf,.png,.jpg,.jpeg,.heic,.heif,.xls,.xlsx";

type ApprovalSupplementTranslator = (key: string, values?: Record<string, string | number>) => string;

export type ApprovalSupplementUploadedFile = {
  fileName: string;
  sourceFileId: string;
};

export function buildSupplementItems({
  currentAmountMinor,
  currentPurpose,
  nextAmountMinor,
  nextPurpose,
  uploadedFileCount,
}: {
  currentAmountMinor: number;
  currentPurpose: string;
  nextAmountMinor: number;
  nextPurpose: string;
  uploadedFileCount: number;
}) {
  const items: string[] = [];
  if (nextAmountMinor !== currentAmountMinor) {
    items.push("amount_minor");
  }
  if (nextPurpose.trim() !== currentPurpose.trim()) {
    items.push("purpose_description");
  }
  if (uploadedFileCount > 0) {
    items.push("supporting_materials");
  }
  return items.length > 0 ? items : ["applicant_resubmission"];
}

export function renderApprovalSupplementActionPanel({
  disabled,
  isUploading,
  onCancelClose,
  onClose,
  onRequestClose,
  onResubmit,
  onUploadFiles,
  pendingCloseConfirmation,
  t,
  uploadedFiles,
}: {
  disabled: boolean;
  isUploading: boolean;
  onCancelClose: () => void;
  onClose: () => Promise<void>;
  onRequestClose: () => void;
  onResubmit: () => Promise<void>;
  onUploadFiles: (files: File[]) => Promise<void>;
  pendingCloseConfirmation: boolean;
  t: ApprovalSupplementTranslator;
  uploadedFiles: ApprovalSupplementUploadedFile[];
}) {
  const isBusy = disabled || isUploading;
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("approvalActions")}</h2>
      <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">
        {t("supplementActionsDescription")}
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <label
          className={`inline-flex min-h-10 cursor-pointer items-center justify-center rounded-[8px] border border-[color:var(--line)] bg-white px-4 text-sm font-extrabold text-[color:var(--ink)] shadow-[var(--shadow-soft)] transition hover:border-[color:var(--accent)] ${isBusy ? "pointer-events-none opacity-60" : ""}`}
        >
          <input
            accept={VOUCHER_UPLOAD_ACCEPT}
            className="sr-only"
            disabled={isBusy}
            multiple
            onChange={(event) => {
              const files = Array.from(event.currentTarget.files ?? []);
              event.currentTarget.value = "";
              if (files.length > 0) {
                void onUploadFiles(files);
              }
            }}
            type="file"
          />
          <span>{isUploading ? t("uploadingMaterials") : t("uploadInvoiceAndMaterials")}</span>
        </label>
        <Button
          disabled={isBusy}
          onClick={() => {
            void onResubmit();
          }}
          type="button"
        >
          {disabled ? t("runningAction") : t("resubmitApproval")}
        </Button>
        <Button disabled={isBusy} onClick={onRequestClose} type="button" variant="outline">
          {t("closeReturnedApproval")}
        </Button>
      </div>
      {uploadedFiles.length > 0 ? (
        <div className="mt-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)] px-4 py-3">
          <p className="text-xs font-bold uppercase text-[color:var(--muted)]">{t("uploadedMaterials")}</p>
          <ul className="mt-2 grid gap-2">
            {uploadedFiles.map((file) => (
              <li className="break-words text-sm font-bold text-[color:var(--ink)]" key={file.sourceFileId}>
                {file.fileName}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <ConfirmationDialog
        cancelLabel={t("common.cancel")}
        confirmLabel={t("closeReturnedApproval")}
        description={t("closeReturnedApprovalConfirmDescription")}
        onCancel={onCancelClose}
        onConfirm={() => {
          onCancelClose();
          void onClose();
        }}
        open={pendingCloseConfirmation}
        title={t("closeReturnedApprovalConfirmTitle")}
      />
    </section>
  );
}
