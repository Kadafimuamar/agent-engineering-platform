"""Opt-in, conservative repository relationships. No repository code is executed."""

from __future__ import annotations

import ast
import heapq
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import posixpath
import re
import sys
from types import MappingProxyType
from urllib.parse import unquote, urlsplit

from aep.python_definitions import Definition, decode_source, digest, issue_identifiers, source_lines


PRODUCER = f"python-relationships/4;syntax=3.12;parser={sys.version_info[:3]}"
KINDS = ("CONTAINS", "IMPORTS", "REFERENCES", "TEST_HINT", "DOCUMENT_HINT")
LIMITS = {"maxSeeds": 64, "maxHops": 3, "maxNodes": 256, "maxEdges": 2048,
          "maxResults": 100, "maxUnitBytes": 262144, "maxTotalBytes": 1048576,
          "maxTokens": 16384}


def safe_path(value: str, *, root: bool = False) -> str:
    if root and value == ".":
        return value
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value or
            value.startswith("/") or any(p in {"", ".", ".."} for p in value.split("/")) or
            any(ord(c) < 32 for c in value)):
        raise ValueError("unsafe repository relationship path")
    return value


@dataclass(frozen=True)
class RelationshipBuildConfig:
    source_roots: tuple[str, ...] = (".", "src")
    max_document_bytes: int = 1048576
    max_file_edges: int = 10000
    max_snapshot_edges: int = 250000
    max_diagnostics: int = 100
    max_candidates: int = 100

    def __post_init__(self):
        if (not isinstance(self.source_roots, tuple) or not self.source_roots or
                len(self.source_roots) > 16 or len(set(self.source_roots)) != len(self.source_roots)):
            raise ValueError("invalid relationship source roots")
        for root in self.source_roots:
            safe_path(root, root=True)
        for name, ceiling in (("max_document_bytes", 1048576), ("max_file_edges", 10000),
                              ("max_snapshot_edges", 250000), ("max_diagnostics", 100),
                              ("max_candidates", 100)):
            if type(getattr(self, name)) is not int or not 1 <= getattr(self, name) <= ceiling:
                raise ValueError("invalid relationship build bound: " + name)


@dataclass(frozen=True)
class Seed:
    mode: str
    value: str
    path: str | None = None

    def __post_init__(self):
        if self.mode not in {"PATH", "ID", "NAME", "QUALIFIED_NAME"}:
            raise ValueError("invalid relationship seed mode")
        if not isinstance(self.value, str) or not 1 <= len(self.value) <= 512:
            raise ValueError("invalid relationship seed value")
        if self.mode == "PATH":
            safe_path(self.value)
        if self.path is not None:
            safe_path(self.path)


@dataclass(frozen=True)
class RelationshipQuery:
    repository_revision: str
    snapshot_version: str
    config: Mapping
    seeds: tuple[Seed, ...]
    identifier_truncation: bool = False

    def __post_init__(self):
        config = validate_config(self.config)
        if (not self.repository_revision or not self.snapshot_version or
                not isinstance(self.seeds, tuple) or
                len(self.seeds) > config["maxSeeds"] or any(not isinstance(s, Seed) for s in self.seeds)):
            raise ValueError("invalid relationship query binding/seeds")
        # Immutable JSON-like configuration; never retain the caller's mutable lists.
        object.__setattr__(self, "config", MappingProxyType({
            k: tuple(MappingProxyType(dict(s)) for s in v) if k == "seeds" else
            tuple(v) if isinstance(v, (list, tuple)) else v for k, v in config.items()}))


def validate_config(config: Mapping) -> dict:
    required = {"version", "sourceRoots", "edgeKinds", "direction", "seedMode", "fallback", *LIMITS}
    if (not isinstance(config, Mapping) or not required <= config.keys() or
            set(config) - required - {"seeds"} or config["version"] != "1"):
        raise ValueError("invalid relationshipRetrieval fields/version")
    value = dict(config)
    for field, ceiling in LIMITS.items():
        if type(value[field]) is not int or not (0 if field == "maxHops" else 1) <= value[field] <= ceiling:
            raise ValueError("invalid relationship bound: " + field)
    if not isinstance(value["sourceRoots"], (list, tuple)):
        raise ValueError("invalid relationship source roots")
    RelationshipBuildConfig(tuple(value["sourceRoots"]))
    kinds = value["edgeKinds"]
    if (not isinstance(kinds, (list, tuple)) or not kinds or len(set(kinds)) != len(kinds) or
            any(k not in KINDS for k in kinds)):
        raise ValueError("invalid relationship edge kinds")
    if value["direction"] not in {"OUTGOING", "INCOMING", "BOTH"} or value["fallback"] not in {"NONE", "EXACT_LEXICAL"}:
        raise ValueError("invalid relationship direction/fallback")
    if value["seedMode"] == "ISSUE":
        if "seeds" in value:
            raise ValueError("ISSUE relationship seeds are derived")
    elif value["seedMode"] == "EXPLICIT":
        seeds = value.get("seeds")
        if not isinstance(seeds, (list, tuple)) or not 1 <= len(seeds) <= value["maxSeeds"]:
            raise ValueError("invalid explicit relationship seeds")
        for seed in seeds:
            if not isinstance(seed, Mapping) or not {"mode", "value"} <= seed.keys() or set(seed) - {"mode", "value", "path"}:
                raise ValueError("invalid relationship seed fields")
            Seed(**seed)
    else:
        raise ValueError("invalid relationship seedMode")
    return value


