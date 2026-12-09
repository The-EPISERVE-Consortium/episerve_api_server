"""The benchmark designer page: database reads on load, CKAN only when the designer opens."""

from datetime import date

from nicegui import ui

from app.benchmarks.actions import CheckReport
from app.benchmarks.errors import NotFound
from app.ui import benchmarks_page
from tests.ui_harness import button, click, labels, render

COMMIT = "0123456789abcdef" * 4
FINAL = {
    "id": 5, "name": "Flu 2022", "dataset_qid": "Q1", "target_column": "v", "date_column": "datum",
    "filters": '[["region", "DE"]]', "history_start": None, "history_end": None,
    "test_start": date(2022, 1, 1), "test_end": date(2022, 1, 31), "entry_count": 3, "data_commit": COMMIT,
}
DRAFT = {
    "id": 7, "name": "Draft A", "description": "d", "dataset_qid": "Q1", "target_column": "v",
    "date_column": "datum", "filters": None, "history_start": None,
    "history_end": None, "test_start": date(2022, 2, 1), "test_end": date(2022, 2, 28),
    "input_filename": "input.parquet", "entry_count": 0, "data_commit": None,
}
DATASETS = [{"qid": "Q1", "name": "Wastewater"}]


best_log: list = []


def default_best(ids):
    best_log.append(ids)
    return {5: {"model_name": "timesfm", "metric": "interval_score", "value": 4.5}} if 5 in ids else {}


def _render(monkeypatch, *, finals=(FINAL,), drafts=(DRAFT,), logged_in=False, after=None, draft_log=None, best=None):
    def list_drafts():
        if draft_log is not None:
            draft_log.append(1)
        return list(drafts)

    def setup():
        monkeypatch.setattr(benchmarks_page.bactions, "list_final", lambda: list(finals))
        monkeypatch.setattr(benchmarks_page.bactions, "list_drafts", list_drafts)
        monkeypatch.setattr(benchmarks_page.lboard_actions, "best_entries", best or default_best)

    return render(monkeypatch, benchmarks_page, "/ui/benchmarks", logged_in=logged_in, setup=setup, after=after)


def _retire_buttons(find):
    return [b for b in find(ui.button) if b.props.get("label") == "Retire"]


def _inputs(find):
    return {i.props.get("label"): i for i in find(ui.input)}


def _notes(monkeypatch):
    notes = []
    monkeypatch.setattr(benchmarks_page.ui, "notify", lambda message, **kw: notes.append((message, kw)))
    return notes


def _datasets(monkeypatch):
    monkeypatch.setattr(benchmarks_page.ckan_client, "list_processed_datasets", lambda: DATASETS)


def _fill(find, **extra):
    inputs = _inputs(find)
    values = {"Name": "Flu", "Target column": "v", "Test start (C)": "2022-01-01", "Test end (D)": "2022-01-31"}
    for label, value in {**values, **extra}.items():
        inputs[label].value = value


def _report(**kw):
    base = dict(ok=True, data_commit=COMMIT, truth_points=5, history_end=date(2021, 12, 31),
                prediction_length=5, frequency_days=7)
    return CheckReport(**{**base, **kw})


def test_page_lists_final_benchmarks_from_the_database_only(monkeypatch):
    """Show compact benchmark facts and links without external data calls.

    Args:
        monkeypatch: Fixture replacing database and catalog dependencies.
    """
    out = _render(monkeypatch)
    assert out["status"] == 200
    text = out["labels"]
    assert any(link.text == "Flu 2022" for link in out["find"](ui.link))
    assert "Showing 1 benchmark" in text
    assert "01 Jan 2022 – 31 Jan 2022" in text
    assert "Input: First available date – Last date before the test start" in text
    assert "timesfm" in text and "Interval score 4.50" in text
    assert COMMIT not in " ".join(text)
    hrefs = {e.text: e.props.get("href") for e in out["find"](ui.link) if "/ui/benchmarks/5" in (e.props.get("href") or "")}
    assert hrefs == {"Flu 2022": "/ui/benchmarks/5", "Leaderboard →": "/ui/benchmarks/5?tab=leaderboard"}


