# Streaming Top Series BR

[![CI](https://github.com/sauliiin/streaming-top-series-br/actions/workflows/ci.yml/badge.svg)](https://github.com/sauliiin/streaming-top-series-br/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)
![AWS](https://img.shields.io/badge/AWS-Lambda%20%7C%20EventBridge%20%7C%20S3-orange)
![IaC](https://img.shields.io/badge/IaC-Terraform-7B42BC)
![License](https://img.shields.io/badge/license-MIT-green)

A serverless job that, every morning, curates public **MDBList** lists from what is new on
**Netflix**, **HBO Max**, **Prime Video** and **Apple TV** in Brazil. Scores come from **IMDb**:

- **Series:** a single list, [**StreammySeries**](https://mdblist.com/lists/mestreyodarossi/streammyseries),
  with the 20 latest additions to each service's catalog. A new season counts as an addition.
- **Movies:** a single list, [**StreammyMovies**](https://mdblist.com/lists/mestreyodarossi/streammymovies),
  with the 20 latest additions to each service's catalog, whatever their release year.

The lists can be consumed by Stremio, Kodi, Plex and other MDBList integrations.

It also powers **[Streammy](https://sauliiin.github.io/streaming-top-series-br/)**, a fast static
website on GitHub Pages. It shows the same rankings, movies and series, separated by service, and
reads the daily JSON feeds the job publishes to AWS (S3 + CloudFront).

![Streammy website](docs/images/site-series-dark.png)

> 🇧🇷 [Leia em português](docs/README.pt-BR.md)

## How it works

```mermaid
flowchart LR
    S[EventBridge Scheduler<br/>series 06:00 · movies 06:15<br/>America/Sao_Paulo] --> L[Lambda<br/>streaming_top_series]
    L -->|discover + details| T[(TMDB API<br/>JustWatch data)]
    L -->|catalog arrival dates| J[(JustWatch subscription catalog)]
    L -->|title.ratings.tsv.gz| I[(IMDb datasets)]
    L -->|Public title comments| TKT[(Trakt)]
    L -->|diff: add / remove| M[(MDBList API<br/>StreammySeries +<br/>StreammyMovies)]
    L -->|daily snapshot| B[(S3<br/>audit trail)]
    L -->|data/*.json| W[(S3 feeds bucket)]
    W --> CF[CloudFront<br/>CORS feeds API]
    GP[GitHub Pages<br/>Streammy website] -->|fetch| CF
    L -.->|SecureString| P[SSM Parameter Store]
    L -->|JSON logs + metrics| C[CloudWatch]
    C -->|alarms| N[SNS e-mail]
    L -.->|failed async events| Q[SQS DLQ]
```

For each provider the job:

1. reads from JustWatch the titles that recently joined the service's subscription catalog in
   Brazil, whatever their release date;
2. fetches each candidate's details, including its IMDb id;
3. looks up the **IMDb rating** in the official dataset and discards titles without one;
4. applies the selection rules below, ranks the candidates and keeps the top 20;
5. syncs unique titles to MDBList in a single sequence across services, latest arrival first;
6. stores the ranking and the diff as a JSON snapshot in S3.

### Selection rules

| Rule | Series (`StreammySeries`) | Movies (`StreammyMovies`) |
| --- | --- | --- |
| Recency | latest catalog arrivals; window starts at 14 days and widens 21 → 30 → 45 → … → 365 until 20 qualify (`WINDOW_STEPS_DAYS`) | latest catalog arrivals; window widens 30 → 60 → 120 → 240 → 365 days until 20 qualify (`MOVIES_WINDOW_STEPS_DAYS`), then 730 if Apple TV is still short |
| Date used | when the show or its newest season **joined the subscription catalog** (JustWatch) | when the movie **joined the subscription catalog** (JustWatch), not its release |
| Minimum IMDb score | `6.0` (`MIN_VOTE`) | `5.0` (`MOVIES_MIN_SCORE`) |
| Excluded genres | Reality, documentary (`EXCLUDED_GENRES=10764,99`) | Comedy (`MOVIES_EXCLUDED_GENRES=35`) |
| Excluded franchises | Chicago, Law & Order / Lei & Ordem, NCIS (`EXCLUDED_TERMS`) | none |
| Ranking | catalog date, then score | catalog date, then score |
| Size | 20 per service in one list (`TOP_N`) | 20 per service in one list (`MOVIES_TOP_N`) |

## Recommendations

The `recommendations` job (06:30) maintains the `Recomendados` list from two sources: the "Porque
você assistiu" rows and up to 50 horror or science fiction picks. The picks are movies related to
the titles in the [horror](https://mdblist.com/lists/mestreyodarossi/horror) and
[science-fiction](https://mdblist.com/lists/mestreyodarossi/science-fiction) lists. They exclude
anything in those lists or already watched, superhero movies, and anything released before 2016 or
up to 50 minutes long. They need an IMDb rating of 5.5 or higher from at least 100
voters.

The picks are renewed every seven days. Each renewal replaces at most 25 titles, the ones listed
the longest, starting with candidates never suggested before. Between renewals the daily job reuses the set stored in `data/genre-picks.json`, dropping titles that were
watched or added to either list. Unlike the other lists, the order is reshuffled every day,
and the website shows the same order.

## Title details

The daily job adds cast and artwork from TMDB, ratings from several sources,
and Wikipedia links matched by TMDB person ID through Wikidata. A title opens in a dialog
on all three tabs. The single trailer link opens a matching IMDb trailer when the IMDb
suggestion result identifies one. Otherwise it opens the YouTube trailer supplied by TMDB
or, if that is missing, a YouTube search for the title and year.

With `TRAKT_CLIENT_ID` configured, the job fetches the 40 most liked public comments for each
selected title from [Trakt](https://developer.trakt.tv/?section=reference) and displays up
to 10 alongside TMDB reviews. Each source falls back to its MDBList mirror if no usable
reviews remain. The site displays up to 12 distinct reviews, excluding marked spoilers
and comments shorter than 15 words. The `via` field records which service returned each review.

Streammy uses Trakt but is not endorsed or certified by Trakt.

## Engineering highlights

- **Hexagonal architecture**: pure domain rules (`domain/`), a use case that depends only on ports
  (`application/`), and swappable adapters (`infrastructure/`). Replacing TMDB or MDBList touches a
  single module. See [ADR 0001](docs/adr/0001-hexagonal-architecture.md).
- **Idempotent reconciliation**: the job converges the list to the desired state using a set diff;
  repeating a run keeps the same titles and order when the inputs and date match. See [ADR 0003](docs/adr/0003-idempotent-diff-sync.md).
- **Fail-safe by design**: if the upstream catalog degrades (fewer than `SAFETY_MIN_SELECTED`
  titles), removals are suppressed so a public list is never wiped by an outage. A failure in one
  provider is isolated from the others, and any provider failure blocks removals from the shared
  list so that provider's titles are not evicted.
- **IMDb scoring** using the official IMDb dataset: no API key, no rate limits. A
  streamed, filtered lookup keeps memory flat, and the file is cached for 20 h.
  See [ADR 0005](docs/adr/0005-imdb-ratings.md).
- **Zero runtime dependencies**: standard library only (plus `boto3`, bundled with Lambda). The
  deployment artefact is the source tree, with no layers and no supply-chain surface.
- **Security** — TMDB and MDBList keys live in SSM Parameter Store. The Trakt application ID
  is a sensitive input in encrypted Terraform state. The Lambda role has limited permissions
  and CI/CD authenticates with **GitHub OIDC** without long-lived AWS keys.
- **Observability**: structured JSON logs (CloudWatch Logs Insights-ready), alarms for errors,
  a *dead man's switch* for missed runs, and a DLQ for exhausted retries.
- **Zero-build frontend**: semantic HTML, modern CSS (light and dark themes, responsive grid, snap
  scrolling on phones) and vanilla ES modules. All external text is rendered with `textContent`, and
  CloudFront enforces a strict CSP. When a provider fails, the feed keeps yesterday's section and
  marks it as stale instead of showing an empty row.
- **12-factor configuration** with a `--dry-run` mode, available both locally and per invocation.
- **Quality gates**: `ruff`, strict `mypy`, unit tests with coverage reports, `terraform validate`,
  Dependabot.
- **Cost**: one invocation a day sits comfortably within the AWS free tier.

## Repository layout

```
.
├── src/streaming_top_series/
│   ├── domain/            # entities, ratings, selection rules, diff (pure, no I/O)
│   ├── application/       # ports + series and movie sync use cases
│   ├── infrastructure/    # TMDB, IMDb, Trakt, MDBList, S3, SSM and HTTP adapters
│   ├── entrypoints/       # AWS Lambda handler and CLI
│   ├── bootstrap.py       # composition root
│   └── settings.py        # 12-factor settings
├── tests/                 # unit tests mirroring the package layout
├── web/                   # static website (feeds land in web/data/ locally, data/ in S3)
├── infra/
│   ├── bootstrap/         # one-time: state bucket, GitHub OIDC, deploy role
│   └── terraform/         # application stack
├── docs/                  # architecture, runbook, ADRs
└── .github/workflows/     # CI and deploy pipelines
```

## Getting started

Requirements: Python 3.12+, a [TMDB API key](https://www.themoviedb.org/settings/api) and an
[MDBList API key](https://mdblist.com/preferences/).

```bash
python -m venv .venv && source .venv/bin/activate
make install                       # editable install with dev tools
cp .env.example .env               # fill in your keys, then: set -a; source .env; set +a
make check                         # lint + type-check + tests
make run-dry-run                   # today's rankings and diffs, no writes
make site-preview                  # build today's feeds and open the site at http://127.0.0.1:8765
streaming-top-series --job movies  # real sync of StreammyMovies (series | movies | all)
```

`make test` runs the suite with the standard-library runner, without installing anything.

## Deployment

The full procedure is in the [runbook](docs/runbook.md). In short:

1. `infra/bootstrap`: apply once with admin credentials to create the state bucket, the OIDC
   provider and the deploy role.
2. Create the two SecureString parameters in SSM: `tmdb_api_key` and `mdblist_api_key`.
3. Set the GitHub repository variables `AWS_REGION`, `AWS_DEPLOY_ROLE_ARN` and `TF_STATE_BUCKET`
   (both workflows are skipped until they exist).
4. Push to `main`. The **Deploy** workflow plans, applies and runs a dry-run smoke test.
5. Set `FEEDS_BASE_URL` (Terraform output `feeds_base_url`) and enable GitHub Pages with the
   "GitHub Actions" source. The **Pages** workflow injects the feeds URL and publishes `web/`.

## Documentation

- [Architecture](docs/architecture.md)
- [Runbook](docs/runbook.md): deployment, operations and troubleshooting
- [Architecture Decision Records](docs/adr/)

## Data attribution

This product uses the TMDB API but is not endorsed or certified by TMDB. Streaming availability
data is provided by [JustWatch](https://www.justwatch.com/) through TMDB. Ratings courtesy of
[IMDb](https://www.imdb.com/) ([datasets](https://developer.imdb.com/non-commercial-datasets/),
used under their personal and non-commercial terms).

## License

[MIT](LICENSE)
