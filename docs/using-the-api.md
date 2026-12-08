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
| `benchmarks` | drafts and every change of benchmarks and leaderboard entries |
| `pathogen-cards` | creating and changing pathogen cards, and their history |
| `scenario-cards` | creating, changing and publishing scenario cards, and their history |
| `blackboard` | the AI blackboard page |
| `admin` | everything |

The [API reference](api-reference.md) shows which right each endpoint needs.

## Errors

| Code | Meaning |
|---|---|
| `401` | no token, or it is invalid or expired |
| `403` | the user lacks the right |
| `404` | unknown object, or a draft read without a token |
| `409` | conflict, e.g. changing something that is no longer a draft, or that someone else changed |
| `413` | request body too large |
| `422` | invalid input, or a change that the rules refuse; the reason is in `detail` |
| `429` | too many failed logins |
| `502` | a backend (CKAN, lakeFS, DOIP, Prefect, the database) failed |

`detail` in the answer says what went wrong.
