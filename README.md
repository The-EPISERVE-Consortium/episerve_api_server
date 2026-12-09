# episerve_api_server

REST API and web interface of the EPISERVE epidemiological surveillance platform (FastAPI and
NiceGUI): find datasets, models and model runs, start runs, compare models on benchmarks, and
read and maintain pathogen cards, scenario cards and publications.

**Documentation: <https://the-episerve-consortium.github.io/episerve_api_server/>**

| | |
|---|---|
| Production | <https://api.episerve.zib.de> |
| Interactive API documentation | <https://api.episerve.zib.de/docs> |
| Command line client | [episerve_client](https://github.com/The-EPISERVE-Consortium/episerve_client) |

## Try it

```bash
curl -s https://api.episerve.zib.de/health
curl -s https://api.episerve.zib.de/datasets | jq '.[0]'
```

Reading needs no login; starting runs and changing benchmarks, pathogen cards, scenario cards or publications needs a token
(see [Using the API](https://the-episerve-consortium.github.io/episerve_api_server/using-the-api/)).

## Run it locally

```bash
cp .env.example .env        # fill in PREFECT_API_URL at minimum
./run_local.sh              # creates the venv, pulls the secrets from Kubernetes, starts on :8000
.venv/bin/python -m pytest tests/ -q
```

Details, the configuration and the deployment:
[Running locally](https://the-episerve-consortium.github.io/episerve_api_server/development/) and
[Operations](https://the-episerve-consortium.github.io/episerve_api_server/operations/).
