"""Blind label audit: models from other vendors label every pair without seeing the gold label.

    uv run python benchmarks/conflict_engine/audit_labels.py
"""

import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from botocore.config import Config

HERE = Path(__file__).parent
AUDITORS = ["openai.gpt-oss-120b-1:0", "mistral.mistral-large-3-675b-instruct"]
PROMPT = """Compare one clinical guideline criterion with what a payer policy says about it.
Pick the one label that fits best:
coverage_gap: the guideline recommends something and the policy says nothing about it
opposite_stance: the policy calls the recommended service not covered, unproven or experimental
excluded_service: the policy covers the service in general but excludes a specific drug, test or service the guideline names
narrower_population: the policy limits who qualifies more than the guideline does
frequency_limit: the policy allows the service less often than the guideline recommends
prior_authorization: the policy requires plan approval first
other_restriction: the policy adds another limit (setting, provider, step therapy, ...)
no_conflict: the policy is consistent with or more generous than the guideline, or the guideline \
criterion recommends against a service or is only background

Guideline criterion: {g}
Policy: {p}

Reply with one short sentence of reasoning, then a last line: LABEL: <label>"""


def main() -> None:
    if os.getenv("AWS_BEDROCK_API_KEY"):
        os.environ.setdefault("AWS_BEARER_TOKEN_BEDROCK", os.environ["AWS_BEDROCK_API_KEY"])
    client = boto3.client("bedrock-runtime", region_name=os.getenv("AWS_REGION_NAME", "us-east-1"),
                          config=Config(max_pool_connections=20, retries={"max_attempts": 6, "mode": "adaptive"}))
    docs = json.loads((HERE / "benchmark.json").read_text())
    items = []
    for d in docs:
        for pair in d["pairs"]:
            # With no matching criterion, show the whole policy so "says nothing" can be checked.
            policy = pair["policy_text"] or "\n".join("- " + c["text"] for c in d["policy_criteria"])
            items.append((pair, PROMPT.format(g=pair["guideline_text"], p=policy)))

    def ask(job):
        model, (pair, prompt) = job
        reply = client.converse(modelId=model, inferenceConfig={"maxTokens": 2000},
                                messages=[{"role": "user", "content": [{"text": prompt}]}])
        text = " ".join(c["text"] for c in reply["output"]["message"]["content"] if "text" in c)
        found = re.findall(r"LABEL:\W*(\w+)", text)
        return pair["pair_id"], model, found[-1] if found else None, text[:400]

    with ThreadPoolExecutor(16) as pool:
        answers = list(pool.map(ask, [(m, i) for m in AUDITORS for i in items]))
    gold = {p["pair_id"]: p for d in docs for p in d["pairs"]}
    rows = [{"pair_id": i, "gold": gold[i]["label"], "auditor": m, "label": x, "reply": t}
            for i, m, x, t in answers]
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "label_audit.json"
    out.write_text(json.dumps(rows, indent=1) + "\n")
    for m in AUDITORS:
        print(m, Counter(r["label"] == r["gold"] for r in rows if r["auditor"] == m))
    for i, g in gold.items():
        said = [r["label"] for r in rows if r["pair_id"] == i]
        if any(x != g["label"] for x in said):
            print(i, g["label"], "->", said, "|", g["guideline_text"], "||", g["policy_text"])


if __name__ == "__main__":
    main()