def test_catalog_search_sort_and_pagination_keep_direct_leaderboard_links(monkeypatch):
    """Filter and order records across pages without hiding their primary action.

    Args:
        monkeypatch: Fixture replacing the catalog's database dependencies.
    """
    finals = [{**FINAL, "id": i, "name": f"Benchmark {i:02}", "finalized_at": f"2026-10-{i:02}",
               "description": "Needle in wastewater" if i in (1, 6, 11) else "Other forecast"}
              for i in range(1, 13)]

    def names(find):
        """Collect titles from the currently rendered catalog page.

        Args:
            find: Harness element lookup helper.

        Returns:
            Visible benchmark titles in their rendered order.
        """
        return [link.text for link in find(ui.link) if "epi-benchmark-catalog-title" in link.classes]

    async def scenario(out, client, find, drain):
        """Exercise page movement, filtering, sorting, and the all-records option.

        Args:
            out: Mutable harness result.
            client: Browser client receiving simulated control events.
            find: Harness element lookup helper.
            drain: Helper completing refresh callbacks.
        """
        assert names(find) == [f"Benchmark {i:02}" for i in range(12, 2, -1)]
        next_page = next(b for b in find(ui.button) if b.props.get("aria-label") == "Next page")
        await click(next_page, client)
        await drain()
        assert names(find) == ["Benchmark 02", "Benchmark 01"]
        search = next(i for i in find(ui.input) if i.props.get("placeholder") == "Search by name or description…")
        search.value = "  NEEDLE  "
        await drain()
        assert names(find) == ["Benchmark 11", "Benchmark 06", "Benchmark 01"]
        sort = next(s for s in find(ui.select) if isinstance(s.options, list))
        sort.value = "Name A–Z"
        await drain()
        assert names(find) == ["Benchmark 01", "Benchmark 06", "Benchmark 11"]
        assert len([link for link in find(ui.link) if link.text == "Leaderboard →"]) == 3
        search.value = "no matching benchmark"
        await drain()
        assert "No benchmarks match your search." in labels(find)
        search.value = ""
        await drain()
        page_size = next(s for s in find(ui.select) if isinstance(s.options, dict))
        page_size.value = 0
        await drain()
        assert len(names(find)) == 12
        assert "1–12 of 12" in labels(find)

    _render(monkeypatch, finals=finals, after=scenario)


def test_anonymous_users_see_no_management_controls(monkeypatch):
    log = []
    out = _render(monkeypatch, draft_log=log)
    shown = {b.props.get("label") for b in out["find"](ui.button)}
    assert not shown & {"New benchmark", "Edit", "Copy as draft", "Retire"}
    assert "Drafts" not in out["labels"] and "Draft A" not in out["labels"]
    assert log == []


def test_designer_saves_a_new_draft_with_parsed_fields(monkeypatch):
    created = []
    monkeypatch.setattr(benchmarks_page.bactions, "create_draft", lambda **kw: created.append(kw) or 9)

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "New benchmark"), client)
        select = next(e for e in find(ui.select) if e.props.get("label") == "Dataset")
        assert list(select.options.values()) == ["Wastewater (Q1)"]
        _fill(find, **{"History start (optional)": "2021-06-01"})
        await click(button(find, "Save"), client)
        await drain()

    _render(monkeypatch, logged_in=True, after=scenario)
    assert created == [dict(
        name="Flu", description=None, dataset_qid="Q1", target_column="v", date_column="datum",
        test_start=date(2022, 1, 1), test_end=date(2022, 1, 31), filters=(),
        history_start=date(2021, 6, 1), history_end=None, input_filename="input.parquet", covariates=[], created_by=1)]   # the logged-in user


def test_designer_rejects_bad_dates_without_calling_the_action(monkeypatch):
    called = []
    monkeypatch.setattr(benchmarks_page.bactions, "create_draft", lambda **kw: called.append(kw) or 9)
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: called.append("check"))

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "New benchmark"), client)
        _fill(find, **{"Test start (C)": "not-a-date"})
        await click(button(find, "Save"), client)
        await drain()
        out["bad"] = labels(find)
        _fill(find, **{"Test start (C)": "2022-01-01", "History end (blank = last date before C)": "31.12.2021"})
        await click(button(find, "Check against data"), client)
        await drain()
        out["bad2"] = labels(find)

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert called == []
    assert "Enter test start as YYYY-MM-DD." in out["bad"]
    assert "Enter history end as YYYY-MM-DD." in out["bad2"]


def test_check_shows_problems_warnings_and_the_generated_sql(monkeypatch):
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)
    reports = [_report(ok=False, problems=["column v is missing"], warnings=["uneven dates"]),
               _report()]
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: reports.pop(0))

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        await click(button(find, "Check against data"), client)
        await drain()
        out["first"] = labels(find)
        out["red"] = [e.text for e in find(ui.label) if "text-red-600" in e.classes]
        out["orange"] = [e.text for e in find(ui.label) if "text-orange-600" in e.classes]
        out["finalize_disabled_1"] = not button(find, "Finalize").enabled
        await click(button(find, "Check against data"), client)
        await drain()
        out["second"] = labels(find)

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert "column v is missing" in out["red"] and "uneven dates" in out["orange"]
    assert out["finalize_disabled_1"] is True
    second = out["second"]
    assert f"Data commit: {COMMIT}" in second and "Observations in the test window: 5" in second
    assert "Forecast length: 5 steps every 7 days" in second


