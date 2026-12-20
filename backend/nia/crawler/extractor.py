"""结构化提取器 — 并发 LLM 提取 + 缓存。"""

from __future__ import annotations

import asyncio
import hashlib
import logging

from nia.ai.llm_client import LLMClient
from nia.crawler.cache import ExtractCache
from nia.crawler.models import CrawlConfig, Finding, PageContent

logger = logging.getLogger(__name__)

_SYSTEM = (
    "You are a precise web data extraction assistant. "
    "Extract data from the page text according to the user's instruction. "
    "Return ONLY a valid JSON object with the extracted fields. "
    "If a field is absent, use null. Respond in the same language as the content."
)

# 提示词版本：改动 _SYSTEM / 用户模板时要 +1，让旧缓存自动失效
PROMPT_VERSION = "v3"


def validate_fields(data: dict, schema: list[dict] | None) -> tuple[dict, list[str]]:
    """按字段 Schema 做类型校验/必要转换，返回 (清洗后的数据, 校验错误列表)。"""
    if not schema:
        return data, []
    cleaned: dict = {}
    errors: list[str] = []
    for spec in schema:
        name = str(spec.get("name") or "").strip()
        if not name:
            continue
        ftype = str(spec.get("type") or "string").lower()
        value = data.get(name)
        empty = value is None or (isinstance(value, str) and not value.strip()) or value == [] or value == {}
        if empty:
            if spec.get("required"):
                errors.append(f"缺少必填字段 {name}")
            cleaned[name] = value if value is not None else None
            continue
        try:
            if ftype in ("number", "float", "integer", "int"):
                if isinstance(value, bool):
                    raise ValueError
                num = float(value)
                value = int(num) if ftype in ("integer", "int") and num.is_integer() else num
            elif ftype == "boolean":
                if isinstance(value, str):
                    low = value.strip().lower()
                    if low in ("true", "是", "1", "yes"):
                        value = True
                    elif low in ("false", "否", "0", "no"):
                        value = False
                    else:
                        raise ValueError
                elif not isinstance(value, bool):
                    raise ValueError
            elif ftype == "array":
                if not isinstance(value, list):
                    value = [value]
            elif ftype == "object":
                if not isinstance(value, dict):
                    raise ValueError
            elif ftype == "string":
                if isinstance(value, (dict, list)):
                    value = str(value)
                else:
                    value = str(value)
            cleaned[name] = value
        except (TypeError, ValueError):
            errors.append(f"字段 {name} 类型不符合 {ftype}")
            cleaned[name] = value
    for key, val in data.items():
        if key not in cleaned:
            cleaned[key] = val
    return cleaned, errors


def _schema_prompt(schema: list[dict]) -> str:
    lines = []
    for spec in schema:
        name = str(spec.get("name") or "").strip()
        if not name:
            continue
        desc = str(spec.get("description") or "").strip()
        typ = str(spec.get("type") or "string")
        req = "必填" if spec.get("required") else "可选"
        example = spec.get("example")
        sample = f"，示例: {example}" if example not in (None, "") else ""
        lines.append(f"- {name} ({typ}, {req}): {desc}{sample}")
    return "\n".join(lines)

# 送入 LLM 的正文上限
_MAX_CONTENT = 8000


