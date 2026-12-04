#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""
程序作用 (Purpose):
    `study-paper` Skill 的论文元信息解析、合法开放获取 (OA) PDF 下载与关键相关文献检索脚本
    （纯 Python 标准库，零外部依赖，自带跨进程文件锁限流与退避重试）。
    支持本地 PDF、arXiv 链接/编号、DOI、OpenAlex ID 或论文标题五种输入，提供以下子命令：
    1. `resolve`: 将任意输入解析为标准化的论文元信息列表（标题、作者、年份、摘要、引用量、ID、候选 PDF 链接）。
    2. `fetch-pdf`: 校验本地 PDF 或依次从合法开放渠道下载原文 PDF（arXiv、OpenAlex OA、Europe PMC、
       Unpaywall、OpenAlex Content API、Crossref PDF 链接）；严禁任何影子库或非 OA 抓取。若全部合法渠道均拿不到正文，
       明确返回 `status: "pdf_unavailable"` 提示必须向用户索要 PDF。
    3. `related`: 基于 OpenAlex 的 `referenced_works`（优先）或 `related_works`/关键词检索，一次性批量拉取
       该论文最关键的前人基础/相关文献（用于初轮背景讲解）。

程序如何运行 (How to Run):
    推荐使用 `uv run`（也兼容 `python3`）调用，结果统一输出到 `--output` JSON 文件：
    - `uv run scripts/paper_fetch.py resolve --query "2402.03300" --limit 5 --output <out.json>`
    - `uv run scripts/paper_fetch.py fetch-pdf --query "2402.03300" --download-dir ./.study-paper/cache [--copy-local] --output <out.json>`
    - `uv run scripts/paper_fetch.py related --query "2402.03300" --limit 8 --output <out.json>`

程序的输入和输出 (Inputs & Outputs):
    - 输入：`--query`（本地 PDF 路径、arXiv URL/ID、DOI、OpenAlex ID 或论文标题）；`resolve` 和 `related`
      强制要求传入 `--limit` 以防静默截断；`fetch-pdf` 要求传入 `--download-dir`。
    - 输出：向 `--output` 写入格式化 JSON 文件；标准输出仅打印简短状态；请求重试日志输出到标准错误 (`stderr`)。

注意事项 (Caveats):
    - 自动读取环境变量或 `~/.env` 中的可选配置 `OPENALEX_API_KEY` 与 `USER_EMAIL`（均非必需；若 `~/.env` 不存在或
      受沙箱限制不可读，脚本会自动静默跳过而不报错）。
    - 严格遵守官方速率限制：arXiv 强制单连接且 >=3 秒/次；OpenAlex <=5 req/s；Crossref 无邮箱 1 req/s、
      提供 `USER_EMAIL` 进入 Polite Pool 为 ~2.8 req/s (0.35s 间隔)；所有下载的 PDF 均检查 `%PDF-` 文件头，
      HTML 付费墙或空文件会被自动删除并标记失败。
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import Any, Iterator
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
import xml.etree.ElementTree as ET

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]


PDF_MAGIC = b"%PDF-"
PDF_HEADER_SEARCH_BYTES = 1024
HTML_MARKERS = (b"<!doctype html", b"<html", b"<head", b"<body")

ARXIV_API_URL = "https://export.arxiv.org/api/query?"
OPENALEX_BASE_URL = "https://api.openalex.org"
OPENALEX_CONTENT_URL = "https://content.openalex.org/works"
CROSSREF_BASE_URL = "https://api.crossref.org/works"
UNPAYWALL_BASE_URL = "https://api.unpaywall.org/v2"
EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

MAX_HTTP_RETRIES = 3
DEFAULT_TIMEOUT_SEC = 30.0


class RateLimitError(Exception):
    """Raised when an API returns HTTP 429 after retries or plan limits."""


class HttpRequestError(Exception):
    """Raised on non-retriable HTTP or network errors."""


def load_optional_env() -> dict[str, str]:
    """Loads optional `OPENALEX_API_KEY` and `USER_EMAIL` from env or `~/.env` safely."""
    env_vals: dict[str, str] = {}
    for key in ("OPENALEX_API_KEY", "USER_EMAIL"):
        if os.environ.get(key):
            env_vals[key] = os.environ[key].strip()

    dotenv_path = Path("~/.env").expanduser()
    try:
        if dotenv_path.is_file():
            for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k in ("OPENALEX_API_KEY", "USER_EMAIL") and k not in env_vals and v:
                    env_vals[k] = v
    except OSError:
        # Sandboxed or restricted home directory: continue gracefully without ~/.env
        pass
    return env_vals


def get_service_interval(service: str, env_vals: dict[str, str]) -> float:
    """Returns documented minimum seconds between requests per service."""
    if service == "arxiv":
        return 3.0
    if service == "openalex":
        return 0.2
    if service == "crossref":
        return 0.35 if env_vals.get("USER_EMAIL") else 1.0
    return 1.0


