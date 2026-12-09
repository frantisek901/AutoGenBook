"""LLM stages of research mode: plan, screen, gap queries, extract, synthesise, write."""

from __future__ import annotations

import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from autogenbook.prompts.agent_prompts import render
from autogenbook.retrieval.sanitize import sanitize_context_text
from utils import extract_first_json_object

from .sources import format_authors_short

LogFn = Callable[[str], None]

LANGUAGE_NAMES = {"cs": "Czech", "en": "English", "sk": "Slovak", "de": "German"}
HEADINGS = {
    "cs": {
        "intro": "Úvod a vymezení",
        "debates": "Shody a spory v literatuře",
        "answers": "Odpovědi na výzkumné otázky",
        "gaps": "Mezery ve výzkumu a další směry",
        "conclusion": "Závěr",
    },
    "en": {
        "intro": "Introduction and scope",
        "debates": "Agreements and debates",
        "answers": "Answers to the research questions",
        "gaps": "Research gaps and future directions",
        "conclusion": "Conclusion",
    },
}

_PROMPT_FILES = [
    "plan_system", "plan_user", "screen_system", "screen_user", "gap_system", "gap_user",
    "extract_system", "extract_user", "synthesis_system", "synthesis_user", "review_system", "review_user",
    "outline_system", "outline_user", "section_system", "section_user", "integrate_user", "intro_user", "closing_user",
    "place_user",
]


def load_research_prompts(prompt_dir: Optional[Path] = None) -> Dict[str, str]:
    base = prompt_dir or Path(__file__).resolve().parents[2] / "prompts" / "research"
    prompts: Dict[str, str] = {}
    for name in _PROMPT_FILES:
        path = base / f"{name}.md"
        if not path.exists():
            raise FileNotFoundError(f"Research prompt file not found: {path}")
        prompts[name] = path.read_text(encoding="utf-8")
    return prompts


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get((code or "en").lower(), code or "English")


class LLMRunner:
    """Thread-safe JSON/text calls over a pool of LLM clients.

    Each worker owns one client, so per-client usage counters are not shared
    across threads. Usage is appended to llm_usage.jsonl under a lock.
    """

    def __init__(
        self,
        clients: Sequence[Any],
        *,
        out_dir: Path,
        usage_logger: Optional[Callable[..., None]] = None,
        log: Optional[LogFn] = None,
    ) -> None:
        if not clients:
            raise ValueError("LLMRunner needs at least one client")
        self.clients = list(clients)
        self._pool: "queue.Queue[Any]" = queue.Queue()
        for c in self.clients:
            self._pool.put(c)
        self.out_dir = out_dir
        self.usage_logger = usage_logger
        self.log = log or print
        self._lock = threading.Lock()
        self.calls = 0
        self.failures = 0

    @property
    def workers(self) -> int:
        return len(self.clients)

    def _with_client(self, fn: Callable[[Any], Any]) -> Any:
        client = self._pool.get()
        try:
            return fn(client)
        finally:
            self._pool.put(client)

    def _record(self, client: Any, label: str) -> None:
        with self._lock:
            self.calls += 1
            if self.usage_logger is not None:
                try:
                    self.usage_logger(self.out_dir, label, client, client.get_last_usage(), {"mode": "research"})
                except Exception:
                    pass

    def _dump_raw(self, label: str, content: str) -> None:
        raw_dir = self.out_dir / "llm_raw"
        try:
            raw_dir.mkdir(parents=True, exist_ok=True)
            with self._lock:
                idx = len(list(raw_dir.glob(f"{label}_*.txt"))) + 1
            (raw_dir / f"{label}_{idx:03d}.txt").write_text(content or "", encoding="utf-8")
        except Exception:
            pass

    def text(self, system: str, user: str, *, label: str, max_tokens: Optional[int] = 48000) -> str:
        def _call(client: Any) -> str:
            content = client.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                allow_tools=False,
                max_tokens=max_tokens,
            )
            self._record(client, label)
            return content or ""

        return self._with_client(_call)

    def json(self, system: str, user: str, *, label: str, attempts: int = 3) -> Dict[str, Any]:
        def _call(client: Any) -> Dict[str, Any]:
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            last = ""
            for attempt in range(attempts):
                content = client.chat(messages, allow_tools=False, max_tokens=48000)
                self._record(client, label)
                last = content or ""
                try:
                    return extract_first_json_object(last)
                except Exception:
                    self._dump_raw(label, last)
                    messages = [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                        {"role": "assistant", "content": last[:4000]},
                        {
                            "role": "user",
                            "content": "That was not valid JSON. Reply again with ONLY the JSON object, no prose, no fences.",
                        },
                    ]
            with self._lock:
                self.failures += 1
            raise ValueError(f"{label}: no valid JSON after {attempts} attempts")

        return self._with_client(_call)

    def map_json(
        self,
        jobs: List[Dict[str, Any]],
        *,
        label: str,
        on_result: Callable[[Dict[str, Any], Dict[str, Any]], None],
    ) -> int:
        """Run jobs [{"system","user", ...}] in parallel; returns number of failed jobs."""
        failed = 0
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self.json, j["system"], j["user"], label=label): j for j in jobs}
            for fut in as_completed(futures):
                job = futures[fut]
                try:
                    result = fut.result()
                except Exception as exc:
                    failed += 1
                    self.log(f"[RESEARCH] {label} batch failed: {exc}")
                    continue
                on_result(job, result)
        return failed

    def total_cost_usd(self) -> Optional[float]:
        costs = [getattr(c, "get_total_cost_usd", lambda: None)() for c in self.clients]
        costs = [c for c in costs if c is not None]
        return round(sum(costs), 6) if costs else None

    def total_tokens(self) -> int:
        return sum(int(getattr(c, "get_total_tokens", lambda: 0)()) for c in self.clients)


