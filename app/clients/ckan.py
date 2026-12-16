import copy
import functools
import json
import threading
import time
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import requests
from episerve_specs import MODEL_CARD_SECTIONS
from app import card_releases
from app.config import settings


CACHE_SECONDS = 30
# the same time for browsers and proxies that read the public catalog lists
CATALOG_CACHE_CONTROL = f"public, max-age={CACHE_SECONDS}"
_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    """Forget the cached lists (for tests)."""
    with _cache_lock:
        _cache.clear()


def _cached(function):
    """Keep the result of a no-argument catalog list for CACHE_SECONDS, so that a burst of requests reads CKAN once.
    Every caller gets its own copy; failures are not cached."""
    @functools.wraps(function)
    def wrapper():
        now = time.monotonic()
        with _cache_lock:
            hit = _cache.get(function.__name__)
        if hit and now - hit[0] < CACHE_SECONDS:
            return copy.deepcopy(hit[1])
        value = function()
        with _cache_lock:
            _cache[function.__name__] = (now, copy.deepcopy(value))
        return value
    return wrapper


def _get(action: str, params: dict) -> dict:
    response = requests.get(
        f"{settings.ckan_url}/api/3/action/{action}",
        params=params,
        timeout=(5, 30),
    )
    response.raise_for_status()
    body = response.json()
    if not body.get("success"):
        raise RuntimeError(f"CKAN {action} failed: {body.get('error')}")
    return body["result"]


def _doip_url(qid: str) -> str:
    return f"{settings.doip_url.rstrip('/')}/doip/retrieve/{qid}"


def _group_packages(group: str) -> Iterator[dict]:
    """Read every package in a CKAN group using stable offset pagination."""
    start = 0
    while True:
        result = _get("package_search", {
            "fq": f"groups:{group}",
            "rows": 1000,
            "start": start,
            "sort": "score desc, metadata_modified desc, name asc",
        })
        batch = result.get("results", [])
        yield from batch
        start += len(batch)
        if not batch or start >= result.get("count", start):
            return


