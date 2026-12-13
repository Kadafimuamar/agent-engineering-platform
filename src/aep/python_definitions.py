"""Generated Python definition metadata and bounded, deterministic queries."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from hashlib import sha256
import io
import json
import re
import sys
import tokenize


ANALYZER = f"python-definitions/2;syntax=3.12;parser={sys.version_info[:3]}"
MAX_SOURCE_BYTES = 16 * 1024 * 1024


def digest(value: object) -> str:
    return "sha256:" + sha256(json.dumps(value, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


@dataclass(frozen=True)
class Definition:
    path: str
    name: str
    qualified_name: str
    kind: str
    line: int
    column: int
    start_line: int
    end_line: int
    parent_key: str | None
    blob_digest: str
    source_digest: str
    byte_count: int

    @property
    def key(self) -> str:
        return digest(asdict(self))

    def identity(self, snapshot: str) -> str:
        return digest([snapshot, self.path, self.kind, self.qualified_name,
                       self.line, self.column])


@dataclass(frozen=True)
class Diagnostic:
    path: str
    reason: str
    line: int | None = None


def decode_source(raw: bytes) -> str:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    return raw.decode(encoding)


def source_lines(source: str) -> list[str]:
    """Use Python physical newlines, not Unicode string splitlines boundaries."""
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$", source)


def decorator_starts(source: str) -> dict[tuple[int, int], int]:
    """Map definition keyword positions to the first decorator's opening marker."""
    # AST expression spans omit parentheses and explicit line continuations.
    # Token logical lines retain the initial @ and distinguish it from matrix
    # multiplication inside a decorator expression or a function body.
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    starts: dict[tuple[int, int], int] = {}
    decorators: list[int] = []
    logical_start = True
    for token in tokenize.generate_tokens(io.StringIO(normalized).readline):
        if token.type in {tokenize.INDENT, tokenize.DEDENT, tokenize.NL,
                          tokenize.COMMENT, tokenize.ENDMARKER}:
            continue
        if token.type == tokenize.NEWLINE:
            logical_start = True
            continue
        if not logical_start:
            continue
        logical_start = False
        if token.type == tokenize.OP and token.string == "@":
            decorators.append(token.start[0])
        else:
            if decorators and token.type == tokenize.NAME and token.string in {"def", "async", "class"}:
                starts[token.start] = decorators[0]
            decorators = []
    return starts


def extract(path: str, raw: bytes) -> tuple[tuple[Definition, ...], tuple[Diagnostic, ...]]:
    try:
        source = decode_source(raw)
        tree = ast.parse(source, filename=path, feature_version=(3, 12))
        decorated_starts = decorator_starts(source)
    except (UnicodeError, LookupError):
        return (), (Diagnostic(path, "DECODE_FAILURE"),)
    except (SyntaxError, ValueError, RecursionError) as error:
        return (), (Diagnostic(path, "PARSE_FAILURE", getattr(error, "lineno", None)),)
    lines = source_lines(source)
    records: list[Definition] = []
    blob_digest = "sha256:" + sha256(raw).hexdigest()

    pending: list[tuple[ast.AST, Definition | None]] = [(tree, None)]
    while pending:
        node, parent = pending.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "" if parent is None else parent.qualified_name + (
                "." if parent.kind == "CLASS" else ".<locals>.")
            if isinstance(node, ast.ClassDef):
                kind = "CLASS"
            else:
                kind = "METHOD" if parent is not None and parent.kind == "CLASS" else "FUNCTION"
                if isinstance(node, ast.AsyncFunctionDef):
                    kind = "ASYNC_" + kind
            start = decorated_starts.get((node.lineno, node.col_offset), node.lineno)
            end = node.end_lineno
            assert end is not None
            body = "".join(lines[start - 1:end]).encode("utf-8")
            record = Definition(path, node.name, prefix + node.name, kind,
                node.lineno, node.col_offset, start, end,
                None if parent is None else parent.key, blob_digest,
                "sha256:" + sha256(body).hexdigest(), len(body))
            records.append(record)
            parent = record
        pending.extend((child, parent) for child in reversed(list(ast.iter_child_nodes(node))))
    return tuple(sorted(records, key=lambda d: (d.path, d.line, d.column,
                                               d.kind, d.qualified_name))), ()


