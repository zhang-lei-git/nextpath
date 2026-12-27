"""Pluggable public search API radar fused into NextPath's evidence calibration pipeline (P3-A).

Design guarantees:
  1. Pluggable `PublicSearchClient` protocol with real adapters for Bocha, Tavily, and Serper,
     plus clean dependency injection for 100% offline mock testing.
  2. Graceful degradation when unconfigured (`public_search_provider="disabled"` or missing
     `PUBLIC_SEARCH_API_KEY`): returns `status="skipped_unconfigured"` with an explicit reason
     and never raises unhandled exceptions.
  3. Driven by `EvidenceCalibrationOpsService.gap_radar` prioritized strictly in the order:
       zero-2026-evidence -> single-source -> severe-conflict -> needs-L2 (below B_high).
  4. Strict anti-fabrication & URL gate: search hits missing a valid public HTTP(S) `source_url`
     are intercepted before ingestion and NEVER passed off as valid evidence.
  5. Per-school fault isolation: a network timeout or API error on one school is recorded and
     skipped without blocking the rest of the batch.
  6. Direct handoff to P2-3 `commit_social_import`: strictly writes ONLY
     `raw_admission_evidence` and `calibrated_admission_fact` (never touches `data_facts`
     or other legacy business tables) and preserves strict idempotency on reruns.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
from typing import Any, Literal, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.evidence_calibration.guardrails import resolve_full_mark_for_year
from app.services.evidence_calibration.ingestion_pipeline import (
    SocialImportCommitReport,
    commit_social_import,
)
from app.services.evidence_calibration.llm_extractor import (
    LlmClientFn,
    SocialPostInput,
    is_valid_http_url,
)
from app.services.evidence_calibration.ops_dashboard import EvidenceCalibrationOpsService
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    ConflictStatus,
    EffectiveStatus,
)
from app.services.evidence_calibration.school_resolver import XianSchoolResolver

PUBLIC_SEARCH_RADAR_COLLECTION_TYPE = "public_search_radar"
SUPPORTED_PUBLIC_SEARCH_PROVIDERS: tuple[str, ...] = ("bocha", "tavily", "serper")
MAX_PUBLIC_SOURCE_URL_LENGTH = 1024

BOCHA_SEARCH_ENDPOINT = "https://api.bochaai.com/v1/web-search"
TAVILY_SEARCH_ENDPOINT = "https://api.tavily.com/search"
SERPER_SEARCH_ENDPOINT = "https://google.serper.dev/search"

_SEVERE_CONFLICT_STATUSES = {
    ConflictStatus.MAJOR_CONFLICT.value,
    ConflictStatus.FROZEN_ANOMALY.value,
    ConflictStatus.BIMODAL_SPLIT.value,
}


# ---------------------------------------------------------------------------
# Configuration & Contracts
# ---------------------------------------------------------------------------


class PublicSearchRadarConfig(BaseModel):
    provider: str = "disabled"
    api_key: str | None = None
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=300.0)
    max_schools_per_run: int = Field(default=10, ge=1, le=116)
    max_results_per_school: int = Field(default=5, ge=1, le=20)
    reference_year: int = Field(default=2026, ge=2020, le=2035)
    admission_type: str = AdmissionType.GENERAL.value
    district: str | None = None
    extract_mode: Literal["llm", "rule"] = "rule"

    @classmethod
    def from_settings(
        cls,
        *,
        overrides: dict[str, Any] | None = None,
    ) -> PublicSearchRadarConfig:
        raw_provider = (getattr(settings, "public_search_provider", "disabled") or "disabled").strip().lower()
        raw_api_key = getattr(settings, "public_search_api_key", None)
        api_key = raw_api_key.strip() if isinstance(raw_api_key, str) and raw_api_key.strip() else None
        raw_mode = (getattr(settings, "public_search_extract_mode", "rule") or "rule").strip().lower()
        extract_mode: Literal["llm", "rule"] = "llm" if raw_mode == "llm" else "rule"

        data: dict[str, Any] = {
            "provider": raw_provider,
            "api_key": api_key,
            "timeout_seconds": max(1.0, float(getattr(settings, "public_search_timeout_seconds", 20))),
            "max_schools_per_run": max(1, min(116, int(getattr(settings, "public_search_max_schools_per_run", 10)))),
            "max_results_per_school": max(1, min(20, int(getattr(settings, "public_search_max_results_per_school", 5)))),
            "extract_mode": extract_mode,
        }
        if overrides:
            for key in (
                "provider",
                "api_key",
                "timeout_seconds",
                "max_schools_per_run",
                "max_results_per_school",
                "reference_year",
                "admission_type",
                "district",
                "extract_mode",
            ):
                if key in overrides and overrides[key] is not None:
                    data[key] = overrides[key]
        return cls.model_validate(data)


class PublicSearchHit(BaseModel):
    """Normalized public web search hit returned by any PublicSearchClient adapter."""

    title: str = ""
    url: str | None = None
    snippet: str = ""
    content: str | None = None
    site_name: str | None = None
    published_at: datetime | None = None
    author_handle: str | None = None
    has_primary_artifact: bool = False
    provider: str = ""
    raw_item: dict[str, Any] = Field(default_factory=dict)


@runtime_checkable
class PublicSearchClient(Protocol):
    """Pluggable async public search client interface (injectable for offline tests)."""

    provider_name: str

    async def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        timeout_seconds: float = 20.0,
    ) -> Sequence[PublicSearchHit]: ...


class RadarScannedSchool(BaseModel):
    school_id: str | None = None
    school_code: str = ""
    school_name: str
    campus: str = "本部"
    district: str = ""
    batch: str = ""
    primary_gap_type: str = ""
    radar_bucket: str = ""
    priority_level: str = ""
    priority_score: int = 0
    query: str
    result_count: int = 0
    accepted_post_count: int = 0
    error: str | None = None


class RadarRejectedHit(BaseModel):
    school_name: str
    query: str
    url: str | None = None
    title: str = ""
    reason_code: Literal[
        "rejected_missing_url",
        "rejected_url_too_long",
        "rejected_empty_content",
        "rejected_invalid_hit",
    ]
    reason_detail: str


class RadarSchoolError(BaseModel):
    school_id: str | None = None
    school_code: str = ""
    school_name: str
    query: str
    error_type: str
    error_message: str


class PublicSearchRadarReport(BaseModel):
    """Structured execution report for one public_search_radar run."""

    status: Literal[
        "skipped_unconfigured",
        "succeeded",
        "unchanged",
        "partial_failed",
        "failed",
    ]
    provider: str
    skip_reason: str | None = None
    reference_year: int = 2026
    admission_type: str = AdmissionType.GENERAL.value
    scanned_schools_count: int = 0
    scanned_schools: list[RadarScannedSchool] = Field(default_factory=list)
    search_results_count: int = 0
    converted_posts_count: int = 0
    inserted_total_count: int = 0
    inserted_valid_count: int = 0
    duplicate_skipped_count: int = 0
    intercepted_count: int = 0
    intercepted_no_url_count: int = 0
    intercepted_breakdown: dict[str, int] = Field(default_factory=dict)
    promoted_to_b_high_schools: list[str] = Field(default_factory=list)
    promoted_to_b_high_details: list[dict[str, Any]] = Field(default_factory=list)
    red_alert_schools: list[str] = Field(default_factory=list)
    school_errors: list[RadarSchoolError] = Field(default_factory=list)
    rejected_hits: list[RadarRejectedHit] = Field(default_factory=list)
    tables_touched_by_evidence_import: list[str] = Field(default_factory=list)
    commit_report: SocialImportCommitReport | None = None

    def to_run_summary_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "provider": self.provider,
            "skip_reason": self.skip_reason,
            "reference_year": self.reference_year,
            "admission_type": self.admission_type,
            "scanned_schools_count": self.scanned_schools_count,
            "scanned_schools": [item.model_dump(mode="json") for item in self.scanned_schools],
            "search_results_count": self.search_results_count,
            "converted_posts_count": self.converted_posts_count,
            "inserted_total_count": self.inserted_total_count,
            "inserted_valid_count": self.inserted_valid_count,
            "duplicate_skipped_count": self.duplicate_skipped_count,
            "intercepted_count": self.intercepted_count,
            "intercepted_no_url_count": self.intercepted_no_url_count,
            "intercepted_breakdown": dict(self.intercepted_breakdown),
            "promoted_to_b_high_schools": list(self.promoted_to_b_high_schools),
            "promoted_to_b_high_details": list(self.promoted_to_b_high_details),
            "red_alert_schools": list(self.red_alert_schools),
            "school_errors_count": len(self.school_errors),
            "school_errors": [item.model_dump(mode="json") for item in self.school_errors],
            "rejected_hits_count": len(self.rejected_hits),
            "tables_touched_by_evidence_import": list(self.tables_touched_by_evidence_import),
        }

    def format_summary_message(self) -> str:
        if self.status == "skipped_unconfigured":
            return f"公开搜索雷达跳过（未配置）：{self.skip_reason or '未配置公开搜索 API Key'}"
        promoted_text = "、".join(self.promoted_to_b_high_schools) if self.promoted_to_b_high_schools else "无"
        base = (
            f"公开搜索雷达（{self.provider}）：扫描 {self.scanned_schools_count} 校，"
            f"检索结果 {self.search_results_count} 条，入库有效证据 {self.inserted_valid_count} 条，"
            f"重复跳过 {self.duplicate_skipped_count} 条，拦截 {self.intercepted_count} 条，"
            f"C→B 晋升 {len(self.promoted_to_b_high_schools)} 校（{promoted_text}）"
        )
        if self.school_errors:
            base += f"，单校检索异常 {len(self.school_errors)} 校"
        return base + "。"


# ---------------------------------------------------------------------------
# Date / URL / Platform / Content Helpers
# ---------------------------------------------------------------------------


def _parse_optional_datetime(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def is_public_http_url(raw_url: str | None) -> bool:
    """Validate that a search hit carries a real, non-local HTTP(S) URL within length bounds."""
    if not raw_url or not isinstance(raw_url, str):
        return False
    stripped = raw_url.strip()
    if (
        not stripped
        or len(stripped) > MAX_PUBLIC_SOURCE_URL_LENGTH
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in stripped)
    ):
        return False
    if not is_valid_http_url(stripped):
        return False
    parsed = urlsplit(stripped)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not host
        or ".." in host
        or host.startswith(".")
        or host in {"localhost", "localhost.localdomain"}
        or host.endswith(".local")
    ):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    else:
        # Hostname (not an IP literal); require at least one dot for a public domain.
        if "." not in host:
            return False
    return len(canonicalize_source_url(stripped)) <= MAX_PUBLIC_SOURCE_URL_LENGTH


def canonicalize_source_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


def detect_source_platform(url: str, site_name: str | None = None) -> str:
    """Map a public URL (and optional site name) to NextPath's normalized platform identifier."""
    host = (urlsplit(url).hostname or "").strip().lower()
    if host.endswith("mp.weixin.qq.com") or host.endswith("weixin.qq.com"):
        return "wechat_mp"
    if host == "zhihu.com" or host.endswith(".zhihu.com"):
        return "zhihu"
    if host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com") or host.endswith("xhslink.com"):
        return "xiaohongshu"
    if host == "douyin.com" or host.endswith(".douyin.com") or host.endswith("iesdouyin.com"):
        return "douyin"
    if host == "weibo.com" or host.endswith(".weibo.com") or host == "weibo.cn" or host.endswith(".weibo.cn"):
        return "weibo"
    if host.endswith("baijiahao.baidu.com"):
        return "baijiahao"
    if host == "toutiao.com" or host.endswith(".toutiao.com"):
        return "toutiao"
    if host == "edu.xa.gov.cn" or host.endswith(".edu.xa.gov.cn") or host == "xa.gov.cn" or host.endswith(".xa.gov.cn"):
        return "xian_edu_official"

    label = (site_name or "").strip().lower()
    if "微信公众号" in label or "微信公众平台" in label:
        return "wechat_mp"
    if "知乎" in label:
        return "zhihu"
    if "小红书" in label:
        return "xiaohongshu"
    if "抖音" in label:
        return "douyin"
    if "百家号" in label:
        return "baijiahao"
    if "今日头条" in label:
        return "toutiao"
    return "web_public"


