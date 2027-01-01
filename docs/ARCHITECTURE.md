# Architecture map

Describes `main` at `643eb87`. Where this file and the code disagree, the code wins.

## 0. In one paragraph

Insurers publish **policies** (CPBs: "we cover X for Y"). Outside bodies publish **guidelines**
("people like Y should get X"). This app stores both, uses an LLM to split each into short
testable statements (**criteria**), and asks an LLM where a policy falls short of a guideline
(**conflicts**). A human picks which policy goes with which guideline.

## 1. Services

| Service | What it is | Runs where (local) | Runs where (deployed, per config) | Needed for |
|---|---|---|---|---|
| Frontend | React + Vite single-page app | `npm run dev` (:5173) | Vercel (`vercel.json`) | UI |
| API | FastAPI on uvicorn, one Python process | Docker `api` (:8000) | Render (`render.yaml`) | everything |
| Database | Postgres 17 + pgvector extension | Docker `db` | external, via `DATABASE_URL` | everything |
| File storage | plain folder, `data/objects/` | Docker volume `objects` | Render local disk | raw uploads |
| AWS Bedrock: Claude | LLM | external | external | extraction, conflicts, discovery, change judging |
| AWS Bedrock: Titan v2 | embedding model | external | external | writing vectors |
| Firecrawl | web search + page scraping | external | external | `/mapping` discovery and tracking |
| Guideline APIs | openFDA, Federal Register, eCFR, CMS, USPSTF, CDC, PubMed | external | external | ingestion |

## 2. System architecture

```mermaid
flowchart LR
    U([Reviewer]) --> FE
    subgraph Browser
        FE[React app] --- LS[(localStorage:<br/>links, reports, audit log)]
    end
    FE -->|"HTTP /api/*"| API
    subgraph Server["API process (one)"]
        API[FastAPI routes]
        BG[Background jobs]
        SCH[Scheduler loop, every 60s]
        API --> BG
        SCH --> BG
    end
    API --> PG[(Postgres + pgvector)]
    BG --> PG
    API --> FS[(data/objects)]
    BG --> FS
    API --> BR[AWS Bedrock]
    BG --> BR
    BG --> FC[Firecrawl]
    API --> FC
    BG --> GOV[Guideline APIs]
```

There is no queue, worker, cache or separate vector database. Background jobs run inside the
API process, so restarting the API kills them and leaves their `job` row stuck in `running`.

## 3. Docker

Two words that matter: an **image** is a frozen filesystem built from the `Dockerfile`; a
**container** is a running copy of an image. A **volume** is a folder that outlives containers.

```mermaid
flowchart TB
    subgraph host[Your machine]
        P8000[localhost:8000]
        subgraph net[compose network]
            api["api<br/>built from Dockerfile<br/>python:3.12-slim"]
            db["db<br/>pgvector/pgvector:pg17<br/>port 5432, NOT published"]
        end
        v1[(volume objects)]
        v2[(volume pgdata)]
        schema[db/schema.sql]
    end
    P8000 --> api
    api -->|"db:5432"| db
    api --- v1
    db --- v2
    schema -.->|"runs only when pgdata is empty"| db
```

- `api` reaches the database as host `db` (the service name), not `localhost`.
- Your machine cannot connect to the compose database: no `ports:` entry. Use
  `docker compose exec db psql -U postgres`.
- Editing `db/schema.sql` does **not** update an existing database. Run
  `scripts/create_schema.py` against it, or `docker compose down -v` (deletes all data).
  `create table if not exists` also skips new columns on existing tables.
- The frontend is not in compose.

## 4. Database

### 4.1 Relationships

```mermaid
erDiagram
    source ||--o{ source_document : "came from"
    source_document ||--o| guideline : "atomized into"
    source_document ||--o{ policy : "parsed into"
    guideline ||--o{ guideline_criterion : has
    policy ||--o{ policy_criterion : has
    policy ||--o{ code : lists
    guideline_criterion ||--o{ criterion_conflict : ""
    policy_criterion |o--o{ criterion_conflict : ""
    guideline_criterion ||--o{ criterion_match : ""
    policy_criterion |o--o{ criterion_match : ""
    guideline_criterion ||--o{ guideline_criterion_update : ""
    policy_criterion ||--o{ policy_criterion_update : ""
    authority |o--o{ tracked_source : publishes
    tracked_source ||--o{ source_mapping : ""
    source_document ||--o{ source_mapping : "policy upload"
    tracked_source ||--o{ guideline_change : ""
```

