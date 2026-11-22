#!/usr/bin/env python3
"""Inspect and maintain the local conversation memory database."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DEFAULT_DB = ROOT / "data" / "chat_memory.db"


def _conn(path):
    if not Path(path).exists():
        print(f"memory database not found: {path}")
        raise SystemExit(2)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def cmd_stats(args):
    conn = _conn(args.db)
    total = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    turns = conn.execute("SELECT COUNT(*) FROM docs WHERE kind='turn'").fetchone()[0]
    sessions = conn.execute("SELECT COUNT(*) FROM docs WHERE kind='session'").fetchone()[0]
    devices = conn.execute("SELECT COUNT(DISTINCT role_id) FROM docs").fetchone()[0]
    print(f"db      {args.db}")
    print(f"size    {os.path.getsize(args.db) / 1048576:.2f} MB")
    print(f"docs    {total}  (turns {turns}, summaries {sessions})")
    print(f"devices {devices}")


def cmd_list(args):
    conn = _conn(args.db)
    sql = "SELECT id, role_id, kind, text, datetime(ts,'unixepoch','localtime') AS time FROM docs"
    params = []
    if args.role:
        sql += " WHERE lower(role_id)=lower(?)"
        params.append(args.role)
    sql += " ORDER BY ts DESC LIMIT ?"
    params.append(args.limit)
    for row in conn.execute(sql, params):
        print(
            f"[{row['id']}] {row['time']} {row['kind']} {row['role_id']} :: "
            f"{row['text'].replace(chr(10), ' | ')[:120]}"
        )


def cmd_search(args):
    from core.providers.memory.mem_rag_history.store import MemoryStore

    store = MemoryStore(args.db)
    store.bind(args.role or "", None)
    docs = store.search_docs(args.query, top_k=args.limit)
    if not docs:
        print("no match")
        return
    for doc in docs:
        print(f"{doc['score']:.3f} {doc['kind']} :: {doc['text'][:160]}")


def cmd_delete(args):
    conn = _conn(args.db)
    if not (args.id or args.role or args.session):
        print("specify --id, --role or --session")
        return
    sql = "DELETE FROM docs WHERE 1=1"
    params = []
    if args.id:
        sql += " AND id=?"
        params.append(args.id)
    if args.role:
        sql += " AND lower(role_id)=lower(?)"
        params.append(args.role)
    if args.session:
        sql += " AND session_id=?"
        params.append(args.session)
    cur = conn.execute(sql, params)
    conn.commit()
    print(f"deleted {cur.rowcount} docs")


def cmd_clear(args):
    if not args.yes:
        print("refusing without --yes")
        return
    conn = _conn(args.db)
    cur = conn.execute("DELETE FROM docs")
    conn.commit()
    print(f"deleted {cur.rowcount} docs")


def cmd_export(args):
    conn = _conn(args.db)
    sql = "SELECT role_id, kind, session_id, ts, speaker_id, text FROM docs"
    params = []
    if args.role:
        sql += " WHERE lower(role_id)=lower(?)"
        params.append(args.role)
    sql += " ORDER BY ts"
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in conn.execute(sql, params):
            fh.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    print(f"exported to {args.out}")


def main():
    ap = argparse.ArgumentParser(description="duck conversation memory CLI")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("stats")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("list")
    p.add_argument("--role")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("--role")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("delete")
    p.add_argument("--id", type=int)
    p.add_argument("--role")
    p.add_argument("--session")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("clear")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_clear)

    p = sub.add_parser("export")
    p.add_argument("--role")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_export)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
