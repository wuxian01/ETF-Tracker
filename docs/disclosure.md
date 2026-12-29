# 机构披露归档操作说明

独立工具只读本地文件，不从链接抓取材料。原件、清单与复核单保存在私有目录。所有命令输入 UTF-8 JSON，精确数值使用十进制字符串。

## 输入与核对

- 清单含 version（1）、batch 与 reports 数组。每份报告有 code（六位文本）、kind（annual 或 interim）、start、end、announced（日期）、可选 published（带时区）、title、platform、notice、directory（目录链接）、url（原文链接）、source（official 或 mirror）、acquired（取得时刻，含时区）、file（相对文件名）、sha256。转载件附 mirror_check，写明与目录对照的基金、期间、标题、送出日和版本依据。逐项比对无误后才填写 version_confirmed 为 true，未知版本保留待核。
- 复核单含 report_id、previous（首次为 null）、reviewer、reason、action 和 rows。通过时两行分别对应 huijin_inv 和 huijin_am。每行有 institution、section、first、last（从 1 起的物理页）、state。列名 listed 提供 name、quantity、unit、可选 rank、percent（42.62 表示 42.62%）与 basis。比例缺失写 note。未列名 absent 或无同口径表 no_table 只写定位与 note，数值全部留空。
- 核对报告含 expected、passed、items 和 orphans。逐项给出代码、期末、报告编号、机构、状态、证据摘要和差异原因。未披露且已复核可以计入通过数，不能计为零份。缺件和待核仍占分母。

[合成样本](../tests/disclosure_samples.py)的八项预期如下，均为模拟值。

| 代码 | 类型 | 文件页 | 汇金投资 | 汇金资管 |
| --- | --- | ---: | --- | --- |
| 510300 | 年报 | 2 | 1.2500 万份，即 12500 份 | 38.5 份 |
| 510300 | 中报 | 3 | 无同口径表 | 无同口径表 |
| 159919 | 年报 | 4 | 原文明列 0 份 | 未列名 |
| 159919 | 中报 | 5 | 未列名 | 900 份 |

## 结构迁移

使用独立测试库并先备份。执行 `.venv/bin/python -m alembic upgrade 0004_disclosure`，业务表从 18 张增至 22 张。新增两家机构，报告和持仓仍为空。工具依赖已初始化的 ETF 代码，不会自动添加证券或迁移静态持仓标签。仅在已备份的隔离副本演练 `.venv/bin/python -m alembic downgrade 0003_history_coverage`，该步骤删除四张新表。

## 试算

在仓库根目录运行 `.venv/bin/python -m app.disclosure stage batch.json --root /path/to/pdf --dry-run`。先核对 results 中每项的序号、代码、报告期、公告日和摘要。命令不写库，不创建归档目录。取得时间不得早于公告，公告日期按上海时区核对。

## 保存原件

去掉试算参数后执行 `.venv/bin/python -m app.disclosure stage batch.json --root /path/to/pdf`。记录 results 的 report_id 和 digest。返回 0 表示成功，1 表示有未完成项，2 表示整批输入错误、数据库异常或作业锁被占用。修正后可重跑同一清单。orphans 只列未引用的摘要，须核对清单后再处理。

## 人工复核

从归档副本核对封面、期间、表头、分母、续页和机构全称。页码以文件顺序为准。只有原文明列才能录入零份，全文未核实请保持待核。不要用自动候选或目录代签。

以下为模拟格式。把编号换成 stage 返回的 report_id，填写真实复核人与依据后执行 `.venv/bin/python -m app.disclosure review review.json`。

```json
{
  "report_id": 1, "previous": null, "reviewer": "模拟复核", "reason": "核对全部续页", "action": "approve",
  "rows": [
    {"institution":"huijin_inv","state":"listed","section":"前十持有人","first":1,"last":2,"name":"中央汇金投资有限责任公司","quantity":"1.2500","unit":"万份","percent":"42.62","basis":"原文列示分母"},
    {"institution":"huijin_am","state":"absent","section":"前十持有人","first":1,"last":2,"note":"已核完整表格，未列名"}
  ]
}
```

纠正录入时提交完整复核单，将 previous 指向最近一次 review_id。退回、撤销、排除误件分别使用 return、revoke、exclude，填写 reason 且 rows 为空数组。旧单重放显示 replay，不会重新生效。正式更正须另建报告，填入新公告编号、公告日、corrects（原报告编号）与 correction_reason。无法判断版本关系时整组暂停。所有既往决定均保留。

## 离线核对

执行 `.venv/bin/python -m app.disclosure audit --manifest batch.json`，或使用 `audit --report-id 1` 核对单一版本。无需原始下载目录，须保留归档目录。核对按报告版本计数，不跨版本汇总持仓。冲突、缺件、待核或撤回项返回错误原因并隐藏数量。查看原表前请按 digest 找到原件并核对 first 至 last 页。原文链接、机构原名、原表单位、分母、核查说明和历次决定在私有数据库中按 report_id、review_id 关联。

## 隔离演练和回退

本地 Docker 已有 Compose 指定的数据库镜像后，执行 `.venv/bin/python -m tests.disclosure_restore`。该命令仅在一次性容器中创建 source_test 与 restore_test，使用合成文件、随机 schema、pg_dump 自定义格式备份和 pg_restore，逐行核对四表、版本、历史决定与原件摘要。退出时销毁演练容器。此演练不能代替真实档案备份。

停用时停止调用独立归档命令，保留已存报告和原件，日更和 Web 均无须调用该模块。使用专用 TEST_DATABASE_URL 执行 `.venv/bin/python -m pytest tests/test_postgres.py tests/test_query_statistics.py tests/test_history_analysis.py -q` 复查旧接口。需要撤回结构时，先停写，另存数据库与私有文件并验证恢复，再在副本回退。