def make_query(config, event, revision, snapshot):
    config = validate_config(config)
    truncated = False
    if config["seedMode"] == "ISSUE":
        issue = (event or {}).get("issue", {})
        identifiers, truncated = issue_identifiers("\n".join(str(issue.get(k) or "") for k in ("title", "body")), config["maxSeeds"])
        seeds = tuple(Seed("QUALIFIED_NAME" if "." in name else "NAME", name) for name in identifiers)
    else:
        seeds = tuple(Seed(**s) for s in config["seeds"])
    return RelationshipQuery(revision, snapshot, config, seeds, truncated)


@dataclass(frozen=True)
class RelationshipNode:
    key: str
    path: str
    kind: str
    name: str = ""
    qualified_name: str = ""
    line: int = 1
    column: int = 0
    start_line: int = 1
    end_line: int | None = None
    blob_digest: str | None = None
    source_digest: str | None = None
    byte_count: int | None = None
    analysis: str = "UNSUPPORTED"

    def identity(self, snapshot):
        if self.kind == "DEFINITION":
            # Definition key is replaced by its published AEP-063 ID at binding.
            return digest([snapshot, self.key])
        return digest([snapshot, "file", self.path])


@dataclass(frozen=True)
class RelationshipEdge:
    source: str
    kind: str
    occurrence_path: str
    line: int
    column: int
    end_line: int
    end_column: int
    locator: str
    target: str | None
    status: str
    reason: str
    confidence: str = "DETERMINISTIC"
    candidates: tuple[str, ...] = ()
    candidate_overflow: bool = False

    @property
    def key(self):
        return digest(asdict(self))


@dataclass(frozen=True)
class RelationshipGraph:
    config: RelationshipBuildConfig
    nodes: tuple[RelationshipNode, ...]
    edges: tuple[RelationshipEdge, ...]
    diagnostics: tuple[tuple[str, str], ...]
    incomplete_paths: tuple[str, ...]
    producer: str = PRODUCER

    def canonical(self):
        return asdict(self)


@dataclass(frozen=True)
class BoundNode:
    id: str
    node: RelationshipNode
    repository_revision: str
    snapshot_version: str
    depth: int
    edge_path: tuple[str, ...]


@dataclass(frozen=True)
class BoundEdge:
    id: str
    edge: RelationshipEdge
    repository_revision: str
    snapshot_version: str
    producer: str
    configuration_digest: str
    target_node: RelationshipNode | None = None


@dataclass(frozen=True)
class RelationshipResult:
    repository_revision: str
    snapshot_version: str
    capability: str
    producer: str
    configuration_digest: str
    nodes: tuple[BoundNode, ...] = ()
    edges: tuple[BoundEdge, ...] = ()
    outcomes: tuple[tuple[str, str], ...] = ()
    diagnostics: tuple[tuple[str, str], ...] = ()
    incomplete: bool = False
    report_overflow: bool = False
    examined_edges: int = 0
    build_config: RelationshipBuildConfig | None = None
    incomplete_paths: tuple[str, ...] = ()


def file_key(path):
    return "file:" + path


def expression_locator(expression):
    parts = []
    while isinstance(expression, ast.Attribute):
        parts.append(expression.attr)
        expression = expression.value
    if isinstance(expression, ast.Name):
        return ".".join([expression.id, *reversed(parts)])[:512]
    return "<unsupported-expression>"


def module_names(path, roots):
    names = set()
    for root in roots:
        prefix = "" if root == "." else root + "/"
        if path.startswith(prefix) and path.endswith((".py", ".pyi")):
            name = path[len(prefix):].rsplit(".", 1)[0].replace("/", ".")
            name = name.removesuffix(".__init__")
            if all(p.isidentifier() for p in name.split(".")):
                names.add(name)
    return tuple(sorted(names))


