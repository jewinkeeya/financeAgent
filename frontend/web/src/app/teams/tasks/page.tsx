import { TaskInboxPage } from "@/components/workspace/task-inbox-page";

export default function TeamsTasksPage() {
  // AI 编辑注释：Teams `/tasks` 与 Web Pending 共用同一个底层 inbox 页面，
  // 但必须显式传入 `surface="teams"`，这样后端会按 Teams 登录渠道返回同口径任务，
  // 同时列表里的详情跳转也会生成 `/teams/tasks/:id` 而不是 desktop `/app/tasks/:id`。
  return <TaskInboxPage containerClassName="space-y-4 px-5 py-4" surface="teams" />;
}
