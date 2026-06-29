import streamlit as st
import pandas as pd
from datetime import datetime, timedelta
from io import BytesIO
import gspread
from google.oauth2.service_account import Credentials

from booking_logic import (
    parse_date,
    date_key,
    bookings_df_from_values,
    count_bookings,
    is_duplicate_booking,
    compute_availability,
    rows_after_bulk_delete,
    time_sort_key,
    availability_status,
)

# Page config
st.set_page_config(page_title="Excel Health & Nutrition", page_icon="💪", layout="wide")

# Admin password
ADMIN_PASSWORD = st.secrets.get("admin_password", "admin123")

# Initialize session state
if 'authenticated' not in st.session_state:
    st.session_state.authenticated = False
if 'page' not in st.session_state:
    st.session_state.page = "booking"


# Google Sheets connection
@st.cache_resource
def get_gsheets_connection():
    """Connect to Google Sheets"""
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]

    credentials = Credentials.from_service_account_info(
        st.secrets["gcp_service_account"],
        scopes=scopes
    )

    return gspread.authorize(credentials)


# Same long-TTL rationale as load_bookings: writes clear the cache, so the TTL only
# guards against direct sheet edits. A short TTL caused needless Sheets refetches on
# every admin rerun (the Manage Classes tab body runs on each selection rerun too).
@st.cache_data(ttl=600)
def load_classes(_gc):
    """Load classes from Google Sheets"""
    try:
        sheet = _gc.open(st.secrets["sheet_name"])
        worksheet = sheet.worksheet("Classes")
        data = worksheet.get_all_records()

        if data:
            df = pd.DataFrame(data)
            df['Date'] = pd.to_datetime(df['Date'])
            return df
        return pd.DataFrame(columns=['Class_Name', 'Date', 'Time', 'Available_Spaces', 'Max_Capacity', 'Instructor'])
    except:
        return pd.DataFrame(columns=['Class_Name', 'Date', 'Time', 'Available_Spaces', 'Max_Capacity', 'Instructor'])


# Long TTL on purpose: every write path (save/delete/bulk-delete/import/add) calls
# st.cache_data.clear(), so this cache is invalidated immediately on any change we make.
# The TTL only guards against out-of-band edits made directly in the sheet, and a short
# TTL made the admin "All Bookings" table refetch from Sheets on every row-selection
# rerun (on_select="rerun"), freezing the page during multi-select. The Refresh button
# also clears the cache for an on-demand resync.
@st.cache_data(ttl=600)
def load_bookings(_gc):
    """Load bookings from Google Sheets"""
    try:
        sheet = _gc.open(st.secrets["sheet_name"])
        worksheet = sheet.worksheet("Bookings")
        return bookings_df_from_values(worksheet.get_all_values())
    except Exception:
        return bookings_df_from_values([])


def save_booking(gc, class_name, date, student_name, student_email):
    """Save a booking to Google Sheets.

    Capacity and duplicate checks derive from a fresh read of the Bookings sheet (the
    source of truth) and run BEFORE the booking row is written, so a full / duplicate /
    unknown class can never leave a phantom booking behind. Available_Spaces is then
    recomputed from the booking count so the stored counter can't drift out of sync.
    """
    try:
        sheet = gc.open(st.secrets["sheet_name"])
        classes_ws = sheet.worksheet("Classes")
        all_values = classes_ws.get_all_values()

        # Find the class row. Match on parsed date, not the raw string, so a non-ISO
        # sheet format (e.g. 6/28/2026) still matches the requested date.
        target_date = parse_date(date)
        match_idx = None
        match_row = None
        for idx, row in enumerate(all_values[1:], start=2):
            if row[0] == class_name and parse_date(row[1]) == target_date:
                match_idx = idx
                match_row = row
                break

        if match_idx is None:
            return False, "Class not found"

        max_capacity = int(match_row[4])

        # Availability + duplicate guard come from a FRESH (uncached) read of bookings.
        bookings_ws = sheet.worksheet("Bookings")
        bookings_df = bookings_df_from_values(bookings_ws.get_all_values())

        if is_duplicate_booking(bookings_df, class_name, date, student_email):
            return False, "You've already booked this class"

        booked = count_bookings(bookings_df, class_name, date)
        if booked >= max_capacity:
            return False, "No spaces available"

        # All checks passed — record the booking, then self-heal Available_Spaces.
        bookings_ws.append_row([
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            class_name,
            date,
            student_name,
            student_email
        ])
        classes_ws.update_cell(match_idx, 4, max(max_capacity - (booked + 1), 0))

        st.cache_data.clear()
        return True, "Booking successful!"
    except Exception as e:
        return False, f"Error: {str(e)}"


