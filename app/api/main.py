"""FastAPI 应用：REST 接口 + 静态页面。默认仅本机回环访问。"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .. import config, store
from ..store import query
from . import queries

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = store.get_engine()
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1 FROM instrument LIMIT 1")
        yield
    finally:
        engine.dispose()


app = FastAPI(lifespan=lifespan, title="ETF-Tracker", version="0.2.0", description="国家队持仓 ETF 个人看板")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@contextmanager
def db():
    with store.connect() as conn, conn.begin():
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield conn


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/v1/meta")
def meta() -> dict:
    with db() as conn:
        return queries._meta(conn)


@app.get("/api/v1/pool")
def pool() -> dict:
    with db() as conn:
        return {"label": "真实数据", "holders": config.HOLDERS, "indexOrder": config.INDEX_ORDER, "items": queries.pool_table(conn)}


@app.get("/api/v1/pool/volume")
def pool_volume(n: int = Query(60, ge=5, le=260)) -> dict:
    with db() as conn:
        return queries.pool_daily(conn, n)


@app.get("/api/v1/pool/minute")
def pool_minute(day_offset: int = Query(0, ge=0, le=4)) -> dict:
    with db() as conn:
        return queries.pool_minute(conn, day_offset)


@app.get("/api/v1/pool/flow")
def pool_flow(n: int = Query(60, ge=5, le=260)) -> dict:
    with db() as conn:
        return queries.pool_flow(conn, n)


@app.get("/api/v1/instruments/{code}/bars")
def bars(code: str, n: int = Query(120, ge=5, le=5000)) -> dict:
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.daily_bars(conn, code, n)


@app.get("/api/v1/instruments/{code}/minute")
def minute(code: str, day_offset: int = Query(0, ge=0, le=4)) -> dict:
    with db() as conn:
        return queries.minute_bars(conn, code, day_offset)


@app.get("/api/v1/instruments/{code}/share-nav")
def share_nav(code: str) -> dict:
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.share_nav(conn, code)


@app.get("/api/v1/instruments/{code}/flow")
def flow(code: str) -> dict:
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.flow(conn, code)


@app.get("/api/v1/quotes")
def quotes() -> dict:
    with db() as conn:
        return {"items": [queries.quote(conn, e["code"]) for e in queries.list_pool(conn)]}


@app.get("/api/v1/runs")
def runs(limit: int = Query(30, ge=1, le=500)) -> dict:
    with db() as conn:
        return {"items": queries.ingest_runs(conn, limit)}
