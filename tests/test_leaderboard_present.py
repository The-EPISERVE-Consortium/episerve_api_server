"""Tests for leaderboard table formatting."""

from datetime import date

from app.leaderboard.entries import Benchmark
from app.leaderboard.present import filter_entries, point_rows, radar_data, summary, table_rows
from app.leaderboard.service import Entry, Leaderboard

BENCH = Benchmark("Q1", "v", "datum", date(2022, 1, 1), date(2022, 12, 31))


def _entry(qid, name, **metrics):
    base = {"mae": None, "rmse": None, "coverage": None, "interval_score": None}
    return Entry(qid, name, "latest", {"history_length": 91}, date(2021, 1, 1), date(2021, 12, 31),
                 "t", 52, 52, {**base, **metrics}, [])


def _board(entries):
    return Leaderboard(BENCH, "mae", 52, "2026-10-14", entries)


def test_rows_format_values_and_mark_best_per_column():
    board = _board([
        _entry("Q1", "a", mae=1.234, rmse=2.0, coverage=0.78, interval_score=60.0),
        _entry("Q2", "b", mae=2.0, rmse=1.5, coverage=0.5, interval_score=None),
    ])
    rows = table_rows(board)
    assert rows[0]["rank"] == 1 and rows[0]["mae"] == "1.23" and rows[0]["coverage"] == "78%"
    assert rows[1]["interval_score"] == "—"
    assert rows[0]["best"]["mae"] is True and rows[1]["best"]["mae"] is False
    assert rows[1]["best"]["rmse"] is True            # b has the lower RMSE
    assert rows[0]["best"]["coverage"] is True        # 0.78 is nearest to 0.8
    assert rows[0]["history"] == "2021-01-01 → 2021-12-31"
    assert rows[0]["params"] == "history_length=91"


def test_summary_names_the_run_count_and_ranking_metric():
    """State how many runs were ranked and which metric was used."""
    text = summary(_board([_entry("Q1", "a", mae=1.0)]))
    assert text == "1 run · Ranked by MAE"


def _hist(qid, name, start, end=date(2021, 12, 31), **metrics):
    e = _entry(qid, name, **metrics)
    e.history_start, e.history_end = start, end
    return e


def test_filter_entries_by_model_and_min_history():
    a = _hist("Q1", "a", date(2021, 1, 1))          # 365 days
    b = _hist("Q2", "b", date(2021, 12, 1))         # 31 days
    c = _hist("Q3", "a", None)                      # unknown
    all_ = [a, b, c]
    assert filter_entries(all_) == all_
    assert filter_entries(all_, model="a") == [a, c]
    assert filter_entries(all_, min_history_days=100) == [a]
    assert filter_entries(all_, min_history_days=31) == [a, b]
    assert filter_entries(all_, model="a", min_history_days=1) == [a]
    assert filter_entries(all_, min_history_days=None) == all_


def _with_points(points):
    e = _entry("Q1", "a")
    e.points = points
    return e


def test_point_rows_format_and_error():
    e = _with_points([
        {"date": "2022-01-05", "truth": 10.0, "forecast": 11.5, "q10": 9.0, "q90": None},
        {"date": "2022-01-12", "truth": None, "forecast": 3.0, "q10": None, "q90": None},
    ])
    rows = point_rows(e)
    assert rows[0] == {"date": "2022-01-05", "observed": "10.00", "forecast": "11.50",
                       "q10": "9.00", "q90": "—", "error": "1.50"}
    assert rows[1]["observed"] == "—" and rows[1]["error"] == "—"


def test_summary_flags_mixed_data_versions():
    import dataclasses

    entries = [dataclasses.replace(_entry("Q1", "a", mae=1.0), truth_commit="aaaaaaaa"),
               dataclasses.replace(_entry("Q2", "b", mae=2.0), truth_commit="bbbbbbbb")]
    assert "2 different data versions" in summary(_board(entries))


def _run(qid, name, params=None, timestamp="2026-01-01T00:00:00Z"):
    return Entry(qid, name, "latest", params or {"history_length": 91}, date(2021, 1, 1), date(2021, 12, 31),
                 timestamp, 52, 52, {"mae": 1.0, "rmse": 1.0, "coverage": None, "interval_score": None}, [])


def test_rows_carry_the_run_date_and_a_baseline_flag():
    rows = table_rows(_board([_run("Q10", "timesfm", timestamp="2026-10-16T22:48:17Z"), _run("Q11", "x__baseline-naive")]))
    by_qid = {r["run_qid"]: r for r in rows}
    assert by_qid["Q10"]["date"] == "2026-10-16 22:48"
    assert by_qid["Q10"]["baseline"] is False and by_qid["Q11"]["baseline"] is True


