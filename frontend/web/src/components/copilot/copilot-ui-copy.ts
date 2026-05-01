import type { CopilotChatLabels } from "@copilotkit/react-core/v2";

import { type LocaleCode } from "@/i18n/locales";

type CopilotComposerCopy = {
  attachmentOnlyMessage: string;
  attachedFilesLabel: string;
  attachLabel: string;
  attachmentFallbackLabel: string;
  closePreviewLabel: string;
  dismissFailedUploadLabel: string;
  dropLabel: string;
  emptyContentLabel: string;
  failedUploadsLabel: string;
  finishVoiceLabel: string;
  loadEarlierMessagesLabel: string;
  loadingEarlierMessagesLabel: string;
  openFileLabel: string;
  photoLabel: string;
  preparingPreviewLabel: string;
  previewAttachmentLabel: string;
  queueLabel: string;
  queuedMessagesLabel: string;
  queuedSubmissionStatusLabel: string;
  removeAttachmentLabel: string;
  removeQueuedSubmissionLabel: string;
  sendLabel: string;
  stopLabel: string;
  transcribingLabel: string;
  unsupportedAttachmentMessage: string;
  uploadFailedFallbackLabel: string;
  voiceLabel: string;
  voiceUnavailableTitle: string;
  workspaceDisclosure: string;
};

type CopilotUiCopy = {
  composer: CopilotComposerCopy;
  labels: Partial<CopilotChatLabels>;
};

const COPILOT_UI_COPY = {
  en: {
    composer: {
      attachmentOnlyMessage: "Process the attached finance file.",
      attachedFilesLabel: "Attached files",
      attachLabel: "Attach file or take photo",
      attachmentFallbackLabel: "Attachment",
      closePreviewLabel: "Close preview",
      dismissFailedUploadLabel: "Dismiss failed upload",
      dropLabel: "Drop files to attach them",
      emptyContentLabel: "(No content)",
      failedUploadsLabel: "Upload issues",
      finishVoiceLabel: "Finish voice input",
      loadEarlierMessagesLabel: "Scroll up to load earlier messages",
      loadingEarlierMessagesLabel: "Loading earlier messages...",
      openFileLabel: "Open file",
      photoLabel: "Take photo",
      preparingPreviewLabel: "Preparing preview...",
      previewAttachmentLabel: "Preview",
      queueLabel: "Queue message",
      queuedMessagesLabel: "Queued messages",
      queuedSubmissionStatusLabel: "Queued",
      removeAttachmentLabel: "Remove",
      removeQueuedSubmissionLabel: "Remove queued message",
      sendLabel: "Send message",
      stopLabel: "Stop response",
      transcribingLabel: "Transcribing audio...",
      unsupportedAttachmentMessage:
        "Main Chat only accepts PDF, CSV/OFX, XLS/XLSX, or PNG/JPEG/HEIC finance files.",
      uploadFailedFallbackLabel: "Attachment upload failed.",
      voiceLabel: "Voice input",
      voiceUnavailableTitle: "Voice input requires a configured transcription service",
      workspaceDisclosure:
        "Files, photos, and voice notes are sent with this conversation. Backend task results remain the business source of truth.",
    },
    labels: {
      chatInputPlaceholder: "Type a message...",
      chatInputToolbarAddButtonLabel: "Attach or take a photo",
      chatInputToolbarCancelTranscribeButtonLabel: "Cancel",
      chatInputToolbarFinishTranscribeButtonLabel: "Finish",
      chatInputToolbarStartTranscribeButtonLabel: "Voice",
    },
  },
  fr: {
    composer: {
      attachmentOnlyMessage: "Traitez le fichier financier joint.",
      attachedFilesLabel: "Fichiers joints",
      attachLabel: "Joindre un fichier ou prendre une photo",
      attachmentFallbackLabel: "Pièce jointe",
      closePreviewLabel: "Fermer l'aperçu",
      dismissFailedUploadLabel: "Fermer l’échec de téléversement",
      dropLabel: "Déposez des fichiers pour les joindre",
      emptyContentLabel: "(Aucun contenu)",
      failedUploadsLabel: "Problèmes de téléversement",
      finishVoiceLabel: "Terminer la saisie vocale",
      loadEarlierMessagesLabel: "Faites défiler vers le haut pour charger les messages précédents",
      loadingEarlierMessagesLabel: "Chargement des messages précédents...",
      openFileLabel: "Ouvrir le fichier",
      photoLabel: "Prendre une photo",
      preparingPreviewLabel: "Préparation de l'aperçu...",
      previewAttachmentLabel: "Aperçu",
      queueLabel: "Mettre le message en attente",
      queuedMessagesLabel: "Messages en attente",
      queuedSubmissionStatusLabel: "En attente",
      removeAttachmentLabel: "Retirer",
      removeQueuedSubmissionLabel: "Retirer le message en attente",
      sendLabel: "Envoyer le message",
      stopLabel: "Arrêter la réponse",
      transcribingLabel: "Transcription audio en cours...",
      unsupportedAttachmentMessage:
        "Main Chat accepte uniquement les fichiers financiers PDF, CSV/OFX, XLS/XLSX ou PNG/JPEG/HEIC.",
      uploadFailedFallbackLabel: "Le téléversement de la pièce jointe a échoué.",
      voiceLabel: "Saisie vocale",
      voiceUnavailableTitle: "La saisie vocale nécessite un service de transcription configuré",
      workspaceDisclosure:
        "Les fichiers, photos et notes vocales sont envoyés avec cette conversation. Les résultats des tâches backend restent la source de vérité métier.",
    },
    labels: {
      chatInputPlaceholder: "Tapez un message...",
      chatInputToolbarAddButtonLabel: "Joindre ou prendre une photo",
      chatInputToolbarCancelTranscribeButtonLabel: "Annuler",
      chatInputToolbarFinishTranscribeButtonLabel: "Terminer",
      chatInputToolbarStartTranscribeButtonLabel: "Voix",
    },
  },
} satisfies Record<string, CopilotUiCopy>;

export function getCopilotUiCopy(locale?: string): CopilotUiCopy {
  const normalizedLocale = locale?.toLowerCase();

  if (normalizedLocale?.startsWith("en") || normalizedLocale === "english") {
    return COPILOT_UI_COPY.en;
  }

  if (normalizedLocale?.startsWith("fr") || normalizedLocale === "français") {
    return COPILOT_UI_COPY.fr;
  }

  return COPILOT_UI_COPY.en;
}
