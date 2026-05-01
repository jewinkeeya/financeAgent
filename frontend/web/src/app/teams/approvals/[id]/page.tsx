// 中文注释：Teams approvals detail 不单独复制一份审批详情实现。
// 这里直接复用 workspace 的 canonical approval detail 页面，只把路由挂到
// `/teams/approvals/:id`，这样 Teams deeplink、列表点击和后续详情字段演进
// 都继续跟随同一套详情组件，而不会分叉出第二份审批详情前端。
export { default } from "@/app/app/approvals/[id]/page";
