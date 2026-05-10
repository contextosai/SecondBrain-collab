# PromptStore

Bundled prompt specs live in `brain/prompts/specs/`.

Defaults:
- `engine: minimal`
- YAML specs
- typed variables via Pydantic
- deterministic render hashes
- validation catches judge drift plus undeclared or unused template variables

Jinja2 is supported only as explicit opt-in for advanced prompts via `engine: jinja2`.
