"""AST-based code structure analysis."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SymbolInfo:
    name: str
    qualified_name: str
    kind: str
    lineno: int
    end_lineno: int | None
    parent: str | None = None
    signature: str | None = None
    decorators: list[str] = field(default_factory=list)
    docstring: str | None = None
    complexity: int | None = None


@dataclass
class FunctionInfo:
    name: str
    lineno: int
    end_lineno: int | None
    args: list[str]
    decorators: list[str]
    is_async: bool = False
    docstring: str | None = None
    complexity: int = 1  # McCabe-style basic count
    signature: str | None = None
    returns: str | None = None
    qualified_name: str | None = None
    parent: str | None = None


@dataclass
class ClassInfo:
    name: str
    lineno: int
    end_lineno: int | None
    bases: list[str]
    methods: list[FunctionInfo]
    decorators: list[str]
    docstring: str | None = None
    qualified_name: str | None = None
    parent: str | None = None
    nested_classes: list[ClassInfo] = field(default_factory=list)


@dataclass
class ImportInfo:
    module: str
    names: list[str]
    lineno: int
    is_from: bool = False
    aliases: dict[str, str] = field(default_factory=dict)
    level: int = 0


@dataclass
class AssignmentInfo:
    name: str
    lineno: int
    value_kind: str
    annotation: str | None = None
    is_constant: bool = False


@dataclass
class AnalysisResult:
    path: str
    language: str
    line_count: int
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    imports: list[ImportInfo] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    module_docstring: str | None = None
    assignments: list[AssignmentInfo] = field(default_factory=list)
    symbols: list[SymbolInfo] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    metrics: dict[str, int | float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        def function_dict(function: FunctionInfo) -> dict[str, Any]:
            return {
                "name": function.name,
                "qualified_name": function.qualified_name or function.name,
                "parent": function.parent,
                "lineno": function.lineno,
                "end_lineno": function.end_lineno,
                "args": function.args,
                "signature": function.signature,
                "returns": function.returns,
                "decorators": function.decorators,
                "is_async": function.is_async,
                "docstring": function.docstring,
                "complexity": function.complexity,
            }

        def class_dict(cls: ClassInfo) -> dict[str, Any]:
            return {
                "name": cls.name,
                "qualified_name": cls.qualified_name or cls.name,
                "parent": cls.parent,
                "lineno": cls.lineno,
                "end_lineno": cls.end_lineno,
                "bases": cls.bases,
                "methods": [function_dict(method) for method in cls.methods],
                "decorators": cls.decorators,
                "docstring": cls.docstring,
                "nested_classes": [class_dict(nested) for nested in cls.nested_classes],
            }

        return {
            "path": self.path,
            "language": self.language,
            "line_count": self.line_count,
            "module_docstring": self.module_docstring,
            "functions": [function_dict(function) for function in self.functions],
            "classes": [class_dict(cls) for cls in self.classes],
            "imports": [
                {
                    "module": imported.module,
                    "names": imported.names,
                    "lineno": imported.lineno,
                    "is_from": imported.is_from,
                    "aliases": imported.aliases,
                    "level": imported.level,
                }
                for imported in self.imports
            ],
            "assignments": [
                {
                    "name": assignment.name,
                    "lineno": assignment.lineno,
                    "value_kind": assignment.value_kind,
                    "annotation": assignment.annotation,
                    "is_constant": assignment.is_constant,
                }
                for assignment in self.assignments
            ],
            "symbols": [
                {
                    "name": symbol.name,
                    "qualified_name": symbol.qualified_name,
                    "kind": symbol.kind,
                    "lineno": symbol.lineno,
                    "end_lineno": symbol.end_lineno,
                    "parent": symbol.parent,
                    "signature": symbol.signature,
                    "decorators": symbol.decorators,
                    "docstring": symbol.docstring,
                    "complexity": symbol.complexity,
                }
                for symbol in self.symbols
            ],
            "dependencies": self.dependencies,
            "metrics": self.metrics,
            "errors": self.errors,
        }


class _ComplexityCounter(ast.NodeVisitor):
    """McCabe-like counter that does not charge nested definitions to parents."""

    def __init__(self, root: ast.AST) -> None:
        self.root = root
        self.count = 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node is self.root:
            self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        if node is self.root:
            self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if node is self.root:
            self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        self.count += 1
        self.generic_visit(node)

    def visit_Match(self, node: ast.Match) -> None:
        self.count += max(1, len(node.cases))
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.count += len(node.values) - 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.count += 1 + len(node.ifs)
        self.generic_visit(node)


def _count_complexity(node: ast.AST) -> int:
    """Count McCabe-like complexity for a function body."""
    counter = _ComplexityCounter(node)
    counter.visit(node)
    return counter.count


def _safe_unparse(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _get_decorator_names(decorators: list[ast.expr]) -> list[str]:
    names = []
    for d in decorators:
        if isinstance(d, ast.Name):
            names.append(d.id)
        elif isinstance(d, ast.Attribute):
            names.append(ast.unparse(d))
        elif isinstance(d, ast.Call):
            if isinstance(d.func, ast.Name):
                names.append(d.func.id)
            elif isinstance(d.func, ast.Attribute):
                names.append(ast.unparse(d.func))
            else:
                rendered = _safe_unparse(d.func)
                if rendered:
                    names.append(rendered)
        else:
            rendered = _safe_unparse(d)
            if rendered:
                names.append(rendered)
    return names


def _argument_names(arguments: ast.arguments) -> list[str]:
    names = [arg.arg for arg in [*arguments.posonlyargs, *arguments.args]]
    if arguments.vararg:
        names.append(f"*{arguments.vararg.arg}")
    names.extend(arg.arg for arg in arguments.kwonlyargs)
    if arguments.kwarg:
        names.append(f"**{arguments.kwarg.arg}")
    return names


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    rendered = _safe_unparse(node.args)
    return f"({rendered})" if rendered is not None else None


def _qualified_name(name: str, parent: str | None) -> str:
    return f"{parent}.{name}" if parent else name


def _extract_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef, *, parent: str | None = None
) -> FunctionInfo:
    args = _argument_names(node.args)
    docstring = ast.get_docstring(node)
    qualified_name = _qualified_name(node.name, parent)
    return FunctionInfo(
        name=node.name,
        lineno=node.lineno,
        end_lineno=getattr(node, "end_lineno", None),
        args=args,
        decorators=_get_decorator_names(node.decorator_list),
        is_async=isinstance(node, ast.AsyncFunctionDef),
        docstring=docstring,
        complexity=_count_complexity(node),
        signature=_function_signature(node),
        returns=_safe_unparse(node.returns),
        qualified_name=qualified_name,
        parent=parent,
    )


def _extract_class(node: ast.ClassDef, *, parent: str | None = None) -> ClassInfo:
    qualified_name = _qualified_name(node.name, parent)
    methods = []
    nested_classes = []
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.append(_extract_function(item, parent=qualified_name))
        elif isinstance(item, ast.ClassDef):
            nested_classes.append(_extract_class(item, parent=qualified_name))
    bases = [_safe_unparse(base) or "..." for base in node.bases]
    return ClassInfo(
        name=node.name,
        lineno=node.lineno,
        end_lineno=getattr(node, "end_lineno", None),
        bases=bases,
        methods=methods,
        decorators=_get_decorator_names(node.decorator_list),
        docstring=ast.get_docstring(node),
        qualified_name=qualified_name,
        parent=parent,
        nested_classes=nested_classes,
    )


def _symbol_from_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    parent: str | None,
    in_class: bool,
) -> SymbolInfo:
    if in_class:
        kind = "async_method" if isinstance(node, ast.AsyncFunctionDef) else "method"
    elif parent:
        kind = (
            "async_nested_function" if isinstance(node, ast.AsyncFunctionDef) else "nested_function"
        )
    else:
        kind = "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function"
    return SymbolInfo(
        name=node.name,
        qualified_name=_qualified_name(node.name, parent),
        kind=kind,
        lineno=node.lineno,
        end_lineno=getattr(node, "end_lineno", None),
        parent=parent,
        signature=_function_signature(node),
        decorators=_get_decorator_names(node.decorator_list),
        docstring=ast.get_docstring(node),
        complexity=_count_complexity(node),
    )


def _symbol_from_class(node: ast.ClassDef, *, parent: str | None) -> SymbolInfo:
    return SymbolInfo(
        name=node.name,
        qualified_name=_qualified_name(node.name, parent),
        kind="class",
        lineno=node.lineno,
        end_lineno=getattr(node, "end_lineno", None),
        parent=parent,
        decorators=_get_decorator_names(node.decorator_list),
        docstring=ast.get_docstring(node),
    )


def _collect_symbols(
    body: list[ast.stmt], *, parent: str | None, in_class: bool
) -> list[SymbolInfo]:
    symbols: list[SymbolInfo] = []
    for node in body:
        if isinstance(node, ast.ClassDef):
            class_symbol = _symbol_from_class(node, parent=parent)
            symbols.append(class_symbol)
            symbols.extend(
                _collect_symbols(
                    node.body,
                    parent=class_symbol.qualified_name,
                    in_class=True,
                )
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function_symbol = _symbol_from_function(node, parent=parent, in_class=in_class)
            symbols.append(function_symbol)
            symbols.extend(
                _collect_symbols(
                    node.body,
                    parent=function_symbol.qualified_name,
                    in_class=False,
                )
            )
    return symbols


def _value_kind(value: ast.AST | None) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, ast.Constant):
        return type(value.value).__name__.lower()
    if isinstance(value, ast.Call):
        return "call"
    if isinstance(value, ast.Dict):
        return "dict"
    if isinstance(value, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(value, (ast.Set, ast.SetComp)):
        return "set"
    if isinstance(value, (ast.Tuple, ast.GeneratorExp)):
        return "tuple"
    if isinstance(value, ast.Lambda):
        return "lambda"
    return value.__class__.__name__.lower()


def _assignment_targets(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for element in target.elts:
            names.extend(_assignment_targets(element))
        return names
    return []


def _extract_assignment(node: ast.Assign | ast.AnnAssign | ast.AugAssign) -> list[AssignmentInfo]:
    if isinstance(node, ast.Assign):
        targets: list[str] = []
        for target in node.targets:
            targets.extend(_assignment_targets(target))
        annotation = None
        value = node.value
    elif isinstance(node, ast.AnnAssign):
        targets = _assignment_targets(node.target)
        annotation = _safe_unparse(node.annotation)
        value = node.value
    else:
        targets = _assignment_targets(node.target)
        annotation = None
        value = node.value
    return [
        AssignmentInfo(
            name=name,
            lineno=node.lineno,
            value_kind=_value_kind(value),
            annotation=annotation,
            is_constant=name.isupper(),
        )
        for name in targets
    ]


def _extract_import(node: ast.Import | ast.ImportFrom) -> list[ImportInfo]:
    if isinstance(node, ast.Import):
        imports: list[ImportInfo] = []
        for alias in node.names:
            aliases = {alias.name: alias.asname} if alias.asname else {}
            imports.append(
                ImportInfo(
                    module=alias.name,
                    names=[alias.asname or alias.name],
                    lineno=node.lineno,
                    aliases=aliases,
                )
            )
        return imports

    module = node.module or ""
    aliases = {alias.name: alias.asname for alias in node.names if alias.asname}
    return [
        ImportInfo(
            module=module,
            names=[alias.name for alias in node.names],
            lineno=node.lineno,
            is_from=True,
            aliases=aliases,
            level=node.level,
        )
    ]


def _dependency_roots(imports: list[ImportInfo]) -> list[str]:
    roots: set[str] = set()
    for imported in imports:
        if imported.is_from and imported.level:
            continue
        root = imported.module.split(".", 1)[0]
        if root:
            roots.add(root)
    return sorted(roots)


def _build_metrics(result: AnalysisResult) -> dict[str, int | float]:
    function_symbols = [
        symbol
        for symbol in result.symbols
        if symbol.kind
        in {
            "function",
            "async_function",
            "method",
            "async_method",
            "nested_function",
            "async_nested_function",
        }
    ]
    class_symbols = [symbol for symbol in result.symbols if symbol.kind == "class"]
    complexities = [symbol.complexity or 1 for symbol in function_symbols]
    public_symbols = [symbol for symbol in result.symbols if not symbol.name.startswith("_")]
    return {
        "imports": len(result.imports),
        "assignments": len(result.assignments),
        "functions": sum(
            symbol.kind in {"function", "async_function"} for symbol in function_symbols
        ),
        "classes": len(class_symbols),
        "methods": sum(symbol.kind in {"method", "async_method"} for symbol in function_symbols),
        "nested_functions": sum(
            symbol.kind in {"nested_function", "async_nested_function"}
            for symbol in function_symbols
        ),
        "public_symbols": len(public_symbols),
        "total_symbols": len(result.symbols),
        "max_complexity": max(complexities, default=0),
        "avg_complexity": round(sum(complexities) / len(complexities), 2) if complexities else 0,
    }


def analyze_python_file(path: Path) -> AnalysisResult:
    """Analyze a Python file and return structural information."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    result = AnalysisResult(
        path=str(path),
        language="python",
        line_count=len(lines),
    )

    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        result.errors.append(f"SyntaxError: {exc}")
        return result

    result.module_docstring = ast.get_docstring(tree)

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            result.imports.extend(_extract_import(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            result.functions.append(_extract_function(node))
        elif isinstance(node, ast.ClassDef):
            result.classes.append(_extract_class(node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            result.assignments.extend(_extract_assignment(node))

    result.symbols = _collect_symbols(tree.body, parent=None, in_class=False)
    result.dependencies = _dependency_roots(result.imports)
    result.metrics = _build_metrics(result)

    return result


def analyze_file(path: Path) -> AnalysisResult:
    """Analyze a file, dispatching to language-specific analyzers."""
    suffix = path.suffix.lower()
    if suffix == ".py":
        return analyze_python_file(path)

    # For non-Python files, return basic info
    try:
        content = path.read_text(encoding="utf-8")
        line_count = len(content.splitlines())
    except Exception:
        line_count = 0

    lang_map = {
        ".js": "javascript",
        ".ts": "typescript",
        ".jsx": "javascript",
        ".tsx": "typescript",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".rb": "ruby",
        ".sh": "shell",
    }
    language = lang_map.get(suffix, suffix.lstrip(".") or "unknown")
    return AnalysisResult(path=str(path), language=language, line_count=line_count)


def list_directory(path: Path, glob_pattern: str | None = None) -> list[dict[str, Any]]:
    """List files and directories at a path with optional glob filtering."""
    if not path.exists():
        return []
    if not path.is_dir():
        stat = path.stat()
        return [{"name": path.name, "type": "file", "size": stat.st_size}]

    entries: list[dict[str, Any]] = []
    if glob_pattern:
        items = sorted(path.glob(glob_pattern))
    else:
        items = sorted(path.iterdir())

    for item in items:
        entry: dict[str, Any] = {"name": item.name}
        if item.is_dir():
            entry["type"] = "directory"
        else:
            entry["type"] = "file"
            try:
                entry["size"] = item.stat().st_size
            except OSError:
                entry["size"] = 0
        entries.append(entry)
    return entries