# ---------------------------------------------------------------------------
# Formatting helpers


def format_questions(plan: Dict[str, Any]) -> str:
    return "\n".join(f"- {q['id']}: {q['text']}" for q in plan.get("research_questions", [])) or "(none)"


def _bullets(items: Iterable[str]) -> str:
    lines = [f"- {i}" for i in items if i]
    return "\n".join(lines) or "(none)"


def _source_block(src: Dict[str, Any], *, abstract_chars: int) -> str:
    abstract = sanitize_context_text(src.get("abstract") or "")[:abstract_chars] or "(no abstract)"
    meta = [
        f"id: {src['id']}",
        f"title: {src.get('title') or '(untitled)'}",
        f"authors: {format_authors_short(src.get('authors') or [])}",
        f"year: {src.get('year') or 'n.d.'}",
        f"venue: {src.get('venue') or 'n/a'}",
        f"type: {src.get('type') or src.get('kind')}",
    ]
    if src.get("cited_by") is not None:
        meta.append(f"cited_by: {src['cited_by']}")
    return "<source>\n" + "\n".join(meta) + f"\nabstract: {abstract}\n</source>"


def _chunks(items: List[Any], size: int) -> List[List[Any]]:
    return [items[i : i + size] for i in range(0, len(items), max(size, 1))]


def _clean_queries(raw: Any, allowed_langs: Sequence[str], valid_qids: Iterable[str]) -> List[Dict[str, Any]]:
    valid = set(valid_qids)
    out: List[Dict[str, Any]] = []
    seen = set()
    for q in raw if isinstance(raw, list) else []:
        if isinstance(q, str):
            q = {"q": q}
        if not isinstance(q, dict):
            continue
        text = " ".join(str(q.get("q") or q.get("query") or "").replace('"', " ").split())
        if not text or len(text) > 200:
            continue
        lang = str(q.get("lang") or allowed_langs[0]).lower()[:2]
        if allowed_langs and lang not in allowed_langs:
            lang = allowed_langs[0]
        norm = text.lower()
        if norm in seen:
            continue
        seen.add(norm)
        qids = [str(x) for x in (q.get("question_ids") or []) if str(x) in valid] if valid else []
        out.append({"q": text, "lang": lang, "question_ids": qids})
    return out


# ---------------------------------------------------------------------------
# Stages


