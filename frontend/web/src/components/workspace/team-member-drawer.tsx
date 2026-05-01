"use client";

import { Button, Input, cn } from "@keeya/ui";
import { useTranslations } from "@/i18n/i18n-provider";

import { InitialAvatar } from "@/components/workspace/initial-avatar";
import { SettingsDrawer } from "@/components/workspace/settings-drawer";
import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import {
  SETTINGS_OPTION_ACTIVE_CLASS_NAME,
  SETTINGS_OPTION_INACTIVE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { buildSettingsDisplay } from "@/lib/settings-display";
import {
  type TeamMember,
  type TeamMemberCreateRequest,
  type TeamMemberUpdateRequest,
} from "@/lib/settings-api";

type TeamMemberDrawerMode = "create" | "edit";
type TeamMemberDraft = TeamMemberCreateRequest | TeamMemberUpdateRequest;

type TeamMemberDrawerProps = {
  draft: TeamMemberDraft | null;
  member: TeamMember | null;
  mode: TeamMemberDrawerMode;
  open: boolean;
  saving: boolean;
  onChange: (draft: TeamMemberDraft) => void;
  onClose: () => void;
  onSave: () => void;
};

export function TeamMemberDrawer({
  draft,
  member,
  mode,
  open,
  saving,
  onChange,
  onClose,
  onSave,
}: TeamMemberDrawerProps) {
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);
  const isCreateMode = mode === "create";
  const createDraft = isCreateMode && draft && isTeamMemberCreateRequest(draft) ? draft : null;
  const canSave = isCreateMode
    ? Boolean(createDraft?.name.trim() && createDraft?.email.trim() && createDraft?.role)
    : Boolean(draft && member);

  return (
    <SettingsDrawer
      description={isCreateMode ? copy.teamDrawer.createDescription : copy.teamDrawer.description}
      iconName="memberManagement"
      open={open}
      title={isCreateMode ? copy.teamDrawer.createTitle : member ? copy.teamDrawer.editTitle.replace("{name}", member.name) : copy.teamDrawer.title}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-end gap-3">
          <Button onClick={onClose} type="button" variant="outline">
            {copy.teamDrawer.cancel}
          </Button>
          <Button disabled={saving || !canSave} onClick={onSave} type="button">
            {saving ? copy.common.saving : isCreateMode ? copy.teamDrawer.saveCreate : copy.teamDrawer.save}
          </Button>
        </div>
      }
    >
      {draft ? (
        <div className="grid gap-4">
          {isCreateMode && createDraft ? (
            <>
              {/* AI 编辑注释：create 模式只收集系统成员创建所需的最小字段。
                  Teams binding 仍由后续同步/补绑链路产生，前端不展示任何会让
                  用户误以为已经完成 Teams 绑定的开关。 */}
              <div className="grid gap-3">
                <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="team-member-name">
                  {copy.teamDrawer.name}
                </label>
                <Input
                  className="min-h-12 bg-white"
                  id="team-member-name"
                  onChange={(event) => onChange({ ...createDraft, name: event.target.value })}
                  placeholder={copy.teamDrawer.namePlaceholder}
                  value={createDraft.name}
                />
              </div>
              <div className="grid gap-3">
                <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="team-member-email">
                  {copy.teamDrawer.email}
                </label>
                <Input
                  className="min-h-12 bg-white"
                  id="team-member-email"
                  onChange={(event) => onChange({ ...createDraft, email: event.target.value })}
                  placeholder={copy.teamDrawer.emailPlaceholder}
                  value={createDraft.email}
                />
              </div>
            </>
          ) : member ? (
            <div className="flex items-center gap-4 rounded-[8px] border border-[color:var(--line)] bg-white p-4">
              <InitialAvatar name={member.name} size={52} />
              <div className="min-w-0">
                <p className="text-lg font-extrabold text-[color:var(--ink)]">{member.name}</p>
                <p className="text-sm font-semibold text-[color:var(--muted)]">{member.email}</p>
              </div>
            </div>
          ) : null}

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[color:var(--ink)]">{copy.teamDrawer.role}</label>
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              {copy.options.role.map((option) => {
                const active = (draft.role ?? member?.role) === option.value;

                return (
                  <button
                    className={cn(
                      "flex items-center justify-between rounded-[8px] border px-4 py-3 text-left text-sm font-extrabold transition",
                      active ? SETTINGS_OPTION_ACTIVE_CLASS_NAME : SETTINGS_OPTION_INACTIVE_CLASS_NAME,
                    )}
                    key={option.value}
                    onClick={() => {
                      // AI 编辑注释：成员编辑抽屉只提交客户侧四个 canonical role；
                      // create 模式会额外带姓名和邮箱，但同样不允许在前端改写 Teams binding 状态。
                      onChange({
                        ...draft,
                        role: option.value,
                      });
                    }}
                    type="button"
                  >
                    <span>{option.label}</span>
                    {active ? (
                      <SettingsGlyph className="text-[color:var(--accent)]" name="selectedLanguage" size={18} />
                    ) : (
                      <span className="h-[18px] w-[18px]" />
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      ) : null}
    </SettingsDrawer>
  );
}

function isTeamMemberCreateRequest(draft: TeamMemberDraft): draft is TeamMemberCreateRequest {
  return "email" in draft && "name" in draft;
}
