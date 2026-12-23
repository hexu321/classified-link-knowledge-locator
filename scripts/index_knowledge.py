from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def find_workspace_root() -> Path:
    env = os.environ.get("FLIX_WINDOWS_ROOT") or os.environ.get("WORKSPACE_ROOT")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".windsurf" / "skills").is_dir():
            return parent
    return Path.cwd()


WORKSPACE_ROOT = find_workspace_root()
DEFAULT_ROOT = Path(
    os.environ.get(
        "CLASSIFIED_LINK_ROOT",
        WORKSPACE_ROOT / "全新库" / "A4专题研究" / "B10个人调整（支援未来！！！）" / "【学习体系】框架" / "【学习体系】链接整理：分类",
    )
)
DEFAULT_DB = Path(
    os.environ.get(
        "CLASSIFIED_LINK_DB",
        WORKSPACE_ROOT / "_knowledge_search" / "classified-link-knowledge.sqlite3",
    )
)
SKIP_DIR_NAMES = {".git", ".obsidian", ".trash", "node_modules", "__pycache__"}
SKIP_FILE_NAMES = {"【学习体系】链接整理：分类处_已分类.md"}
TARGET_CHARS = 1000
MAX_CHARS = 1200
OVERLAP_CHARS = 120


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Incrementally index Markdown knowledge into SQLite FTS5.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--json", action="store_true", help="Print machine-readable summary.")
    parser.add_argument(
        "--exclude-dir", action="append", default=[], metavar="RELATIVE_DIR",
        help="Exclude a root-relative subtree from this index; repeatable.",
    )
    return parser.parse_args()


def should_skip(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    if path.name in SKIP_FILE_NAMES:
        return True
    for part in rel.parts[:-1]:
        if part in SKIP_DIR_NAMES or part.startswith("_backup"):
            return True
    return False


def strip_frontmatter(text: str) -> str:
    text = text.lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1 :])
    return text


