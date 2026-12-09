# Research mode: design proposal

Status: implemented (v1, 2026-12-08). User documentation: `docs/RESEARCH_MODE.md`.

Decisions taken for v1 (section 8):

1. Primary paper source: direct OpenAlex + Crossref HTTP clients
   (`autogenbook/research/scholarly.py`); Semantic Scholar, arXiv and the MCP
   gateway are optional backends. Tavily covers web / grey literature.
2. Web search is on by default in research mode; no reachable external
   backend = hard error (exit 3).
3. Pandoc `[@key]` citations; unknown keys are removed and logged.
4. Dedupe lives in `autogenbook/research/sources.py`; proposal mode keeps its
   own copy for now (no change to proposal mode).

Differences from the proposal below: code lives in `autogenbook/research/`
(`sources.py`, `scholarly.py`, `search.py`, `llm_steps.py`, `render.py`) and
`autogenbook/pipelines/research_pipeline.py`; prompts in `prompts/research/`.
Added a selection step (seeds, per-question minimum, web share cap) and an
OpenAlex "most cited" pass per query.
Scope: a standalone `--mode research` that produces a literature review
(rešerše) and a reusable, resumable source set that other modes can consume.

## 1. Goals and non-goals

Goals

- From a short topic description, produce: a deduplicated, ranked source set
  with full metadata, a structured synthesis (themes, positions, gaps), and an
  annotated bibliography.
- Every claim in the synthesis points to a source id that exists in the source
  set (no invented references).
- Resumable: each stage writes its artefact; `--resume` skips completed stages.
- Reusable output: `sources.json` can be fed into paper/book/proposal modes as
  a seed instead of re-searching.

Non-goals (first version)

- Systematic review protocol (PRISMA counts, double screening). The design keeps
  the screening log so PRISMA-style numbers can be derived later.
- Full-text download and reading of PDFs. Abstract-level only in v1; see
  section 8 for the v2 hook.
- Citation-graph snowballing (references / cited-by). Needs an API that exposes
  it (Semantic Scholar, OpenAlex); listed as v2.

## 2. What already exists and is reused

| Need | Existing code | Gap |
| --- | --- | --- |
| Paper search across sources | `MCPPaperRetriever.retrieve_all` (`autogenbook/retrieval/mcp_papers.py`) — 9 search tools | Needs a running MCP gateway |
| Web fallback | `TavilyRetriever` (`autogenbook/retrieval/tavily.py`) | No authors/year/DOI |
| Local sources | `KnowledgeBase` (BM25, `rag_kb.py`) | — |
| Dedup by DOI/arXiv/URL/title | `_source_dedupe_key`, `_merge_sources` (`autogenbook/pipelines/proposal_pipeline.py`) | Private to proposal; must move to a shared module |
| BibTeX | `CitationLedger` (`autogenbook/citations/ledger.py`) | — |
| Prompt-injection filter | `sanitize_context_text` | — |
| Query generation | none (`retrieval_queries` schema fields are never read) | New |
| Screening / ranking | crude `_item_quality_score` | New |
| Synthesis | `WebLiteratureAgent` (paper), `LiteratureAgent` (scientist) | Single-shot, small k; new agent needed |

## 3. Pipeline

```mermaid
graph TD
  I[research_input.txt] --> P[1 Plan: questions + queries]
  P --> S[2 Search: KB + MCP + Tavily per query]
  S --> D[3 Normalise + dedupe]
  D --> R[4 Screen: relevance score + include/exclude reason]
  R --> C{coverage OK or max rounds?}
  C -- no --> Q[gap queries] --> S
  C -- yes --> X[5 Extract: per-source key points]
  X --> Y[6 Synthesise: themes, positions, gaps]
  Y --> O[7 Render: review.md, bibliography, refs.bib]
```

