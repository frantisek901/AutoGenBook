# Configuration

## Configuration sources and precedence

1. CLI flags (highest priority). (`main.py:parse_args`)
2. Process environment variables. (`openrouter_llm.py`, `rag_kb.py`, `mcp_gateway.py`, `autogenbook/pipelines/*`)
3. `.env` files, loaded once at startup; a variable already present in the process environment is never overwritten. (`autogenbook/providers.py:load_env_files`)
4. Defaults embedded in code (lowest priority). (`main.py:parse_args`, `autogenbook/providers.py:PROVIDERS`, `rag_kb.py:KnowledgeBase.build_from_directory`)

`.env` lookup order (first file that defines a key wins): `$AUTOGENBOOK_ENV_FILE`, the personal env file (`$AUTOGENBOOK_PERSONAL_ENV_FILE`, default `~/notebooks/.env`), `./.env`, `<repo root>/.env`, `~/.config/autogenbook/env`, `~/.config/autogenbook/.env`. Copy `.env.example` to `.env` to start; `.env` is git-ignored. (`autogenbook/providers.py:load_env_files`, `.env.example`, `.gitignore`)

Model override precedence for proposal/reviewer: CLI flag first, then environment variable. (`autogenbook/pipelines/proposal_pipeline.py:_resolve_model_override`, `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override`)

## LLM provider

The LLM client is OpenAI-compatible; the active provider decides base URL, API key variable, default models, streaming and timeout. (`autogenbook/providers.py:resolve_provider`, `openrouter_llm.py:OpenRouterLLM.__init__`)

