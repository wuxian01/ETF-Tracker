"""v0.4.1 明确预览路径和回退验证，使用本地临时静态目录而非运行环境。"""
from fastapi.testclient import TestClient
from app.api.main import app


def test_explicit_routes(monkeypatch, tmp_path):
    """新页面只匹配明确路由，API/资源错误不被 SPA 吞掉；缺产物时旧页面仍可读。"""
    from app.api import main
    (tmp_path/"index.html").write_text("legacy")
    (tmp_path/"home").mkdir()
    target=tmp_path/"home"/"index.html"
    target.write_text("workspace")
    monkeypatch.setattr(main,"STATIC_DIR",tmp_path)
    client=TestClient(app)
    for path in ("/preview/instruments/510000","/preview/status"):
        assert client.get(path).text=="workspace"
    assert client.get("/api/v2/not-a-route").status_code==404
    assert client.get("/static/not-a-file.js").status_code==404
    target.unlink()
    assert client.get("/preview/status").status_code==503
    assert client.get("/preview/instruments/510000").status_code==503
    assert client.get("/legacy").text=="legacy"
