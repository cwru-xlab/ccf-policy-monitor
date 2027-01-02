"""Run the real conflict engine on the benchmark and save every raw result.

    uv run python benchmarks/conflict_engine/run.py engine --trials 5   # criteria lists in, conflicts out
    uv run python benchmarks/conflict_engine/run.py e2e                 # uploaded files, POST /conflicts

Needs Bedrock credentials and DATABASE_URL pointing at a DISPOSABLE pgvector database: its
public schema is dropped first. Calls production code unchanged; only wraps the Bedrock
client to record tokens and latency.
"""

import argparse
import asyncio
import contextlib
import io
import json
import os
import tempfile
import time
from contextvars import ContextVar
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
calls: ContextVar[list] = ContextVar("calls")


def record_usage(llm) -> None:
    """Append tokens and latency of every Bedrock call (retries included) to ``calls``."""
    events = llm.bedrock_client.meta.events

    def before(context, **_):
        context["bench_start"] = time.perf_counter()

    def after(http_response, parsed, model, context, **_):
        usage = parsed.get("usage") or {}
        embed = int(http_response.headers.get("x-amzn-bedrock-input-token-count", 0))
        calls.get().append({"op": model.name, "in": usage.get("inputTokens", embed),
                            "out": usage.get("outputTokens", 0), "stop": parsed.get("stopReason"),
                            "status": http_response.status_code,
                            "seconds": time.perf_counter() - context["bench_start"]})

    events.register("before-call.bedrock-runtime", before)
    events.register("after-call.bedrock-runtime", after)


async def reset_database(url: str) -> None:
    import asyncpg

    if urlsplit(url).hostname not in ("localhost", "127.0.0.1"):
        raise SystemExit("refusing to drop the schema of a database that is not local")
    conn = await asyncpg.connect(url)
    await conn.execute("drop schema public cascade; create schema public")
    await conn.execute((ROOT / "db" / "schema.sql").read_text())
    await conn.close()


async def engine_trial(doc: dict) -> dict:
    """One ``conflicts.check`` call, on criteria stored exactly as the benchmark gives them."""
    from policy_radar import conflicts, db

    report = await conflicts.check(
        await db.get_guideline(doc["guideline_id"]), await db.get_policy(doc["policy_number"])
    )
    return {"conflicts": [c.model_dump(mode="json") for c in report.conflicts]}


async def seed(docs: list[dict]) -> None:
    from policy_radar import db
    from policy_radar.models import (
        Guideline,
        GuidelineCriterion,
        Policy,
        PolicyCriterion,
        SourceDocument,
    )

    zero = [0.0] * 1024  # the conflict engine never reads embeddings
    for d in docs:
        for key, doc_id in ((db.GUIDELINE_UPLOAD_SOURCE_KEY, d["guideline_id"]),
                            (db.CPB_SOURCE_KEY, d["policy_number"])):
            await db.insert_source_document(SourceDocument(
                document_id=doc_id, source_key=key, retrieved_at=datetime.now(UTC), storage_uri=doc_id,
                content_sha256=doc_id.encode().hex().ljust(64, "0")[:64], media_type="text/plain"))

        def criteria(model, parent, rows):
            return tuple(model(criterion_id=c["criterion_id"], parent_id=parent, text=c["text"]) for c in rows)

        await db.save_guideline(Guideline(
            guideline_id=d["guideline_id"], source_key=db.GUIDELINE_UPLOAD_SOURCE_KEY,
            document_id=d["guideline_id"], title=d["topic"], published=date(2026, 1, 1),
            criteria=criteria(GuidelineCriterion, d["guideline_id"], d["guideline_criteria"]),
        ), [zero] * len(d["guideline_criteria"]))
        await db.save_policy(Policy(
            policy_number=d["policy_number"], doc_type="medical_clinical_policy_bulletin", title=d["topic"],
            coverage_effect="covered", effective_date=date(2026, 1, 1), document_id=d["policy_number"],
            criteria=criteria(PolicyCriterion, d["policy_number"], d["policy_criteria"]),
        ), [zero] * len(d["policy_criteria"]))


def merge(docs: list[dict], size: int) -> list[dict]:
    """Join every ``size`` consecutive documents into one longer guideline and policy. Criterion
    ids, texts and labels are unchanged; only the amount to compare in one check grows."""
    out = []
    for i in range(0, len(docs), size):
        part = docs[i : i + size]
        out.append({"document": [d["document"] for d in part], "topic": "; ".join(d["topic"] for d in part),
                    "guideline_id": f"merged-{size}-{i}", "policy_number": f"MERGED-{size}-{i}",
                    "guideline_criteria": [c for d in part for c in d["guideline_criteria"]],
                    "policy_criteria": [c for d in part for c in d["policy_criteria"]]})
    return out


