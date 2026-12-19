"""Streamlit frontend for AgentX (Phase 7: Full Backend Integration)."""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv
import httpx
import streamlit as st

load_dotenv()

APP_NAME = os.getenv("APP_NAME", "AgentX")
BACKEND_HOST = os.getenv("BACKEND_HOST", "127.0.0.1")
BACKEND_PORT = os.getenv("BACKEND_PORT", "8000")
BACKEND_URL = (os.getenv("BACKEND_URL") or f"http://{BACKEND_HOST}:{BACKEND_PORT}").strip().rstrip("/")
BACKEND_TIMEOUT = float(os.getenv("BACKEND_TIMEOUT", "90.0"))
MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10"))

_SUPPORTED_TOOLS = (
    ("Python Execution", "Generate & run Python in Docker (`execute_python`)"),
    ("PowerPoint", "Create `.pptx` decks (`create_powerpoint`)"),
    ("Word Documents", "Create `.docx` reports (`create_word_document`)"),
    ("Excel Workbooks", "Create `.xlsx` with formulas (`create_excel`)"),
    ("File Analysis", "Upload & query CSV/TXT (`read_uploaded_file`)"),
    ("General Chat", "Direct AI answers (`plain_response`)"),
)


def _new_conversation_id() -> str:
    return f"session_{uuid4().hex[:10]}"


def _init_session_state() -> None:
    if "sessions" not in st.session_state:
        first_id = _new_conversation_id()
        st.session_state.sessions = {
            first_id: {"title": "New conversation", "messages": [], "selected_file_id": None}
        }
        st.session_state.active_conversation_id = first_id
    if "active_conversation_id" not in st.session_state or (
        st.session_state.active_conversation_id not in st.session_state.sessions
    ):
        first_id = _new_conversation_id()
        st.session_state.sessions[first_id] = {
            "title": "New conversation",
            "messages": [],
            "selected_file_id": None,
        }
        st.session_state.active_conversation_id = first_id
    if "uploaded_files" not in st.session_state:
        # Maps file_id -> upload metadata dict returned by FastAPI
        st.session_state.uploaded_files = {}


def _current_session() -> dict[str, Any]:
    return st.session_state.sessions[st.session_state.active_conversation_id]


def _check_backend_health() -> dict[str, Any] | None:
    try:
        resp = httpx.get(f"{BACKEND_URL}/health", timeout=3.0)
        if resp.status_code == 200:
            return resp.json()
    except httpx.HTTPError:
        return None
    return None


def _clear_backend_session(conversation_id: str) -> None:
    try:
        httpx.delete(f"{BACKEND_URL}/agent/sessions/{conversation_id}", timeout=5.0)
    except httpx.HTTPError:
        # Clearing UI still succeeds even if backend is temporarily unreachable.
        pass


def _upload_file_to_backend(uploaded_file) -> tuple[dict[str, Any] | None, str | None]:
    mime_type = uploaded_file.type or "application/octet-stream"
    files = {"file": (uploaded_file.name, uploaded_file.getvalue(), mime_type)}
    try:
        resp = httpx.post(f"{BACKEND_URL}/files/upload", files=files, timeout=30.0)
    except httpx.TimeoutException:
        return None, f"Upload timed out contacting {BACKEND_URL}."
    except httpx.ConnectError:
        return None, f"Cannot connect to backend at {BACKEND_URL}. Verify FastAPI is running."
    except httpx.HTTPError as exc:
        return None, f"Upload failed while contacting backend: {exc}"

    try:
        body = resp.json()
    except ValueError:
        return None, f"Backend returned an invalid non-JSON response (HTTP {resp.status_code})."

    if resp.status_code == 200 and body.get("success"):
        return body, None
    return None, body.get("detail") or f"Upload failed (HTTP {resp.status_code})."


def _send_agent_message(
    message: str,
    *,
    conversation_id: str,
    file_id: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "message": message,
        "conversation_id": conversation_id,
        "file_id": file_id,
    }
    try:
        resp = httpx.post(f"{BACKEND_URL}/agent/chat", json=payload, timeout=BACKEND_TIMEOUT)
    except httpx.TimeoutException:
        return {
            "success": False,
            "status": "error",
            "message": f"Request timed out after {BACKEND_TIMEOUT:.0f}s waiting for the backend.",
        }
    except httpx.ConnectError:
        return {
            "success": False,
            "status": "error",
            "message": f"Cannot connect to AgentX backend at {BACKEND_URL}. Start FastAPI and retry.",
        }
    except httpx.HTTPError as exc:
        return {
            "success": False,
            "status": "error",
            "message": f"Network error while contacting backend: {exc}",
        }

    try:
        return resp.json()
    except ValueError:
        return {
            "success": False,
            "status": "error",
            "message": f"Backend returned an invalid JSON response (HTTP {resp.status_code}).",
        }


