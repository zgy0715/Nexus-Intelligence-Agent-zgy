import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# 确保 .env 在读取任何环境变量之前加载（config.py 虽也调用了 load_dotenv，
# 但 app.py 在 route 模块导入前就需要 CORS_ORIGINS，所以这里显式加载）
load_dotenv()

from nia.api.admin import router as admin_router
from nia.api.agent import router as agent_router
from nia.api.crawl import router as crawl_router
from nia.api.data import router as data_router
from nia.api.monitor import router as monitor_router
from nia.api.projects import router as projects_router
from nia.api.query import router as query_router
from nia.api.schedules import router as schedules_router
from nia.api.schedules import scheduler_loop
from nia.api.settings import router as settings_router
from nia.api.tasks import router as tasks_router
from nia.api.topics import router as topics_router
from nia.utils.config import Config

logging.basicConfig(
    level=getattr(logging, str(Config.LOG_LEVEL).upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _init_storage() -> None:
    """启动时确保 MySQL 表存在；失败只告警，不阻断启动。"""
    try:
        from nia.storage.database import get_db

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, get_db().init_db)
        logger.info("MySQL 表初始化完成")
    except Exception as e:
        logger.warning(f"MySQL 初始化失败（服务仍会启动，但部分接口不可用）: {e}")


async def _recover_runtime() -> None:
    """启动恢复：标记上次进程遗留任务为中断，并重新排队待索引文档。"""
    def _work():
        try:
            from nia.services.task_registry import mark_stale_running_interrupted
            mark_stale_running_interrupted()
        except Exception as e:
            logger.warning("task registry recovery skipped: %s", e)
        try:
            from nia.services.indexing import get_index_service
            get_index_service().recover_pending()
        except Exception as e:
            logger.warning("index recovery skipped: %s", e)

    try:
        await asyncio.get_running_loop().run_in_executor(None, _work)
    except Exception as e:
        logger.warning("runtime recovery failed: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await _init_storage()
    await _recover_runtime()
    scheduler_task = asyncio.create_task(scheduler_loop())
    try:
        yield
    finally:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except (asyncio.CancelledError, Exception):
            pass

        # ── 优雅关闭：释放异步浏览器、HttpClient 与共享 LLM 连接池 ──
        # ── 优雅关闭：释放异步浏览器、HttpClient 与共享 LLM 连接池 ──
        try:
            from nia.crawler.browser_pool import AsyncBrowserPool

            await AsyncBrowserPool.close()
        except Exception as e:
            logger.warning(f"browser pool close failed: {e}")

        try:
            from nia.rag.rag_engine import reset_rag_engine

            reset_rag_engine()
        except Exception as e:
            logger.warning(f"rag engine close failed: {e}")

        try:
            from nia.api.query import close_ai_client

            close_ai_client()
        except Exception as e:
            logger.debug(f"ai client close skipped: {e}")

        try:
            from nia.storage.database import reset_instance

            reset_instance()
        except Exception as e:
            logger.debug(f"db close skipped: {e}")


app = FastAPI(title="Nexus Intelligence Agent API", version="2.2.0", lifespan=lifespan)

# CORS — 从环境变量读取允许的 origin 列表，生产环境必须配置
# 注意：allow_credentials=True 时 allow_origins 不能为 ["*"]，详见 CORS 规范
_cors_origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:8000")
allow_origins = [o.strip() for o in _cors_origins.split(",") if o.strip()]
if not allow_origins:
    # 空值以前会静默放宽为 ["*"]，这里保持可用但明确告警
    logger.warning("CORS_ORIGINS 为空，已回退为 ['*']（仅建议在本地开发时使用）")
    allow_origins = ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    # 通配符时不能 allow_credentials，显式列出的 origin 可以
    allow_credentials=allow_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def api_token_guard(request: Request, call_next):
    """可选的简单鉴权：设置 API_AUTH_TOKEN 后，/api/* 需要 X-API-Token 头。

    默认空值 = 关闭（保持本地开箱即用）。
    额外接受 ?token= 查询参数：浏览器 EventSource 无法携带自定义请求头，
    SSE 端点（/stream、/progress）只能走 query 传 token。
    """
    token = (Config.API_AUTH_TOKEN or "").strip()
    if token and request.url.path.startswith("/api/") and request.url.path != "/api/health":
        provided = request.headers.get("x-api-token") or request.query_params.get("token") or ""
        if provided != token:
            return JSONResponse({"detail": "未授权：缺少或错误的 X-API-Token"}, status_code=401)
    return await call_next(request)


@app.middleware("http")
async def request_context_guard(request: Request, call_next):
    """结构化请求日志：X-Request-ID 贯穿访问日志与错误日志。"""
    rid = (request.headers.get("x-request-id") or uuid.uuid4().hex)[:32]
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("rid=%s %s %s failed", rid, request.method, request.url.path)
        raise
    response.headers["X-Request-ID"] = rid
    if request.url.path.startswith("/api/"):
        logger.info(
            "rid=%s %s %s -> %s %.0fms",
            rid, request.method, request.url.path, response.status_code,
            (time.monotonic() - started) * 1000,
        )
    return response


app.include_router(admin_router)
app.include_router(agent_router)
app.include_router(crawl_router)
app.include_router(query_router)
app.include_router(data_router)
app.include_router(monitor_router)
app.include_router(schedules_router)
app.include_router(settings_router)
app.include_router(projects_router)
app.include_router(tasks_router)
app.include_router(topics_router)


@app.get("/api/health")
async def health_check():
    """存活探针：进程能响应即 ok（不探测外部依赖）。"""
    return {"status": "ok", "version": app.version}


@app.get("/api/ready")
async def readiness_check():
    """就绪探针：真正探测 MySQL 与 Redis。"""
    result = {"status": "ok", "mysql": False, "redis": False}

    def _ping_mysql() -> bool:
        from nia.storage.database import get_db

        db = get_db()
        db.ping()  # 失败会抛异常
        return True

    try:
        result["mysql"] = await asyncio.get_running_loop().run_in_executor(None, _ping_mysql)
    except Exception as e:
        logger.warning(f"readiness: mysql ping failed: {e}")

    def _ping_redis() -> bool:
        import redis as redis_lib

        client = redis_lib.from_url(Config.REDIS_URL, socket_connect_timeout=2, socket_timeout=2, protocol=2)
        try:
            return bool(client.ping())
        finally:
            client.close()

    try:
        result["redis"] = await asyncio.get_running_loop().run_in_executor(None, _ping_redis)
    except Exception as e:
        logger.warning(f"readiness: redis ping failed: {e}")

    if not (result["mysql"] and result["redis"]):
        result["status"] = "degraded"
    return result


# ── 前端静态文件（生产部署：设置 STATIC_DIR 指向 frontend/dist，同端口托管 SPA） ──────────
# 未设置 STATIC_DIR 或目录不存在时完全跳过，本地开发仍走 Vite 的 5173。
_static_dir = os.getenv("STATIC_DIR", "")
if _static_dir and os.path.isdir(_static_dir):
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    _index_file = os.path.join(_static_dir, "index.html")
    _assets_dir = os.path.join(_static_dir, "assets")
    if os.path.isdir(_assets_dir):
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

    @app.get("/", include_in_schema=False)
    async def _spa_root():
        return FileResponse(_index_file)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa_fallback(full_path: str):
        """静态文件优先；其余路径回落到 index.html（前端路由由 React Router 接管）。"""
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        root = os.path.abspath(_static_dir)
        candidate = os.path.abspath(os.path.join(root, full_path))
        # 防目录穿越：必须仍在静态目录内
        if candidate.startswith(root + os.sep) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(_index_file)

    logger.info(f"前端静态文件已挂载: {_static_dir}")
