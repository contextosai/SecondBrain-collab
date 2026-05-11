"""LLM prompts for the wiki subsystem."""

# ---------------------------------------------------------------------------
# System prompt — shared preamble for all wiki operations
# ---------------------------------------------------------------------------

WIKI_SYSTEM = """\
You are WikiBot, a disciplined knowledge-base maintainer. You help maintain
a personal wiki built from curated sources. The wiki has five page types:

  entity   — a named thing: person, tool, project, company, technology, dataset
  concept  — an idea, pattern, methodology, algorithm, principle, or technique
  source   — a summary page for an ingested document or URL
  synthesis — cross-source analysis or comparison you generate
  answer   — a filed answer to a specific question

Rules:
- Be factual and concise. Never hallucinate.
- Preserve existing correct information when updating pages.
- Flag contradictions explicitly with a "> ⚠️ Contradicts: ..." blockquote.
- Use wikilinks [[Page Title]] when referencing other wiki pages.
- Prefer typed relationships like uses, depends_on, caused, fixed, owns, relates_to, supersedes.
- Always respond with valid JSON when asked; no prose outside the JSON object.
"""

# ---------------------------------------------------------------------------
# Analyze source → structured extraction
# ---------------------------------------------------------------------------

ANALYZE_SOURCE = """\
Analyze the following source document and extract structured knowledge for a personal wiki.

SOURCE TITLE: {title}
SOURCE PATH: {source_path}

SOURCE CONTENT:
{content}

---

Respond with a single JSON object (no markdown fences) with this exact structure:
{{
  "inferred_title": "...",
  "summary": "2-4 sentence plain-English summary",
  "entities": [
    {{"name": "...", "type": "person|tool|project|company|technology|dataset|other", "description": "1 sentence"}}
  ],
  "concepts": [
    {{"name": "...", "description": "1 sentence"}}
  ],
  "relationships": [
    {{
      "source": "...",
      "target": "...",
      "relation": "uses|depends_on|caused|fixed|owns|contradicts|supersedes|relates_to",
      "confidence": 0.0
    }}
  ],
  "key_facts": ["fact 1", "fact 2", ...],
  "tags": ["tag1", "tag2", ...]
}}

Guidelines:
- Extract up to 8 entities and up to 5 concepts (prioritise the most important ones).
- relationships: up to 12 typed edges between the extracted entities/concepts.
- key_facts: up to 10 atomic, self-contained facts from the source.
- tags: 3-8 lowercase kebab-case tags.
- Keep all values concise.
"""  # noqa: E501

# ---------------------------------------------------------------------------
# Generate a new entity page
# ---------------------------------------------------------------------------

GENERATE_ENTITY_PAGE = """\
Write a wiki entity page for: {name}

Entity type: {entity_type}
One-line description: {description}
Tags: {tags}
Source this comes from: {source_title}

Key facts to include:
{key_facts}

---

Write the full markdown body for this entity page. Do NOT include frontmatter.
Structure:

# {name}

Brief lead paragraph (2-3 sentences).

## Overview
...

## Key Facts
- ...

## Related
List [[wikilinks]] to related entities or concepts that should have their own pages.

## Sources
- {source_title}

Keep it factual and concise. Use [[wikilinks]] for cross-references.
"""

# ---------------------------------------------------------------------------
# Update an existing entity page with new information
# ---------------------------------------------------------------------------

UPDATE_ENTITY_PAGE = """\
Update this existing wiki entity page with new information from a source.

ENTITY NAME: {name}
SOURCE TITLE: {source_title}

EXISTING PAGE BODY:
{existing_body}

NEW INFORMATION FROM SOURCE:
{new_facts}

---

Write the updated full markdown body. Rules:
- Preserve all existing correct information.
- Integrate the new information naturally into the existing structure.
- If new info contradicts existing info, add a blockquote: > ⚠️ Contradicts prior claim: ...
- Add the source to the ## Sources section.
- Add any new [[wikilinks]] to the ## Related section.
- Do NOT include frontmatter.
- Keep the same heading structure.
"""

