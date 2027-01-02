# Conflict engine benchmark

200 labeled guideline–policy criterion pairs, and the results of running the current engine
(`main` at `643eb87`, `us.anthropic.claude-opus-5-5` on Bedrock) on them, 2027-01-02.

## Result in short

- **At normal size the engine aced it:** 100% recall, 99.4% precision over 5 trials. That means
  this set is too easy to rank prompts or models, not that the engine is perfect.
- **At 100 or more guideline criteria per check it failed every time (9 of 9)**, after about
  5 minutes, returning nothing. Cause: the AWS client's default 60-second timeout.

## The data

`benchmark.json`: 20 clinical topics, 10 pairs each. In every topic: one pair per conflict type,
three non-conflicts, and two unrelated policy criteria as noise.

| Label | Pairs | UI priority |
|---|---|---|
| `coverage_gap`, `opposite_stance`, `excluded_service` | 20 each | High |
| `narrower_population`, `frequency_limit`, `prior_authorization`, `other_restriction` | 20 each | Low |
| `no_conflict` (same meaning in other words, policy more generous, both against, ...) | 60 | none |

123 pairs are `subtle` (no giveaway keyword, or a near-miss elsewhere in the policy). Each
conflict type appears equally often at each position, so recall@5 is not skewed by order.

**The text is synthetic.** It is modeled on common guideline topics and written by an AI. It is
not quoted from real guidelines or payers. Do not use it as clinical information.

**Label check.** Two models from other vendors labeled every pair blind: 195/200 (gpt-oss-120b)
and 193/200 (Mistral Large 3) agreed. Most disagreements are step therapy called
`narrower_population`; the engine's prompt defines it as `other_restriction`. One label was fixed
after a first audit, before any scored run. No clinician has reviewed the labels.

## Results: engine alone (criteria in, conflicts out)

100 runs: 20 documents × 5 trials. No errors.

| Conflict type | recall@5 | recall@10 | recall, all findings |
|---|---|---|---|
| coverage_gap | 80.0% | 100% | 100% |
| opposite_stance | 70.0% | 100% | 100% |
| excluded_service | 70.0% | 100% | 100% |
| narrower_population | 69.0% | 100% | 100% |
| frequency_limit | 70.0% | 100% | 100% |
| prior_authorization | 67.0% | 100% | 100% |
| other_restriction | 70.0% | 100% | 100% |
| **all 140** | **70.9%** | **100%** | **100%** (95% range 97–100%) |

**Read recall@5 with care.** Each document has 7 conflicts, so 5 slots can hold at most 71.4%.
The engine returns findings in document order and does not rank them, so differences between
types at 5 only reflect where they sit in the document.

| pass@k | pass@1 | pass@3 | pass@5 | passes all 5 times |
|---|---|---|---|---|
| all 200 records | 99.9% | 100% | 100% | 99.5% |
| 140 conflicts | 100% | 100% | 100% | 100% |
| 60 non-conflicts | 99.7% | 100% | 100% | 98.3% |

A conflict passes when the pair and its type are both right. A non-conflict passes when nothing
is reported for it. pass@k means at least one of k tries passes. Reviewers see one try, so
**pass@1 and "all 5" matter more here**.

The 4 extra findings (of 704): one pair got a second label ("outpatient" psychotherapy read as a
setting limit, arguable) in 3 trials. One was a real false alarm whose own explanation says it
"appears consistent and is listed only for verification".

## Results: full path (upload two files, extract, compare)

20 runs, 1 trial, through the HTTP API.

| | Engine alone | Full path |
|---|---|---|
| Recall, all findings | 100% | 98.6% (138/140) |
| Precision | 99.4% | 97.9% |
| Latency, median / p90 | 9.9 s / 12.5 s | 32.3 s / 34.1 s |
| Cost per run (10 records) | $0.042 | $0.107 |
| Cost per record | $0.0042 | $0.0107 |
| Cost for all 200 records, once | $0.84 | $2.14 |

Both "misses" were found: extraction split one sentence into two criteria, and the scorer could
not match the half the engine cited. Time goes to: guideline extraction 7 s, policy extraction
8 s, comparison 12 s, embeddings 5 s (one call per criterion, and nothing reads them).

## Results: bigger documents

Same pairs and labels, with several topics joined into one check.

| Guideline criteria per check | Checks | Failed | Recall | Median time | Cost per check |
|---|---|---|---|---|---|
| 10 | 100 | 0 | 100% | 10 s | $0.04 |
| 50 | 12 | 0 | 100% | 49 s | $0.19 |
| **100** | 6 | **6** | **0%** | 312 s | not recorded |
| **200** | 3 | **3** | **0%** | 310 s | not recorded |
| 100, timeout raised to 900 s | 6 | 0 | 100% | 95 s | $0.37 |
| 200, timeout raised to 900 s | 3 | 0 | 100% | 313 s | $1.62 |

- Accuracy did not drop with size. The plumbing did. The client gives up after 60 s without a
  reply and retries, about 5 minutes in all. AWS may still bill for those attempts.
- 50 criteria took 49 s, so the limit is close behind. What matters is how many conflicts are
  written out (35 here), not only document length.
- A second limit follows: the 16,000-token reply cap. At 200 criteria the reply was cut off
  twice and fitted on the third attempt, which doubled the cost per record.

**Fix:** split the guideline into batches of about 10 criteria, run them in parallel against the
whole policy, and set an explicit timeout.

## Limits of this benchmark

1. **Too easy.** Short, clean, one-to-one pairs. Real policies have cross-references, tables,
   exceptions, and several criteria that interact.
2. **Same author family.** Claude wrote it and Claude is being tested, with the same category
   definitions. The label audit reduces this; it does not remove it.
3. **70% of the pairs conflict.** Real documents have far fewer, so real precision will be lower.
4. Latency was measured with 5 checks in flight; the full path also ran beside other tests.
5. Firecrawl is not involved: the conflict engine never calls it.

Prices: AWS public price list for us-east-1, $4.40 in / $22.00 out per million tokens.
All recorded benchmark runs together cost $15.78.

## Run it

```bash
docker run -d --name bench-db -e POSTGRES_PASSWORD=postgres -p 5433:5432 pgvector/pgvector:pg17
export DATABASE_URL=postgresql://postgres:postgres@localhost:5433/postgres   # gets WIPED
uv run python benchmarks/conflict_engine/run.py engine --trials 5            # about 4 min, $4
uv run python benchmarks/conflict_engine/run.py e2e                          # about 2 min, $2
uv run python benchmarks/conflict_engine/run.py engine --merge 10 --trials 3 # size test
uv run python benchmarks/conflict_engine/score.py                            # free, no model calls
```
