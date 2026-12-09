"""Canonical source records: normalisation, deduplication, cite keys, seeds.

A source is a plain JSON-serialisable dict (see docs/research_mode_design.md,
section 5). Plain dicts keep the artefacts (sources.json) trivially readable
from R/pandas and make resume a matter of json.load.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)
_ARXIV_RE = re.compile(r"(?:arxiv[:/]\s*|abs/)?(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)
_STOPWORDS = {
    "a", "an", "the", "of", "on", "in", "for", "and", "to", "with", "from", "by",
    "at", "is", "are", "towards", "toward", "into", "via", "how", "what", "why",
    "do", "does", "o", "v", "ve", "na", "a", "k", "ke", "z", "ze", "s", "se", "u",
    "pro", "jak", "co", "der", "die", "das", "und", "le", "la", "les", "de",
}


def ascii_fold(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def normalize_doi(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    match = _DOI_RE.search(str(value))
    if not match:
        return None
    doi = match.group(0).strip().rstrip(".,;)]}").lower()
    return doi or None


def normalize_arxiv(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    match = _ARXIV_RE.search(str(value))
    return match.group(1) if match else None


def normalize_title(title: Optional[str]) -> str:
    folded = ascii_fold(title or "").lower()
    folded = re.sub(r"<[^>]+>", " ", folded)
    return re.sub(r"[^a-z0-9]+", "", folded)[:160]


def strip_markup(text: Optional[str]) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", " ", str(text).replace("\ufeff", "").replace("\u200b", ""))
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _coerce_year(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        year = int(str(value)[:4])
    except (TypeError, ValueError):
        return None
    if 1500 <= year <= datetime.now().year + 1:
        return year
    return None


def make_source(
    *,
    title: Optional[str],
    kind: str,
    backend: str,
    authors: Optional[Iterable[str]] = None,
    year: Any = None,
    venue: Optional[str] = None,
    doi: Optional[str] = None,
    arxiv_id: Optional[str] = None,
    url: Optional[str] = None,
    abstract: Optional[str] = None,
    cited_by: Optional[int] = None,
    work_type: Optional[str] = None,
    language: Optional[str] = None,
    external_id: Optional[str] = None,
    pdf_url: Optional[str] = None,
    volume: Optional[str] = None,
    issue: Optional[str] = None,
    pages: Optional[str] = None,
    publisher: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a canonical source dict. The id is assigned later by `assign_ids`."""
    doi_n = normalize_doi(doi) or normalize_doi(url)
    arxiv_n = normalize_arxiv(arxiv_id) if arxiv_id else None
    if not arxiv_n and url and "arxiv.org" in url:
        arxiv_n = normalize_arxiv(url)
    clean_authors = [strip_markup(a) for a in (authors or []) if a and strip_markup(a)]
    record: Dict[str, Any] = {
        "id": "",
        "cite_key": "",
        "title": strip_markup(title) or "",
        "authors": clean_authors,
        "year": _coerce_year(year),
        "venue": strip_markup(venue) or None,
        "doi": doi_n,
        "arxiv_id": arxiv_n,
        "url": url or (f"https://doi.org/{doi_n}" if doi_n else None),
        "pdf_url": pdf_url or None,
        "volume": str(volume) if volume else None,
        "issue": str(issue) if issue else None,
        "pages": str(pages) if pages else None,
        "publisher": strip_markup(publisher) or None,
        "abstract": strip_markup(abstract),
        "cited_by": int(cited_by) if isinstance(cited_by, (int, float)) else None,
        "type": work_type or None,
        "language": language or None,
        "kind": kind,
        "backends": [backend],
        "external_ids": {backend: external_id} if external_id else {},
        "found_by": [],
        "status": "candidate",
        "screen": None,
    }
    record["metadata_complete"] = metadata_complete(record)
    return record


def metadata_complete(src: Dict[str, Any]) -> bool:
    return bool(src.get("title") and src.get("authors") and src.get("year") and (src.get("doi") or src.get("venue")))


def dedupe_keys(src: Dict[str, Any]) -> List[str]:
    keys: List[str] = []
    if src.get("doi"):
        keys.append(f"doi:{src['doi']}")
    if src.get("arxiv_id"):
        keys.append(f"arxiv:{src['arxiv_id']}")
    title = normalize_title(src.get("title"))
    if len(title) >= 12:
        keys.append(f"title:{title}")
    elif src.get("url"):
        keys.append(f"url:{str(src['url']).rstrip('/').lower()}")
    return keys


