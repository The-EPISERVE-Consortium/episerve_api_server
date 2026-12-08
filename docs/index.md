# EPISERVE API server

The API server is the entry point to the EPISERVE epidemiological surveillance platform. It has
a REST API and a web interface for finding datasets, models and model runs, starting runs,
comparing models on benchmarks, and reading and maintaining pathogen cards.

| | Address |
|---|---|
| Production | <https://api.episerve.zib.de> |
| Web interface | <https://api.episerve.zib.de/ui> |
| Interactive API documentation | <https://api.episerve.zib.de/docs> |
| Source | <https://github.com/The-EPISERVE-Consortium/episerve_api_server> |

For the command line, use the [EPISERVE client](https://the-episerve-consortium.github.io/episerve_client/),
which calls this API.

## How it fits together

```mermaid
flowchart LR
  U[Users, client, web UI] --> A[API server]
  A -- reads the catalog --> C[CKAN]
  A -- starts runs and syncs --> P[Prefect]
  A -- reads and writes objects --> L[lakeFS]
  A -- reads FDOs and files --> D[DOIP server]
  A -- users, benchmarks, caches --> M[MariaDB]
  P --> L
  P -- sync --> C
```

- **CKAN** (`data.episerve.zib.de`) is the catalog. Lists of datasets, models, runs,
  pathogen cards and scenario cards come from it.
- **lakeFS** (`lake-episerve.zib.de`) stores the data, the run results, the generated benchmark
  files and the pathogen and scenario cards, each in its own repository.
- **The DOIP server** serves FDOs (the metadata records) and their files.
- **Prefect** runs the model runs and the flows that copy new objects from lakeFS into CKAN.
- **MariaDB** holds the users, the benchmarks and their leaderboards, and preview caches.

## In this documentation

- [Using the API](using-the-api.md): logging in, rights, errors.
- [API reference](api-reference.md): every endpoint, generated from the code.
- [Models and runs](model-runs.md), [Benchmarks](benchmarks.md),
  [Pathogen cards](pathogen-cards.md), [Scenario cards](scenario-cards.md), [Specs and lineage](specs-and-lineage.md): how each part
  works.
- [Web interface](web-ui.md): the pages and how their code is organised.
- [Running locally](development.md) and [Operations](operations.md): for developers and
  administrators.
