/** Generic goal input. Tool-specific parameters belong to planning/clarification. */
export function buildCreateRun(draft) {
  const goal = String(draft.goal ?? "").trim();
  const title = String(draft.title ?? "").trim();
  if (!goal) throw new Error("请先描述你想完成的任务。");
  if ([...goal].length > 4000)
    throw new Error("任务描述不能超过 4000 个字符。");
  if ([...title].length > 120) throw new Error("任务名称不能超过 120 个字符。");
  return {
    title: title || [...goal].slice(0, 48).join(""),
    goal,
    approval_policy: "require_write_confirmation",
  };
}
