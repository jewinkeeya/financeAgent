import { Badge, Button } from "@keeya/ui";
import { useTranslations } from "@/i18n/i18n-provider";

import { InitialAvatar } from "@/components/workspace/initial-avatar";
import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import {
  SETTINGS_CARD_SUBTLE_CLASS_NAME,
  SETTINGS_ICON_ACCENT_CLASS_NAME,
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_META_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { buildSettingsDisplay } from "@/lib/settings-display";
import { type TeamMember, type TeamSettingsSnapshot } from "@/lib/settings-api";

type MemberManagementSectionProps = {
  onAddMember?: () => void;
  onResync?: () => void;
  onMemberAction?: (member: TeamMember) => void;
  compact?: boolean;
  memberManagement: TeamSettingsSnapshot;
  resyncDisabled?: boolean;
  resyncing?: boolean;
};

export function MemberManagementSection({
  compact = false,
  memberManagement,
  onAddMember,
  onResync,
  onMemberAction,
  resyncDisabled = false,
  resyncing = false,
}: MemberManagementSectionProps) {
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);
  const syncBlocked =
    memberManagement.connection_status === "not_configured" || memberManagement.integration_ready === false;
  const syncBlockedMessage =
    memberManagement.integration_ready === false
      ? memberManagement.integration_block_reason ?? copy.teamIntegration.description
      : copy.teamIntegration.description;

  return (
    <section className={SETTINGS_PANEL_CLASS_NAME}>
      <div className="flex flex-col gap-3 border-b border-[color:var(--line)] pb-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="memberManagement" />
            <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.memberManagement.sectionTitle}</h2>
            <Badge variant="success">{copy.memberManagement.syncLabel}</Badge>
          </div>
          <p className="max-w-2xl text-sm font-medium leading-6 text-[color:var(--muted)]">
            {copy.memberManagement.description}
          </p>
          <p className={SETTINGS_SECTION_META_CLASS_NAME}>
            {copy.memberManagement.sourceLabel}: {memberManagement.source_label}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {onAddMember ? (
            // AI 编辑注释：手动添加入口和 Teams resync 并列，但语义不同。
            // 这里只打开前端创建抽屉，真正的租户归属、角色校验和 Pending
            // 绑定状态都由后端 `/settings/team/members` 收口。
            <Button onClick={onAddMember} type="button">
              {copy.memberManagement.addMember}
            </Button>
          ) : null}
          {onResync ? (
            <Button disabled={resyncDisabled} onClick={onResync} type="button" variant="outline">
              {resyncing ? copy.teamPage.resyncing : copy.teamPage.resyncMembers}
            </Button>
          ) : null}
          {compact ? null : (
            <Badge className="self-start" variant="default">
              {copy.memberManagement.managedInSettings}
            </Badge>
          )}
        </div>
      </div>

      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <SummaryCard label={copy.memberManagement.totalMembers} value={memberManagement.summary.total} />
        <SummaryCard label={copy.memberManagement.boundMembers} value={memberManagement.summary.bound} />
        <SummaryCard label={copy.memberManagement.pendingMembers} value={memberManagement.summary.pending} />
      </div>

      {syncBlocked ? (
        <div className="mt-4 rounded-[8px] border border-dashed border-[color:var(--line)] bg-[color:var(--surface)]/60 px-4 py-3">
          {/* 成员列表即使在未配置 Teams 或 secret storage 未就绪时也应继续可见；
              这里只把“为什么当前不能同步”直接写出来，避免用户把禁用态误判成页面卡死。 */}
          <p className="text-sm font-medium leading-6 text-[color:var(--muted)]">{syncBlockedMessage}</p>
        </div>
      ) : null}

      <div className="divide-y divide-[color:var(--line)]">
        {memberManagement.members.map((member) => (
          <div
            className="grid items-center gap-4 py-4 sm:grid-cols-[minmax(0,1fr)_auto]"
            key={member.id}
          >
            <div className="flex items-start gap-3">
              <InitialAvatar name={member.name} size={40} />
              <div className="min-w-0 space-y-1">
                <p className="text-base font-extrabold text-[color:var(--ink)]">{member.name}</p>
                <p className="text-sm font-medium text-[color:var(--muted)]">{member.email}</p>
                {/* AI 编辑注释：成员列表行展示后端返回的数据库 role 枚举原值；
                    这里不再转成展示标签或大写胶囊文案，避免把运行时角色真相改写成 UI 分类名。 */}
                <p className="text-sm font-medium text-[color:var(--muted)]">
                  {copy.memberManagement.role}: {member.role}
                </p>
              </div>
            </div>

            <div className="flex items-center justify-end">
              {/* AI 编辑注释：编辑入口放在右侧独立操作区，并依赖父级 grid 的 items-center 垂直居中；
                  主列表仍不展示 Binding 状态或派生权限 badge。 */}
              <Button
                className="min-h-8 rounded-full px-3 text-xs"
                disabled={!onMemberAction}
                onClick={() => onMemberAction?.(member)}
                size="sm"
                type="button"
                variant="outline"
              >
                {copy.memberManagement.actionBound}
              </Button>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

function SummaryCard({ label, value }: { label: string; value: number }) {
  return (
    <div className={SETTINGS_CARD_SUBTLE_CLASS_NAME}>
      <p className="text-xs font-bold text-[color:var(--muted)]">{label}</p>
      <p className="mt-1 text-2xl font-extrabold text-[color:var(--ink)]">{value}</p>
    </div>
  );
}
