"""人工构造四份空白 PDF，不使用线上报告或真实复核人身份。"""
from hashlib import sha256

from pypdf import PdfWriter

from app.config import HOLDERS

# 预期按报告、汇金投资、汇金资管排列。页码指文件物理页，数量统一为份。
EXPECTED = [
    (2, "listed", "12500"), (2, "listed", "38.5"),
    (3, "no_table", None), (3, "no_table", None),
    (4, "listed", "0"), (4, "absent", None),
    (5, "absent", None), (5, "listed", "900"),
]


def samples(root):
    """在临时目录生成两只 ETF 两期文件，返回清单和未绑定版本的模拟决定。

    每个文件的页数递增，摘要随内容变化。复核者使用最后一页，便于测试越界；
    年报的万份和中报的空值均为刻意构造，不能作为实际持仓。
    """
    reports, forms = [], []
    for i, code in enumerate(("510300", "510300", "159919", "159919")):
        # 空白 PDF 只用于验文件结构和页数，具体数据由测试复核单提供。
        pdf = PdfWriter()
        for _ in range(i + 2):
            pdf.add_blank_page(width=300, height=400)
        path = root / f"sample{i}.pdf"
        pdf.write(path)
        interim = i % 2 == 1
        reports.append(dict(code=code, kind="interim" if interim else "annual",
                            start="2026-01-01" if interim else "2025-01-01",
                            end="2026-06-30" if interim else "2025-12-31",
                            announced="2026-08-30" if interim else "2026-03-30",
                            title=f"模拟报告{i}", platform="模拟目录", notice=f"N{i}",
                            url=f"https://example.org/{i}.pdf", directory="https://example.org/list",
                            source="official", acquired="2026-09-01T10:00:00+08:00",
                            file=path.name, sha256=sha256(path.read_bytes()).hexdigest()))

        # 独立输入与预期值分开维护，避免用被测转换公式构造答案。
        rows = []
        for j, (key, name) in enumerate(HOLDERS.items()):
            value = ["1.2500", "38.5", None, None, "0", None, None, "900"][2*i+j]
            row = dict(institution=key, section="持有人", first=i+2, last=i+2)
            if value is None:
                row.update(state="no_table" if i == 1 else "absent", note="模拟已核完整章节")
            else:
                row.update(state="listed", name=name, rank=j+1, quantity=value,
                           unit="万份" if i+j == 0 else "份", percent="0" if value == "0" else "42.62",
                           basis="模拟原表分母")
            rows.append(row)
        forms.append(dict(previous=None, reviewer="测试夹具", action="approve",
                          reason="合成样本", rows=rows))
    return dict(version=1, batch="synthetic", reports=reports), forms
