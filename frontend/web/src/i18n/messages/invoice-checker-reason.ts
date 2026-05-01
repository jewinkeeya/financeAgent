export const INVOICE_CHECKER_REASON_CODES = [
  "FILE_CORRUPTED",
  "UNSUPPORTED_FORMAT",
  "SCANNED_PDF_DETECTED",
  "NON_VOUCHER_DOCUMENT",
  "DUPLICATE_DETECTED",
  "AMOUNT_INCONSISTENCY_FAIL",
  "AMOUNT_TRIANGLE_MISMATCH",
  "OCR_CORE_FIELDS_INSUFFICIENT",
  "OCR_CORE_FIELD_PARTIAL_MISSING",
  "LEGAL_ELEMENT_RISK",
  "TVA_RATE_OUT_OF_RANGE",
  "UPSTREAM_TIMEOUT",
  "UPSTREAM_RETRY_EXHAUSTED",
  "PROVIDER_QUOTA_EXCEEDED",
  "PROVIDER_EMPTY_RESPONSE",
  "PROVIDER_TIMEOUT",
  "PROVIDER_NETWORK_ERROR",
] as const;

export const INVOICE_CHECKER_SUGGESTED_ACTION_KEYS = [
  "resubmit",
  "manual_review",
  "contact_finance",
  "wait_provider",
] as const;

export type InvoiceCheckerReasonCode = (typeof INVOICE_CHECKER_REASON_CODES)[number];
export type InvoiceCheckerSeverity = "FAIL" | "WARN";
export type InvoiceCheckerReasonCategory =
  | "core_fields"
  | "amount"
  | "legal"
  | "provider_failure";
export type InvoiceCheckerSuggestedActionKey =
  (typeof INVOICE_CHECKER_SUGGESTED_ACTION_KEYS)[number];

export type InvoiceCheckerReasonMessage = {
  category: InvoiceCheckerReasonCategory;
  displayText: string;
  i18nKey: string;
  severity: InvoiceCheckerSeverity;
  suggestedActionKey: InvoiceCheckerSuggestedActionKey;
};

export type InvoiceCheckerReasonMessages = {
  reasons: Record<InvoiceCheckerReasonCode, InvoiceCheckerReasonMessage>;
  suggestedActions: Record<InvoiceCheckerSuggestedActionKey, string>;
  unknownReason: {
    displayText: string;
    severity: InvoiceCheckerSeverity;
    category: InvoiceCheckerReasonCategory;
    suggestedActionKey: InvoiceCheckerSuggestedActionKey;
  };
};

function reason(
  code: InvoiceCheckerReasonCode,
  displayText: string,
  severity: InvoiceCheckerSeverity,
  category: InvoiceCheckerReasonCategory,
  suggestedActionKey: InvoiceCheckerSuggestedActionKey,
): InvoiceCheckerReasonMessage {
  // AI 编辑注释：前后端用同一个 i18n key 约定做离线完整性校验。
  // 这里不承载业务状态，只把已注册 reason_code 和 UI 文案 key 绑定起来。
  return {
    category,
    displayText,
    i18nKey: `invoice_checker_reason.reasons.${code}.display_text`,
    severity,
    suggestedActionKey,
  };
}