class FileLockRateLimiter:
    """Cross-process file-lock rate limiter using `time.monotonic()`."""

    def __init__(self, lock_dir: Path | None = None) -> None:
        self.lock_dir = lock_dir or Path(tempfile.gettempdir())

    @contextmanager
    def _locked_file(self, service: str) -> Iterator[Any]:
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.lock_dir / f"study_paper_rl_{service}.lock"
        fh = open(lock_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield fh
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally:
                fh.close()

    @contextmanager
    def acquire(self, service: str, min_interval: float, hold_during_call: bool = False) -> Iterator[None]:
        """Waits until `min_interval` has elapsed since last request for `service`."""
        with self._locked_file(service) as fh:
            fh.seek(0)
            raw = fh.read().strip()
            now = time.monotonic()
            if raw:
                try:
                    last_ts = float(raw)
                except ValueError:
                    last_ts = 0.0
                # Handle system reboot where monotonic clock reset below stored timestamp
                if last_ts <= now:
                    elapsed = now - last_ts
                    if elapsed < min_interval:
                        time.sleep(min_interval - elapsed)
            stamp = time.monotonic()
            fh.seek(0)
            fh.truncate()
            fh.write(f"{stamp:.6f}")
            fh.flush()
            if hold_during_call:
                try:
                    yield
                finally:
                    # Update completion time so arXiv sees >=3s gap with single connection
                    done_stamp = time.monotonic()
                    fh.seek(0)
                    fh.truncate()
                    fh.write(f"{done_stamp:.6f}")
                    fh.flush()
                return
        yield


_LIMITER = FileLockRateLimiter()


def build_user_agent(env_vals: dict[str, str]) -> str:
    email = env_vals.get("USER_EMAIL")
    if email:
        return f"study-paper-skill/1.0 (mailto:{email})"
    return "study-paper-skill/1.0 (https://github.com/study-paper/skill)"


def http_get_bytes(
    url: str,
    service: str,
    env_vals: dict[str, str],
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> tuple[bytes, dict[str, str], str]:
    """Performs rate-limited GET with 429/5xx exponential backoff and clear errors."""
    min_interval = get_service_interval(service, env_vals)
    rate_desc = f"{1.0 / min_interval:.2f} req/s (interval={min_interval:.2f}s)"
    req_headers = {"User-Agent": build_user_agent(env_vals)}
    if headers:
        req_headers.update(headers)

    hold_lock = service == "arxiv"
    backoff = 1.0

    for attempt in range(1, MAX_HTTP_RETRIES + 1):
        with _LIMITER.acquire(service, min_interval, hold_during_call=hold_lock):
            req = urllib_request.Request(url, headers=req_headers, method="GET")
            try:
                with urllib_request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read()
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    return data, resp_headers, resp.geturl()
            except urllib_error.HTTPError as exc:
                body_bytes = b""
                try:
                    body_bytes = exc.read(1024)
                except Exception:
                    pass
                body_preview = body_bytes.decode("utf-8", errors="replace").strip()[:500]
                code = exc.code

                if code == 429:
                    if "plan upgrade required" in body_preview.lower():
                        raise RateLimitError(
                            f"HTTP 429 Plan upgrade required for {url} (rate_limit={rate_desc}): {body_preview}"
                        ) from exc
                    if attempt < MAX_HTTP_RETRIES:
                        retry_after = exc.headers.get("Retry-After") if exc.headers else None
                        try:
                            wait_sec = float(retry_after) if retry_after else float(2 ** attempt)
                        except ValueError:
                            wait_sec = float(2 ** attempt)
                        wait_sec = min(wait_sec, 15.0)
                        print(
                            f"[{service}] HTTP 429 on {url}; retrying in {wait_sec:.1f}s "
                            f"(attempt {attempt}/{MAX_HTTP_RETRIES})",
                            file=sys.stderr,
                        )
                        time.sleep(wait_sec)
                        continue
                    raise RateLimitError(
                        f"HTTP 429 rate limit exceeded for {url} (rate_limit={rate_desc}): {body_preview}"
                    ) from exc

                if 500 <= code < 600 and attempt < MAX_HTTP_RETRIES:
                    print(
                        f"[{service}] HTTP {code} on {url}; retrying in {backoff:.1f}s "
                        f"(attempt {attempt}/{MAX_HTTP_RETRIES})",
                        file=sys.stderr,
                    )
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue

                raise HttpRequestError(
                    f"HTTP {code} for {url} (rate_limit={rate_desc}): {body_preview or exc.reason}"
                ) from exc
            except urllib_error.URLError as exc:
                if attempt < MAX_HTTP_RETRIES:
                    print(
                        f"[{service}] Network error on {url}: {exc.reason}; retrying in {backoff:.1f}s "
                        f"(attempt {attempt}/{MAX_HTTP_RETRIES})",
                        file=sys.stderr,
                    )
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                raise HttpRequestError(
                    f"Network error for {url} (rate_limit={rate_desc}): {exc.reason}"
                ) from exc

    raise HttpRequestError(f"Exhausted retries for {url}")


def detect_input_kind(query: str) -> tuple[str, str]:
    """Classifies user query into `(kind, normalized_value)`."""
    raw = query.strip()
    if not raw:
        raise ValueError("Query cannot be empty.")

    expanded = Path(raw).expanduser()
    if expanded.exists() and expanded.is_file():
        return "local_pdf", str(expanded.resolve())
    if raw.lower().endswith(".pdf") and (
        raw.startswith(("/", "./", "../", "~")) or os.sep in raw
    ):
        return "local_pdf", str(expanded.resolve())

    # arXiv URL or ID
    m_url = re.search(
        r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?|[a-z\-]+(?:\.[a-z\-]+)?/[0-9]{7}(?:v\d+)?)",
        raw,
        re.IGNORECASE,
    )
    if m_url:
        return "arxiv", m_url.group(1).removesuffix(".pdf")

    m_prefix = re.match(
        r"^(?:arxiv:)?([0-9]{4}\.[0-9]{4,5}(?:v\d+)?|[a-z\-]+(?:\.[a-z\-]+)?/[0-9]{7}(?:v\d+)?)$",
        raw,
        re.IGNORECASE,
    )
    if m_prefix:
        return "arxiv", m_prefix.group(1)

    # DOI URL or bare DOI
    if raw.lower().startswith(("https://doi.org/", "http://doi.org/")):
        return "doi", raw.split("doi.org/", 1)[1].strip()
    if raw.lower().startswith("doi:"):
        return "doi", raw.split(":", 1)[1].strip()
    if re.match(r"^10\.\d{4,9}/\S+$", raw):
        return "doi", raw

    # OpenAlex ID or URL
    m_oa = re.match(r"^(?:https?://(?:api\.)?openalex\.org/(?:works/)?)?(W\d+)$", raw, re.IGNORECASE)
    if m_oa:
        return "openalex", m_oa.group(1).upper()

    return "title", raw


def strip_arxiv_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id.strip(), flags=re.IGNORECASE)


