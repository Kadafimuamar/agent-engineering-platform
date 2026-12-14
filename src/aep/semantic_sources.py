"""Bounded committed-source reads, exclusions, and Python/Markdown chunks."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

from aep.embedding_provider import EmbeddingError
from aep.repository_knowledge import DEFAULT_IGNORED_DIRECTORIES


CHUNKER_VERSION = f"semantic-chunks/2;python={sys.version_info[:3]}"
SECRET_VERSION = "semantic-secrets/1"
TEXT_SUFFIXES = {".py", ".pyi", ".md", ".txt", ".rst", ".toml", ".json", ".yaml", ".yml"}
_SECRET_PATH = re.compile(r"(^|/)(?:\.env(?:\..*)?|credentials?(?:\..*)?|secrets?(?:\..*)?|id_rsa|id_ed25519)(/|$)|\.(?:pem|key|p12|pfx)$", re.I)
_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z ]*PRIVATE KEY|PGP PRIVATE KEY)|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}\b|"
    r"\bgithub_pat_[A-Za-z0-9_]{20,}\b|\bxox[baprs]-[A-Za-z0-9-]{20,}\b|"
    r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b|"
    r"https?://[^\s/@:]+:[^\s/@]+@|"
    r"(?:password|passwd|secret|api[_-]?key|access[_-]?token)[\"']?\s*[:=]\s*[\"']?[^\s\"']{8,}", re.I | re.M)


def content_digest(raw: bytes) -> str:
    return "sha256:" + sha256(raw).hexdigest()


@dataclass(frozen=True)
class Chunk:
    path: str
    start_line: int
    end_line: int
    content_digest: str
    file_digest: str
    text: str

    def evidence(self) -> dict:
        return {"path": self.path, "startLine": self.start_line, "endLine": self.end_line,
                "contentDigest": self.content_digest, "fileDigest": self.file_digest,
                "byteCount": len(self.text.encode("utf-8"))}


class SourceBudgetExceeded(EmbeddingError):
    def __init__(self, files: int, chunks: int, field: str, limit: int, requested: int):
        super().__init__("BUDGET_EXHAUSTED")
        self.files, self.chunks = files, chunks
        self.decision = {"outcome": "BLOCKED", "field": field, "limit": limit, "requested": requested}


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(("git", "-C", str(root), *args), capture_output=True, timeout=30)
    if result.returncode:
        raise EmbeddingError("SOURCE_UNAVAILABLE")
    return result.stdout


def _chunks(path: str, raw: bytes, text: str, max_bytes: int) -> list[Chunk]:
    file_digest = content_digest(raw)
    # Match physical source lines without treating Unicode separators inside
    # Python string literals as additional source lines.
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", text)
    if lines and not lines[-1]:
        lines.pop()
    boundaries = {0, len(lines)}
    if path.lower().endswith((".py", ".pyi")):
        try:
            tree = ast.parse(text)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    boundaries.add(min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1)
                    boundaries.add(node.end_lineno)
        except (SyntaxError, ValueError, RecursionError):
            pass
    elif path.lower().endswith(".md"):
        fence = None
        for index, line in enumerate(lines):
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if marker:
                value = marker.group(1)
                if fence is None:
                    fence = value
                elif value[0] == fence[0] and len(value) >= len(fence):
                    fence = None
            if fence is None and re.match(r"^#{1,6}\s", line):
                boundaries.add(index)
    result = []
    ordered = sorted(boundaries)
    for start, end in zip(ordered, ordered[1:]):
        begin = start
        size = 0
        for index in range(start, end):
            length = len(lines[index].encode("utf-8"))
            if length > max_bytes:
                # Do not embed an incomplete source line or silently truncate it.
                raise EmbeddingError("OVERSIZED_LINE")
            if size + length > max_bytes:
                part = "".join(lines[begin:index])
                result.append(Chunk(path, begin + 1, index, content_digest(part.encode()), file_digest, part))
                begin, size = index, 0
            size += length
        if begin < end:
            part = "".join(lines[begin:end])
            result.append(Chunk(path, begin + 1, end, content_digest(part.encode()), file_digest, part))
    return result


def collect_sources(root: Path, snapshot, config: dict) -> tuple[list[Chunk], list[dict], int]:
    """Read Git object IDs, never a mutable checkout or symlink target."""
    tree = _git(root, "ls-tree", "-r", "-l", "-z", "--full-tree", snapshot.repository_revision)
    inventory = {item.path for item in snapshot.files}
    chunks, exclusions = [], []
    files = 0
    for entry in sorted(tree.split(b"\0")):
        if not entry:
            continue
        metadata, path_bytes = entry.split(b"\t", 1)
        path = path_bytes.decode("utf-8", "strict")
        mode, kind, object_id, size = metadata.split()
        reason = None
        parts = PurePosixPath(path).parts
        if (path not in inventory or any(p.casefold() in DEFAULT_IGNORED_DIRECTORIES |
                {"third_party", "third-party", "vendored", "vendors"} for p in parts)
                or not any(prefix == "" or prefix == "." or path == prefix or
                    path.startswith(prefix + "/") for prefix in config["sourcePaths"])):
            reason = "IGNORED"
        elif kind != b"blob" or mode not in (b"100644", b"100755"):
            reason = "UNSUPPORTED"
        elif _SECRET_PATH.search(path) or any(fnmatchcase(path, pattern) for pattern in config["excludePaths"]):
            reason = "SENSITIVE_PATH"
        elif PurePosixPath(path).suffix.lower() not in TEXT_SUFFIXES:
            reason = "UNSUPPORTED"
        elif int(size) > config["maxFileBytes"]:
            reason = "OVERSIZED"
        if reason:
            exclusions.append({"path": path, "reason": reason})
            continue
        raw = _git(root, "cat-file", "blob", object_id.decode("ascii"))
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            exclusions.append({"path": path, "reason": "BINARY"})
            continue
        if any(ord(c) < 32 and c not in "\t\n\r\f" for c in text):
            reason = "BINARY"
        elif _SECRET.search(text):
            reason = "SECRET_CONTENT"
        elif re.search(r"(?im)(?:@generated|generated file|do not edit)", text[:4096]):
            reason = "GENERATED"
        if reason:
            exclusions.append({"path": path, "reason": reason})
            continue
        try:
            selected = _chunks(path, raw, text, config["maxChunkBytes"])
        except EmbeddingError:
            exclusions.append({"path": path, "reason": "OVERSIZED_LINE"})
            continue
        if files + 1 > config["budgets"]["maxFiles"]:
            raise SourceBudgetExceeded(files, len(chunks), "maxFiles", config["budgets"]["maxFiles"], files + 1)
        if len(chunks) + len(selected) > config["budgets"]["maxChunks"]:
            raise SourceBudgetExceeded(files, len(chunks), "maxChunks", config["budgets"]["maxChunks"], len(chunks) + len(selected))
        files += 1
        chunks.extend(selected)
    return chunks, exclusions, files
