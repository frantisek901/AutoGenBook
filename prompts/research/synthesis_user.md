Review topic: {title}

Research questions:
{questions}

Write all text values in {language_name}.

Notes on the included sources (cite key in square brackets):
{notes}

Return JSON:
{{
  "themes": [
    {{"title": "...", "summary": "3-5 sentences synthesising the theme", "cite_keys": ["key1", "key2"],
      "question_ids": ["Q1"]}}
  ],
  "agreements": [{{"point": "...", "cite_keys": ["..."]}}],
  "disagreements": [{{"point": "what is contested and between whom", "cite_keys": ["..."]}}],
  "gaps": [{{"point": "what is missing in the literature", "cite_keys": ["..."]}}],
  "answers": [{{"question_id": "Q1", "answer": "3-6 sentences, evidence-based", "cite_keys": ["..."]}}],
  "methodological_notes": "1 paragraph on the dominant methods, data and their limits",
  "future_research": ["..."]
}}
Use 4-8 themes. Use only cite keys from the notes.
