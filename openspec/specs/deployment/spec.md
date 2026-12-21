# deployment Specification

## Purpose

定义单机开发环境的数据库、迁移、看板与采集容器之间的启动顺序、健康信号和数据持久化要求，确保重新部署后仍可追溯数据并独立验证恢复结果。

## Requirements

### Requirement: 服务启动顺序
Compose SHALL 等待数据库健康后运行一次性结构升级，成功后才启动 Web，采集按需独立执行。

#### Scenario: 启动看板
- **WHEN** 数据库已就绪且迁移退出码为 0
- **THEN** Web 通过 /api/v1/meta 健康检查，开发默认仅回环发布 18020 和 55432

### Requirement: 数据保留和恢复
系统 SHALL 将数据库与原始文件分别存入持久卷，支持恢复至独立数据库验证。

#### Scenario: 重建容器
- **WHEN** 保留原卷重建数据库容器
- **THEN** 跟踪池与交易日历的已有记录数保持一致

#### Scenario: 恢复演练
- **WHEN** 用 pg_dump 导出后向独立空库执行 pg_restore
- **THEN** 迁移版本与抽检表记录数量和源库一致
