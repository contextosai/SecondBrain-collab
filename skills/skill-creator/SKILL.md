---
name: skill-creator
description: >-
  Guides the user through creating a new SecondBrain skill folder with
  valid SKILL.md frontmatter, trigger phrases, structured instructions,
  and optional scripts/references/assets directories.
  Use when the user wants to create a new skill, build a skill,
  write a SKILL.md, or scaffold a skill pack.
version: "1.0.0"
triggers:
  - create a skill
  - new skill
  - build a skill
  - scaffold skill
  - write a SKILL.md
  - make a skill pack
negative_triggers:
  - delete skill
  - remove skill
  - uninstall skill
allowed_tools: []
required_tools: []
examples:
  - "Create a new skill folder, draft SKILL.md frontmatter, or scaffold a skill pack."
tests:
  - "sb skills validate --path skills --strict"
performance:
  notes: "Best for creating small, validated procedural skills with explicit triggers."
---

# Skill Creator

## Purpose

Help the user create a well-structured, validated SecondBrain skill from scratch.

## Instructions

1. **Ask for the skill's purpose**: What task or workflow should this skill guide?
2. **Determine trigger phrases**: When should this skill activate? Collect 3-5 natural-language phrases.
3. **Gather steps**: Walk through the workflow the skill encodes. Each step should be a concrete action.
4. **Identify negative triggers**: What requests should NOT activate this skill?
5. **Draft the SKILL.md**: Generate the file with proper YAML frontmatter and markdown body.
6. **Validate**: Run `sb skills validate --path <folder> --strict` and fix any issues.

## SKILL.md Template

```yaml
---
name: my-skill-name
description: >-
  One paragraph: WHAT this skill does and WHEN to use it.
  Use when the user asks to [specific trigger phrases].
version: "1.0.0"
triggers:
  - trigger phrase one
  - trigger phrase two
negative_triggers:
  - should not trigger phrase
allowed_tools: []
---
```

Then add markdown body with: Instructions, Examples, Troubleshooting.

## Folder Structure

```
my-skill-name/
  SKILL.md          (required)
  scripts/           (optional helper scripts)
  references/        (optional reference docs)
  assets/            (optional images, templates)
```

## Validation Checklist

- [ ] Folder name is kebab-case
- [ ] Folder name matches frontmatter `name`
- [ ] No README.md in the folder
- [ ] Description under 1024 characters
- [ ] No `<` or `>` in frontmatter values
- [ ] Name does not start with `claude` or `anthropic`
- [ ] Description contains trigger context (what + when)
- [ ] `sb skills validate --strict` passes

## Examples

**Good description:**
> Guides the user through writing database migration scripts. Use when the user wants to create a migration, add a DB table, or alter schema.

**Bad description:**
> A migration helper.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Validation error: folder-kebab-case | Folder uses underscores or caps | Rename to kebab-case |
| Validation error: name-matches-folder | Frontmatter name differs from folder | Make them identical |
| Validation error: no-angle-brackets | HTML tags in frontmatter | Remove `<` and `>` |