def _edge_order(edge):
    return edge.line, edge.column, edge.kind, edge.locator, edge.key


class _LookupResolution(tuple):
    """Provisional binding plus a request to resolve after all module facts exist."""

    def __new__(cls, values, locator, relative, attributes, module_import):
        value = super().__new__(cls, values)
        value.lookup = (locator, relative, attributes, module_import)
        return value


class _EdgeBuffer:
    """Retain only the first canonical occurrences, even in a dense source file."""

    def __init__(self, limit, path, incomplete):
        self.limit, self.path, self.incomplete = limit, path, incomplete
        self.heap, self.keys = [], set()
        self.lookups = {}

    def append(self, edge, lookup=None):
        key = _edge_order(edge)
        if key in self.keys:
            return
        item = _ReverseEdge(key, edge)
        if len(self.heap) < self.limit:
            heapq.heappush(self.heap, item)
            self.keys.add(key)
        else:
            self.incomplete.add(self.path)
            if key < self.heap[0].key:
                removed = heapq.heapreplace(self.heap, item)
                self.keys.remove(removed.key)
                self.lookups.pop(removed.edge.key, None)
                self.keys.add(key)
        if key in self.keys and lookup is not None:
            self.lookups[edge.key] = lookup

    def __iter__(self):
        return iter(item.edge for item in self.heap)


@dataclass
class _ReverseEdge:
    key: tuple
    edge: RelationshipEdge

    def __lt__(self, other):
        return self.key > other.key


