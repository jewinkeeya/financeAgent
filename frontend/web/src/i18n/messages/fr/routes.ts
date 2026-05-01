import { rulesManagementScaffoldCopyFr } from "../rules-management";

export const routesMessagesFr = {
    home: {
      description:
        "Routes Web, Desktop et Teams pour le flux financier porté par le PRD. Les données de démo sont en lecture seule ; l'état officiel reste côté backend.",
      openDashboard: "Ouvrir le tableau",
      title: "Espace de démo",
    },
    placeholder: {
      backToIndex: "Retour à l'index",
      businessSafe:
        "Cette route est réservée à une implémentation portée par le PRD. Elle ne lit, calcule ni écrit encore de données métier.",
      nextStep: "Prochaine étape",
      objectId: "ID objet",
      prepareFeatureImplementation: "Préparer l'implémentation",
      route: "Route",
      routeSkeleton: "Squelette de route",
    },
    scaffold: {
      activation: {
        description: "Entrée d'activation Magic Link et invitation pour les fondateurs.",
        eyebrow: "Entrée publique",
        primaryAction: "Préparer le formulaire d'activation",
        title: "Activation",
      },
      approvals: { description: "Liste des tickets d'approbation pour statut, décisions en attente et traçabilité d'audit.", eyebrow: "Espace de travail", primaryAction: "Ouvrir les approbations", title: "Approbations" },
      approvalDetail: {
        description: "Détail du ticket d'approbation avec preuves, règles, chronologie, commentaires et actions.",
        eyebrow: "Espace de travail",
        primaryAction: "Préparer le panneau d'approbation",
        title: "Détail d'approbation",
      },
      companySettings: {
        description: "Configuration entreprise pour les valeurs de reporting, la langue, l'exercice et le consentement.",
        eyebrow: "Paramètres",
        primaryAction: "Préparer le formulaire entreprise",
        title: "Paramètres entreprise",
      },
      accountingProfile: {
        description: "Maintenance dédiée du profil comptable pour les valeurs de reporting, le mapping sectoriel et le diagnostic de routage des modèles.",
        eyebrow: "Paramètres",
        primaryAction: "Ouvrir le profil comptable",
        title: "Paramètres du profil comptable",
      },
      bankAccounts: {
        description: "Maintenance réservée aux gestionnaires pour la source de vérité bank_accounts utilisée par le routage des modèles de reporting.",
        eyebrow: "Paramètres",
        primaryAction: "Ouvrir les paramètres des comptes bancaires",
        title: "Paramètres des comptes bancaires",
      },
      ...rulesManagementScaffoldCopyFr,
      dashboard: {
        description: "Synthèse opérationnelle, rappels de risque, approbations et points d'entrée de rapports.",
        eyebrow: "Espace de travail",
        primaryAction: "Préparer les widgets",
        title: "Tableau de bord",
      },
      demoInvite: {
        description: "Entrée opérateur démo pour envoyer une invitation Magic Link à un gestionnaire.",
        eyebrow: "Entrée démo",
        primaryAction: "Préparer l'invitation",
        title: "Invitation Magic Link",
      },
      invoiceDetail: {
        description: "Détail de facture pour aperçu fichier, champs analysés, validations et candidats de rapprochement.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer le détail de facture",
        title: "Détail de facture",
      },
      invoices: {
        description: "Revue OCR des factures et justificatifs, validations, doublons et candidats de rapprochement.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer la table des factures",
        title: "Factures",
      },
      login: {
        description: "Entrée de connexion par code e-mail pour les membres synchronisés.",
        eyebrow: "Entrée publique",
        primaryAction: "Préparer le formulaire de connexion",
        title: "Connexion",
      },
      mainChat: {
        description: "Canvas de conversation IA principal pour les demandes multi-modules et les liens de résultats.",
        eyebrow: "Espace de travail",
        primaryAction: "Préparer l'espace de chat",
        title: "Chat principal",
      },
      pending: {
        description: "File courante des actions OCR, classification, rapprochement, approbation et complément valides.",
        eyebrow: "Espace de travail",
        primaryAction: "Préparer la file",
        title: "En attente",
      },
      reportDetail: {
        description: "Détail de rapport versionné avec sortie, alertes, avis et liens d'exploration.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer le détail de rapport",
        title: "Détail de rapport",
      },
      reports: {
        description: "Centre de rapports pour versions générées, alertes, avis et exports.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer la liste de rapports",
        title: "Rapports",
      },
      teamsApprovals: {
        description: "Liste d'approbations Teams qui reprend l'entrée Web des approbations et garde le read model canonique visible dans l'onglet.",
        eyebrow: "Onglet personnel Teams",
        primaryAction: "Préparer la liste des approbations",
        title: "Approbations",
      },
      teamsTaskDetail: {
        description: "Détail de tâche Teams avec résumé objet, éléments manquants, chronologie et actions légères.",
        eyebrow: "Onglet personnel Teams",
        primaryAction: "Préparer le détail de tâche",
        title: "Détail de tâche",
      },
      teamsTasks: {
        description: "Liste persistante Teams pour compléments employés, statuts et approbations légères.",
        eyebrow: "Onglet personnel Teams",
        primaryAction: "Préparer la liste de tâches",
        title: "Mes tâches",
      },
      transactionDetail: {
        description: "Détail de transaction pour source de classification, justification, candidats et preuves liées.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer le détail de transaction",
        title: "Détail de transaction",
      },
      transactions: {
        description: "Transactions bancaires importées, statut de classification, rapprochement et correction.",
        eyebrow: "Artefacts",
        primaryAction: "Préparer la table des transactions",
        title: "Transactions",
      },
    },
    surfaces: {
      artifact: "Artefacts",
      public: "Flux public",
      settings: "Paramètres",
      teams: "Onglet Teams",
      workspace: "Web / Desktop",
    },
  } as const;
