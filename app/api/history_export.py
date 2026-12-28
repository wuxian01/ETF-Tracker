"""将同一历史查询结果序列化为 CSV 或 XLSX，只在文件完整后发送响应。"""
import csv
import io
import logging

from fastapi import HTTPException, Response
from openpyxl import Workbook
from openpyxl.cell import Cell

from ..quality import encode

META = ("snapshotId", "generatedAt", "sampleScope", "view", "scope", "method", "start", "end",
        "order", "grain", "unit", "shareUnit", "navUnit", "indexUnit", "zeroCount",
        "missingCount", "dayStatus", "rankingCoverage", "gaps")
NUMERIC_TEXT = {"netFlow", "turnover", "shares", "nav", "previousShares", "ratio", "indexPoints"}
LOG = logging.getLogger(__name__)


def cell_value(value):
    """将复合证据转换成可反解的 JSON，保持字符串、数值、布尔和缺失各自的语义。"""
    if isinstance(value, (dict, list)):
        return encode(value)
    return value


def csv_field(column, value):
    """编码一格 CSV，自由文本带公式触发字符时加可逆引号，精确负额正常输出。

    例如文本 =SUM(...) 编码为 '=SUM(...)，业务净额 -30 元仍为 -30。
    原本以引号开头的自由文本同样追加一个引号，回读可无歧义恢复。
    """
    value = cell_value(value)
    if (isinstance(value, str) and column not in NUMERIC_TEXT
            and (value.lstrip().startswith(("=", "+", "-", "@", "'")) or value.startswith(("\t", "\r", "\n")))):
        return "'" + value
    return value


def csv_bytes(columns, rows):
    """输出保留中文和精确金额的 UTF-8 BOM CSV，复用 Python 标准库做引号及换行转义。"""
    target = io.StringIO(newline="")
    writer = csv.writer(target)
    writer.writerow(columns)
    for values in rows:
        writer.writerow(csv_field(k, v) for k, v in zip(columns, values, strict=True))
    return target.getvalue().encode("utf-8-sig")


def xlsx_bytes(columns, rows, metadata):
    """完整生成内存工作簿。金额和代码强制文本，计数保持整数，缺失保留空单元格。

    自由文本即使以等号开头也按字符串写入，工作簿不创建公式单元格。
    有界行数限制内存，若生成失败只丢弃内存内容。
    """
    workbook = Workbook()
    table = workbook.active
    table.title = "历史数据"
    table.freeze_panes = "A2"
    table.append(columns)
    for values in rows:
        cells = []
        for value in values:
            # Excel 数值会缩短长比例的小数位；以文本保存 API 比例的原串。
            cell = Cell(table, value=str(value) if isinstance(value, float) else cell_value(value))
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cells.append(cell)
        table.append(cells)
    notes = workbook.create_sheet("说明")
    notes.append(["字段", "值"])
    for key, value in metadata.items():
        notes.append([key, cell_value(value)])
        if isinstance(cell_value(value), str):
            notes.cell(notes.max_row, 2).data_type = "s"
    notes.append(["精度", "代码与精确元值以文本保存，缺失为空单元格。"])
    with io.BytesIO() as target:
        workbook.save(target)
        return target.getvalue()


def download(result, format_name):
    """使用规范列和元数据生成单视图附件，空结果与生成失败使用稳定错误码。"""
    if not result["rows"]:
        raise HTTPException(409, detail={"code": "no_export_data"})
    metadata = {key: result.get(key, result["filters"].get(key)) for key in META}
    columns = result["columns"]
    rows = (tuple(row[k] for k in columns) for row in result["rows"])
    try:
        if format_name == "csv":
            # CSV 只有一张表，每行附范围和批次。Excel 在说明页保存同一份元数据。
            body = csv_bytes((*columns, *META), (row + tuple(metadata.values()) for row in rows))
            media_type = "text/csv; charset=utf-8"
        else:
            body = xlsx_bytes(columns, rows, metadata)
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except Exception as exc:
        LOG.exception("历史分析文件生成失败，格式 %s", format_name)
        raise HTTPException(500, detail={"code": "export_failed"}) from exc
    # 名称仅用已验证的日期、视图和常量扩展名。
    f = result["filters"]
    name = f"etf-{result['view']}-{f['start']}-{f['end']}.{format_name}"
    return Response(body, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})