def plan_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    *,
    topic: str,
    given_questions: List[str],
    seeds: List[Dict[str, Any]],
    query_langs: List[str],
    review_language: str,
    queries_per_lang: int = 6,
    max_questions: int = 6,
) -> Dict[str, Any]:
    seed_lines = [f"- {s.get('title')} ({s.get('year') or 'n.d.'})" for s in seeds if s.get("title")]
    user = render(
        prompts["plan_user"],
        topic=topic.strip(),
        given_questions=_bullets(given_questions),
        seeds="\n".join(seed_lines[:30]) or "(none)",
        query_langs=", ".join(query_langs),
        queries_per_lang=str(queries_per_lang),
        max_questions=str(max_questions),
        review_language=review_language,
    )
    data = runner.json(render(prompts["plan_system"]), user, label="research_plan")
    questions = []
    for idx, q in enumerate(data.get("research_questions") or [], start=1):
        text = q.get("text") if isinstance(q, dict) else str(q)
        if text:
            questions.append({"id": f"Q{idx}", "text": str(text).strip()})
    if not questions:
        questions = [{"id": f"Q{i}", "text": t} for i, t in enumerate(given_questions or [topic[:300]], start=1)]
    queries = _clean_queries(data.get("queries"), query_langs, [q["id"] for q in questions])
    if not queries:
        raise ValueError("Plan stage returned no usable search queries.")
    return {
        "title": str(data.get("title") or topic.splitlines()[0][:120]).strip(),
        "review_language": review_language,
        "research_questions": questions,
        "inclusion_criteria": [str(x) for x in data.get("inclusion_criteria") or []],
        "exclusion_criteria": [str(x) for x in data.get("exclusion_criteria") or []],
        "key_concepts": [str(x) for x in data.get("key_concepts") or []],
        "query_langs": list(query_langs),
        "rounds": [{"round": 1, "queries": queries, "searched": False, "source": "plan"}],
    }


def screen_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    sources: List[Dict[str, Any]],
    *,
    batch_size: int,
    on_decision: Callable[[Dict[str, Any]], None],
    abstract_chars: int = 1200,
) -> int:
    """Screen sources in parallel batches; on_decision gets one dict per source."""
    qids = {q["id"] for q in plan.get("research_questions", [])}
    system = render(prompts["screen_system"])
    jobs = []
    for batch in _chunks(sources, batch_size):
        user = render(
            prompts["screen_user"],
            title=plan.get("title", ""),
            questions=format_questions(plan),
            inclusion=_bullets(plan.get("inclusion_criteria", [])),
            exclusion=_bullets(plan.get("exclusion_criteria", [])),
            sources="\n".join(_source_block(s, abstract_chars=abstract_chars) for s in batch),
        )
        jobs.append({"system": system, "user": user, "ids": [s["id"] for s in batch]})

    def _on_result(job: Dict[str, Any], result: Dict[str, Any]) -> None:
        by_id = {}
        for r in result.get("results") or []:
            if isinstance(r, dict) and r.get("id") in job["ids"]:
                by_id[r["id"]] = r
        for sid in job["ids"]:
            r = by_id.get(sid)
            if r is None:
                continue  # left unscreened; retried on resume / next round
            try:
                score = int(round(float(r.get("score", 0))))
            except (TypeError, ValueError):
                score = 0
            on_decision(
                {
                    "id": sid,
                    "score": max(0, min(3, score)),
                    "question_ids": [str(x) for x in r.get("question_ids") or [] if str(x) in qids],
                    "reason": str(r.get("reason") or "")[:400],
                }
            )

    return runner.map_json(jobs, label="research_screen", on_result=_on_result)


def gap_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    coverage: Dict[str, int],
    included: List[Dict[str, Any]],
    *,
    max_queries: int,
) -> Dict[str, Any]:
    used = [q["q"] for r in plan.get("rounds", []) for q in r.get("queries", [])]
    cov_lines = [f"- {q['id']} ({coverage.get(q['id'], 0)} sources): {q['text']}" for q in plan["research_questions"]]
    titles = [f"- {s.get('title')} ({s.get('year') or 'n.d.'})" for s in included[:60]]
    user = render(
        prompts["gap_user"],
        title=plan.get("title", ""),
        coverage="\n".join(cov_lines),
        used_queries=_bullets(used),
        included_titles="\n".join(titles) or "(none)",
        max_queries=str(max_queries),
        query_langs=", ".join(plan.get("query_langs") or ["en"]),
    )
    data = runner.json(render(prompts["gap_system"]), user, label="research_gap")
    used_norm = {u.lower() for u in used}
    queries = [
        q
        for q in _clean_queries(data.get("queries"), plan.get("query_langs") or ["en"], coverage.keys())
        if q["q"].lower() not in used_norm
    ][:max_queries]
    return {"queries": queries, "rationale": str(data.get("rationale") or "")}