def test_finalize_is_disabled_until_a_successful_check_and_confirms_with_the_commit(monkeypatch):
    done = []
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: _report())
    monkeypatch.setattr(benchmarks_page.bactions, "finalize", lambda i, expected_commit=None, by=None: done.append((i, expected_commit)))
    navigated = []
    monkeypatch.setattr(benchmarks_page.ui.navigate, "to", lambda url: navigated.append(url))

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        out["before"] = button(find, "Finalize").enabled
        await click(button(find, "Check against data"), client)
        await drain()
        out["after"] = button(find, "Finalize").enabled
        _inputs(find)["Name"].value = "changed"        # editing invalidates the check
        out["edited"] = button(find, "Finalize").enabled
        await click(button(find, "Check against data"), client)
        await drain()
        await click(button(find, "Finalize"), client)
        out["confirm"] = labels(find)
        assert done == []
        await click(button(find, "Freeze benchmark"), client)
        await drain()

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert (out["before"], out["after"], out["edited"]) == (False, True, False)
    assert (f"Freeze this benchmark? It will be pinned to data commit {COMMIT[:12]} "
            "(the commit just checked) and can no longer be changed." in out["confirm"])
    assert done == [(7, COMMIT)] and navigated == ["/ui/benchmarks"]


def test_finalize_and_retire_and_copy_call_the_actions_and_recheck_the_login(monkeypatch):
    calls = []
    after_expiry = []
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: _report())
    monkeypatch.setattr(benchmarks_page.bactions, "finalize", lambda i, expected_commit=None, by=None: calls.append(("finalize", i)))
    monkeypatch.setattr(benchmarks_page.bactions, "retire", lambda i, by: calls.append(("retire", i)))
    monkeypatch.setattr(benchmarks_page.bactions, "copy_as_draft", lambda i, created_by=None: calls.append(("copy", i, created_by)) or 11)
    notes = _notes(monkeypatch)
    monkeypatch.setattr(benchmarks_page.ui.navigate, "to", lambda url: None)
    monkeypatch.setattr(benchmarks_page.ui.navigate, "reload", lambda: None)

    def expire():
        monkeypatch.setattr(benchmarks_page, "_is_logged_in", lambda: False)
        monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: after_expiry.append("update"))
        monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: after_expiry.append("check"))
        monkeypatch.setattr(benchmarks_page.bactions, "create_draft", lambda **kw: after_expiry.append("create"))

    def expired_note():
        assert notes and notes[-1][1]["type"] == "warning" and "expired" in notes[-1][0]
        notes.clear()

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        # copy and retire work while logged in
        await click(button(find, "Copy as draft"), client)
        await drain()
        await click(_retire_buttons(find)[-1], client)           # the final benchmark's (drafts come first)
        await click(button(find, "Retire benchmark"), client)
        await drain()
        assert calls == [("copy", 5, 1), ("retire", 5)]
        # finalize works, then fails the re-check once the login expires
        await click(button(find, "Edit"), client)
        await click(button(find, "Check against data"), client)
        await drain()
        await click(button(find, "Finalize"), client)
        expire_after_open = button(find, "Freeze benchmark")
        expire()
        await click(expire_after_open, client)
        await drain()
        expired_note()
        for label in ("Finalize", "Save", "Check against data", "Edit", "New benchmark", "Copy as draft", "Retire",
                      "Retire benchmark"):
            btn = button(find, label)
            if btn is not None:
                await click(btn, client)
                await drain()
                expired_note()

    _render(monkeypatch, logged_in=True, after=scenario)
    assert calls == [("copy", 5, 1), ("retire", 5)] and after_expiry == []


def test_domain_errors_show_their_message_and_unexpected_ones_are_generic_and_logged(monkeypatch, caplog):
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: (_ for _ in ()).throw(NotFound("gone")))

    def boom(i):
        raise RuntimeError("Can't connect to MySQL server on 'db.internal'")

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        await click(button(find, "Check against data"), client)
        await drain()
        out["domain"] = labels(find)
        monkeypatch.setattr(benchmarks_page.bactions, "check", boom)
        await click(button(find, "Check against data"), client)
        await drain()
        out["generic"] = labels(find)

    with caplog.at_level("ERROR"):
        out = _render(monkeypatch, logged_in=True, after=scenario)
    assert "gone" in out["domain"]
    assert "Could not check the benchmark." in out["generic"]
    assert not any("db.internal" in t for t in out["generic"])
    assert any("db.internal" in (r.exc_text or "") for r in caplog.records)