def test_columns_text_is_short_for_all_columns_and_lists_a_selection():
    from app.leaderboard.present import columns_text
    every = ["datum", "v", "w"]
    assert columns_text(every, every) == "all (3)"
    assert columns_text(["datum", "v"], every) == "datum, v"
    assert columns_text(None, every) == "—" and columns_text([], every) == "none"


def test_history_chart_aligns_forecasts_and_intervals_without_changing_values():
    """Pad forecast series over history without shifting their quantiles or dates."""
    from app.leaderboard.present import chart_option
    entry = _with_points([
        {"date": "2022-01-05", "truth": 10.0, "forecast": 11.0, "q10": 9.0, "q90": 13.0},
        {"date": "2022-01-12", "truth": 20.0, "forecast": 21.0, "q10": 19.0, "q90": 23.0},
    ])
    chart = chart_option(entry, [{"date": "2021-12-30", "value": 3.0}, {"date": "2021-12-31", "value": None}])
    assert chart["xAxis"]["data"] == ["2021-12-30", "2021-12-31", "2022-01-05", "2022-01-12"]
    series = {item["name"]: item for item in chart["series"]}
    assert series["Model input"]["data"] == [3.0, None, None, None]
    assert series["Observed"]["data"] == [None, None, 10.0, 20.0]
    assert series["Forecast"]["data"] == [None, None, 11.0, 21.0]
    assert series["q10 base"]["data"] == [None, None, 9.0, 19.0]
    assert series["q10–q90"]["data"] == [None, None, 4.0, 4.0]
    assert series["Model input"]["markLine"]["data"] == [{"xAxis": "2022-01-05"}]


def _full(qid, name, mae, rmse, cov, iscore):
    return _entry(qid, name, mae=mae, rmse=rmse, coverage=cov, interval_score=iscore)


def test_radar_shows_one_polygon_per_run_named_with_its_qid():
    entries = [_full("Q1", "a", 1, 2, 0.8, 10), _full("Q2", "a", 5, 6, 0.5, 50), _full("Q3", "b", 2, 3, 0.7, 20)]
    data = radar_data(entries, limit=2)
    assert [m["name"] for m in data["models"]] == ["a · Q1", "a · Q2"]
    assert len(radar_data(entries, limit=None)["models"]) == 3


def test_radar_keeps_the_best_run_per_model_and_limits_the_models():
    entries = [_full("Q1", "a", 1, 2, 0.8, 10), _full("Q2", "a", 5, 6, 0.5, 50), _full("Q3", "b", 2, 3, 0.7, 20),
               _full("Q4", "c", 3, 4, 0.6, 30)]
    data = radar_data(entries, limit=2, per_model=True)
    assert [m["run_qid"] for m in data["models"]] == ["Q1", "Q3"]
    assert radar_data(entries, limit=None, per_model=True)["models"][-1]["run_qid"] == "Q4"


def test_radar_scales_each_axis_with_one_as_best_and_coverage_by_distance_to_80():
    data = radar_data([_full("Q1", "a", 1, 2, 0.7, 10), _full("Q2", "b", 3, 6, 0.8, 30)])
    assert data["axes"] == ["mae", "rmse", "coverage", "interval_score"]
    assert data["models"][0]["scores"] == [1.0, 1.0, 0.0, 1.0]
    assert data["models"][1]["scores"] == [0.0, 0.0, 1.0, 0.0]
    assert data["models"][0]["raw"] == [1, 2, 0.7, 10]


def test_radar_single_model_and_ties_score_one_everywhere():
    assert radar_data([_full("Q1", "a", 1, 2, 0.8, 10)])["models"][0]["scores"] == [1.0] * 4


def test_radar_drops_a_metric_any_shown_model_lacks_and_hides_below_three_axes():
    three = radar_data([_full("Q1", "a", 1, 2, 0.8, 10), _full("Q2", "b", 2, 3, 0.7, None)])
    assert three["axes"] == ["mae", "rmse", "coverage"]
    assert radar_data([_entry("Q1", "a", mae=1.0), _entry("Q2", "b", mae=2.0)]) == {"axes": [], "ranges": [], "models": []}
    assert radar_data([]) == {"axes": [], "ranges": [], "models": []}


def test_radar_reports_the_best_and_worst_value_of_each_axis():
    data = radar_data([_full("Q1", "a", 1, 2, 0.7, 10), _full("Q2", "b", 3, 6, 0.8, 30), _full("Q3", "c", 2, 4, 0.5, 20)])
    assert data["ranges"] == [("1.00", "3.00"), ("2.00", "6.00"), ("80%", "50%"), ("10.00", "30.00")]