def _default_author_type_for_platform(platform: str) -> AuthorType:
    if platform == "xian_edu_official":
        return AuthorType.OFFICIAL
    if platform in {"zhihu", "xiaohongshu", "douyin", "weibo"}:
        return AuthorType.PARENT_STUDENT
    if platform in {"wechat_mp", "baijiahao", "toutiao", "web_public"}:
        return AuthorType.MEDIA_VERTICAL
    return AuthorType.UNKNOWN


_BODY_HAS_YEAR_RE = re.compile(r"(?<!\d)20[12]\d(?!\d)")
_BODY_HAS_SCORE_RE = re.compile(r"(?<!\d)[3-7]\d{2}(?:\.\d{1,2})?(?!\d)")
_BODY_HAS_SCHOOL_RE = re.compile(r"(?:中学|高中|附中|学校|铁一|西工大|交大附|高新一|师大附|西高)")


def compose_hit_content_text(hit: PublicSearchHit, *, target_school_name: str | None = None) -> str:
    """Combine search title, body content, and snippet without causing duplicate title-only mentions."""
    body_parts: list[str] = []
    for raw in (hit.content, hit.snippet):
        text = (raw or "").strip()
        if not text:
            continue
        if any(text in existing for existing in body_parts):
            continue
        body_parts.append(text)
    body = "\n".join(body_parts).strip()
    title = (hit.title or "").strip()

    if not body:
        return title[:18000]
    if not title or title in body:
        return body[:18000]

    # Prepend title when title itself carries a score OR when the body lacks year/score/school context
    # (e.g. title holds the school name/year while snippet holds only the numeric cutoff).
    title_has_score = bool(_BODY_HAS_SCORE_RE.search(title))
    body_has_year = bool(_BODY_HAS_YEAR_RE.search(body))
    body_has_score = bool(_BODY_HAS_SCORE_RE.search(body))
    body_has_school = bool(_BODY_HAS_SCHOOL_RE.search(body)) or bool(
        target_school_name and target_school_name in body
    )
    if title_has_score or not (body_has_year and body_has_score and body_has_school):
        return f"{title}\n{body}"[:18000]
    return body[:18000]