def delete_booking(gc, row_index):
    """Delete a booking and recompute the class's Available_Spaces from the remaining
    bookings, so the stored counter is self-healing and can't drift out of sync."""
    try:
        sheet = gc.open(st.secrets["sheet_name"])
        bookings_ws = sheet.worksheet("Bookings")

        # Get the booking details before deleting
        all_bookings = bookings_ws.get_all_values()
        if row_index + 1 < len(all_bookings):  # +1 because we skip header
            booking_row = all_bookings[row_index + 1]  # +1 to account for header row
            class_name = booking_row[1]  # Class_Name column
            date = booking_row[2]  # Date column

            # Delete the booking row (row_index + 2 because: +1 for header, +1 for sheets 1-indexing)
            bookings_ws.delete_rows(row_index + 2)

            # Recompute Available_Spaces from the bookings that remain.
            remaining = bookings_df_from_values(bookings_ws.get_all_values())
            booked = count_bookings(remaining, class_name, date)
            target_date = parse_date(date)
            classes_ws = sheet.worksheet("Classes")

            for idx, row in enumerate(classes_ws.get_all_values()[1:], start=2):
                if row[0] == class_name and parse_date(row[1]) == target_date:
                    max_capacity = int(row[4])
                    classes_ws.update_cell(idx, 4, max(max_capacity - booked, 0))
                    break

            st.cache_data.clear()
            return True, "Booking deleted successfully!"
        else:
            return False, "Booking not found"
    except Exception as e:
        return False, f"Error deleting booking: {str(e)}"


def delete_bookings_bulk(gc, row_indices):
    """Delete several bookings at once, then recompute Available_Spaces for each affected
    class from the bookings that remain — the same self-healing approach as delete_booking,
    so the stored counter can't drift out of sync.

    row_indices are 0-based positions into the Bookings data rows (sheet row = index + 2).
    The whole sheet is rewritten once rather than deleted row-by-row, so shifting indices
    can't corrupt the delete.
    """
    try:
        sheet = gc.open(st.secrets["sheet_name"])
        bookings_ws = sheet.worksheet("Bookings")
        all_values = bookings_ws.get_all_values()
        if len(all_values) <= 1:
            return False, "No bookings to delete"

        header, data_rows = all_values[0], all_values[1:]
        kept, affected = rows_after_bulk_delete(data_rows, row_indices)
        if not affected:
            return False, "No valid bookings selected"

        deleted_count = len(data_rows) - len(kept)

        # Rewrite Bookings without the deleted rows (clear handles the row-count shrink).
        bookings_ws.clear()
        bookings_ws.update([header] + kept)

        # Recompute Available_Spaces for each affected class from the remaining bookings.
        remaining = bookings_df_from_values(bookings_ws.get_all_values())
        classes_ws = sheet.worksheet("Classes")
        all_classes = classes_ws.get_all_values()
        for class_name, booked_date in affected:
            booked = count_bookings(remaining, class_name, booked_date)
            for idx, row in enumerate(all_classes[1:], start=2):
                if str(row[0]).strip() == class_name and date_key(row[1]) == booked_date:
                    max_capacity = int(row[4])
                    classes_ws.update_cell(idx, 4, max(max_capacity - booked, 0))
                    break

        st.cache_data.clear()
        return True, f"Deleted {deleted_count} booking(s)!"
    except Exception as e:
        return False, f"Error deleting bookings: {str(e)}"