| Provider | Base URL | Key variable | Default model / mini | Streaming | Timeout |
| --- | --- | --- | --- | --- | --- |
| `requesty` (default) | `https://router.requesty.ai/v1` | `REQUESTY_API_KEY` | `openai/gpt-5-mini` / `openai/gpt-5-mini` | off | 600 s |
| `cerit` | `https://llm.ai.e-infra.cz/v1` | `CERIT_API_KEY` | `agentic` / `mini` | on (gateway drops non-streaming requests after 30 min) | 1800 s |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` (falls back to `OPENAI_API_KEY`) | `openai/gpt-5-mini` / `openai/gpt-5-mini` | off | 600 s |
| `custom` | `AUTOGENBOOK_LLM_BASE_URL` (required) | `AUTOGENBOOK_LLM_API_KEY` (optional) | `local` / `local` | off | 600 s |

Source: `autogenbook/providers.py:PROVIDERS`.

Provider selection: `--provider` flag, else `AUTOGENBOOK_PROVIDER`, else `custom` when `AUTOGENBOOK_LLM_BASE_URL` is set, else `requesty`. (`main.py:main`, `autogenbook/providers.py:provider_name`)

Model resolution (per role: default and mini): `--model` / `AUTOGENBOOK_MODEL` (global), then `AUTOGENBOOK_MODEL_<PROVIDER>` (e.g. `AUTOGENBOOK_MODEL_CERIT`), then the built-in provider default. The mini model follows the same chain with `--model-mini` / `AUTOGENBOOK_MODEL_MINI` / `AUTOGENBOOK_MODEL_MINI_<PROVIDER>`. (`autogenbook/providers.py:_model_from_env`)

The mini model is used for cheap auxiliary calls and for every call when `AUTOGENBOOK_FORCE_MINI_MODEL=1`. (`openrouter_llm.py:OpenRouterLLM.__init__`)

Verify connectivity without printing the key: `python scripts/check_provider.py [requesty cerit ...]`. (`scripts/check_provider.py`)

## CLI flags

See `docs/API_REFERENCE.md` for the full CLI reference. (`docs/API_REFERENCE.md`)

## Config files

| File | Purpose | Source |
| --- | --- | --- |
| `book_structure.json` | Default structure JSON for book mode. | `main.py:parse_args` |
| `paper_structure.json` | Default structure JSON for paper mode (auto-selected). | `main.py:main` |
| `presentation_structure.json` | Default structure JSON for presentation mode (auto-selected). | `main.py:main` |
| `input/book/book_input.txt` | Sample book input. | `input/book/book_input.txt` |
| `input/paper/paper_input.txt` | Sample paper input. | `input/paper/paper_input.txt` |
| `input/presentation/presentation_input.txt` | Sample presentation input. | `input/presentation/presentation_input.txt` |
| `input/proposal/proposal_input.txt` | Sample proposal input (requires language line). | `autogenbook/pipelines/proposal_pipeline.py:run_proposal`, `input/proposal/proposal_input.txt` |

## Environment variables

### LLM provider and models

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_PROVIDER` | No | `requesty` \| `cerit` \| `openrouter` \| `custom` (default `requesty`). | `autogenbook/providers.py:provider_name` |
| `REQUESTY_API_KEY` | Yes (requesty) | API key for Requesty. | `autogenbook/providers.py:PROVIDERS` |
| `CERIT_API_KEY` | Yes (cerit) | API key for the CERIT-SC / e-INFRA gateway. | `autogenbook/providers.py:PROVIDERS` |
| `OPENROUTER_API_KEY` | Yes (openrouter) | API key for OpenRouter; `OPENAI_API_KEY` is accepted as a legacy fallback. | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_LLM_API_KEY` | No | Explicit key; overrides the provider-specific variable. Required only if a `custom` endpoint needs a key. | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_LLM_BASE_URL` | No | Explicit base URL; overrides the provider default and implies `custom` if no provider is set. | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_MODEL` | No | Global default model (set by `--model`). | `autogenbook/providers.py:_model_from_env` |
| `AUTOGENBOOK_MODEL_MINI` | No | Global cheap model (set by `--model-mini`). | `autogenbook/providers.py:_model_from_env` |
| `AUTOGENBOOK_MODEL_<PROVIDER>` | No | Per-provider default model, e.g. `AUTOGENBOOK_MODEL_REQUESTY`, `AUTOGENBOOK_MODEL_CERIT`. | `autogenbook/providers.py:_model_from_env` |
| `AUTOGENBOOK_MODEL_MINI_<PROVIDER>` | No | Per-provider cheap model. | `autogenbook/providers.py:_model_from_env` |
| `AUTOGENBOOK_MODEL_REDUNDANCY` | No | Model for the book-structure redundancy review (default: provider default model). | `autogenbook/pipelines/book_pipeline.py:_redundancy_model` |
| `AUTOGENBOOK_FORCE_MINI_MODEL` | No | Use the provider's mini model for every call (cheap dev runs). | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `AUTOGENBOOK_ENV_FILE` | No | Extra `.env` file loaded first (overrides `AUTOGENBOOK_PERSONAL_ENV_FILE`). | `autogenbook/providers.py:load_env_files` |
| `AUTOGENBOOK_PERSONAL_ENV_FILE` | No | Personal env file loaded before `./.env`; default `~/notebooks/.env`, set empty to disable. | `autogenbook/providers.py:DEFAULT_PERSONAL_ENV_FILE` |

### LLM transport

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_LLM_STREAM` | No | `1`/`0` forces streaming on/off (provider default otherwise; CERIT streams). | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_LLM_TIMEOUT` | No | Per-request timeout in seconds (provider default otherwise). | `autogenbook/providers.py:resolve_provider` |
| `AUTOGENBOOK_LLM_MAX_RETRIES` | No | Retries for transient errors (429/503/504/408, timeouts), default `5`; honours `Retry-After`. `OPENROUTER_MAX_RETRIES` is accepted as an alias. | `openrouter_llm.py:_chat_once` |
| `OPENROUTER_HTTP_REFERER` | No | Optional `HTTP-Referer` header (OpenRouter attribution). | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_X_TITLE` | No | Optional `X-Title` header (OpenRouter attribution). | `openrouter_llm.py:OpenRouterLLM.__init__` |

### Cost estimation

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `OPENROUTER_INPUT_COST_PER_M` | No | Manual input price (USD per 1M tokens); overrides the `/models` lookup. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_OUTPUT_COST_PER_M` | No | Manual output price (USD per 1M tokens). | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_PRICING_DISABLE` | No | Skip the `/models` price lookup. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_PRICING_FUZZY` | No | Allow fuzzy model-id matching in the price lookup. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_PRICING_TIMEOUT` | No | Timeout for the price lookup (default `30` s). | `openrouter_llm.py:OpenRouterLLM.__init__` |

Prices are fetched from `<base_url>/models` for `requesty` and `openrouter` (both OpenRouter and Requesty response shapes are understood). CERIT and custom endpoints report no cost unless the manual variables are set. (`autogenbook/openrouter_pricing.py:get_model_token_pricing`, `autogenbook/providers.py:ProviderSpec.uses_openrouter_pricing`)