def convert_hit_to_social_post(
    hit: PublicSearchHit,
    *,
    provider: str,
    query: str,
    school_item: dict[str, Any],
) -> tuple[SocialPostInput | None, RadarRejectedHit | None]:
    """Convert a search hit to `SocialPostInput`, strictly rejecting missing/invalid/overlong URLs."""
    school_name = str(school_item.get("school_name") or "")
    raw_url = hit.url if isinstance(hit.url, str) else None
    stripped_url = raw_url.strip() if raw_url else ""
    if stripped_url and len(stripped_url) > MAX_PUBLIC_SOURCE_URL_LENGTH:
        return None, RadarRejectedHit(
            school_name=school_name,
            query=query,
            url=stripped_url[:200],
            title=(hit.title or "")[:160],
            reason_code="rejected_url_too_long",
            reason_detail=(
                f"搜索结果 URL 长度 {len(stripped_url)} 超过上限 {MAX_PUBLIC_SOURCE_URL_LENGTH} 字符，"
                "已自动拦截跳过，不中断批次。"
            ),
        )
    if not is_public_http_url(raw_url):
        return None, RadarRejectedHit(
            school_name=school_name,
            query=query,
            url=stripped_url[:200] if stripped_url else None,
            title=(hit.title or "")[:160],
            reason_code="rejected_missing_url",
            reason_detail="搜索结果缺少合法公开 HTTP(S) 原始 URL，严禁将无链接摘要混充有效证据源。",
        )

    assert raw_url is not None
    canonical_url = canonicalize_source_url(raw_url)
    if len(canonical_url) > MAX_PUBLIC_SOURCE_URL_LENGTH:
        return None, RadarRejectedHit(
            school_name=school_name,
            query=query,
            url=canonical_url[:200],
            title=(hit.title or "")[:160],
            reason_code="rejected_url_too_long",
            reason_detail=(
                f"规范化后 URL 长度 {len(canonical_url)} 超过上限 {MAX_PUBLIC_SOURCE_URL_LENGTH} 字符，"
                "已自动拦截跳过，不中断批次。"
            ),
        )
    content_text = compose_hit_content_text(hit, target_school_name=school_name)
    if not content_text:
        return None, RadarRejectedHit(
            school_name=school_name,
            query=query,
            url=canonical_url,
            title=(hit.title or "")[:160],
            reason_code="rejected_empty_content",
            reason_detail="搜索结果正文与摘要为空，已自动拦截。",
        )

    platform = detect_source_platform(canonical_url, site_name=hit.site_name)
    post_id = f"radar-{hashlib.sha1(canonical_url.encode('utf-8')).hexdigest()[:16]}"
    author_handle = (hit.author_handle or hit.site_name or urlsplit(canonical_url).hostname or "")[:128] or None

    try:
        post = SocialPostInput(
            post_id=post_id,
            source_platform=platform,
            source_url=canonical_url,
            author_handle=author_handle,
            author_type=_default_author_type_for_platform(platform),
            has_primary_artifact=bool(hit.has_primary_artifact),
            publish_time=hit.published_at,
            retrieval_channel="search_engine_snippet",
            is_ai_summary_without_source=False,
            content_text=content_text,
            extra_metadata={
                "radar_provider": provider,
                "radar_query": query,
                "target_school_id": school_item.get("school_id"),
                "target_school_code": school_item.get("school_code") or "",
                "target_school_name": school_name,
                "title": (hit.title or "")[:240],
                "site_name": hit.site_name,
            },
        )
    except Exception as exc:
        return None, RadarRejectedHit(
            school_name=school_name,
            query=query,
            url=canonical_url[:200],
            title=(hit.title or "")[:160],
            reason_code="rejected_invalid_hit",
            reason_detail=f"搜索结果转换为 SocialPostInput 校验失败（{type(exc).__name__}），已跳过：{str(exc)[:200]}",
        )
    return post, None


