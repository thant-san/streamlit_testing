import io
import json
import base64
import os
from datetime import datetime, timedelta

import streamlit as st
from groq import Groq
from dateutil import parser as date_parser
from dateutil import tz

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google_auth_oauthlib.flow import InstalledAppFlow
from google.oauth2.credentials import Credentials


# Scopes for Calendar (read/write) and Gmail (send email optional)
SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.send",
]


def get_groq_client() -> Groq:
    api_key = st.secrets.get("GROQ_API_KEY") or os.environ.get("GROQ_API_KEY")
    if not api_key:
        st.error("Missing GROQ_API_KEY in Streamlit secrets.")
        st.stop()
    return Groq(api_key=api_key)


def ensure_google_credentials() -> Credentials:
    """Run an interactive local OAuth flow to obtain user credentials.

    Requires a Google OAuth Client JSON uploaded via the UI (Installed/Desktop type works best).
    Credentials are cached in session for this run.
    """
    if "google_credentials" in st.session_state:
        return st.session_state["google_credentials"]

    uploaded = st.session_state.get("oauth_client_json")
    if not uploaded:
        st.info("Upload your Google OAuth client JSON and click Connect.")
        st.stop()

    try:
        flow = InstalledAppFlow.from_client_config(json.loads(uploaded), SCOPES)
        creds = flow.run_local_server(open_browser=True, prompt="consent")
        st.session_state["google_credentials"] = creds
        return creds
    except Exception as exc:
        st.error(f"OAuth failed: {exc}")
        st.stop()


def build_google_services(credentials: Credentials):
    calendar_service = build("calendar", "v3", credentials=credentials)
    gmail_service = build("gmail", "v1", credentials=credentials)
    return calendar_service, gmail_service


def extract_event_details(client: Groq, user_prompt: str) -> dict:
    system = (
        "You convert a natural language meeting request into strict JSON with these fields: "
        "title (string), description (string), attendees (array of valid emails), "
        "start_iso (ISO8601 datetime), end_iso (ISO8601 datetime), timezone (IANA tz like 'America/Los_Angeles'). "
        "If duration is given instead of end time, compute end time. Always return valid JSON only."
    )
    prompt = f"User request: {user_prompt}"
    chat_completion = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
    )
    content = chat_completion.choices[0].message.content
    # Be safe if model returns surrounding text; try to parse JSON from it
    try:
        details = json.loads(content)
    except json.JSONDecodeError:
        # Simple fallback: find first/last brace
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end > start:
            details = json.loads(content[start : end + 1])
        else:
            raise
    return details


def to_rfc3339(dt_like, timezone_hint: str | None = None) -> str:
    if isinstance(dt_like, str):
        dt = date_parser.parse(dt_like)
    elif isinstance(dt_like, datetime):
        dt = dt_like
    else:
        raise ValueError("Unsupported datetime input")
    if not dt.tzinfo:
        # naive -> localize with provided timezone or UTC
        tz = timezone_hint or "UTC"
        # dateutil can't localize by IANA directly without pytz/zoneinfo; rely on date string having offset
        # If no tz, assume UTC
        return dt.replace(tzinfo=tz.UTC).isoformat()
    return dt.isoformat()


def check_freebusy(calendar_service, start_iso: str, end_iso: str, calendar_id: str = "primary") -> bool:
    body = {
        "timeMin": start_iso,
        "timeMax": end_iso,
        "items": [{"id": calendar_id}],
    }
    resp = calendar_service.freebusy().query(body=body).execute()
    cal = resp.get("calendars", {}).get(calendar_id, {})
    busy = cal.get("busy", [])
    return len(busy) == 0


def create_event(calendar_service, details: dict, calendar_id: str = "primary") -> dict:
    event_body = {
        "summary": details.get("title") or "Untitled Meeting",
        "description": details.get("description") or "",
        "start": {"dateTime": details["start_iso"]},
        "end": {"dateTime": details["end_iso"]},
        "attendees": [{"email": a} for a in details.get("attendees", []) if a],
        "conferenceData": {"createRequest": {"requestId": f"st-{int(datetime.utcnow().timestamp())}"}},
    }
    event = (
        calendar_service.events()
        .insert(calendarId=calendar_id, body=event_body, conferenceDataVersion=1, sendUpdates="all")
        .execute()
    )
    return event


