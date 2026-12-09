# Using the API

The API answers JSON. Reading the catalog, the leaderboards and the pathogen and scenario cards needs no
login. Starting runs and changing benchmarks, pathogen or scenario cards needs a token of a user with the
right for it.

```bash
API=https://api.episerve.zib.de
curl -s $API/health                       # {"status": "ok"}
curl -s $API/datasets | jq '.[0]'
curl -s "$API/pathogen-cards?status=all"
```

Every endpoint is listed in the [API reference](api-reference.md). The request and answer
formats, with a form to try each endpoint, are in the interactive documentation at
<https://api.episerve.zib.de/docs>.

## Log in

A token is valid for the current UTC day:

```bash
TOKEN=$(curl -s -X POST $API/auth/token -H 'Content-Type: application/json' \
  -d '{"username": "<email>", "password": "<password>"}' | jq -r .token)
curl -s $API/auth/status -H "Authorization: Bearer $TOKEN"     # when it expires
```

Send it as `Authorization: Bearer <token>`. Changing the password or disabling the user makes
the token invalid at once. The [EPISERVE client](https://the-episerve-consortium.github.io/episerve_client/)
does this with `episerve login`.

After too many failed logins, further logins are refused with `429` for a while (see
[Login lock](operations.md#login-lock)).

## Rights

Each user has rights, one per feature:

| Right | Allows |
|---|---|
| `runs` | starting model runs (`POST /model-runs`, the run pages) |
| `benchmarks` | drafts and changes of benchmarks; changing or retiring one is for its creator or an admin, and adding or removing leaderboard entries for admins |
| `pathogen-cards` | creating and changing pathogen cards, and their history |
| `scenario-cards` | creating, changing and publishing scenario cards, and their history |
| `blackboard` | the AI blackboard page |
| `admin` | everything |

The [API reference](api-reference.md) shows which right each endpoint needs.

## Errors

| Code | Meaning |
|---|---|
| `401` | no token, or it is invalid or expired |
| `403` | the user lacks the right, or is not the creator of the benchmark they change |
| `404` | unknown object, or a draft read without a token |
| `409` | conflict, e.g. changing something that is no longer a draft, or that someone else changed |
| `413` | request body larger than 4 MiB |
| `422` | invalid input, or a change that the rules refuse; the reason is in `detail` |
| `429` | too many failed logins, or too many requests from one address |
| `502` | a backend (CKAN, lakeFS, DOIP, Prefect, the database) failed |

`detail` in the answer says what went wrong.

## Limits and headers

- Request bodies are limited to 4 MiB (`413`), checked before the body is read. A pathogen or
  scenario card larger than 3 MiB, or more than 500 records in one request, is refused with `422`.
- The lists of models, datasets and model runs come from a catalog read that is cached for
  30 seconds, so a new catalog entry can take that long to show up. The finished answers are kept for the same time, and carry
  `Cache-Control: public, max-age=30`.
- `GET /lineage/events` keeps the events of an object (and version) for 30 seconds too, up to 256
  objects, so a burst of requests builds them once. Errors and unknown objects are not kept.
- The data routes (`/datasets`, `/models`, `/model-runs`, `/benchmarks`, `/lineage`, the card routes,
  `/schemas`, `/validate`) allow a client address 10 requests per second with a burst of 30; beyond
  that the answer is `429` with `Retry-After`. The count is per server process.
- Errors of a backend (CKAN, DOIP, lakeFS, Prefect) say only which one failed (`502`); the cause is in
  the server log.
- How to report a vulnerability: `/.well-known/security.txt`.
- `HEAD` works like `GET` without a body. Responses carry `Strict-Transport-Security`,
  `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` and a
  `Content-Security-Policy` with `base-uri`, `object-src` and `form-action` (no script rules: NiceGUI needs
  inline scripts); the session cookie of the web
  UI is `Secure` (set `SESSION_COOKIE_SECURE=0` to run a local server over plain HTTP).