def split_long(text: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    out: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            cut = max(
                text.rfind("\n", start + max_chars // 2, end),
                text.rfind("。", start + max_chars // 2, end),
                text.rfind("；", start + max_chars // 2, end),
            )
            if cut > start:
                end = cut + 1
        chunk = text[start:end].strip()
        if chunk:
            out.append(chunk)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return out


def sectionize(markdown: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    heading = ""
    body: list[str] = []
    for line in strip_frontmatter(markdown).splitlines():
        stripped = line.strip()
        if stripped.startswith("#") and stripped.lstrip("#").startswith(" "):
            if body:
                sections.append((heading, "\n".join(body).strip()))
                body = []
            heading = stripped.lstrip("#").strip()
        else:
            body.append(line)
    if body:
        sections.append((heading, "\n".join(body).strip()))
    return [(h, b) for h, b in sections if b]


def chunk_markdown(markdown: str) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    for heading, body in sectionize(markdown):
        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        current: list[str] = []
        current_len = 0
        for paragraph in paragraphs:
            if len(paragraph) > MAX_CHARS:
                if current:
                    chunks.append((heading, "\n\n".join(current)))
                    current, current_len = [], 0
                for piece in split_long(paragraph):
                    chunks.append((heading, piece))
                continue
            projected = current_len + len(paragraph) + (2 if current else 0)
            if current and projected > TARGET_CHARS:
                chunks.append((heading, "\n\n".join(current)))
                carry = chunks[-1][1][-OVERLAP_CHARS:].strip()
                current = [carry, paragraph] if carry else [paragraph]
                current_len = sum(len(x) for x in current) + 2 * (len(current) - 1)
            else:
                current.append(paragraph)
                current_len = projected
        if current:
            chunks.append((heading, "\n\n".join(current)))
    return [(h, t.strip()) for h, t in chunks if t.strip()]


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
            path TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            chunk_count INTEGER NOT NULL,
            indexed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id TEXT PRIMARY KEY,
            path TEXT NOT NULL,
            chunk_no INTEGER NOT NULL,
            heading TEXT NOT NULL,
            text TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);

        CREATE VIRTUAL TABLE IF NOT EXISTS fts_unicode USING fts5(
            chunk_id UNINDEXED,
            path UNINDEXED,
            filename,
            heading,
            text,
            tokenize = 'unicode61 remove_diacritics 2'
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS fts_trigram USING fts5(
            chunk_id UNINDEXED,
            path UNINDEXED,
            filename,
            heading,
            text,
            tokenize = 'trigram'
        );
        """
    )
    return conn


def delete_document(conn: sqlite3.Connection, rel_path: str) -> None:
    conn.execute("DELETE FROM fts_unicode WHERE path = ?", (rel_path,))
    conn.execute("DELETE FROM fts_trigram WHERE path = ?", (rel_path,))
    conn.execute("DELETE FROM chunks WHERE path = ?", (rel_path,))
    conn.execute("DELETE FROM documents WHERE path = ?", (rel_path,))


def index_file(conn: sqlite3.Connection, root: Path, path: Path, sha256: str) -> int:
    rel_path = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    chunks = chunk_markdown(text)
    delete_document(conn, rel_path)

    for chunk_no, (heading, chunk_text) in enumerate(chunks):
        chunk_id = hashlib.sha1(f"{rel_path}#{chunk_no}".encode("utf-8")).hexdigest()
        values = (chunk_id, rel_path, path.name, heading, chunk_text)
        conn.execute(
            "INSERT INTO chunks(chunk_id, path, chunk_no, heading, text) VALUES(?,?,?,?,?)",
            (chunk_id, rel_path, chunk_no, heading, chunk_text),
        )
        conn.execute(
            "INSERT INTO fts_unicode(chunk_id, path, filename, heading, text) VALUES(?,?,?,?,?)",
            values,
        )
        conn.execute(
            "INSERT INTO fts_trigram(chunk_id, path, filename, heading, text) VALUES(?,?,?,?,?)",
            values,
        )

    stat = path.stat()
    conn.execute(
        """
        INSERT INTO documents(path, filename, mtime_ns, size, sha256, chunk_count, indexed_at)
        VALUES(?,?,?,?,?,?,?)
        """,
        (
            rel_path,
            path.name,
            stat.st_mtime_ns,
            stat.st_size,
            sha256,
            len(chunks),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    return len(chunks)


def excluded_subtree(path: Path, root: Path, excluded: list[tuple[str, ...]]) -> bool:
    relative_parts = tuple(part.casefold() for part in path.relative_to(root).parts[:-1])
    return any(relative_parts[:len(parts)] == parts for parts in excluded)


def main() -> int:
    args = parse_args()
    root = args.root.resolve()
    db = args.db.resolve()
    excluded = []
    for raw in args.exclude_dir:
        parts = tuple(part.casefold() for part in Path(raw.replace("\\", "/")).parts)
        if not parts or parts[0] in {".", ".."} or ".." in parts or Path(raw).is_absolute():
            raise SystemExit(f"--exclude-dir requires a root-relative directory: {raw}")
        excluded.append(parts)
    if not root.is_dir():
        raise SystemExit(f"knowledge root not found: {root}")

    conn = connect(db)
    existing = {
        row[0]: {"mtime_ns": row[1], "size": row[2], "sha256": row[3]}
        for row in conn.execute("SELECT path, mtime_ns, size, sha256 FROM documents")
    }

    scanned: set[str] = set()
    added = changed = skipped = deleted = 0
    chunks_written = 0

    for path in sorted(root.rglob("*.md")):
        if should_skip(path, root) or excluded_subtree(path, root, excluded):
            continue
        rel_path = path.relative_to(root).as_posix()
        scanned.add(rel_path)
        stat = path.stat()
        previous = existing.get(rel_path)
        if previous and previous["mtime_ns"] == stat.st_mtime_ns and previous["size"] == stat.st_size:
            skipped += 1
            continue

        digest = file_digest(path)
        if previous and previous["sha256"] == digest:
            conn.execute(
                "UPDATE documents SET mtime_ns = ?, size = ? WHERE path = ?",
                (stat.st_mtime_ns, stat.st_size, rel_path),
            )
            skipped += 1
            continue

        chunks_written += index_file(conn, root, path, digest)
        if previous:
            changed += 1
        else:
            added += 1

    for rel_path in set(existing) - scanned:
        delete_document(conn, rel_path)
        deleted += 1

    conn.commit()
    total_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    total_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.close()

    summary = {
        "root": str(root),
        "db": str(db),
        "added": added,
        "changed": changed,
        "skipped": skipped,
        "deleted": deleted,
        "chunks_written": chunks_written,
        "total_documents": total_docs,
        "total_chunks": total_chunks,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json else summary)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
