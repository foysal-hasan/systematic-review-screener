# Systematic review screener

Screen thousands of abstracts with two blind reviewers, the likely relevant ones first.

![An abstract that waits for a vote, with the criteria below it](docs/images/main.png)

## What it does

For research teams that write systematic reviews. A search in several databases finds thousands of abstracts, and two
people must read each one without knowing what the other decided. This product runs that work and counts it for the
PRISMA 2020 diagram.

- Reads exports from databases as RIS, PubMed (`.nbib`) or CSV, and marks duplicates.
- Shows each reviewer one abstract at a time, the likely relevant ones first. Votes work with the keys I, M and E.
- Keeps votes blind until a record is decided. A third person decides conflicts.
- Screens full texts with a reason for each exclusion.
- Estimates from a random sample how many relevant records are still missing, for teams that want to stop early.
- Counts the PRISMA flow, the agreement and Cohen's kappa, and exports everything as CSV.

![Progress, the PRISMA flow, reviewer agreement and the recall check](docs/images/progress.png)

## How it works

```
files ──► records ──► duplicates marked ──► each reviewer's own queue ──► two votes ──► equal: decided
                                               ▲                             │
                                               └── order learned from ◄──────┴────────► different: a third person
                                                   decisions and own votes
```

1. Two records are duplicates if they have the same DOI, or the same title with years at most one apart and no
   different DOIs. You can undo each one.
2. The first order uses similar words and meaning to the review question. After one inclusion and one exclusion, a small
   classifier learns the order from decided records and from your own votes. It runs on your server.
3. Two equal votes decide a record. For abstracts, "maybe" counts as include. You can change your last vote on the page
   until the record is decided.
4. For full texts, two exclusions with different reasons are a conflict, because PRISMA reports one reason.
5. A recall check draws random records from those that are not decided yet and puts them first in every queue. When all
   are decided, the page shows the estimated recall with a one-sided 95% confidence bound.

## Where AI is used, and how it is checked

**The order** comes from a classifier (logistic regression over words). It only changes what you read first. It never
includes or excludes a record.

**An opinion on a conflict** comes from Claude, only when the person who decides asks for it. For each criterion it
answers yes, no or unclear, with a quote. Code checks that the quote is in the title or abstract. If it is not, the model
is asked once more, and then the answer becomes "unclear" with the reason. Code works out the suggestion from the checked
answers. The person decides.

Without AI, everything except these opinions works.

## How good it is

**Reading saved.** On 1,000 synthetic abstracts with 40 relevant ones, a simulated reviewer without mistakes had to read
120 to find 95% of the relevant records. In the order of the first step alone it took 530. With five other random
collections of the same kind it took 140 to 210 instead of 470 to 560. The test fails above 140 on the first collection:

```sh
uv run pytest -q tests/unit/test_systematic_review_screener.py -k "saves_reading or duplicate_pairs"
```

**Duplicates.** Of 6 invented duplicate pairs, 5 were found. None of the 5 other pairs was merged by mistake. That is a
small test.

The synthetic abstracts are built from a few patterns, so relevant ones are easier to tell apart than in a real review,
and real reviewers make mistakes. Expect to save less. The opinions of the live model have not been tried; the checks on
them were tested with prepared answers.

## Try it with the API

Create a key on the account page. A key can create reviews, import files and read progress. It cannot vote, because blind
screening has to know the person.

```sh
curl -X POST http://127.0.0.1:8000/api/v1/systematic-review-screener/reviews \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "School gardens", "question": "Do school gardens increase how many vegetables children eat?", "include": ["A school garden programme"], "exclude": ["No comparison group"]}'
```

```json
{"id": "01a2a6a7-8545-7793-9cb1-9af2c325b13d", "name": "School gardens", "records": 0,
 "criteria": [{"id": "I1", "kind": "include", "text": "A school garden programme"},
              {"id": "E1", "kind": "exclude", "text": "No comparison group"}], ...}
```

```sh
curl -X POST http://127.0.0.1:8000/api/v1/systematic-review-screener/reviews/01a2a6a7-8545-7793-9cb1-9af2c325b13d/imports \
  -H "Authorization: Bearer $KEY" -F source="Database A" -F file=@records.ris
```

```json
[{"filename": "records.ris", "source": "Database A", "status": "working", "records": 0, "duplicates": 0, ...}]
```

```sh
curl http://127.0.0.1:8000/api/v1/systematic-review-screener/reviews/01a2a6a7-8545-7793-9cb1-9af2c325b13d/progress \
  -H "Authorization: Bearer $KEY"
```

```json
{"prisma": {"identified": 2, "by_source": {"Database A": 2}, "duplicates": 1, "screened": 0, "not_yet_screened": 1, ...},
 "stages": {"abstract": {"double_reviewed": 0, "agreement": null, "kappa": null}, ...}, "check": null, ...}
```

## Limits

- Files up to 5 MB and 20,000 records, in UTF-8. Records without a title are left out and counted. Abstracts are cut
  after 20,000 characters.
- The plan limits records over all reviews: 500, 5,000 or 20,000. Duplicates count.
- **English** gives the best order and search. Titles in every script are compared for duplicates, but records in other
  scripts are ordered mostly as they were imported.
- Duplicates with a changed title, a subtitle left out, or titles shorter than 15 letters are not found without a DOI.
  Look at the export if this matters.
- A review needs three people if two of them disagree. The people who voted are not told that there is a conflict.
- Criteria cannot be changed after a review is created.
- The page can only change your last vote. A wrong decision can be corrected through the API while signed in, not on the
  page.
- The recall estimate assumes that people judged the sample correctly. It measures missing records among those that were
  not read, not mistakes in those that were. Repeating a check until it looks good makes it too optimistic.
- Full texts are read outside this app. It stores only the votes, the reasons and whether a text was found.
- It counts the PRISMA numbers for records from databases. It does not draw the official diagram, and it does not
  replace a protocol or the judgement of an expert.

## Data and privacy

- Stored: titles, abstracts, authors, years and DOIs of the records, votes with the voter's email address, and
  decisions. Imported files are deleted when they have been read. Search texts are deleted a week after their last use,
  at the next new search.
- Reviews are shared with your whole organization. Votes are not: others see them only when the record is decided. A
  person with access to the database can see them.
- When somebody leaves the organization, their votes stay, because the decisions depend on them. Their learned order is
  deleted.
- Anthropic receives the review question, the criteria, and the title and abstract of a record, only when somebody asks
  for an opinion on it.
- Deleting a review removes its records, votes and opinions. Anybody in the organization can do it.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/systematic_review_screener/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
