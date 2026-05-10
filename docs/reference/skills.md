# Skills Reference

_Auto-generated; do not hand-edit. Regenerate with `sb skills docs-write`._

SecondBrain skills are filesystem-backed `SKILL.md` bundles used as procedural
memory. The registry routes by frontmatter first, then loads body text and
linked `rules/` files only when a skill is selected.

| Skill | Version | Trust | Safety | Description |
| --- | --- | --- | --- | --- |
| `doc-writer` | 1.0.0 | local | standard | Assists with writing and improving project documentation including READMEs, architecture docs, API references, and user guides. Use when the user wants to write docs, update a README, document an API, or create a user guide. |
| `frontend-design` | 1.0.0 | local | standard | Create distinctive, production-grade frontend interfaces with high design quality. Use this skill when the user asks to build web components, pages, artifacts, posters, or applications (examples include websites, landing pages, dashboards, React components, HTML/CSS layouts, or when styling/beautifying any web UI). Generates creative, polished code and UI design that avoids generic AI aesthetics. |
| `internal-comms` | 1.0.0 | local | standard | A set of resources to help write internal communications using common company-friendly formats. Use this skill whenever the user asks to draft internal communications such as status reports, leadership updates, 3P updates, company newsletters, FAQs, incident reports, or project updates. |
| `mcp-builder` | 1.0.0 | local | standard | Guide for creating high-quality MCP (Model Context Protocol) servers that enable LLMs to interact with external services through well-designed tools. Use when building MCP servers to integrate external APIs or services, whether in Python (FastMCP) or Node/TypeScript (MCP SDK). |
| `skill-creator` | 1.0.0 | local | standard | Guides the user through creating a new SecondBrain skill folder with valid SKILL.md frontmatter, trigger phrases, structured instructions, and optional scripts/references/assets directories. Use when the user wants to create a new skill, build a skill, write a SKILL.md, or scaffold a skill pack. |
| `webapp-testing` | 1.0.0 | local | standard | Toolkit for interacting with and testing local web applications using Playwright. Supports verifying frontend functionality, debugging UI behavior, capturing browser screenshots, and viewing browser logs. |

## `doc-writer`

Assists with writing and improving project documentation including READMEs, architecture docs, API references, and user guides. Use when the user wants to write docs, update a README, document an API, or create a user guide.

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `write documentation`, `update the README`, `document this`, `create a user guide`, `write API docs`, `improve the docs` |
| Negative triggers | `delete docs`, `remove documentation` |
| Examples | Write or improve a README, API reference, user guide, architecture note, or changelog. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best for documentation drafting, structure review, and stale reference cleanup."}` |
| Path | `skills/doc-writer` |

## `frontend-design`

Create distinctive, production-grade frontend interfaces with high design quality. Use this skill when the user asks to build web components, pages, artifacts, posters, or applications (examples include websites, landing pages, dashboards, React components, HTML/CSS layouts, or when styling/beautifying any web UI). Generates creative, polished code and UI design that avoids generic AI aesthetics.

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `design a frontend page`, `build a landing page`, `improve this ui styling`, `create a react component ui`, `make this interface look better` |
| Negative triggers | `backend only change`, `cli only task` |
| Examples | Design or improve a frontend page, dashboard, React component, HTML layout, or web app UI. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best when paired with local UI inspection and responsive screenshot checks."}` |
| Path | `skills/frontend-design` |

## `internal-comms`

A set of resources to help write internal communications using common company-friendly formats. Use this skill whenever the user asks to draft internal communications such as status reports, leadership updates, 3P updates, company newsletters, FAQs, incident reports, or project updates.

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `write a status update`, `draft a leadership update`, `create a 3p update`, `write an internal newsletter`, `draft an incident update` |
| Negative triggers | `external marketing copy`, `public press release` |
| Examples | Draft a 3P update, leadership update, newsletter, FAQ, incident report, or project status note. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best for concise internal formats with clear audience and status context."}` |
| Path | `skills/internal-comms` |

## `mcp-builder`

Guide for creating high-quality MCP (Model Context Protocol) servers that enable LLMs to interact with external services through well-designed tools. Use when building MCP servers to integrate external APIs or services, whether in Python (FastMCP) or Node/TypeScript (MCP SDK).

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `build an mcp server`, `create mcp server`, `implement mcp tools`, `integrate an api with mcp`, `design mcp tool schema` |
| Negative triggers | `use an existing mcp server`, `only configure mcp client` |
| Examples | Design, build, or evaluate an MCP server for an external API or local tool surface. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best when the target API contract and expected agent workflows are available."}` |
| Path | `skills/mcp-builder` |

## `skill-creator`

Guides the user through creating a new SecondBrain skill folder with valid SKILL.md frontmatter, trigger phrases, structured instructions, and optional scripts/references/assets directories. Use when the user wants to create a new skill, build a skill, write a SKILL.md, or scaffold a skill pack.

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `create a skill`, `new skill`, `build a skill`, `scaffold skill`, `write a SKILL.md`, `make a skill pack` |
| Negative triggers | `delete skill`, `remove skill`, `uninstall skill` |
| Examples | Create a new skill folder, draft SKILL.md frontmatter, or scaffold a skill pack. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best for creating small, validated procedural skills with explicit triggers."}` |
| Path | `skills/skill-creator` |

## `webapp-testing`

Toolkit for interacting with and testing local web applications using Playwright. Supports verifying frontend functionality, debugging UI behavior, capturing browser screenshots, and viewing browser logs.

| Field | Value |
| --- | --- |
| Version | `1.0.0` |
| Trust level | `local` |
| Safety class | `standard` |
| Required tools | - |
| Triggers | `test this web app`, `automate browser testing`, `verify ui behavior`, `playwright test for local app`, `debug frontend with browser automation` |
| Negative triggers | `write unit tests only`, `backend api test only` |
| Examples | Use Playwright to inspect, test, debug, or screenshot a local web application. |
| Tests | sb skills validate --path skills --strict |
| Performance | `{"notes":"Best for browser-visible behavior after a local server is running."}` |
| Path | `skills/webapp-testing` |