| Stage | LLM? | Input | Output artefact |
| --- | --- | --- | --- |
| 1 Plan | yes (default model) | topic text, optional seed list | `plan.json` |
| 2 Search | no | queries | `search_log.jsonl` (raw hits per query/tool) |
| 3 Normalise + dedupe | no | raw hits | `sources.json` (candidate pool) |
| 4 Screen | yes (mini model, batched) | candidates + research questions | `screening.jsonl`, `sources.json` updated with `status` |
| Coverage loop | yes (mini) | screened set vs. questions | new queries appended to `plan.json` |
| 5 Extract | yes (mini, batched) | included sources (abstract) | `extracts.jsonl` |
| 6 Synthesise | yes (default model) | extracts + questions | `synthesis.json` (schema-validated) |
| 7 Render | no | synthesis + sources | `review.md`, `bibliography.md`, `refs.bib`, optional `.tex/.pdf/.docx` via pandoc |

Design choices worth flagging:

- Screening and extraction use the mini model in batches of ~10 abstracts per
  call; synthesis uses the default model once. This is where cost goes; the
  plan stage is cheap.
- Ranking = LLM relevance score (0–3) per research question, tie-broken by a
  deterministic metadata score (DOI present, year, venue). No embeddings in v1,
  to avoid a new dependency.
- The coverage loop stops at `--research-rounds` (default 2) or when every
  research question has at least `--research-min-per-question` included
  sources.

## 4. CLI flags

Existing flags reused as-is: `--mode research`, `--out-dir`, `--kb-dir`,
`--rebuild-kb`, `--enable-web-rag`, `--resume`, `--provider`, `--model`,
`--model-mini`, `--no-pdf`, `--no-tex`, `--docx`.

New flags:

| Flag | Default | Meaning |
| --- | --- | --- |
| `--research-input PATH` | `input/research/research_input.txt` | Topic description (free text, optional `Questions:` and `Language:` lines) |
| `--research-language {cs,en}` | from input, else `en` | Language of `review.md`; search queries stay English unless `--research-query-langs` says otherwise |
| `--research-query-langs` | `en` | Comma list, e.g. `en,cs` to also search Czech literature |
| `--research-max-sources N` | `40` | Cap on included sources after screening |
| `--research-per-query K` | `15` | Hits requested per query per tool |
| `--research-rounds N` | `2` | Max search–screen–gap-query rounds |
| `--research-min-per-question N` | `3` | Coverage threshold that ends the loop early |
| `--research-year-from YYYY` / `--research-year-to YYYY` | none | Hard filter applied in stage 3 |
| `--research-seed PATH` | none | `.bib`, `.ris`, or a list of DOIs/arXiv ids; seeds are always included and used for query generation |
| `--research-exclude PATH` | none | DOIs/titles to drop (already-known or retracted work) |
| `--research-sources-only` | off | Stop after stage 4: source set + screening, no synthesis (cheap, for manual review) |
| `--research-dry-run` | off | Stages 1–3 only; prints query plan and hit counts, no screening LLM calls |

Open naming question: reuse `--enable-web-rag` or make web search the default
in research mode. Recommendation: **default on in research mode** and print a
hard error if neither MCP nor Tavily is reachable, because a research run
without external search is almost never what the user wants.

## 5. Artefacts (`--out-dir`)

```
out_dir/
  plan.json              research questions, queries per round, stop reason
  search_log.jsonl       one line per (round, query, tool): hit count, latency, error
  sources.json           canonical source records (see schema below)
  screening.jsonl        one line per source: score per question, decision, reason, model
  extracts.jsonl         per included source: key points, method, findings, evidence rid
  synthesis.json         themes, positions, agreements/disagreements, gaps, open questions
  review.md              rendered literature review with [@key] citations
  bibliography.md        annotated bibliography (one paragraph per source)
  refs.bib               BibTeX for all included sources
  run_meta.json          provider, models, counts, cost (existing writer)
  llm_usage.jsonl        per-call usage (existing writer)
```

`sources.json` record (the contract other modes would consume):