# ---------------------------------------------------------------------------
# Pluggable Search API Adapters (Bocha / Tavily / Serper)
# ---------------------------------------------------------------------------


class BochaSearchClient:
    """Adapter for Bocha Web Search API (https://api.bochaai.com/v1/web-search)."""

    provider_name = "bocha"

    def __init__(
        self,
        api_key: str,
        *,
        endpoint: str = BOCHA_SEARCH_ENDPOINT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        timeout_seconds: float = 20.0,
    ) -> list[PublicSearchHit]:
        payload = {
            "query": query,
            "summary": True,
            "freshness": "oneYear",
            "count": max(1, min(20, int(max_results))),
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=timeout_seconds, transport=self._transport) as client:
            resp = await client.post(self.endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            body = resp.json()

        if not isinstance(body, dict):
            return []
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        web_pages = data.get("webPages") if isinstance(data.get("webPages"), dict) else {}
        raw_items = web_pages.get("value") if isinstance(web_pages.get("value"), list) else []

        hits: list[PublicSearchHit] = []
        for item in raw_items[:max_results]:
            if not isinstance(item, dict):
                continue
            hits.append(
                PublicSearchHit(
                    title=str(item.get("name") or item.get("title") or "").strip(),
                    url=str(item.get("url")).strip() if item.get("url") else None,
                    snippet=str(item.get("snippet") or "").strip(),
                    content=str(item.get("summary") or "").strip() or None,
                    site_name=str(item.get("siteName") or "").strip() or None,
                    published_at=_parse_optional_datetime(
                        item.get("datePublished") or item.get("dateLastCrawled")
                    ),
                    provider=self.provider_name,
                    raw_item=item,
                )
            )
        return hits


class TavilySearchClient:
    """Adapter for Tavily Search API (https://api.tavily.com/search)."""

    provider_name = "tavily"

    def __init__(
        self,
        api_key: str,
        *,
        endpoint: str = TAVILY_SEARCH_ENDPOINT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        timeout_seconds: float = 20.0,
    ) -> list[PublicSearchHit]:
        payload = {
            "api_key": self.api_key,
            "query": query,
            "search_depth": "advanced",
            "include_raw_content": True,
            "max_results": max(1, min(20, int(max_results))),
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=timeout_seconds, transport=self._transport) as client:
            resp = await client.post(self.endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            body = resp.json()

        if not isinstance(body, dict):
            return []
        raw_items = body.get("results") if isinstance(body.get("results"), list) else []

        hits: list[PublicSearchHit] = []
        for item in raw_items[:max_results]:
            if not isinstance(item, dict):
                continue
            raw_content = item.get("raw_content")
            content_text = item.get("content")
            hits.append(
                PublicSearchHit(
                    title=str(item.get("title") or "").strip(),
                    url=str(item.get("url")).strip() if item.get("url") else None,
                    snippet=str(content_text or "").strip(),
                    content=str(raw_content or content_text or "").strip() or None,
                    published_at=_parse_optional_datetime(item.get("published_date")),
                    provider=self.provider_name,
                    raw_item=item,
                )
            )
        return hits


class SerperSearchClient:
    """Adapter for Serper.dev Google Search API (https://google.serper.dev/search)."""

    provider_name = "serper"

    def __init__(
        self,
        api_key: str,
        *,
        endpoint: str = SERPER_SEARCH_ENDPOINT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        timeout_seconds: float = 20.0,
    ) -> list[PublicSearchHit]:
        payload = {
            "q": query,
            "gl": "cn",
            "hl": "zh-cn",
            "num": max(1, min(20, int(max_results))),
        }
        headers = {
            "X-API-KEY": self.api_key,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=timeout_seconds, transport=self._transport) as client:
            resp = await client.post(self.endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            body = resp.json()

        if not isinstance(body, dict):
            return []
        raw_items = body.get("organic") if isinstance(body.get("organic"), list) else []

        hits: list[PublicSearchHit] = []
        for item in raw_items[:max_results]:
            if not isinstance(item, dict):
                continue
            hits.append(
                PublicSearchHit(
                    title=str(item.get("title") or "").strip(),
                    url=str(item.get("link") or item.get("url") or "").strip() or None,
                    snippet=str(item.get("snippet") or "").strip(),
                    content=None,
                    published_at=_parse_optional_datetime(item.get("date")),
                    provider=self.provider_name,
                    raw_item=item,
                )
            )
        return hits


def build_public_search_client(
    config: PublicSearchRadarConfig,
) -> tuple[PublicSearchClient | None, str | None]:
    """Instantiate a configured search API client, or return (None, skip_reason) when unconfigured."""
    provider = (config.provider or "disabled").strip().lower()
    if provider in ("", "disabled", "none", "off"):
        return None, "PUBLIC_SEARCH_PROVIDER=disabled（公开搜索雷达未启用，已安全跳过）"
    if provider not in SUPPORTED_PUBLIC_SEARCH_PROVIDERS:
        return None, f"不支持的公开搜索服务商：{provider}（仅支持 bocha / tavily / serper）"
    api_key = (config.api_key or "").strip()
    if not api_key:
        return None, f"已选择公开搜索服务商 {provider}，但未配置 PUBLIC_SEARCH_API_KEY，已安全跳过"

    if provider == "bocha":
        return BochaSearchClient(api_key), None
    if provider == "tavily":
        return TavilySearchClient(api_key), None
    return SerperSearchClient(api_key), None


# ---------------------------------------------------------------------------
# Gap School Prioritization & Query Builder
# ---------------------------------------------------------------------------


def _radar_priority_bucket(item: dict[str, Any]) -> tuple[int, str]:
    """Classify a gap_radar school into the P3-A targeting order:
      0: no_2026_evidence (零 2026 证据校)
      1: single_source    (仅单源校)
      2: severe_conflict  (严重冲突/异常/离群校)
      3: needs_l2         (需补 L2 / 未达 B_high 门槛校)
    """
    gap_types = set(item.get("gap_types") or [])
    conflict_status = str(item.get("conflict_status") or "")
    effective_status = str(item.get("effective_status") or "")
    failed_checks = item.get("failed_checks") or []

    if "no_2026_evidence" in gap_types:
        return 0, "no_2026_evidence"
    if "single_source" in gap_types:
        return 1, "single_source"
    if (
        conflict_status in _SEVERE_CONFLICT_STATUSES
        or effective_status == EffectiveStatus.FROZEN_ANOMALY.value
        or bool(failed_checks)
        or "conflict_or_outlier" in gap_types
    ):
        return 2, "severe_conflict"
    return 3, "needs_l2"


def select_priority_gap_schools(
    gap_items: Sequence[dict[str, Any]],
    *,
    max_schools: int,
) -> list[dict[str, Any]]:
    """Select the highest-priority non-healthy gap schools for public search scanning."""
    candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for item in gap_items:
        if item.get("primary_gap_type") == "healthy" or item.get("priority_level") == "OK":
            continue
        bucket_rank, bucket_name = _radar_priority_bucket(item)
        enriched = dict(item)
        enriched["_radar_bucket"] = bucket_name
        sort_key = (
            bucket_rank,
            -int(item.get("priority_score") or 0),
            0 if item.get("batch") == "第一批次" else 1,
            float(item.get("effective_independent_samples") or 0.0),
            str(item.get("school_code") or ""),
            str(item.get("school_name") or ""),
        )
        candidates.append((sort_key, enriched))

    candidates.sort(key=lambda pair: pair[0])
    return [item for _, item in candidates[: max(0, int(max_schools))]]


def build_school_search_query(school_item: dict[str, Any]) -> str:
    """Build a standardized Xi'an 2026 640-point admission cutoff search query."""
    year = int(school_item.get("reference_year") or 2026)
    school_name = str(school_item.get("school_name") or "").strip()
    campus = str(school_item.get("campus") or "").strip()
    admission_type = str(school_item.get("admission_type") or AdmissionType.GENERAL.value).strip()
    full_mark = int(round(resolve_full_mark_for_year(year, "西安")))

    school_label = school_name
    if campus and campus != "本部" and campus not in school_name:
        school_label = f"{school_name} {campus}"

    return f"西安 {year}年中考 {school_label} {admission_type}分数线 录取线 {full_mark}分制"


_SAFE_JOB_OVERRIDE_KEYS = frozenset(
    {
        "timeout_seconds",
        "max_schools_per_run",
        "max_results_per_school",
        "reference_year",
        "admission_type",
        "district",
        "extract_mode",
    }
)


def parse_job_radar_overrides(extraction_hint: str | None) -> dict[str, Any]:
    """Parse safe operational JSON overrides from CollectionJob.extraction_hint.

    Never allows DB-stored extraction_hint to override credentials (`api_key`) or provider.
    Invalid types or out-of-range values are safely ignored rather than failing the job.
    """
    if not extraction_hint or not extraction_hint.strip().startswith("{"):
        return {}
    try:
        parsed = json.loads(extraction_hint)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    safe: dict[str, Any] = {}
    for key in _SAFE_JOB_OVERRIDE_KEYS:
        if key not in parsed or parsed[key] is None:
            continue
        val = parsed[key]
        if key == "timeout_seconds":
            if isinstance(val, (int, float)) and 1 <= float(val) <= 300:
                safe[key] = float(val)
        elif key == "max_schools_per_run":
            if isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 116:
                safe[key] = val
        elif key == "max_results_per_school":
            if isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 20:
                safe[key] = val
        elif key == "reference_year":
            if isinstance(val, int) and not isinstance(val, bool) and 2020 <= val <= 2035:
                safe[key] = val
        elif key == "extract_mode":
            if isinstance(val, str) and val.strip().lower() in ("llm", "rule"):
                safe[key] = val.strip().lower()
        elif key in ("admission_type", "district"):
            if isinstance(val, str) and val.strip():
                safe[key] = val.strip()
    return safe


# ---------------------------------------------------------------------------
# Core Radar Runner
# ---------------------------------------------------------------------------


async def run_public_search_radar(
    session: AsyncSession,
    *,
    config: PublicSearchRadarConfig | None = None,
    search_client: PublicSearchClient | None = None,
    llm_client: LlmClientFn | None = None,
    resolver: XianSchoolResolver | None = None,
    repo_root: Path | None = None,
    commit: bool = True,
) -> PublicSearchRadarReport:
    """Execute one public_search_radar pass over highest-priority gap schools.

    Strictly delegates all admission evidence writes to P2-3 `commit_social_import`,
    touching ONLY `raw_admission_evidence` and `calibrated_admission_fact`.
    """
    active_config = config or PublicSearchRadarConfig.from_settings()

    if search_client is None:
        resolved_client, skip_reason = build_public_search_client(active_config)
        if resolved_client is None:
            return PublicSearchRadarReport(
                status="skipped_unconfigured",
                provider=(active_config.provider or "disabled").strip().lower(),
                skip_reason=skip_reason,
                reference_year=active_config.reference_year,
                admission_type=active_config.admission_type,
            )
        active_client = resolved_client
    else:
        active_client = search_client

    provider_label = getattr(active_client, "provider_name", None) or active_config.provider or "custom"

    # 1. Read high-priority gap schools from /ops/ gap_radar (strictly read-only).
    radar_data = await EvidenceCalibrationOpsService(session).gap_radar(
        district=active_config.district,
        admission_type=active_config.admission_type,
        reference_year=active_config.reference_year,
    )
    selected_schools = select_priority_gap_schools(
        radar_data.get("items") or [],
        max_schools=active_config.max_schools_per_run,
    )

    if not selected_schools:
        return PublicSearchRadarReport(
            status="unchanged",
            provider=provider_label,
            reference_year=active_config.reference_year,
            admission_type=active_config.admission_type,
            scanned_schools_count=0,
        )

    # 2. Query search API per school with strict per-school fault isolation.
    scanned_records: list[RadarScannedSchool] = []
    school_errors: list[RadarSchoolError] = []
    rejected_hits: list[RadarRejectedHit] = []
    social_posts: list[SocialPostInput] = []
    seen_canonical_urls: set[str] = set()
    total_search_results = 0

    for school in selected_schools:
        query = build_school_search_query(school)
        school_record = RadarScannedSchool(
            school_id=school.get("school_id"),
            school_code=str(school.get("school_code") or ""),
            school_name=str(school.get("school_name") or ""),
            campus=str(school.get("campus") or "本部"),
            district=str(school.get("district") or ""),
            batch=str(school.get("batch") or ""),
            primary_gap_type=str(school.get("primary_gap_type") or ""),
            radar_bucket=str(school.get("_radar_bucket") or ""),
            priority_level=str(school.get("priority_level") or ""),
            priority_score=int(school.get("priority_score") or 0),
            query=query,
        )

        try:
            hits = await active_client.search(
                query,
                max_results=active_config.max_results_per_school,
                timeout_seconds=active_config.timeout_seconds,
            )
            hit_list = list(hits or [])[: active_config.max_results_per_school]
        except Exception as exc:
            err_msg = str(exc).strip() or type(exc).__name__
            school_record.error = f"{type(exc).__name__}: {err_msg[:260]}"
            school_errors.append(
                RadarSchoolError(
                    school_id=school_record.school_id,
                    school_code=school_record.school_code,
                    school_name=school_record.school_name,
                    query=query,
                    error_type=type(exc).__name__,
                    error_message=err_msg[:300],
                )
            )
            scanned_records.append(school_record)
            continue

        school_record.result_count = len(hit_list)
        total_search_results += len(hit_list)

        for hit in hit_list:
            try:
                normalized_hit = (
                    hit if isinstance(hit, PublicSearchHit) else PublicSearchHit.model_validate(hit)
                )
                post, rejected = convert_hit_to_social_post(
                    normalized_hit,
                    provider=provider_label,
                    query=query,
                    school_item=school,
                )
            except Exception as exc:
                rejected_hits.append(
                    RadarRejectedHit(
                        school_name=school_record.school_name,
                        query=query,
                        url=None,
                        title="",
                        reason_code="rejected_invalid_hit",
                        reason_detail=f"单条搜索结果畸形（{type(exc).__name__}），已跳过：{str(exc)[:200]}",
                    )
                )
                continue
            if rejected is not None:
                rejected_hits.append(rejected)
                continue
            assert post is not None and post.source_url is not None
            if post.source_url in seen_canonical_urls:
                continue
            seen_canonical_urls.add(post.source_url)
            social_posts.append(post)
            school_record.accepted_post_count += 1

        scanned_records.append(school_record)

    # 3. Hand off valid URL-backed SocialPostInput batch to P2-3 commit_social_import.
    commit_report: SocialImportCommitReport | None = None
    if social_posts:
        commit_report = await commit_social_import(
            session,
            social_posts,
            mode=active_config.extract_mode,
            llm_client=llm_client,
            resolver=resolver,
            repo_root=repo_root,
            commit=commit,
        )

    # 4. Aggregate interception, ingestion, and C->B promotion statistics.
    no_url_count = sum(1 for item in rejected_hits if item.reason_code == "rejected_missing_url")
    url_too_long_count = sum(1 for item in rejected_hits if item.reason_code == "rejected_url_too_long")
    empty_content_count = sum(1 for item in rejected_hits if item.reason_code == "rejected_empty_content")
    invalid_hit_count = sum(1 for item in rejected_hits if item.reason_code == "rejected_invalid_hit")

    breakdown: dict[str, int] = {
        "missing_or_invalid_url": no_url_count,
        "url_too_long": url_too_long_count,
        "empty_content": empty_content_count,
        "invalid_hit": invalid_hit_count,
        "rejected_incomplete": 0,
        "rejected_cross_region": 0,
        "rejected_ambiguous": 0,
        "rejected_hallucination": 0,
        "rejected_other": 0,
        "ai_summary_without_source_l4": 0,
        "marketing_downweighted": 0,
        "outlier_excluded_after_recalc": 0,
    }
    if commit_report is not None:
        ic = commit_report.interception_stats
        breakdown["rejected_incomplete"] = ic.rejected_incomplete
        breakdown["rejected_cross_region"] = ic.rejected_cross_region
        breakdown["rejected_ambiguous"] = ic.rejected_ambiguous
        breakdown["rejected_hallucination"] = ic.rejected_hallucination
        breakdown["rejected_other"] = ic.rejected_other
        breakdown["ai_summary_without_source_l4"] = ic.ai_summary_without_source_l4
        breakdown["marketing_downweighted"] = ic.marketing_downweighted
        breakdown["outlier_excluded_after_recalc"] = ic.outlier_excluded_after_recalc

    intercepted_total = (
        no_url_count
        + url_too_long_count
        + empty_content_count
        + invalid_hit_count
        + breakdown["rejected_incomplete"]
        + breakdown["rejected_cross_region"]
        + breakdown["rejected_ambiguous"]
        + breakdown["rejected_hallucination"]
        + breakdown["rejected_other"]
        + breakdown["ai_summary_without_source_l4"]
        + breakdown["marketing_downweighted"]
    )

    promoted_details: list[dict[str, Any]] = []
    promoted_names: list[str] = []
    red_alert_names: list[str] = []
    if commit_report is not None:
        for diff in commit_report.promoted_to_b_high_schools:
            promoted_names.append(diff.school_name)
            promoted_details.append(
                {
                    "school_code": diff.school_code,
                    "school_name": diff.school_name,
                    "campus": diff.campus,
                    "before_confidence_grade": diff.before_confidence_grade,
                    "after_confidence_grade": diff.after_confidence_grade,
                    "safety_anchor_unlocked": diff.safety_anchor_unlocked,
                    "after_interval": diff.after_interval,
                }
            )
        red_alert_names = [diff.school_name for diff in commit_report.red_alert_schools]

    inserted_total = commit_report.inserted_total_count if commit_report is not None else 0
    inserted_valid = commit_report.inserted_valid_count if commit_report is not None else 0
    duplicate_skipped = commit_report.duplicate_skipped_count if commit_report is not None else 0
    tables_touched = list(commit_report.tables_touched) if commit_report is not None else []

    all_failed = len(school_errors) == len(selected_schools) and len(selected_schools) > 0
    if all_failed:
        status: Literal["skipped_unconfigured", "succeeded", "unchanged", "partial_failed", "failed"] = "failed"
    elif school_errors:
        status = "partial_failed"
    elif inserted_total > 0:
        status = "succeeded"
    else:
        status = "unchanged"

    return PublicSearchRadarReport(
        status=status,
        provider=provider_label,
        reference_year=active_config.reference_year,
        admission_type=active_config.admission_type,
        scanned_schools_count=len(selected_schools),
        scanned_schools=scanned_records,
        search_results_count=total_search_results,
        converted_posts_count=len(social_posts),
        inserted_total_count=inserted_total,
        inserted_valid_count=inserted_valid,
        duplicate_skipped_count=duplicate_skipped,
        intercepted_count=intercepted_total,
        intercepted_no_url_count=no_url_count,
        intercepted_breakdown=breakdown,
        promoted_to_b_high_schools=promoted_names,
        promoted_to_b_high_details=promoted_details,
        red_alert_schools=red_alert_names,
        school_errors=school_errors,
        rejected_hits=rejected_hits,
        tables_touched_by_evidence_import=tables_touched,
        commit_report=commit_report,
    )
