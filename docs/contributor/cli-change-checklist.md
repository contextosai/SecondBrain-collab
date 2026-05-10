# CLI Change Checklist

Use this checklist whenever a change adds, removes, renames, or changes behavior
for an `sb` command, option, argument, help string, default, or output contract.

## Required Updates

- Update command help at the Typer command definition.
- Update user-facing docs that mention the command, flag, output, or workflow.
- Regenerate the committed UI schema:

```bash
sb ui-schema --write-default
```

- Run the schema drift check:

```bash
sb ui-schema --check
```

- Check command-runner impact for commands that should be available in the web
  UI or Mac shell. The command runner reads `/cli/schema`, which is backed by
  `brain/ui_schema/cli_schema.json`.
- Add or update tests near the behavior being changed. For schema-only drift,
  use:

```bash
pytest -q tests/infra/test_cli_schema_sync.py
```

## Recommended Validation

Run the narrow command help first:

```bash
sb <command> --help
```

Then run the relevant feature tests. Before a release or broad CLI change, run:

```bash
sb dev review
```

## Common Failure

If `sb ui-schema --check` fails, regenerate `brain/ui_schema/cli_schema.json`
with `sb ui-schema --write-default`, review the schema diff, and rerun the
affected UI or command-runner tests.
