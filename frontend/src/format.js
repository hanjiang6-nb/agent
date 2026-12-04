export const labels = {
  QUEUED: "排队中",
  PLANNING: "规划中",
  RUNNING: "执行中",
  WAITING_APPROVAL: "等待审批",
  WAITING_INPUT: "等待补充",
  WAITING_REVIEW: "等待核对",
  SUCCEEDED: "已完成",
  PARTIAL: "部分完成",
  FAILED: "执行失败",
  CANCELLED: "已取消",
  PENDING: "待处理",
  READY: "已就绪",
  RETRY_WAIT: "等待重试",
  SKIPPED: "已跳过",
  APPROVED: "已批准",
  REJECTED: "已拒绝",
  EXPIRED: "已过期",
};
export function formatDate(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleString("zh-CN", { hour12: false });
}
export function safeUrl(value) {
  try {
    const u = new URL(value);
    return ["http:", "https:"].includes(u.protocol) ? u.href : null;
  } catch {
    return null;
  }
}
export const runHref = (id) => `#/runs/${encodeURIComponent(id)}`;
export function validateList(data) {
  if (
    !Array.isArray(data?.items) ||
    !Number.isInteger(data.total) ||
    data.total < 0
  )
    throw Error("接口返回的列表格式不符合约定。");
  return data;
}
