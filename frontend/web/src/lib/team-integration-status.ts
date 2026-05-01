type Translate = (key: string) => string;

export type TeamIntegrationStatusBadgeConfig = {
  label: string;
  variant: "default" | "success" | "warning";
};

const CONNECTION_VARIANTS: Record<string, TeamIntegrationStatusBadgeConfig["variant"]> = {
  configured: "default",
  connected: "success",
  error: "warning",
  failed: "warning",
  not_configured: "default",
  success: "success",
};

export function getTeamIntegrationStatusBadgeConfig(
  t: Translate,
  status: string,
): TeamIntegrationStatusBadgeConfig {
  const messageKey = CONNECTION_VARIANTS[status] ? status : "configured";

  // 中文注释：company settings 只需要一组稳定的 Teams 集成状态 badge 文案，
  // 不应该继续依赖已删除的“绑定诊断专页”消息命名空间。
  // 这里把状态标签收敛到 teamIntegration 文案下，避免后续删专页时留下隐式耦合。
  return {
    label: t(`teamIntegration.connectionStatusValues.${messageKey}`),
    variant: CONNECTION_VARIANTS[status] ?? "default",
  };
}