def validate_pdf_file(path: Path) -> tuple[bool, str]:
    """Checks whether `path` is a non-empty real PDF starting with `%PDF-`."""
    if not path.is_file():
        return False, "file does not exist"
    size = path.stat().st_size
    if size == 0:
        return False, "empty file (0 bytes)"
    with open(path, "rb") as fh:
        head = fh.read(PDF_HEADER_SEARCH_BYTES)
    if PDF_MAGIC in head:
        return True, f"valid PDF ({size} bytes)"
    low_head = head.lower()
    if any(marker in low_head for marker in HTML_MARKERS):
        return False, "HTML page (likely paywall, login, CAPTCHA, or error page)"
    return False, f"no %PDF- header; starts with {head[:24]!r}"


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """Reconstructs plain abstract text from OpenAlex `abstract_inverted_index`."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted_index.items():
        if not isinstance(idxs, list):
            continue
        for pos in idxs:
            if isinstance(pos, int):
                positions.append((pos, word))
    if not positions:
        return ""
    positions.sort(key=lambda item: item[0])
    return " ".join(word for _, word in positions)


def make_paper_slug(meta: dict[str, Any] | None, fallback: str) -> str:
    """Creates a clean filesystem-safe directory slug for cache storage."""
    if meta:
        if meta.get("arxiv_id"):
            raw = f"arxiv_{strip_arxiv_version(str(meta['arxiv_id']))}"
        elif meta.get("doi"):
            raw = f"doi_{meta['doi']}"
        elif meta.get("openalex_id"):
            raw = f"oa_{meta['openalex_id']}"
        else:
            raw = meta.get("title") or fallback
    else:
        raw = fallback
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw).strip("_")
    return slug[:80] or "paper"


def _xml_strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def query_arxiv_api(
    env_vals: dict[str, str],
    arxiv_id: str | None = None,
    title_query: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Queries arXiv API and normalizes entries."""
    params: dict[str, Any] = {"start": 0, "max_results": limit}
    if arxiv_id:
        params["id_list"] = arxiv_id
    elif title_query:
        clean_q = re.sub(r"[\"'`]+", " ", title_query).strip()
        params["search_query"] = f"all:{clean_q}"
    else:
        return []

    url = ARXIV_API_URL + urllib_parse.urlencode(params, quote_via=urllib_parse.quote_plus)
    xml_bytes, _, _ = http_get_bytes(url, "arxiv", env_vals)
    root = ET.fromstring(xml_bytes)

    papers: list[dict[str, Any]] = []
    atom_ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f"{atom_ns}entry"):
        aid = ""
        title = ""
        abstract = ""
        published = ""
        doi = ""
        pdf_url = ""
        authors: list[str] = []
        primary_cat = ""

        for child in entry:
            tag = _xml_strip_ns(child.tag)
            if tag == "id" and child.text:
                if "/abs/" in child.text:
                    aid = child.text.split("/abs/", 1)[1].strip()
            elif tag == "title" and child.text:
                title = re.sub(r"\s+", " ", child.text).strip()
            elif tag == "summary" and child.text:
                abstract = re.sub(r"\s+", " ", child.text).strip()
            elif tag == "published" and child.text:
                published = child.text.strip()
            elif tag == "author":
                name_el = child.find(f"{atom_ns}name")
                if name_el is not None and name_el.text:
                    authors.append(name_el.text.strip())
            elif tag == "link" and child.get("title") == "pdf":
                pdf_url = child.get("href") or ""
            elif tag == "doi" and child.text:
                doi = child.text.strip()
            elif tag == "primary_category":
                primary_cat = child.get("term") or ""

        if not title or title.lower() == "error":
            continue
        base_aid = strip_arxiv_version(aid) if aid else ""
        if base_aid and not pdf_url:
            pdf_url = f"https://arxiv.org/pdf/{aid}.pdf"
        if pdf_url.startswith("http://"):
            pdf_url = "https://" + pdf_url[7:]

        year = published[:4] if len(published) >= 4 else ""
        papers.append({
            "canonical_id": f"arXiv:{base_aid}" if base_aid else (f"doi:{doi}" if doi else title),
            "arxiv_id": base_aid or None,
            "arxiv_id_versioned": aid or None,
            "doi": doi or None,
            "openalex_id": None,
            "pmcid": None,
            "title": title,
            "authors": authors,
            "year": year,
            "venue": f"arXiv ({primary_cat})" if primary_cat else "arXiv",
            "abstract": abstract,
            "cited_by_count": None,
            "pdf_candidates": [pdf_url] if pdf_url else [],
            "landing_url": f"https://arxiv.org/abs/{aid}" if aid else None,
            "source": "arxiv",
        })
    return papers


