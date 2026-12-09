from __future__ import annotations

import argparse
import os
from pathlib import Path

from autogenbook.orchestrator import run as run_orchestrator
from autogenbook.providers import PROVIDERS, describe_provider, load_env_files
from autogenbook.state import RunContext

os.environ["PYTHONUTF8"] = "1"
load_env_files()


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="autogenbook",
        description="AutoGenBook CLI (OpenAI-compatible LLM providers + optional RAG knowledge base).",
    )
    p.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        default=None,
        help="LLM provider: requesty|cerit|openrouter|custom (default: $AUTOGENBOOK_PROVIDER or requesty).",
    )
    p.add_argument(
        "--model",
        default=None,
        help="Default model id for the provider (overrides $AUTOGENBOOK_MODEL).",
    )
    p.add_argument(
        "--model-mini",
        default=None,
        help="Cheap model id for auxiliary calls (overrides $AUTOGENBOOK_MODEL_MINI).",
    )
    p.add_argument(
        "--mode",
        choices=["book", "paper", "presentation", "scientist", "proposal", "reviewer", "research"],
        default="book",
        help="Režim běhu (default: book).",
    )
    p.add_argument(
        "--paper-venue",
        default="arXiv",
        help="Cílové venue pro paper mode (default: arXiv).",
    )
    p.add_argument(
        "--citation-style",
        choices=["bibtex", "footnote"],
        default="bibtex",
        help="Styl citací pro paper mode (default: bibtex).",
    )
    p.add_argument(
        "--enable-web-rag",
        action="store_true",
        help="Povolit webovAc RAG (MCP paper tools/Tavily) pro book/paper/presentation/scientist mA^d.",
    )
    p.add_argument(
        "--web-rag-k",
        default=5,
        type=int,
        help="Počet webových výsledků pro RAG (default: 5).",
    )
    p.add_argument(
        "--audit",
        action="store_true",
        default=None,
        help="Zapnout audit LaTeX vystupu (default: on for paper).",
    )
    p.add_argument(
        "--audit-mode",
        choices=["off", "warn", "strict"],
        default="warn",
        help="Rezim auditu: off|warn|strict (default: warn).",
    )
    p.add_argument(
        "--audit-window-chars",
        type=int,
        default=600,
        help="Velikost okna pro hledani evidence u cisel (default: 600).",
    )
    p.add_argument(
        "--audit-book",
        action="store_true",
        help="Zapnout audit v book mode (default: off).",
    )
    p.add_argument(
        "--audit-book-mode",
        choices=["off", "warn", "strict"],
        default="warn",
        help="Rezim auditu pro book: off|warn|strict (default: warn).",
    )
    p.add_argument(
        "--export-tex",
        action="store_true",
        help="Book mode: export TeX/PDF from Markdown output (requires pandoc).",
    )
    p.add_argument(
        "--legacy-tex",
        action="store_true",
        help="Book/Paper mode: use legacy LLM LaTeX generation instead of Markdown-first.",
    )
    p.add_argument(
        "--fail-fast-schema",
        action="store_true",
        help="Pri chybe validace schematu ukoncit beh bez dodatecnych napoved.",
    )
    p.add_argument(
        "-i",
        "--input",
        default="book_input.txt",
        help="Vstupni TXT soubor se specifikaci knihy (default: book_input.txt).",
    )
    p.add_argument(
        "--presentation-input",
        default="presentation_input.txt",
        help="Vstupni TXT soubor pro presentation mode (default: presentation_input.txt).",
    )
    p.add_argument(
        "--proposal-input",
        default="proposal_input.txt",
        help="Vstupni TXT soubor pro proposal mode (default: proposal_input.txt).",
    )
    # Research mode (literature review / rešerše)
    r = p.add_argument_group("research mode", "Rešerše: --mode research (viz docs/RESEARCH_MODE.md)")
    r.add_argument("--research-input", default=None,
                   help="Vstupní TXT s tématem (default: input/research/research_input.txt).")
    r.add_argument("--research-topic", default=None, help="Téma přímo z příkazové řádky (místo --research-input).")
    r.add_argument("--research-language", default=None,
                   help="Jazyk výsledné rešerše: cs|en (default: řádek 'Language:' ve vstupu, jinak en).")
    r.add_argument("--research-query-langs", default="en",
                   help="Jazyky vyhledávacích dotazů, čárkou, např. en,cs (default: en).")
    r.add_argument("--research-backends", default=None,
                   help="Zdroje: openalex,crossref,tavily,semanticscholar,arxiv,mcp "
                        "(default: openalex,crossref,tavily [+semanticscholar s klíčem]).")
    r.add_argument("--research-max-sources", type=int, default=40,
                   help="Max. zahrnutých zdrojů; 0 = všechny relevantní (default: 40).")
    r.add_argument("--research-per-query", type=int, default=25, help="Výsledků na dotaz a databázi (default: 25).")
    r.add_argument("--research-web-per-query", type=int, default=8, help="Výsledků z webu (Tavily) na dotaz (default: 8).")
    r.add_argument("--research-rounds", type=int, default=2, help="Max. kol hledání (default: 2).")
    r.add_argument("--research-min-per-question", type=int, default=4,
                   help="Min. zdrojů na výzkumnou otázku (default: 4).")
    r.add_argument("--research-min-score", type=int, default=2, choices=[1, 2, 3],
                   help="Min. skóre relevance 0-3 pro zahrnutí (default: 2).")
    r.add_argument("--research-queries-per-lang", type=int, default=6,
                   help="Počet dotazů na jazyk v 1. kole (default: 6).")
    r.add_argument("--research-year-from", type=int, default=None, help="Jen publikace od roku.")
    r.add_argument("--research-year-to", type=int, default=None, help="Jen publikace do roku.")
    r.add_argument("--research-seed", default=None,
                   help="Známé zdroje (.bib nebo seznam DOI/arXiv/titulů po řádcích) - vždy zahrnuty.")
    r.add_argument("--research-exclude", default=None, help="Zdroje k vyřazení (stejný formát jako --research-seed).")
    r.add_argument("--research-sources-only", action="store_true",
                   help="Skončit po screeningu (sources.csv, refs.bib) bez syntézy - levné.")
    r.add_argument("--research-dry-run", action="store_true",
                   help="Jen plán dotazů + vyhledání (bez screeningu), vypíše počty.")
    r.add_argument("--research-workers", type=int, default=4, help="Paralelních LLM volání (default: 4).")
    r.add_argument("--research-words", type=int, default=None,
                   help="Cílová délka textu ve slovech (default: 3000; u velkých rešerší ~45 slov na zdroj).")
    r.add_argument("--research-rescreen", action="store_true",
                   help="S --resume: znovu posoudit všechny nalezené zdroje aktuálním --model-mini "
                        "(vyhledávání se neopakuje; staré screening/výpisky/text se zazálohují).")
    r.add_argument("--research-longform-threshold", type=int, default=60,
                   help="Nad tento počet zdrojů se rešerše píše po kapitolách (default: 60).")
    r.add_argument("--research-no-cited-pass", action="store_true",
                   help="Vypnout druhý průchod OpenAlex řazený podle citovanosti.")
    r.add_argument("--research-csl", default=None, help="CSL styl citací pro pandoc: 'iso690' = přibalená ČSN ISO 690 (autor-rok, česky), nebo cesta k .csl.")
    r.add_argument("--no-docx", action="store_true", help="Research mode: negenerovat .docx.")

    p.add_argument(
        "--max-iters",
        type=int,
        default=None,
        help="Maximalni pocet iteraci (proposal default: 3).",
    )
    p.add_argument(
        "--section-retries",
        type=int,
        default=3,
        help="Maximalni pocet pokusu na sekci pro proposal mode (default: 3).",
    )
    p.add_argument(
        "--min-section-citations",
        type=int,
        default=1,
        help="Minimalni pocet citaci na sekci v proposal mode (default: 1).",
    )
    p.add_argument(
        "--dont-ask",
        "--dont_ask",
        action="store_true",
        help="Vypnout dotazy na uzivatele v proposal mode; chybejici informace se budou hledat v KB a webu.",
    )
    p.add_argument(
        "--proposal-llm1-model",
        default=None,
        help="Model override pro proposal LLM1 (architect).",
    )
    p.add_argument(
        "--proposal-llm2-model",
        default=None,
        help="Model override pro proposal LLM2 (researcher outline).",
    )
    p.add_argument(
        "--proposal-llm3-model",
        default=None,
        help="Model override pro proposal LLM3 (opponent outline).",
    )
    p.add_argument(
        "--proposal-llm4-model",
        default=None,
        help="Model override pro proposal LLM4 (researcher writer).",
    )
    p.add_argument(
        "--proposal-llm5-model",
        default=None,
        help="Model override pro proposal LLM5 (opponent final).",
    )
    p.add_argument(
        "--proposal-llm1-base-url",
        default=None,
        help="Base URL override pro proposal LLM1 (architect).",
    )
    p.add_argument(
        "--proposal-llm2-base-url",
        default=None,
        help="Base URL override pro proposal LLM2 (researcher outline).",
    )
    p.add_argument(
        "--proposal-llm3-base-url",
        default=None,
        help="Base URL override pro proposal LLM3 (opponent outline).",
    )
    p.add_argument(
        "--proposal-llm4-base-url",
        default=None,
        help="Base URL override pro proposal LLM4 (researcher writer).",
    )
    p.add_argument(
        "--proposal-llm5-base-url",
        default=None,
        help="Base URL override pro proposal LLM5 (opponent final).",
    )
    p.add_argument(
        "--reviewer-llm1-model",
        default=None,
        help="Model override pro reviewer LLM1 (architect).",
    )
    p.add_argument(
        "--reviewer-llm2-model",
        default=None,
        help="Model override pro reviewer LLM2 (reviewer).",
    )
    p.add_argument(
        "--reviewer-llm1-base-url",
        default=None,
        help="Base URL override pro reviewer LLM1 (architect).",
    )
    p.add_argument(
        "--reviewer-llm2-base-url",
        default=None,
        help="Base URL override pro reviewer LLM2 (reviewer).",
    )
    p.add_argument(
        "--llm-base-url",
        default=None,
        help="Override OpenAI-compatible LLM base URL (e.g. http://localhost:1234/v1).",
    )
    p.add_argument(
        "--reviewer-direct-pdf",
        action="store_true",
        help="Reviewer mode: include direct PDF text in LLM2 prompt when available.",
    )
    p.add_argument(
        "--presentation-tex",
        action="store_true",
        help="Presentation mode: convert Markdown to Beamer LaTeX/PDF.",
    )
    p.add_argument(
        "--presentation-pptx",
        action="store_true",
        help="Presentation mode: export Markdown deck to PowerPoint PPTX.",
    )
    p.add_argument(
        "--presentation-narration",
        action="store_true",
        help="Presentation mode: generate spoken narration text per slide.",
    )
    p.add_argument(
        "--presentation-narration-model",
        default=None,
        help="Model override for presentation narration.",
    )
    p.add_argument(
        "--presentation-tts",
        action="store_true",
        help="Presentation mode: synthesize audio from narration.",
    )
    p.add_argument(
        "--presentation-tts-mode",
        choices=["local", "openrouter"],
        default="openrouter",
        help="TTS backend for presentation mode (default: openrouter).",
    )
    p.add_argument(
        "--presentation-tts-model",
        default=None,
        help="OpenRouter TTS model name override (default: openai/gpt-4o-mini-tts-2025-12-15).",
    )
    p.add_argument(
        "--presentation-video",
        action="store_true",
        help="Presentation mode: render video from PDF slides and audio.",
    )
    p.add_argument(
        "--presentation-exclude-slides",
        default="",
        help="Comma-separated slide numbers or ranges to exclude (e.g., 2,5,10-12).",
    )
    p.add_argument(
        "--presentation-image-model",
        default=None,
        help="Presentation mode: OpenRouter image model override (default: openai/gpt-5.4-image-2).",
    )
    p.add_argument(
        "--no-image",
        action="store_true",
        help="Presentation mode: disable slide image generation.",
    )
    p.add_argument(
        "--presentation-citations",
        action="store_true",
        help="Presentation mode: include Harvard-style citations from MCP paper tools.",
    )
    p.add_argument(
        "--disable-general-knowledge-citation",
        action="store_true",
        help="Presentation mode: remove/forbid the marker 'General background knowledge' in slide text.",
    )
    p.add_argument(
        "-j",
        "--json",
        dest="json_path",
        default="book_structure.json",
        help="Cesta k JSON se strukturou (default: book_structure.json; paper uses paper_structure.json).",
    )
    p.add_argument(
        "-o",
        "--out-dir",
        default="out",
        help="Vystupni adresar pro .tex/.pdf/.md a sekce (default: ./out).",
    )
    p.add_argument(
        "--kb-dir",
        default=None,
        help="Volitelny adresar s PDF/DOCX/PPTX/MD/TXT pro RAG znalostni databazi. Pokud neni zadan, RAG se nepouzije.",
    )
    p.add_argument(
        "--kb1-dir",
        default=None,
        help="KB1 adresar pro proposal/reviewer mode (grant requirements / norms).",
    )
    p.add_argument(
        "--kb2-dir",
        default=None,
        help="KB2 adresar pro proposal/reviewer mode (project background / thesis).",
    )
    p.add_argument(
        "--rebuild-kb",
        action="store_true",
        help="Vynutit rebuild znalostni databaze (pokud je --kb-dir).",
    )
    p.add_argument(
        "--resume",
        action="store_true",
        help="Pokračovat z dříve uložených částečných výsledků v --out-dir.",
    )

    # Output format toggles
    p.add_argument("--no-tex", action="store_true", help="Negenerovat .tex výstup.")
    p.add_argument("--no-pdf", action="store_true", help="Negenerovat .pdf výstup.")
    p.add_argument("--no-md", action="store_true", help="Negenerovat .md výstup.")
    p.add_argument(
        "--docx",
        action="store_true",
        help="Ulozit finalni vystup take jako .docx (kde je podporovan pandoc export).",
    )

    # Non-interactive overrides
    g = p.add_mutually_exclusive_group()
    g.add_argument("--use-json", action="store_true", help="Pokud JSON existuje, použij jej bez dotazu.")
    g.add_argument("--use-txt", action="store_true", help="Pokud JSON existuje, vygenerovat nový z TXT bez dotazu.")

    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.mode == "paper" and getattr(args, "json_path", None) == "book_structure.json":
        args.json_path = "paper_structure.json"
    if args.mode == "presentation":
        if getattr(args, "presentation_input", None) and args.input == "book_input.txt":
            args.input = args.presentation_input
        if getattr(args, "json_path", None) == "book_structure.json":
            args.json_path = "presentation_structure.json"
    if args.mode == "proposal" and getattr(args, "max_iters", None) is None:
        args.max_iters = 3
    if args.mode == "research":
        backends = str(getattr(args, "research_backends", None) or "")
        if "mcp" not in [b.strip() for b in backends.split(",")]:
            # Research mode talks to OpenAlex/Crossref/Tavily directly; the MCP
            # gateway is only needed for the optional "mcp" backend.
            os.environ.setdefault("MCP_GATEWAY_ENABLE", "0")
    if getattr(args, "fail_fast_schema", False):
        os.environ["AUTOGENBOOK_FAIL_FAST_SCHEMA"] = "1"
    if getattr(args, "provider", None):
        os.environ["AUTOGENBOOK_PROVIDER"] = str(args.provider)
    if getattr(args, "model", None):
        os.environ["AUTOGENBOOK_MODEL"] = str(args.model)
    if getattr(args, "model_mini", None):
        os.environ["AUTOGENBOOK_MODEL_MINI"] = str(args.model_mini)
    if getattr(args, "llm_base_url", None):
        os.environ["AUTOGENBOOK_LLM_BASE_URL"] = str(args.llm_base_url)
    info = describe_provider()
    if "error" in info:
        print(f"Chyba: {info['error']}")
        return 2
    print(
        f"[LLM] provider={info['provider']} base_url={info['base_url']} "
        f"model={info['default_model']} mini={info['mini_model']} stream={info['stream']}"
    )
    out_dir = Path(args.out_dir).expanduser().resolve()
    args.run_ctx = RunContext.create(out_dir=out_dir, mode=args.mode)
    return run_orchestrator(args)


if __name__ == "__main__":
    raise SystemExit(main())

