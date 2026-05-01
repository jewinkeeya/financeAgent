export const SETTINGS_ICON_FRAME_CLASS_NAME =
  "grid h-14 w-14 shrink-0 place-items-center rounded-[8px] border border-[color:var(--line)] bg-white shadow-[var(--shadow-card)]";

export const SETTINGS_PAGE_SHELL_CLASS_NAME = "mx-auto flex w-full max-w-[1120px] flex-col gap-4 pb-4 pt-4";

// AI 编辑注释：Settings 顶级页同样属于 workspace 页面标题体系，
// 因此固定使用 26px，避免设置页继续保留 24/26px 响应式标题而和 Transactions 等入口不一致。
export const SETTINGS_PAGE_TITLE_CLASS_NAME =
  "text-[26px] font-extrabold tracking-normal text-[color:var(--ink)]";

export const SETTINGS_PAGE_DESCRIPTION_CLASS_NAME = "text-sm font-medium leading-6 text-[color:var(--muted)]";

export const SETTINGS_SECTION_META_CLASS_NAME =
  "text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]";

export const SETTINGS_SECTION_TITLE_CLASS_NAME = "text-base font-extrabold text-[color:var(--ink)]";

export const SETTINGS_PANEL_CLASS_NAME =
  "rounded-[8px] border border-[color:var(--line)] bg-white/95 p-5 shadow-[var(--shadow-card)]";

export const SETTINGS_PANEL_MUTED_CLASS_NAME =
  "rounded-[8px] border border-[color:var(--line)] bg-[color:var(--page)]/80 p-5 shadow-[var(--shadow-card)]";

export const SETTINGS_CARD_SUBTLE_CLASS_NAME = "rounded-[8px] bg-[color:var(--surface)]/70 p-4";

export const SETTINGS_STATUS_PANEL_CLASS_NAME = "rounded-[8px] border p-4";

export const SETTINGS_STATUS_DANGER_PANEL_CLASS_NAME =
  "rounded-[8px] border border-rose-200 bg-rose-50/70 p-4";

export const SETTINGS_STATUS_NEUTRAL_PANEL_CLASS_NAME =
  "rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/65 p-4";

export const SETTINGS_OPTION_ACTIVE_CLASS_NAME =
  "border-[color:var(--accent)] bg-[color:var(--surface)] text-[color:var(--accent)]";

export const SETTINGS_OPTION_INACTIVE_CLASS_NAME =
  "border-[color:var(--line)] bg-white text-[color:var(--ink)] hover:border-[color:var(--accent)] hover:bg-[color:var(--surface)]";

export const SETTINGS_ICON_ACCENT_CLASS_NAME = "text-[color:var(--accent)]";