async def e2e_trial(doc: dict, client) -> dict:
    """Upload both documents as text files and POST /conflicts, which extracts them first."""
    from policy_radar import db

    g = f"Clinical practice guideline: {doc['topic']}\nPublished 2026-01-01\n\nRecommendations\n\n" + "\n\n".join(
        c["text"] for c in doc["guideline_criteria"])
    p = (f"Clinical Policy Bulletin: {doc['topic']}\nNumber: {doc['policy_number']}\nEffective 2026-01-01\n\n"
         "Policy\n\n") + "\n\n".join(c["text"] for c in doc["policy_criteria"])
    ids = []
    for path, text in (("/guidelines/documents", g), ("/policies/documents", p)):
        r = await client.post(path, files={"files": ("doc.txt", text.encode(), "text/plain")})
        r.raise_for_status()
        ids.append(r.json()["stored"][0])
    r = await client.post("/conflicts", json={"guideline_document_id": ids[0], "policy_document_ids": [ids[1]]})
    r.raise_for_status()
    report = r.json()[0]
    guideline = await db.get_guideline(report["guideline_id"])
    policy = await db.get_policy(report["policy_number"])
    return {"conflicts": report["conflicts"],
            "extracted_guideline": {c.criterion_id: c.text for c in guideline.criteria},
            "extracted_policy": {c.criterion_id: c.text for c in policy.criteria}}


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("mode", choices=["engine", "e2e"])
    args.add_argument("--trials", type=int, default=1)
    args.add_argument("--workers", type=int, default=5)
    args.add_argument("--limit", type=int, help="only the first N documents")
    args.add_argument("--merge", type=int, default=1, help="documents joined into one check")
    args.add_argument("--read-timeout", type=int, help="diagnosis only: override the 60 s client timeout")
    args.add_argument("--out", type=Path)
    a = args.parse_args()
    docs = json.loads((HERE / "benchmark.json").read_text())[: a.limit]
    suffix = ""
    if a.merge > 1:
        docs, suffix = merge(docs, a.merge), f"_merge{a.merge}"
    out = a.out or HERE / "results" / f"{a.mode}{suffix}.json"

    if a.read_timeout:  # must happen before policy_radar.llm creates its client
        import boto3
        from botocore.config import Config

        boto3.setup_default_session(region_name=os.getenv("AWS_REGION_NAME", "us-east-1"))
        boto3.DEFAULT_SESSION._session.set_default_client_config(Config(read_timeout=a.read_timeout))
    await reset_database(os.environ["DATABASE_URL"])
    from policy_radar import db, llm
    from policy_radar.api import app
    from policy_radar.config import settings

    settings.storage_root = Path(tempfile.mkdtemp())
    record_usage(llm)
    await db.open_pool()
    client = None
    if a.mode == "engine":
        await seed(docs)
    else:
        import httpx

        client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://bench", timeout=None)
    gate = asyncio.Semaphore(a.workers)

    async def one(trial: int, doc: dict) -> dict:
        async with gate:
            log: list = []
            calls.set(log)
            start = time.perf_counter()
            row = {"trial": trial, "document": doc["document"]}
            try:
                row |= await (engine_trial(doc) if client is None else e2e_trial(doc, client))
            except Exception as e:  # noqa: BLE001 - a failed run is a result; it scores zero
                row["error"] = f"{type(e).__name__}: {e}"[:500]
            row |= {"seconds": time.perf_counter() - start, "calls": log}
            print(f"trial {trial} doc {doc['document']} {row['seconds']:6.1f}s "
                  f"{len(row.get('conflicts', []))} conflicts {row.get('error', '')}", file=real, flush=True)
            return row

    real = __import__("sys").stdout
    with contextlib.redirect_stdout(io.StringIO()):  # the engine prints every model reply
        runs = await asyncio.gather(*(one(t, d) for t in range(1, a.trials + 1) for d in docs))
    await db.close_pool()
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"mode": a.mode, "model": settings.comparison_model, "workers": a.workers,
                               "started": datetime.now(UTC).isoformat(), "runs": runs}, indent=1) + "\n")
    print("wrote", out)


if __name__ == "__main__":
    asyncio.run(main())