def _render_tool_details(msg: dict[str, Any]) -> None:
    tool_name = msg.get("tool_name")
    status = msg.get("status")
    tool_output = msg.get("tool_output") if isinstance(msg.get("tool_output"), dict) else {}

    if tool_name:
        st.caption(f"Tool: `{tool_name}` · Status: `{status or 'unknown'}`")

    # Python code execution results (generated code, stdout, stderr, attempts)
    if tool_name == "execute_python" and tool_output:
        generated_code = tool_output.get("generated_code")
        stdout_text = tool_output.get("stdout")
        stderr_text = tool_output.get("stderr")
        attempts = tool_output.get("attempts")
        exec_time = tool_output.get("execution_time")

        if generated_code:
            with st.expander("Generated Python Code", expanded=True):
                st.code(generated_code, language="python")
        if stdout_text:
            with st.expander("Execution Output (stdout)", expanded=True):
                st.code(stdout_text, language="text")
        if stderr_text:
            with st.expander("Execution Error (stderr)", expanded=not tool_output.get("success", False)):
                st.code(stderr_text, language="text")
        if attempts is not None:
            meta_line = f"Attempts: `{attempts}`"
            if exec_time is not None:
                meta_line += f" · Execution time: `{exec_time:.2f}s`"
            st.caption(meta_line)

    # Generated Office document download control
    download_url = msg.get("download_url")
    filename = msg.get("filename")
    file_type = msg.get("file_type")
    if download_url:
        label_type = f" ({file_type.upper()})" if file_type else ""
        st.markdown(f"**Generated file:** `{filename or 'file'}`{label_type}")
        st.link_button(
            f"Download {filename or 'file'}",
            f"{BACKEND_URL}{download_url}",
        )

    # File analysis metadata
    analysis_meta = msg.get("analysis_metadata")
    if analysis_meta:
        with st.expander("File Analysis Metadata"):
            st.json(analysis_meta)