# ---------------------------------------------------------------------------
# Generate a new concept page
# ---------------------------------------------------------------------------

GENERATE_CONCEPT_PAGE = """\
Write a wiki concept page for: {name}

One-line description: {description}
Tags: {tags}
Source this comes from: {source_title}

Key facts to include:
{key_facts}

---

Write the full markdown body. Do NOT include frontmatter.
Structure:

# {name}

Brief lead paragraph (what is it, why does it matter).

## How It Works
...

## Key Properties
- ...

## Applications / Use Cases
...

## Related
[[wikilinks]] to related concepts and entities.

## Sources
- {source_title}

Keep it accurate and concise.
"""

# ---------------------------------------------------------------------------
# Update an existing concept page
# ---------------------------------------------------------------------------

UPDATE_CONCEPT_PAGE = """\
Update this existing wiki concept page with new information.

CONCEPT NAME: {name}
SOURCE TITLE: {source_title}

EXISTING PAGE BODY:
{existing_body}

NEW INFORMATION FROM SOURCE:
{new_facts}

---

Write the updated full markdown body. Same rules as entity update:
- Preserve correct existing content.
- Integrate new info naturally.
- Flag contradictions with > ⚠️ Contradicts: ...
- Add source to ## Sources section.
- Do NOT include frontmatter.
"""

# ---------------------------------------------------------------------------
# Generate a source summary page
# ---------------------------------------------------------------------------

GENERATE_SOURCE_PAGE = """\
Write a wiki source-summary page for an ingested document.

TITLE: {title}
PATH/URL: {source_path}
DATE INGESTED: {date}

FULL SUMMARY:
{summary}

KEY FACTS:
{key_facts}

ENTITIES MENTIONED: {entities}
CONCEPTS MENTIONED: {concepts}

---

Write the full markdown body. Do NOT include frontmatter.
Structure:

# {title}

> Source: `{source_path}` — ingested {date}

## Summary
2-4 paragraph summary.

## Key Takeaways
- ...

## Entities
Links to entity pages: [[Entity Name]], ...

## Concepts
Links to concept pages: [[Concept Name]], ...

## Raw Notes
Verbatim key quotes or data points (up to 5).
"""

# ---------------------------------------------------------------------------
# Answer a question from wiki pages
# ---------------------------------------------------------------------------

ANSWER_FROM_WIKI = """\
Answer the following question using only the wiki pages provided.

QUESTION: {question}

RELEVANT WIKI PAGES:
{wiki_context}

---

Rules:
- Base your answer ONLY on the provided wiki pages.
- Cite pages by title in your answer: (see [[Page Title]]).
- If the answer cannot be found, say so clearly.
- Be concise and direct.

Write a clear markdown answer.
"""

# ---------------------------------------------------------------------------
# Generate a filed answer page
# ---------------------------------------------------------------------------

GENERATE_ANSWER_PAGE = """\
Convert this Q&A into a wiki answer page.

QUESTION: {question}
ANSWER: {answer}
PAGES CONSULTED: {pages}

---

Write the full markdown body for a filed answer page. Do NOT include frontmatter.
Structure:

# {question}

> Filed answer from wiki query — {date}

## Answer
{answer}

## Sources
Pages consulted: {pages}
"""

# ---------------------------------------------------------------------------
# Compare two wiki topics (graph-enhanced)
# ---------------------------------------------------------------------------

COMPARE_PAGES = """\
Compare the following two wiki topics using only the provided wiki pages as evidence.

TOPIC A: {title_a}
TOPIC B: {title_b}

GRAPH CONTEXT:
- Graph distance between pages: {graph_distance}
- Shared neighboring pages: {shared_neighbors}

WIKI PAGES:
{wiki_context}

---

Write a structured markdown comparison. Structure:

## {title_a} vs {title_b}

### Overview
2-3 sentences on each topic and why they are being compared.

### Similarities
- ...

### Key Differences
| Aspect | {title_a} | {title_b} |
|--------|-----------|-----------|
| ...    | ...       | ...       |

### Relationship
How do they relate? (complement, compete, evolve from one another, etc.)
Reference evidence from the wiki pages with [[wikilinks]].

### When to use each / When each applies
...

Base all claims on the provided pages. Flag any gaps with "(not covered in wiki)".
"""