_OPENALEX_SELECT = (
    "id,doi,title,publication_year,cited_by_count,authorships,"
    "primary_location,best_oa_location,locations,ids,abstract_inverted_index"
)


def _normalize_openalex_work(work: dict[str, Any]) -> dict[str, Any]:
    oa_url = work.get("id") or ""
    oa_short = oa_url.rstrip("/").rsplit("/", 1)[-1] if oa_url else None
    doi_raw = work.get("doi") or ""
    doi_clean = doi_raw.replace("https://doi.org/", "").replace("http://doi.org/", "").strip() or None

    ids_block = work.get("ids") or {}
    pmcid_raw = ids_block.get("pmcid") or ""
    pmcid = pmcid_raw.rstrip("/").rsplit("/", 1)[-1] if pmcid_raw else None

    arxiv_id: str | None = None
    pdf_candidates: list[str] = []
    landing_url: str | None = None

    best_oa = work.get("best_oa_location") or {}
    if isinstance(best_oa, dict) and best_oa.get("pdf_url"):
        pdf_candidates.append(best_oa["pdf_url"])
    if isinstance(best_oa, dict) and best_oa.get("landing_page_url"):
        landing_url = best_oa["landing_page_url"]

    prim = work.get("primary_location") or {}
    if isinstance(prim, dict):
        if prim.get("pdf_url") and prim["pdf_url"] not in pdf_candidates:
            pdf_candidates.append(prim["pdf_url"])
        if not landing_url and prim.get("landing_page_url"):
            landing_url = prim["landing_page_url"]

    venue = None
    if isinstance(prim, dict) and isinstance(prim.get("source"), dict):
        venue = prim["source"].get("display_name")

    for loc in work.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        for url_key in ("landing_page_url", "pdf_url"):
            u = loc.get(url_key) or ""
            m_ax = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5})", u, re.IGNORECASE)
            if m_ax and not arxiv_id:
                arxiv_id = m_ax.group(1)
        if loc.get("pdf_url") and loc["pdf_url"] not in pdf_candidates:
            pdf_candidates.append(loc["pdf_url"])

    if not arxiv_id and doi_clean and doi_clean.lower().startswith("10.48550/arxiv."):
        arxiv_id = doi_clean.split("arxiv.", 1)[1]

    if arxiv_id:
        ax_pdf = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
        if ax_pdf not in pdf_candidates:
            pdf_candidates.insert(0, ax_pdf)

    authors = []
    for auth in work.get("authorships") or []:
        if isinstance(auth, dict) and isinstance(auth.get("author"), dict):
            name = auth["author"].get("display_name")
            if name:
                authors.append(name)

    year = str(work.get("publication_year") or "")
    canonical = (
        f"arXiv:{arxiv_id}"
        if arxiv_id
        else (f"doi:{doi_clean}" if doi_clean else (oa_short or work.get("title") or ""))
    )

    return {
        "canonical_id": canonical,
        "arxiv_id": arxiv_id,
        "doi": doi_clean,
        "openalex_id": oa_short,
        "pmcid": pmcid,
        "title": work.get("title") or "",
        "authors": authors,
        "year": year,
        "venue": venue,
        "abstract": reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
        "cited_by_count": work.get("cited_by_count"),
        "pdf_candidates": pdf_candidates,
        "landing_url": landing_url or (f"https://doi.org/{doi_clean}" if doi_clean else oa_url),
        "source": "openalex",
    }


