"use client";

import { useMemo } from "react";

import { useAuth } from "@/auth/auth-provider";
import { MainChatCopilot } from "@/components/copilot/main-chat-copilot";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";

export default function MainChatPage() {
  const { authContext } = useAuth();
  const locale = useLocale();
  // AI 编辑注释：Main Chat 欢迎语复用路由 scaffold 的用户可见文案，
  // canonical 消息目录位于 `routes.scaffold.mainChat`；如果这里少了
  // `routes.` 前缀，react-i18next 会把完整 key 原样渲染到首屏对话流。
  const tScaffold = useTranslations("routes.scaffold.mainChat");
  const tQuickActions = useTranslations("mainChat.quickActions");

  const viewModel = useMemo(
    () => ({
      agentContext: {
        boundaries: [
          "The browser must not perform core finance calculations.",
          "Chat answers are not the business truth source.",
          "Official task and artifact state must come from backend records.",
        ],
        currentArtifacts: {
          pendingInvoiceIds: [],
          reviewTransactionIds: [],
        },
        workspace: {
          openWorkItems: null,
          pendingApprovals: null,
          reportWarnings: null,
        },
      },
      currentUser: {
        displayName:
          authContext?.user.name
          ?? authContext?.user.email
          ?? authContext?.company.name
          ?? authContext?.actor.id
          ?? "Keeya",
      },
      locale,
      // AI 编辑注释：输入框下方的 quick action chips 是 Main Chat 的稳定产品入口，
      // 不是运行时临时 suggestion。公开版裁剪了 forecast，所以这里只保留仍可运行的
      // Reports / Analysis 入口，并且继续只发起聊天消息，不在前端直接计算或写入财务结果。
      suggestions: [
        {
          href: "/app/artifacts/reports",
          label: tQuickActions("reports.label"),
          message: tQuickActions("reports.message"),
        },
        {
          href: "/app/artifacts/reports",
          label: tQuickActions("analysis.label"),
          message: tQuickActions("analysis.message"),
        },
      ],
      welcomeMessage: tScaffold("description"),
    }),
    [authContext, locale, tQuickActions, tScaffold],
  );

  return <MainChatCopilot viewModel={viewModel} />;
}
