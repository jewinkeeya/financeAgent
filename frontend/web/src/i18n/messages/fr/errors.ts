export const errorsMessagesFr = {
    checkingSession: "Vérification de votre session...",
    noPermission: {
      backToDashboard: "Retour au tableau",
      currentRoleLabel: "Rôle actuel",
      description: "Votre session est valide, mais ce compte n'a pas l'action ou le lot d'accès requis pour cette page.",
      eyebrow: "Pas d'autorisation",
      requiredAllActionsLabel: "Actions requises (toutes)",
      requiredAnyActionsLabel: "Actions requises (au moins une)",
      requiredRolesLabel: "Rôle requis",
      roleLabels: {
        department_head: "Responsable de département",
        employee: "Employé",
        finance: "Finance",
        owner: "Direction",
        system: "Système",
      },
      title: "Cette zone de l'espace de travail n'est pas disponible pour votre rôle.",
    },
    teamsAccessDenied: {
      description:
        "Ce compte Teams n'est lié à aucun membre Keeya synchronisé. Demandez au propriétaire de l'espace de synchroniser ce membre, puis rouvrez l'onglet.",
      eyebrow: "Accès Teams bloqué",
      title: "Cet utilisateur Teams ne peut pas entrer dans l'onglet personnel Keeya.",
    },
    teamsAuthUnavailable: {
      description:
        "Keeya n'a pas pu terminer la connexion Teams dans cet onglet. Rouvrez l'onglet Teams et terminez toute demande de consentement Microsoft. Si le problème continue, demandez à votre administrateur de confirmer que l'application Teams SSO est approuvée pour votre organisation.",
      diagnosticLabel: "Diagnostic : {detail}",
      eyebrow: "Connexion Teams indisponible",
      title: "Cet onglet Teams n'a pas pu restaurer votre session d'espace de travail.",
    },
    notFound: {
      backToIndex: "Retour à l'index",
      eyebrow: "Introuvable",
      title: "Cette page ne fait pas partie de l'espace de travail actuel.",
    },
  } as const;
