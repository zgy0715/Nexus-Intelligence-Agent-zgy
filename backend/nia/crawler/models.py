"""并发爬取引擎的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field

from nia.utils.config import Config


@dataclass
class CrawlConfig:
    """单次爬取任务的配置（带全局默认值，可逐字段覆盖）。"""

    max_depth: int = field(default_factory=lambda: Config.CRAWL_MAX_DEPTH)
    max_pages: int = field(default_factory=lambda: Config.CRAWL_MAX_PAGES)
    same_domain_only: bool = True
    allowed_domains: set[str] = field(default_factory=set)
    concurrency: int = field(default_factory=lambda: Config.CRAWL_CONCURRENCY)
    llm_concurrency: int = field(default_factory=lambda: Config.CRAWL_LLM_CONCURRENCY)
    js_concurrency: int = field(default_factory=lambda: Config.CRAWL_JS_CONCURRENCY)
    use_js: bool = False
    request_timeout: float = field(default_factory=lambda: Config.CRAWL_REQUEST_TIMEOUT)
    max_retries: int = field(default_factory=lambda: Config.CRAWL_MAX_RETRIES)
    cache_ttl: int = field(default_factory=lambda: Config.AI_CACHE_DAYS * 86400)
    html_cache_ttl: int = field(default_factory=lambda: Config.CRAWL_HTML_CACHE_TTL)
    # httpx 正文过短时是否回退到 JS 渲染（启发式）
    js_fallback: bool = False
    js_fallback_min_chars: int = 500
    # 单页最大响应体（字节）
    max_content_bytes: int = field(default_factory=lambda: Config.CRAWL_MAX_CONTENT_BYTES)
    # 单域名并发上限（礼貌抓取）
    per_domain_concurrency: int = field(default_factory=lambda: Config.CRAWL_PER_DOMAIN_CONCURRENCY)
    # 是否遵从 robots.txt
    respect_robots: bool = field(default_factory=lambda: Config.CRAWL_RESPECT_ROBOTS)
    # v3：目标关键词（Agent/带指令任务传入），用于 frontier 相关性打分
    goal_keywords: set[str] = field(default_factory=set)
    # 结构化提取字段 Schema（空 = 自由 JSON 提取）
    output_schema: list[dict] = field(default_factory=list)


@dataclass
class FetchResult:
    url: str
    final_url: str = ""
    html: str = ""
    status_code: int = 0
    success: bool = False
    error: str = ""
    from_cache: bool = False
    elapsed: float = 0.0
    rendered_js: bool = False
    content_type: str = ""
    truncated: bool = False
    # 该 URL 是否被 robots.txt 禁止
    blocked_by_robots: bool = False
    # 分层错误类型：dns|proxy|tls|timeout|network|http|robots|security|redirect|too_large|unsupported_type
    error_type: str = ""


@dataclass
class PageContent:
    url: str
    title: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    html: str = ""
    # v3：锚文本映射（归一化 URL → 首个非空锚文本），供 frontier 相关性打分
    anchors: dict[str, str] = field(default_factory=dict)
    # v3：页面元数据（description/author/date/open graph/JSON-LD 摘要）
    metadata: dict = field(default_factory=dict)
    # 来源页 URL（整站爬取时由 frontier 记录），用于爬取路径图谱
    parent_url: str = ""


@dataclass
class Finding:
    url: str
    title: str = ""
    data: dict = field(default_factory=dict)
    summary: str = ""
    # 字段级证据片段（来自模型引用原句，供人工核对）
    evidence: dict = field(default_factory=dict)
    validation_errors: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "data": self.data,
            "summary": self.summary,
            "evidence": self.evidence,
            "validation_errors": self.validation_errors,
        }


@dataclass
class PagePersistenceResult:
    """分别报告页面落库和索引结果，不把抓取成功等同于持久化成功。"""

    data_id: str = ""
    stored: bool = False
    indexed: bool = False
    # 异步索引模式：已落库并入队，索引尚未完成（不是失败）
    index_pending: bool = False
    error: str = ""


def crawl_status(stats: dict) -> str:
    if not stats.get("pages_crawled"):
        return "failed"
    if stats.get("storage_errors") and not stats.get("pages_stored"):
        return "failed"
    if any(stats.get(key, 0) for key in ("page_errors", "storage_errors", "index_errors", "extraction_errors")):
        return "partial"
    return "completed"
