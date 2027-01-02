"""Score saved runs. No model calls, so re-scoring is free.

    uv run python benchmarks/conflict_engine/score.py

A finding is a hit when its (guideline criterion, policy criterion, category) equals a gold
conflict. Findings are taken in the order the engine returns them, which is document order:
the engine does not rank. Trials that errored count as returning nothing.
"""

import json
import re
import statistics as st
from collections import Counter, defaultdict
from math import comb
from pathlib import Path

HERE = Path(__file__).parent
HIGH = ("coverage_gap", "opposite_stance", "excluded_service")
TYPES = (*HIGH, "narrower_population", "frequency_limit", "prior_authorization", "other_restriction")
# AWS public price list, us-east-1, 2027-01-02, USD per million tokens (regional "us." profile).
PRICE = {"Converse": (4.40, 22.00), "InvokeModel": (0.02, 0.0)}


def cost(calls: list[dict]) -> float:
    return sum(c["in"] * PRICE[c["op"]][0] + c["out"] * PRICE[c["op"]][1] for c in calls) / 1e6


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def align(extracted: dict[str, str], gold: list[dict]) -> dict[str, str]:
    """Map extracted criterion ids to benchmark ids by word overlap (Jaccard >= 0.5)."""
    out = {}
    for eid, text in extracted.items():
        score, gid = max((len(words(text) & words(g["text"])) / len(words(text) | words(g["text"])),
                          g["criterion_id"]) for g in gold)
        out[eid] = gid if score >= 0.5 else f"unmatched:{eid}"
    return out


def findings(run: dict, doc: dict) -> list[tuple]:
    g = p = None
    if "extracted_guideline" in run:
        g = align(run["extracted_guideline"], doc["guideline_criteria"])
        p = align(run["extracted_policy"], doc["policy_criteria"])
    out = []
    for c in run.get("conflicts", []):
        gid, pid = c["guideline_criterion_id"], c["policy_criterion_id"]
        row = (g[gid] if g else gid, (p[pid] if p else pid) if pid else None, c["category"])
        if row not in out:
            out.append(row)
    return out


def wilson(hits: int, n: int) -> str:
    z, p = 1.96, hits / n
    mid, half = p + z * z / (2 * n), z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5
    return f"{100 * (mid - half) / (1 + z * z / n):.0f}-{100 * (mid + half) / (1 + z * z / n):.0f}%"


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def report(name: str, docs: dict[int, dict]) -> None:
    data = json.loads((HERE / "results" / f"{name}.json").read_text())
    runs = data["runs"]
    trials = max(r["trial"] for r in runs)
    print(f"\n## {name}: {len(runs)} runs, {trials} trial(s), {data['model']}\n")
    print("errors:", sum("error" in r for r in runs), "| truncated replies:",
          sum(c["stop"] == "max_tokens" for r in runs for c in r["calls"]))

    at = {k: defaultdict(list) for k in (5, 10, None)}
    any_type, tp, fp, passes, extras, wrong = [], 0, 0, defaultdict(int), Counter(), Counter()
    by_order = {"returned": {5: [], 10: []}, "high first": {5: [], 10: []}}
    for r in runs:
        doc = docs[r["document"]]
        found = findings(r, doc)
        gold = {(x["guideline_criterion_id"], x["policy_criterion_id"], x["label"]): x
                for x in doc["pairs"] if x["label"] != "no_conflict"}
        tp += sum(f in gold for f in found)
        for f in found:
            if f not in gold:
                fp += 1
                same = next((x for x in doc["pairs"] if x["guideline_criterion_id"] == f[0]), None)
                extras[(r["document"], *f, same and same["pair_id"], same and same["label"])] += 1
        ranked = {"returned": found, "high first": sorted(found, key=lambda f: f[2] not in HIGH)}
        for order, rows in ranked.items():
            for k in (5, 10):
                by_order[order][k].append(sum(f in gold for f in rows[:k]) / len(gold))
        for key, x in gold.items():
            for k in at:
                at[k][x["label"]].append(key in found[:k])
            any_type.append(any(f[:2] == key[:2] for f in found))
            hit = next((f for f in found if f[:2] == key[:2] and f != key), None)
            if key not in found:
                wrong[(x["pair_id"], x["label"], hit[2] if hit else "not reported")] += 1
        flagged = {f[0] for f in found}
        for x in doc["pairs"]:
            key = (x["guideline_criterion_id"], x["policy_criterion_id"], x["label"])
            ok = key in found if x["label"] != "no_conflict" else ("error" not in r and key[0] not in flagged)
            passes[x["pair_id"]] += ok

    print("\n| Conflict type | recall@5 | recall@10 | recall, all findings | 95% range (20 items) |\n|---|---|---|---|---|")
    for t in TYPES:
        solid = round(sum(at[None][t]) / trials)
        print(f"| {t} | {pct(st.mean(at[5][t]))} | {pct(st.mean(at[10][t]))} | {pct(st.mean(at[None][t]))} | {wilson(solid, 20)} |")
    every = {k: [v for t in TYPES for v in at[k][t]] for k in at}
    print(f"| **all** | {pct(st.mean(every[5]))} | {pct(st.mean(every[10]))} | {pct(st.mean(every[None]))} | {wilson(round(sum(every[None]) / trials), 140)} |")
    print(f"\nbest possible recall@5 with 7 conflicts per document: {pct(5 / 7)}")
    for order, v in by_order.items():
        print(f"order '{order}': recall@5 {pct(st.mean(v[5]))}, recall@10 {pct(st.mean(v[10]))}")
    print(f"right pair, any category: {pct(st.mean(any_type))}")
    print(f"precision: {pct(tp / max(1, tp + fp))} ({fp} extra findings in {tp + fp})")

    labels = {x["pair_id"]: x for d in docs.values() for x in d["pairs"]}
    if trials > 1:
        ks = [k for k in (1, 2, 3, 5) if k <= trials]
        print("\n| Records | " + " | ".join(f"pass@{k}" for k in ks) + " | " + " | ".join(f"all {k} pass" for k in ks[1:]) + " |")
        print("|---|" + "---|" * (2 * len(ks) - 1))
        groups = {"all 200": lambda x: True, "140 conflicts": lambda x: x["label"] != "no_conflict",
                  "60 non-conflicts": lambda x: x["label"] == "no_conflict",
                  "subtle (123)": lambda x: x["difficulty"] == "subtle", "explicit (77)": lambda x: x["difficulty"] == "explicit"}
        for g, keep in groups.items():
            c = [passes[i] for i, x in labels.items() if keep(x)]
            some = [pct(st.mean(1 - comb(trials - n, k) / comb(trials, k) for n in c)) for k in ks]
            every_k = [pct(st.mean(comb(n, k) / comb(trials, k) for n in c)) for k in ks[1:]]
            print(f"| {g} | " + " | ".join(some + every_k) + " |")
    else:
        for g, keep in (("conflicts", True), ("non-conflicts", False)):
            c = [passes[i] for i, x in labels.items() if (x["label"] != "no_conflict") is keep]
            print(f"pass@1 {g}: {pct(st.mean(c))}")

    secs, usd = [r["seconds"] for r in runs], [cost(r["calls"]) for r in runs]
    print(f"\nlatency per run, s: median {st.median(secs):.1f}, p90 {quantile(secs, .9):.1f}, max {max(secs):.1f}")
    print(f"tokens per run: {st.mean(sum(c['in'] for c in r['calls']) for r in runs):.0f} in, "
          f"{st.mean(sum(c['out'] for c in r['calls']) for r in runs):.0f} out; model calls {Counter(len(r['calls']) for r in runs)}")
    print(f"cost: ${st.mean(usd):.4f} per run, ${sum(usd) / trials:.2f} per pass over 200 records, "
          f"${sum(usd) / trials / 200:.5f} per record, ${sum(usd):.2f} total")
    print("\nmissed or mislabeled (pair, gold, engine said): trials")
    for k, n in wrong.most_common():
        print("  ", *k, n)
    print("extra findings (document, guideline, policy, category, pair, its gold label): trials")
    for k, n in extras.most_common():
        print("  ", *k, n)