def _richness(src: Dict[str, Any]) -> int:
    score = 0
    for field in ("doi", "year", "venue", "abstract"):
        if src.get(field):
            score += 1
    score += min(len(src.get("authors") or []), 3)
    if src.get("kind") == "paper":
        score += 2
    return score


def merge_into(base: Dict[str, Any], other: Dict[str, Any]) -> Dict[str, Any]:
    """Merge `other` into `base` (mutates and returns base)."""
    if _richness(other) > _richness(base):
        primary, secondary = other, base
    else:
        primary, secondary = base, other
    merged = dict(primary)
    for field in ("title", "year", "venue", "doi", "arxiv_id", "url", "pdf_url", "type", "language",
                  "volume", "issue", "pages", "publisher"):
        if not merged.get(field) and secondary.get(field):
            merged[field] = secondary[field]
    if not merged.get("authors") and secondary.get("authors"):
        merged["authors"] = list(secondary["authors"])
    if len(secondary.get("abstract") or "") > len(merged.get("abstract") or ""):
        merged["abstract"] = secondary["abstract"]
    cb = [c for c in (base.get("cited_by"), other.get("cited_by")) if isinstance(c, int)]
    merged["cited_by"] = max(cb) if cb else None
    merged["backends"] = sorted(set(base.get("backends") or []) | set(other.get("backends") or []))
    ext = dict(base.get("external_ids") or {})
    ext.update(other.get("external_ids") or {})
    merged["external_ids"] = ext
    found = list(base.get("found_by") or [])
    for hit in other.get("found_by") or []:
        if hit not in found:
            found.append(hit)
    merged["found_by"] = found
    if "paper" in (base.get("kind"), other.get("kind")):
        merged["kind"] = "paper"
    if "seed" in (base.get("kind"), other.get("kind")) or base.get("seed") or other.get("seed"):
        merged["seed"] = True
    # Keep identity and screening state from the record that was already in the pool.
    for field in ("id", "cite_key", "status", "screen"):
        if base.get(field):
            merged[field] = base[field]
    merged["metadata_complete"] = metadata_complete(merged)
    base.clear()
    base.update(merged)
    return base