def bookings_to_excel(df):
    """Serialize a bookings DataFrame to in-memory .xlsx bytes (nothing written to disk)."""
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Bookings")
    return buffer.getvalue()


def save_classes_to_sheet(gc, df):
    """Save entire classes dataframe to Google Sheets"""
    try:
        sheet = gc.open(st.secrets["sheet_name"])
        worksheet = sheet.worksheet("Classes")

        # Convert dates to strings
        df_copy = df.copy()
        df_copy['Date'] = df_copy['Date'].dt.strftime('%Y-%m-%d') if 'Date' in df_copy.columns else df_copy['Date']

        # Clear and update
        worksheet.clear()
        worksheet.update([df_copy.columns.values.tolist()] + df_copy.values.tolist())
        st.cache_data.clear()
        return True
    except Exception as e:
        st.error(f"Error saving: {str(e)}")
        return False


def add_class_to_sheet(gc, class_data):
    """Add a single class to Google Sheets"""
    try:
        sheet = gc.open(st.secrets["sheet_name"])
        worksheet = sheet.worksheet("Classes")

        worksheet.append_row([
            class_data['Class_Name'],
            class_data['Date'],
            class_data['Time'],
            class_data['Available_Spaces'],
            class_data['Max_Capacity'],
            class_data['Instructor']
        ])
        st.cache_data.clear()
        return True
    except Exception as e:
        st.error(f"Error adding class: {str(e)}")
        return False


# Navigation
col1, col2, col3, col4 = st.columns([0.5, 1, 1, 1])
with col1:
    st.image("logo.jpeg", width=200)
with col2:
    st.subheader("Excel Health & Nutrition - Class Booking")
with col3:
    if st.button("📅 Book Classes", width='stretch'):
        st.session_state.page = "booking"
        st.rerun()
with col4:
    if st.button("⚙️ Admin", width='stretch'):
        st.session_state.page = "admin"
        st.rerun()

st.markdown("---")

# Check connection
try:
    gc = get_gsheets_connection()
except Exception as e:
    st.error("⚠️ Google Sheets connection not configured. Please check setup instructions in sidebar.")

    with st.sidebar:
        st.markdown("""
        ### 🔧 Setup Instructions

        **Step 1: Create Google Sheet**
        1. Create a new Google Sheet
        2. Rename it (e.g., "PT Booking System")
        3. Create two sheets: "Classes" and "Bookings"

        **Classes sheet columns:**
        - Class_Name
        - Date
        - Time
        - Available_Spaces
        - Max_Capacity
        - Instructor

        **Bookings sheet columns:**
        - Booking_Time
        - Class_Name
        - Date
        - Student_Name
        - Student_Email

        **Step 2: Create Service Account**
        1. Go to [Google Cloud Console](https://console.cloud.google.com)
        2. Create new project
        3. Enable "Google Sheets API"
        4. Create Service Account (IAM & Admin → Service Accounts)
        5. Create Key (JSON format)
        6. Copy the service account email

        **Step 3: Share Sheet**
        - Share your Google Sheet with the service account email
        - Give "Editor" permissions

        **Step 4: Add to Streamlit Secrets**

        In Streamlit Cloud (Settings → Secrets):
        ```toml
        sheet_name = "PT Booking System"
        admin_password = "your_password"

        [gcp_service_account]
        type = "service_account"
        project_id = "your-project-id"
        private_key_id = "..."
        private_key = "-----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----\\n"
        client_email = "your-sa@project.iam.gserviceaccount.com"
        client_id = "..."
        auth_uri = "https://accounts.google.com/o/oauth2/auth"
        token_uri = "https://oauth2.googleapis.com/token"
        auth_provider_x509_cert_url = "https://www.googleapis.com/oauth2/v1/certs"
        client_x509_cert_url = "..."
        ```
        """)
    st.stop()