def extract_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    sources: List[Dict[str, Any]],
    *,
    batch_size: int,
    on_extract: Callable[[Dict[str, Any]], None],
    abstract_chars: int = 2500,
) -> int:
    system = render(prompts["extract_system"])
    lang = language_name(plan.get("review_language", "en"))
    jobs = []
    for batch in _chunks(sources, batch_size):
        user = render(
            prompts["extract_user"],
            title=plan.get("title", ""),
            questions=format_questions(plan),
            language_name=lang,
            sources="\n".join(_source_block(s, abstract_chars=abstract_chars) for s in batch),
        )
        jobs.append({"system": system, "user": user, "ids": [s["id"] for s in batch]})

    def _on_result(job: Dict[str, Any], result: Dict[str, Any]) -> None:
        for r in result.get("results") or []:
            if not isinstance(r, dict) or r.get("id") not in job["ids"]:
                continue
            findings = r.get("key_findings") or []
            if isinstance(findings, str):
                findings = [findings]
            on_extract(
                {
                    "id": r["id"],
                    "summary": str(r.get("summary") or "").strip(),
                    "key_findings": [str(f) for f in findings if f][:6],
                    "method": r.get("method") or None,
                    "contribution": r.get("contribution") or None,
                    "limitations": r.get("limitations") or None,
                }
            )

    return runner.map_json(jobs, label="research_extract", on_result=_on_result)


def format_notes(sources: List[Dict[str, Any]], extracts: Dict[str, Dict[str, Any]], *, max_chars: int = 120000) -> str:
    blocks = []
    total = 0
    for src in sources:
        ex = extracts.get(src["id"], {})
        lines = [
            f"[{src['cite_key']}] {format_authors_short(src.get('authors') or [])} ({src.get('year') or 'n.d.'}). "
            f"{src.get('title')}. {src.get('venue') or ''}".strip(),
        ]
        if ex.get("summary"):
            lines.append(f"  summary: {ex['summary']}")
        else:
            lines.append(f"  abstract: {sanitize_context_text(src.get('abstract') or '')[:600] or '(none)'}")
        for f in ex.get("key_findings") or []:
            lines.append(f"  - {f}")
        if ex.get("method"):
            lines.append(f"  method: {ex['method']}")
        if ex.get("contribution"):
            lines.append(f"  contribution: {ex['contribution']}")
        if ex.get("limitations"):
            lines.append(f"  limitations: {ex['limitations']}")
        block = "\n".join(lines)
        if total + len(block) > max_chars:
            break
        blocks.append(block)
        total += len(block) + 1
    return "\n".join(blocks)


def _filter_keys(keys: Any, valid: set[str]) -> List[str]:
    if isinstance(keys, str):
        keys = [keys]
    return [str(k).lstrip("@") for k in keys or [] if str(k).lstrip("@") in valid]


def synthesis_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    notes: str,
    valid_keys: set[str],
) -> Dict[str, Any]:
    user = render(
        prompts["synthesis_user"],
        title=plan.get("title", ""),
        questions=format_questions(plan),
        language_name=language_name(plan.get("review_language", "en")),
        notes=notes,
    )
    data = runner.json(render(prompts["synthesis_system"]), user, label="research_synthesis")
    dropped: List[str] = []

    def _clean_list(items: Any, text_field: str) -> List[Dict[str, Any]]:
        out = []
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            raw = it.get("cite_keys") or []
            keys = _filter_keys(raw, valid_keys)
            dropped.extend(str(k) for k in (raw if isinstance(raw, list) else [raw]) if str(k).lstrip("@") not in valid_keys)
            clean = dict(it)
            clean["cite_keys"] = keys
            if clean.get(text_field):
                out.append(clean)
        return out

    result = {
        "themes": _clean_list(data.get("themes"), "title"),
        "agreements": _clean_list(data.get("agreements"), "point"),
        "disagreements": _clean_list(data.get("disagreements"), "point"),
        "gaps": _clean_list(data.get("gaps"), "point"),
        "answers": _clean_list(data.get("answers"), "answer"),
        "methodological_notes": str(data.get("methodological_notes") or ""),
        "future_research": [str(x) for x in data.get("future_research") or []],
        "dropped_cite_keys": sorted(set(dropped)),
    }
    return result


