"""FastAPI 应用：REST 接口 + 静态页面。首版仅本机回环访问。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .. import config, store
from . import queries

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"

app = FastAPI(title="ETF-Tracker", version="0.1.0", description="国家队持仓 ETF 个人看板")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def db() -> sqlite3.Connection:
    return store.connect()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/v1/meta")
def meta() -> dict:
    with closing(db()) as conn:
        return queries._meta(conn)


@app.get("/api/v1/pool")
def pool() -> dict:
    with closing(db()) as conn:
        return {"label": "真实数据", "holders": config.HOLDERS, "indexOrder": config.INDEX_ORDER, "items": queries.pool_table(conn)}


@app.get("/api/v1/pool/volume")
def pool_volume(n: int = Query(60, ge=5, le=260)) -> dict:
    with closing(db()) as conn:
        return queries.pool_daily(conn, n)


@app.get("/api/v1/pool/minute")
def pool_minute(day_offset: int = Query(0, ge=0, le=4)) -> dict:
    with closing(db()) as conn:
        return queries.pool_minute(conn, day_offset)


@app.get("/api/v1/pool/flow")
def pool_flow(n: int = Query(60, ge=5, le=260)) -> dict:
    with closing(db()) as conn:
        return queries.pool_flow(conn, n)


@app.get("/api/v1/instruments/{code}/bars")
def bars(code: str, n: int = Query(120, ge=5, le=5000)) -> dict:
    with closing(db()) as conn:
        if not conn.execute("SELECT 1 FROM instrument WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.daily_bars(conn, code, n)


@app.get("/api/v1/instruments/{code}/minute")
def minute(code: str, day_offset: int = Query(0, ge=0, le=4)) -> dict:
    with closing(db()) as conn:
        return queries.minute_bars(conn, code, day_offset)


@app.get("/api/v1/instruments/{code}/share-nav")
def share_nav(code: str) -> dict:
    with closing(db()) as conn:
        if not conn.execute("SELECT 1 FROM instrument WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.share_nav(conn, code)


@app.get("/api/v1/instruments/{code}/flow")
def flow(code: str) -> dict:
    with closing(db()) as conn:
        if not conn.execute("SELECT 1 FROM instrument WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.flow(conn, code)


@app.get("/api/v1/quotes")
def quotes() -> dict:
    with closing(db()) as conn:
        return {"items": [queries.quote(conn, e["code"]) for e in queries.list_pool(conn)]}


@app.get("/api/v1/runs")
def runs(limit: int = Query(30, ge=1, le=500)) -> dict:
    with closing(db()) as conn:
        return {"items": queries.ingest_runs(conn, limit)}