export const invoiceCheckerReasonMessagesEn = {
  reasons: {
    FILE_CORRUPTED: reason("FILE_CORRUPTED", "The uploaded file cannot be read.", "FAIL", "legal", "resubmit"),
    UNSUPPORTED_FORMAT: reason("UNSUPPORTED_FORMAT", "This file format is not supported for voucher OCR.", "FAIL", "legal", "resubmit"),
    SCANNED_PDF_DETECTED: reason("SCANNED_PDF_DETECTED", "The scanned PDF is not clear enough for reliable OCR.", "FAIL", "legal", "resubmit"),
    NON_VOUCHER_DOCUMENT: reason("NON_VOUCHER_DOCUMENT", "The file is not a formal voucher.", "FAIL", "legal", "contact_finance"),
    DUPLICATE_DETECTED: reason("DUPLICATE_DETECTED", "A similar voucher already exists.", "WARN", "legal", "manual_review"),
    AMOUNT_INCONSISTENCY_FAIL: reason("AMOUNT_INCONSISTENCY_FAIL", "The voucher amounts do not reconcile.", "FAIL", "amount", "manual_review"),
    AMOUNT_TRIANGLE_MISMATCH: reason("AMOUNT_TRIANGLE_MISMATCH", "The tax and total amount triangle does not reconcile.", "FAIL", "amount", "manual_review"),
    OCR_CORE_FIELDS_INSUFFICIENT: reason("OCR_CORE_FIELDS_INSUFFICIENT", "Required voucher fields are missing.", "FAIL", "core_fields", "resubmit"),
    OCR_CORE_FIELD_PARTIAL_MISSING: reason("OCR_CORE_FIELD_PARTIAL_MISSING", "One required voucher field is missing.", "FAIL", "core_fields", "resubmit"),
    LEGAL_ELEMENT_RISK: reason("LEGAL_ELEMENT_RISK", "Legal invoice elements need finance review.", "WARN", "legal", "contact_finance"),
    TVA_RATE_OUT_OF_RANGE: reason("TVA_RATE_OUT_OF_RANGE", "The VAT rate is outside the expected range.", "WARN", "legal", "contact_finance"),
    UPSTREAM_TIMEOUT: reason("UPSTREAM_TIMEOUT", "The OCR provider timed out.", "FAIL", "provider_failure", "wait_provider"),
    UPSTREAM_RETRY_EXHAUSTED: reason("UPSTREAM_RETRY_EXHAUSTED", "The OCR provider exhausted its retries.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_QUOTA_EXCEEDED: reason("PROVIDER_QUOTA_EXCEEDED", "The OCR provider quota is exhausted.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_EMPTY_RESPONSE: reason("PROVIDER_EMPTY_RESPONSE", "The OCR provider returned no usable result.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_TIMEOUT: reason("PROVIDER_TIMEOUT", "The OCR provider request timed out.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_NETWORK_ERROR: reason("PROVIDER_NETWORK_ERROR", "The OCR provider network request failed.", "FAIL", "provider_failure", "wait_provider"),
  },
  suggestedActions: {
    resubmit: "Re-upload the voucher.",
    manual_review: "Review the voucher manually.",
    contact_finance: "Contact finance before using this voucher.",
    wait_provider: "Retry after the OCR provider recovers.",
  },
  unknownReason: {
    displayText: "The OCR issue is not recognized yet.",
    severity: "FAIL",
    category: "legal",
    suggestedActionKey: "manual_review",
  },
} as const satisfies InvoiceCheckerReasonMessages;

export const invoiceCheckerReasonMessagesFr = {
  reasons: {
    FILE_CORRUPTED: reason("FILE_CORRUPTED", "Le fichier téléversé est illisible.", "FAIL", "legal", "resubmit"),
    UNSUPPORTED_FORMAT: reason("UNSUPPORTED_FORMAT", "Ce format de fichier n'est pas pris en charge pour l'OCR des justificatifs.", "FAIL", "legal", "resubmit"),
    SCANNED_PDF_DETECTED: reason("SCANNED_PDF_DETECTED", "Le PDF scanné n'est pas assez net pour un OCR fiable.", "FAIL", "legal", "resubmit"),
    NON_VOUCHER_DOCUMENT: reason("NON_VOUCHER_DOCUMENT", "Le fichier n'est pas un justificatif formel.", "FAIL", "legal", "contact_finance"),
    DUPLICATE_DETECTED: reason("DUPLICATE_DETECTED", "Un justificatif similaire existe déjà.", "WARN", "legal", "manual_review"),
    AMOUNT_INCONSISTENCY_FAIL: reason("AMOUNT_INCONSISTENCY_FAIL", "Les montants du justificatif ne se réconcilient pas.", "FAIL", "amount", "manual_review"),
    AMOUNT_TRIANGLE_MISMATCH: reason("AMOUNT_TRIANGLE_MISMATCH", "Le triangle taxe et total ne se réconcilie pas.", "FAIL", "amount", "manual_review"),
    OCR_CORE_FIELDS_INSUFFICIENT: reason("OCR_CORE_FIELDS_INSUFFICIENT", "Des champs obligatoires du justificatif manquent.", "FAIL", "core_fields", "resubmit"),
    OCR_CORE_FIELD_PARTIAL_MISSING: reason("OCR_CORE_FIELD_PARTIAL_MISSING", "Un champ obligatoire du justificatif manque.", "FAIL", "core_fields", "resubmit"),
    LEGAL_ELEMENT_RISK: reason("LEGAL_ELEMENT_RISK", "Les éléments légaux de la facture doivent être revus par la finance.", "WARN", "legal", "contact_finance"),
    TVA_RATE_OUT_OF_RANGE: reason("TVA_RATE_OUT_OF_RANGE", "Le taux de TVA est hors de la plage attendue.", "WARN", "legal", "contact_finance"),
    UPSTREAM_TIMEOUT: reason("UPSTREAM_TIMEOUT", "Le fournisseur OCR a expiré.", "FAIL", "provider_failure", "wait_provider"),
    UPSTREAM_RETRY_EXHAUSTED: reason("UPSTREAM_RETRY_EXHAUSTED", "Le fournisseur OCR a épuisé ses tentatives.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_QUOTA_EXCEEDED: reason("PROVIDER_QUOTA_EXCEEDED", "Le quota du fournisseur OCR est épuisé.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_EMPTY_RESPONSE: reason("PROVIDER_EMPTY_RESPONSE", "Le fournisseur OCR n'a renvoyé aucun résultat exploitable.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_TIMEOUT: reason("PROVIDER_TIMEOUT", "La requête au fournisseur OCR a expiré.", "FAIL", "provider_failure", "wait_provider"),
    PROVIDER_NETWORK_ERROR: reason("PROVIDER_NETWORK_ERROR", "La requête réseau au fournisseur OCR a échoué.", "FAIL", "provider_failure", "wait_provider"),
  },
  suggestedActions: {
    resubmit: "Téléversez à nouveau le justificatif.",
    manual_review: "Revoyez le justificatif manuellement.",
    contact_finance: "Contactez la finance avant d'utiliser ce justificatif.",
    wait_provider: "Réessayez après le rétablissement du fournisseur OCR.",
  },
  unknownReason: {
    displayText: "Le problème OCR n'est pas encore reconnu.",
    severity: "FAIL",
    category: "legal",
    suggestedActionKey: "manual_review",
  },
} as const satisfies InvoiceCheckerReasonMessages;
