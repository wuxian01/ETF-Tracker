## Purpose

助手在当前分支交付可追溯的本地提交，保留用户已有改动。

## Requirements

### Requirement: 本地提交

助手 SHALL 在完成任务、审阅差异并通过检查后直接提交本次变更。助手 SHALL 沿用当前 Git 身份（wuxian01）作为主作者和提交者，保留现有 Git 配置。

#### Scenario: Codex 参与提交
- **WHEN** 本次变更由 Codex 参与完成
- **THEN** 助手 SHALL 在提交信息末尾以空行分隔正文和署名区，确保 `Co-authored-by: Codex <codex@openai.com>` 恰好出现一次
- **AND** 助手 SHALL 保留其他共同作者，并在提交后核对主作者和共同作者署名

#### Scenario: 完成开发或文档更新
- **WHEN** 变更通过测试和差异检查
- **THEN** 助手 SHALL 只提交任务相关改动，报告分支、提交哈希与检查结果

#### Scenario: 用户已有改动
- **WHEN** 工作树或暂存区已有用户修改
- **THEN** 助手 SHALL 保留这些修改，无法安全分离时说明冲突并暂停提交

#### Scenario: 仅分析或暂不提交
- **WHEN** 用户明确限制操作范围
- **THEN** 助手 SHALL 遵守限制

### Requirement: 远程操作与发布

助手 SHALL 仅在用户明确授权的范围内推送、合并、改写历史或部署。

#### Scenario: 用户要求提交
- **WHEN** 用户仅要求提交
- **THEN** 助手 SHALL 完成本地提交，保持远程分支及运行中的服务不变