def _openalex_params(env_vals: dict[str, str], extra: dict[str, Any] | None = None) -> str:
    params: dict[str, Any] = {}
    if env_vals.get("OPENALEX_API_KEY"):
        params["api_key"] = env_vals["OPENALEX_API_KEY"]
    if extra:
        params.update(extra)
    return urllib_parse.urlencode(params)


def query_openalex_work(identifier: str, env_vals: dict[str, str], include_refs: bool = False) -> dict[str, Any] | None:
    """Fetches one singleton OpenAlex work (cost: Free)."""
    select_fields = _OPENALEX_SELECT
    if include_refs:
        select_fields += ",referenced_works,related_works"
    encoded_id = urllib_parse.quote(identifier, safe=":/")
    qs = _openalex_params(env_vals, {"select": select_fields})
    url = f"{OPENALEX_BASE_URL}/works/{encoded_id}?{qs}"
    try:
        raw_bytes, _, _ = http_get_bytes(url, "openalex", env_vals)
        work = json.loads(raw_bytes.decode("utf-8"))
        norm = _normalize_openalex_work(work)
        if include_refs:
            norm["_referenced_works"] = [
                w.rstrip("/").rsplit("/", 1)[-1]
                for w in (work.get("referenced_works") or [])
                if isinstance(w, str)
            ]
            norm["_related_works"] = [
                w.rstrip("/").rsplit("/", 1)[-1]
                for w in (work.get("related_works") or [])
                if isinstance(w, str)
            ]
        return norm
    except HttpRequestError:
        return None


def search_openalex_works(title_query: str, limit: int, env_vals: dict[str, str]) -> list[dict[str, Any]]:
    qs = _openalex_params(
        env_vals,
        {
            "search": title_query,
            "per-page": max(1, min(limit, 25)),
            "select": _OPENALEX_SELECT,
        },
    )
    url = f"{OPENALEX_BASE_URL}/works?{qs}"
    raw_bytes, _, _ = http_get_bytes(url, "openalex", env_vals)
    payload = json.loads(raw_bytes.decode("utf-8"))
    return [_normalize_openalex_work(w) for w in (payload.get("results") or [])][:limit]


def query_crossref_doi(doi: str, env_vals: dict[str, str]) -> dict[str, Any] | None:
    """Queries Crossref REST API for a DOI as metadata / link fallback."""
    encoded = urllib_parse.quote(doi, safe="")
    params = {}
    if env_vals.get("USER_EMAIL"):
        params["mailto"] = env_vals["USER_EMAIL"]
    qs = f"?{urllib_parse.urlencode(params)}" if params else ""
    url = f"{CROSSREF_BASE_URL}/{encoded}{qs}"
    try:
        raw_bytes, _, _ = http_get_bytes(url, "crossref", env_vals)
        msg = (json.loads(raw_bytes.decode("utf-8")) or {}).get("message") or {}
    except (HttpRequestError, json.JSONDecodeError):
        return None

    titles = msg.get("title") or []
    title = re.sub(r"\s+", " ", titles[0]).strip() if titles else ""
    authors = []
    for a in msg.get("author") or []:
        if isinstance(a, dict):
            full = " ".join(p for p in (a.get("given"), a.get("family")) if p)
            if full:
                authors.append(full)

    year = ""
    for date_key in ("published-print", "published-online", "issued", "created"):
        parts = ((msg.get(date_key) or {}).get("date-parts") or [[]])[0]
        if parts:
            year = str(parts[0])
            break

    pdf_candidates = []
    for lnk in msg.get("link") or []:
        if isinstance(lnk, dict) and "pdf" in (lnk.get("content-type") or "").lower():
            if lnk.get("URL"):
                pdf_candidates.append(lnk["URL"])

    venue_list = msg.get("container-title") or []
    abstract = re.sub(r"<[^>]+>", " ", msg.get("abstract") or "")
    abstract = re.sub(r"\s+", " ", abstract).strip()

    return {
        "canonical_id": f"doi:{doi}",
        "arxiv_id": None,
        "doi": doi,
        "openalex_id": None,
        "pmcid": None,
        "title": title,
        "authors": authors,
        "year": year,
        "venue": venue_list[0] if venue_list else None,
        "abstract": abstract,
        "cited_by_count": msg.get("is-referenced-by-count"),
        "pdf_candidates": pdf_candidates,
        "landing_url": msg.get("URL") or f"https://doi.org/{doi}",
        "source": "crossref",
    }


