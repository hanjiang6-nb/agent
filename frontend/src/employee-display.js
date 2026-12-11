import { inject } from "vue";

export function useDisplayNames() {
  const directory = inject("employeeDirectory");
  const chatName = (id) => directory?.value?.chats?.[id] || "群名称未同步";
  const personName = (chat, id) =>
    directory?.value?.members?.[chat]?.[id] || "成员姓名未同步";
  return { chatName, personName };
}

// 模型的解释性文字使用业务称呼；原始引文与来源详情仍完整保留。
export function readableText(value = "") {
  return String(value)
    .replace(/(?:record_id|message_id|chat_id)\s*[:：]?\s*/gi, "")
    .replace(/ORAL-[a-f0-9]{16,32}/gi, "口头任务")
    .replace(/om_[a-z0-9]+/gi, "原始消息")
    .replace(/oc_[a-z0-9]+/gi, "来源群")
    .replace(/ou_[a-z0-9]+/gi, "群成员")
    .replace(/rec[a-z0-9]{10,}/gi, "对应表格记录");
}
export const contributionRoles = {
  responsibility: "职责安排", announcement: "发布 / 启动", clarification: "任务澄清",
  assignment: "责任分派", deadline: "期限更新", delivery: "交付结果", progress: "进展",
  question: "提问", reply: "回应", chitchat: "闲聊", unresolved: "待明确",
};

const reminderDelivery = {
  ready: "等待投递",
  preparing: "发送前核验中",
  sending: "已进入发送阶段，等待飞书确认",
  verifying: "正在核对飞书回执",
  needs_confirmation: "投递结果待核实",
  succeeded: "飞书已核验送达",
  held_unsubscribed: "当前未订阅，暂停投递",
  cancelled_unsubscribed: "订阅已关闭，本次未发送",
  held_eligibility: "接收资格待核实，暂停投递",
  evidence_changed: "事项依据已变化，原投递计划已取消",
  cancelled: "原投递计划已取消",
  superseded: "原投递计划已取消",
  blocked: "投递受阻",
};

export function reminderDeliveryText(delivery) {
  return reminderDelivery[delivery.display_state || delivery.state] || "投递状态待核实";
}

const reminderEligibility = {
  available: "私聊已激活",
  pending: "私聊待激活",
  revoked: "私聊授权已撤销",
  verification_pending: "等待重新核验项目成员身份",
  unavailable: "接收资格待核实",
};

export function reminderSubscriptionText(subscription) {
  const channel = reminderEligibility[subscription.availability] || "正在核验接收资格";
  const state = subscription.enabled
    ? (subscription.can_enable ? "已订阅" : "已订阅，暂停投递")
    : "未订阅";
  return channel + " · " + state;
}
