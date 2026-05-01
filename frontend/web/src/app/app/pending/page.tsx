import { TaskInboxPage } from "@/components/workspace/task-inbox-page";
import { ApprovalsWorkspaceTabs } from "@/components/workspace/approvals-workspace-tabs";

const DESKTOP_APPROVALS_PENDING_TAB = "pending";

export default function PendingPage() {
  // AI 编辑注释：desktop Pending 继续作为共享 inbox 页面在 desktop 宿主下的包装层，
  // 这里只负责声明 `surface="desktop"`。Pending 已经处在工作区壳层内部，
  // 右上角不再重复渲染 “workspace home” 返回按钮，避免页面头部出现没有业务价值的
  // 二次导航动作，也与独立版 PRD 的全局壳层原型保持一致。
  //
  // AI 编辑注释：左侧一级导航现在只保留 Approvals 入口；`/app/pending` 仍是
  // 历史深链、Dashboard 待办下钻和通知回跳的正式路由。这里把同一个 Approvals
  // 工作区二级筛选放在标题下方，只改变页面组织，不改变 inbox 请求口径。
  return (
    <TaskInboxPage
      headerAfter={<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_PENDING_TAB} />}
      surface="desktop"
    />
  );
}
