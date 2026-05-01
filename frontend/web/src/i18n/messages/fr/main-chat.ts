import { mainChatApprovalSubmitMessagesFr } from "../main-chat-approval-submit";

export const mainChatMessagesFr = {
    approvalSubmit: mainChatApprovalSubmitMessagesFr,
    // AI 编辑注释：Main Chat 首屏 composer 下方固定展示这些入口。
    // 文案只用于发起对话请求，不代表前端可直接计算或写入财务结果。
    quickActions: {
      analysis: {
        label: "Analyse",
        message: "Résumez les risques actuels de l'espace finance.",
      },
      reports: {
        label: "Rapports",
        message: "Ouvrez le centre de rapports et expliquez les dernières alertes.",
      },
    },
    taskAction: {
      actionDescriptions: {
        approve_request: "Ouvrez la tâche d'approbation avant de décider.", confirm_fields: "Confirmez les champs extraits dans le détail de tâche avant le traitement aval.", contact_admin: "Contactez un administrateur pour rétablir le vérificateur avant d'utiliser le résultat.", correct_classification: "Revoyez la tâche de classification avant le traitement aval.", mark_invalid: "Ouvrez le détail de tâche pour marquer le fichier invalide ou joindre un justificatif formel.", resolve_duplicate: "Traitez le doublon depuis le détail de tâche.", return_for_supplement: "Ouvrez le détail de tâche pour demander les pièces manquantes.", review_report_warning: "Revoyez l'alerte de rapport dans le détail de tâche.", upload_materials: "Ajoutez les pièces justificatives depuis le détail de tâche.", upload_missing_file: "Ajoutez le fichier formel manquant depuis le détail de tâche.",
      },
      actionDirectionLabel: "Prochaine action",
      businessResultNotGenerated: "Aucun résultat métier n'a été généré depuis ce fichier.",
      dismissLabel: "Masquer la carte de tâche",
      fallbackActionDescription: "Revoyez le dernier état de tâche dans la file avant d'utiliser le résultat.",
      fallbackReasonDescription: "La tâche doit être revue avant que la finance puisse utiliser le résultat.",
      fallbackSummary: "Fichier financier téléversé",
      fieldLabels: { actionFailure: "Problème d'action", job: "Job ID", reason: "Raison du risque", status: "Statut de tâche", verification: "Vérification" },
      markInvalidDescription: "Ce fichier ne ressemble pas à un justificatif formel utilisable. Ouvrez le détail pour le marquer invalide ou téléverser un justificatif formel.",
      primaryOpenPending: "Ouvrir la file",
      primaryOpenTask: "Ouvrir le détail de tâche",
      reasonDescriptions: {
        NON_VOUCHER_DOCUMENT: "Le fichier est une pièce d'appui, pas un justificatif formel pouvant créer un résultat financier.", OCR_CORE_FIELDS_INSUFFICIENT: "Des champs obligatoires du justificatif manquent ou sont trop incertains pour le traitement aval.", verifier_unavailable: "Le vérificateur est temporairement indisponible, le résultat n'est donc pas fiable pour l'instant.",
      },
      statusDescriptions: {
        FAIL: "Vérification échouée", PASS: "Vérifié", WARN: "Vérifié avec alertes", cancelled: "Annulé", expired: "Expiré", failed: "Échec", forbidden: "Action indisponible", pending: "En attente", queued: "En file", requires_user_action: "Action requise", running: "En cours", succeeded: "Terminé", token_expired: "Action expirée", validation_error: "Validation de l'action échouée", version_mismatch: "Version de tâche plus récente disponible", wrong_actor: "Autre responsable requis",
      },
      title: "Tâche à traiter",
    },
  } as const;
