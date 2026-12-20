import asyncio
import logging
import os
import socket
import ssl
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from nia.storage.database import get_db
from nia.utils.config import Config
from nia.utils.url_safety import is_safe_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])

_PROVIDER_MODEL_ATTR = {
    "deepseek": "DEEPSEEK_LLM_MODEL",
    "openai": "OPENAI_LLM_MODEL",
    "qwen": "QWEN_LLM_MODEL",
    "ollama": "OLLAMA_LLM_MODEL",
}


def _current_model() -> str:
    attr = _PROVIDER_MODEL_ATTR.get(Config.LLM_PROVIDER.value, "DEEPSEEK_LLM_MODEL")
    return getattr(Config, attr, "") or ""


def _redact_uri(uri: str) -> str:
    """去掉连接串里的密码，避免把凭据直接吐给前端。"""
    try:
        parts = urlsplit(uri or "")
        if not parts.password:
            return uri
        netloc = parts.netloc.replace(f":{parts.password}@", ":***@")
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "***"


@router.get("/config")
async def get_config():
    return {
        "config": {
            "LLM_PROVIDER": Config.LLM_PROVIDER.value,
            "LLM_MODEL": _current_model(),
            "DEEPSEEK_LLM_MODEL": Config.DEEPSEEK_LLM_MODEL,
            "OPENAI_LLM_MODEL": Config.OPENAI_LLM_MODEL,
            "QWEN_LLM_MODEL": Config.QWEN_LLM_MODEL,
            "OLLAMA_LLM_MODEL": Config.OLLAMA_LLM_MODEL,
            # v3：辅助模型（角色：上下文摘要/查询改写），非敏感项
            "AUX_LLM_PROVIDER": Config.AUX_LLM_PROVIDER,
            "AUX_LLM_MODEL": Config.AUX_LLM_MODEL,
            "AUX_LLM_ENABLED": bool((Config.AUX_LLM_PROVIDER or "").strip()),
            "EMBED_PROVIDER": Config.EMBED_PROVIDER,
            "EMBED_MODEL": Config.EMBED_MODEL,
            "EMBED_DIM": Config.EMBED_DIM,
            "VECTOR_STORE": Config.VECTOR_STORE,
            "QDRANT_URL": _redact_uri(Config.QDRANT_URL),
            "QDRANT_COLLECTION": Config.QDRANT_COLLECTION,
            "REDIS_URL": _redact_uri(Config.REDIS_URL),
            "MYSQL_URL": _redact_uri(Config.MYSQL_URL),
            "LOG_LEVEL": Config.LOG_LEVEL,
            "AI_CACHE_DAYS": Config.AI_CACHE_DAYS,
            "EXTRACTION_FAILURE_THRESHOLD": Config.EXTRACTION_FAILURE_THRESHOLD,
            "DOM_SIMILARITY_THRESHOLD": Config.DOM_SIMILARITY_THRESHOLD,
            "RAG_THRESHOLD": Config.RAG_THRESHOLD,
            "RAG_TOP_K": Config.RAG_TOP_K,
            # v3：混合检索参数组
            "RAG_HYBRID": Config.RAG_HYBRID,
            "RAG_RRF_K": Config.RAG_RRF_K,
            "RAG_CANDIDATE_K": Config.RAG_CANDIDATE_K,
            "RAG_QUERY_REWRITE": Config.RAG_QUERY_REWRITE,
            "RERANK_MODEL": Config.RERANK_MODEL or "",
            "CRAWL_MAX_PAGES": Config.CRAWL_MAX_PAGES,
            "CRAWL_CONCURRENCY": Config.CRAWL_CONCURRENCY,
            "MAX_CONCURRENT_CRAWLS": Config.MAX_CONCURRENT_CRAWLS,
            # Agent 参数组（前端预算仪表的上下文预算从此读取，不再硬编码）
            "AGENT_MAX_PAGES": Config.AGENT_MAX_PAGES,
            "AGENT_MAX_STEPS": Config.AGENT_MAX_STEPS,
            "AGENT_CONTEXT_TOKEN_BUDGET": Config.AGENT_CONTEXT_TOKEN_BUDGET,
            "API_AUTH_ENABLED": bool((Config.API_AUTH_TOKEN or "").strip()),
        }
    }


