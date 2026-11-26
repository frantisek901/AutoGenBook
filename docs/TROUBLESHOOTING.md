# Troubleshooting

## Symptom -> cause -> fix

| Symptom | Likely cause | Fix | Source |
| --- | --- | --- | --- |
| `Missing API key for provider '<name>'` at startup | Key variable for the selected provider is unset | Set `REQUESTY_API_KEY` / `CERIT_API_KEY` / `OPENROUTER_API_KEY` in `.env`, or switch with `--provider` | `autogenbook/providers.py:resolve_provider` |
| `Unknown AUTOGENBOOK_PROVIDER` | Typo in `.env` or `--provider` | Use one of `requesty`, `cerit`, `openrouter`, `custom` | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_PROVIDER=custom requires AUTOGENBOOK_LLM_BASE_URL` | Custom provider without an endpoint | Set `AUTOGENBOOK_LLM_BASE_URL` or pass `--llm-base-url` | `autogenbook/providers.py:resolve_provider` |
| Repeated 429 / slow responses on CERIT | Shared gateway rate limits | Retries honour `Retry-After`; raise `AUTOGENBOOK_LLM_MAX_RETRIES` or run fewer parallel jobs | `openrouter_llm.py:_chat_once` |
| Request dies after ~30 min on CERIT | Streaming disabled (`AUTOGENBOOK_LLM_STREAM=0`) | Leave streaming on for CERIT (default) | `autogenbook/providers.py:PROVIDERS` |
| Cost shows as `None` / 0 | Provider exposes no prices (CERIT, custom) or `/models` lookup failed | Set `OPENROUTER_INPUT_COST_PER_M` / `OPENROUTER_OUTPUT_COST_PER_M` manually, or ignore | `openrouter_llm.py:OpenRouterLLM.__init__`, `autogenbook/openrouter_pricing.py:get_model_token_pricing` |
| `LuaLaTeX not available` error | `lualatex` binary not found | Install LuaLaTeX or pass `--no-pdf` | `book_builder.py:compile_pdf`, `main.py:parse_args` |
| Book/paper input file not found | `--input` path is wrong | Fix the path or use the sample input | `autogenbook/pipelines/book_pipeline.py:run_book`, `autogenbook/pipelines/paper_pipeline.py:run_paper` |
| Proposal mode fails with MCP tools unavailable | MCP gateway not running or missing tools | Enable MCP gateway and required paper tools, rerun with `--enable-web-rag` | `autogenbook/pipelines/proposal_pipeline.py:run_proposal`, `mcp_gateway.py:MCPGatewayClient` |
| Proposal mode fails due to missing KB1/KB2 | Required directories not provided or empty | Provide valid `--kb1-dir` and `--kb2-dir` | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| Audit fails in strict mode (exit code 4) | Missing citations, figures, or evidence for numeric claims | Review `audit_report.json` and fix inputs/prompts or use `--audit-mode warn` | `autogenbook/audit/latex_auditor.py:audit_latex`, `autogenbook/pipelines/*:run_*` |
| Proposal mode reports missing citations after drafting | Section citations do not match allowed MCP source keys | Ensure MCP tools are available and citations are present in section outputs | `autogenbook/pipelines/proposal_pipeline.py:run_proposal`, `autogenbook/citations/markdown.py:extract_markdown_citation_keys` |
| Reviewer mode returns exit code 2 | KB2 missing or empty | Provide valid `--kb2-dir` with supported files | `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer`, `tests/test_reviewer_mode.py` |
| Pandoc conversion skipped | `pandoc` not installed | Install pandoc or accept Markdown-only outputs | `autogenbook/pipelines/proposal_pipeline.py:_convert_with_pandoc`, `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer` |

## Debugging tips

- Run `python scripts/check_provider.py` to verify base URL, key presence, `/models` and a one-token chat before a long run. (`scripts/check_provider.py`)
- The startup line `[LLM] provider=... model=... stream=...` and the `provider` block in `out_dir/run_meta.json` show what was actually used. (`main.py:main`, `autogenbook/llm_usage.py:write_run_meta`)
- Check `out_dir/logs/run.log` for run-level logs. (`autogenbook/logging.py:get_logger`)
- Inspect `out_dir/agent_logs` for agent input/output payloads. (`autogenbook/agents/io_log.py:write_agent_io`)
- Review `out_dir/llm_usage.jsonl` for per-call usage and cost. (`autogenbook/llm_usage.py:log_usage`)
- Look at `structure_graph.json` to confirm the section graph and leaf nodes. (`autogenbook/graph/doc_graph.py:save_graph_json`)
- Use `AUTOGENBOOK_NONINTERACTIVE=1` to avoid blocking prompts in book/proposal flows. (`autogenbook/pipelines/book_pipeline.py:_ask_choice`, `autogenbook/pipelines/proposal_pipeline.py:_is_noninteractive`)
