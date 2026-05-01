"use client";

import { useEffect, useState } from "react";
import { Button, Input } from "@keeya/ui";

import { SettingsDrawer } from "@/components/workspace/settings-drawer";
import { SettingsSecretInput } from "@/components/workspace/settings-secret-input";
import { useTranslations } from "@/i18n/i18n-provider";
import { buildMaskedTeamsSecretValue } from "@/lib/settings-secret-display";
import { buildSettingsDisplay } from "@/lib/settings-display";
import { type TeamIntegrationUpdateRequest } from "@/lib/settings-api";

type TeamsIntegrationDrawerProps = {
  draft: TeamIntegrationUpdateRequest | null;
  hasStoredSecret: boolean;
  open: boolean;
  saving: boolean;
  secretLastFour: string | null;
  onChange: (draft: TeamIntegrationUpdateRequest) => void;
  onClose: () => void;
  onSave: () => void;
};

export function TeamsIntegrationDrawer({
  draft,
  hasStoredSecret,
  open,
  saving,
  secretLastFour,
  onChange,
  onClose,
  onSave,
}: TeamsIntegrationDrawerProps) {
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);
  const [replacingSecret, setReplacingSecret] = useState(!hasStoredSecret);
  const maskedSecretValue = buildMaskedTeamsSecretValue(secretLastFour) ?? copy.teamIntegration.storedSecurely;
  const canSave = Boolean(
    draft?.teams_tenant_id.trim() &&
      draft?.client_id.trim() &&
      ((hasStoredSecret && !replacingSecret) || draft?.client_secret.trim()),
  );

  useEffect(() => {
    if (!open) {
      return;
    }

    setReplacingSecret(!hasStoredSecret);
  }, [hasStoredSecret, open]);

  function startReplacingSecret() {
    setReplacingSecret(true);
  }

  function keepCurrentSecret() {
    if (!draft) {
      return;
    }

    // 中文注释：用户从“替换 secret”退回“沿用当前 secret”时，
    // 必须同步清空这次会话里输入过的新 secret，避免隐藏字段仍带着敏感值参与保存。
    onChange({ ...draft, client_secret: "" });
    setReplacingSecret(false);
  }

  return (
    <SettingsDrawer
      description={copy.teamIntegration.editDescription}
      iconName="memberManagement"
      open={open}
      subtitle={copy.teamIntegration.title}
      title={copy.teamIntegration.editTitle}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-end gap-3">
          <Button onClick={onClose} type="button" variant="outline">
            {copy.common.cancel}
          </Button>
          <Button disabled={saving || !canSave} onClick={onSave} type="button">
            {saving ? copy.teamIntegration.saving : copy.teamIntegration.save}
          </Button>
        </div>
      }
    >
      {draft ? (
        <div className="grid gap-4">
          <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/60 px-4 py-3">
            {/* 中文注释：这里明确区分“摘要区展示的已存 secret 掩码”与“抽屉里新输入的替换值”。
                交互只允许替换，不允许查看旧 secret 明文，避免把服务端不返回的敏感信息伪装成可回显能力。 */}
            <p className="text-sm font-medium leading-6 text-[color:var(--muted)]">
              {copy.teamIntegration.secretHint}
            </p>
          </div>

          <div className="grid gap-3">
            <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="teams-drawer-tenant-id">
              {copy.teamIntegration.tenantId}
            </label>
            <Input
              className="min-h-12 bg-white"
              id="teams-drawer-tenant-id"
              onChange={(event) => onChange({ ...draft, teams_tenant_id: event.target.value })}
              placeholder={copy.teamIntegration.tenantId}
              value={draft.teams_tenant_id}
            />
          </div>

          <div className="grid gap-3">
            <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="teams-drawer-client-id">
              {copy.teamIntegration.clientId}
            </label>
            <Input
              className="min-h-12 bg-white"
              id="teams-drawer-client-id"
              onChange={(event) => onChange({ ...draft, client_id: event.target.value })}
              placeholder={copy.teamIntegration.clientId}
              value={draft.client_id}
            />
          </div>

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="teams-drawer-client-secret">
                {copy.teamIntegration.clientSecret}
              </label>
              {hasStoredSecret ? (
                <Button
                  className="h-auto min-h-0 rounded-none px-0 py-0 text-sm font-bold text-[color:var(--accent)] underline-offset-4 hover:bg-transparent hover:text-[color:var(--accent)] hover:underline"
                  onClick={replacingSecret ? keepCurrentSecret : startReplacingSecret}
                  size="sm"
                  type="button"
                  variant="ghost"
                >
                  {replacingSecret ? copy.teamIntegration.keepCurrentSecret : copy.teamIntegration.secretReplaceLabel}
                </Button>
              ) : null}
            </div>
            {hasStoredSecret && !replacingSecret ? (
              <Input
                className="min-h-12 bg-white"
                id="teams-drawer-client-secret"
                readOnly
                value={maskedSecretValue}
              />
            ) : (
              <SettingsSecretInput
                className="min-h-12 bg-white"
                id="teams-drawer-client-secret"
                onChange={(event) => onChange({ ...draft, client_secret: event.target.value })}
                placeholder={copy.teamIntegration.clientSecret}
                value={draft.client_secret}
              />
            )}
          </div>
        </div>
      ) : null}
    </SettingsDrawer>
  );
}