class StructuredExtractor:
    def __init__(
        self,
        config: CrawlConfig,
        llm: LLMClient | None = None,
        cache: ExtractCache | None = None,
    ):
        self._config = config
        self._llm = llm or LLMClient()
        self._cache = cache or ExtractCache(ttl=config.cache_ttl, version=PROMPT_VERSION)
        self._sem = asyncio.Semaphore(max(1, config.llm_concurrency))
        self._owns_llm = llm is None

    async def extract(self, page: PageContent, instruction: str) -> Finding:
        if not instruction or not page.text:
            return Finding(url=page.url, title=page.title, data={}, summary="")

        schema = list(getattr(self._config, "output_schema", None) or [])
        # 同 URL 的正文更新后，不能继续使用旧正文的结构化结果。
        fingerprint = hashlib.sha256(page.text.encode("utf-8")).hexdigest()
        schema_sig = hashlib.sha256(repr(schema).encode("utf-8")).hexdigest()[:12] if schema else ""
        cache_instruction = f"{instruction}\nschema:{schema_sig}\ncontent-sha256:{fingerprint}"
        cached = await self._cache.get(page.url, cache_instruction)
        if cached is not None:
            return Finding(
                url=page.url,
                title=page.title,
                data=cached.get("data", {}),
                summary=cached.get("summary", ""),
                evidence=cached.get("evidence", {}) or {},
                validation_errors=cached.get("validation_errors", []) or [],
            )

        if schema:
            system = (
                "You are a precise web data extraction assistant. Extract fields from the page "
                "according to the schema. Return ONLY a JSON object shaped like "
                '{"data": {field: value}, "evidence": {field: "supporting quote from page"}}. '
                'If a field is absent use null. "evidence" must quote the original text for each field.'
            )
            schema_text = _schema_prompt(schema)
            user_prompt = (
                f"Instruction: {instruction}\n\nFields schema://n{schema_text}//n//n"
                f"Page title: {page.title}\nURL: {page.url}\n\n"
                f"<<<PAGE_TEXT_START>>>\n{page.text[:_MAX_CONTENT]}\n<<<PAGE_TEXT_END>>>\n\n"
                "Return the JSON object with data and evidence."
            )
        else:
            system = _SYSTEM
            user_prompt = (
                f"Instruction: {instruction}\n\n"
                f"Page title: {page.title}\nURL: {page.url}\n\n"
                "<<<PAGE_TEXT_START>>>\n"
                f"{page.text[:_MAX_CONTENT]}\n"
                "<<<PAGE_TEXT_END>>>\n\n"
                "Return the extracted data as a JSON object."
            )

        async with self._sem:
            try:
                raw = await self._llm.achat_json([
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_prompt},
                ], temperature=0.1)
            except Exception as e:
                logger.warning("extract failed for %s: %s", page.url, e)
                return Finding(url=page.url, title=page.title, data={}, summary=f"提取失败: {e}"[:200])

        evidence: dict = {}
        validation_errors: list[str] = []
        if schema and isinstance(raw, dict) and isinstance(raw.get("data"), dict):
            data = raw["data"]
            evidence = raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {}
            data, validation_errors = validate_fields(data, schema)
        else:
            data = raw if isinstance(raw, dict) else {}

        # achat_json 解析失败时返回 {}，旧实现把这个空结果当成功写进缓存，
        # 于是一次坏响应会污染该 URL 长达 cache_ttl（默认 7 天）。这里不缓存空结果。
        if not data:
            logger.info("extract returned empty result for %s (not cached)", page.url)
            return Finding(url=page.url, title=page.title, data={}, summary="模型未返回可解析的 JSON", validation_errors=validation_errors)

        summary = ""
        if validation_errors:
            summary = "字段校验: " + "；".join(validation_errors)[:180]
        finding = Finding(
            url=page.url, title=page.title, data=data, summary=summary,
            evidence={str(k): str(v)[:300] for k, v in evidence.items() if v},
            validation_errors=validation_errors,
        )
        await self._cache.set(page.url, cache_instruction, {
            "data": data, "summary": summary,
            "evidence": finding.evidence, "validation_errors": validation_errors,
        })
        return finding

    async def extract_many(self, pages: list[PageContent], instruction: str) -> list[Finding]:
        if not pages:
            return []
        results = await asyncio.gather(
            *(self.extract(p, instruction) for p in pages), return_exceptions=True
        )
        findings: list[Finding] = []
        for page, item in zip(pages, results):
            if isinstance(item, BaseException):
                logger.warning("extract raised for %s: %s", page.url, item)
                findings.append(
                    Finding(url=page.url, title=page.title, data={}, summary=f"提取异常: {item}"[:200])
                )
            else:
                findings.append(item)
        return findings

    async def aclose(self) -> None:
        """释放缓存连接；LLM 客户端若是自建的也一并关闭。"""
        try:
            await self._cache.close()
        except Exception as e:
            logger.debug("extractor cache close error: %s", e)
        if self._owns_llm:
            try:
                await self._llm.aclose()
            except Exception as e:
                logger.debug("extractor llm close error: %s", e)
