"""Regression tests for WebLiteratureAgent: it must actually query web sources.

Before the fix the agent called retrieve(..., allow_web=False) and then kept only
kind == "web" items, so it always returned an empty related-work list.
"""

import tempfile
import unittest
from pathlib import Path
from typing import List

from autogenbook.agents.base import AgentContext
from autogenbook.agents.literature_agent import WebLiteratureAgent
from autogenbook.prompts.registry import set_prompt_registry
from autogenbook.retrieval.manager import RetrievalManager
from autogenbook.retrieval.types import RetrievalItem


def _paper(idx: int) -> RetrievalItem:
    return RetrievalItem(
        rid=f"web:doi:10.1000/test{idx}",
        kind="web",
        source="search_semantic",
        loc="semantic",
        score=1.0,
        cite_key=f"paper{idx}",
        text=f"Abstract {idx}",
        url=f"https://doi.org/10.1000/test{idx}",
        title=f"Paper {idx}",
        authors=["A. Author"],
        year=2024,
        venue="Venue",
        doi=f"10.1000/test{idx}",
    )


class FakeMCP:
    def __init__(self, items: List[RetrievalItem]):
        self.items = items
        self.queries: List[str] = []

    def is_available(self) -> bool:
        return True

    def retrieve(self, query: str, k: int = 5) -> List[RetrievalItem]:
        self.queries.append(query)
        return self.items[:k]


class FakeLLM:
    """Selects the first candidate and returns a positioning statement."""

    def __init__(self):
        self.prompts: List[str] = []
        self.config = type("Cfg", (), {"model": "fake", "temperature": 0.0})()

    def chat_json(self, messages, expect="object"):
        user = messages[-1]["content"]
        self.prompts.append(user)
        return {
            "related_papers": [
                {"source_id": "web:doi:10.1000/test1", "relevance": "high"},
                {"source_id": "invented:id", "relevance": "high"},
            ],
            "novelty_risks": ["overlap"],
            "positioning_statement": "positioned",
        }

    def get_last_usage(self):
        return {}

    def get_last_cost_usd(self):
        return None

    def get_total_cost_usd(self):
        return None


class WebLiteratureAgentTests(unittest.TestCase):
    def setUp(self):
        set_prompt_registry(
            "paper",
            {"web_literature_system": "system", "web_literature_user": "{prompt}"},
        )

    def _run(self, manager, llm):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = AgentContext(run_id="t", out_dir=Path(tmp), retrieval_manager=manager, llm=llm, mode="paper")
            agent = WebLiteratureAgent(llm)
            return agent.run({"idea": "RAG for books", "keywords": ["rag"]}, ctx)

    def test_returns_related_work_from_mcp(self):
        mcp = FakeMCP([_paper(1), _paper(2)])
        manager = RetrievalManager(mcp_papers=mcp, enable_web=True, default_k=8)
        llm = FakeLLM()

        result = self._run(manager, llm)

        self.assertEqual(mcp.queries, ["RAG for books rag"])
        self.assertEqual(len(result["related_papers"]), 1)
        paper = result["related_papers"][0]
        self.assertEqual(paper["title"], "Paper 1")
        self.assertEqual(paper["bib_key"], "paper1")
        self.assertIn("@article{paper1", paper["bibtex"])
        self.assertEqual(result["positioning_statement"], "positioned")
        # Both candidates reached the LLM prompt.
        self.assertIn("Paper 2", llm.prompts[0])

    def test_drops_ids_not_in_candidates(self):
        manager = RetrievalManager(mcp_papers=FakeMCP([_paper(1)]), enable_web=True)
        result = self._run(manager, FakeLLM())
        ids = [p["source_id"] for p in result["related_papers"]]
        self.assertNotIn("invented:id", ids)

    def test_web_disabled_returns_empty_without_llm_call(self):
        mcp = FakeMCP([_paper(1)])
        manager = RetrievalManager(mcp_papers=mcp, enable_web=False)
        llm = FakeLLM()

        result = self._run(manager, llm)

        self.assertEqual(result["related_papers"], [])
        self.assertEqual(mcp.queries, [])
        self.assertEqual(llm.prompts, [])


if __name__ == "__main__":
    unittest.main()
