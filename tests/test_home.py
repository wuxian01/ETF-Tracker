"""新版入口和真实查询契约在随机 PostgreSQL schema 中验收。"""
from fastapi.testclient import TestClient
from app.api.main import app, STATIC_DIR
from tests.test_query_statistics import fixture, publish, D


def test_preview_routes(pg_engine, monkeypatch, tmp_path):
    """模拟产物存在、缺失、默认入口切换与回退，原有 v1 和旧页始终可读。"""
    from app.api import main
    (tmp_path/"index.html").write_text("legacy", encoding="utf-8")
    home=tmp_path/"home"
    home.mkdir()
    (home/"index.html").write_text("preview", encoding="utf-8")
    monkeypatch.setattr(main,"STATIC_DIR",tmp_path)
    client=TestClient(app)
    assert client.get("/").text=="legacy"
    assert client.get("/preview/home").text=="preview"
    assert client.get("/legacy").text=="legacy"
    monkeypatch.setenv("ETF_HOME_PREVIEW_DEFAULT","1")
    assert client.get("/").text=="preview"
    (home/"index.html").unlink()
    assert client.get("/").text=="legacy"
    assert client.get("/preview/home").status_code==503
    assert client.get("/api/v1/meta").status_code==200
    monkeypatch.delenv("ETF_HOME_PREVIEW_DEFAULT")
    assert client.get("/").text=="legacy"


def test_frontend_contract(pg_engine):
    """从隔离库真实 v2 响应导出浏览器夹具，确保金额和覆盖结构与实际后端一致。"""
    import json
    payload=fixture()
    ident=publish(pg_engine,payload)
    client=TestClient(app)
    summary=client.get("/api/v2/summary",params=dict(date=D,snapshotId=ident)).json()
    page=client.get("/api/v2/instruments",params=dict(date=D,snapshotId=ident,limit=100)).json()
    for key in ("snapshotId","date","scope","method"):
        assert summary[key]==page[key]
    assert summary["netFlow"]["effectiveCount"]==3
    assert page["items"][0]["netFlow"]=="30"
    # 浏览器测试可读取这份由真实接口生成的夹具，文件位于被忽略的测试产物目录。
    dest=__import__("pathlib").Path("/tmp/etf040-contract")
    dest.mkdir(exist_ok=True)
    (dest/"postgres-contract.json").write_text(json.dumps(dict(summary=summary,page=page)),encoding="utf-8")

