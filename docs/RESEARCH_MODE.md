# Research mode (`--mode research`)

Literature search and review (rešerše) from a short topic description. Produces
a de-duplicated, screened source set with full metadata, an annotated
bibliography, BibTeX, and a synthesised review with Pandoc citations. Every
citation in the review points to a source in `refs.bib`; unknown keys are
removed automatically.

Design rationale: `docs/research_mode_design.md`.

## Quick start

```bash
# 1. topic file (free text + optional header lines, see below)
$EDITOR input/research/research_input.txt

# 2. cheap check: query plan + hit counts, no screening (1 LLM call)
python main.py --mode research --research-query-langs en,cs --research-dry-run -o output/research/my_topic

# 3. full run
python main.py --mode research --research-query-langs en,cs -o output/research/my_topic

# 4. interrupted or a stage failed? continue where it stopped
python main.py --mode research --research-query-langs en,cs -o output/research/my_topic --resume
```

A better model for the synthesis and writing stages (screening and extraction
always use the cheap `--model-mini`):

```bash
python main.py --mode research --model anthropic/claude-sonnet-5-5 --model-mini openai/gpt-5-mini \
  --research-query-langs en,cs -o output/research/my_topic
```

Inline topic instead of a file: `--research-topic "Effects of ... on ..."`.

## Input file

```text
Title: Sociální sítě a afektivní polarizace      (optional; working title)
Language: cs                                     (optional; review language cs|en, default en)
Years: 2010-2026                                 (optional; publication-year filter)

Free text describing the topic, scope, what you care about ...

Questions:                                       (optional; otherwise the planner proposes them)
- First research question?
- Second research question?
```

## Pipeline and artefacts

| Stage | LLM | Artefact |
| --- | --- | --- |
| 1 Plan: research questions, queries per language, inclusion/exclusion criteria | default | `plan.json` |
| 2 Search: every query on every backend (OpenAlex also sorted by citations) | – | `search_log.jsonl` |
| 3 De-duplicate by DOI / arXiv id / normalised title, merge metadata | – | `sources.json` |
| 4 Screen title + abstract, relevance 0–3 per research question (batched, parallel) | mini | `screening.jsonl` |
| Gap loop: new queries for under-covered questions, back to 2 (`--research-rounds`) | mini | `plan.json` |
| Selection: seeds, then ≥ N per question, then best by score/citations; web ≤ 25 % | – | `sources.json` (`status`) |
| 5 Extract notes per included source | mini | `extracts.jsonl` |
| 6 Synthesis: themes, agreements, debates, gaps, answers | default | `synthesis.json` |
| 7 Write review prose with `[@key]` citations | default | `review_body.md` |
| 8 Render | – | `review.md`, `review_rendered.md`, `review.docx`, `review.pdf`, `bibliography.md`, `refs.bib`, `sources.csv`, `run_meta.json` |

- `review.md` is Pandoc Markdown (`bibliography: refs.bib`); `review_rendered.md`
  and `review.docx` have citations and the reference list already resolved.
  The references list contains all included sources (`nocite: @*`).
- `review.md` ends with an auto-generated *search methodology* section
  (databases, date, queries, PRISMA-style counts).
- `sources.csv` lists **all** candidates with status (`included`, `reserve`,
  `excluded`, `candidate`), score, reason and metadata – for manual review in R/Excel.
  `reserve` = relevant but cut by `--research-max-sources`.
- `--resume` reuses every finished artefact; screening and extraction resume per source.
  A fresh run in a non-empty directory moves old artefacts to `_previous_<timestamp>/`.

## Long-form mode (large source sets)

With more than `--research-longform-threshold` included sources (e.g. `--research-max-sources 0`)
stages 6-7 change:

1. **Outline** (`outline.json`): the default model groups all sources into chapters; each source
   gets exactly one home chapter (left-out sources are placed in a second call, then by
   research-question overlap).
2. **Chapters** (`sections/T01.md` ...), written in parallel. Each chapter builds its argument on
   relevance-3 sources and uses relevance-2 sources to corroborate, extend and check for missing
   aspects. Sources not cited get up to two integration passes.
3. **Introduction** and **closing part** (debates, answers to the research questions, gaps,
   conclusion) written over the finished chapters.

Every step is resumable per chapter. `AUTOGENBOOK_LLM_TIMEOUT=1800` is advisable for long chapters.

## Search backends (`--research-backends`)