# ============================================
# BOOKING PAGE
# ============================================
if st.session_state.page == "booking":
    df = load_classes(gc)

    if df.empty:
        st.info("📋 No classes available yet. Check back soon!")
        st.stop()

    # Availability is derived live from the Bookings sheet, not a stored counter.
    df = compute_availability(df, load_bookings(gc))

    # Prepare data
    df['Date_Display'] = df['Date'].dt.strftime('%A, %B %d, %Y')

    # Filters
    col1, col2 = st.columns(2)

    with col1:
        class_types = sorted(df['Class_Name'].unique())
        selected_class = st.selectbox("Select Class Type", ["All Classes"] + list(class_types))

    with col2:
        min_date = df['Date'].min().date()
        max_date = df['Date'].max().date()
        date_range = st.date_input(
            "Filter by Date Range",
            value=(min_date, max_date),
            min_value=min_date,
            max_value=max_date
        )

    # Apply filters
    filtered_df = df.copy()

    if selected_class != "All Classes":
        filtered_df = filtered_df[filtered_df['Class_Name'] == selected_class]

    if len(date_range) == 2:
        filtered_df = filtered_df[
            (filtered_df['Date'].dt.date >= date_range[0]) &
            (filtered_df['Date'].dt.date <= date_range[1])
            ]

    filtered_df = filtered_df[filtered_df['Available'] > 0]
    filtered_df = (
        filtered_df
        .assign(_time_key=filtered_df['Time'].map(time_sort_key))
        .sort_values(['Date', '_time_key'])
        .drop(columns='_time_key')
    )

    st.markdown("---")
    st.subheader("📅 Available Classes")

    if filtered_df.empty:
        st.info("No available classes match your criteria")
    else:
        for idx, row in filtered_df.iterrows():
            with st.container():
                col1, col2, col3, col4 = st.columns([3, 2, 2, 2])

                with col1:
                    st.markdown(f"### {row['Class_Name']}")
                    st.markdown(f"**{row['Date_Display']}**")

                with col2:
                    st.markdown(f"⏰ **Time:** {row['Time']}")
                    st.markdown(f"👨‍🏫 **Instructor:** {row['Instructor']}")

                with col3:
                    spaces = int(row['Available'])
                    total = int(row['Max_Capacity'])
                    st.markdown(f"**Spaces:** {spaces}/{total}")

                    status = availability_status(spaces, total)
                    if status == 'available':
                        st.success("Available")
                    elif status == 'limited':
                        st.warning("Limited spots")
                    else:
                        st.error("Sold out")

                with col4:
                    if st.button("Book Now", key=f"book_{idx}"):
                        st.session_state[f'booking_{idx}'] = True

                if st.session_state.get(f'booking_{idx}', False):
                    with st.form(f"form_{idx}"):
                        st.markdown("#### Enter Your Details")
                        name = st.text_input("Full Name*")
                        email = st.text_input("Email*")

                        col_a, col_b = st.columns(2)
                        with col_a:
                            submit = st.form_submit_button("Confirm Booking", type="primary")
                        with col_b:
                            cancel = st.form_submit_button("Cancel")

                        if cancel:
                            st.session_state[f'booking_{idx}'] = False
                            st.rerun()

                        if submit:
                            if name and email:
                                success, message = save_booking(
                                    gc,
                                    row['Class_Name'],
                                    row['Date'].strftime('%Y-%m-%d'),
                                    name,
                                    email
                                )

                                if success:
                                    st.success(f"✅ {message}")
                                    st.balloons()
                                    st.session_state[f'booking_{idx}'] = False
                                    st.rerun()
                                else:
                                    st.error(f"❌ {message}")
                            else:
                                st.error("Please fill in all required fields")

                st.markdown("---")

    if st.button("🔄 Refresh"):
        st.cache_data.clear()
        st.rerun()

