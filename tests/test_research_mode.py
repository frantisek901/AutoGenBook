"""Offline tests for research mode (no network, no real LLM)."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import List

from autogenbook.pipelines.research_pipeline import parse_research_input, run_research
from autogenbook.research import render as R
from autogenbook.research.scholarly import (
    BackendError,
    CrossrefBackend,
    HttpClient,
    OpenAlexBackend,
    QuotaExceeded,
    SearchBackend,
)
from autogenbook.research.search import run_search
from autogenbook.research.sources import (
    SourcePool,
    apply_year_filter,
    make_source,
    normalize_doi,
    parse_bibtex,
    parse_identifier_list,
)


def _src(title, *, doi=None, authors=("Jana Nováková",), year=2020, backend="openalex", kind="paper", abstract="abc", **kw):
    return make_source(title=title, kind=kind, backend=backend, authors=list(authors), year=year, doi=doi,
                       abstract=abstract, **kw)


class SourcesTests(unittest.TestCase):
    def test_normalize_doi(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1000/ABC.1)"), "10.1000/abc.1")
        self.assertIsNone(normalize_doi("no doi here"))

    def test_dedupe_by_doi_and_title_merges_metadata(self):
        pool = SourcePool()
        a, new_a = pool.add(_src("Affective polarization online", doi="10.1000/x", abstract="short"))
        b, new_b = pool.add(_src("Affective Polarization Online!", doi=None, backend="crossref",
                                 abstract="a much longer abstract text", cited_by=50))
        c, new_c = pool.add(_src("Different title entirely here", doi="10.1000/X"))
        self.assertTrue(new_a)
        self.assertFalse(new_b)
        self.assertFalse(new_c)
        self.assertEqual(len(pool), 1)
        rec = pool.sources[0]
        self.assertEqual(rec["abstract"], "a much longer abstract text")
        self.assertEqual(rec["cited_by"], 50)
        self.assertEqual(set(rec["backends"]), {"openalex", "crossref"})
        self.assertEqual(rec["id"], "S0001")

    def test_cite_keys_unique_and_ascii(self):
        pool = SourcePool()
        r1, _ = pool.add(_src("Účinky sociálních sítí", authors=["Jiří Šťastný"]))
        r2, _ = pool.add(_src("Účinky sociálních médií", authors=["Jiří Šťastný"]))
        self.assertTrue(re.fullmatch(r"[a-z0-9]+", r1["cite_key"]))
        self.assertTrue(r1["cite_key"].startswith("stastny2020"))
        self.assertNotEqual(r1["cite_key"], r2["cite_key"])

    def test_pool_roundtrip_keeps_ids(self):
        pool = SourcePool()
        pool.add(_src("First paper about something"))
        pool.add(_src("Second paper about something"))
        reloaded = SourcePool(json.loads(json.dumps(pool.sources)))
        self.assertEqual([s["id"] for s in reloaded], ["S0001", "S0002"])
        rec, new = reloaded.add(_src("Third paper about something"))
        self.assertTrue(new)
        self.assertEqual(rec["id"], "S0003")

    def test_year_filter_keeps_unknown(self):
        self.assertTrue(apply_year_filter({"year": None}, 2010, 2020))
        self.assertFalse(apply_year_filter({"year": 2005}, 2010, None))
        self.assertFalse(apply_year_filter({"year": 2025}, None, 2020))

    def test_seed_parsers(self):
        ids = parse_identifier_list("# comment\nhttps://doi.org/10.1000/xyz\narXiv:2005.11401v2\nSome Title Here\n")
        self.assertEqual(ids, [{"doi": "10.1000/xyz"}, {"arxiv_id": "2005.11401"}, {"title": "Some Title Here"}])
        bib = parse_bibtex("@article{key1,\n  title={A {Nice} Title},\n  author={Doe, John and Roe, Jane},\n  year={2021},\n  doi={10.1/a}\n}\n")
        self.assertEqual(bib[0]["bib_key"], "key1")
        self.assertEqual(bib[0]["title"], "A Nice Title")
        self.assertEqual(bib[0]["authors"], ["Doe, John", "Roe, Jane"])


class RenderTests(unittest.TestCase):
    def test_validate_citations(self):
        md = ("Text [@good1; @bad] and [@bad2]. Narrative @good2 says. Mail me at a@b.cz. "
              "See [@good1, p. 4]. Unknown @nobody here.")
        clean, dropped, used = R.validate_citations(md, {"good1", "good2"})
        self.assertIn("[@good1]", clean)
        self.assertNotIn("bad", clean)
        self.assertIn("@good2 says", clean)
        self.assertIn("a@b.cz", clean)
        self.assertIn("[@good1, p. 4]", clean)
        self.assertNotIn("@nobody", clean)
        self.assertEqual(set(dropped), {"bad", "bad2", "nobody"})
        self.assertEqual(used, {"good1", "good2"})

    def test_bibtex_escaping_and_types(self):
        src = _src("Cats & dogs: 100% {fun}_x", doi="10.1000/a_b", authors=["Jan Novák", "Single"], work_type="journal-article",
                   venue="J. of #Things")
        src["cite_key"] = "novak2020cats"
        entry = R.bibtex_entry(src)
        self.assertTrue(entry.startswith("@article{novak2020cats,"))
        self.assertIn("Cats \\& dogs: 100\\% (fun)\\_x", entry)
        self.assertIn("author = {Novák, Jan and {Single}}", entry)
        self.assertIn("journal = {J. of \\#Things}", entry)
        self.assertIn("doi = {10.1000/a_b}", entry)

    def test_parse_input(self):
        text = ("Title: Moje rešerše\nLanguage: cs\nYears: 2010-2024\n\nTéma je o polarizaci.\n"
                "Questions:\n- První otázka?\nQ2: Druhá otázka?\n\nDalší text.")
        p = parse_research_input(text)
        self.assertEqual(p["title"], "Moje rešerše")
        self.assertEqual(p["language"], "cs")
        self.assertEqual((p["year_from"], p["year_to"]), (2010, 2024))
        self.assertEqual(p["questions"], ["První otázka?", "Druhá otázka?"])


# ---------------------------------------------------------------------------
# HTTP / backends with a fake session


class FakeResp:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = text or json.dumps(payload or {})

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)


class HttpTests(unittest.TestCase):
    def _client(self, responses, cache_dir=None):
        return HttpClient(cache_dir=cache_dir, session=FakeSession(responses), sleep=lambda s: None)

    def test_retry_then_success_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            http = self._client([FakeResp(429, {}), FakeResp(200, {"ok": 1})], cache_dir=Path(tmp))
            self.assertEqual(http.request("GET", "https://x/y", params={"a": 1, "api_key": "SECRET"}), {"ok": 1})
            # second call served from cache (no responses left)
            self.assertEqual(http.request("GET", "https://x/y", params={"a": 1, "api_key": "OTHER"}), {"ok": 1})
            self.assertEqual(len(http.session.calls), 2)
            for f in Path(tmp).iterdir():
                self.assertNotIn("SECRET", f.read_text())

    def test_daily_quota_raises_immediately(self):
        http = self._client([FakeResp(429, {}, headers={"Retry-After": "30000"})])
        with self.assertRaises(QuotaExceeded):
            http.request("GET", "https://x/y")

    def test_auth_error(self):
        http = self._client([FakeResp(403, {})])
        with self.assertRaises(BackendError):
            http.request("GET", "https://x/y")

    def test_openalex_parsing_and_fallback(self):
        work = {
            "id": "https://openalex.org/W1",
            "doi": "https://doi.org/10.1000/AA",
            "title": "Polarization study",
            "publication_year": 2021,
            "authorships": [{"author": {"display_name": "Petr Novák"}}],
            "primary_location": {"landing_page_url": "https://x", "source": {"display_name": "J Pol"}},
            "abstract_inverted_index": {"Hello": [0], "world": [1], "again": [3], "big": [2]},
            "cited_by_count": 12,
            "type": "article",
            "biblio": {"volume": "12", "issue": "3", "first_page": "100", "last_page": "120"},
        }
        http = self._client([FakeResp(200, {"results": []}), FakeResp(200, {"results": [work]})])
        b = OpenAlexBackend(api_key=None, mailto=None)
        b.http = http
        res = b.search("polarizace, sítě", 5, year_from=2010)
        self.assertEqual(len(res), 1)
        s = res[0]
        self.assertEqual(s["abstract"], "Hello world big again")
        self.assertEqual(s["doi"], "10.1000/aa")
        self.assertEqual(s["authors"], ["Petr Novák"])
        self.assertEqual((s["volume"], s["issue"], s["pages"]), ("12", "3", "100–120"))
        self.assertIn("pages = {100--120}", R.bibtex_entry(dict(s, cite_key="k")))
        first, second = http.session.calls
        self.assertIn("title_and_abstract.search:polarizace sítě", first[2]["params"]["filter"])
        self.assertIn("publication_year:2010-", first[2]["params"]["filter"])
        self.assertEqual(second[2]["params"]["search"], "polarizace sítě")

    def test_crossref_parsing_skips_front_matter(self):
        items = [
            {"DOI": "10.2/b", "title": ["Real article"], "subtitle": ["A subtitle"],
             "author": [{"given": "Eva", "family": "Malá"}], "issued": {"date-parts": [[2019, 1]]},
             "container-title": ["Sociologický časopis"], "abstract": "<jats:p>Abs</jats:p>", "type": "journal-article"},
            {"DOI": "10.2/c", "title": ["Copyright Page"], "type": "book-chapter"},
        ]
        http = self._client([FakeResp(200, {"message": {"items": items}})])
        b = CrossrefBackend(mailto=None)
        b.http = http
        res = b.search("q", 5)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["title"], "Real article: A subtitle")
        self.assertEqual(res[0]["abstract"], "Abs")
        self.assertEqual(res[0]["venue"], "Sociologický časopis")


# ---------------------------------------------------------------------------
# End-to-end pipeline with fake backends + fake LLM


class FakeBackend(SearchBackend):
    def __init__(self, name, n_per_query=6, kind="paper", fail=None):
        super().__init__(name=name, kind=kind)
        self.n = n_per_query
        self.fail = fail
        self.queries: List[str] = []

    def search(self, query, k, *, year_from=None, year_to=None, sort="relevance"):
        self.queries.append(f"{sort}:{query}")
        if self.fail:
            raise self.fail
        out = []
        for i in range(self.n):
            title = f"{query} study number {i}" if self.kind == "paper" else f"Blog post {query} {i}"
            out.append(make_source(title=title, kind=self.kind, backend=self.name, authors=[f"Author{i} Surname{i}"],
                                   year=2015 + i, doi=f"10.9999/{abs(hash(title)) % 10**8}" if self.kind == "paper" else None,
                                   venue="Journal" if self.kind == "paper" else "blog.example",
                                   abstract=f"Abstract of {title}", url=f"https://ex/{i}",
                                   work_type="article" if self.kind == "paper" else None))
        return out


class FakeLLM:
    """Answers each stage from the system prompt; records calls."""

    def __init__(self, model: str, calls: List[str]):
        self.config = SimpleNamespace(model=model, temperature=0.2)
        self.calls = calls
        self._usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def get_last_usage(self):
        return dict(self._usage)

    def get_total_tokens(self):
        return 15

    def get_total_cost_usd(self):
        return 0.0

    def get_last_usage_breakdown(self):
        return {}

    def get_last_cost_breakdown(self):
        return {}

    def estimate_cost_usd(self, usage=None):
        return 0.0

    def chat(self, messages, allow_tools=None, max_tokens=None, **kw):
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "designs literature searches" in system:
            self.calls.append("plan")
            return json.dumps({
                "title": "Test review",
                "research_questions": [{"id": "Q1", "text": "Does X affect Y?"}, {"id": "Q2", "text": "How is Z measured?"}],
                "queries": [{"q": "x effect y", "lang": "en", "question_ids": ["Q1"]},
                            {"q": "z measurement", "lang": "en", "question_ids": ["Q2"]}],
                "inclusion_criteria": ["empirical"], "exclusion_criteria": ["opinion"],
            })
        if "screen search results" in system:
            self.calls.append("screen")
            ids = re.findall(r"id: (S\d{4})", user)
            results = []
            for sid in ids:
                block = user.split(f"id: {sid}")[1].split("</source>")[0]
                # "study number 0/1/2" -> relevant to the question of its query; others irrelevant
                m = re.search(r"study number (\d)", block)
                score = 3 if m and int(m.group(1)) < 3 else (2 if "Blog" in block else 0)
                qid = "Q2" if "measurement" in block or "gap" in block else "Q1"
                results.append({"id": sid, "score": score, "question_ids": [qid], "reason": "test"})
            return "Here you go:\n```json\n" + json.dumps({"results": results}) + "\n```"
        if "extend a literature search" in system:
            self.calls.append("gap")
            return json.dumps({"queries": [{"q": "z gap measurement", "lang": "en", "question_ids": ["Q2"]},
                                           {"q": "x effect y", "lang": "en"}], "rationale": "cover Q2"})
        if "extract structured notes" in system:
            self.calls.append("extract")
            ids = re.findall(r"id: (S\d{4})", user)
            return json.dumps({"results": [{"id": i, "summary": f"Summary {i}.", "key_findings": ["F1"],
                                            "method": "survey", "contribution": "Q1", "limitations": None} for i in ids]})
        if "analytical backbone" in system:
            self.calls.append("synthesis")
            keys = re.findall(r"^\[([^\]]+)\]", user, re.M)
            return json.dumps({
                "themes": [{"title": "Theme A", "summary": "S", "cite_keys": keys[:2] + ["invented2020"], "question_ids": ["Q1"]}],
                "agreements": [], "disagreements": [], "gaps": [{"point": "G", "cite_keys": keys[2:3]}],
                "answers": [{"question_id": "Q1", "answer": "A", "cite_keys": keys[:1]}],
                "methodological_notes": "M", "future_research": ["F"],
            })
        if "not yet assigned to a chapter" in user:
            self.calls.append("place")
            keys = re.findall(r"^\[([^\]]+)\] \(rel", user, re.M)
            return json.dumps({"assignments": [{"cite_key": k, "theme_id": "T02"} for k in keys]})
        if "designing the structure of a large" in system:
            self.calls.append("outline")
            keys = re.findall(r"^\[([^\]]+)\] \(rel", user, re.M)
            half = len(keys) // 2
            # Leave the last key unassigned to exercise automatic placement; add one invented key.
            return json.dumps({"themes": [
                {"title": "Chapter A", "summary": "SA", "question_ids": ["Q1"], "cite_keys": keys[:half] + ["ghost1999x"]},
                {"title": "Chapter B", "summary": "SB", "question_ids": ["Q2"], "cite_keys": keys[half:-1]},
            ], "storyline": "A then B"})
        if "one chapter of a thorough scholarly" in system:
            if "SOURCES NOT YET CITED" in user:
                self.calls.append("integrate")
                section = user.split("<<<")[1].split(">>>")[0]
                keys = re.findall(r"^\[([^\]]+)\]", user.split("SOURCES NOT YET CITED")[1], re.M)
                return section + "\n\nIntegrated " + " ".join(f"[@{k}]" for k in keys) + ".\n"
            if "Write the introduction" in user:
                self.calls.append("intro")
                return "## Úvod a vymezení\n\nIntro text."
            if "Write the closing part" in user:
                self.calls.append("closing")
                return "## Závěr\n\nClosing text."
            self.calls.append("section")
            title = re.search(r"THIS CHAPTER: (.+)", user).group(1)
            core = user.split("CORE SOURCES")[1].split("SUPPLEMENTARY SOURCES")[0]
            keys = re.findall(r"^\[([^\]]+)\]", core, re.M)
            # cite only core sources -> supplementary ones must be added by the integration pass
            return f"## {title}\n\n" + ("Text. " * 30) + " ".join(f"[@{k}]" for k in keys) + "\n"
        if "literature review (rešerše)" in system:
            self.calls.append("review")
            keys = re.findall(r"^\[([^\]]+)\]", user, re.M)
            body = "# Title to strip\n\n## Úvod a vymezení\n\n" + ("Lorem ipsum dolor sit amet. " * 10)
            body += f"Evidence [@{keys[0]}; @fake2021thing] and @{keys[1]} argues. Also [@ghost2019].\n\n## Závěr\n\nDone [@{keys[2]}].\n"
            return body
        raise AssertionError("unexpected prompt: " + system[:80])


def dict_args(ns, **kw):
    d = dict(vars(ns))
    d.update(kw)
    return SimpleNamespace(**d)


def _args(out_dir: Path, **kw):
    base = dict(
        mode="research", research_input=None, research_topic="Effect of X on Y and measurement of Z in populations.",
        research_language="cs", research_query_langs="en", research_backends=None, research_max_sources=8,
        research_per_query=6, research_web_per_query=4, research_rounds=2, research_min_per_question=3,
        research_min_score=2, research_queries_per_lang=2, research_year_from=None, research_year_to=None,
        research_seed=None, research_exclude=None, research_sources_only=False, research_dry_run=False,
        research_workers=2, research_words=500, research_rescreen=False, research_longform_threshold=60, research_no_cited_pass=False, research_csl=None,
        no_pdf=True, no_docx=True, kb_dir=None, rebuild_kb=False, resume=False, out_dir=str(out_dir),
    )
    base.update(kw)
    return SimpleNamespace(**base)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"
        self.calls: List[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, args, backends):
        run_ctx = SimpleNamespace(out_dir=self.out, mode="research", run_id="test", to_json=lambda: {})
        factory = lambda model: FakeLLM(model, self.calls)
        return run_research(args, run_ctx, None, llm_factory=factory, http=object(), backends=backends)

    def test_end_to_end_and_resume(self):
        papers = FakeBackend("openalex")
        web = FakeBackend("tavily", n_per_query=3, kind="web")
        rc = self._run(_args(self.out, research_min_per_question=7), [papers, web])
        self.assertEqual(rc, 0)
        for name in ("plan.json", "search_log.jsonl", "sources.json", "screening.jsonl", "extracts.jsonl",
                     "synthesis.json", "review.md", "bibliography.md", "refs.bib", "sources.csv", "run_meta.json"):
            self.assertTrue((self.out / name).exists(), name)
        # openalex ran relevance + cited pass for both queries in round 1, plus a gap round
        self.assertIn("cited:x effect y", papers.queries)
        self.assertIn("relevance:z gap measurement", papers.queries)
        self.assertNotIn("cited:x effect y", web.queries)
        plan = json.loads((self.out / "plan.json").read_text())
        self.assertEqual(len(plan["rounds"]), 2)
        self.assertEqual([q["q"] for q in plan["rounds"][1]["queries"]], ["z gap measurement"])  # duplicate dropped
        self.assertEqual(self.calls.count("plan"), 1)
        self.assertEqual(self.calls.count("gap"), 1)

        sources = json.loads((self.out / "sources.json").read_text())
        included = [s for s in sources if s["status"] == "included"]
        self.assertEqual(len(included), 8)
        self.assertLessEqual(sum(1 for s in included if s["kind"] == "web"), 3)
        self.assertTrue(all(s["screen"]["score"] >= 2 for s in included))
        self.assertTrue(any(s["status"] == "excluded" for s in sources))
        keys = {s["cite_key"] for s in included}

        review = (self.out / "review.md").read_text()
        self.assertTrue(review.startswith("---\ntitle: \"Test review\""))
        self.assertIn("bibliography: refs.bib", review)
        self.assertIn("## Metodika rešerše", review)
        self.assertNotIn("Title to strip", review)
        cited = set(re.findall(r"@([A-Za-z0-9_]+)", review.split("## Metodika")[0].split("---", 2)[2]))
        self.assertTrue(cited)
        self.assertTrue(cited <= keys, cited - keys)
        self.assertNotIn("ghost2019", review)
        synthesis = json.loads((self.out / "synthesis.json").read_text())
        self.assertIn("invented2020", synthesis["dropped_cite_keys"])
        bib = (self.out / "refs.bib").read_text()
        self.assertEqual(bib.count("\n@"), len(included) - 1)
        meta = json.loads((self.out / "run_meta.json").read_text())
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["extra"]["research"]["included"], 8)

        # Resume: nothing left to do -> no LLM calls, no searches, same result.
        n_calls, n_queries = len(self.calls), len(papers.queries)
        rc = self._run(_args(self.out, resume=True, research_min_per_question=7), [papers, web])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls[n_calls:], ["review"] if not (self.out / "review_body.md").exists() else [])
        self.assertEqual(len(papers.queries), n_queries)

        # Fresh run without --resume moves the old artefacts aside.
        rc = self._run(_args(self.out, research_rounds=1), [papers, web])
        self.assertEqual(rc, 0)
        self.assertTrue(list(self.out.glob("_previous_*/plan.json")))

    def test_resume_with_more_sources_resynthesises(self):
        rc = self._run(_args(self.out, research_rounds=1, research_max_sources=4), [FakeBackend("openalex")])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls.count("synthesis"), 1)
        n_screen = self.calls.count("screen")
        rc = self._run(_args(self.out, research_rounds=1, research_max_sources=6, resume=True), [FakeBackend("openalex")])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls.count("screen"), n_screen)  # screening reused
        self.assertEqual(self.calls.count("synthesis"), 2)  # selection changed -> new synthesis + review
        self.assertEqual(self.calls.count("review"), 2)
        bib = (self.out / "refs.bib").read_text()
        self.assertEqual(bib.count("@article{") + bib.count("@misc{"), 6)

    def test_longform_all_sources(self):
        papers = FakeBackend("openalex")
        web = FakeBackend("tavily", n_per_query=3, kind="web")
        args = _args(self.out, research_rounds=1, research_max_sources=0, research_longform_threshold=5)
        rc = self._run(args, [papers, web])
        self.assertEqual(rc, 0)
        sources = json.loads((self.out / "sources.json").read_text())
        relevant = [s for s in sources if (s.get("screen") or {}).get("score", 0) >= 2]
        included = [s for s in sources if s["status"] == "included"]
        self.assertEqual(len(included), len(relevant))  # 0 = all relevant, web cap off
        self.assertTrue(any(s["kind"] == "web" for s in included))
        self.assertGreater(len(included), 5)
        self.assertEqual(self.calls.count("outline"), 1)
        self.assertEqual(self.calls.count("place"), 1)  # the left-out key is placed by the model
        self.assertEqual(self.calls.count("section"), 2)
        self.assertGreaterEqual(self.calls.count("integrate"), 1)
        self.assertNotIn("synthesis", self.calls)
        outline = json.loads((self.out / "outline.json").read_text())
        placed = [k for t in outline["themes"] for k in t["cite_keys"]]
        self.assertEqual(sorted(placed), sorted(s["cite_key"] for s in included))  # every source has a home
        self.assertNotIn("ghost1999x", placed)
        review = (self.out / "review.md").read_text()
        body = review.split("## Metodika")[0]
        cited = set(re.findall(r"@([A-Za-z0-9_]+)", body.split("---", 2)[2]))
        self.assertEqual(cited, {s["cite_key"] for s in included})  # all cited after integration
        self.assertLess(body.index("## Chapter A"), body.index("## Chapter B"))
        self.assertLess(body.index("## Úvod"), body.index("## Chapter A"))
        self.assertLess(body.index("## Chapter B"), body.index("## Závěr"))
        # resume: chapters reused, no LLM calls
        n = len(self.calls)
        rc = self._run(dict_args(args, resume=True), [papers, web])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls[n:], [])

    def test_rescreen_keeps_search(self):
        papers = FakeBackend("openalex")
        rc = self._run(_args(self.out, research_rounds=1), [papers])
        self.assertEqual(rc, 0)
        n_queries = len(papers.queries)
        n_screen = self.calls.count("screen")
        rc = self._run(_args(self.out, research_rounds=1, resume=True, research_rescreen=True), [papers])
        self.assertEqual(rc, 0)
        self.assertEqual(len(papers.queries), n_queries)  # no new searches
        self.assertEqual(self.calls.count("screen"), 2 * n_screen)  # everything screened again
        self.assertTrue(list(self.out.glob("_previous_screening_*/screening.jsonl")))

    def test_dry_run_makes_no_screening_calls(self):
        rc = self._run(_args(self.out, research_dry_run=True), [FakeBackend("openalex")])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, ["plan"])
        self.assertTrue((self.out / "sources.csv").exists())
        self.assertFalse((self.out / "review.md").exists())

    def test_sources_only(self):
        rc = self._run(_args(self.out, research_sources_only=True, research_rounds=1), [FakeBackend("openalex")])
        self.assertEqual(rc, 0)
        self.assertNotIn("extract", self.calls)
        self.assertTrue((self.out / "refs.bib").read_text().strip())

    def test_no_backend_available_is_an_error(self):
        class Down(FakeBackend):
            def available(self):
                return False, "down"

        rc = self._run(_args(self.out), [Down("openalex")])
        self.assertEqual(rc, 3)
        self.assertEqual(self.calls, [])

    def test_failing_backend_does_not_stop_others(self):
        bad = FakeBackend("crossref", fail=QuotaExceeded("quota"))
        rc = self._run(_args(self.out, research_rounds=1), [FakeBackend("openalex"), bad])
        self.assertEqual(rc, 0)
        self.assertEqual(len(bad.queries), 1)  # disabled after the first quota error
        log = [json.loads(l) for l in (self.out / "search_log.jsonl").read_text().splitlines()]
        self.assertTrue(any(e["backend"] == "crossref" and e.get("error") for e in log))

    def test_seeds_always_included(self):
        seed_file = Path(self.tmp.name) / "seeds.bib"
        seed_file.write_text("@book{mykey,\n  title={Seminal irrelevant-looking book title},\n"
                             "  author={Klasik, Karel},\n  year={1990},\n  publisher={Academia}\n}\n", encoding="utf-8")
        rc = self._run(_args(self.out, research_seed=str(seed_file), research_rounds=1), [FakeBackend("openalex")])
        self.assertEqual(rc, 0)
        sources = json.loads((self.out / "sources.json").read_text())
        seed = [s for s in sources if s.get("seed")]
        self.assertEqual(len(seed), 1)
        self.assertEqual(seed[0]["status"], "included")
        self.assertEqual(seed[0]["cite_key"], "mykey")


class MCPPromptTests(unittest.TestCase):
    def test_no_key_prompt_without_tty(self):
        import io
        import sys
        from unittest import mock

        import mcp_gateway

        client = mcp_gateway.MCPGatewayClient.__new__(mcp_gateway.MCPGatewayClient)
        client.api_key = None
        client.enabled = True
        client.prompt_echo = True
        with mock.patch.object(sys, "stdin", io.StringIO("")), mock.patch("builtins.input") as inp:
            client._prompt_for_api_key()
            inp.assert_not_called()


class SearchTests(unittest.TestCase):
    def test_search_log_and_found_by(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "log.jsonl"
            res = run_search([{"q": "abc", "lang": "en", "question_ids": ["Q1"]}], [FakeBackend("openalex", 2)],
                             per_query=2, year_from=None, year_to=None, log_path=log_path, round_no=1, log=lambda m: None)
            self.assertEqual(len(res["hits"]), 4)  # relevance + cited pass
            self.assertEqual(res["hits"][0]["found_by"][0]["question_ids"], ["Q1"])
            self.assertEqual(len(log_path.read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
