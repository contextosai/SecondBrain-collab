# `brain.code`

`brain.code` contains lightweight local code-analysis helpers used by the `sb code`
CLI and the agent code toolset. The package is deliberately dependency-free: it uses
Python's standard `ast` module for Python files and returns basic metadata for other
source-like file extensions.

## Public Surface

Import from the package facade when possible:

```python
from pathlib import Path

from brain.code import analyze_file, analyze_python_file, list_directory

result = analyze_file(Path("brain/code/analyzer.py"))
print(result.to_dict())
```

The main records exported by `brain.code` are:

- `AnalysisResult`
- `FunctionInfo`
- `ClassInfo`
- `ImportInfo`
- `AssignmentInfo`
- `SymbolInfo`

## Analyzer Output

For Python files, `analyze_file()` returns:

- File metadata: path, language, line count, module docstring.
- Imports: module, imported names, aliases, relative import level, source line.
- Top-level functions: name, qualified name, arguments, signature, return annotation,
  decorators, docstring, line range, async flag, and complexity.
- Classes: name, qualified name, bases, decorators, docstring, methods, nested classes,
  and line range.
- Assignments: top-level names, annotation when present, value kind, and constant flag.
- Symbols: a flat graph of classes, functions, methods, nested classes, and nested
  functions with parent and qualified-name metadata.
- Dependencies: top-level import roots, excluding relative imports.
- Metrics: counts for imports, assignments, functions, classes, methods, nested
  functions, public symbols, total symbols, max complexity, and average complexity.

Syntax errors are reported in `AnalysisResult.errors`; callers still receive a
structured result with file metadata.

For non-Python files, `analyze_file()` currently returns language and line-count
metadata only.

## CLI And Tooling

The CLI entrypoint is:

```bash
sb code analyze path/to/file.py --json
```

The agent toolset exposes the same analyzer through `analyze_code`, so changes to
`brain.code.analyzer` affect both the CLI and chat/tool runtime.

## Notes For Contributors

- Keep result keys backward-compatible; agent and CLI callers consume
  `AnalysisResult.to_dict()`.
- Prefer enriching structured fields over adding prose-only summaries.
- Keep analysis offline-safe and dependency-free unless there is a clear runtime
  reason to broaden the surface.
- Add focused tests in `tests/tools/test_tools_code.py` for analyzer behavior.
