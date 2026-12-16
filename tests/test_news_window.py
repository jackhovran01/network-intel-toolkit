"""Batch/window model tests (methodology §3)."""

from datetime import date

import pytest

from network_intel_toolkit.news.window import BatchWindow, compute_window, date_in_window, parse_day


def test_regular_window_is_t5():
    w = compute_window("2026-12-16", "2300")  # Wednesday
    assert w.window_from == "2026-12-11"
    assert w.window_to == "2026-12-16"
    assert w.days == 6  # T-5~T inclusive
    assert w.batch_id == "20261216_2300"


def test_sunday_window_is_t7():
    w = compute_window("2026-12-20", "2300")  # Sunday
    assert w.window_from == "2026-12-13"
    assert w.days == 8


def test_monday_window_still_t5_reaches_back_over_weekend():
    # §3.4: Monday's T-5 must reach last Friday, not stop at T-3
    w = compute_window("2026-12-21", "2300")  # Monday
    assert w.window_from == "2026-12-16"
    # the lesson: a T-3 window would have started 12-18 and dropped 12-16/17
    assert w.contains("2026-12-16")


def test_catchup_batch_is_t1():
    w = compute_window("2026-12-16", "0500")
    assert w.window_from == "2026-12-15"
    assert w.days == 2


def test_batch_date_is_start_day_not_completion_day():
    # §3.5: attribution follows the start day even when the run crosses midnight
    w = compute_window(date(2026, 12, 3), "2300")
    assert w.date == "2026-12-03"
    assert w.batch_id == "20261203_2300"


def test_invalid_batch_rejected():
    with pytest.raises(ValueError):
        compute_window("2026-12-16", "0700")


def test_window_membership():
    w = compute_window("2026-12-16", "2300")
    assert date_in_window("2026-12-11", w)
    assert date_in_window("2026-12-16", w)
    assert not date_in_window("2026-12-10", w)
    assert not date_in_window("2026-12-17", w)


def test_parse_day_accepts_date_and_string():
    assert parse_day("2026-12-16") == date(2026, 12, 16)
    assert parse_day(date(2026, 1, 2)) == date(2026, 1, 2)


def test_batchwindow_contains_uses_iso_ordering():
    w = BatchWindow("2026-12-16", "2300", "2026-12-11", "2026-12-16")
    assert w.contains("2026-12-12")
    assert not w.contains("2026-11-01")
