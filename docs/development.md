# Running locally

## Start the server

```bash
cp .env.example .env        # fill in PREFECT_API_URL at minimum
./run_local.sh              # creates the venv, pulls the secrets from Kubernetes, starts the server
```

The server starts at <http://localhost:8000> (another port: `PORT=8009 ./run_local.sh`).
`run_local.sh` reads `.env` for the settings that are not secret and, if `kubectl` is
available, the lakeFS, CKAN and database credentials from the cluster. Without `kubectl`, set
`LAKEFS_ACCESS_KEY`, `LAKEFS_SECRET_KEY`, `CKAN_API_TOKEN` and `BLACKBOARD_PASSWORD` yourself.
All settings are listed in [Operations](operations.md#configuration).

**Prefect**: set `PREFECT_API_URL` to either

- `https://prefect.episerve.zib.de/api` (external), or
- `http://localhost:4200/api` after `kubectl port-forward svc/prefect-server 4200:4200`.

!!! note
    If `http_proxy` is set in your environment, prefix `curl` commands with
    `no_proxy=localhost,127.0.0.1`.

## The Python of the virtualenv

The local virtualenv must use a Python whose OpenSSL and libffi modules work on the current
host. `run_local.sh` checks those imports before installing dependencies or loading secrets.
When creating a new virtualenv, select an interpreter with
`PYTHON_BIN=/path/to/python3 ./run_local.sh`; this does not replace an existing virtualenv.

If an older pyenv interpreter fails with missing `libssl.so.1.1` or `libffi.so.7`, rebuild the
virtualenv with a working Python instead of adding compatibility libraries to
`LD_LIBRARY_PATH`. For example, with `uv` installed:

```bash
/usr/bin/python3 -c 'import ssl, ctypes; print(ssl.OPENSSL_VERSION)'
# Deactivate first if the old virtualenv is active, then keep it for rollback.
EPISERVE_VENV_BACKUP=$(mktemp -d /tmp/episerve-venv-backup.XXXXXX)
mv .venv "$EPISERVE_VENV_BACKUP/.venv"
uv venv --python /usr/bin/python3 --seed .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest tests/ -q
```

Use another working Python path if the system interpreter is unavailable or does not pass the
import check. Remove the temporary backup after verifying the replacement. This changes only
local development; the Docker image and CI select their own Python versions.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

The tests cover the API, the pathogen card rules, previews, SQL validation, secrets,
benchmarks, the leaderboard and the run workflow, with in-memory fakes for the backends; no
network is needed. `tests/conftest.py` sets `ALLOW_INSECURE_DEFAULT_SECRETS=1` so that the app
can be imported.

## Deployment

A push to `main` runs the workflow `publish.yml`: it builds the Docker image, runs the tests
and publishes the image `ghcr.io/the-episerve-consortium/episerve-api-server`. The deployment
`episerve-api-server` in the cluster (managed in `episerve-k8s`) runs it with one replica; to
take a new image, restart it:

```bash
kubectl -n default rollout restart deployment/episerve-api-server
```

## Documentation

This site is built with [Zensical](https://zensical.org) from the folder `docs/` and the
settings in `zensical.toml`. The workflow `docs.yml` publishes it on GitHub Pages on every push
to `main`.

```bash
.venv/bin/pip install -r requirements-docs.txt
.venv/bin/python scripts/gen_api_reference.py     # writes docs/api-reference.md
.venv/bin/zensical serve -a localhost:8001        # the server itself uses port 8000
.venv/bin/zensical build --clean --strict         # what the workflow runs
```

The [API reference](api-reference.md) is generated from the routes by
`scripts/gen_api_reference.py`; the generated page is not committed. To change a line, change
the endpoint's docstring; the rights come from its `require_right` dependency.

The look follows the [EPISERVE website](https://episerve.zib.de/). The colours and shapes are
in `docs/stylesheets/episerve.css`; `docs/assets/` holds the favicon, the wordmark (the letters
outlined from Inter Bold) and the Inter fonts (SIL Open Font License, `fonts/OFL.txt`). The site
loads nothing from other servers, not even fonts from Google (`font = false`). The same files are
in the documentation of `episerve_client`; when you change one, copy it to the other. Zensical is pinned
in `requirements-docs.txt`, because the stylesheet also styles some of the theme's own classes:
after raising the version, check the look before pushing.