```json
{
  "id": "doi:10.1145/3571730",
  "cite_key": "lewis2020rag",
  "title": "...",
  "authors": ["..."],
  "year": 2020,
  "venue": "NeurIPS",
  "doi": "10.48550/arXiv.2005.11401",
  "arxiv_id": "2005.11401",
  "url": "https://...",
  "abstract": "...",
  "found_by": [{"round": 1, "query": "...", "tool": "search_semantic"}],
  "kind": "paper | web | kb | seed",
  "status": "candidate | included | excluded",
  "screen": {"score": 3, "questions": ["Q1"], "reason": "..."},
  "metadata_complete": true
}
```

Citation format in `review.md`: Pandoc `[@cite_key]`, so pandoc + `refs.bib`
renders any CSL style (ISO 690 included) without custom code. This differs from
proposal mode's `[SRC:...]`; recommend not reusing that dialect.

## 6. Code layout

```
autogenbook/pipelines/research_pipeline.py   run_research(args, run_ctx, logger) -> int
autogenbook/research/
  plan.py          query generation agent
  search.py        fan-out over KB/MCP/Tavily, writes search_log.jsonl
  sources.py       normalisation + dedupe (moved from proposal_pipeline.py)
  screen.py        batched screening agent
  extract.py       batched extraction agent
  synthesise.py    synthesis agent
  render.py        review.md / bibliography.md / refs.bib
autogenbook/schemas/research.py   Pydantic models for plan, screening, extract, synthesis
prompts/research/*.md             plan, screen, extract, synthesis, review_render
autogenbook/prompts/research_loader.py
tests/test_research_sources.py    dedupe, year filter, seed parsing (no network)
tests/test_research_pipeline.py   end-to-end with fake retrievers + fake LLM
```

Wiring: `main.py` (`--mode` choices + flags), `autogenbook/orchestrator.py`
(dispatch). `proposal_pipeline.py` would import dedupe from
`autogenbook/research/sources.py` instead of its private copy — a refactor that
must keep proposal tests green.

## 7. Integration with other modes (later step)

- `--sources PATH/sources.json` on paper/book/proposal: load included sources as
  retrieval items with stable `cite_key`s instead of searching again.
- Paper mode's `related_work.json` would be replaced by a call into stages 1–6
  with small limits.

## 8. Risks and open decisions

| Topic | Risk | Proposal |
| --- | --- | --- |
| MCP gateway | Not running on this machine (`127.0.0.1:8811` unreachable); without it only Tavily works, and Tavily returns no authors/year/DOI | Decide: run the gateway locally, or add a direct OpenAlex/Crossref/Semantic Scholar client (plain HTTP, no MCP) as the primary paper source |
| Metadata quality | Web hits produce weak BibTeX | Crossref/OpenAlex lookup by DOI or title in stage 3; mark `metadata_complete=false` otherwise and list them in `review.md` appendix |
| Hallucinated sources | LLM invents references in synthesis | Synthesis can only cite ids from `sources.json`; renderer drops unknown keys and logs them; audit counts them |
| Cost | Screening 200 abstracts | Batch + mini model; `--research-sources-only` and `--research-dry-run` for cheap iteration |
| Czech literature | MCP tools are English-centric | `--research-query-langs en,cs`; KB for local Czech sources |
| Full text (v2) | Abstract-only synthesis is shallow | Hook in stage 5: if PDF is in KB or downloadable, extract from full text |

Decisions needed before implementation:

1. Primary paper source: MCP gateway vs. direct OpenAlex/Crossref client.
2. Web search on by default in research mode (recommended) or behind
   `--enable-web-rag` as elsewhere.
3. Citation dialect in `review.md`: Pandoc `[@key]` (recommended) vs. the
   existing `\cite{}` / `[SRC:]`.
4. Whether to move dedupe out of proposal mode now (cleaner) or duplicate it
   for v1 (less risk to proposal mode).