def query_europepmc_pmcid(doi: str | None, title: str | None, env_vals: dict[str, str]) -> str | None:
    """Finds an open-access PMCID via Europe PMC when DOI/title matches."""
    q = f'DOI:"{doi}"' if doi else (f'TITLE:"{title}"' if title else "")
    if not q:
        return None
    qs = urllib_parse.urlencode({"query": q, "format": "json", "pageSize": 3})
    try:
        raw_bytes, _, _ = http_get_bytes(f"{EUROPEPMC_SEARCH_URL}?{qs}", "oa_pdf", env_vals)
        data = json.loads(raw_bytes.decode("utf-8"))
        for rec in (data.get("resultList") or {}).get("result") or []:
            if rec.get("pmcid") and rec.get("isOpenAccess") == "Y":
                return str(rec["pmcid"])
    except Exception:
        pass
    return None


def resolve_metadata(query: str, limit: int, env_vals: dict[str, str], include_refs: bool = False) -> dict[str, Any]:
    """Resolves query into `{input_kind, normalized_query, results}`."""
    kind, norm = detect_input_kind(query)
    results: list[dict[str, Any]] = []

    if kind == "local_pdf":
        pdf_path = Path(norm)
        ok, desc = validate_pdf_file(pdf_path)
        return {
            "input_kind": kind,
            "normalized_query": norm,
            "results": [{
                "canonical_id": f"local:{pdf_path.name}",
                "title": pdf_path.stem,
                "local_pdf_path": str(pdf_path),
                "valid_pdf": ok,
                "validation_detail": desc,
                "source": "local_pdf",
            }],
        }

    if kind == "arxiv":
        results = query_arxiv_api(env_vals, arxiv_id=norm, limit=limit)
        if results:
            oa_match = query_openalex_work(f"https://doi.org/10.48550/arXiv.{strip_arxiv_version(norm)}", env_vals, include_refs=include_refs)
            if oa_match:
                results[0]["openalex_id"] = oa_match.get("openalex_id")
                results[0]["cited_by_count"] = oa_match.get("cited_by_count")
                if not results[0].get("doi") and oa_match.get("doi"):
                    results[0]["doi"] = oa_match["doi"]
                for cand in oa_match.get("pdf_candidates") or []:
                    if cand not in results[0]["pdf_candidates"]:
                        results[0]["pdf_candidates"].append(cand)
                if include_refs:
                    results[0]["_referenced_works"] = oa_match.get("_referenced_works", [])
                    results[0]["_related_works"] = oa_match.get("_related_works", [])

    elif kind == "doi":
        oa_match = query_openalex_work(f"https://doi.org/{norm}", env_vals, include_refs=include_refs)
        if oa_match:
            results.append(oa_match)
        cr_match = query_crossref_doi(norm, env_vals)
        if cr_match:
            if results:
                for cand in cr_match.get("pdf_candidates") or []:
                    if cand not in results[0]["pdf_candidates"]:
                        results[0]["pdf_candidates"].append(cand)
            else:
                results.append(cr_match)

    elif kind == "openalex":
        oa_match = query_openalex_work(norm, env_vals, include_refs=include_refs)
        if oa_match:
            results.append(oa_match)

    else:  # title
        try:
            results = search_openalex_works(norm, limit=limit, env_vals=env_vals)
        except (RateLimitError, HttpRequestError):
            results = []
        if not results:
            results = query_arxiv_api(env_vals, title_query=norm, limit=limit)

    return {
        "input_kind": kind,
        "normalized_query": norm,
        "results": results[:limit],
    }