@_cached
def list_models() -> list[dict]:
    """Return all CKAN datasets in the type-model group."""
    models = []
    for pkg in _group_packages("type-model"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid          = extras.get("model_qid", "")
        docker_image = extras.get("docker_image", "")
        git_repo     = pkg.get("url", "") or (
            f"https://github.com/{docker_image[len('ghcr.io/'):]}"
            if docker_image.startswith("ghcr.io/") else ""
        )
        card = _model_card(extras)
        models.append({
            "qid":                  qid,
            "name":                 pkg.get("title", ""),
            "docker_image":         docker_image,
            "docker_tag":           extras.get("docker_tag", ""),
            "description":          pkg.get("notes", ""),
            "docker_image_created": extras.get("docker_image_created", ""),
            "doip_url":             _doip_url(qid) if qid else "",
            "git_repo":             git_repo,
            **card,
        })
    return models


def _json_extra(extras: dict, key: str):
    try:
        return json.loads(extras[key]) if extras.get(key) else None
    except (TypeError, json.JSONDecodeError):
        return None


def _model_card(extras: dict) -> dict:
    """The model card sections and their validation, from the extras the sync flow writes.

    A section the card does not have is None; ``card_valid`` is None when the model was
    never checked.
    """
    card = {section: _json_extra(extras, f"model_{section}") for section in MODEL_CARD_SECTIONS}
    if card["parameters"] is None and "model_parameters" in extras:
        # Keep a malformed declaration distinguishable from an absent section for run validation.
        card["parameters"] = extras["model_parameters"] if extras["model_parameters"] is not None else "null"
    validation = _json_extra(extras, "model_card_validation")
    valid = extras.get("model_card_valid")
    card["card_valid"] = {"true": True, "false": False}.get(valid)
    card["card_issues"] = validation.get("issues", []) if isinstance(validation, dict) else []
    return card


def _releases(value: str) -> list[dict]:
    """The published versions of a card from the extra ``card_releases``."""
    try:
        return card_releases.clean(json.loads(value))
    except ValueError:
        return []


def list_pathogen_cards() -> list[dict]:
    """Return the pathogen cards from CKAN (type-pathogen-card group), drafts included."""
    cards = []
    for pkg in _group_packages("type-pathogen-card"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid = extras.get("qid", "")
        card_url = next((r["url"] for r in pkg.get("resources", []) if r.get("name") == "pathogen-card.json"), "")
        count = extras.get("record_count", "")
        cards.append({
            "qid": qid,
            "name": pkg.get("title", ""),
            "description": pkg.get("notes", ""),
            "status": extras.get("card_status", ""),
            "card_version": extras.get("card_version", ""),
            "releases": _releases(extras.get("card_releases", "")),
            "unpublished_changes": extras.get("unpublished_changes") == "true",
            "species": extras.get("species", ""),
            "ncbi_taxon": extras.get("ncbi_taxon", ""),
            "subtypes": [s for s in extras.get("subtypes", "").split(",") if s],
            "parameters": [p for p in extras.get("parameters", "").split(",") if p],
            "record_count": int(count) if count.isdigit() else 0,
            "license": pkg.get("license_id") or "",
            "access": extras.get("access", ""),
            "card_valid": {"true": True, "false": False}.get(extras.get("pathogen_card_valid")),
            "last_modified": extras.get("modified", ""),
            # the lakeFS commit the catalog links to
            "version": parse_qs(urlsplit(card_url).query).get("version", [""])[0],
            "card_url": card_url,
            "doip_url": _doip_url(qid) if qid else "",
        })
    return cards


def list_publications() -> list[dict]:
    """Return the publications from CKAN (type-publication group)."""
    publications = []
    for pkg in _group_packages("type-publication"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid = extras.get("qid", "")
        record_url = next((r["url"] for r in pkg.get("resources", []) if r.get("name") == "fdo.json"), "")
        year = extras.get("year", "")
        publications.append({
            "qid": qid,
            "title": pkg.get("title", ""),
            "authors": [a for a in extras.get("authors", "").split("; ") if a],
            "year": int(year) if year.isdigit() else None,
            "publication_type": extras.get("publication_type", ""),
            "venue": extras.get("venue", ""),
            "doi": extras.get("doi", ""),
            "keywords": [k for k in extras.get("keywords", "").split(",") if k],
            "record_version": extras.get("record_version", ""),
            "license": pkg.get("license_id") or "",
            "access": extras.get("access", ""),
            "valid": {"true": True, "false": False}.get(extras.get("publication_valid")),
            "last_modified": extras.get("modified", ""),
            # the lakeFS commit the catalog links to
            "version": extras.get("lakefs_commit", ""),
            "record_url": record_url,
            "doip_url": _doip_url(qid) if qid else "",
        })
    return publications


def list_scenario_cards() -> list[dict]:
    """Return the scenario cards from CKAN (type-scenario-card group), drafts included."""
    cards = []
    for pkg in _group_packages("type-scenario-card"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid = extras.get("qid", "")
        card_url = next((r["url"] for r in pkg.get("resources", []) if r.get("name") == "scenario-card.json"), "")
        population = extras.get("population", "")
        groups = extras.get("age_groups", "")
        cards.append({
            "qid": qid,
            "name": pkg.get("title", ""),
            "description": pkg.get("notes", ""),
            "status": extras.get("card_status", ""),
            "card_version": extras.get("card_version", ""),
            "releases": _releases(extras.get("card_releases", "")),
            "unpublished_changes": extras.get("unpublished_changes") == "true",
            "scenario_id": extras.get("scenario_id", ""),
            "start_date": extras.get("start_date", ""),
            "data_cutoff": extras.get("data_cutoff", ""),
            "purpose": extras.get("purpose", ""),
            "location": extras.get("location", ""),
            "pathogen": extras.get("pathogen", ""),
            "pathogen_card_qid": extras.get("pathogen_card_qid", ""),
            "pathogen_card_commit": extras.get("pathogen_card_commit", ""),
            "subtype": extras.get("subtype", ""),
            "parameters": [p for p in extras.get("parameters", "").split(",") if p],
            "population": int(population) if population.isdigit() else None,
            "age_groups": int(groups) if groups.isdigit() else 0,
            "initial_states": [s for s in extras.get("initial_states", "").split(",") if s],
            "license": pkg.get("license_id") or "",
            "access": extras.get("access", ""),
            "card_valid": {"true": True, "false": False}.get(extras.get("scenario_card_valid")),
            "last_modified": extras.get("modified", ""),
            # the lakeFS commit the catalog links to
            "version": parse_qs(urlsplit(card_url).query).get("version", [""])[0],
            "card_url": card_url,
            "doip_url": _doip_url(qid) if qid else "",
        })
    return cards


@_cached
def list_processed_datasets() -> list[dict]:
    """Return processed datasets from CKAN (type-raw-data group)."""
    datasets = []
    for pkg in _group_packages("type-raw-data"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid = extras.get("qid", "")
        components = [
            {"name": r["name"], "url": r["url"]}
            for r in pkg.get("resources", [])
            if r.get("format", "").upper() == "PARQUET"
        ]
        data_path = components[0]["url"] if components else ""
        datasets.append({
            "qid": qid,
            "name": pkg.get("title", ""),
            "description": pkg.get("notes", ""),
            "source_url": pkg.get("url", ""),
            "data_path": data_path,
            "last_modified": extras.get("modified", ""),
            "metadata_created": pkg.get("metadata_created", ""),
            "doip_url": _doip_url(qid) if qid else "",
            "components": components,
            "additional_type": extras.get("additional_type", ""),
            "access": extras.get("access", ""),
        })
    return datasets


@_cached
def list_model_runs() -> list[dict]:
    """Return model runs from CKAN (type-model-run group)."""
    runs = []
    for pkg in _group_packages("type-model-run"):
        extras = {e["key"]: e["value"] for e in pkg.get("extras", [])}
        qid = extras.get("qid", "")
        input_files  = [r["url"] for r in pkg.get("resources", []) if r.get("description") == "Input file"]
        output_files = [r["url"] for r in pkg.get("resources", []) if r.get("description") == "Output file"]
        predictions_resource_id = next(
            (r.get("id", "") for r in pkg.get("resources", []) if r.get("name") == "predictions.tsv"), ""
        )
        raw_qids = extras.get("input_dataset_qids", "")
        try:
            input_dataset_qids = json.loads(raw_qids) if raw_qids else []
        except Exception:
            input_dataset_qids = []
        raw_sources = extras.get("input_sources", "")
        try:
            input_sources = json.loads(raw_sources) if raw_sources else []
        except Exception:
            input_sources = []
        raw_sql = extras.get("data_transformation_sql", "")
        try:
            data_transformation_sql = json.loads(raw_sql) if raw_sql else []
        except Exception:
            data_transformation_sql = []
        runs.append({
            "model_image":         extras.get("model_image") or extras.get("docker_image", ""),
            "model_digest":        extras.get("model_digest") or None,
            "model_source_revision": extras.get("model_source_revision") or None,
            "run_id":              qid,
            "qid":                 qid,
            "model_name":          extras.get("model", ""),
            "docker_tag":          extras.get("docker_tag", ""),
            "status":              extras.get("status", ""),
            "run_timestamp":       extras.get("run_timestamp", ""),
            "computation_time":    extras.get("computation_time", ""),
            "executed_by":          extras.get("executed_by", ""),
            "input_files":             input_files,
            "output_files":            output_files,
            "predictions_resource_id": predictions_resource_id,
            "input_dataset_qids":      input_dataset_qids,
            "input_sources":           input_sources,
            "data_transformation_sql": data_transformation_sql,
            "doip_url":                _doip_url(qid) if qid else "",
        })
    return runs


def get_datastore_records(resource_id: str, page_size: int = 1000) -> list[dict]:
    """Return every row of a DataStore resource.

    Args:
        resource_id: CKAN resource id with an active DataStore table.
        page_size: Rows requested per call.

    Returns:
        Row dicts without CKAN's internal ``_id`` field.
    """
    rows: list[dict] = []
    offset = 0
    while True:
        result = _get("datastore_search", {"resource_id": resource_id, "limit": page_size, "offset": offset})
        batch = result.get("records", [])
        rows.extend({k: v for k, v in record.items() if k != "_id"} for record in batch)
        if len(batch) < page_size:
            return rows
        offset += page_size


def entry_kind(qid: str) -> str | None:
    """``dataset_type`` of the catalog entry with this QID, or None when there is none (or it has no type)."""
    found = _get("package_search", {"q": f"extras_qid:{qid.upper()}", "rows": 1})["results"]
    if not found:
        return None
    return {e.get("key"): e.get("value") for e in (found[0].get("extras") or [])}.get("dataset_type") or None


def citing_entries(qid: str) -> list[dict]:
    """The catalog entries that cite a publication, from its ``cited_by`` extra: ``[{"qid", "title"}]``.

    Raises whatever the catalog raises when it cannot be read.
    """
    found = _get("package_search", {"q": f"extras_qid:{qid.upper()}", "rows": 1})["results"]
    extras = {e.get("key"): e.get("value") for e in (found[0].get("extras") or [])} if found else {}
    qids = [q.strip().upper() for q in (extras.get("cited_by") or "").split(",") if q.strip()]
    if not qids:
        return []
    entries = _get("package_search", {"q": "extras_qid:(" + " OR ".join(qids) + ")", "rows": 100})["results"]
    titles = {}
    for entry in entries:
        values = {e.get("key"): e.get("value") for e in (entry.get("extras") or [])}
        titles[(values.get("qid") or "").upper()] = entry.get("title") or ""
    return [{"qid": q, "title": titles.get(q, "")} for q in qids]