@dataclass(frozen=True)
class DefinitionLimits:
    version: str = "1"
    max_identifiers: int = 16
    max_results: int = 20
    max_definition_bytes: int = 16384
    max_total_bytes: int = 65536

    def __post_init__(self) -> None:
        if self.version != "1":
            raise ValueError("unsupported definition limits version")
        for name, ceiling in (("max_identifiers", 64), ("max_results", 100),
                ("max_definition_bytes", 262144), ("max_total_bytes", 1048576)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError(f"{name} must be positive and at most {ceiling}")


@dataclass(frozen=True)
class DefinitionQuery:
    identifiers: tuple[str, ...]
    mode: str = "NAME"
    path: str | None = None
    limits: DefinitionLimits = DefinitionLimits()

    def __post_init__(self) -> None:
        from aep.repository_knowledge import _normalize_path
        if not isinstance(self.limits, DefinitionLimits):
            raise ValueError("limits must be DefinitionLimits")
        if self.mode not in {"NAME", "QUALIFIED_NAME", "ID", "ISSUE"}:
            raise ValueError("unsupported definition query mode")
        if (not isinstance(self.identifiers, tuple) or
                len(self.identifiers) > self.limits.max_identifiers or
                any(not isinstance(term, str) or not term or len(term) > 512
                    for term in self.identifiers)):
            raise ValueError("invalid or unbounded definition identifiers")
        if self.path is not None:
            object.__setattr__(self, "path", _normalize_path(self.path))


def issue_identifiers(text: str, limit: int) -> tuple[tuple[str, ...], bool]:
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("identifier limit must be between 1 and 64")
    # First occurrence order, whole identifier boundaries, no case folding.
    terms: list[str] = []
    for match in re.finditer(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\b", text):
        term = match.group()
        if len(term) <= 512 and term not in terms:
            if len(terms) == limit:
                return tuple(terms), True
            terms.append(term)
    return tuple(terms), False


def read_definition(root: object, revision: str, path: str,
                    start_line: int, end_line: int, *, max_bytes: int,
                    blob_digest: str, source_digest: str) -> str:
    """Trusted committed-blob materialization, independent of working-tree contents."""
    from pathlib import Path
    from aep.repository_knowledge import _normalize_path, _run_git
    path = _normalize_path(path)
    if (type(start_line) is not int or type(end_line) is not int or
            not 1 <= start_line <= end_line or type(max_bytes) is not int or
            not 1 <= max_bytes <= 262144):
        raise ValueError("invalid definition span or byte bound")
    root = Path(root)
    resolved = _run_git(root, "rev-parse", "--verify", "--end-of-options",
                        f"{revision}^{{commit}}")
    if resolved.returncode or resolved.stdout.decode().strip() != revision:
        raise ValueError("definition reader requires an exact commit")
    entry = _run_git(root, "ls-tree", "-z", revision, "--", path)
    metadata, _, actual_path = entry.stdout.rstrip(b"\0").partition(b"\t")
    if (entry.returncode or actual_path.decode("utf-8", "surrogateescape") != path
            or metadata.split()[:2] not in ([b"100644", b"blob"], [b"100755", b"blob"])):
        raise ValueError("definition source is not a regular committed file")
    name = f"{revision}:{path}"
    size = _run_git(root, "cat-file", "-s", name)
    if size.returncode or int(size.stdout) > MAX_SOURCE_BYTES:
        raise ValueError("definition source exceeds indexing ceiling")
    result = _run_git(root, "cat-file", "blob", name)
    if result.returncode or "sha256:" + sha256(result.stdout).hexdigest() != blob_digest:
        raise ValueError("definition blob digest mismatch")
    lines = source_lines(decode_source(result.stdout))
    # A complete empty module uses a zero-byte unit at the conventional line 1.
    if end_line > len(lines) and not (not lines and start_line == end_line == 1):
        raise ValueError("definition span exceeds source")
    source = "".join(lines[start_line - 1:end_line])
    raw = source.encode("utf-8")
    if len(raw) > max_bytes or "sha256:" + sha256(raw).hexdigest() != source_digest:
        raise ValueError("definition source bound or digest mismatch")
    return source