| Backend | Default | Notes |
| --- | --- | --- |
| `openalex` | yes | Primary scholarly index (also covers arXiv, many Czech journals). Without `OPENALEX_API_KEY` ~100 searches/day shared per IP; a free key (https://openalex.org/settings/api) gives ~1000. |
| `crossref` | yes | DOI registry; broad but weaker ranking; good for Czech/Slovak journals. `CROSSREF_MAILTO` optional (polite pool). |
| `tavily` | yes | Web / grey literature (reports, policy papers). Needs `TAVILY_API_KEY`. Weak metadata. |
| `semanticscholar` | if `SEMANTIC_SCHOLAR_API_KEY` set | Without a key it is rate-limited to the point of uselessness (HTTP 429). |
| `arxiv` | no | Preprints; mostly redundant with OpenAlex. |
| `mcp` | no | The MCP paper gateway, if running (`mcp_gateway.py`). |

`--kb-dir DIR` adds your own PDFs/DOCX/MD as sources (`kind=kb`).

A backend that returns an auth error or an exhausted daily quota is disabled
for the rest of the round; the others continue. If no external backend is
reachable the run stops with exit code 3. HTTP responses are cached for 7 days
in `~/.cache/autogenbook/research_http` (`AUTOGENBOOK_RESEARCH_CACHE_DIR=off`
disables, `AUTOGENBOOK_RESEARCH_CACHE_TTL_S` changes the TTL), so `--resume`
and reruns do not spend API budget twice.

## Flags

| Flag | Default | Meaning |
| --- | --- | --- |
| `--research-input PATH` | `input/research/research_input.txt` | Topic file |
| `--research-topic TEXT` | – | Topic inline instead of a file |
| `--research-language cs\|en` | input `Language:` or `en` | Language of the review |
| `--research-query-langs` | `en` | Query languages, e.g. `en,cs` |
| `--research-backends` | `openalex,crossref,tavily` | See above |
| `--research-max-sources N` | 40 | Included sources (rest of the relevant ones = `reserve`); `0` = all relevant sources, no web cap |
| `--research-rescreen` | off | With `--resume`: screen the whole candidate pool again with the current `--model-mini` (no new searches); old screening, notes and text go to `_previous_screening_<timestamp>/` |
| `--research-longform-threshold N` | 60 | Above N included sources the review is written chapter by chapter (see below) |
| `--research-per-query K` | 25 | Hits per query per scholarly backend |
| `--research-web-per-query K` | 8 | Hits per query from Tavily |
| `--research-rounds N` | 2 | Search–screen–gap rounds |
| `--research-min-per-question N` | 4 | Coverage target per research question |
| `--research-min-score 1-3` | 2 | Minimum relevance to count as relevant |
| `--research-queries-per-lang N` | 6 | Planner queries per language in round 1 |
| `--research-year-from/--research-year-to` | – | Year filter (overrides `Years:`) |
| `--research-seed PATH` | – | Known sources (`.bib`, or DOIs / arXiv ids / titles one per line); always included, cite key kept from `.bib` |
| `--research-exclude PATH` | – | Same format; matching sources are excluded |
| `--research-sources-only` | off | Stop after screening + selection (`sources.csv`, `refs.bib`) |
| `--research-dry-run` | off | Plan + search only, no screening |
| `--research-workers N` | 4 | Parallel LLM calls for screening/extraction |
| `--research-words N` | 3000, long-form ~45 per source | Target length of the review text |
| `--research-no-cited-pass` | off | Skip the OpenAlex "most cited" pass (halves OpenAlex requests) |
| `--research-csl iso690\|FILE` | pandoc default (Chicago author-date) | Citation style; `iso690` = bundled ČSN ISO 690 author-date, Czech (`autogenbook/templates/csl/`, CC BY-SA 3.0, from the CSL styles repository) |
| `--no-pdf`, `--no-docx` | off | Skip those exports |

## Cost and time (measured)

Test topic (social media and affective polarisation, `en,cs`, 4 queries per
language, `openai/gpt-5-mini` for everything, 2026-12-08):

| Run | Candidates screened | Included | Time | LLM cost |
| --- | --- | --- | --- | --- |
| Round 1 (8 queries) | 405 | 25 | 7.7 min | 0.27 USD |
| `--resume` + round 2 (6 gap queries) + 2 seeds | +357 | 30 | 6.8 min | 0.25 USD |

About 40 % of the time is screening. Every call is logged in `llm_usage.jsonl`;
totals are in `run_meta.json`. A stronger `--model` raises the cost of the
synthesis and writing stages only (two calls).

## Limits

- Screening and notes are based on titles and abstracts only; full texts are
  not read. Crossref records often lack abstracts and are screened by title.
- The review is a draft for an expert: verify claims against the sources before
  citing them. Sources with incomplete metadata are listed in a separate
  appendix of `review.md`.
- No citation-graph snowballing yet (references / cited-by).