def review_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    synthesis: Dict[str, Any],
    notes: str,
    *,
    target_words: int,
) -> str:
    lang = plan.get("review_language", "en")
    h = HEADINGS.get(lang, HEADINGS["en"])
    syn = {k: v for k, v in synthesis.items() if k not in ("dropped_cite_keys", "included_ids")}
    user = render(
        prompts["review_user"],
        language_name=language_name(lang),
        title=plan.get("title", ""),
        questions=format_questions(plan),
        synthesis=json.dumps(syn, ensure_ascii=False, indent=1),
        notes=notes,
        target_words=str(target_words),
        h_intro=h["intro"],
        h_debates=h["debates"],
        h_answers=h["answers"],
        h_gaps=h["gaps"],
        h_conclusion=h["conclusion"],
    )
    text = runner.text(render(prompts["review_system"]), user, label="research_review")
    return text.strip()


# ---------------------------------------------------------------------------
# Long-form (hierarchical) review for large source sets


def _score(src: Dict[str, Any]) -> int:
    return int((src.get("screen") or {}).get("score") or 0)


def _short_summary(src: Dict[str, Any], extracts: Dict[str, Dict[str, Any]], chars: int = 220) -> str:
    ex = extracts.get(src["id"], {})
    text = ex.get("summary") or sanitize_context_text(src.get("abstract") or "") or ""
    text = " ".join(text.split())
    return text[:chars] + ("…" if len(text) > chars else "")


def catalogue(sources: List[Dict[str, Any]], extracts: Dict[str, Dict[str, Any]]) -> str:
    lines = []
    for s in sources:
        qids = ",".join((s.get("screen") or {}).get("question_ids") or [])
        lines.append(
            f"[{s['cite_key']}] (rel {_score(s)}; {qids}) {format_authors_short(s.get('authors') or [], max_names=2)} "
            f"({s.get('year') or 'n.d.'}). {s.get('title')} — {_short_summary(s, extracts)}"
        )
    return "\n".join(lines)


def outline_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    sources: List[Dict[str, Any]],
    extracts: Dict[str, Dict[str, Any]],
    *,
    min_themes: int,
    max_themes: int,
) -> Dict[str, Any]:
    """Group all sources into themes; every source gets exactly one home theme."""
    user = render(
        prompts["outline_user"],
        title=plan.get("title", ""),
        questions=format_questions(plan),
        language_name=language_name(plan.get("review_language", "en")),
        n_sources=str(len(sources)),
        catalogue=catalogue(sources, extracts),
        min_themes=str(min_themes),
        max_themes=str(max_themes),
    )
    data = runner.json(render(prompts["outline_system"]), user, label="research_outline")
    by_key = {s["cite_key"]: s for s in sources}
    assigned: set[str] = set()
    themes: List[Dict[str, Any]] = []
    for idx, t in enumerate(data.get("themes") or [], start=1):
        if not isinstance(t, dict) or not t.get("title"):
            continue
        keys = []
        for k in t.get("cite_keys") or []:
            k = str(k).lstrip("@")
            if k in by_key and k not in assigned:
                keys.append(k)
                assigned.add(k)
        themes.append({
            "id": f"T{idx:02d}",
            "title": str(t["title"]).strip(),
            "summary": str(t.get("summary") or ""),
            "question_ids": [str(q) for q in t.get("question_ids") or []],
            "cite_keys": keys,
        })
    if not themes:
        raise ValueError("Outline stage returned no themes.")
    # Sources the model left out: ask it to place them (batched), then fall back to question overlap.
    unplaced = [s for s in sources if s["cite_key"] not in assigned]
    n_unplaced_first = len(unplaced)
    theme_list = "\n".join(f"{t['id']}: {t['title']} — {t['summary'][:200]}" for t in themes)
    theme_by_id = {t["id"]: t for t in themes}
    for i in range(0, len(unplaced), 80):
        batch = unplaced[i : i + 80]
        try:
            res = runner.json(
                render(prompts["outline_system"]),
                render(prompts["place_user"], themes=theme_list, catalogue=catalogue(batch, extracts)),
                label="research_place",
            )
        except Exception:
            continue
        for a in res.get("assignments") or []:
            if not isinstance(a, dict):
                continue
            k = str(a.get("cite_key") or "").lstrip("@")
            t = theme_by_id.get(str(a.get("theme_id") or ""))
            if t is not None and k in by_key and k not in assigned:
                t["cite_keys"].append(k)
                assigned.add(k)
    unplaced = [s for s in sources if s["cite_key"] not in assigned]
    for s in unplaced:
        qids = set((s.get("screen") or {}).get("question_ids") or [])
        best = max(themes, key=lambda t: (len(qids & set(t["question_ids"])), -len(t["cite_keys"])))
        best["cite_keys"].append(s["cite_key"])
    themes = [t for t in themes if t["cite_keys"]]
    return {
        "themes": themes,
        "storyline": str(data.get("storyline") or ""),
        "unplaced_by_model": n_unplaced_first,
        "placed_by_overlap": len(unplaced),
    }