def test_database_error_on_load_shows_a_generic_label_and_logs(monkeypatch, caplog):
    def boom():
        raise RuntimeError("db down")

    with caplog.at_level("ERROR"):
        out = render(monkeypatch, benchmarks_page, "/ui/benchmarks",
                     setup=lambda: monkeypatch.setattr(benchmarks_page.bactions, "list_final", boom))
    assert out["status"] == 200
    assert "Could not load benchmarks." in out["text"] and "db down" not in out["text"]
    assert any("db down" in (r.exc_text or "") for r in caplog.records)


def _io_hook(monkeypatch, hook):
    """Make run.io_bound run the function inline, then call ``hook`` (simulates edits during the call)."""
    async def io_bound(fn, *args, **kw):
        result = fn(*args, **kw)
        hook()
        return result

    monkeypatch.setattr(benchmarks_page.run, "io_bound", io_bound)


def test_an_edit_during_a_pending_check_keeps_finalize_disabled(monkeypatch):
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: _report())

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        calls = {"n": 0}

        def edit_on_check_result():
            calls["n"] += 1
            if calls["n"] == 2:                      # save is call 1, check is call 2
                _inputs(find)["Name"].value = "edited meanwhile"

        _io_hook(monkeypatch, edit_on_check_result)
        await click(button(find, "Check against data"), client)
        await drain()
        out["enabled"] = button(find, "Finalize").enabled
        out["labels"] = labels(find)

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert out["enabled"] is False
    assert "The form changed during the check; check again." in out["labels"]
    assert f"Data commit: {COMMIT}" not in out["labels"]


def test_a_draft_can_be_retired_after_a_confirmation_and_the_login_is_rechecked(monkeypatch):
    calls = []
    monkeypatch.setattr(benchmarks_page.bactions, "retire", lambda i, by: calls.append(i))
    monkeypatch.setattr(benchmarks_page.ui.navigate, "reload", lambda: None)
    notes = _notes(monkeypatch)

    async def scenario(out, client, find, drain):
        draft_retire = _retire_buttons(find)[0]                  # drafts are listed before final benchmarks
        await click(draft_retire, client)
        await drain()
        out["confirm_text"] = labels(find)
        assert calls == []
        monkeypatch.setattr(benchmarks_page, "_is_logged_in", lambda: False)
        await click(button(find, "Retire draft"), client)
        await drain()
        out["blocked"] = list(calls)
        monkeypatch.setattr(benchmarks_page, "_is_logged_in", lambda: True)
        await click(button(find, "Retire draft"), client)
        await drain()

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert "Retire this draft? It disappears from the list." in out["confirm_text"]
    assert out["blocked"] == [] and notes[-1][1]["type"] == "warning"
    assert calls == [7]


def test_the_list_page_shows_the_api_box(monkeypatch):
    assert "curl http://test/benchmarks" in _render(monkeypatch)["labels"]


def _filter_fields(find):
    columns = [e for e in find(ui.input) if e.props.get("label") == "Filter column"]
    values = [e for e in find(ui.input) if e.props.get("label") == "Filter value"]
    return columns, values


def _remove_buttons(find):
    return [b for b in find(ui.button) if b.props.get("aria-label") == "Remove filter"]


def test_designer_adds_filter_rows_up_to_five_and_saves_them_in_order(monkeypatch):
    created = []
    monkeypatch.setattr(benchmarks_page.bactions, "create_draft", lambda **kw: created.append(kw) or 9)

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "New benchmark"), client)
        assert _filter_fields(find) == ([], [])                            # no filter rows until one is added
        for _ in range(5):
            await click(button(find, "Add filter"), client)
        columns, values = _filter_fields(find)
        out["rows"] = len(columns)
        out["add_enabled"] = button(find, "Add filter").enabled
        for i, (column, value) in enumerate([("region", "DE"), ("age", "35-59")]):
            columns[i].value, values[i].value = column, value
        _fill(find)
        await click(button(find, "Save"), client)
        await drain()

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert out["rows"] == 5 and out["add_enabled"] is False                  # the form stops at five
    assert created[0]["filters"] == (("region", "DE"), ("age", "35-59"))      # empty rows are left out


