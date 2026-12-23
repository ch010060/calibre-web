"""Offline pre-deployment check. Use only with reviewed code on the library host."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace


def replay(config, directory):
    from sqlalchemy import create_engine, true
    from sqlalchemy.orm import Session
    import cps
    cps.cli_param.gd_path = ":memory:"
    from cps import search

    uri = (directory / config["metadata"]).resolve(strict=True).as_uri() + "?mode=ro"

    def connect():
        conn = sqlite3.connect(":memory:", uri=True)
        conn.execute("ATTACH DATABASE ? AS calibre", (uri,))
        conn.execute("PRAGMA query_only=ON")
        return conn

    engine = create_engine("sqlite://", creator=connect, hide_parameters=True)
    with Session(engine) as session:
        # Replay the full catalog without loading an account or contacting the live engine.
        search.calibre_db = SimpleNamespace(session=session, common_filters=lambda *_: true())
        search.has_list_filters = lambda: False
        search.config = SimpleNamespace(ai_rerank_enabled=False)
        sql = session.connection().exec_driver_sql
        version = sql("PRAGMA calibre.data_version").scalar()
        if sql("PRAGMA calibre.quick_check").scalar() != "ok":
            raise ValueError("Metadata integrity check failed")
        books = {row[0] for row in sql("SELECT id FROM calibre.books")}
        cases = json.loads((directory / config["cases"]).read_bytes())
        ranking_only = set(config.get("ranking_only", []))
        digest = hashlib.sha256()
        durations = []
        hits = scored = 0
        with (directory / config["candidates"]).open(encoding="utf-8") as source:
            for (group, query, truth), line in zip(cases, source, strict=True):
                ids = json.loads(line)
                if not query or not ids or len(ids) != len(set(ids)) or not books.issuperset(ids):
                    raise ValueError("Invalid or obsolete candidate list")
                start = perf_counter()
                window = search._ai_candidate_window(query, ids)
                ranked = search._ai_rerank_ids(query, window)
                result = list(dict.fromkeys(ranked + ids))
                durations.append(1000 * (perf_counter() - start))
                # Bind both the inputs and every rank to the local reference.
                digest.update(json.dumps([group, query, truth, ids, result]).encode())
                if group not in ranking_only:
                    if not truth or not books.issuperset(truth):
                        raise ValueError("Missing or obsolete relevance labels")
                    hits += bool(set(truth).intersection(result[:5]))
                    scored += 1
        if not scored or version != sql("PRAGMA calibre.data_version").scalar():
            raise ValueError("No scored queries or metadata changed during replay")
    engine.dispose()
    durations.sort()
    return dict(books=len(books), queries=len(cases), scored=scored, hits=hits,
                sha256=digest.hexdigest(), p50_ms=durations[len(durations) // 2],
                p95_ms=durations[math.ceil(len(durations) * 0.95) - 1])


def check(result, config):
    if any(result[key] != config[key] for key in ("books", "queries", "scored", "hits", "sha256")):
        raise ValueError("Catalog, benchmark or ranking differs from the approved baseline")
    if not 0 < config["max_p95_ms"] < math.inf or result["p95_ms"] > config["max_p95_ms"]:
        raise ValueError("Offline p95 exceeds the configured budget")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--measure", action="store_true", help="Show reference metrics only, without acceptance")
    args = parser.parse_args()
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        parser.error("Private replay is local only")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    config = json.loads(args.config.read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        os.environ["CALIBRE_DBPATH"] = temp
        result = replay(config, args.config.resolve().parent)
    print(json.dumps(result, indent=2))
    if args.measure:
        print("Measurement only. No deployment check performed.")
        return
    check(result, config)
    print("Private regression passed")


if __name__ == "__main__":
    main()
