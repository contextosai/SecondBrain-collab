---
name: internal-comms
description: A set of resources to help write internal communications using common company-friendly formats. Use this skill whenever the user asks to draft internal communications such as status reports, leadership updates, 3P updates, company newsletters, FAQs, incident reports, or project updates.
version: "1.0.0"
triggers:
  - write a status update
  - draft a leadership update
  - create a 3p update
  - write an internal newsletter
  - draft an incident update
negative_triggers:
  - external marketing copy
  - public press release
allowed_tools: []
required_tools: []
examples:
  - "Draft a 3P update, leadership update, newsletter, FAQ, incident report, or project status note."
tests:
  - "sb skills validate --path skills --strict"
performance:
  notes: "Best for concise internal formats with clear audience and status context."
license: Complete terms in LICENSE.txt
---

## When to Use This Skill
To write internal communications, use this skill for:
- 3P updates (Progress, Plans, Problems)
- Company newsletters
- FAQ responses
- Status reports
- Leadership updates
- Project updates
- Incident reports

## How to Use This Skill

To write any internal communication:

1. **Identify the communication type** from the request
2. **Load the appropriate guideline file** from the `examples/` directory:
    - `examples/3p-updates.md` - For Progress/Plans/Problems team updates
    - `examples/company-newsletter.md` - For company-wide newsletters
    - `examples/faq-answers.md` - For answering frequently asked questions
    - `examples/general-comms.md` - For anything else that doesn't explicitly match one of the above
3. **Follow the specific instructions** in that file for formatting, tone, and content gathering

If the communication type doesn't match any existing guideline, ask for clarification or more context about the desired format.

## Keywords
3P updates, company newsletter, company comms, weekly update, faqs, common questions, updates, internal comms