def report_merged(docs: dict[int, dict]) -> None:
    """The same 200 labels when one check covers more criteria at once."""
    print("\n## size: same records, more of them per check\n")
    print("| Guideline criteria per check | Checks | Failed checks | Recall | Precision | Non-conflicts left alone | Median s | $ per check | $ per record |")
    print("|---|---|---|---|---|---|---|---|---|")
    for size, file, note in (
        (1, "engine", ""), (5, "engine_merge5", ""), (10, "engine_merge10", ""), (20, "engine_merge20", ""),
        (10, "diagnosis_merge10_long_timeout", ", 900 s timeout"), (20, "diagnosis_merge20_long_timeout", ", 900 s timeout"),
    ):
        path = HERE / "results" / f"{file}.json"
        if not path.exists():
            continue
        runs = json.loads(path.read_text())["runs"]
        hit = total = n_found = clean = negatives = 0
        for r in runs:
            part = r["document"] if isinstance(r["document"], list) else [r["document"]]
            pairs = [x for d in part for x in docs[d]["pairs"]]
            found = set(findings(r, {}))
            gold = {(x["guideline_criterion_id"], x["policy_criterion_id"], x["label"]) for x in pairs if x["label"] != "no_conflict"}
            hit, total, n_found = hit + len(found & gold), total + len(gold), n_found + len(found)
            quiet = [x for x in pairs if x["label"] == "no_conflict"]
            negatives += len(quiet)
            clean += 0 if "error" in r else sum(x["guideline_criterion_id"] not in {f[0] for f in found} for x in quiet)
        usd = [cost(r["calls"]) for r in runs]
        money = f"${st.mean(usd):.3f} | ${st.mean(usd) / (10 * size):.4f}" if all(usd) else "not recorded | not recorded"
        print(f"| {10 * size}{note} | {len(runs)} | {sum('error' in r for r in runs)} | {pct(hit / total)} | "
              f"{pct(hit / n_found) if n_found else 'n/a'} | {pct(clean / negatives)} | "
              f"{st.median(r['seconds'] for r in runs):.0f} | {money} |")
        for e in Counter(r["error"][:160] for r in runs if "error" in r).items():
            print("<!-- error:", *e, "-->")


if __name__ == "__main__":
    documents = {d["document"]: d for d in json.loads((HERE / "benchmark.json").read_text())}
    for mode in ("engine", "e2e"):
        if (HERE / "results" / f"{mode}.json").exists():
            report(mode, documents)
    report_merged(documents)
