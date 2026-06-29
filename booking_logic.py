"""Pure booking/availability logic — no Streamlit or Google Sheets dependencies.

Keeping this free of I/O makes it unit-testable and gives the booking flow a single
source of truth: availability and duplicate checks are derived from the Bookings data,
so a stored counter can never drift out of sync with the actual bookings.
"""

import math

import pandas as pd

BOOKINGS_COLUMNS = ['Booking_Time', 'Class_Name', 'Date', 'Student_Name', 'Student_Email']
CLASSES_COLUMNS = ['Class_Name', 'Date', 'Time', 'Available_Spaces', 'Max_Capacity', 'Instructor']


def parse_date(value):
    """Parse a date-like value (ISO string, locale string, datetime) to a date, or
    None if it can't be parsed. Lets dates compare robustly regardless of how Google
    Sheets formats the cell (e.g. '2026-06-28' vs '6/28/2026')."""
    parsed = pd.to_datetime(value, errors='coerce')
    if pd.isna(parsed):
        return None
    return parsed.date()


def date_key(value):
    """Normalize any date representation to an ISO 'YYYY-MM-DD' string (or None)."""
    d = parse_date(value)
    return d.isoformat() if d is not None else None


def norm_email(email):
    """Normalize an email for comparison (trim + lowercase)."""
    return str(email).strip().lower()


def bookings_df_from_values(values):
    """Build a Bookings DataFrame from raw worksheet values (header row + data rows)."""
    if values and len(values) > 1:
        return pd.DataFrame(values[1:], columns=values[0])
    return pd.DataFrame(columns=BOOKINGS_COLUMNS)


def booking_counts(bookings_df):
    """Map of (class_name, date_key) -> number of bookings, from the Bookings data."""
    counts = {}
    if bookings_df is None or bookings_df.empty:
        return counts
    if 'Class_Name' not in bookings_df.columns or 'Date' not in bookings_df.columns:
        return counts
    for name, d in zip(bookings_df['Class_Name'], bookings_df['Date']):
        key = (str(name).strip(), date_key(d))
        counts[key] = counts.get(key, 0) + 1
    return counts


def count_bookings(bookings_df, class_name, date):
    """Number of bookings recorded for a given class on a given date."""
    return booking_counts(bookings_df).get((str(class_name).strip(), date_key(date)), 0)


def is_duplicate_booking(bookings_df, class_name, date, email):
    """True if this email already has a booking for this class on this date.

    Class, date and email are all normalized so casing/whitespace/date-format
    differences don't let the same person double-book."""
    if bookings_df is None or bookings_df.empty:
        return False
    if not {'Class_Name', 'Date', 'Student_Email'}.issubset(bookings_df.columns):
        return False
    target = (str(class_name).strip(), date_key(date), norm_email(email))
    for name, d, em in zip(
        bookings_df['Class_Name'], bookings_df['Date'], bookings_df['Student_Email']
    ):
        if (str(name).strip(), date_key(d), norm_email(em)) == target:
            return True
    return False


def rows_after_bulk_delete(data_rows, row_indices):
    """Remove a set of bookings (by 0-based row position) from raw Bookings data rows.

    Returns (kept_rows, affected) where:
      - kept_rows preserves the original order with the selected rows removed, and
      - affected is the set of (class_name, date_key) pairs whose booking count changed —
        i.e. the classes whose Available_Spaces must be recomputed after the delete.
    Out-of-range indices are ignored, so a stale selection can't corrupt the result.
    """
    name_col = BOOKINGS_COLUMNS.index('Class_Name')
    date_col = BOOKINGS_COLUMNS.index('Date')
    delete_set = {i for i in row_indices if 0 <= i < len(data_rows)}
    kept = [row for i, row in enumerate(data_rows) if i not in delete_set]
    affected = {
        (str(data_rows[i][name_col]).strip(), date_key(data_rows[i][date_col]))
        for i in delete_set
    }
    return kept, affected


def compute_availability(classes_df, bookings_df):
    """Return a copy of classes_df with an 'Available' column derived from the Bookings
    data: Available = Max_Capacity - (bookings for that class/date), floored at 0.

    Bookings are the source of truth, so the number can't drift from reality even if the
    stored Available_Spaces column is stale or was hand-edited."""
    df = classes_df.copy()
    if df.empty:
        df['Available'] = pd.Series(dtype='int64')
        return df

    counts = booking_counts(bookings_df)

    def _avail(row):
        booked = counts.get((str(row['Class_Name']).strip(), date_key(row['Date'])), 0)
        try:
            capacity = int(row['Max_Capacity'])
        except (TypeError, ValueError):
            capacity = 0
        return max(capacity - booked, 0)

    df['Available'] = df.apply(_avail, axis=1)
    return df


def time_sort_key(value):
    """Minutes since midnight for a time-like value (e.g. '09:00', '9:00 AM', '17:30'),
    so same-day classes can be ordered by start time. Blank/unparseable times return a
    sentinel (24*60) that sorts after every real time."""
    parsed = pd.to_datetime(str(value), errors='coerce')
    if pd.isna(parsed):
        return 24 * 60
    return parsed.hour * 60 + parsed.minute


def availability_status(available, capacity):
    """Classify remaining spaces relative to capacity: 'sold_out' | 'limited' | 'available'.

    'limited' kicks in at 25% of capacity (at least 1 seat), so the badge scales with class
    size instead of using a fixed cut-off."""
    try:
        available = int(available)
        capacity = int(capacity)
    except (TypeError, ValueError):
        return 'available'
    if available <= 0:
        return 'sold_out'
    if capacity > 0 and available <= max(1, math.ceil(capacity * 0.25)):
        return 'limited'
    return 'available'
