"""Research mode (--mode research): literature search and review (rešerše).

Stages (each writes an artefact into --out-dir; --resume skips finished work):

  1 plan        plan.json           research questions + search queries (LLM)
  2 search      search_log.jsonl    OpenAlex / Crossref / Tavily / ... per query
  3 dedupe      sources.json        canonical, de-duplicated source pool
  4 screen      screening.jsonl     relevance 0-3 per source (mini LLM, batched, parallel)
    gap loop                        new queries for under-covered questions, back to 2
  5 extract     extracts.jsonl      structured notes per included source (mini LLM)
  6 synthesise  synthesis.json      themes, debates, gaps, answers (default LLM)
  7 write       review_body.md      review prose with Pandoc [@key] citations (default LLM)
  8 render      review.md/.docx/.pdf, bibliography.md, refs.bib, sources.csv

See docs/research_mode_design.md.
"""

from __future__ import annotations

import json
import os
import re
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from autogenbook.llm_usage import log_usage, write_run_meta
from autogenbook.prompts.registry import set_prompt_registry
from autogenbook.research import render as R
from autogenbook.research.llm_steps import (
    LLMRunner,
    extract_stage,
    format_notes,
    gap_stage,
    load_research_prompts,
    plan_stage,
    review_stage,
    screen_stage,
    synthesis_stage,
)
from autogenbook.research.scholarly import HttpClient, build_backends
from autogenbook.research.search import KBBackend, run_search
from autogenbook.research.sources import (
    SourcePool,
    apply_year_filter,
    is_excluded,
    load_seed_file,
    make_source,
    metadata_score,
)

DEFAULT_INPUT = "input/research/research_input.txt"


def default_backends() -> str:
    names = ["openalex", "crossref", "tavily"]
    if os.environ.get("SEMANTIC_SCHOLAR_API_KEY"):
        names.append("semanticscholar")
    return ",".join(names)


@dataclass
class ResearchConfig:
    out_dir: Path
    input_path: Optional[Path]
    topic_inline: Optional[str]
    review_language: Optional[str]
    query_langs: List[str]
    backends: List[str]
    max_sources: int = 40
    per_query: int = 25
    web_per_query: int = 8
    rounds: int = 2
    min_per_question: int = 4
    min_score: int = 2
    queries_per_lang: int = 6
    gap_queries: int = 6
    year_from: Optional[int] = None
    year_to: Optional[int] = None
    seed_path: Optional[Path] = None
    exclude_path: Optional[Path] = None
    sources_only: bool = False
    dry_run: bool = False
    resume: bool = False
    workers: int = 4
    screen_batch: int = 10
    extract_batch: int = 5
    target_words: int = 3000
    cited_pass: bool = True
    csl: Optional[str] = None
    formats: List[str] = field(default_factory=lambda: ["docx", "pdf", "rendered_md"])
    kb_dir: Optional[Path] = None
    rebuild_kb: bool = False
    max_web_share: float = 0.25


def config_from_args(args: Any, out_dir: Path) -> ResearchConfig:
    def _get(name: str, default: Any = None) -> Any:
        value = getattr(args, name, None)
        return default if value is None else value

    input_raw = _get("research_input")
    topic_inline = _get("research_topic")
    input_path = None
    if input_raw:
        input_path = Path(input_raw).expanduser()
    elif not topic_inline:
        input_path = Path(DEFAULT_INPUT)
    formats: List[str] = ["rendered_md"]
    if _get("research_docx", True) and not _get("no_docx", False):
        formats.insert(0, "docx")
    if not _get("no_pdf", False):
        formats.insert(1 if "docx" in formats else 0, "pdf")
    langs = [x.strip().lower() for x in str(_get("research_query_langs", "en")).split(",") if x.strip()]
    return ResearchConfig(
        out_dir=out_dir,
        input_path=input_path,
        topic_inline=topic_inline,
        review_language=_get("research_language"),
        query_langs=langs or ["en"],
        backends=[b.strip() for b in str(_get("research_backends") or default_backends()).split(",") if b.strip()],
        max_sources=int(_get("research_max_sources", 40)),
        per_query=int(_get("research_per_query", 25)),
        web_per_query=int(_get("research_web_per_query", 8)),
        rounds=max(1, int(_get("research_rounds", 2))),
        min_per_question=int(_get("research_min_per_question", 4)),
        min_score=int(_get("research_min_score", 2)),
        queries_per_lang=int(_get("research_queries_per_lang", 6)),
        year_from=_get("research_year_from"),
        year_to=_get("research_year_to"),
        seed_path=Path(_get("research_seed")).expanduser() if _get("research_seed") else None,
        exclude_path=Path(_get("research_exclude")).expanduser() if _get("research_exclude") else None,
        sources_only=bool(_get("research_sources_only", False)),
        dry_run=bool(_get("research_dry_run", False)),
        resume=bool(_get("resume", False)),
        workers=max(1, int(_get("research_workers", 4))),
        target_words=int(_get("research_words", 3000)),
        cited_pass=not bool(_get("research_no_cited_pass", False)),
        csl=resolve_csl(_get("research_csl")),
        formats=formats,
        kb_dir=Path(_get("kb_dir")).expanduser() if _get("kb_dir") else None,
        rebuild_kb=bool(_get("rebuild_kb", False)),
    )