def _try_download_pdf_url(
    url: str,
    dest_path: Path,
    source_label: str,
    env_vals: dict[str, str],
    extra_headers: dict[str, str] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Attempts to download `url` to `dest_path` and validates `%PDF-` magic header."""
    service = "arxiv" if "arxiv.org" in url.lower() else "oa_pdf"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".pdf.part")
    try:
        data, headers, final_url = http_get_bytes(url, service, env_vals, headers=extra_headers)
        tmp_path.write_bytes(data)
        ok, detail = validate_pdf_file(tmp_path)
        if ok:
            os.replace(tmp_path, dest_path)
            return True, {
                "source": source_label,
                "url": final_url,
                "ok": True,
                "detail": detail,
                "content_type": headers.get("content-type", ""),
            }
        tmp_path.unlink(missing_ok=True)
        return False, {
            "source": source_label,
            "url": url,
            "ok": False,
            "detail": detail,
            "content_type": headers.get("content-type", ""),
        }
    except (RateLimitError, HttpRequestError, OSError) as exc:
        tmp_path.unlink(missing_ok=True)
        return False, {
            "source": source_label,
            "url": url,
            "ok": False,
            "detail": str(exc),
        }


def cmd_resolve(args: argparse.Namespace) -> dict[str, Any]:
    if args.limit <= 0:
        raise ValueError("--limit must be a positive integer.")
    env_vals = load_optional_env()
    data = resolve_metadata(args.query, limit=args.limit, env_vals=env_vals, include_refs=False)
    data["results_count"] = len(data["results"])
    return data


def cmd_fetch_pdf(args: argparse.Namespace) -> dict[str, Any]:
    env_vals = load_optional_env()
    download_root = Path(args.download_dir).expanduser().resolve()
    kind, norm = detect_input_kind(args.query)

    if kind == "local_pdf":
        src = Path(norm)
        ok, detail = validate_pdf_file(src)
        if not ok:
            raise HttpRequestError(f"Invalid local PDF '{src}': {detail}")
        slug = make_paper_slug(None, src.stem)
        final_path = src
        if args.copy_local:
            target = download_root / slug / "paper.pdf"
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.resolve() != src.resolve():
                shutil.copy2(src, target)
            final_path = target
        return {
            "status": "ok",
            "input_kind": kind,
            "slug": slug,
            "pdf_path": str(final_path),
            "source": "local_pdf",
            "metadata": {
                "canonical_id": f"local:{src.name}",
                "title": src.stem,
            },
            "attempts": [{"source": "local_pdf", "ok": True, "detail": detail}],
        }

    resolved = resolve_metadata(args.query, limit=1, env_vals=env_vals, include_refs=False)
    results = resolved["results"]
    meta = results[0] if results else None
    if not meta:
        return {
            "status": "pdf_unavailable",
            "action_required": "ASK_USER_FOR_PDF",
            "reason": f"Could not resolve metadata for '{args.query}'. Ask the user to provide the PDF file.",
            "input_kind": kind,
            "metadata": None,
            "attempts": [],
        }

    slug = make_paper_slug(meta, norm)
    paper_dir = download_root / slug
    dest_pdf = paper_dir / "paper.pdf"
    if dest_pdf.is_file():
        ok, detail = validate_pdf_file(dest_pdf)
        if ok:
            return {
                "status": "ok",
                "input_kind": kind,
                "slug": slug,
                "pdf_path": str(dest_pdf),
                "source": "cached_pdf",
                "metadata": meta,
                "attempts": [{"source": "cached_pdf", "ok": True, "detail": detail}],
            }
        dest_pdf.unlink(missing_ok=True)

    # Build ordered lawful OA candidates
    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    def add_candidate(label: str, url: str | None) -> None:
        if not url:
            return
        u = url.strip()
        if u and u not in seen_urls:
            seen_urls.add(u)
            candidates.append((label, u))

    if meta.get("arxiv_id"):
        ax_ver = meta.get("arxiv_id_versioned") or meta["arxiv_id"]
        add_candidate("arxiv_pdf", f"https://arxiv.org/pdf/{ax_ver}.pdf")

    for url in meta.get("pdf_candidates") or []:
        add_candidate("metadata_pdf_url", url)

    pmcid = meta.get("pmcid") or query_europepmc_pmcid(meta.get("doi"), meta.get("title"), env_vals)
    if pmcid:
        meta["pmcid"] = pmcid
        add_candidate("europepmc_pdf", f"https://europepmc.org/articles/{pmcid}?pdf=render")
        add_candidate("pmc_pdf", f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/")

    if meta.get("doi") and env_vals.get("USER_EMAIL"):
        up_qs = urllib_parse.urlencode({"email": env_vals["USER_EMAIL"]})
        up_url = f"{UNPAYWALL_BASE_URL}/{urllib_parse.quote(meta['doi'], safe='')}?{up_qs}"
        try:
            raw_bytes, _, _ = http_get_bytes(up_url, "oa_pdf", env_vals)
            up_data = json.loads(raw_bytes.decode("utf-8"))
            best_loc = up_data.get("best_oa_location") or {}
            add_candidate("unpaywall_best_oa", best_loc.get("url_for_pdf"))
            for loc in up_data.get("oa_locations") or []:
                if isinstance(loc, dict):
                    add_candidate("unpaywall_oa", loc.get("url_for_pdf"))
        except Exception:
            pass

    if meta.get("openalex_id") and env_vals.get("OPENALEX_API_KEY"):
        oa_qs = urllib_parse.urlencode({"api_key": env_vals["OPENALEX_API_KEY"]})
        add_candidate("openalex_content", f"{OPENALEX_CONTENT_URL}/{meta['openalex_id']}.pdf?{oa_qs}")

    attempts: list[dict[str, Any]] = []
    for label, url in candidates:
        ok, report = _try_download_pdf_url(url, dest_pdf, label, env_vals)
        attempts.append(report)
        if ok:
            return {
                "status": "ok",
                "input_kind": kind,
                "slug": slug,
                "pdf_path": str(dest_pdf),
                "source": label,
                "metadata": meta,
                "attempts": attempts,
            }

    return {
        "status": "pdf_unavailable",
        "action_required": "ASK_USER_FOR_PDF",
        "reason": (
            "No lawful open-access PDF could be retrieved (likely paywalled or publisher-blocked). "
            "Inform the user and ask them to supply the local PDF before explaining the paper."
        ),
        "input_kind": kind,
        "slug": slug,
        "metadata": meta,
        "attempts": attempts,
    }


def cmd_related(args: argparse.Namespace) -> dict[str, Any]:
    if args.limit <= 0:
        raise ValueError("--limit must be a positive integer.")
    env_vals = load_optional_env()

    resolved = resolve_metadata(args.query, limit=1, env_vals=env_vals, include_refs=True)
    if not resolved["results"]:
        return {
            "status": "not_found",
            "query": args.query,
            "target": None,
            "related": [],
        }

    target = dict(resolved["results"][0])
    ref_ids = target.pop("_referenced_works", [])
    rel_ids = target.pop("_related_works", [])

    # If initial target came from title/arXiv without refs, try fetching its OpenAlex record
    if not ref_ids and not rel_ids and target.get("openalex_id"):
        oa_full = query_openalex_work(target["openalex_id"], env_vals, include_refs=True)
        if oa_full:
            ref_ids = oa_full.get("_referenced_works", [])
            rel_ids = oa_full.get("_related_works", [])

    related_items: list[dict[str, Any]] = []

    def batch_fetch_openalex(ids: list[str], relation_tag: str) -> list[dict[str, Any]]:
        if not ids:
            return []
        chunk = ids[:50]
        filter_expr = "openalex_id:" + "|".join(chunk)
        qs = _openalex_params(
            env_vals,
            {
                "filter": filter_expr,
                "sort": "cited_by_count:desc",
                "per-page": len(chunk),
                "select": "id,doi,title,publication_year,cited_by_count,authorships,primary_location",
            },
        )
        url = f"{OPENALEX_BASE_URL}/works?{qs}"
        raw_bytes, _, _ = http_get_bytes(url, "openalex", env_vals)
        payload = json.loads(raw_bytes.decode("utf-8"))
        out = []
        for w in payload.get("results") or []:
            norm_w = _normalize_openalex_work(w)
            norm_w["relation"] = relation_tag
            out.append(norm_w)
        return out

    if ref_ids:
        related_items = batch_fetch_openalex(ref_ids, "cited_reference")
    if not related_items and rel_ids:
        related_items = batch_fetch_openalex(rel_ids, "related_work")
    if not related_items and target.get("title"):
        kw_works = search_openalex_works(target["title"], limit=args.limit + 2, env_vals=env_vals)
        for item in kw_works:
            if item.get("openalex_id") and item.get("openalex_id") == target.get("openalex_id"):
                continue
            item["relation"] = "keyword_related"
            related_items.append(item)

    return {
        "status": "ok",
        "query": args.query,
        "target": target,
        "limit": args.limit,
        "total_candidates": len(related_items),
        "related": related_items[: args.limit],
    }


def write_output(data: dict[str, Any], output_path: str) -> None:
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resolve metadata, fetch lawful OA PDFs, and retrieve related literature."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_res = subparsers.add_parser("resolve", help="Resolve paper metadata from ID/URL/title/PDF.")
    p_res.add_argument("--query", required=True, help="PDF path, arXiv ID/URL, DOI, OpenAlex ID, or title.")
    p_res.add_argument("--limit", type=int, required=True, help="Maximum candidate records to return.")
    p_res.add_argument("--output", required=True, help="Output JSON file path.")

    p_fetch = subparsers.add_parser("fetch-pdf", help="Validate local PDF or download lawful OA PDF.")
    p_fetch.add_argument("--query", required=True, help="PDF path, arXiv ID/URL, DOI, OpenAlex ID, or title.")
    p_fetch.add_argument("--download-dir", required=True, help="Cache directory for downloaded PDFs.")
    p_fetch.add_argument(
        "--copy-local",
        action="store_true",
        help="Copy local PDF into download-dir cache instead of referencing original path.",
    )
    p_fetch.add_argument("--output", required=True, help="Output JSON file path.")

    p_rel = subparsers.add_parser("related", help="Fetch key cited/related works for background reading.")
    p_rel.add_argument("--query", required=True, help="arXiv ID/URL, DOI, OpenAlex ID, or title.")
    p_rel.add_argument("--limit", type=int, required=True, help="Maximum related papers to return.")
    p_rel.add_argument("--output", required=True, help="Output JSON file path.")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    dispatch = {
        "resolve": cmd_resolve,
        "fetch-pdf": cmd_fetch_pdf,
        "related": cmd_related,
    }

    try:
        result = dispatch[args.command](args)
        write_output(result, args.output)
        out_abs = Path(args.output).expanduser().resolve()
        if args.command == "fetch-pdf" and result.get("status") == "pdf_unavailable":
            print(f"PDF unavailable (ask user for PDF). Details written to: {out_abs}")
        else:
            print(f"Success! Result written to: {out_abs}")
    except (ValueError, RateLimitError, HttpRequestError) as exc:
        err_payload = {"status": "error", "command": args.command, "error": str(exc)}
        try:
            write_output(err_payload, args.output)
        except OSError:
            pass
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