# ── 依赖探测（全部阻塞调用，放到线程池里跑） ────────────────────


def _probe_redis() -> dict:
    try:
        import redis as redis_lib

        client = redis_lib.from_url(
            Config.REDIS_URL, decode_responses=True, protocol=2,
            socket_connect_timeout=2, socket_timeout=2,
        )
        try:
            client.ping()
            info = client.info("server")
            return {"connected": True, "version": info.get("redis_version")}
        finally:
            client.close()
    except Exception as e:
        logger.info(f"settings: redis probe failed: {e}")
        return {"connected": False, "error": str(e)[:200]}


def _probe_mysql() -> dict:
    try:
        db = get_db()
        db.ping()
        with db.engine.connect() as conn:
            version = conn.exec_driver_sql("SELECT VERSION()").scalar_one()
        return {"connected": True, "version": str(version)}
    except Exception as e:
        logger.info(f"settings: mysql probe failed: {e}")
        return {"connected": False, "error": str(e)[:200]}


def _probe_llm() -> dict:
    status: dict = {
        "connected": False,
        "provider": Config.LLM_PROVIDER.value,
        "model": _current_model(),
    }
    provider = Config.LLM_PROVIDER.value
    try:
        if provider == "ollama":
            base = (Config.OLLAMA_BASE_URL or "").rstrip("/")
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(f"{base}/api/tags")
            if resp.status_code == 200:
                status["connected"] = True
                status["models"] = [m.get("name") for m in resp.json().get("models", [])]
        else:
            cfg = Config.get_llm_config()
            if not cfg.get("api_key"):
                status["error"] = "未配置 API Key"
                return status
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(
                    f"{cfg['base_url'].rstrip('/')}/models",
                    headers={"Authorization": f"Bearer {cfg['api_key']}"},
                )
            status["connected"] = resp.status_code == 200
            if resp.status_code != 200:
                status["error"] = f"HTTP {resp.status_code}"
    except Exception as e:
        logger.info(f"settings: llm probe failed: {e}")
        status["error"] = str(e)[:200]
    return status


def _probe_aux_llm() -> dict:
    """辅助模型健康探测（get_aux_client 内含 60s 缓存探测，不额外打请求）。"""
    provider = (Config.AUX_LLM_PROVIDER or "").strip().lower()
    status: dict = {
        "connected": False,
        "provider": provider or "(未配置)",
        "model": Config.AUX_LLM_MODEL or "",
        "enabled": bool(provider),
        "role": "摘要 / 查询改写（后台任务）",
    }
    if not provider:
        status["error"] = "未启用（AUX_LLM_PROVIDER 为空）"
        return status
    try:
        # 独立事件循环在线程里跑 async 探测（Ollama 走 /api/tags，不触发模型加载）
        import asyncio as _asyncio

        from nia.ai.llm_client import get_aux_client

        async def _probe():
            return await get_aux_client()

        loop = _asyncio.new_event_loop()
        try:
            client = loop.run_until_complete(_probe())
        finally:
            loop.close()
        status["connected"] = client is not None
        if client is None:
            status["error"] = "不可达或模型缺失（自动回退主模型）"
    except Exception as e:
        logger.info(f"settings: aux llm probe failed: {e}")
        status["error"] = str(e)[:200]
    return status


@router.get("/status")
async def get_service_status():
    loop = asyncio.get_running_loop()
    redis_status, mysql_status, llm_status, aux_status = await asyncio.gather(
        loop.run_in_executor(None, _probe_redis),
        loop.run_in_executor(None, _probe_mysql),
        loop.run_in_executor(None, _probe_llm),
        loop.run_in_executor(None, _probe_aux_llm),
    )
    return {
        "redis": redis_status,
        "mysql": mysql_status,
        "llm_provider": llm_status,
        "aux_llm": aux_status,
    }


# ── 首次配置引导 / 就绪清单 ─────────────────────────────────────────

def _embedding_cache_stats() -> dict:
    base = Config.FASTEMBED_CACHE_DIR or "./data/fastembed"
    if not os.path.isabs(base):
        base = os.path.abspath(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), base))
    files = 0
    size = 0
    if os.path.isdir(base):
        for root, _dirs, names in os.walk(base):
            for n in names:
                files += 1
                try:
                    size += os.path.getsize(os.path.join(root, n))
                except OSError:
                    pass
    return {"dir": base, "exists": os.path.isdir(base), "files": files, "size_mb": round(size / 1024 / 1024, 1),
            "model": Config.EMBED_MODEL, "provider": Config.EMBED_PROVIDER}


