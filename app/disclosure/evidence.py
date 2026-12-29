"""清单只提供定位信息。实际文件内容和公告归属需要分别核实。"""
import os
import re
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from pypdf import PdfReader

from app import config, store


class Invalid(ValueError):
    """仅携带可对外显示的字段或错误类别，避免透出私有文件路径。"""


def required(data, key):
    """检查必填文本，拒绝空白或内嵌空字符，保留原始排版以备人工回查。"""
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise Invalid(key)
    return value


def check_manifest(data):
    """先核整批格式，保留所有报告项，单份错误由后续处理避免缩小审计分母。"""
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise Invalid("version")
    required(data, "batch")
    if not isinstance(data.get("reports"), list) or not data["reports"]:
        raise Invalid("reports")
    return data


def moment(data, key):
    """将含偏移量的时间换算到上海时区，禁止把无时区时刻按服务器时间猜测。"""
    try:
        value = datetime.fromisoformat(required(data, key))
        if value.tzinfo is not None:
            return value.astimezone(store.SHANGHAI)
    except (ValueError, OverflowError):
        pass
    raise Invalid(key)


def metadata(item):
    """规范化单份年报或中报的业务字段，不接触文件和数据库。

    清单提供报告期、公告日、取得时间及来源。可缺少精确发布时间，
    例如仅有 3 月 30 日时保留 published 为空，不能用取得时间替代。
    返回可绑定到报告表的参数，无法核实的字段抛出 Invalid。
    """
    if not isinstance(item, dict):
        raise Invalid("report")
    data = {key: required(item, key) for key in (
        "code", "kind", "platform", "notice", "title", "url", "directory", "source")}
    if not re.fullmatch("[0-9]{6}", data["code"]):
        raise Invalid("code")
    data["digest"] = required(item, "sha256")
    if not re.fullmatch("[0-9a-f]{64}", data["digest"]):
        raise Invalid("sha256")

    # 起始日可为新成立基金的实际起始日，期间不能跨年或超过该类报告期末。
    for key, field in (("start", "period_start"), ("end", "period_end"), ("announced", "announced")):
        try:
            raw = required(item, key)
            data[field] = date.fromisoformat(raw)
            if raw != data[field].isoformat():
                raise Invalid(key)
        except ValueError:
            raise Invalid(key) from None
    start, end = data["period_start"], data["period_end"]
    if (start.year != end.year or start > end or
            {"annual": (12, 31), "interim": (6, 30)}.get(data["kind"]) != (end.month, end.day)):
        raise Invalid("period")
    data["acquired"] = moment(item, "acquired")
    data["published"] = published = moment(item, "published") if item.get("published") is not None else None
    if not end <= data["announced"] <= data["acquired"].date():
        raise Invalid("announced")
    if published and (published.date() != data["announced"] or published > data["acquired"]):
        raise Invalid("published")

    # URL 只供定位，不访问外部网络。转载件必须另留版本比对依据。
    for key in ("url", "directory"):
        try:
            parsed = urlsplit(data[key])
        except ValueError:
            raise Invalid(key) from None
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username is not None:
            raise Invalid(key)
    if data["source"] not in ("official", "mirror"):
        raise Invalid("source")
    data["mirror_check"] = required(item, "mirror_check") if data["source"] == "mirror" else None
    # 转载渠道的自由文本备注不能代替明确的版本确认，未知版本始终待核。
    if data["source"] == "mirror" and item.get("version_confirmed") is not True:
        raise Invalid("version_confirmed")
    data["corrects"] = previous = item.get("corrects")
    if previous is not None and (type(previous) is not int or previous <= 0):
        raise Invalid("corrects")
    if previous is None and item.get("correction_reason") is not None:
        raise Invalid("corrects")
    data["correction_reason"] = required(item, "correction_reason") if previous else None
    return data


def inspect_source(item, root):
    """在清单指定目录内只读核对文件，返回元数据和同一份字节，防止二次打开时被换件。"""
    data = metadata(item)
    # resolve 展开符号链接，禁止以绝对路径或父目录绕过指定的原文边界。
    relative = Path(required(item, "file"))
    source = (root / relative).resolve()
    if relative.is_absolute() or not source.is_relative_to(root.resolve()) or not source.is_file():
        raise Invalid("file")
    content = source.read_bytes()
    if sha256(content).hexdigest() != data["digest"]:
        raise Invalid("sha256")
    data["pages"] = page_count(content)
    return data, content


def page_count(content):
    """只检查 PDF 结构和物理页数，不抽取正文；不可读、加密或空文件需换件。"""
    try:
        reader = PdfReader(BytesIO(content), strict=True)
        if not reader.is_encrypted and len(reader.pages):
            return len(reader.pages)
    except Exception as exc:
        # 第三方解析器对损坏对象可能抛出多种异常，统一隔离到单份报告。
        raise Invalid("pdf") from exc
    raise Invalid("pdf")


def archive_dir():
    """按当前原始文件根定位私有目录，测试替换根目录时不得复用业务路径。"""
    directory = config.RAW_DIR / "disclosures"
    if directory.is_symlink():
        raise Invalid("archive_root")
    return directory


def verify_copy(digest):
    """复算归档摘要，拒绝缺件、链接替身及字节变化，便于审计区分破损原因。"""
    path = archive_dir() / (digest + ".pdf")
    if path.is_symlink() or not path.is_file():
        raise Invalid("missing")
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise Invalid("sha256")


def persist(content, digest):
    """按摘要落盘，重放只验证已有副本。失败清理本次临时文件，禁止覆盖异常旧件。

    先在同目录同步字节，再用硬链接原子发布完整文件。进程在数据库提交前
    中断可能留下完整但无引用的文件，交给孤件清单核实，不能自动删除证据。
    """
    directory = archive_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / (digest + ".pdf")
    if target.exists():
        verify_copy(digest)
        return
    with NamedTemporaryFile(dir=directory) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        if sha256(Path(tmp.name).read_bytes()).hexdigest() != digest:
            raise Invalid("sha256")
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            verify_copy(digest)


def orphans(referenced):
    """只列合法摘要名的未引用原件，不暴露目录里其他私有文件名或路径。"""
    return sorted(p.stem for p in archive_dir().glob("*.pdf")
                  if re.fullmatch("[a-f0-9]{64}", p.stem) and p.stem not in referenced)
