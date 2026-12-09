"""Direct HTTP clients for scholarly search APIs (no MCP gateway needed).

Backends return canonical source dicts (see sources.make_source).

- openalex        primary; title+abstract search, optional "most cited" pass.
                  Without OPENALEX_API_KEY all clients on your IP share a free
                  budget of ~100 searches/day; a free key raises it to ~1000.
- crossref        broad coverage incl. Czech journals with DOIs; weak ranking.
- semanticscholar optional; practically needs SEMANTIC_SCHOLAR_API_KEY (429 otherwise).
- arxiv           optional; preprints (OpenAlex already indexes most of arXiv).
- tavily          web / grey literature (TAVILY_API_KEY); no structured metadata.
- mcp             the existing MCP paper-search gateway, if it is running.

Responses are cached on disk (default ~/.cache/autogenbook/research_http,
7 days) so that --resume and repeated runs do not spend API budget twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .sources import make_source, normalize_arxiv, normalize_doi, strip_markup

USER_AGENT = "AutoGenBook-research/1.0 (literature review tool; +https://openalex.org)"


class BackendError(RuntimeError):
    """Fatal backend error (auth, quota exhausted, unreachable)."""


class QuotaExceeded(BackendError):
    pass


def _default_cache_dir() -> Optional[Path]:
    raw = os.environ.get("AUTOGENBOOK_RESEARCH_CACHE_DIR")
    if raw is not None:
        if raw.strip().lower() in {"", "0", "off", "none"}:
            return None
        return Path(raw).expanduser()
    return Path.home() / ".cache" / "autogenbook" / "research_http"


@dataclass
class HttpClient:
    cache_dir: Optional[Path] = field(default_factory=_default_cache_dir)
    cache_ttl_s: float = float(os.environ.get("AUTOGENBOOK_RESEARCH_CACHE_TTL_S", 7 * 24 * 3600))
    timeout_s: float = 30.0
    max_attempts: int = 4
    session: Any = None
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        if self.session is None:
            import requests  # type: ignore

            self.session = requests.Session()
            self.session.headers.update({"User-Agent": USER_AGENT})
        if self.cache_dir is not None:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.cache_dir = None

    def _cache_path(self, key: str) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        return self.cache_dir / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")

    def _cache_get(self, key: str) -> Optional[Any]:
        path = self._cache_path(key)
        if path is None or not path.exists():
            return None
        if self.cache_ttl_s > 0 and time.time() - path.stat().st_mtime > self.cache_ttl_s:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _cache_put(self, key: str, value: Any) -> None:
        path = self._cache_path(key)
        if path is None:
            return
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        parse: str = "json",
        cache_key_extra: str = "",
    ) -> Any:
        """Returns parsed JSON (parse='json') or text (parse='text')."""
        key_params = {k: v for k, v in (params or {}).items() if k not in {"api_key"}}
        key_body = {k: v for k, v in (json_body or {}).items() if k not in {"api_key"}}
        cache_key = json.dumps([method, url, key_params, key_body, cache_key_extra], sort_keys=True)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        last_error = ""
        for attempt in range(self.max_attempts):
            try:
                resp = self.session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=self.timeout_s,
                )
            except Exception as exc:  # network error
                last_error = f"{type(exc).__name__}: {exc}"
                self.sleep(min(2 ** attempt, 20))
                continue
            status = getattr(resp, "status_code", 0)
            if status == 200:
                value = resp.json() if parse == "json" else resp.text
                self._cache_put(cache_key, value)
                return value
            body = (getattr(resp, "text", "") or "")[:300]
            if status in (401, 403):
                raise BackendError(f"HTTP {status} (auth) from {url}: {body}")
            if status == 429:
                retry_after = _retry_after(resp)
                # Long resets (daily budget) are not worth waiting for.
                if retry_after is not None and retry_after > 60:
                    raise QuotaExceeded(f"HTTP 429 from {url}; quota resets in {int(retry_after)} s. {body}")
                last_error = f"HTTP 429: {body}"
                self.sleep(retry_after if retry_after is not None else min(3 * 2 ** attempt, 30))
                continue
            if status >= 500:
                last_error = f"HTTP {status}: {body}"
                self.sleep(min(2 ** attempt, 20))
                continue
            raise BackendError(f"HTTP {status} from {url}: {body}")
        if last_error.startswith("HTTP 429"):
            raise QuotaExceeded(f"{url}: {last_error}")
        raise BackendError(f"{url}: giving up after {self.max_attempts} attempts ({last_error})")


def _retry_after(resp: Any) -> Optional[float]:
    headers = getattr(resp, "headers", {}) or {}
    for name in ("Retry-After", "retry-after"):
        if name in headers:
            try:
                return float(headers[name])
            except (TypeError, ValueError):
                return None
    return None


def _clean_query(query: str) -> str:
    # Characters with special meaning in OpenAlex filters / Lucene syntax.
    cleaned = re.sub(r"[,|:!(){}\[\]^~*?\\/]+", " ", query)
    return re.sub(r"\s+", " ", cleaned).strip()


# ---------------------------------------------------------------------------
# Backends


@dataclass
class SearchBackend:
    name: str = "base"
    kind: str = "paper"
    http: Optional[HttpClient] = None

    def available(self) -> tuple[bool, str]:
        return True, ""

    def search(
        self,
        query: str,
        k: int,
        *,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        sort: str = "relevance",
    ) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def lookup(self, ident: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return None


def _openalex_abstract(inv: Optional[Dict[str, List[int]]]) -> str:
    if not inv:
        return ""
    positions: Dict[int, str] = {}
    for word, idxs in inv.items():
        for idx in idxs:
            positions[idx] = word
    return " ".join(positions[i] for i in sorted(positions))


OPENALEX_SELECT = (
    "id,doi,title,publication_year,authorships,primary_location,"
    "abstract_inverted_index,cited_by_count,type,language,ids,biblio"
)


@dataclass
class OpenAlexBackend(SearchBackend):
    name: str = "openalex"
    api_key: Optional[str] = field(default_factory=lambda: os.environ.get("OPENALEX_API_KEY") or None)
    mailto: Optional[str] = field(default_factory=lambda: os.environ.get("OPENALEX_MAILTO") or None)
    base_url: str = "https://api.openalex.org"

    def _params(self, extra: Dict[str, Any]) -> Dict[str, Any]:
        params = dict(extra)
        if self.api_key:
            params["api_key"] = self.api_key
        if self.mailto:
            params["mailto"] = self.mailto
        return params

    def _to_source(self, work: Dict[str, Any]) -> Dict[str, Any]:
        loc = work.get("primary_location") or {}
        src = loc.get("source") or {}
        ids = work.get("ids") or {}
        biblio = work.get("biblio") or {}
        authors = [
            ((a.get("author") or {}).get("display_name") or a.get("raw_author_name") or "")
            for a in (work.get("authorships") or [])
        ]
        url = loc.get("landing_page_url") or work.get("doi") or work.get("id")
        arxiv = None
        for cand in (loc.get("landing_page_url"), loc.get("pdf_url"), ids.get("arxiv")):
            if cand and "arxiv" in str(cand).lower():
                arxiv = normalize_arxiv(cand)
                if arxiv:
                    break
        return make_source(
            title=work.get("title") or work.get("display_name"),
            kind="paper",
            backend=self.name,
            authors=authors,
            year=work.get("publication_year"),
            venue=src.get("display_name"),
            doi=work.get("doi"),
            arxiv_id=arxiv,
            url=url,
            abstract=_openalex_abstract(work.get("abstract_inverted_index")),
            cited_by=work.get("cited_by_count"),
            work_type=work.get("type"),
            language=work.get("language"),
            external_id=work.get("id"),
            pdf_url=loc.get("pdf_url"),
            volume=biblio.get("volume"),
            issue=biblio.get("issue"),
            pages=_pages(biblio.get("first_page"), biblio.get("last_page")),
            publisher=src.get("host_organization_name"),
        )

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        assert self.http is not None
        filters = [f"title_and_abstract.search:{_clean_query(query)}"]
        if year_from or year_to:
            filters.append(f"publication_year:{year_from or ''}-{year_to or ''}")
        params: Dict[str, Any] = {
            "filter": ",".join(filters),
            "per-page": max(1, min(int(k), 100)),
            "select": OPENALEX_SELECT,
        }
        if sort == "cited":
            params["sort"] = "cited_by_count:desc"
        data = self.http.request("GET", f"{self.base_url}/works", params=self._params(params))
        results = (data or {}).get("results", []) or []
        if not results and sort == "relevance":
            # Title/abstract search is exact-ish (no stemming for e.g. Czech);
            # fall back to the broader default search (also full text).
            params["filter"] = ",".join(filters[1:]) or None
            params["search"] = _clean_query(query)
            params = {k: v for k, v in params.items() if v is not None}
            data = self.http.request("GET", f"{self.base_url}/works", params=self._params(params))
            results = (data or {}).get("results", []) or []
        return [self._to_source(w) for w in results if w.get("title")]

    def lookup(self, ident):
        assert self.http is not None
        doi = normalize_doi(ident.get("doi"))
        if doi:
            try:
                data = self.http.request(
                    "GET",
                    f"{self.base_url}/works/doi:{doi}",
                    params=self._params({"select": OPENALEX_SELECT}),
                )
                return self._to_source(data) if data else None
            except BackendError:
                return None
        title = ident.get("title")
        if title:
            hits = self.search(title, 1)
            return hits[0] if hits else None
        return None


@dataclass
class CrossrefBackend(SearchBackend):
    name: str = "crossref"
    mailto: Optional[str] = field(default_factory=lambda: os.environ.get("CROSSREF_MAILTO") or None)
    base_url: str = "https://api.crossref.org"
    types: tuple = (
        "journal-article",
        "book",
        "book-chapter",
        "monograph",
        "edited-book",
        "proceedings-article",
        "posted-content",
        "report",
        "dissertation",
    )

    def _to_source(self, item: Dict[str, Any]) -> Dict[str, Any]:
        authors = []
        for a in item.get("author") or []:
            name = " ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name") or ""
            authors.append(name)
        year = None
        for key in ("issued", "published-print", "published-online", "created"):
            parts = ((item.get(key) or {}).get("date-parts") or [[None]])[0]
            if parts and parts[0]:
                year = parts[0]
                break
        title = (item.get("title") or [""])[0]
        subtitle = (item.get("subtitle") or [""])
        if subtitle and subtitle[0]:
            title = f"{title}: {subtitle[0]}"
        return make_source(
            title=title,
            kind="paper",
            backend=self.name,
            authors=authors,
            year=year,
            venue=(item.get("container-title") or [None])[0] or item.get("publisher"),
            doi=item.get("DOI"),
            url=item.get("URL"),
            abstract=strip_markup(item.get("abstract")),
            cited_by=item.get("is-referenced-by-count"),
            work_type=item.get("type"),
            language=item.get("language"),
            external_id=item.get("DOI"),
            volume=item.get("volume"),
            issue=item.get("issue"),
            pages=(item.get("page") or "").replace("-", "–") or None,
            publisher=item.get("publisher"),
        )

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        assert self.http is not None
        filters = [f"type:{t}" for t in self.types]
        if year_from:
            filters.append(f"from-pub-date:{year_from}")
        if year_to:
            filters.append(f"until-pub-date:{year_to}")
        params: Dict[str, Any] = {
            "query.bibliographic": query,
            "rows": max(1, min(int(k), 50)),
            "filter": ",".join(filters),
            "select": "DOI,title,subtitle,author,issued,published-print,published-online,created,"
            "container-title,publisher,abstract,type,is-referenced-by-count,URL,volume,issue,page",
        }
        if sort == "cited":
            params["sort"] = "is-referenced-by-count"
            params["order"] = "desc"
        if self.mailto:
            params["mailto"] = self.mailto
        data = self.http.request("GET", f"{self.base_url}/works", params=params)
        items = ((data or {}).get("message") or {}).get("items") or []
        out = []
        for item in items:
            src = self._to_source(item)
            title_l = (src.get("title") or "").lower()
            if not title_l or title_l in {"copyright page", "front matter", "back matter", "index", "contents"}:
                continue
            out.append(src)
        return out

    def lookup(self, ident):
        assert self.http is not None
        doi = normalize_doi(ident.get("doi"))
        if not doi:
            return None
        try:
            data = self.http.request("GET", f"{self.base_url}/works/{doi}")
        except BackendError:
            return None
        item = (data or {}).get("message")
        return self._to_source(item) if item else None


@dataclass
class SemanticScholarBackend(SearchBackend):
    name: str = "semanticscholar"
    api_key: Optional[str] = field(default_factory=lambda: os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or None)
    base_url: str = "https://api.semanticscholar.org/graph/v1"
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _last_call: float = 0.0

    def _throttle(self) -> None:
        # 1 request/second is the documented limit for keyed access.
        with self._lock:
            wait = 1.05 - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        assert self.http is not None
        params: Dict[str, Any] = {
            "query": query,
            "limit": max(1, min(int(k), 100)),
            "fields": "title,abstract,year,authors,venue,externalIds,citationCount,url,publicationTypes",
        }
        if year_from or year_to:
            params["year"] = f"{year_from or ''}-{year_to or ''}"
        headers = {"x-api-key": self.api_key} if self.api_key else None
        self._throttle()
        data = self.http.request("GET", f"{self.base_url}/paper/search", params=params, headers=headers)
        out = []
        for p in (data or {}).get("data") or []:
            ext = p.get("externalIds") or {}
            out.append(
                make_source(
                    title=p.get("title"),
                    kind="paper",
                    backend=self.name,
                    authors=[a.get("name", "") for a in p.get("authors") or []],
                    year=p.get("year"),
                    venue=p.get("venue"),
                    doi=ext.get("DOI"),
                    arxiv_id=ext.get("ArXiv"),
                    url=p.get("url"),
                    abstract=p.get("abstract"),
                    cited_by=p.get("citationCount"),
                    work_type=",".join(p.get("publicationTypes") or []) or None,
                    external_id=p.get("paperId"),
                )
            )
        return out


@dataclass
class ArxivBackend(SearchBackend):
    name: str = "arxiv"
    base_url: str = "https://export.arxiv.org/api/query"
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _last_call: float = 0.0

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        assert self.http is not None
        words = [w for w in re.findall(r"[\w-]+", query) if len(w) > 2][:8]
        if not words:
            return []
        search_query = " AND ".join(f"all:{w}" for w in words)
        with self._lock:  # arXiv asks for >= 3 s between calls
            wait = 3.0 - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()
        text = self.http.request(
            "GET",
            self.base_url,
            params={"search_query": search_query, "max_results": max(1, min(int(k), 50)), "sortBy": "relevance"},
            parse="text",
        )
        ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise BackendError(f"arXiv returned invalid XML: {exc}")
        out = []
        for entry in root.findall("a:entry", ns):
            year_txt = (entry.findtext("a:published", default="", namespaces=ns) or "")[:4]
            year = int(year_txt) if year_txt.isdigit() else None
            if year and ((year_from and year < year_from) or (year_to and year > year_to)):
                continue
            abs_url = entry.findtext("a:id", default="", namespaces=ns)
            out.append(
                make_source(
                    title=" ".join((entry.findtext("a:title", default="", namespaces=ns) or "").split()),
                    kind="paper",
                    backend=self.name,
                    authors=[a.findtext("a:name", default="", namespaces=ns) for a in entry.findall("a:author", ns)],
                    year=year,
                    venue="arXiv",
                    doi=entry.findtext("arxiv:doi", default=None, namespaces=ns),
                    arxiv_id=normalize_arxiv(abs_url),
                    url=abs_url,
                    abstract=entry.findtext("a:summary", default="", namespaces=ns),
                    work_type="preprint",
                    external_id=abs_url,
                )
            )
        return out


@dataclass
class TavilyBackend(SearchBackend):
    name: str = "tavily"
    kind: str = "web"
    api_key: Optional[str] = field(default_factory=lambda: os.environ.get("TAVILY_API_KEY") or None)
    search_depth: str = field(default_factory=lambda: os.environ.get("AUTOGENBOOK_TAVILY_DEPTH", "advanced"))

    def available(self):
        if not self.api_key:
            return False, "TAVILY_API_KEY not set"
        return True, ""

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        assert self.http is not None
        if not self.api_key:
            return []
        data = self.http.request(
            "POST",
            "https://api.tavily.com/search",
            json_body={
                "api_key": self.api_key,
                "query": query,
                "max_results": max(1, min(int(k), 20)),
                "search_depth": self.search_depth,
                "include_answer": False,
                "include_raw_content": False,
            },
        )
        out = []
        for r in (data or {}).get("results") or []:
            url = r.get("url") or ""
            if not (r.get("title") or url):
                continue
            # Scholarly landing pages carry a DOI/arXiv id in the URL; keep it.
            kind = "paper" if (normalize_doi(url) or "arxiv.org/abs" in url) else "web"
            year = None
            if r.get("published_date"):
                year = str(r["published_date"])[:4]
            out.append(
                make_source(
                    title=r.get("title") or url,
                    kind=kind,
                    backend=self.name,
                    year=year,
                    venue=_domain(url),
                    doi=normalize_doi(url),
                    url=url or None,
                    abstract=r.get("content") or "",
                    external_id=url or None,
                )
            )
        return out


@dataclass
class MCPBackend(SearchBackend):
    """Adapter over the existing MCP paper retriever (needs a running gateway)."""

    name: str = "mcp"
    retriever: Any = None

    def __post_init__(self) -> None:
        if self.retriever is None:
            from autogenbook.retrieval.mcp_papers import MCPPaperRetriever

            self.retriever = MCPPaperRetriever()

    def available(self):
        try:
            ok = bool(self.retriever.is_available())
        except Exception as exc:
            return False, str(exc)
        return ok, "" if ok else "MCP gateway not reachable"

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        out = []
        for item in self.retriever.retrieve_all(query, k=k):
            out.append(
                make_source(
                    title=item.title,
                    kind="paper",
                    backend=f"mcp:{item.source}",
                    authors=item.authors,
                    year=item.year,
                    venue=item.venue,
                    doi=item.doi,
                    url=item.url,
                    abstract=item.text,
                    external_id=item.rid,
                )
            )
        return out


def _pages(first: Any, last: Any) -> Optional[str]:
    if not first:
        return None
    return f"{first}–{last}" if last and str(last) != str(first) else str(first)


def _domain(url: str) -> Optional[str]:
    match = re.match(r"https?://([^/]+)", url or "")
    return match.group(1) if match else None


BACKENDS: Dict[str, Callable[..., SearchBackend]] = {
    "openalex": OpenAlexBackend,
    "crossref": CrossrefBackend,
    "semanticscholar": SemanticScholarBackend,
    "arxiv": ArxivBackend,
    "tavily": TavilyBackend,
    "mcp": MCPBackend,
}


def build_backends(names: List[str], http: HttpClient) -> List[SearchBackend]:
    backends: List[SearchBackend] = []
    for raw in names:
        name = raw.strip().lower()
        if not name:
            continue
        if name not in BACKENDS:
            raise ValueError(f"Unknown research backend '{name}'. Known: {', '.join(sorted(BACKENDS))}")
        backend = BACKENDS[name]()
        backend.http = http
        backends.append(backend)
    return backends