def send_confirmation_email(gmail_service, to_emails: list[str], subject: str, body: str):
    if not to_emails:
        return
    from email.mime.text import MIMEText
    message = MIMEText(body)
    message["to"] = ",".join(to_emails)
    message["subject"] = subject
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    gmail_service.users().messages().send(userId="me", body={"raw": raw}).execute()


st.set_page_config(page_title="Google Calendar Agent", page_icon="📅")
st.title("📅 Google Calendar & Gmail Agent")

st.markdown(
    "Provide a natural-language request. The agent will check your Calendar for availability and create the event if you're free."
)

with st.expander("Step 1: Upload Google OAuth Client JSON", expanded=True):
    uploaded_file = st.file_uploader(
        "Upload OAuth client JSON (Desktop or Web app)", type=["json"], accept_multiple_files=False
    )
    if uploaded_file is not None:
        try:
            config_text = uploaded_file.read().decode("utf-8")
            # Validate JSON
            _ = json.loads(config_text)
            st.session_state["oauth_client_json"] = config_text
            st.success("OAuth client loaded.")
        except Exception as exc:
            st.error(f"Invalid JSON: {exc}")


connected = False
if st.button("Connect Google"):
    creds = ensure_google_credentials()
    connected = True if creds and creds.valid else False

if "google_credentials" in st.session_state:
    creds_obj = st.session_state["google_credentials"]
    connected = True if creds_obj and creds_obj.valid else False

st.markdown(f"Status: {'✅ Connected' if connected else '🔴 Not connected'}")

st.divider()

user_prompt = st.text_area(
    "Describe the meeting (e.g., 'Meet John tomorrow at 2pm for 45 minutes about Q3 KPIs, invite john@example.com')",
    height=120,
)

timezone_input = st.text_input("Your timezone (IANA, e.g., America/Los_Angeles)", value="UTC")

if st.button("Create Appointment"):
    if not connected:
        st.error("Connect Google first.")
        st.stop()

    if not user_prompt.strip():
        st.error("Please enter a meeting description.")
        st.stop()

    client = get_groq_client()
    try:
        details = extract_event_details(client, user_prompt)
    except Exception as exc:
        st.error(f"Failed to extract event details: {exc}")
        st.stop()

    # Ensure ISO datetimes and timezone
    try:
        details["start_iso"] = to_rfc3339(details.get("start_iso"), timezone_input)
        details["end_iso"] = to_rfc3339(details.get("end_iso"), timezone_input)
    except Exception as exc:
        st.error(f"Invalid date/time: {exc}")
        st.stop()

    try:
        calendar_service, gmail_service = build_google_services(st.session_state["google_credentials"])
        is_free = check_freebusy(calendar_service, details["start_iso"], details["end_iso"]) 
        if not is_free:
            st.warning("You're busy during that time. No event created.")
            st.json(details)
            st.stop()

        event = create_event(calendar_service, details)
        st.success("Event created!")
        html_link = event.get("htmlLink")
        if html_link:
            st.markdown(f"Event link: [{html_link}]({html_link})")
        st.json({"created_event": {"id": event.get("id"), "htmlLink": html_link}})

        # Optional email notification
        try:
            to_list = details.get("attendees", [])
            subject = f"Invite: {details.get('title', 'Meeting')}"
            body = (
                f"You are invited to: {details.get('title', 'Meeting')}\n\n"
                f"When: {details['start_iso']} to {details['end_iso']} ({timezone_input})\n"
                f"Details: {details.get('description','')}\n\n"
                f"Calendar link: {html_link or ''}"
            )
            send_confirmation_email(gmail_service, to_list, subject, body)
        except HttpError as mail_err:
            st.warning(f"Event created but email failed: {mail_err}")
    except HttpError as err:
        st.error(f"Google API error: {err}")
    except Exception as exc:
        st.error(f"Unexpected error: {exc}")