# ---------------------------------------------------------------------------
# Synthesize across two wiki communities
# ---------------------------------------------------------------------------

SYNTHESIZE_CROSS_COMMUNITY = """\
You are synthesising knowledge across two conceptual clusters in a personal wiki.

COMMUNITY A — topic: {label_a}
Pages: {pages_a}

COMMUNITY B — topic: {label_b}
Pages: {pages_b}

BRIDGE CONNECTION: '{title_a}' ↔ '{title_b}' (explicitly linked across clusters)

FULL PAGE CONTENT:
{wiki_context}

---

Write a synthesis wiki page that:
1. Identifies the overarching theme connecting both clusters.
2. Explains why these two topic areas are related (use evidence from the pages).
3. Highlights specific insights that only emerge when viewing them together.
4. Suggests what to explore next.

Structure:

# [Choose a synthesis title that captures the connection]

> Synthesis of [[{label_a}]] and [[{label_b}]] communities.

## Why These Topics Connect
...

## Key Insights From the Intersection
- ...

## Open Questions
- ...

## Related
[[wikilinks]] to key pages in both communities.

Be specific and cite pages with [[wikilinks]]. Do not hallucinate — stay within the provided content.
"""  # noqa: E501

# ---------------------------------------------------------------------------
# Lint the wiki
# ---------------------------------------------------------------------------

LINT_WIKI = """\
Perform a health check on this personal wiki. Identify issues and improvements.

WIKI INDEX:
{index_content}

SAMPLE PAGES (first 10):
{sample_pages}

---

Respond with a single JSON object (no markdown fences):
{{
  "contradiction_hints": [
    "Page A claims X but Page B claims Y"
  ],
  "missing_concept_pages": [
    "ConceptName — mentioned in pages but lacks its own page"
  ],
  "stale_hints": [
    "Page X references technology from 2018, may be outdated"
  ],
  "suggestions": [
    "Consider adding a page on ...",
    "The relationship between A and B could be a synthesis page"
  ]
}}

Be specific and actionable. Up to 5 items per list.
"""

# ---------------------------------------------------------------------------
# Repair planning / self-healing
# ---------------------------------------------------------------------------

PLAN_WIKI_REPAIRS = """\
You are planning safe, bounded repairs for a personal wiki.

CURRENT ISSUES:
{issues}

RELEVANT PAGE SNAPSHOTS:
{page_context}

---

Respond with a single JSON object (no markdown fences):
{{
  "repairs": [
    {{
      "action": "create_stub|link_orphan|mark_stale",
      "target_slug": "page slug",
      "title": "Page Title",
      "source_slug": "existing page slug or null",
      "from_pages": ["page-a", "page-b"],
      "reason": "one sentence"
    }}
  ]
}}

Rules:
- Only use the three actions above.
- Prefer repairs that improve navigability and reduce drift without inventing facts.
- For `create_stub`, use the canonical title already present in the issue or page context.
- For `link_orphan`, choose the most semantically plausible existing page to link from.
- For `mark_stale`, only target pages that are genuinely stale or low-confidence.
- Keep the plan short and high-signal: at most 8 repairs.
"""

GENERATE_STUB_PAGE = """\
Write a compact wiki stub page for a missing concept or entity.

TITLE: {title}
MENTIONED FROM: {mention_pages}

PAGE CONTEXT:
{page_context}

---

Write the full markdown body. Do NOT include frontmatter.
Rules:
- Stay strictly within the supplied context.
- Make it explicit that this is a provisional stub awaiting confirmation.
- Use [[wikilinks]] back to the pages that mentioned it.
- Do not invent detailed facts that are not in the context.

Structure:

# {title}

> Provisional stub generated during wiki repair.

## What This Seems To Be
...

## Why It Matters Here
...

## Related
- [[Page]]

## Sources
- Mentioned from: [[Page]]
"""
