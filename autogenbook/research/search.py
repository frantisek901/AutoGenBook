"""Fan-out search over scholarly backends, web and the local knowledge base."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .scholarly import BackendError, QuotaExceeded, SearchBackend
from .sources import make_source

LogFn = Callable[[str], None]


class KBBackend(SearchBackend):
    """Treat local KB documents (PDF/DOCX/MD...) as sources."""

    def __init__(self, kb: Any, chunks_per_doc: int = 3) -> None:
        super().__init__(name="kb", kind="kb")
        self.kb = kb
        self.chunks_per_doc = chunks_per_doc

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        if sort != "relevance":
            return []
        grouped: Dict[str, List[str]] = {}
        for chunk, _score in self.kb.retrieve(query, k=max(k * 2, 6)):
            path = getattr(chunk, "source_path", "") or ""
            texts = grouped.setdefault(path, [])
            if len(texts) < self.chunks_per_doc:
                texts.append((getattr(chunk, "text", "") or "").strip())
        out = []
        for path, texts in list(grouped.items())[:k]:
            name = Path(path).name
            out.append(
                make_source(
                    title=Path(path).stem.replace("_", " "),
                    kind="kb",
                    backend="kb",
                    venue=f"local: {name}",
                    url=None,
                    abstract="\n...\n".join(t[:1200] for t in texts),
                    external_id=path,
                )
            )
        return out


def run_search(
    queries: List[Dict[str, Any]],
    backends: List[SearchBackend],
    *,
    per_query: int,
    year_from: Optional[int],
    year_to: Optional[int],
    log_path: Path,
    round_no: int,
    cited_pass: bool = True,
    web_per_query: Optional[int] = None,
    log: Optional[LogFn] = None,
) -> Dict[str, Any]:
    """Run every query on every backend. Returns {"hits": [...], "stats": {...}}.

    Backends run in parallel (one thread each); queries within a backend are
    sequential so per-API rate limits are respected. A backend that reports
    an exhausted quota or auth error is disabled for the rest of the round.
    """
    log = log or print
    log_lock = threading.Lock()
    hits: List[Dict[str, Any]] = []
    stats: Dict[str, Dict[str, Any]] = {}

    def _log_line(entry: Dict[str, Any]) -> None:
        with log_lock:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _worker(backend: SearchBackend) -> None:
        st = stats.setdefault(backend.name, {"requests": 0, "hits": 0, "errors": 0, "disabled": None})
        ok, why = backend.available()
        if not ok:
            st["disabled"] = why
            log(f"[RESEARCH] backend {backend.name} skipped: {why}")
            return
        passes = ["relevance"]
        if cited_pass and backend.name in {"openalex"}:
            passes.append("cited")
        k = per_query
        if backend.kind == "web" and web_per_query:
            k = web_per_query
        for q in queries:
            for sort in passes:
                if sort == "cited" and q.get("cited_pass") is False:
                    continue
                t0 = time.time()
                entry: Dict[str, Any] = {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "round": round_no,
                    "query": q["q"],
                    "lang": q.get("lang"),
                    "backend": backend.name,
                    "sort": sort,
                }
                try:
                    results = backend.search(q["q"], k, year_from=year_from, year_to=year_to, sort=sort)
                    st["requests"] += 1
                except (QuotaExceeded, BackendError) as exc:
                    st["errors"] += 1
                    entry.update({"n": 0, "error": str(exc)[:500], "latency_s": round(time.time() - t0, 2)})
                    _log_line(entry)
                    fatal = isinstance(exc, QuotaExceeded) or "(auth)" in str(exc)
                    log(f"[RESEARCH] {backend.name} error for '{q['q'][:60]}': {str(exc)[:200]}")
                    if fatal:
                        st["disabled"] = str(exc)[:300]
                        log(f"[RESEARCH] backend {backend.name} disabled for this round.")
                        return
                    continue
                except Exception as exc:  # parsing bugs etc. must not kill the run
                    st["errors"] += 1
                    entry.update({"n": 0, "error": f"{type(exc).__name__}: {exc}"[:500]})
                    _log_line(entry)
                    continue
                for rank, src in enumerate(results, start=1):
                    src["found_by"] = [
                        {"round": round_no, "query": q["q"], "backend": backend.name, "sort": sort, "rank": rank}
                    ]
                    if q.get("question_ids"):
                        src["found_by"][0]["question_ids"] = list(q["question_ids"])
                with log_lock:
                    hits.extend(results)
                st["hits"] += len(results)
                entry.update({"n": len(results), "latency_s": round(time.time() - t0, 2)})
                _log_line(entry)

    if backends:
        with ThreadPoolExecutor(max_workers=len(backends)) as pool:
            list(pool.map(_worker, backends))
    return {"hits": hits, "stats": stats}
