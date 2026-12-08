"""Write docs/api-reference.md from the routes of the app.

One table per tag: method, path, what the endpoint needs (nothing, a login or a right) and the
first paragraph of its description. The rights are read from the ``require_right`` dependencies,
which the OpenAPI description does not show. The documentation workflow runs this before
``zensical build``; run it yourself before ``zensical serve``. The generated file is not committed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "api-reference.md"
INTRO = """# API reference

Every endpoint of the API server, generated from the code on every build of the documentation.
The request and answer of each endpoint, with a form to try it, are in the interactive
documentation at <https://api.episerve.zib.de/docs>; the machine-readable description is
<https://api.episerve.zib.de/openapi.json>.

**Needs**: *open* = no login; *login* = any logged-in user; a right such as `benchmarks` = a
user with that right (`admin` includes every right); *login optional* = more is shown with a
login. See [Users and rights](operations.md#users-and-rights).
"""
ORDER = ["datasets", "models", "model-runs", "benchmarks", "pathogen cards", "scenario cards", "specs", "lineage", "auth"]


def _app():
    os.environ.setdefault("ALLOW_INSECURE_DEFAULT_SECRETS", "1")   # importing app.main checks the secrets
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.main import app
    return app


def _needs(dependant, rights: tuple[str, ...]) -> str:
    """What the dependencies of a route require."""
    found = set()

    def walk(dep):
        call = dep.call
        for cell in getattr(call, "__closure__", None) or ():
            if isinstance(cell.cell_contents, str) and cell.cell_contents in rights:
                found.add(cell.cell_contents)
        name = getattr(call, "__name__", "")
        if name == "require_auth":
            found.add("login")
        elif name == "optional_user":
            found.add("login optional")
        for sub in dep.dependencies:
            walk(sub)

    walk(dependant)
    named = sorted(found - {"login", "login optional"})
    if named:
        return ", ".join(f"`{r}`" for r in named)
    if "login" in found:
        return "login"
    if "login optional" in found:
        return "login optional"
    return "open"


def _summary(operation: dict) -> str:
    text = (operation.get("description") or operation.get("summary") or "").strip()
    first = text.split("\n\n")[0]
    return " ".join(first.split()).replace("|", "\\|").replace("``", "`")


def _routes(routes):
    """Every APIRoute, also those inside included routers (FastAPI wraps them)."""
    from fastapi.routing import APIRoute
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _routes(inner.routes)


def render() -> str:
    app = _app()
    from app.users import RIGHTS
    needs = {}
    for route in _routes(app.routes):
        for method in route.methods:
            needs[(method.upper(), route.path)] = _needs(route.dependant, RIGHTS)
    groups: dict[str, list[str]] = {}
    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            tag = (operation.get("tags") or ["other"])[0]
            need = needs.get((method.upper(), path)) or ("login" if operation.get("security") else "open")
            groups.setdefault(tag, []).append(f"| `{method.upper()}` | `{path}` | {need} | {_summary(operation)} |")
    out = [INTRO]
    for tag in sorted(groups, key=lambda t: (ORDER.index(t) if t in ORDER else len(ORDER), t)):
        out += [f"## {tag[:1].upper()}{tag[1:]}", "", "| Method | Path | Needs | What it does |",
                "|---|---|---|---|", *groups[tag], ""]
    return "\n".join(out)


if __name__ == "__main__":
    PAGE.write_text(render(), encoding="utf-8")
    print(f"wrote {PAGE.relative_to(ROOT)}")
