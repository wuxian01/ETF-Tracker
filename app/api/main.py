"""FastAPI 应用：REST 接口 + 静态页面。默认仅本机回环访问。"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
import logging
import os

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from .. import config, store
from ..store import query
from . import holdings, queries, statistics

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时验证基础表可读，退出或初始化失败时释放连接池。"""
    engine = store.get_engine()
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1 FROM instrument LIMIT 1")
        yield
    finally:
        engine.dispose()


app = FastAPI(lifespan=lifespan, title="ETF-Tracker", version="0.2.1", description="国家队持仓 ETF 个人看板")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@contextmanager
def db():
    """为同一请求提供只读的一致性快照，避免多次查询跨越采集批次。"""
    with store.connect() as conn, conn.begin():
        # 同一响应中的汇总和明细应取自同一个快照，防止并发采集改变分母。
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield conn


@app.get("/")
def index() -> FileResponse:
    """按本机验收配置选择首页，缺新版产物时记录诊断并回到旧页。

    默认使用旧首页。该配置供隔离环境切换演练，正式切换等待真实批次验收。
    """
    built = STATIC_DIR / "home" / "index.html"
    if os.environ.get("ETF_HOME_PREVIEW_DEFAULT") == "1":
        if built.is_file():
            return FileResponse(built)
        logging.getLogger(__name__).warning("新版首页产物缺失，使用旧首页")
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/v1/meta")
def meta() -> dict:
    """返回最新行情日期、预期交易日、滞后程度和采集状态统计。"""
    with db() as conn:
        return queries._meta(conn)


@app.get("/api/v1/pool")
def pool() -> dict:
    """返回持仓池、披露主体、指数顺序及每只基金的行情与申赎摘要。"""
    with db() as conn:
        return {"label": "真实数据", "holders": config.HOLDERS, "indexOrder": config.INDEX_ORDER, "items": queries.pool_table(conn)}


@app.get("/api/v1/pool/volume")
def pool_volume(n: int = Query(60, ge=5, le=260)) -> dict:
    """汇总最近 n 个行情日的成交量（万手）和成交额（亿元）。"""
    with db() as conn:
        return queries.pool_daily(conn, n)


@app.get("/api/v1/pool/minute")
def pool_minute(day_offset: int = Query(0, ge=0, le=4)) -> dict:
    """返回按分钟汇总的成交数据，偏移量 0 表示最新有分钟记录的日期。"""
    with db() as conn:
        return queries.pool_minute(conn, day_offset)


@app.get("/api/v1/pool/flow")
def pool_flow(n: int = Query(60, ge=5, le=260)) -> dict:
    """返回最近 n 个有效日期的净申赎估算（亿元）及每日覆盖数。"""
    with db() as conn:
        return queries.pool_flow(conn, n)


@app.get("/api/v1/instruments/{code}/bars")
def bars(code: str, n: int = Query(120, ge=5, le=5000)) -> dict:
    """按代码返回最近 n 条日线，标的未登记时返回 HTTP 404。"""
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.daily_bars(conn, code, n)


@app.get("/api/v1/instruments/{code}/minute")
def minute(code: str, day_offset: int = Query(0, ge=0, le=4)) -> dict:
    """查询单只基金指定偏移日的分钟行情，无数据时返回空序列。"""
    with db() as conn:
        return queries.minute_bars(conn, code, day_offset)


@app.get("/api/v1/instruments/{code}/share-nav")
def share_nav(code: str) -> dict:
    """按份额日期返回单只基金的份额与净值，未知代码返回 HTTP 404。"""
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.share_nav(conn, code)


@app.get("/api/v1/instruments/{code}/flow")
def flow(code: str) -> dict:
    """返回单只基金的净申赎估算及窗口统计，缺失的估算值保留为空。"""
    with db() as conn:
        if not query(conn, "SELECT 1 FROM instrument WHERE code=%s", (code,)).fetchone():
            raise HTTPException(404, f"未知代码 {code}")
        return queries.flow(conn, code)


@app.get("/api/v1/quotes")
def quotes() -> dict:
    """返回池内各基金的最新可用报价，缺少盘中快照时尝试使用日线。"""
    with db() as conn:
        return {"items": [queries.quote(conn, e["code"]) for e in queries.list_pool(conn)]}


@app.get("/api/v1/runs")
def runs(limit: int = Query(30, ge=1, le=500)) -> dict:
    """按任务编号倒序返回最近的采集日志，最多返回 limit 条。"""
    with db() as conn:
        return {"items": queries.ingest_runs(conn, limit)}


statistics.register(app, db)


@app.get("/preview/home")
def preview_home() -> FileResponse:
    """提供独立新版首页预览。缺产物时明确返回服务不可用，方便定位构建遗漏。"""
    built = STATIC_DIR / "home" / "index.html"
    if not built.is_file():
        raise HTTPException(503, "请先构建新版首页")
    return FileResponse(built)


@app.get("/legacy")
def legacy_home() -> FileResponse:
    """保留旧站入口及原有片段导航，供新版验证和回退期间继续访问。"""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/preview/instruments/{code}")
def preview_instrument(code: str) -> FileResponse:
    """返回单只详情 SPA 入口。代码由读接口按批次核验，缺资源时返回明确 503。"""
    return preview_home()


@app.get("/preview/status")
def preview_status() -> FileResponse:
    """返回独立状态页预览入口，生产默认页仍遵循原有切换配置。"""
    return preview_home()


@app.get("/preview/history")
def preview_history() -> FileResponse:
    """返回历史分析的预览入口，缺少构建产物时沿用预览页面的 503 约定。"""
    return preview_home()


@app.get("/api/v2/holdings", response_class=Response)
def institutional_holdings(request: Request) -> Response:
    """在同一只读快照获取两期持仓、当前决定和参考列，按精确十进制返回 JSON。

    撤回和原件变化需在下次请求生效，成功及错误都禁止缓存。结构未升级或
    连接异常只影响本入口，浏览器不应看到数据库地址、表名和 SQL。
    """
    status = 200
    try:
        with db() as conn:
            data = holdings.query(conn, request.query_params)
    except HTTPException as exc:
        status, data = exc.status_code, dict(detail=exc.detail)
    except SQLAlchemyError:
        status, data = 503, dict(detail=dict(code="holdings_unavailable", parameter=None))
    return Response(holdings.encode(data), status_code=status, media_type="application/json",
                    headers={"Cache-Control": "private, no-store"})


@app.get("/preview/holdings")
def preview_holdings() -> FileResponse:
    """提供独立持仓预览，复用前端构建检查，不改变首页开关和既有书签。"""
    return preview_home()
