# 运行测试

CI 调用的测试模块及 PostgreSQL 初始化步骤见仓库的 CI 配置。

飞书集成测试需要独立测试库、已授权群和自行留存的验证材料。在这些条件满足后设置 `RUN_PRIVATE_FEISHU_REPLAYS=1`。通过 `FEISHU_REPLAY_TASK_CODE` 选择该快照的目标任务。事件投影测试使用 `FEISHU_ASSIGNMENT_RUN_ID`、`FEISHU_ASSIGNMENT_MESSAGE_ID` 和 `FEISHU_ASSIGNMENT_ASSIGNEE` 指定同一次真实指派。

催办集成测试通过 `FEISHU_NUDGE_CASE_FILE` 读取仓库外的 UTF-8 JSON 文件。键 `missing_owner_task`、`closed_task`、`role_task` 分别填写缺少负责人、已关闭及有开发和测试分工的真实任务名称。`tester_display_name` 填写测试接收方，`request_text` 填写授权测试请求。该测试在回滚事务内验证待发送意图。

测试资料由使用者在自己的授权环境生成。具体消息、名称、记录标识和私有验收快照不随仓库分发。