### 4.2 Tables (17)

| Table | One row is | Written by |
|---|---|---|
| `source` | a provider (FDA, CMS, upload...), 12 seeded | `schema.sql` |
| `source_document` | one raw file, identified by its SHA-256 | upload, ingest, snapshots |
| `guideline` | an LLM-read guideline | atomize |
| `guideline_criterion` | one testable statement + vector | atomize |
| `policy` | an LLM-read CPB, keyed by policy number | parse |
| `policy_criterion` | one testable statement + vector | parse |
| `code` | a billing code on a policy | parse (LLM + regex) |
| `criterion_conflict` | one place a policy falls short | `POST /conflicts` |
| `criterion_match` | planned alignment | **nothing** |
| `guideline_criterion_update` | planned edit history | **nothing** |
| `policy_criterion_update` | planned edit history | **nothing** |
| `job` | one background run | jobs |
| `authority` | a publishing body, needs approval | discovery |
| `tracked_source` | one guideline URL | discovery, manual add |
| `source_mapping` | URL ↔ policy link, needs approval | discovery, manual add |
| `guideline_change` | a material change notification | update check |
| `discovery_schedule` | the single schedule row | `PUT /mapping/schedule` |

### 4.3 Vector DB, and why this is not RAG today

The "vector DB" is two columns, not a service:

| Table.column | Type | Index | Written | Read |
|---|---|---|---|---|
| `guideline_criterion.embedding` | `vector(1024)` | HNSW, cosine | on atomize | **never** |
| `policy_criterion.embedding` | `vector(1024)` | HNSW, cosine | on parse | **never** |

- **Embedding:** a list of numbers representing a text; similar meanings sit close together.
- **RAG:** embed a question, fetch the nearest stored chunks, give only those to the LLM.

This app does the first half (store vectors). No query uses a distance operator (`<=>`), so
nothing is retrieved by similarity. `POST /conflicts` sends **every** criterion of one
guideline and one policy to Claude in a single prompt:

```mermaid
flowchart LR
    A[all guideline criteria] --> P[one prompt per policy]
    B[all policy criteria] --> P
    P --> LLM[Claude]
    LLM --> S["conflicts.shape():<br/>drop invented ids,<br/>check quotes are verbatim"]
    S --> T[(criterion_conflict)]
```

## 5. Flows

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API
    participant DB as Postgres
    participant LLM as Bedrock
    FE->>API: POST /policies/documents (file)
    API->>DB: source_document (file goes to data/objects)
    FE->>API: POST /policies/parse
    API->>DB: job = queued
    API-->>FE: 202 {job_id}
    API->>LLM: Claude: extract criteria and codes
    API->>LLM: Titan: embed each criterion
    API->>DB: policy, policy_criterion, code
    loop every 2s
        FE->>API: GET /jobs/{id}
    end
    FE->>API: POST /conflicts
    API->>LLM: Claude: compare
    API-->>FE: conflict reports (no job, request stays open)