class SourcePool:
    """Deduplicating container for source records."""

    def __init__(self, sources: Optional[Iterable[Dict[str, Any]]] = None) -> None:
        self.sources: List[Dict[str, Any]] = []
        self._index: Dict[str, int] = {}
        self._used_keys: set[str] = set()
        self._used_ids: set[str] = set()
        for src in sources or []:
            self.add(src)

    def __len__(self) -> int:
        return len(self.sources)

    def __iter__(self):
        return iter(self.sources)

    def by_id(self) -> Dict[str, Dict[str, Any]]:
        return {s["id"]: s for s in self.sources}

    def by_cite_key(self) -> Dict[str, Dict[str, Any]]:
        return {s["cite_key"]: s for s in self.sources}

    def add(self, src: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Add a source; returns (record_in_pool, is_new)."""
        keys = dedupe_keys(src)
        if not keys:
            return src, False
        hit_idx = next((self._index[k] for k in keys if k in self._index), None)
        if hit_idx is not None:
            record = merge_into(self.sources[hit_idx], src)
            for key in dedupe_keys(record):
                self._index.setdefault(key, hit_idx)
            return record, False
        record = dict(src)
        if not record.get("id") or record["id"] in self._used_ids:
            record["id"] = self._new_id(record)
        if not record.get("cite_key") or record["cite_key"] in self._used_keys:
            record["cite_key"] = self._new_cite_key(record)
        self._used_ids.add(record["id"])
        self._used_keys.add(record["cite_key"])
        idx = len(self.sources)
        self.sources.append(record)
        for key in keys:
            self._index[key] = idx
        return record, True

    def _new_id(self, src: Dict[str, Any]) -> str:
        return f"S{len(self.sources) + 1:04d}"

    def _new_cite_key(self, src: Dict[str, Any]) -> str:
        base = make_cite_key(src)
        key = base
        suffix = ord("a")
        while key in self._used_keys:
            key = f"{base}{chr(suffix)}"
            suffix += 1
            if suffix > ord("z"):
                key = f"{base}_{len(self._used_keys)}"
                break
        return key


def make_cite_key(src: Dict[str, Any]) -> str:
    authors = src.get("authors") or []
    if authors:
        first = authors[0]
        if "," in first:
            last = first.split(",")[0]
        else:
            last = first.split()[-1] if first.split() else first
    else:
        last = (src.get("venue") or src.get("kind") or "anon").split()[0]
    last = re.sub(r"[^a-z0-9]", "", ascii_fold(last).lower()) or "anon"
    year = str(src.get("year") or "nd")
    words = [w for w in re.findall(r"[a-z0-9]+", ascii_fold(src.get("title") or "").lower()) if w not in _STOPWORDS]
    word = words[0] if words else ""
    return f"{last[:20]}{year}{word[:12]}"


def metadata_score(src: Dict[str, Any], *, now_year: Optional[int] = None) -> float:
    """Deterministic tie-breaker: citations, metadata completeness, recency."""
    now_year = now_year or datetime.now().year
    score = 0.0
    cited = src.get("cited_by") or 0
    score += min(math.log10(cited + 1), 4.0)
    if src.get("doi"):
        score += 0.5
    if src.get("abstract"):
        score += 0.5
    if src.get("kind") == "paper":
        score += 0.5
    year = src.get("year")
    if year:
        age = max(now_year - int(year), 0)
        score += max(0.0, 1.0 - age / 25.0)
    return round(score, 3)


def apply_year_filter(src: Dict[str, Any], year_from: Optional[int], year_to: Optional[int]) -> bool:
    year = src.get("year")
    if year is None:
        return True  # unknown year: let screening decide
    if year_from and year < year_from:
        return False
    if year_to and year > year_to:
        return False
    return True


# ---------------------------------------------------------------------------
# Seeds and exclusions


def parse_identifier_list(text: str) -> List[Dict[str, str]]:
    """Parse a free-form list of DOIs / arXiv ids / titles (one per line)."""
    entries: List[Dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        doi = normalize_doi(line)
        if doi:
            entries.append({"doi": doi})
            continue
        arxiv = normalize_arxiv(line) if re.search(r"arxiv|^\d{4}\.\d{4,5}", line, re.I) else None
        if arxiv:
            entries.append({"arxiv_id": arxiv})
            continue
        entries.append({"title": line})
    return entries


def parse_bibtex(text: str) -> List[Dict[str, Any]]:
    """Very small BibTeX reader: enough for title/author/year/doi/journal/url."""
    entries: List[Dict[str, Any]] = []
    for match in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,(.*?)\n\}", text, re.S):
        body = match.group(3)
        fields: Dict[str, str] = {}
        for fm in re.finditer(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|\d+)", body, re.S):
            value = fm.group(2).strip()
            if value[:1] in "{\"":
                value = value[1:-1]
            fields[fm.group(1).lower()] = re.sub(r"[{}]", "", re.sub(r"\s+", " ", value)).strip()
        authors = [a.strip() for a in fields.get("author", "").split(" and ") if a.strip()]
        entries.append(
            {
                "bib_key": match.group(2),
                "title": fields.get("title"),
                "authors": authors,
                "year": fields.get("year"),
                "venue": fields.get("journal") or fields.get("booktitle") or fields.get("publisher"),
                "doi": fields.get("doi"),
                "url": fields.get("url"),
                "abstract": fields.get("abstract"),
                "arxiv_id": fields.get("eprint"),
            }
        )
    return entries


def load_seed_file(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".bib" or re.search(r"^\s*@\w+\s*\{", text, re.M):
        return parse_bibtex(text)
    return parse_identifier_list(text)


def is_excluded(src: Dict[str, Any], exclusions: List[Dict[str, Any]]) -> bool:
    if not exclusions:
        return False
    doi = src.get("doi")
    arxiv = src.get("arxiv_id")
    title = normalize_title(src.get("title"))
    for ex in exclusions:
        if ex.get("doi") and doi and normalize_doi(ex["doi"]) == doi:
            return True
        if ex.get("arxiv_id") and arxiv and normalize_arxiv(ex["arxiv_id"]) == arxiv:
            return True
        if ex.get("title") and title and normalize_title(ex["title"]) == title:
            return True
    return False


def format_authors_short(authors: List[str], *, max_names: int = 3) -> str:
    if not authors:
        return "Anon."
    if len(authors) > max_names:
        return ", ".join(authors[:max_names]) + " et al."
    return ", ".join(authors)
