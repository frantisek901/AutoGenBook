Review topic: {title}

Research questions:
{questions}

Write the notes in {language_name}.

Sources:
{sources}

For each source return:
- "summary": 2-3 sentences, what the work does and finds
- "key_findings": up to 4 short bullet strings (empty list if the abstract has none)
- "method": study type / design / data in one phrase (e.g. "survey experiment, N=2,000, US"), or null
- "contribution": how it helps answer the research questions (name the ids)
- "limitations": one phrase or null

Return JSON: {{"results": [{{"id": "S0001", "summary": "...", "key_findings": ["..."], "method": "...", "contribution": "...", "limitations": null}}]}}
