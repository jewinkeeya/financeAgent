export const TEAMS_SECRET_MASK_LENGTH = 44;

export function buildMaskedTeamsSecretValue(secretLastFour: string | null) {
  if (!secretLastFour) {
    return null;
  }

  // 中文注释：当前产品约定 Teams client secret 采用固定长度掩码展示，
  // 前端不再向后端索取真实长度。这里统一保留末四位，其余位用掩码补足，
  // 让摘要区和抽屉里的只读展示保持完全一致。
  const visibleLength = secretLastFour.length;
  const maskedLength = Math.max(TEAMS_SECRET_MASK_LENGTH - visibleLength, 0);
  return `${"•".repeat(maskedLength)}${secretLastFour}`;
}
