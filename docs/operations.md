# Operations

## Configuration

All configuration comes from environment variables (`app/config.py`). In the cluster they come
from the deployment and its sealed secrets; locally `run_local.sh` reads `.env` and pulls the
secrets from the cluster.

| Variable | Default | Notes |
|---|---|---|
| `PORT` | `8000` | |
| `PUBLIC_URL` | `https://api.episerve.zib.de` | base of links in mails |
| `CORS_ORIGINS` | `https://episerve.zib.de,http://localhost:1313,http://localhost:5173` | web pages whose scripts may call the API from the browser: `GET`, `POST`, `PATCH`, `PUT`, `DELETE`, with the token in the `Authorization` header; no cookies |
| `LAKEFS_URL` | `https://lake-episerve.zib.de` | |
| `LAKEFS_ACCESS_KEY`, `LAKEFS_SECRET_KEY` | — | secret `lakefs-credentials` |
| `LAKEFS_RAW_REPO` | `data-raw` | |
| `LAKEFS_PROCESSED_REPO` | `data-processed` | |
| `LAKEFS_MODEL_RUNS_REPO` | `model-runs` | |
| `LAKEFS_MODELS_REPO` | `models` | |
| `LAKEFS_BENCHMARKS_REPO` | `benchmarks` | generated benchmark files |
| `LAKEFS_PATHOGEN_CARDS_REPO` | `pathogen-cards` | written by the pathogen card endpoints |
| `LAKEFS_SCENARIO_CARDS_REPO` | `scenario-cards` | written by the scenario card endpoints |
| `LAKEFS_BRANCH` | `main` | |
| `CKAN_URL` | `https://data.episerve.zib.de` | |
| `DOIP_URL` | `https://doip.episerve.zib.de` | |
| `PREFECT_API_URL` | — | |
| `PREFECT_API_KEY` | — | |
| `PREFECT_MODEL_RUNNER_DEPLOYMENT` | `model-pipeline/model-runner` | |
| `PREFECT_ORCHESTRATOR_DEPLOYMENT` | `blackboard-orchestrator/blackboard-orchestrator` | the "Run Orchestrator" button |
| `PREFECT_PATHOGEN_CARD_SYNC_DEPLOYMENT` | `sync-ckan-with-lakefs-pathogencards/sync-ckan-with-lakefs-pathogen-cards` | started after a card changed; empty: not started |
| `PREFECT_SCENARIO_CARD_SYNC_DEPLOYMENT` | `sync-ckan-with-lakefs-scenariocards/sync-ckan-with-lakefs-scenario-cards` | started after a scenario card changed; empty: not started |
| `PREFECT_BENCHMARK_SYNC_DEPLOYMENT` | `sync-ckan-with-lakefs-benchmarks/sync-ckan-with-lakefs-benchmarks` | started after a benchmark object changed in lakeFS (draft created, edited, published, deleted); empty: not started |
| `PREFECT_UI_URL` | `https://prefect.episerve.zib.de/v2` | links to flow runs |
| `MARIADB_HOST` | — | |
| `BLACKBOARD_DB`, `BLACKBOARD_USER`, `BLACKBOARD_PASSWORD` | `agent_blackboard`, —, — | password: secret `blackboard-credentials` |
| `BENCHMARKS_DB`, `BENCHMARKS_USER`, `BENCHMARKS_PASSWORD` | `benchmarks`; user and password default to the `BLACKBOARD_*` values | also holds the `users` table |
| `AGENTMAIL_API_KEY`, `AGENTMAIL_INBOX`, `AGENTMAIL_URL` | —, —, `https://api.agentmail.to` | optional secret `agentmail-credentials` (`api-key`, `inbox`) |
| `AUTH_MASTER_SECRET` | — | required; signs tokens and reset links. The server refuses to start while it is unset or still the shipped default |
| `SESSION_SECRET` | — | required; the server refuses to start while unset or still the shipped default |
| `ALLOW_INSECURE_DEFAULT_SECRETS` | — | `1` allows the default secrets: local development and tests only |

## Backends

| Endpoints | Backend |
|---|---|
| `GET /datasets`, `GET /models`, `GET /model-runs*` | CKAN (`ckan.ckan.svc.cluster.local` in the cluster) |
| `GET /pathogen-cards*` | CKAN, and the DOIP server for a card's document |
| `GET /scenario-cards*` | CKAN, and the DOIP server for a card's document and its pinned pathogen card |
| writing pathogen and scenario cards | lakeFS, then Prefect (sync) |
| `POST /model-runs` | Prefect (`prefect-server.default.svc.cluster.local:4200` in the cluster) |
| benchmarks, leaderboards, users, preview caches | MariaDB |

## Users and rights

Every user has a row in the table `users` of the database `benchmarks`: `email`, `name`,
`password_hash` (scrypt), `rights`, `active`. Users log in on `/login` or with
`POST /auth/token` (`username` = the email) and get a personal token for the current UTC day
(`<id>.<day>.<signature>`); changing the password or disabling the user makes it invalid at
once. The rights are listed in [Using the API](using-the-api.md#rights). Catalog reads and the
benchmark and leaderboard pages stay public.

Manage users in the pod:

```bash
kubectl -n default exec -it deploy/episerve-api-server -- python -m app.users add|list|passwd|rights|disable|enable
```

The table is created by hand; the database user needs SELECT, INSERT and UPDATE on it:

```sql
CREATE TABLE users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  name VARCHAR(255) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  rights VARCHAR(255) NOT NULL DEFAULT '',
  active TINYINT(1) NOT NULL DEFAULT 1,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) CHARSET utf8mb4;
```

## Password reset

`/login` links to `/forgot-password`: the user enters the email and gets a mail with a link
valid for one hour (the page always gives the same answer; one mail per address and minute).
`/reset-password?token=…` sets a new password of at least 10 characters. The link is signed
with the password hash, so it works once. Links use `PUBLIC_URL`.

## Mail

`app/mailer.py` (`send_mail(to, subject, text)`) sends through AgentMail (`AGENTMAIL_API_KEY`,
`AGENTMAIL_INBOX` = the sending inbox address). Without them nothing is sent and the call
returns `False`. To test it in the pod: `python -m app.mailer <to> <subject> <text>`.

## Login lock

`app/login_guard.py` limits failed logins (`/login` and `POST /auth/token`) per IP address and
per account: 20 failures per 15 minutes for one account from one IP address, 100 from one IP address in all, 30 for one account from anywhere. At the limit, further logins are refused for a while with `429` and `Retry-After`,
before any password is checked; the login page shows a message.

## Database migrations

The SQL files in `migrations/` are applied by hand by a database administrator, for example
`20261111_add_model_run_preview_cache.sql` before the forecast previews are used (see
[Input and forecast previews](forecast-preview.md#database-setup)). The server never changes the
schema itself.

## Known issues

- **CKAN plugins**: `CKAN__PLUGINS` hot-patches to `wsgi.py` persist across container restarts
  within the same pod; a `kubectl rollout restart` is needed to clear them.
- **WebSocket**: the web interface needs the `shared-gateway-websocket` HTTPListenerPolicy
  (applied through `episerve-k8s`).