def _store_assistant_message(session: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    tool_result = result.get("tool_result") if isinstance(result.get("tool_result"), dict) else {}
    tool_output = tool_result.get("output") if isinstance(tool_result.get("output"), dict) else {}
    tool_name = result.get("tool_name")
    entry: dict[str, Any] = {
        "role": "assistant",
        "success": bool(result.get("success", False)),
        "content": result.get("message") or "No response returned.",
        "tool_name": tool_name,
        "status": result.get("status"),
        "download_url": result.get("download_url"),
        "filename": result.get("filename"),
        "file_type": result.get("file_type"),
        "tool_output": tool_output if tool_name == "execute_python" else None,
        "analysis_metadata": (
            tool_output.get("metadata") if tool_name == "read_uploaded_file" else None
        ),
    }
    session["messages"].append(entry)
    return entry


def main() -> None:
    st.set_page_config(
        page_title=f"{APP_NAME} - AI Assistant",
        page_icon="🤖",
        layout="wide",
    )
    _init_session_state()

    active_id = st.session_state.active_conversation_id
    active_session = _current_session()

    with st.sidebar:
        st.title(f"🤖 {APP_NAME}")
        st.caption("Intelligent AI Assistant for Code Execution & Office Automation")
        st.divider()

        health = _check_backend_health()
        if health:
            st.success(f"Backend connected (`{health.get('phase', 'ready')}`)")
            st.caption(f"Model: `{health.get('model_id', 'unknown')}`")
        else:
            st.error(f"Backend unreachable at `{BACKEND_URL}`")

        col_new, col_clear = st.columns(2)
        with col_new:
            if st.button("New Chat", use_container_width=True):
                new_id = _new_conversation_id()
                st.session_state.sessions[new_id] = {
                    "title": "New conversation",
                    "messages": [],
                    "selected_file_id": None,
                }
                st.session_state.active_conversation_id = new_id
                st.rerun()
        with col_clear:
            if st.button("Clear Chat", use_container_width=True):
                _clear_backend_session(active_id)
                active_session["messages"] = []
                active_session["selected_file_id"] = None
                active_session["title"] = "New conversation"
                st.rerun()

        st.divider()
        st.subheader("Conversations")
        session_ids = list(st.session_state.sessions.keys())[::-1]

        def _format_session(cid: str) -> str:
            title = st.session_state.sessions[cid]["title"]
            count = len(st.session_state.sessions[cid]["messages"])
            return f"{title} ({count})"

        chosen_cid = st.selectbox(
            "Session history",
            options=session_ids,
            index=session_ids.index(active_id),
            format_func=_format_session,
            label_visibility="collapsed",
        )
        if chosen_cid != active_id:
            st.session_state.active_conversation_id = chosen_cid
            st.rerun()

        st.divider()
        st.subheader("File Upload (CSV / TXT)")
        st.caption(f"Max size: {MAX_UPLOAD_SIZE_MB} MB")

        uploader = st.file_uploader(
            "Choose a CSV or TXT file",
            type=["csv", "txt"],
            accept_multiple_files=False,
            key="agentx_file_uploader",
        )
        if uploader is not None and st.button("Upload File", type="primary", use_container_width=True):
            with st.spinner("Uploading and validating file..."):
                record, error = _upload_file_to_backend(uploader)
            if error:
                st.error(error)
            elif record:
                fid = record["file_id"]
                st.session_state.uploaded_files[fid] = record
                active_session["selected_file_id"] = fid
                st.success(f"Uploaded `{record['filename']}` (`{fid}`)")

        if st.session_state.uploaded_files:
            file_options: list[str | None] = [None] + list(st.session_state.uploaded_files.keys())

            def _format_file(fid: str | None) -> str:
                if fid is None:
                    return "None (general chat)"
                rec = st.session_state.uploaded_files[fid]
                return f"{rec['filename']} ({fid})"

            current_file_idx = (
                file_options.index(active_session["selected_file_id"])
                if active_session["selected_file_id"] in file_options
                else 0
            )
            chosen_fid = st.selectbox(
                "Active file context",
                options=file_options,
                index=current_file_idx,
                format_func=_format_file,
            )
            active_session["selected_file_id"] = chosen_fid

            if chosen_fid is not None:
                rec = st.session_state.uploaded_files[chosen_fid]
                meta = rec.get("metadata", {})
                st.info(
                    f"**{rec['filename']}** (`{rec['file_type'].upper()}`)\n\n"
                    f"ID: `{rec['file_id']}` · Size: `{rec['size_bytes']:,}` bytes"
                )
                if rec["file_type"] == "csv":
                    st.caption(
                        f"Rows: {meta.get('row_count', 0)} · Columns: {', '.join(meta.get('column_names', []))}"
                    )
                else:
                    st.caption(
                        f"Lines: {meta.get('line_count', 0)} · Words: {meta.get('word_count', 0)}"
                    )

        st.divider()
        with st.expander("Supported Tools"):
            for label, desc in _SUPPORTED_TOOLS:
                st.markdown(f"- **{label}:** {desc}")

    st.title(APP_NAME)
    st.caption(
        "Ask general questions, run Python code in Docker, generate PowerPoint/Word/Excel files, "
        "or upload CSV/TXT files for analysis."
    )

    active_fid = active_session.get("selected_file_id")
    if active_fid and active_fid in st.session_state.uploaded_files:
        active_rec = st.session_state.uploaded_files[active_fid]
        st.info(
            f"Active file attached: **{active_rec['filename']}** (`{active_fid}`). "
            "Your questions will use this file context until cleared or switched."
        )

    # Render conversation messages
    if not active_session["messages"]:
        st.markdown(
            "**Try asking:**\n"
            "- *Explain how RAG works.*\n"
            "- *Write a Python program to calculate factorial of 5.*\n"
            "- *Create a 5-slide presentation about Generative AI.*\n"
            "- *Prepare a Word report about AI chatbots.*\n"
            "- *Create an employee salary Excel sheet with totals.*"
        )
    else:
        for msg in active_session["messages"]:
            with st.chat_message(msg["role"]):
                if msg["role"] == "assistant" and not msg.get("success", True):
                    st.error(msg["content"])
                else:
                    st.markdown(msg["content"])
                if msg["role"] == "assistant":
                    _render_tool_details(msg)

    st.divider()

    # Explicit chat input box + Send button
    with st.form(key="agentx_chat_form", clear_on_submit=True):
        user_input = st.text_input(
            "Message AgentX",
            placeholder="Ask a question, request a document, run Python, or query your uploaded file...",
            label_visibility="collapsed",
        )
        _, col_send = st.columns([5, 1])
        with col_send:
            submitted = st.form_submit_button("Send", type="primary", use_container_width=True)

    if submitted and user_input.strip():
        cleaned = user_input.strip()
        if active_session["title"] == "New conversation":
            active_session["title"] = cleaned[:36] + ("..." if len(cleaned) > 36 else "")

        active_session["messages"].append({"role": "user", "content": cleaned})
        with st.spinner("Processing your request..."):
            result = _send_agent_message(
                cleaned,
                conversation_id=active_id,
                file_id=active_session.get("selected_file_id"),
            )
        _store_assistant_message(active_session, result)
        st.rerun()


if __name__ == "__main__":
    main()