def build_relationships(paths: tuple[str, ...], definitions: tuple[Definition, ...],
                        blobs: Iterable[tuple[str, bytes | None]], config: RelationshipBuildConfig, *,
                        excluded_paths: tuple[str, ...] = ()):
    """Two-pass resolver: all module/definition locators precede source analysis."""
    nodes = {file_key(p): RelationshipNode(file_key(p), p, "FILE") for p in sorted(paths)}
    by_position = {(d.path, d.line, d.column): d for d in definitions}
    modules = defaultdict(list)
    top = defaultdict(list)
    excluded_modules = {name for path in excluded_paths for name in module_names(path, config.source_roots)}
    for path in sorted(paths):
        for name in module_names(path, config.source_roots):
            modules[name].append(file_key(path))
    for d in definitions:
        nodes[d.key] = RelationshipNode(d.key, d.path, "DEFINITION", d.name, d.qualified_name,
            d.line, d.column, d.start_line, d.end_line, d.blob_digest, d.source_digest, d.byte_count, "ANALYZED")
        if d.parent_key is None:
            top[(d.path, d.name)].append(d.key)
    edges, diagnostics, incomplete = [], [], set()
    export_keys = set()
    module_bindings_by_path, lookup_requests = {}, {}
    namespace_prefixes = {".".join(parts[:i]) for module in modules
                          for parts in [module.split(".")] for i in range(1, len(parts))}
    path_counts = defaultdict(int)
    diagnostic_counts = defaultdict(int)

    def diagnostic(path, reason):
        if diagnostic_counts[path] < config.max_diagnostics:
            diagnostics.append((path, reason))
            diagnostic_counts[path] += 1
        else:
            incomplete.add(path)

    def add(edge):
        if path_counts[edge.occurrence_path] >= config.max_file_edges or len(edges) >= config.max_snapshot_edges:
            incomplete.add(edge.occurrence_path)
            return False
        edges.append(edge)
        path_counts[edge.occurrence_path] += 1
        return True

    def resolve_target(locator, relative=False, *, check_bindings=False, module_only=False, attribute_only=False):
        if len(locator) > 512:
            return None, "UNRESOLVED", "IDENTIFIER_LIMIT", (), False
        parts = locator.split(".")
        prefixes = [".".join(parts[:i]) for i in range(1, len(parts) + 1)]
        if any(prefix in excluded_modules for prefix in prefixes):
            return None, "UNRESOLVED", "EXCLUDED_TARGET", (), False
        # The immediate parent may supply a definition rather than a submodule;
        # every earlier concrete ancestor must uniquely identify a package.
        for ancestor in prefixes[:-2]:
            entries = modules.get(ancestor, ())
            if len(entries) > 1:
                ordered = sorted(entries)
                return None, "AMBIGUOUS", "DUPLICATE_PARENT_MODULE", tuple(ordered[:config.max_candidates]), len(ordered) > config.max_candidates
            if entries and nodes[entries[0]].path.rsplit("/", 1)[-1] not in {"__init__.py", "__init__.pyi"}:
                return None, "UNRESOLVED", "NON_PACKAGE_PARENT", (), False
        candidates = set() if attribute_only else set(modules.get(locator, ()))
        module, _, name = locator.rpartition(".")
        parents = modules.get(module, ())
        if (check_bindings or module_only) and parents:
            if len(parents) > 1:
                ordered = sorted(parents)
                return None, "AMBIGUOUS", "DUPLICATE_PARENT_MODULE", tuple(ordered[:config.max_candidates]), len(ordered) > config.max_candidates
            if module_only:
                if nodes[parents[0]].path.rsplit("/", 1)[-1] not in {"__init__.py", "__init__.pyi"}:
                    return None, "UNRESOLVED", "NON_PACKAGE_PARENT", (), False
            else:
                bindings = module_bindings_by_path.get(nodes[parents[0]].path)
                if bindings is None:
                    return None, "UNRESOLVED", "MODULE_ANALYSIS_UNAVAILABLE", (), False
                entries = bindings.get(name)
                if entries is not None:
                    if len(entries) == 1 and entries[0] is not None and entries[0][0] == "definition" and entries[0][1] in export_keys:
                        # An explicit package attribute precedes a same-named submodule.
                        candidates = {entries[0][1]}
                    else:
                        reason = "UNSUPPORTED_REEXPORT" if len(entries) == 1 and entries[0] is not None and entries[0][0] == "import" else "SHADOWED_PACKAGE_BINDING"
                        return None, "UNRESOLVED", reason, (), False
                elif candidates and nodes[parents[0]].path.rsplit("/", 1)[-1] not in {"__init__.py", "__init__.pyi"}:
                    return None, "UNRESOLVED", "NON_PACKAGE_PARENT", (), False
        elif not check_bindings and not module_only:
            for key in parents:
                candidates.update(top.get((nodes[key].path, name), ()))
        ordered = sorted(candidates)
        if len(ordered) == 1:
            return ordered[0], "RESOLVED", "STATIC_BINDING", (), False
        if ordered:
            return None, "AMBIGUOUS", "DUPLICATE_TARGET", tuple(ordered[:config.max_candidates]), len(ordered) > config.max_candidates
        if attribute_only:
            return None, "UNRESOLVED", "UNBOUND_MODULE_ATTRIBUTE", (), False
        local_parent = any(prefix in modules for prefix in prefixes)
        return None, "UNRESOLVED" if relative or local_parent else "EXTERNAL", "MISSING_LOCAL_TARGET" if relative or local_parent else "OUTSIDE_MODULE_MAP", (), False

    def resolve(locator, relative=False, attributes=(), *, module_import=False):
        target = locator + ("." + ".".join(attributes) if attributes else "")
        return _LookupResolution(resolve_target(target, relative, module_only=module_import),
                                 locator, relative, tuple(attributes), module_import)

    def resolve_lookup(locator, relative, attributes, module_import):
        resolved = resolve_target(locator, relative, check_bindings=not module_import, module_only=module_import)
        for attribute in attributes:
            if resolved[1] == "RESOLVED":
                if nodes[resolved[0]].kind != "FILE":
                    return None, "UNRESOLVED", "UNSUPPORTED_ATTRIBUTE", (), False
            else:
                if resolved[2] in {"OUTSIDE_MODULE_MAP", "MISSING_LOCAL_TARGET"} and locator in namespace_prefixes and locator not in modules:
                    return None, "UNRESOLVED", "UNBOUND_MODULE_ATTRIBUTE", (), False
                return resolved
            locator += "." + attribute
            resolved = resolve_target(locator, relative, check_bindings=True, attribute_only=True)
        return resolved

    for path, raw in blobs:
        node = nodes[file_key(path)]
        if not path.endswith((".py", ".pyi", ".md")):
            continue
        if raw is None:
            reason = "DOCUMENT_SIZE_LIMIT" if path.endswith(".md") else "SOURCE_SIZE_LIMIT"
            diagnostic(path, reason)
            incomplete.add(path)
            nodes[node.key] = replace(node, analysis=reason)
            continue
        if path.endswith(".md") and len(raw) > config.max_document_bytes:
            diagnostic(path, "DOCUMENT_SIZE_LIMIT")
            incomplete.add(path)
            nodes[node.key] = replace(node, analysis="DOCUMENT_SIZE_LIMIT")
            continue
        try:
            source = decode_source(raw) if path.endswith((".py", ".pyi")) else raw.decode("utf-8")
            if "\0" in source:
                raise ValueError("binary source")
        except (UnicodeError, LookupError, SyntaxError, ValueError):
            diagnostic(path, "DECODE_FAILURE")
            incomplete.add(path)
            nodes[node.key] = replace(node, analysis="DECODE_FAILURE")
            continue
        node = replace(node, end_line=max(1, len(source_lines(source))),
            blob_digest="sha256:" + sha256(raw).hexdigest(), source_digest="sha256:" + sha256(source.encode()).hexdigest(),
            byte_count=len(source.encode()), analysis="ANALYZED")
        nodes[node.key] = node
        pending_edges = _EdgeBuffer(config.max_file_edges, path, incomplete)

        def emit(owner, kind, occurrence, locator, resolution, confidence="DETERMINISTIC"):
            target, status, reason, candidates, overflow = resolution
            pending_edges.append(RelationshipEdge(owner, kind, path, occurrence.lineno,
                occurrence.col_offset, occurrence.end_lineno or occurrence.lineno,
                occurrence.end_col_offset or occurrence.col_offset, locator[:512], target, status,
                reason, confidence, candidates, overflow),
                resolution.lookup if isinstance(resolution, _LookupResolution) else None)

        if path.endswith(".md"):
            fence = None
            for number, line in enumerate(source_lines(source), 1):
                marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
                if marker:
                    token = marker[1]
                    if fence is None:
                        fence = token
                    elif token[0] == fence[0] and len(token) >= len(fence) and not line[marker.end():].strip():
                        fence = None
                    continue
                if fence:
                    continue
                for match in re.finditer(r"(?<!!)\[[^\[\]\n]+\]\(([^\s()]+)\)", line):
                    try:
                        link = urlsplit(match[1])
                    except ValueError:
                        diagnostic(path, "INVALID_DOCUMENT_LINK")
                        continue
                    target = unquote(link.path)
                    if link.scheme or link.netloc or not target or target.startswith(("/", "\\")) or "\\" in target:
                        continue
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                    try:
                        safe_path(target)
                    except ValueError:
                        continue
                    if file_key(target) in nodes:
                        pending_edges.append(RelationshipEdge(file_key(target), "DOCUMENT_HINT", path,
                            number, match.start(), number, match.end(), path, file_key(path),
                            "RESOLVED", "LOCAL_MARKDOWN_LINK", "INFERRED"))
        else:
            try:
                tree = ast.parse(source, filename=path, feature_version=(3, 12))
            except (SyntaxError, ValueError, RecursionError):
                diagnostic(path, "PARSE_FAILURE")
                incomplete.add(path)
                nodes[node.key] = replace(node, analysis="PARSE_FAILURE")
                continue
            # Prefer the longest matching source root to derive relative packages.
            root = next((r for r in sorted(config.source_roots, key=len, reverse=True)
                         if r == "." or path.startswith(r + "/")), ".")
            relative_name = module_names(path, (root,))
            module_name = relative_name[0] if relative_name else ""
            package = module_name if path.rsplit("/", 1)[-1] in {"__init__.py", "__init__.pyi"} else module_name.rpartition(".")[0]

            def import_locators(statement):
                for alias in statement.names:
                    if isinstance(statement, ast.Import):
                        yield alias.asname or alias.name.split(".")[0], alias.name, False, alias.asname is None
                    else:
                        base = statement.module or ""
                        if statement.level:
                            parts = package.split(".") if package else []
                            if statement.level > len(parts):
                                base = "<invalid-relative>." + base
                            else:
                                base = ".".join(parts[:len(parts) - statement.level + 1] + ([base] if base else []))
                        locator = base + "." + alias.name if base else alias.name
                        yield alias.asname or alias.name, locator, bool(statement.level), False

            def scope_bindings(scope):
                bindings = defaultdict(list)
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    args = scope.args
                    for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                        if arg is not None:
                            bindings[arg.arg].append(None)
                pending = [(child, True) for child in getattr(scope, "body", ())] if not isinstance(scope, ast.Lambda) else [(scope.body, False)]
                while pending:
                    child, direct = pending.pop()
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        d = by_position.get((path, child.lineno, child.col_offset))
                        bindings[child.name].append(("definition", d.key) if direct and scope is tree and d else None)
                        body_nodes = set(child.body)
                        pending.extend((c, False) for c in ast.iter_child_nodes(child)
                                       if c not in body_nodes and c not in getattr(child, "type_params", ()))
                        continue
                    if isinstance(child, ast.Lambda):
                        pending.extend((c, False) for c in [*child.args.defaults, *child.args.kw_defaults] if c is not None)
                        continue
                    if isinstance(child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                        # Walrus targets escape all enclosing comprehensions into
                        # this scope; iteration variables and lambda locals do not.
                        expressions = [child]
                        while expressions:
                            expression = expressions.pop()
                            if isinstance(expression, ast.Lambda):
                                expressions.extend(c for c in [*expression.args.defaults, *expression.args.kw_defaults] if c is not None)
                                continue
                            if isinstance(expression, ast.NamedExpr):
                                bindings[expression.target.id].append(None)
                            expressions.extend(ast.iter_child_nodes(expression))
                        continue
                    if isinstance(child, (ast.Import, ast.ImportFrom)):
                        for name, locator, rel, plain in import_locators(child):
                            bindings[name].append(("import", locator, rel, plain, isinstance(child, ast.Import)) if direct and name != "*" else None)
                        continue
                    if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                        bindings[child.id].append(None)
                    if isinstance(child, (ast.Global, ast.Nonlocal)):
                        for name in child.names:
                            bindings[name].append(None)
                    if isinstance(child, ast.ExceptHandler) and child.name:
                        bindings[child.name].append(None)
                    if isinstance(child, (ast.MatchAs, ast.MatchStar)) and child.name:
                        bindings[child.name].append(None)
                    if isinstance(child, ast.MatchMapping) and child.rest:
                        bindings[child.rest].append(None)
                    pending.extend((c, False) for c in ast.iter_child_nodes(child))
                return bindings

            module_bindings = scope_bindings(tree)
            module_bindings_by_path[path] = module_bindings
            wildcard = any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
                           for n in ast.walk(tree))
            for entries in module_bindings.values():
                if len(entries) == 1 and entries[0] is not None and entries[0][0] == "definition" and not wildcard:
                    export_keys.add(entries[0][1])

            def reference(expr, scopes):
                if wildcard:
                    return None, "UNRESOLVED", "WILDCARD_IMPORT", (), False
                parts = []
                while isinstance(expr, ast.Attribute):
                    parts.insert(0, expr.attr)
                    expr = expr.value
                if not isinstance(expr, ast.Name):
                    return None, "UNRESOLVED", "UNSUPPORTED_EXPRESSION", (), False
                name = expr.id
                binding = None
                for scope, bindings in reversed(scopes):
                    if name in bindings:
                        if len(bindings[name]) != 1 or bindings[name][0] is None:
                            return None, "UNRESOLVED", "SHADOWED_OR_CONDITIONAL_BINDING", (), False
                        binding = bindings[name][0]
                        # Closures and class-scope lookup are deliberately unsupported.
                        if scope is not tree and scope is not scopes[-1][0]:
                            return None, "UNRESOLVED", "UNSUPPORTED_CLOSURE", (), False
                        break
                if binding is None:
                    return None, "UNRESOLVED", "UNKNOWN_BINDING", (), False
                if binding[0] == "definition":
                    if parts:
                        return None, "UNRESOLVED", "UNSUPPORTED_ATTRIBUTE", (), False
                    return binding[1], "RESOLVED", "STATIC_BINDING", (), False
                _, locator, rel, plain, module_import = binding
                # `import pkg.mod` binds `pkg`; `import pkg.mod as m` binds `m`.
                base = locator.split(".")[0] if plain else locator
                prefix = locator.split(".")[1:] if plain else []
                if prefix and parts[:len(prefix)] == prefix:
                    base, parts = locator, parts[len(prefix):]
                return resolve(base, rel, tuple(parts), module_import=module_import)

            # Iterative walk preserves nesting without depending on AST recursion depth.
            pending = [(tree, file_key(path), [(tree, module_bindings)], None)]
            while pending:
                child, owner, scopes, parent = pending.pop()
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    d = by_position.get((path, child.lineno, child.col_offset))
                    if d:
                        emit(owner, "CONTAINS", child, d.qualified_name, (d.key, "RESOLVED", "LEXICAL_CONTAINMENT", (), False))
                        owner = d.key
                    body_scopes = [*scopes, (child, scope_bindings(child))]
                    body_nodes = set(child.body)
                    # Defaults, decorators, annotations and class bases are evaluated
                    # outside the body-local scope. Keep lexical edge ownership on
                    # the definition while resolving those expressions in its parent.
                    pending.extend((c, owner, body_scopes if c in body_nodes else scopes, child)
                                   for c in reversed(list(ast.iter_child_nodes(child))))
                    continue
                elif isinstance(child, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    # Avoid false module resolutions across comprehension/lambda scopes.
                    diagnostic(path, "UNSUPPORTED_EXPRESSION_SCOPE")
                    continue
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    for name, locator, rel, plain in import_locators(child):
                        resolution = resolve(locator, rel, module_import=isinstance(child, ast.Import))
                        binding = scopes[-1][1].get(name, [])
                        if name == "*":
                            resolution = (None, "UNRESOLVED", "WILDCARD_IMPORT", (), False)
                        elif len(binding) != 1 or binding[0] is None:
                            resolution = (None, "UNRESOLVED", "SHADOWED_OR_CONDITIONAL_BINDING", (), False)
                        emit(owner, "IMPORTS", child, locator, resolution)
                if isinstance(child, ast.Call):
                    dotted = expression_locator(child.func)
                    if dotted in {"__import__", "importlib.import_module"}:
                        emit(owner, "IMPORTS", child, dotted, (None, "UNRESOLVED", "DYNAMIC_IMPORT", (), False))
                if isinstance(child, (ast.Name, ast.Attribute)) and isinstance(child.ctx, ast.Load):
                    if not (isinstance(parent, ast.Attribute) and parent.value is child):
                        emit(owner, "REFERENCES", child, expression_locator(child), reference(child, scopes))
                pending.extend((c, owner, scopes, child) for c in reversed(list(ast.iter_child_nodes(child))))
            # Exact conventional paths only; do not infer coverage.
            for source_root in config.source_roots:
                prefix = "" if source_root == "." else source_root + "/"
                if not path.startswith(prefix):
                    continue
                local = path[len(prefix):].rsplit(".", 1)[0]
                directory, _, stem = local.rpartition("/")
                if stem == "__init__":
                    directory, _, stem = directory.rpartition("/")
                for target in sorted({prefix + posixpath.join("tests", directory, "test_" + stem + ".py"),
                                      prefix + posixpath.join(directory, "test_" + stem + ".py")}):
                    if target != path and file_key(target) in nodes:
                        pending_edges.append(RelationshipEdge(file_key(path), "TEST_HINT", path, 1, 0, 1, 0,
                            target, file_key(target), "RESOLVED", "CONVENTIONAL_TEST_PATH", "INFERRED"))
        for edge in sorted(pending_edges, key=_edge_order):
            if add(edge) and edge.key in pending_edges.lookups:
                lookup_requests[edge.key] = pending_edges.lookups[edge.key]
    finalized = []
    for edge in edges:
        request = lookup_requests.get(edge.key)
        if request is not None:
            target, status, reason, candidates, overflow = resolve_lookup(*request)
            edge = replace(edge, target=target, status=status, reason=reason,
                           candidates=candidates, candidate_overflow=overflow)
        finalized.append(edge)
    edges = finalized
    # Definitions behind conditional/duplicate/assigned bindings cannot be resolved
    # through another module, including forward imports into files analyzed later.
    edges = [replace(e, target=None, status="UNRESOLVED", reason="SHADOWED_OR_CONDITIONAL_BINDING")
             if e.target in nodes and nodes[e.target].kind == "DEFINITION" and
             e.kind in {"IMPORTS", "REFERENCES"} and e.target not in export_keys else e for e in edges]
    return RelationshipGraph(config, tuple(sorted(nodes.values(), key=node_order)),
        tuple(edges), tuple(diagnostics), tuple(sorted(incomplete)))


def node_order(node):
    return node.path, node.line, node.column, node.kind, node.qualified_name, node.key


class RelationshipIndex:
    """Bound immutable adjacency with bounded, deterministic breadth-first queries."""

    def __init__(self, graph, revision, snapshot, definitions):
        self.graph, self.revision, self.snapshot = graph, revision, snapshot
        definition_ids = {d.key: d.identity(snapshot) for d in definitions}
        self.ids = {n.key: definition_ids.get(n.key, n.identity(snapshot)) for n in graph.nodes}
        self.nodes = {self.ids[n.key]: replace(n, key=self.ids[n.key]) for n in graph.nodes}
        self.edges = {}
        self.outgoing, self.incoming = defaultdict(list), defaultdict(list)
        self.seed_index = defaultdict(list)
        for identity, node in self.nodes.items():
            self.seed_index[("PATH", node.path)].extend([identity] if node.kind == "FILE" else [])
            if node.kind == "DEFINITION":
                for mode, name in (("ID", identity), ("NAME", node.name), ("QUALIFIED_NAME", node.qualified_name)):
                    self.seed_index[(mode, name)].append(identity)
                    self.seed_index[(mode, name, node.path)].append(identity)
        for matches in self.seed_index.values():
            matches.sort(key=lambda i: node_order(self.nodes[i]))
        for edge in graph.edges:
            identity = digest([snapshot, edge.key])
            bound = replace(edge, source=self.ids[edge.source], target=self.ids.get(edge.target),
                            candidates=tuple(self.ids.get(c, c) for c in edge.candidates))
            self.edges[identity] = bound
            self.outgoing[bound.source].append(identity)
            if bound.target is not None:
                self.incoming[bound.target].append(identity)
        for adjacency in (self.outgoing, self.incoming):
            for node, ids in adjacency.items():
                ids.sort(key=lambda i: self.edge_order(node, i))
        self.configuration_digest = digest(asdict(graph.config))

    def edge_order(self, node, identity):
        e = self.edges[identity]
        other = e.target if e.source == node else e.source
        return e.kind, node_order(self.nodes[other]) if other else ("",), e.line, e.column, identity

    def query(self, query: RelationshipQuery):
        if (query.repository_revision != self.revision or query.snapshot_version != self.snapshot or
                tuple(query.config["sourceRoots"]) != self.graph.config.source_roots):
            raise ValueError("relationship revision/snapshot/configuration mismatch")
        c = query.config
        outcomes, selected, examined = [], {}, {}
        examined_count = 0
        overflow = False

        def outcome(key, reason):
            nonlocal overflow
            if len(outcomes) < c["maxEdges"]:
                outcomes.append((key, reason))
            else:
                overflow = True

        seed_ids = set()
        for seed in query.seeds:
            lookup = (seed.mode, seed.value, seed.path) if seed.path is not None and seed.mode != "PATH" else (seed.mode, seed.value)
            matches = self.seed_index.get(lookup, ())
            count = 0
            for identity in matches[:c["maxNodes"]]:
                if seed.path is not None and self.nodes[identity].path != seed.path:
                    continue
                count += 1
                if identity in seed_ids or len(seed_ids) < c["maxNodes"]:
                    seed_ids.add(identity)
                else:
                    outcome(identity, "NODE_LIMIT")
                    break
            if count == 0:
                outcome("seed-" + digest(asdict(seed))[7:], "UNRESOLVED")
            elif len(matches) > 1:
                outcome("seed-" + digest(asdict(seed))[7:], "AMBIGUOUS")
            if len(matches) > c["maxNodes"]:
                outcome("seed-" + digest(asdict(seed))[7:], "NODE_LIMIT")
        queue = deque()
        for identity in sorted(seed_ids, key=lambda i: node_order(self.nodes[i])):
            selected[identity] = BoundNode(identity, self.nodes[identity], self.revision, self.snapshot, 0, ())
            queue.append((identity, 0, ()))
        expanded = set()
        while queue:
            identity, depth, chain = queue.popleft()
            if identity in expanded:
                continue
            expanded.add(identity)
            outgoing = self.outgoing.get(identity, ()) if c["direction"] in {"OUTGOING", "BOTH"} else ()
            incoming = self.incoming.get(identity, ()) if c["direction"] in {"INCOMING", "BOTH"} else ()
            # Merge pre-sorted adjacency lazily: no unbounded per-query sorting/copy.
            adjacency = heapq.merge(outgoing, incoming, key=lambda i: self.edge_order(identity, i))
            previous = None
            for edge_id in adjacency:
                if edge_id == previous:
                    continue
                previous = edge_id
                if examined_count >= c["maxEdges"]:
                    outcome(identity, "EDGE_LIMIT")
                    queue.clear()
                    break
                edge = self.edges[edge_id]
                examined_count += 1
                examined[edge_id] = BoundEdge(edge_id, edge, self.revision, self.snapshot,
                                             self.graph.producer, self.configuration_digest,
                                             self.nodes.get(edge.target))
                if edge.kind not in c["edgeKinds"]:
                    continue
                if depth >= c["maxHops"]:
                    outcome(identity, "HOP_LIMIT")
                    break
                if edge.target is None:
                    outcome(edge_id, edge.status)
                    continue
                other = edge.target if edge.source == identity else edge.source
                if other not in selected:
                    if len(selected) >= c["maxNodes"]:
                        outcome(other, "NODE_LIMIT")
                        continue
                    selected[other] = BoundNode(other, self.nodes[other], self.revision, self.snapshot,
                                                depth + 1, (*chain, edge_id))
                if edge.confidence == "DETERMINISTIC" and other not in expanded:
                    queue.append((other, depth + 1, (*chain, edge_id)))
        ordered = sorted(selected.values(), key=lambda n: (n.depth, node_order(n.node)))
        for node in ordered[c["maxResults"]:]:
            outcome(node.id, "RESULT_LIMIT")
        diagnostics = self.graph.diagnostics[:c["maxEdges"]]
        return RelationshipResult(self.revision, self.snapshot, "repository-relationships/1", self.graph.producer,
            self.configuration_digest, tuple(ordered[:c["maxResults"]]), tuple(examined.values()), tuple(outcomes),
            diagnostics, bool(self.graph.incomplete_paths), overflow or len(self.graph.diagnostics) > len(diagnostics)
            or len(self.graph.incomplete_paths) > c["maxEdges"],
            examined_count, self.graph.config, self.graph.incomplete_paths[:c["maxEdges"]])
