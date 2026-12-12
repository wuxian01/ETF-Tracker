## Purpose

约束 AI 助手的代码交付边界：只负责修改文件，版本控制操作交由用户在本地 IDE 中审阅后自行执行。

## Requirements

### Requirement: 助手只改文件，不提交不推送
AI 助手 SHALL 仅修改工作区文件，SHALL NOT 执行 `git add`、`git commit`、`git push` 或任何会改变 Git 历史与远程分支的操作。

每次改动后，变更 SHALL 以未提交的工作区修改形式保留，供用户在 VSCode 中查看 diff、确认内容后自行决定提交时机。

#### Scenario: 完成一项代码改动
- **WHEN** 助手完成任何文件修改（含代码、文档、规范文件）
- **THEN** 助手 SHALL NOT 提交或推送，改动 SHALL 留在工作区
- **AND** 助手 SHALL 在回复中说明改了哪些文件，便于用户在 VSCode 逐项审阅

#### Scenario: 用户明确要求提交
- **WHEN** 用户本次明确指示"提交"或"推送"
- **THEN** 助手 MAY 执行对应的 Git 操作；用户未明确指示时一律不执行