# ============================================
# ADMIN PAGE
# ============================================
elif st.session_state.page == "admin":

    if not st.session_state.authenticated:
        st.subheader("🔐 Admin Login")

        with st.form("login_form"):
            password = st.text_input("Password", type="password")
            submit = st.form_submit_button("Login")

            if submit:
                if password == ADMIN_PASSWORD:
                    st.session_state.authenticated = True
                    st.rerun()
                else:
                    st.error("Incorrect password")
        st.stop()

    st.subheader("⚙️ Admin Panel")

    if st.button("🚪 Logout"):
        st.session_state.authenticated = False
        st.rerun()

    tab1, tab2, tab3 = st.tabs(["📝 Manage Classes", "📊 View Bookings", "➕ Add Classes"])

    with tab1:
        st.markdown("### Current Classes")

        df = load_classes(gc)

        if not df.empty:
            display_df = df.copy()
            display_df['Date'] = display_df['Date'].dt.date

            edited_df = st.data_editor(
                display_df,
                num_rows="dynamic",
                width='stretch',
                column_config={
                    "Class_Name": st.column_config.TextColumn("Class Name", required=True),
                    "Date": st.column_config.DateColumn("Date", required=True),
                    "Time": st.column_config.TextColumn("Time", required=True),
                    "Available_Spaces": st.column_config.NumberColumn("Available Spaces", min_value=0),
                    "Max_Capacity": st.column_config.NumberColumn("Max Capacity", min_value=1),
                    "Instructor": st.column_config.TextColumn("Instructor")
                }
            )

            if st.button("💾 Save Changes", type="primary"):
                edited_df['Date'] = pd.to_datetime(edited_df['Date'])
                if save_classes_to_sheet(gc, edited_df):
                    st.success("Classes updated successfully!")
                    st.rerun()
        else:
            st.info("No classes yet. Add some in the 'Add Classes' tab!")

    with tab2:
        st.markdown("### All Bookings")

        bookings_df = load_bookings(gc)

        if bookings_df is None or bookings_df.empty:
            st.info("No bookings yet.")
        else:
            col1, col2 = st.columns(2)
            with col1:
                if 'Class_Name' in bookings_df.columns:
                    filter_class = st.multiselect(
                        "Filter by Class",
                        options=bookings_df['Class_Name'].unique()
                    )
                    if filter_class:
                        bookings_df = bookings_df[bookings_df['Class_Name'].isin(filter_class)]

            with col2:
                search_email = st.text_input("🔍 Search by Email")
                if search_email:
                    bookings_df = bookings_df[
                        bookings_df['Student_Email'].str.contains(search_email, case=False, na=False)]

            st.markdown("---")

            if bookings_df.empty:
                st.info("No bookings match your filters.")
            else:
                st.caption("Tick rows (or the header box to select all), then delete or export them.")

                # Map each displayed row back to its sheet position BEFORE resetting the
                # index: filtering preserves load_bookings' index, which is the sheet row
                # position (row 0 -> sheet row 2). The table's selection is positional.
                original_indices = bookings_df.index.tolist()
                display_df = bookings_df.reset_index(drop=True)

                event = st.dataframe(
                    display_df,
                    width='stretch',
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="multi-row",
                    key="bookings_table",
                    column_order=["Student_Name", "Student_Email", "Class_Name", "Date", "Booking_Time"],
                )
                selected = event.selection["rows"]

                col_del, col_exp = st.columns(2)
                with col_del:
                    if st.button(f"🗑️ Delete Selected ({len(selected)})",
                                 type="primary", disabled=not selected, width='stretch'):
                        st.session_state['confirm_bulk_delete'] = True
                with col_exp:
                    st.download_button(
                        f"📥 Export Selected ({len(selected)})",
                        data=bookings_to_excel(display_df.iloc[selected]),
                        file_name="bookings.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        disabled=not selected,
                        width='stretch',
                    )

                # Two-step confirmation, since bulk delete is destructive and frees spaces.
                if st.session_state.get('confirm_bulk_delete') and selected:
                    st.warning(f"Delete {len(selected)} booking(s)? This also frees their spaces "
                               f"and can't be undone.")
                    col_yes, col_no = st.columns(2)
                    with col_yes:
                        if st.button("✅ Confirm Delete", type="primary", width='stretch'):
                            target_rows = [original_indices[p] for p in selected]
                            success, message = delete_bookings_bulk(gc, target_rows)
                            st.session_state['confirm_bulk_delete'] = False
                            if success:
                                st.success(message)
                                st.rerun()
                            else:
                                st.error(message)
                    with col_no:
                        if st.button("Cancel", width='stretch'):
                            st.session_state['confirm_bulk_delete'] = False
                            st.rerun()

    with tab3:
        st.markdown("### Quick Add Class")

        with st.form("add_class_form"):
            col1, col2 = st.columns(2)

            with col1:
                class_name = st.text_input("Class Name*", placeholder="e.g., HIIT Training")
                date = st.date_input("Date*", value=datetime.now() + timedelta(days=1))
                time = st.time_input("Time*", value=datetime.strptime("09:00", "%H:%M").time())

            with col2:
                instructor = st.text_input("Instructor*", placeholder="e.g., John Smith")
                max_capacity = st.number_input("Max Capacity*", min_value=1, value=10)

            submit = st.form_submit_button("➕ Add Class", type="primary")

            if submit and class_name and instructor:
                class_data = {
                    'Class_Name': class_name,
                    'Date': date.strftime('%Y-%m-%d'),
                    'Time': time.strftime('%H:%M'),
                    'Available_Spaces': max_capacity,
                    'Max_Capacity': max_capacity,
                    'Instructor': instructor
                }
                if add_class_to_sheet(gc, class_data):
                    st.success(f"✅ Added {class_name}!")
                    st.rerun()

        st.markdown("---")
        st.markdown("### Bulk Add Classes")

        with st.form("bulk_add_form"):
            bulk_class_name = st.text_input("Class Name", placeholder="e.g., Yoga")
            bulk_instructor = st.text_input("Instructor", placeholder="e.g., Jane Doe")

            col1, col2, col3 = st.columns(3)
            with col1:
                start_date = st.date_input("Start Date", value=datetime.now() + timedelta(days=1))
            with col2:
                num_weeks = st.number_input("Number of Weeks", min_value=1, max_value=12, value=4)
            with col3:
                bulk_time = st.time_input("Time", value=datetime.strptime("10:00", "%H:%M").time())

            days_of_week = st.multiselect(
                "Days of Week",
                ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            )

            bulk_capacity = st.number_input("Max Capacity per Class", min_value=1, value=10)

            bulk_submit = st.form_submit_button("➕ Add Multiple Classes", type="primary")

            if bulk_submit and bulk_class_name and bulk_instructor and days_of_week:
                day_map = {
                    "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
                    "Friday": 4, "Saturday": 5, "Sunday": 6
                }

                current_date = start_date
                for week in range(num_weeks):
                    for day_name in days_of_week:
                        target_weekday = day_map[day_name]
                        days_ahead = target_weekday - current_date.weekday()
                        if days_ahead < 0:
                            days_ahead += 7

                        class_date = current_date + timedelta(days=days_ahead)

                        class_data = {
                            'Class_Name': bulk_class_name,
                            'Date': class_date.strftime('%Y-%m-%d'),
                            'Time': bulk_time.strftime('%H:%M'),
                            'Available_Spaces': bulk_capacity,
                            'Max_Capacity': bulk_capacity,
                            'Instructor': bulk_instructor
                        }
                        add_class_to_sheet(gc, class_data)

                    current_date += timedelta(weeks=1)

                st.success(f"✅ Added classes successfully!")
                st.rerun()