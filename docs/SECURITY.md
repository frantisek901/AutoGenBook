# Security

## Secrets and credentials

- LLM API keys are read from environment variables (`REQUESTY_API_KEY`, `CERIT_API_KEY`, `OPENROUTER_API_KEY`, `AUTOGENBOOK_LLM_API_KEY`). A git-ignored `.env` (or `~/.config/autogenbook/env`) is loaded at startup, but process environment always wins and keys are never written back to disk. (`autogenbook/providers.py:resolve_provider`, `autogenbook/providers.py:load_env_files`, `.gitignore`)
- `run_meta.json` records only `api_key_set: true/false`, never the key. (`autogenbook/providers.py:describe_provider`)
- MCP gateway credentials are read from environment variables. (`mcp_gateway.py:MCPGatewayClient.__init__`)
- Tavily API key is read from `TAVILY_API_KEY`. (`autogenbook/retrieval/tavily.py:search_web`)

## Prompt-injection mitigation

- Retrieved context is sanitized to drop common prompt-injection patterns. (`autogenbook/retrieval/sanitize.py:sanitize_context_text`)

## Safe code patching (scientist mode)

- Patch application rejects forbidden imports and suspicious strings. (`autogenbook/runner/patch_apply.py:_safety_scan_diff`)
- Patches are constrained to the experiment workdir and disallow path traversal. (`autogenbook/runner/patch_apply.py:_sanitize_patch_path`)

## Data handling

- KB files are read locally and cached to `.kb_cache` under the output directory. (`rag_kb.py:KnowledgeBase.build_from_directory`)
- Run artifacts, logs, and metadata are stored under `--out-dir`. (`autogenbook/state.py:RunContext`, `autogenbook/llm_usage.py:write_run_meta`)

## Network surface

- LLM requests go to the base URL of the selected provider (Requesty by default; CERIT, OpenRouter, or a custom `AUTOGENBOOK_LLM_BASE_URL`). (`autogenbook/providers.py:PROVIDERS`)
- Optional web retrieval calls MCP gateway tools or Tavily search. (`autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever`, `autogenbook/retrieval/tavily.py:search_web`, `mcp_gateway.py:MCPGatewayClient`)