_CSL_DIR = Path(__file__).resolve().parents[1] / "templates" / "csl"
_CSL_ALIASES = {"iso690": "iso690-author-date-cs.csl", "iso690-cs": "iso690-author-date-cs.csl"}


def resolve_csl(value: Optional[str]) -> Optional[str]:
    """`iso690` -> bundled ČSN ISO 690 (author-date, Czech) style; paths are made absolute."""
    if not value:
        return None
    if value.lower() in _CSL_ALIASES:
        return str(_CSL_DIR / _CSL_ALIASES[value.lower()])
    path = Path(value).expanduser()
    return str(path.resolve()) if path.exists() else value


# ---------------------------------------------------------------------------
# Input parsing


def parse_research_input(text: str) -> Dict[str, Any]:
    """Free text with optional header lines:

    Title: ...            Language: cs|en        Years: 2010-2026
    Questions:            (followed by "- ..." or "Q1: ..." lines)
    """
    result: Dict[str, Any] = {"topic": text.strip(), "questions": [], "language": None, "title": None,
                              "year_from": None, "year_to": None}
    in_questions = False
    for raw in text.splitlines():
        line = raw.strip()
        low = line.lower()
        if re.match(r"^(language|jazyk)\s*:", low):
            result["language"] = line.split(":", 1)[1].strip().lower()[:2] or None
            in_questions = False
        elif re.match(r"^(title|název|nazev)\s*:", low):
            result["title"] = line.split(":", 1)[1].strip() or None
            in_questions = False
        elif re.match(r"^(years|roky|období|obdobi)\s*:", low):
            m = re.findall(r"\d{4}", line)
            if m:
                result["year_from"] = int(m[0])
                result["year_to"] = int(m[1]) if len(m) > 1 else None
            in_questions = False
        elif re.match(r"^(questions|research questions|výzkumné otázky|vyzkumne otazky|otázky|otazky)\s*:", low):
            in_questions = True
            rest = line.split(":", 1)[1].strip()
            if rest:
                result["questions"].append(rest)
        elif in_questions:
            if not line:
                in_questions = False
                continue
            q = re.sub(r"^(?:[-*•]|\d+[.)]|Q\d+\s*[:.)-])\s*", "", line).strip()
            if q:
                result["questions"].append(q)
    return result


