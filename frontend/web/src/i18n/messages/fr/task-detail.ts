export const taskDetailMessagesFr = {
    backToPending: "Retour aux attentes",
    description: "Inspectez l'état courant de la tâche, la route cible et la prochaine action sans quitter l'espace de travail.",
    errorDescription: "Le détail de la tâche n'a pas pu être chargé.",
    errorTitle: "Détail indisponible",
    eyebrow: "File de tâches",
    fields: {
      actionState: "État d'action",
      due: "Échéance",
      job: "Job",
      latestUpdate: "Dernière mise à jour",
      nextAction: "Action suivante",
      object: "Objet",
      status: "Statut",
      verification: "Vérification",
    },
    guidance: {
      actionable: "Cette tâche est prête pour votre rôle courant. Vérifiez le dernier état puis continuez via la route liée si une page métier plus détaillée existe.",
      expired: "Cette tâche est expirée. Vérifiez d'abord le dernier état ici, puis relancez-la ou attendez une version plus récente si un suivi reste nécessaire.",
      notAllowed: "Vous pouvez consulter le dernier état ici, mais l'action courante appartient à un autre rôle ou acteur et ne peut pas être exécutée dans cette session.",
      openLatest: "Une version plus récente de la tâche est disponible. Ouvrez la dernière version avant de continuer afin d'éviter d'agir sur une carte obsolète.",
      readonly: "Cette tâche est en lecture seule. Utilisez cette page pour relire la projection courante, puis ouvrez la page métier liée lorsqu'une route plus détaillée existe.",
    },
    loadingDescription: "Lecture du détail courant de la tâche depuis la Task Inbox du backend.",
    loadingTitle: "Chargement du détail",
    ocrCandidate: {
      confirmAccepted: "Les champs ont été soumis pour confirmation.",
      confirmError: "La confirmation n'a pas pu être envoyée.",
      confirming: "Confirmation des champs",
      emptyValue: "Aucune valeur",
      fieldStatus: {
        candidate: "Candidat",
        confirmed: "Confirmé",
      },
      hint: {
        candidate: "Ces valeurs sont des candidates OCR. Elles ne sont pas des faits financiers confirmés tant que cette action n'est pas envoyée.",
        confirmed: "Ces valeurs OCR ont été soumises pour confirmation. L'état comptable final reste celui de la facture ou de l'écriture en aval.",
      },
      reason: {
        generic: "Revue requise",
        LEGAL_ELEMENT_RISK: "Éléments légaux à vérifier",
        TVA_RATE_OUT_OF_RANGE: "Taux de taxe à vérifier",
      },
      sectionTitle: {
        candidate: "Champs candidats du justificatif",
        confirmed: "Champs confirmés du justificatif",
      },
      source: {
        normalizedValue: "Valeur OCR normalisée",
      },
      status: {
        candidate: "À confirmer",
        confirmed: "Confirmé",
      },
      title: {
        candidate: "Les champs du justificatif doivent être confirmés",
        confirmed: "Champs du justificatif confirmés",
      },
    },
    title: "Détail de la tâche",
    whatHappensNext: "Étape suivante",
  } as const;