def test_designer_removes_a_filter_row_and_shows_the_stored_filters_of_a_draft(monkeypatch):
    draft = {**DRAFT, "filters": '[["region", "DE"], ["age", "35-59"], ["sex", "f"]]'}

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        columns, values = _filter_fields(find)
        out["stored"] = [(c.value, v.value) for c, v in zip(columns, values)]
        await click(_remove_buttons(find)[1], client)                        # drop the second one
        columns, values = _filter_fields(find)
        out["left"] = [(c.value, v.value) for c, v in zip(columns, values)]
        out["add_enabled"] = button(find, "Add filter").enabled

    out = _render(monkeypatch, drafts=(draft,), logged_in=True, after=scenario)
    assert out["stored"] == [("region", "DE"), ("age", "35-59"), ("sex", "f")]
    assert out["left"] == [("region", "DE"), ("sex", "f")] and out["add_enabled"] is True


def _by_label(find, label):
    return [e for e in find(ui.input) if e.props.get("label") == label]


def test_designer_adds_a_covariate_with_its_own_filters_and_saves_it(monkeypatch):
    created = []
    monkeypatch.setattr(benchmarks_page.bactions, "create_draft", lambda **kw: created.append(kw) or 9)

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "New benchmark"), client)
        await click(button(find, "Add covariate"), client)
        _by_label(find, "Covariate name")[0].value = "wetter"
        next(e for e in find(ui.select) if e.props.get("label") == "Covariate dataset").value = "Q1"
        _by_label(find, "Covariate date column")[0].value = "day"
        _by_label(find, "Covariate columns (comma separated)")[0].value = "temp, rain"
        next(e for e in find(ui.select) if e.props.get("label") == "Per time step").value = "sum"
        await click(button(find, "Add covariate filter"), client)
        _by_label(find, "Covariate filter column")[0].value = "city"
        _by_label(find, "Covariate filter value")[0].value = "Berlin"
        _fill(find)
        await click(button(find, "Save"), client)
        await drain()

    _render(monkeypatch, logged_in=True, after=scenario)
    assert created[0]["covariates"] == [{
        "name": "wetter", "dataset_qid": "Q1", "date_column": "day", "columns": "temp, rain", "aggregation": "sum",
        "filters": [("city", "Berlin")]}]


def test_designer_shows_removes_and_limits_the_covariates_of_a_draft(monkeypatch):
    import json
    cov = [{"name": "wetter", "dataset_qid": "Q1", "date_column": "day", "columns": ["temp"], "aggregation": "last",
            "filters": [["city", "Berlin"]]},
           {"name": "mobil", "dataset_qid": "Q1", "date_column": "d", "columns": ["m1", "m2"], "filters": []}]
    draft = {**DRAFT, "covariates": json.dumps(cov)}

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        out["stored"] = [(n.value, c.value) for n, c in zip(_by_label(find, "Covariate name"),
                                                            _by_label(find, "Covariate columns (comma separated)"))]
        out["filter"] = (_by_label(find, "Covariate filter column")[0].value, _by_label(find, "Covariate filter value")[0].value)
        for _ in range(benchmarks_page.MAX_FORM_COVARIATES):
            if button(find, "Add covariate").enabled:
                await click(button(find, "Add covariate"), client)
        out["count"] = len(_by_label(find, "Covariate name"))
        out["enabled"] = button(find, "Add covariate").enabled
        removers = [b for b in find(ui.button) if b.props.get("aria-label") == "Remove covariate"]
        await click(removers[0], client)
        out["after"] = [n.value for n in _by_label(find, "Covariate name")][:1]

    out = _render(monkeypatch, drafts=(draft,), logged_in=True, after=scenario)
    assert out["stored"] == [("wetter", "temp"), ("mobil", "m1, m2")] and out["filter"] == ("city", "Berlin")
    assert out["count"] == benchmarks_page.MAX_FORM_COVARIATES and out["enabled"] is False
    assert out["after"] == ["mobil"]                                                  # the first block is gone


def test_the_check_lists_the_columns_of_the_generated_input(monkeypatch):
    report = _report()
    report.columns, report.missing, report.input_rows = ["datum", "v", "wetter__temp"], {"wetter__temp": 0.25}, 120
    monkeypatch.setattr(benchmarks_page.bactions, "check", lambda i: report)
    monkeypatch.setattr(benchmarks_page.bactions, "update_draft", lambda i, by, **kw: None)

    async def scenario(out, client, find, drain):
        _datasets(monkeypatch)
        await click(button(find, "Edit"), client)
        await click(button(find, "Check against data"), client)
        await drain()
        out["labels"] = labels(find)

    out = _render(monkeypatch, logged_in=True, after=scenario)
    assert "Generated model input: 120 rows, 3 columns" in out["labels"]
    assert "wetter__temp (25% empty)" in out["labels"] and "datum" in out["labels"]

