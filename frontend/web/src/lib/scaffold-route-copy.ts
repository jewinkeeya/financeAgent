import type { ScaffoldRoute } from "@/lib/scaffold-routes";

type Translate = (key: string) => string;

export type LocalizedScaffoldRouteCopy = {
  description: string;
  eyebrow: string;
  primaryAction: string;
  title: string;
};

export function getLocalizedScaffoldRouteCopy(route: ScaffoldRoute, t: Translate): LocalizedScaffoldRouteCopy {
  // scaffold route metadata 会显示在路由索引页和占位页上，因此不能留在技术配置里当英文文案。
  // 路由表只保存稳定的 path/surface/copyKey，所有用户可见标签都从 routes namespace 解析，
  // 后续新增 scaffold 入口时也必须先补消息目录，避免英文 literal 重新回流到页面。
  const baseKey = `scaffold.${route.copyKey}`;

  return {
    description: t(`${baseKey}.description`),
    eyebrow: t(`${baseKey}.eyebrow`),
    primaryAction: t(`${baseKey}.primaryAction`),
    title: t(`${baseKey}.title`),
  };
}