### Presentation media (TTS / images)

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_MEDIA_API_KEY` | No | Key for TTS/image endpoints; defaults to the active provider key. | `autogenbook/presentation_media.py:_media_api_key` |
| `AUTOGENBOOK_MEDIA_BASE_URL` | No | Base URL for TTS/image endpoints; defaults to the active provider base URL. | `autogenbook/presentation_media.py:_media_base_url` |

### AutoGenBook general

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_FAIL_FAST_SCHEMA` | No | Fail immediately on schema validation errors. | `main.py:main`, `autogenbook/agents/base.py:BaseAgent._validate_with_repair` |
| `AUTOGENBOOK_NONINTERACTIVE` | No | Skips interactive prompts in book/proposal flows. | `autogenbook/pipelines/book_pipeline.py:_ask_choice`, `autogenbook/pipelines/proposal_pipeline.py:_is_noninteractive` |
| `AUTOGENBOOK_ASSUME_YES` | No | Auto-accepts yes/no prompts in book flow. | `autogenbook/pipelines/book_pipeline.py:_ask_yes_no` |
| `AUTOGENBOOK_SMOKE_FAST` | No | Fast smoke mode (skips full LLM runs). | `autogenbook/smoke_test.py:main` |

### Knowledge base (KB)

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_KB_OCR` | No | Enable OCR for PDFs if true. | `rag_kb.py:KnowledgeBase.build_from_directory` |
| `AUTOGENBOOK_KB_OCR_LANG` | No | OCR language (default `eng`). | `rag_kb.py:KnowledgeBase.build_from_directory` |
| `AUTOGENBOOK_KB_HEADING_CHUNKS` | No | Chunk Markdown by headings if true. | `rag_kb.py:KnowledgeBase.build_from_directory` |

### MCP retrieval cache

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_MCP_CACHE_DIR` | No | Cache directory for MCP tool results. | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |
| `AUTOGENBOOK_MCP_CACHE_TTL_S` | No | Cache TTL (seconds). | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |
| `AUTOGENBOOK_MCP_CACHE_MAX_FILES` | No | Cache size limit. | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |

### Proposal-specific

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_PROPOSAL_LLM1_MODEL` .. `AUTOGENBOOK_PROPOSAL_LLM5_MODEL` | No | Model overrides for proposal pipeline roles. | `autogenbook/pipelines/proposal_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_PROPOSAL_LLM1_BASE_URL` .. `AUTOGENBOOK_PROPOSAL_LLM5_BASE_URL` | No | Per-role base URL overrides. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_PREV_SECTIONS` | No | Number of previous sections kept for context. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_LLM1_MAX_ROUNDS` | No | Max LLM1 rounds in proposal outline loop. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_SECTION_CHUNK_CHARS` | No | Chunk size for section prompts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_SECTION_MAX_CHUNKS` | No | Max chunks per section prompt. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_REVIEW_CHUNK_CHARS` | No | Chunk size for final review prompts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_FINAL_REVIEW_REPAIRS` | No | Final review repair attempts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |

### Reviewer-specific

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_REVIEWER_LLM1_MODEL` | No | Reviewer LLM1 model override. | `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_REVIEWER_LLM2_MODEL` | No | Reviewer LLM2 model override. | `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_REVIEWER_LLM1_BASE_URL` | No | Reviewer LLM1 base URL override. | `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer` |
| `AUTOGENBOOK_REVIEWER_LLM2_BASE_URL` | No | Reviewer LLM2 base URL override. | `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer` |

### Tavily

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `TAVILY_API_KEY` | No | Enables Tavily web search. | `autogenbook/retrieval/tavily.py:search_web` |

### MCP gateway

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `MCP_GATEWAY_ENABLE` | No | Enable/disable MCP gateway. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_URL` | No | Base URL for the gateway. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_TRANSPORT` | No | Transport (`sse` or `streaming`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_RPC_PATH` | No | RPC path (default `/mcp`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_PATH` | No | SSE path (default `/sse`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_MESSAGE_PATH` | No | Message path (default `/message`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_RPC_URL` | No | Override full RPC URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_URL` | No | Override full SSE URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_MESSAGE_URL` | No | Override full message URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_TIMEOUT` | No | Gateway timeout seconds. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_CACHE_TTL` | No | Tool list cache TTL seconds. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_TIMEOUT` | No | SSE stream timeout. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_ENDPOINT_TIMEOUT` | No | SSE endpoint discovery timeout. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_KEY` | No | Gateway API key. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_HEADER` | No | Header name for API key. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_PREFIX` | No | Prefix for API key header. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_PROMPT_ECHO` | No | Echo API key prompt. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_PROTOCOL_VERSION_SSE` | No | MCP protocol version for SSE. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_PROTOCOL_VERSION_HTTP` | No | MCP protocol version for streamable HTTP. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_NAME` | No | MCP client name. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_VERSION` | No | MCP client version. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_CAPABILITIES_JSON` | No | JSON for MCP client capabilities. | `mcp_gateway.py:MCPGatewayClient._client_capabilities` |

### Python runtime

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `PYTHONUTF8` | No | Set to `1` at startup to enforce UTF-8. | `main.py` |
| `PYTHONIOENCODING` | No | Set in smoke tests for UTF-8 output. | `autogenbook/smoke_test.py:_run` |