def outline_text(outline: Dict[str, Any]) -> str:
    return "\n".join(f"{i}. {t['title']} — {t['summary'][:300]}" for i, t in enumerate(outline["themes"], start=1))


def section_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    outline: Dict[str, Any],
    theme: Dict[str, Any],
    by_key: Dict[str, Dict[str, Any]],
    extracts: Dict[str, Dict[str, Any]],
    *,
    target_words: int,
    integrate_rounds: int = 2,
) -> Dict[str, Any]:
    """Write one chapter; core = relevance 3, supplementary = relevance 2. Returns {text, uncited}."""
    from .render import validate_citations

    srcs = [by_key[k] for k in theme["cite_keys"] if k in by_key]
    core = [s for s in srcs if _score(s) >= 3]
    supp = [s for s in srcs if _score(s) < 3]
    lang = language_name(plan.get("review_language", "en"))
    qmap = {q["id"]: q["text"] for q in plan.get("research_questions", [])}
    user = render(
        prompts["section_user"],
        language_name=lang,
        title=plan.get("title", ""),
        questions=format_questions(plan),
        outline=outline_text(outline),
        theme_title=theme["title"],
        theme_summary=theme.get("summary") or "",
        theme_questions=", ".join(f"{q} ({qmap.get(q, '')[:80]})" for q in theme.get("question_ids") or []) or "-",
        core_notes=format_notes(core, extracts, max_chars=10**7) or "(none)",
        supp_notes=format_notes(supp, extracts, max_chars=10**7) or "(none)",
        target_words=str(target_words),
    )
    system = render(prompts["section_system"])
    text = runner.text(system, user, label="research_section").strip()
    own = {s["cite_key"] for s in srcs}
    all_valid = set(by_key)
    for _ in range(integrate_rounds):
        _, _, used = validate_citations(text, all_valid)
        missing = [by_key[k] for k in theme["cite_keys"] if k in own and k not in used]
        if not missing:
            break
        revised = runner.text(
            system,
            render(
                prompts["integrate_user"],
                language_name=lang,
                section=text,
                notes=format_notes(missing, extracts, max_chars=10**7),
            ),
            label="research_integrate",
        ).strip()
        if len(revised) > 0.6 * len(text):  # guard against truncated rewrites
            text = revised
        else:
            break
    _, _, used = validate_citations(text, all_valid)
    uncited = [k for k in theme["cite_keys"] if k not in used]
    if not text.lstrip().startswith("## "):
        text = f"## {theme['title']}\n\n{text}"
    return {"text": text, "uncited": uncited}


def intro_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    outline: Dict[str, Any],
    topic: str,
    some_keys: List[str],
    *,
    target_words: int,
) -> str:
    lang = plan.get("review_language", "en")
    h = HEADINGS.get(lang, HEADINGS["en"])
    user = render(
        prompts["intro_user"],
        language_name=language_name(lang),
        title=plan.get("title", ""),
        topic=topic[:6000],
        questions=format_questions(plan),
        outline=outline_text(outline),
        storyline=outline.get("storyline") or "",
        h_intro=h["intro"],
        target_words=str(target_words),
        some_keys=", ".join(some_keys[:40]),
    )
    return runner.text(render(prompts["section_system"]), user, label="research_intro").strip()


def closing_stage(
    runner: LLMRunner,
    prompts: Dict[str, str],
    plan: Dict[str, Any],
    chapters: str,
    *,
    target_words: int,
) -> str:
    lang = plan.get("review_language", "en")
    h = HEADINGS.get(lang, HEADINGS["en"])
    user = render(
        prompts["closing_user"],
        language_name=language_name(lang),
        title=plan.get("title", ""),
        questions=format_questions(plan),
        chapters=chapters,
        h_debates=h["debates"],
        h_answers=h["answers"],
        h_gaps=h["gaps"],
        h_conclusion=h["conclusion"],
        target_words=str(target_words),
    )
    return runner.text(render(prompts["section_system"]), user, label="research_closing").strip()