# ---------------------------------------------------------------------------
# Persistence helpers


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _append_jsonl(path: Path, entry: Dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Selection


def coverage_by_question(pool: SourcePool, plan: Dict[str, Any], statuses=("relevant", "included", "reserve")) -> Dict[str, int]:
    cov = {q["id"]: 0 for q in plan.get("research_questions", [])}
    for s in pool:
        if s.get("status") in statuses:
            for qid in (s.get("screen") or {}).get("question_ids") or []:
                if qid in cov:
                    cov[qid] += 1
    return cov


def select_sources(pool: SourcePool, plan: Dict[str, Any], cfg: ResearchConfig) -> List[Dict[str, Any]]:
    """Pick the final source set: seeds, then per-question minimum, then best overall."""
    relevant = [s for s in pool if s.get("status") in ("relevant", "included", "reserve")]

    def _rank(s: Dict[str, Any]) -> Tuple:
        score = (s.get("screen") or {}).get("score") or 0
        return (bool(s.get("seed")), score, metadata_score(s))

    relevant.sort(key=_rank, reverse=True)
    chosen: List[Dict[str, Any]] = []
    chosen_ids: set[str] = set()
    web_cap = max(3, int(cfg.max_sources * cfg.max_web_share))
    web_count = 0

    def _take(s: Dict[str, Any]) -> bool:
        nonlocal web_count
        if s["id"] in chosen_ids or len(chosen) >= cfg.max_sources:
            return False
        if s.get("kind") == "web" and not s.get("seed"):
            if web_count >= web_cap:
                return False
            web_count += 1
        chosen.append(s)
        chosen_ids.add(s["id"])
        return True

    for s in relevant:
        if s.get("seed"):
            _take(s)
    for q in plan.get("research_questions", []):
        have = sum(1 for s in chosen if q["id"] in ((s.get("screen") or {}).get("question_ids") or []))
        for s in relevant:
            if have >= cfg.min_per_question:
                break
            if q["id"] in ((s.get("screen") or {}).get("question_ids") or []) and _take(s):
                have += 1
    for s in relevant:
        _take(s)
    for s in relevant:
        s["status"] = "included" if s["id"] in chosen_ids else "reserve"
    chosen.sort(key=_rank, reverse=True)
    return chosen


# ---------------------------------------------------------------------------
# Main entry


def _log_fn(logger: Any):
    def _log(msg: str) -> None:
        if logger is not None:
            try:
                logger.info(msg)
                return
            except Exception:
                pass
        print(msg, flush=True)

    return _log


def _make_llm(model: str) -> Any:
    from openrouter_llm import LLMConfig, OpenRouterLLM

    return OpenRouterLLM(LLMConfig(model=model))


def run_research(args: Any, run_ctx: Any, logger: Any, *, llm_factory=None, http: Optional[HttpClient] = None,
                 backends: Optional[list] = None) -> int:
    """Entry point used by the orchestrator. llm_factory/http/backends are test hooks."""
    log = _log_fn(logger)
    started = datetime.now(timezone.utc)
    out_dir = Path(run_ctx.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config_from_args(args, out_dir)
    status, error = "error", None
    counts: Dict[str, Any] = {}
    runners: List[LLMRunner] = []
    try:
        rc = _run(cfg, args, log, counts, runners, llm_factory=llm_factory, http=http, backends=backends)
        status = "ok" if rc == 0 else "failed"
        return rc
    except KeyboardInterrupt:
        status, error = "interrupted", "KeyboardInterrupt"
        log("[RESEARCH] Interrupted. Re-run with --resume to continue.")
        return 130
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        log(f"[RESEARCH] ERROR: {error}")
        log(traceback.format_exc())
        log("[RESEARCH] Finished stages are saved; fix the problem and re-run with --resume.")
        return 1
    finally:
        cost = None
        tokens = 0
        for r in runners:
            c = r.total_cost_usd()
            if c is not None:
                cost = (cost or 0.0) + c
            tokens += r.total_tokens()
        try:
            write_run_meta(
                run_ctx=run_ctx,
                args=args,
                started_at=started,
                finished_at=datetime.now(timezone.utc),
                status=status,
                error=error,
                models={"default": getattr(runners[0].clients[0].config, "model", None) if runners else None,
                        "mini": getattr(runners[1].clients[0].config, "model", None) if len(runners) > 1 else None},
                token_totals={"total_tokens": tokens},
                cost_totals_usd={"total": cost},
                extra={"research": counts},
            )
        except Exception as exc:
            log(f"[RESEARCH] could not write run_meta.json: {exc}")
        if cost is not None or tokens:
            log(f"[RESEARCH] LLM usage: {tokens} tokens, cost ≈ {f'{cost:.2f}' if cost is not None else 'n/a'} USD")


def _run(cfg: ResearchConfig, args: Any, log, counts: Dict[str, Any], runners: List[LLMRunner], *,
         llm_factory=None, http=None, backends=None) -> int:
    out = cfg.out_dir
    paths = {
        "plan": out / "plan.json",
        "search_log": out / "search_log.jsonl",
        "sources": out / "sources.json",
        "screening": out / "screening.jsonl",
        "extracts": out / "extracts.jsonl",
        "synthesis": out / "synthesis.json",
        "body": out / "review_body.md",
    }
    if not cfg.resume:
        stale = [p for p in paths.values() if p.exists()]
        if stale:
            backup = out / f"_previous_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            backup.mkdir(parents=True, exist_ok=True)
            for p in stale:
                p.replace(backup / p.name)
            log(f"[RESEARCH] {out} contained an earlier research run; its artefacts were moved to {backup}. "
                "Use --resume to continue a run instead.")

    # ---- input ---------------------------------------------------------------
    if cfg.topic_inline:
        raw_text = cfg.topic_inline
    else:
        assert cfg.input_path is not None
        if not cfg.input_path.exists():
            log(f"[RESEARCH] Input file not found: {cfg.input_path}. Use --research-input PATH or --research-topic TEXT.")
            return 2
        raw_text = cfg.input_path.read_text(encoding="utf-8")
    parsed = parse_research_input(raw_text)
    if len(parsed["topic"]) < 10:
        log("[RESEARCH] Topic description is empty or too short.")
        return 2
    review_language = (cfg.review_language or parsed["language"] or "en").lower()[:2]
    year_from = cfg.year_from or parsed["year_from"]
    year_to = cfg.year_to or parsed["year_to"]
    counts["year_range"] = (
        f"; {'roky' if review_language == 'cs' else 'years'} {year_from or '…'}–{year_to or '…'}"
        if (year_from or year_to)
        else ""
    )
    counts["min_score"] = cfg.min_score

    # ---- LLMs ----------------------------------------------------------------
    from autogenbook.providers import default_model, mini_model

    factory = llm_factory or _make_llm
    prompts = load_research_prompts()
    set_prompt_registry("research", prompts)
    main_runner = LLMRunner([factory(default_model())], out_dir=out, usage_logger=log_usage, log=log)
    mini_runner = LLMRunner([factory(mini_model()) for _ in range(cfg.workers)], out_dir=out,
                            usage_logger=log_usage, log=log)
    runners.extend([main_runner, mini_runner])
    log(f"[RESEARCH] models: default={default_model()} mini={mini_model()} workers={cfg.workers}")

    # ---- backends ------------------------------------------------------------
    http = http or HttpClient()
    if backends is None:
        backends = build_backends(cfg.backends, http)
    if cfg.kb_dir:
        from rag_kb import KnowledgeBase

        log(f"[RESEARCH] building KB from {cfg.kb_dir} ...")
        kb = KnowledgeBase.build_from_directory(cfg.kb_dir, cache_dir=out / ".kb_cache", force_rebuild=cfg.rebuild_kb)
        backends = list(backends) + [KBBackend(kb)]
    available = []
    for b in backends:
        ok, why = b.available()
        log(f"[RESEARCH] backend {b.name}: {'ok' if ok else 'unavailable (' + why + ')'}")
        if ok:
            available.append(b)
    external = [b for b in available if b.name != "kb"]
    if not external:
        log("[RESEARCH] No external search backend is available; a research run without web search makes no sense. "
            "Check network / TAVILY_API_KEY / --research-backends.")
        return 3
    if "openalex" in [b.name for b in available] and not os.environ.get("OPENALEX_API_KEY"):
        log("[RESEARCH] note: OPENALEX_API_KEY not set - OpenAlex allows ~100 searches/day per IP without a key "
            "(free key: https://openalex.org/settings/api).")
    counts["backends_used"] = [b.name for b in available]

    # ---- seeds / exclusions --------------------------------------------------
    seeds: List[Dict[str, Any]] = []
    if cfg.seed_path:
        seeds = _resolve_seeds(load_seed_file(cfg.seed_path), available, log)
        log(f"[RESEARCH] seeds: {len(seeds)} resolved from {cfg.seed_path}")
    exclusions = load_seed_file(cfg.exclude_path) if cfg.exclude_path else []

    # ---- 1 plan --------------------------------------------------------------
    plan = _read_json(paths["plan"], None) if cfg.resume else None
    if plan is None:
        log("[RESEARCH] stage 1/8: planning research questions and queries ...")
        plan = plan_stage(
            main_runner,
            prompts,
            topic=parsed["topic"],
            given_questions=parsed["questions"],
            seeds=seeds,
            query_langs=cfg.query_langs,
            review_language=review_language,
            queries_per_lang=cfg.queries_per_lang,
        )
        if parsed["title"]:
            plan["title"] = parsed["title"]
        _write_json(paths["plan"], plan)
    else:
        log("[RESEARCH] stage 1/8: plan.json loaded (resume)")
    for q in plan["research_questions"]:
        log(f"[RESEARCH]   {q['id']}: {q['text']}")

    # ---- pool ----------------------------------------------------------------
    pool = SourcePool(_read_json(paths["sources"], []) if cfg.resume else [])
    for s in seeds:
        s["seed"] = True
        s["kind"] = s.get("kind") or "seed"
        rec, _ = pool.add(s)
        rec["seed"] = True
    screened: Dict[str, Dict[str, Any]] = {d["id"]: d for d in _read_jsonl(paths["screening"])}
    hits_total = int(plan.get("hits_total", 0))

    def _save_pool() -> None:
        _write_json(paths["sources"], pool.sources)

    def _apply_decision(src: Dict[str, Any], d: Dict[str, Any]) -> None:
        src["screen"] = {k: d[k] for k in ("score", "question_ids", "reason") if k in d}
        if src.get("seed"):
            src["status"] = "relevant"
        else:
            src["status"] = "relevant" if d["score"] >= cfg.min_score else "excluded"

    for sid, d in screened.items():
        src = pool.by_id().get(sid)
        if src is not None and src.get("status") == "candidate":
            _apply_decision(src, d)

    # ---- 2-4 search / screen rounds -----------------------------------------
    stop_reason = "max rounds"
    round_no = 0
    while True:
        round_no += 1
        if round_no > len(plan["rounds"]):
            break
        rinfo = plan["rounds"][round_no - 1]
        if not rinfo.get("searched"):
            log(f"[RESEARCH] stage 2/8: round {round_no} - searching {len(rinfo['queries'])} queries "
                f"on {', '.join(b.name for b in available)} ...")
            res = run_search(
                rinfo["queries"], available, per_query=cfg.per_query, year_from=year_from, year_to=year_to,
                log_path=paths["search_log"], round_no=round_no, cited_pass=cfg.cited_pass,
                web_per_query=cfg.web_per_query, log=log,
            )
            new = 0
            for hit in res["hits"]:
                if not apply_year_filter(hit, year_from, year_to):
                    continue
                rec, is_new = pool.add(hit)
                if is_new:
                    new += 1
                    if is_excluded(rec, exclusions):
                        rec["status"] = "excluded"
                        rec["screen"] = {"score": 0, "question_ids": [], "reason": "user exclusion list"}
            hits_total += len(res["hits"])
            rinfo["searched"] = True
            rinfo["stats"] = res["stats"]
            rinfo["new_sources"] = new
            plan["hits_total"] = hits_total
            _write_json(paths["plan"], plan)
            _save_pool()
            log(f"[RESEARCH] stage 3/8: {len(res['hits'])} hits, {new} new unique sources (pool {len(pool)})")
            if round_no == 1 and not res["hits"] and len(pool) == 0:
                log("[RESEARCH] All searches returned nothing. See search_log.jsonl for backend errors.")
                return 3
        if cfg.dry_run:
            stop_reason = "dry run"
            break

        todo = [s for s in pool if s.get("status") == "candidate" and s["id"] not in screened]
        if todo:
            log(f"[RESEARCH] stage 4/8: screening {len(todo)} sources "
                f"({cfg.screen_batch}/batch, {cfg.workers} parallel) ...")
            by_id = pool.by_id()
            done = [0]

            def _on_decision(d: Dict[str, Any]) -> None:
                screened[d["id"]] = d
                _append_jsonl(paths["screening"], d)
                _apply_decision(by_id[d["id"]], d)
                done[0] += 1
                if done[0] % 50 == 0:
                    _save_pool()
                    log(f"[RESEARCH]   screened {done[0]}/{len(todo)}")

            failed = screen_stage(mini_runner, prompts, plan, todo, batch_size=cfg.screen_batch,
                                  on_decision=_on_decision)
            _save_pool()
            if failed:
                log(f"[RESEARCH] {failed} screening batches failed; those sources stay unscreened (retry with --resume).")
        cov = coverage_by_question(pool, plan)
        log("[RESEARCH] coverage: " + ", ".join(f"{k}={v}" for k, v in cov.items()))
        if round_no >= cfg.rounds:
            stop_reason = "max rounds"
            break
        # No early stop on "enough sources": the gap round targets the weakest
        # questions and is what makes the review thorough. Use --research-rounds 1
        # for a quick single-round run.
        if len(plan["rounds"]) <= round_no:
            relevant = [s for s in pool if s.get("status") in ("relevant", "included", "reserve")]
            gap = gap_stage(mini_runner, prompts, plan, cov, relevant, max_queries=cfg.gap_queries)
            if not gap["queries"]:
                stop_reason = "no new queries"
                break
            log(f"[RESEARCH] gap round {round_no + 1}: {len(gap['queries'])} new queries ({gap['rationale'][:120]})")
            plan["rounds"].append({"round": round_no + 1, "queries": gap["queries"], "searched": False,
                                   "source": "gap", "rationale": gap["rationale"]})
            _write_json(paths["plan"], plan)
    plan["stop_reason"] = stop_reason
    _write_json(paths["plan"], plan)

    counts.update({
        "hits_total": hits_total,
        "unique": len(pool),
        "screened": len(screened),
        "relevant": sum(1 for s in pool if s.get("status") in ("relevant", "included", "reserve")),
        "rounds": len([r for r in plan["rounds"] if r.get("searched")]),
        "stop_reason": stop_reason,
    })

    if cfg.dry_run:
        _report_dry_run(plan, pool, log)
        R.write_sources_csv(pool.sources, out / "sources.csv")
        return 0

    # ---- selection -------------------------------------------------------------
    included = select_sources(pool, plan, cfg)
    _save_pool()
    R.write_sources_csv(pool.sources, out / "sources.csv")
    counts["included"] = len(included)
    log(f"[RESEARCH] selected {len(included)} sources (of {counts['relevant']} relevant, {len(pool)} unique)")
    if not included:
        log("[RESEARCH] No relevant sources found. Broaden the topic, add --research-query-langs, or lower --research-min-score.")
        return 4
    R.write_bibtex(included, out / "refs.bib")
    if cfg.sources_only:
        log(f"[RESEARCH] --research-sources-only: stopping after screening. See {out / 'sources.csv'}")
        return 0

    # ---- 5 extract -----------------------------------------------------------
    extracts: Dict[str, Dict[str, Any]] = {e["id"]: e for e in _read_jsonl(paths["extracts"])}
    todo = [s for s in included if s["id"] not in extracts]
    if todo:
        log(f"[RESEARCH] stage 5/8: extracting notes from {len(todo)} sources ...")

        def _on_extract(e: Dict[str, Any]) -> None:
            extracts[e["id"]] = e
            _append_jsonl(paths["extracts"], e)

        failed = extract_stage(mini_runner, prompts, plan, todo, batch_size=cfg.extract_batch, on_extract=_on_extract)
        if failed:
            log(f"[RESEARCH] {failed} extraction batches failed; synthesis falls back to abstracts for those sources.")
    notes = format_notes(included, extracts)
    valid_keys = {s["cite_key"] for s in included}

    # ---- 6 synthesise ----------------------------------------------------------
    included_ids = sorted(s["id"] for s in included)
    synthesis = _read_json(paths["synthesis"], None) if cfg.resume else None
    regenerated = False
    if synthesis is not None and synthesis.get("included_ids") != included_ids:
        log("[RESEARCH] source selection changed since the last synthesis; re-synthesising.")
        synthesis = None
    if synthesis is None:
        regenerated = True
        log("[RESEARCH] stage 6/8: synthesising themes, debates and gaps ...")
        synthesis = synthesis_stage(main_runner, prompts, plan, notes, valid_keys)
        synthesis["included_ids"] = included_ids
        _write_json(paths["synthesis"], synthesis)
    if synthesis.get("dropped_cite_keys"):
        log(f"[RESEARCH] synthesis: dropped unknown cite keys {synthesis['dropped_cite_keys']}")

    # ---- 7 write ---------------------------------------------------------------
    body = None
    if cfg.resume and not regenerated and paths["body"].exists():
        body = paths["body"].read_text(encoding="utf-8")
    if not body:
        log("[RESEARCH] stage 7/8: writing the review ...")
        body = review_stage(main_runner, prompts, plan, synthesis, notes, target_words=cfg.target_words)
        if len(body) < 200:
            raise RuntimeError("Review writer returned an (almost) empty text.")
        paths["body"].write_text(body, encoding="utf-8")

    # ---- 8 render --------------------------------------------------------------
    log("[RESEARCH] stage 8/8: rendering outputs ...")
    body = re.sub(r"^\s*#\s+[^\n]*\n", "", body, count=1) if body.lstrip().startswith("# ") else body
    clean_body, dropped, used = R.validate_citations(body, valid_keys)
    counts["cited"] = len(used)
    counts["dropped_citations"] = sorted(set(dropped))
    if dropped:
        log(f"[RESEARCH] removed {len(dropped)} citations of unknown keys: {sorted(set(dropped))[:10]}")
    incomplete = [s for s in included if not s.get("metadata_complete")]
    review_md = R.assemble_review(plan=plan, body=clean_body, counts=counts, incomplete=incomplete, csl=cfg.csl)
    (out / "review.md").write_text(review_md, encoding="utf-8")
    (out / "bibliography.md").write_text(R.bibliography_markdown(included, extracts, plan), encoding="utf-8")
    exports = R.pandoc_exports(out, formats=cfg.formats, log=log)
    counts["exports"] = exports

    log("[RESEARCH] done. Outputs:")
    for name in ("review.md", "review_rendered.md", "review.docx", "review.pdf", "bibliography.md", "refs.bib",
                 "sources.csv", "sources.json"):
        p = out / name
        if p.exists():
            log(f"[RESEARCH]   {p}")
    log(f"[RESEARCH] {counts['included']} sources included, {counts['cited']} cited in the text.")
    return 0


def _resolve_seeds(entries: List[Dict[str, Any]], backends: list, log) -> List[Dict[str, Any]]:
    lookups = [b for b in backends if b.name in ("openalex", "crossref")]
    out: List[Dict[str, Any]] = []
    for ent in entries:
        resolved = None
        if ent.get("doi") or (ent.get("title") and not ent.get("authors")):
            for b in lookups:
                try:
                    resolved = b.lookup(ent)
                except Exception as exc:
                    log(f"[RESEARCH] seed lookup failed on {b.name}: {exc}")
                    resolved = None
                if resolved:
                    break
        if resolved is None:
            if not ent.get("title"):
                log(f"[RESEARCH] seed not resolved, skipped: {ent}")
                continue
            resolved = make_source(
                title=ent.get("title"), kind="seed", backend="seed", authors=ent.get("authors"),
                year=ent.get("year"), venue=ent.get("venue"), doi=ent.get("doi"), url=ent.get("url"),
                abstract=ent.get("abstract"), arxiv_id=ent.get("arxiv_id"),
            )
        if ent.get("bib_key"):
            resolved["cite_key"] = re.sub(r"[^A-Za-z0-9_:.-]", "", ent["bib_key"])
        resolved["seed"] = True
        out.append(resolved)
    return out


def _report_dry_run(plan: Dict[str, Any], pool: SourcePool, log) -> None:
    log("[RESEARCH] dry run - query plan:")
    for r in plan["rounds"]:
        for q in r["queries"]:
            log(f"[RESEARCH]   r{r['round']} [{q['lang']}] {q['q']}  -> {','.join(q.get('question_ids') or [])}")
        for name, st in (r.get("stats") or {}).items():
            log(f"[RESEARCH]   {name}: requests={st['requests']} hits={st['hits']} errors={st['errors']}"
                + (f" disabled={st['disabled']}" if st.get("disabled") else ""))
    log(f"[RESEARCH] unique sources: {len(pool)} (no screening in dry run)")
