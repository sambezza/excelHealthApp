import streamlit as st
import pandas as pd
from datetime import datetime, timedelta
import gspread
from google.oauth2.service_account import Credentials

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


@st.cache_data(ttl=10)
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


@st.cache_data(ttl=10)
def load_bookings(_gc):
    """Load bookings from Google Sheets"""
    try:
        sheet = _gc.open(st.secrets["sheet_name"])
        worksheet = sheet.worksheet("Bookings")
        data = worksheet.get_all_values()

        if data and len(data) > 1:
            # Use first row as headers
            df = pd.DataFrame(data[1:], columns=data[0])
            return df
        return pd.DataFrame(columns=['Booking_Time', 'Class_Name', 'Date', 'Student_Name', 'Student_Email'])
    except:
        return pd.DataFrame(columns=['Booking_Time', 'Class_Name', 'Date', 'Student_Name', 'Student_Email'])


def save_booking(gc, class_name, date, student_name, student_email):
    """Save a booking to Google Sheets"""
    try:
        sheet = gc.open(st.secrets["sheet_name"])

        # Add to Bookings sheet
        bookings_ws = sheet.worksheet("Bookings")
        bookings_ws.append_row([
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            class_name,
            date,
            student_name,
            student_email
        ])

        # Update available spaces in Classes sheet
        classes_ws = sheet.worksheet("Classes")
        all_values = classes_ws.get_all_values()

        for idx, row in enumerate(all_values[1:], start=2):
            if row[0] == class_name and row[1] == date:
                current_spaces = int(row[3])
                if current_spaces > 0:
                    classes_ws.update_cell(idx, 4, current_spaces - 1)
                    st.cache_data.clear()
                    return True, "Booking successful!"
                else:
                    return False, "No spaces available"

        return False, "Class not found"
    except Exception as e:
        return False, f"Error: {str(e)}"


def delete_booking(gc, row_index):
    """Delete a booking from Google Sheets and restore available space"""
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

            # Restore available space in Classes sheet
            classes_ws = sheet.worksheet("Classes")
            all_classes = classes_ws.get_all_values()

            for idx, row in enumerate(all_classes[1:], start=2):
                if row[0] == class_name and row[1] == date:
                    current_spaces = int(row[3])
                    max_capacity = int(row[4])
                    if current_spaces < max_capacity:
                        classes_ws.update_cell(idx, 4, current_spaces + 1)
                    break

            st.cache_data.clear()
            return True, "Booking deleted successfully!"
        else:
            return False, "Booking not found"
    except Exception as e:
        return False, f"Error deleting booking: {str(e)}"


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

    filtered_df = filtered_df[filtered_df['Available_Spaces'] > 0]
    filtered_df = filtered_df.sort_values('Date')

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
                    spaces = int(row['Available_Spaces'])
                    total = int(row['Max_Capacity'])
                    st.markdown(f"**Spaces:** {spaces}/{total}")

                    if spaces > 5:
                        st.success("Available")
                    else:
                        st.warning("Limited spots")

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
                # Display bookings with delete option
                bookings_display = bookings_df.copy().reset_index(drop=True)

                for display_idx, row in bookings_display.iterrows():
                    col1, col2, col3, col4, col5 = st.columns([2, 2, 2, 2, 1])

                    with col1:
                        st.write(f"{row['Student_Name']}")
                    with col2:
                        st.write(row['Student_Email'])
                    with col3:
                        st.write(f"{row['Class_Name']}")
                    with col4:
                        st.write(f"{row['Date']} - Booked: {row['Booking_Time']}")
                    with col5:
                        # Find the actual row number in the original sheet
                        original_bookings = load_bookings(gc)
                        actual_row_idx = None

                        for orig_idx, orig_row in original_bookings.iterrows():
                            if (orig_row['Student_Email'] == row['Student_Email'] and
                                    orig_row['Class_Name'] == row['Class_Name'] and
                                    orig_row['Date'] == row['Date'] and
                                    orig_row['Booking_Time'] == row['Booking_Time']):
                                actual_row_idx = orig_idx
                                break

                        if actual_row_idx is not None and st.button("🗑️", key=f"delete_{display_idx}",
                                                                    help="Delete this booking"):
                            success, message = delete_booking(gc, actual_row_idx)
                            if success:
                                st.success(message)
                                st.rerun()
                            else:
                                st.error(message)

                    st.markdown("---")

                # Download option
                csv = bookings_df.to_csv(index=False)
                st.download_button(
                    "📥 Download Bookings (CSV)",
                    csv,
                    "bookings.csv",
                    "text/csv"
                )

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