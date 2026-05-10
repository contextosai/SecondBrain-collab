---
created_at: '2026-04-05T05:48:49.773536+00:00'
slug: yaml-frontmatter
sources:
- brain/wiki/README.md
tags:
- wiki
- knowledge-base
- llm
- personal-knowledge-management
- information-retrieval
- second-brain
title: YAML frontmatter
type: concept
updated_at: '2026-04-05T05:48:49.773536+00:00'
---

# YAML frontmatter

YAML frontmatter is a block of [[metadata]] at the top of a markdown file, enclosed in triple dashes (`---`). It allows you to define structured data associated with the content of the file, which can be used for various purposes like categorization, templating, and querying.

## How It Works

The frontmatter is placed at the very beginning of a markdown file and is delineated by `---` at the top and bottom. The content within these delimiters is written in YAML format. Parsers read this section to extract the metadata, and then process the rest of the file as regular markdown.

## Key Properties

-   **Structured Data:**  Allows you to define key-value pairs in a structured format.
-   **Flexibility:**  Supports various data types, including strings, numbers, lists, and nested objects.
-   **Machine-Readable:**  Easily parsed by scripts and applications.

## Applications / Use Cases

-   **Wiki Metadata:**  Used in wikis to store page titles, tags, and other metadata.
-   **Static Site Generators:**  Used by tools like Jekyll and Hugo to define page layouts, titles, and other configurations.
-   **Content Management Systems:**  Used to store metadata for articles, blog posts, and other content types.

## Related

-   [[Markdown]]
-   [[YAML]]
-   [[Metadata]]

## Sources

-   SecondBrain Wiki System