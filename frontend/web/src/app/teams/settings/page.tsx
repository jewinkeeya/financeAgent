import CompanySettingsPage from "@/app/app/settings/company/page";

export default function TeamsSettingsPage() {
  // 中文注释：Teams 的 Settings tab 当前承接“个人账户 + 公司信息 + 管理入口”主视图。
  // 这里直接复用 company settings 页面，让成员和管理员在 Teams 里看到同一份
  // 正式设置真相源；管理型区块是否可见仍由页面内部权限判断决定。
  return <CompanySettingsPage />;
}