@router.get("/setup")
async def get_setup_checklist():
    """首次配置引导：返回各依赖是否就绪及可操作的修复提示。"""
    loop = asyncio.get_running_loop()
    mysql, redis, llm, aux = await asyncio.gather(
        loop.run_in_executor(None, _probe_mysql),
        loop.run_in_executor(None, _probe_redis),
        loop.run_in_executor(None, _probe_llm),
        loop.run_in_executor(None, _probe_aux_llm),
    )
    provider = Config.LLM_PROVIDER.value
    key_name = {"deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY", "qwen": "QWEN_API_KEY"}.get(provider, "API Key")
    llm_configured = provider == "ollama" or bool(Config.get_llm_config().get("api_key"))
    cache = _embedding_cache_stats()
    embed_ok = cache["provider"] == "fastembed" and cache["exists"] and cache["files"] > 0
    if cache["provider"] != "fastembed":
        embed_ok = bool(Config.OPENAI_API_KEY) if cache["provider"] == "openai" else False

    items = [
        {
            "key": "mysql", "label": "MySQL 数据库", "ok": bool(mysql.get("connected")),
            "detail": f"已连接 {mysql.get('version', '')}" if mysql.get("connected") else (mysql.get("error") or "无法连接"),
            "hint": "检查 backend/.env 的 MYSQL_URL 与 MySQL 服务是否启动",
        },
        {
            "key": "redis", "label": "Redis 事件总线", "ok": bool(redis.get("connected")),
            "detail": f"已连接 {redis.get('version', '')}" if redis.get("connected") else (redis.get("error") or "无法连接"),
            "hint": "检查 REDIS_URL 与 Redis 服务；Redis 不可用时事件回放降级为内存",
        },
        {
            "key": "llm", "label": "主力模型配置", "ok": bool(llm_configured),
            "detail": f"{provider} / {_current_model()}" + ("（已配置 Key）" if llm_configured else f"（缺少 {key_name}）"),
            "hint": f"在 backend/.env 设置 {key_name} 后重启后端",
        },
        {
            "key": "llm_connectivity", "label": "主力模型连通性", "ok": bool(llm.get("connected")),
            "detail": "接口可达" if llm.get("connected") else (llm.get("error") or "未探测"),
            "hint": "检查网络/代理或密钥是否有效",
        },
        {
            "key": "embedding", "label": "Embedding 模型缓存", "ok": bool(embed_ok),
            "detail": f"{cache['model']} · {cache['files']} 个文件 / {cache['size_mb']}MB" if cache["exists"] else f"缓存目录不存在：{cache['dir']}",
            "hint": "首次使用会自动下载；国内可设置 HF_ENDPOINT=https://hf-mirror.com",
        },
        {
            "key": "aux_llm", "label": "辅助模型（可选）", "ok": True,
            "detail": aux.get("detail") or (f"{aux.get('provider')} / {aux.get('model')} " + ("在线" if aux.get("connected") else "不可用（自动回退主模型）")),
            "hint": "未安装 Ollama 不影响使用，查询改写/摘要会走主模型或跳过",
        },
        {
            "key": "proxy", "label": "代理配置（可选）", "ok": True,
            "detail": f"已配置 {Config.CRAWL_PROXY_URL}" if Config.CRAWL_PROXY_URL else "直连（未配置代理）",
            "hint": "受控网络可在 .env 设置 CRAWL_PROXY_URL，并用网络诊断验证",
        },
        {
            "key": "auth", "label": "访问控制", "ok": True,
            "detail": "已启用 API Token" if (Config.API_AUTH_TOKEN or "").strip() else "未启用（仅建议本机单用户使用）",
            "hint": "部署到公网请设置 API_AUTH_TOKEN 与 CORS_ORIGINS",
        },
    ]
    return {
        "ready": all(i["ok"] for i in items if i["key"] in ("mysql", "redis", "llm", "embedding")),
        "items": items,
        "embedding_cache": cache,
        "mode": "personal-single-user",
        "version": "2.2.0",
    }


class DiagnoseRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)


@router.post("/network-diagnose")
async def network_diagnose(req: DiagnoseRequest):
    """按层诊断网络：URL 安全校验 → DNS → TCP → TLS → HTTP（通过时区分代理/目标站问题）。"""
    layers: list[dict] = []
    raw = req.url.strip()

    def step(name: str, ok: bool, detail: str) -> None:
        layers.append({"layer": name, "ok": bool(ok), "detail": (detail or "")[:300]})

    parts = urlsplit(raw if "://" in raw else f"https://{raw}")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        step("url", False, "仅支持 http/https URL")
        return {"ok": False, "error_type": "url", "layers": layers, "suggestion": "请填写完整的 http(s) URL"}

    ok, reason = await asyncio.to_thread(is_safe_url, raw, resolve=True)
    step("security", ok, "URL 通过内网/SSRF 安全校验" if ok else reason)
    if not ok:
        return {"ok": False, "error_type": "security", "layers": layers, "suggestion": "出于安全考虑，内网/本机地址不允许抓取"}

    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)

    def tcp_probe() -> tuple[bool, str]:
        try:
            with socket.create_connection((host, port), timeout=5):
                return True, f"TCP {host}:{port} 可连接"
        except socket.gaierror as e:
            return False, f"DNS 解析失败: {e}"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"

    tcp_ok, tcp_detail = await asyncio.to_thread(tcp_probe)
    error_type = "" if tcp_ok else ("dns" if "DNS" in tcp_detail or "解析" in tcp_detail else "tcp")
    step("dns_tcp", tcp_ok, tcp_detail + (f" · 代理 {Config.CRAWL_PROXY_URL}" if Config.CRAWL_PROXY_URL else ""))
    if not tcp_ok:
        suggestion = "检查 DNS 或代理配置 CRAWL_PROXY_URL" if error_type == "dns" else "检查网络连通性与代理"
        return {"ok": False, "error_type": error_type, "layers": layers, "suggestion": suggestion}

    if parts.scheme == "https":
        def tls_probe() -> tuple[bool, str]:
            ctx = ssl.create_default_context()
            try:
                with socket.create_connection((host, port), timeout=5) as sock:
                    with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                        cert = ssock.getpeercert() or {}
                        return True, f"TLS 握手成功（{ssock.version()}）"
            except ssl.SSLCertVerificationError as e:
                return False, f"证书校验失败: {e}"
            except Exception as e:
                return False, f"{type(e).__name__}: {e}"

        tls_ok, tls_detail = await asyncio.to_thread(tls_probe)
        step("tls", tls_ok, tls_detail)
        if not tls_ok:
            return {"ok": False, "error_type": "tls", "layers": layers, "suggestion": "证书或 TLS 握手失败，检查系统时间/代理/站点证书"}

    def http_probe() -> tuple[bool, str, int]:
        kwargs: dict = {"timeout": httpx.Timeout(10.0, connect=5.0), "follow_redirects": True, "trust_env": False,
                        "headers": {"User-Agent": "Mozilla/5.0 (NIA network diagnose)"}}
        if Config.CRAWL_PROXY_URL:
            kwargs["proxy"] = Config.CRAWL_PROXY_URL
        try:
            with httpx.Client(**kwargs) as client:
                resp = client.get(raw)
                return resp.status_code < 500, f"HTTP {resp.status_code} · {resp.headers.get('content-type', '')[:60]}", resp.status_code
        except Exception as e:
            from nia.crawler.fetcher import classify_error
            return False, f"{type(e).__name__}: {e}", 0

    http_ok, http_detail, status = await asyncio.to_thread(http_probe)
    step("http", http_ok, http_detail)
    if not http_ok:
        etype = "proxy" if (Config.CRAWL_PROXY_URL and ("proxy" in http_detail.lower() or status == 0)) else ("http" if status else "network")
        suggestion = "代理可能不可用，检查 CRAWL_PROXY_URL 或关闭代理" if etype == "proxy" else "目标站返回异常或网络不稳定"
        return {"ok": False, "error_type": etype, "layers": layers, "suggestion": suggestion}

    return {"ok": True, "error_type": "", "layers": layers, "suggestion": "网络链路正常，可以采集该站点"}
