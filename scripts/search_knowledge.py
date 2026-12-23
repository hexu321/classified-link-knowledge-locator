from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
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


DEFAULT_DB = Path(
    os.environ.get(
        "CLASSIFIED_LINK_DB",
        find_workspace_root() / "_knowledge_search" / "classified-link-knowledge.sqlite3",
    )
)
RRF_K = 60


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Search the local knowledge index with lexical + trigram retrieval.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--query", required=True)
    parser.add_argument("--expand", action="append", default=[])
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--channel-limit", type=int, default=60)
    return parser.parse_args()


def connect_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise SystemExit(f"knowledge index not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def clean_variant(value: str) -> str:
    return " ".join(value.strip().split())


def lexical_terms(variants: list[str]) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for value in variants:
        pieces = re.findall(r"[A-Za-z0-9_+.#-]{2,}|[\u3400-\u9fff]{2,}", value)
        for piece in pieces:
            piece = piece.strip("-")
            if piece and piece not in seen:
                seen.add(piece)
                terms.append(piece)
        compact = re.sub(r"\s+", "", value)
        if 2 <= len(compact) <= 18 and compact not in seen:
            seen.add(compact)
            terms.append(compact)
    return terms[:40]


def quote_fts(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def query_fts(conn: sqlite3.Connection, table: str, match: str, limit: int) -> list[dict]:
    if not match:
        return []
    sql = f"""
        SELECT chunk_id, path, filename, heading, text,
               bm25({table}, 0.0, 0.0, 4.0, 2.5, 1.0) AS bm25_score
        FROM {table}
        WHERE {table} MATCH ?
        ORDER BY bm25_score
        LIMIT ?
    """
    try:
        rows = conn.execute(sql, (match, limit)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in rows]


def exact_filename(conn: sqlite3.Connection, variants: list[str], limit: int) -> list[dict]:
    scored: list[tuple[tuple[int, int], dict]] = []
    docs = conn.execute("SELECT path, filename FROM documents").fetchall()
    for row in docs:
        name = row["filename"].casefold()
        best: tuple[int, int] | None = None
        for variant in variants:
            needle = variant.casefold()
            if not needle:
                continue
            pos = name.find(needle)
            if pos >= 0:
                score = (0 if name == needle or name == needle + ".md" else 1, pos)
                best = score if best is None or score < best else best
        if best is None:
            continue
        chunk = conn.execute(
            "SELECT chunk_id, heading, text FROM chunks WHERE path = ? ORDER BY chunk_no LIMIT 1",
            (row["path"],),
        ).fetchone()
        if chunk:
            scored.append(
                (
                    best,
                    {
                        "chunk_id": chunk["chunk_id"],
                        "path": row["path"],
                        "filename": row["filename"],
                        "heading": chunk["heading"],
                        "text": chunk["text"],
                    },
                )
            )
    scored.sort(key=lambda item: (item[0], len(item[1]["filename"])))
    return [item[1] for item in scored[:limit]]


def channel_to_chunks(rows: list[dict]) -> tuple[dict[str, int], dict[str, dict]]:
    ranks: dict[str, int] = {}
    representatives: dict[str, dict] = {}
    for row in rows:
        chunk_id = row["chunk_id"]
        if chunk_id in ranks:
            continue
        ranks[chunk_id] = len(ranks) + 1
        representatives[chunk_id] = row
    return ranks, representatives


def snippet(text: str, max_chars: int = 460) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def main() -> int:
    args = parse_args()
    variants = [clean_variant(args.query)] + [clean_variant(x) for x in args.expand]
    variants = [x for i, x in enumerate(variants) if x and x not in variants[:i]]
    terms = lexical_terms(variants)
    conn = connect_ro(args.db.resolve())

    unicode_match = " OR ".join(quote_fts(term) for term in terms)
    trigram_terms: list[str] = []
    trigram_seen: set[str] = set()
    for term in terms:
        compact = re.sub(r"\s+", "", term)
        if len(compact) < 3:
            continue
        candidates = [compact] if len(compact) == 3 else [compact[i : i + 3] for i in range(len(compact) - 2)]
        for candidate in candidates:
            if candidate not in trigram_seen:
                trigram_seen.add(candidate)
                trigram_terms.append(candidate)
        if len(trigram_terms) >= 100:
            break
    trigram_match = " OR ".join(quote_fts(term) for term in trigram_terms[:100])

    channels: dict[str, list[dict]] = {
        "exact_filename": exact_filename(conn, variants, args.channel_limit),
        "bm25": query_fts(conn, "fts_unicode", unicode_match, args.channel_limit),
        "trigram": query_fts(conn, "fts_trigram", trigram_match, args.channel_limit),
    }

    channel_ranks: dict[str, dict[str, int]] = {}
    representatives: dict[str, dict[str, dict]] = {}
    for name, rows in channels.items():
        ranks, reps = channel_to_chunks(rows)
        channel_ranks[name] = ranks
        representatives[name] = reps

    all_chunk_ids: set[str] = set().union(*(set(ranks) for ranks in channel_ranks.values()))
    chunk_fused: list[dict] = []
    for chunk_id in all_chunk_ids:
        per_channel = {
            name: rank_map[chunk_id]
            for name, rank_map in channel_ranks.items()
            if chunk_id in rank_map
        }
        rrf_score = sum(1.0 / (RRF_K + rank) for rank in per_channel.values())
        best_channel = min(per_channel, key=lambda name: per_channel[name])
        row = representatives[best_channel][chunk_id]
        chunk_fused.append(
            {
                "chunk_id": chunk_id,
                "path": row["path"],
                "filename": row["filename"],
                "heading": row.get("heading") or "",
                "text": row.get("text") or "",
                "channels": per_channel,
                "rrf_score": rrf_score,
            }
        )
    chunk_fused.sort(
        key=lambda item: (-item["rrf_score"], min(item["channels"].values()), item["filename"], item["chunk_id"])
    )

    chunks_by_path: dict[str, list[dict]] = defaultdict(list)
    for item in chunk_fused:
        chunks_by_path[item["path"]].append(item)

    fused: list[dict] = []
    support_weights = (1.0, 0.35, 0.15)
    for path, chunks in chunks_by_path.items():
        chunks.sort(key=lambda item: -item["rrf_score"])
        supporting = chunks[: len(support_weights)]
        document_score = sum(weight * item["rrf_score"] for weight, item in zip(support_weights, supporting))
        best = supporting[0]
        document_channels: dict[str, int] = {}
        for item in chunks:
            for name, rank in item["channels"].items():
                document_channels[name] = min(rank, document_channels.get(name, rank))
        fused.append(
            {
                "path": path,
                "filename": best["filename"],
                "heading": best["heading"],
                "snippet": snippet(best["text"]),
                "channels": document_channels,
                "rrf_score": round(document_score, 8),
                "support_chunks": [
                    {
                        "chunk_id": item["chunk_id"],
                        "heading": item["heading"],
                        "snippet": snippet(item["text"], max_chars=240),
                        "rrf_score": round(item["rrf_score"], 8),
                    }
                    for item in supporting
                ],
            }
        )

    fused.sort(key=lambda item: (-item["rrf_score"], min(item["channels"].values()), item["filename"]))
    output = {
        "query": args.query,
        "expanded_queries": args.expand,
        "terms": terms,
        "semantic": {
            "available": False,
            "reason": "No embedding backend is configured in V1; do not treat lexical retrieval as semantic search.",
        },
        "rrf_k": RRF_K,
        "result_count": min(len(fused), args.top),
        "results": fused[: args.top],
    }
    conn.close()
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