```

Discovery: `POST /mapping/discover` runs an agent loop (max 12 turns) with three tools,
`search_web`, `read_page`, `submit_proposals`. Proposed URLs it never actually saw are
dropped. A human approves before anything is tracked.

## 6. API (30 working routes + 1 stub)

| Group | Method and path | Does |
|---|---|---|
| Health | `GET /health` | liveness only; does not check the DB or Bedrock |
| Guidelines | `GET /sources` | list ingestable sources |
| | `POST /guidelines/ingest/{source_key}` | job: fetch from a provider |
| | `POST /guidelines/documents` | upload files |
| | `POST /guidelines/atomize` | job: LLM-extract all pending |
| | `GET /guidelines`, `GET /guidelines/{id}` | read |
| | `GET /guidelines/documents/{id}` | PDF preview |
| Policies | `POST /policies/documents` | upload files |
| | `POST /policies/parse` | job: LLM-parse all pending |
| | `GET /policies`, `GET /policies/{number}` | read |
| | `GET /policies/documents/{id}` | PDF preview |
| Conflicts | `POST /conflicts` | compare, synchronous |
| Jobs | `GET /jobs/{job_id}` | status and progress |
| Mapping | `POST /mapping/discover` | job: discovery agent |
| | `GET /mapping/proposals`, `POST /mapping/proposals/decide` | review proposals |
| | `GET /mapping/authorities`, `POST /mapping/authorities/{id}/decide` | review bodies |
| | `GET`, `POST /mapping/sources`; `PATCH`, `DELETE /mapping/sources/{id}` | tracked URLs |
| | `POST /mapping/check-updates` | job: detect changes |
| | `GET /mapping/changes`, `POST /mapping/changes/{id}/read` | notifications |
| | `GET`, `PUT /mapping/schedule`; `POST /mapping/schedule/run` | schedule |
| Stub | `POST ""` (`ingest_all_guidelines`) | empty body; returns 404 at `/` |

Live list with request shapes: `http://localhost:8000/docs`.

## 7. Code map

| File | Read it for |
|---|---|
| `policy_radar/api.py`, `mapping_api.py` | routes |
| `pipelines.py` | ingest, atomize, parse |
| `llm.py` | every prompt except discovery's |
| `discovery.py` | the agent loop |
| `conflicts.py` | validating LLM output |
| `tracking.py`, `scheduler.py` | change detection |
| `db.py`, `db/schema.sql` | all SQL |
| `frontend/src/api.js` | every backend call from the UI |

## 8. Things that will mislead you

Observed by running it:

1. **A job can be `succeeded` with every document failed.** Read `detail.processed` and
   `detail.failed`.
2. `ruff check .` reports 24 errors.

From reading code and config:

3. Login is a demo: any input works. The API has no authentication.
4. Which guideline goes with which policy, conflict reports shown in the UI, and the audit log
   live in browser `localStorage`, so they differ per browser.
5. `render.yaml` deploys branch `backend-deploy`, which is 13 commits behind `main`
   (progress reporting, discovery and LLM changes are missing there).
6. `render.yaml` declares no persistent disk on a free plan, so uploaded files are likely
   lost on restart while their database rows remain.
7. Two different files with the same policy number replace each other. The displaced file
   then counts as unparsed, so the next parse run may overwrite the newer one. Worth a test.

## 9. How to verify what an agent builds

Each rung catches what the one above cannot.

| Rung | Question | Command |
|---|---|---|
| 1 Diff | What changed? Anything unasked? | `git diff main --stat` |
| 2 Tests | Does old behavior hold? | `uv run pytest` (153 pass, 7 skip without a DB) |
| 3 DB tests | Does the SQL work? | below (160 pass) |
| 4 Run it | Does a real request work? | `docker compose up --build`, then `curl` |
| 5 State | Did the data land? | `psql` |
| 6 Quality | Is the LLM output **right**? | your own labeled examples |

```bash
# rung 3: throwaway database, port 5433
docker run -d --name pr-testdb -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=policy_radar \
  -p 5433:5432 pgvector/pgvector:pg17
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/policy_radar uv run pytest
docker rm -f pr-testdb

# rungs 4-5
cp example.env .env   # set AWS credentials; compose overrides DATABASE_URL
docker compose up --build -d
printf 'Policy 0001. Mammography is covered annually for women 40+. CPT 77067.\n' > p.txt
curl -F 'files=@p.txt;type=text/plain' localhost:8000/policies/documents
curl -X POST localhost:8000/policies/parse
curl localhost:8000/jobs/<job_id>
docker compose exec db psql -U postgres -c 'select parent_id, text from policy_criterion'
docker compose logs -f api
```

Rung 6 is not covered by the repo's tests: they fake or skip the model. Passing tests say
nothing about whether a reported conflict is correct or a real one was missed.
