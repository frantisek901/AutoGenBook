Review topic: {title}

Research questions:
{questions}

Write all text values in {language_name}.

Catalogue of ALL {n_sources} included sources. Each line: [cite_key] (relevance 3 = core, 2 = supplementary; question ids)
authors (year). title — short summary.
{catalogue}

Task:
- Design {min_themes}-{max_themes} analytical themes that together cover the research questions and the literature.
  Order them so that the review reads as a coherent argument (concepts and definitions first, then measurement /
  operationalisation, then contexts and comparisons, then the national case, if applicable).
- Assign EVERY cite key to exactly one theme (its primary home). Balance theme sizes where possible; no theme with
  fewer than 5 sources.
- For each theme write a 3-5 sentence synthesis of what the literature says, mainly based on relevance-3 sources.

Return JSON:
{{
  "themes": [
    {{"id": "T1", "title": "...", "summary": "...", "question_ids": ["Q1"], "cite_keys": ["key1", "key2"]}}
  ],
  "storyline": "2-3 sentences on how the themes build the argument of the review"
}}
