"""Unit tests for the pure booking/availability logic (no Streamlit/Sheets needed)."""

import pandas as pd

from booking_logic import (
    parse_date,
    date_key,
    norm_email,
    bookings_df_from_values,
    count_bookings,
    is_duplicate_booking,
    compute_availability,
    rows_after_bulk_delete,
    time_sort_key,
    availability_status,
)

BOOKINGS_COLS = ['Booking_Time', 'Class_Name', 'Date', 'Student_Name', 'Student_Email']
CLASSES_COLS = ['Class_Name', 'Date', 'Time', 'Available_Spaces', 'Max_Capacity', 'Instructor']


def _bookings(rows):
    return pd.DataFrame(rows, columns=BOOKINGS_COLS)


def _classes(rows):
    return pd.DataFrame(rows, columns=CLASSES_COLS)


# --- date / email helpers -------------------------------------------------

def test_parse_date_handles_multiple_formats():
    iso = parse_date('2026-06-28')
    assert iso == parse_date('6/28/2026') == parse_date('June 28, 2026')
    assert parse_date('') is None
    assert parse_date('not a date') is None


def test_date_key_normalizes_to_iso():
    assert date_key('6/28/2026') == '2026-06-28'
    assert date_key('') is None


def test_norm_email_trims_and_lowercases():
    assert norm_email('  Foo@Bar.COM ') == 'foo@bar.com'


def test_bookings_df_from_values_empty_uses_schema():
    df = bookings_df_from_values([])
    assert df.empty
    assert list(df.columns) == BOOKINGS_COLS


# --- counting / duplicates ------------------------------------------------

def test_count_bookings_matches_across_date_formats():
    b = _bookings([
        ['t', 'HIIT', '2026-06-28', 'A', 'a@x.com'],
        ['t', 'HIIT', '6/28/2026', 'B', 'b@x.com'],    # same day, different format
        ['t', 'HIIT', '2026-06-29', 'C', 'c@x.com'],   # different day
        ['t', 'Yoga', '2026-06-28', 'D', 'd@x.com'],   # different class
    ])
    assert count_bookings(b, 'HIIT', '2026-06-28') == 2
    assert count_bookings(b, 'HIIT', '2026-06-29') == 1
    assert count_bookings(b, 'Pilates', '2026-06-28') == 0


def test_is_duplicate_booking_normalizes_email_and_date():
    b = _bookings([['t', 'HIIT', '2026-06-28', 'A', 'Sam@X.com']])
    assert is_duplicate_booking(b, 'HIIT', '6/28/2026', '  sam@x.com ') is True
    assert is_duplicate_booking(b, 'HIIT', '2026-06-28', 'other@x.com') is False
    assert is_duplicate_booking(b, 'Yoga', '2026-06-28', 'sam@x.com') is False


def test_is_duplicate_booking_empty_is_false():
    assert is_duplicate_booking(bookings_df_from_values([]), 'HIIT', '2026-06-28', 'a@x.com') is False


# --- availability ---------------------------------------------------------

def test_compute_availability_ignores_stale_stored_value():
    classes = _classes([
        ['HIIT', pd.Timestamp('2026-06-28'), '09:00', 99, 10, 'Sam'],  # stored 99 is wrong
        ['Yoga', pd.Timestamp('2026-06-29'), '10:00', 0, 5, 'Jo'],     # stored 0 is wrong
    ])
    bookings = _bookings([
        ['t', 'HIIT', '2026-06-28', 'A', 'a@x.com'],
        ['t', 'HIIT', '2026-06-28', 'B', 'b@x.com'],
    ])
    out = compute_availability(classes, bookings)
    avail = dict(zip(out['Class_Name'], out['Available']))
    assert avail['HIIT'] == 8   # 10 - 2 bookings
    assert avail['Yoga'] == 5   # 5 - 0 bookings


def test_compute_availability_floors_at_zero_when_overbooked():
    classes = _classes([['HIIT', pd.Timestamp('2026-06-28'), '09:00', 0, 2, 'Sam']])
    bookings = _bookings([
        ['t', 'HIIT', '2026-06-28', 'A', 'a@x.com'],
        ['t', 'HIIT', '2026-06-28', 'B', 'b@x.com'],
        ['t', 'HIIT', '2026-06-28', 'C', 'c@x.com'],  # one over capacity
    ])
    out = compute_availability(classes, bookings)
    assert out['Available'].iloc[0] == 0


def test_compute_availability_with_no_bookings():
    classes = _classes([['HIIT', pd.Timestamp('2026-06-28'), '09:00', 0, 10, 'Sam']])
    out = compute_availability(classes, bookings_df_from_values([]))
    assert out['Available'].iloc[0] == 10


def test_compute_availability_empty_classes_has_column():
    out = compute_availability(_classes([]), bookings_df_from_values([]))
    assert 'Available' in out.columns
    assert out.empty


# --- bulk delete ----------------------------------------------------------

def test_rows_after_bulk_delete_removes_selected_and_reports_affected():
    rows = [
        ['t', 'HIIT', '2026-06-28', 'A', 'a@x.com'],   # 0
        ['t', 'HIIT', '2026-06-28', 'B', 'b@x.com'],   # 1
        ['t', 'Yoga', '2026-06-29', 'C', 'c@x.com'],   # 2
    ]
    kept, affected = rows_after_bulk_delete(rows, [0, 2])
    assert kept == [['t', 'HIIT', '2026-06-28', 'B', 'b@x.com']]
    assert affected == {('HIIT', '2026-06-28'), ('Yoga', '2026-06-29')}


def test_rows_after_bulk_delete_ignores_out_of_range_indices():
    rows = [['t', 'HIIT', '2026-06-28', 'A', 'a@x.com']]
    kept, affected = rows_after_bulk_delete(rows, [5, -1])
    assert kept == rows
    assert affected == set()


def test_rows_after_bulk_delete_all_rows_normalizes_and_dedupes_affected():
    rows = [
        ['t', 'HIIT', '2026-06-28', 'A', 'a@x.com'],
        ['t', 'HIIT', '6/28/2026', 'B', 'b@x.com'],   # same day, different format
    ]
    kept, affected = rows_after_bulk_delete(rows, [0, 1])
    assert kept == []
    assert affected == {('HIIT', '2026-06-28')}   # date normalized + deduped


# --- time sorting ---------------------------------------------------------

def test_time_sort_key_parses_common_formats():
    assert time_sort_key('09:00') == 540
    assert time_sort_key('9:00 AM') == 540
    assert time_sort_key('17:30') == 1050


def test_time_sort_key_orders_by_time_of_day():
    assert time_sort_key('09:00') < time_sort_key('17:30')


def test_time_sort_key_blank_or_bad_sorts_last():
    sentinel = 24 * 60
    assert time_sort_key('') == sentinel
    assert time_sort_key('not a time') == sentinel
    assert time_sort_key('23:59') < sentinel


# --- availability status --------------------------------------------------

def test_availability_status_sold_out():
    assert availability_status(0, 10) == 'sold_out'


def test_availability_status_limited_scales_with_capacity():
    # 25% of 10 = 2.5 -> ceil 3
    assert availability_status(2, 10) == 'limited'
    assert availability_status(3, 10) == 'limited'
    assert availability_status(4, 10) == 'available'
    # small class: threshold floored at 1
    assert availability_status(1, 4) == 'limited'
    assert availability_status(2, 4) == 'available'
    # large class: 25% of 20 = 5
    assert availability_status(5, 20) == 'limited'
    assert availability_status(6, 20) == 'available'


def test_availability_status_non_numeric_defaults_available():
    assert availability_status('x', None) == 'available'
