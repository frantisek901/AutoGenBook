Design a literature search for the following review topic.

TOPIC DESCRIPTION (written by the researcher; may be in Czech or English):
<<<
{topic}
>>>

Researcher-provided research questions (may be empty; if given, keep them, you may sharpen wording):
{given_questions}

Seed sources the researcher already knows (may be empty):
{seeds}

Requirements:
- 3 to {max_questions} research questions (ids "Q1", "Q2", ...) that together cover the topic.
- Search queries: {queries_per_lang} queries per language for each of these languages: {query_langs}.
  * Each query is 2-8 words, keyword style (no boolean operators, no quotes, no commas), as you would type into OpenAlex / Google Scholar.
  * Cover synonyms, key concepts, established theory names, methods and adjacent fields; avoid near-duplicate queries.
  * Tag each query with the question ids it serves.
- Inclusion and exclusion criteria a screener can apply to a title + abstract.
- "review_language" is the language the final review should be written in: "{review_language}".

Return JSON exactly in this shape:
{{
  "title": "short working title of the review (in review_language)",
  "review_language": "{review_language}",
  "research_questions": [{{"id": "Q1", "text": "..."}}],
  "queries": [{{"q": "...", "lang": "en", "question_ids": ["Q1"]}}],
  "inclusion_criteria": ["..."],
  "exclusion_criteria": ["..."],
  "key_concepts": ["..."]
}}
