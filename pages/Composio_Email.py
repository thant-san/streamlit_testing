import os
import json
import base64

import streamlit as st

try:
    from composio import Composio
except Exception as exc:  # pragma: no cover
    Composio = None  # type: ignore

try:
    from openai import OpenAI
except Exception as exc:  # pragma: no cover
    OpenAI = None  # type: ignore


st.set_page_config(page_title="Composio Gmail Sender", page_icon="✉️")
st.title("✉️ Send Email via Composio + OpenAI")

st.markdown(
    "This page connects your Gmail via Composio OAuth and lets you send an email using an AI tool call."
)


def get_composio_client() -> Composio:
    api_key = st.secrets.get("COMPOSIO_API_KEY") or os.environ.get("COMPOSIO_API_KEY")
    if not api_key:
        st.error("Missing COMPOSIO_API_KEY in secrets or environment.")
        st.stop()
    if Composio is None:
        st.error("Missing 'composio' package. Please install requirements.")
        st.stop()
    return Composio(api_key=api_key)


def get_openai_client() -> OpenAI:
    api_key = st.secrets.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        st.error("Missing OPENAI_API_KEY in secrets or environment.")
        st.stop()
    if OpenAI is None:
        st.error("Missing 'openai' package. Please install requirements.")
        st.stop()
    return OpenAI(api_key=api_key)


with st.expander("Step 1: Configure and connect your Gmail (Composio OAuth)", expanded=True):
    default_auth_config_id = "ac_LWCqYV-0VfOi"
    auth_config_id = st.text_input("Composio Auth Config ID", value=default_auth_config_id)
    user_email = st.text_input("Your Google account email (used as user_id)", value="")

    if st.button("Connect Gmail via Composio"):
        if not user_email.strip():
            st.error("Enter your Google account email.")
            st.stop()
        composio = get_composio_client()
        with st.spinner("Creating OAuth request..."):
            try:
                connection_request = composio.connected_accounts.initiate(
                    user_id=user_email,
                    auth_config_id=auth_config_id,
                )
                st.session_state["composio_connection_request"] = connection_request
                st.session_state["composio_user_email"] = user_email
                st.success("OAuth link generated. Please open the link below, complete the flow, then return here.")
                st.markdown(f"[Open OAuth Link]({connection_request.redirect_url})")
            except Exception as exc:
                st.error(f"Failed to initiate OAuth: {exc}")

    if st.button("Wait for connection (after completing OAuth)"):
        connection_request = st.session_state.get("composio_connection_request")
        if not connection_request:
            st.error("No active connection request found. Click 'Connect Gmail via Composio' first.")
        else:
            with st.spinner("Waiting for Composio to confirm the connection..."):
                try:
                    connected_account = connection_request.wait_for_connection()
                    st.session_state["composio_connected"] = True
                    st.success("Gmail account connected via Composio ✅")
                except Exception as exc:
                    st.error(f"Failed while waiting for connection: {exc}")


connected = st.session_state.get("composio_connected", False)
st.markdown(f"Status: {'✅ Connected' if connected else '🔴 Not connected'}")

st.divider()

st.subheader("Step 2: Compose and send email")

sender_email = st.text_input("Sender (your connected Gmail address)", value=st.session_state.get("composio_user_email", ""))
recipient_email = st.text_input("Recipient email", value="")
subject = st.text_input("Subject", value="Hello from Composio 👋🏻")
body = st.text_area("Body", value="Congratulations on sending your first email using AI Agents and Composio!", height=160)
attachment_file = st.file_uploader("Attachment (optional)", type=None, accept_multiple_files=False)


def build_user_instruction(recipient_email: str, subject: str, body: str, attachment_tuple: tuple[str, str] | None):
    attach_text = ""
    if attachment_tuple is not None:
        filename, b64_content = attachment_tuple
        # Note: The Composio tool schema determines how attachments should be passed.
        # We include filename and base64 content in the instruction so the tool can use it.
        attach_text = f" Include an attachment named '{filename}' with the provided base64 content."
        return (
            f"Send an email to {recipient_email} with the subject '{subject}' and the body '{body}'. "
            f"Attachment base64 for {filename}: {b64_content}." + attach_text
        )
    return (
        f"Send an email to {recipient_email} with the subject '{subject}' and "
        f"the body '{body}'."
    )


if st.button("Send Email via AI"):
    if not connected:
        st.error("Please connect your Gmail via Composio first.")
        st.stop()

    if not sender_email or not recipient_email or not subject or not body:
        st.error("Please fill in sender, recipient, subject, and body.")
        st.stop()

    composio = get_composio_client()
    openai_client = get_openai_client()

    # Prepare toolset
    try:
        tools = composio.tools.get(user_id=sender_email, tools=["GMAIL_SEND_EMAIL"])
    except Exception as exc:
        st.error(f"Failed to load Composio Gmail tools: {exc}")
        st.stop()

    # Prepare attachment content if provided
    attachment_tuple = None
    if attachment_file is not None:
        try:
            raw = attachment_file.read()
            b64 = base64.b64encode(raw).decode()
            attachment_tuple = (attachment_file.name, b64)
        except Exception as exc:
            st.warning(f"Failed to read attachment: {exc}")

    user_instruction = build_user_instruction(
        recipient_email=recipient_email,
        subject=subject,
        body=body,
        attachment_tuple=attachment_tuple,
    )

    # Build messages for the LLM to trigger the tool call
    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": user_instruction},
    ]

    try:
        with st.spinner("Calling OpenAI to prepare the Gmail tool call..."):
            response = openai_client.chat.completions.create(
                model="gpt-4o",
                tools=tools,
                messages=messages,
            )
    except Exception as exc:
        st.error(f"OpenAI call failed: {exc}")
        st.stop()

    try:
        with st.spinner("Executing Composio Gmail tool call..."):
            result = composio.provider.handle_tool_calls(response=response, user_id=sender_email)
        st.success("Email sent successfully!")
        st.json(result)
    except Exception as exc:
        st.error(f"Failed to execute Gmail tool: {exc}")

