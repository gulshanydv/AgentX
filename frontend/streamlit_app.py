"""Production light-mode Streamlit frontend for AgentX."""

from __future__ import annotations

import os
import time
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

_SUPPORTED_TOOLS: tuple[tuple[str, str, str], ...] = (
    (":material/terminal:", "Python execution", "Generate & run Python in Docker (`execute_python`)"),
    (":material/slideshow:", "PowerPoint decks", "Create styled `.pptx` slides (`create_powerpoint`)"),
    (":material/description:", "Word documents", "Create structured `.docx` reports (`create_word_document`)"),
    (":material/table_chart:", "Excel workbooks", "Create `.xlsx` sheets with formulas (`create_excel`)"),
    (":material/folder_open:", "File analysis", "Upload & query CSV or TXT files (`read_uploaded_file`)"),
    (":material/chat:", "General chat", "Direct reasoning & Q&A (`plain_response`)"),
)

_TOOL_LABELS: dict[str, tuple[str, str]] = {
    "execute_python": ("Python sandbox", ":material/terminal:"),
    "create_powerpoint": ("PowerPoint generator", ":material/slideshow:"),
    "create_word_document": ("Word generator", ":material/description:"),
    "create_excel": ("Excel generator", ":material/table_chart:"),
    "read_uploaded_file": ("File analyzer", ":material/folder_open:"),
    "plain_response": ("Direct response", ":material/chat:"),
}

_FILE_TYPE_ICONS: dict[str, str] = {
    "pptx": ":material/slideshow:",
    "docx": ":material/description:",
    "xlsx": ":material/table_chart:",
    "csv": ":material/table_chart:",
    "txt": ":material/article:",
}

_CAPABILITY_CARDS: tuple[dict[str, str], ...] = (
    {
        "icon": ":material/terminal:",
        "title": "Run Python in Docker",
        "desc": "Generate, validate, and execute isolated Python scripts with automatic error fixing.",
        "cta": "Run factorial example",
        "prompt": "Write a Python program to calculate factorial of 5 and run it.",
        "key": "starter_python",
    },
    {
        "icon": ":material/slideshow:",
        "title": "Create presentations",
        "desc": "Build widescreen 16:9 PowerPoint decks with structured slides and speaker notes.",
        "cta": "Create AI slide deck",
        "prompt": "Create a 5-slide presentation about Generative AI.",
        "key": "starter_pptx",
    },
    {
        "icon": ":material/table_chart:",
        "title": "Generate Office files",
        "desc": "Produce formatted Word reports and Excel workbooks with real formulas.",
        "cta": "Build salary workbook",
        "prompt": "Create an employee salary Excel sheet with totals and averages.",
        "key": "starter_xlsx",
    },
    {
        "icon": ":material/auto_awesome:",
        "title": "Explain & reason",
        "desc": "Ask technical questions, draft documentation, or analyze uploaded CSV and TXT files.",
        "cta": "Explain how RAG works",
        "prompt": "Explain how Retrieval-Augmented Generation (RAG) works in clear steps.",
        "key": "starter_rag",
    },
)

_QUICK_PROMPTS: dict[str, str] = {
    ":material/article: Draft Word report": "Prepare a Word report about AI chatbots in enterprise support.",
    ":material/code: Fibonacci script": "Write and execute a Python script that prints the first 10 Fibonacci numbers.",
    ":material/insights: Compare REST vs GraphQL": "Compare REST and GraphQL APIs with a concise summary table.",
    ":material/slideshow: Cloud security deck": "Create a 4-slide PowerPoint presentation on cloud security best practices.",
}

_FOLLOWUPS_BY_TOOL: dict[str | None, dict[str, str]] = {
    "execute_python": {
        ":material/bug_report: Add edge-case tests": "Extend that Python code to include basic edge-case tests and run them.",
        ":material/description: Explain the code": "Explain how the Python code you just ran works line by line.",
    },
    "create_powerpoint": {
        ":material/description: Make a Word summary": "Create a matching Word report summarizing that presentation.",
        ":material/edit: Suggest slide improvements": "Suggest ways to improve those slides for an executive audience.",
    },
    "create_word_document": {
        ":material/slideshow: Turn into slides": "Create a concise 5-slide PowerPoint summary of that Word report.",
        ":material/table_chart: Add metrics table": "Create an Excel workbook with sample KPIs matching that report.",
    },
    "create_excel": {
        ":material/description: Write executive summary": "Prepare a short Word report interpreting the metrics in that Excel workbook.",
        ":material/insights: Suggest charts": "Suggest the best charts and formulas to add to that workbook.",
    },
    "read_uploaded_file": {
        ":material/insights: Highlight key takeaways": "Summarize the top 5 insights from the attached file.",
        ":material/table_chart: Check data quality": "Check the attached file for missing values, outliers, or anomalies.",
    },
    None: {
        ":material/code: Show a Python example": "Write and run a short Python example illustrating that concept.",
        ":material/slideshow: Create a slide deck": "Create a 4-slide presentation summarizing what we just discussed.",
    },
}


def _new_id() -> str:
    return uuid4().hex[:10]


def _new_conversation_id() -> str:
    return f"session_{_new_id()}"


def _new_session_record() -> dict[str, Any]:
    return {
        "title": "New conversation",
        "messages": [],
        "selected_file_id": None,
    }


def _init_session_state() -> None:
    if "sessions" not in st.session_state or not st.session_state.sessions:
        first_id = _new_conversation_id()
        st.session_state.sessions = {first_id: _new_session_record()}
        st.session_state.active_conversation_id = first_id
    if "active_conversation_id" not in st.session_state or (
        st.session_state.active_conversation_id not in st.session_state.sessions
    ):
        st.session_state.active_conversation_id = next(iter(st.session_state.sessions.keys()))
    if "uploaded_files" not in st.session_state:
        st.session_state.uploaded_files = {}
    if "pending_prompt" not in st.session_state:
        st.session_state.pending_prompt = None
    if "retry_prompt" not in st.session_state:
        st.session_state.retry_prompt = None


def _current_session() -> dict[str, Any]:
    return st.session_state.sessions[st.session_state.active_conversation_id]


def _start_new_chat() -> None:
    active_session = _current_session()
    if not active_session["messages"]:
        return
    new_id = _new_conversation_id()
    st.session_state.sessions[new_id] = _new_session_record()
    st.session_state.active_conversation_id = new_id


def _open_chat(conversation_id: str) -> None:
    if conversation_id in st.session_state.sessions:
        st.session_state.active_conversation_id = conversation_id


def _clear_active_chat() -> None:
    active_id = st.session_state.active_conversation_id
    _clear_backend_session(active_id)
    active_session = _current_session()
    active_session["messages"] = []
    active_session["selected_file_id"] = None
    active_session["title"] = "New conversation"


def _queue_prompt(prompt: str) -> None:
    st.session_state.pending_prompt = prompt


def _queue_retry(prompt: str) -> None:
    st.session_state.retry_prompt = prompt


def _detach_active_file() -> None:
    _current_session()["selected_file_id"] = None


def _notify_feedback(message_id: str) -> None:
    if st.session_state.get(f"feedback_{message_id}") is not None:
        st.toast("Thanks for your feedback.", icon=":material/thumb_up:")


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


def _store_assistant_message(
    session: dict[str, Any],
    result: dict[str, Any],
    *,
    elapsed_seconds: float | None = None,
) -> dict[str, Any]:
    tool_result = result.get("tool_result") if isinstance(result.get("tool_result"), dict) else {}
    tool_output = tool_result.get("output") if isinstance(tool_result.get("output"), dict) else {}
    tool_name = result.get("tool_name")
    entry: dict[str, Any] = {
        "id": _new_id(),
        "role": "assistant",
        "success": bool(result.get("success", False)),
        "content": result.get("message") or "No response returned.",
        "tool_name": tool_name,
        "status": result.get("status"),
        "error": result.get("error"),
        "download_url": result.get("download_url"),
        "filename": result.get("filename"),
        "file_type": result.get("file_type"),
        "tool_output": tool_output if tool_name == "execute_python" else None,
        "analysis_metadata": (
            tool_output.get("metadata") if tool_name == "read_uploaded_file" else None
        ),
        "elapsed_seconds": elapsed_seconds,
    }
    session["messages"].append(entry)
    return entry


def _format_transcript(session: dict[str, Any]) -> str:
    lines: list[str] = [f"# {session['title']}", ""]
    for msg in session["messages"]:
        speaker = "You" if msg["role"] == "user" else APP_NAME
        lines.append(f"### {speaker}")
        lines.append(msg.get("content", ""))
        tool_output = msg.get("tool_output")
        if msg.get("tool_name") == "execute_python" and isinstance(tool_output, dict):
            code = tool_output.get("generated_code")
            stdout = tool_output.get("stdout")
            if code:
                lines.extend(["", "```python", code, "```"])
            if stdout:
                lines.extend(["", "Output:", "```text", stdout, "```"])
        if msg.get("filename"):
            lines.append(f"\n*Generated file:* `{msg['filename']}`")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _render_tool_badge(tool_name: str | None, status: str | None) -> str:
    label, icon = _TOOL_LABELS.get(tool_name or "", (tool_name or "Assistant", ":material/bolt:"))
    if status == "error":
        return f":red-badge[{icon} {label}]"
    return f":blue-badge[{icon} {label}]"


def _render_execution_timeline(msg: dict[str, Any]) -> None:
    tool_name = msg.get("tool_name")
    elapsed = msg.get("elapsed_seconds")
    if not tool_name and elapsed is None:
        return

    label, _ = _TOOL_LABELS.get(tool_name or "", (tool_name or "Request", ":material/bolt:"))
    elapsed_text = f" · {elapsed:.1f}s" if isinstance(elapsed, (int, float)) else ""
    summary = (
        f"Completed {label.lower()}{elapsed_text}"
        if msg.get("success", True)
        else f"Failed during {label.lower()}{elapsed_text}"
    )
    state = "complete" if msg.get("success", True) else "error"

    with st.status(summary, type="compact", state=state):
        with st.status("Tool routing", type="step", state="complete"):
            st.markdown(f"Selected `{tool_name or 'plain_response'}` · Status: `{msg.get('status') or 'completed'}`")
        if tool_name == "execute_python" and isinstance(msg.get("tool_output"), dict):
            output = msg["tool_output"]
            attempts = output.get("attempts")
            exec_time = output.get("execution_time")
            details = []
            if attempts is not None:
                details.append(f"Attempts: `{attempts}`")
            if isinstance(exec_time, (int, float)):
                details.append(f"Container runtime: `{exec_time:.2f}s`")
            if details:
                with st.status("Docker sandbox", type="step", state=state):
                    st.markdown(" · ".join(details))
        if msg.get("filename"):
            with st.status("Artifact ready", type="step", state="complete"):
                st.markdown(f"Created `{msg['filename']}`")
        if msg.get("analysis_metadata"):
            with st.status("File context read", type="step", state="complete"):
                st.markdown("Grounded answer using attached file metadata and preview.")


def _render_tool_artifacts(msg: dict[str, Any]) -> None:
    tool_name = msg.get("tool_name")
    tool_output = msg.get("tool_output") if isinstance(msg.get("tool_output"), dict) else {}

    # Python code execution card
    if tool_name == "execute_python" and tool_output:
        generated_code = tool_output.get("generated_code")
        stdout_text = tool_output.get("stdout")
        stderr_text = tool_output.get("stderr")
        attempts = tool_output.get("attempts")
        exec_time = tool_output.get("execution_time")
        succeeded = bool(tool_output.get("success", False))

        with st.container(border=True):
            with st.container(
                horizontal=True,
                horizontal_alignment="distribute",
                vertical_alignment="center",
            ):
                st.markdown("**:material/terminal: Python sandbox result**")
                if succeeded:
                    st.badge("Passed", icon=":material/check_circle:", color="green")
                else:
                    st.badge("Failed", icon=":material/error:", color="red")

            if generated_code:
                with st.expander("Generated code", icon=":material/code:", expanded=True):
                    st.code(generated_code, language="python")
            if stdout_text:
                with st.expander("Output (stdout)", icon=":material/output:", expanded=True):
                    st.code(stdout_text, language="text")
            if stderr_text:
                with st.expander("Error output (stderr)", icon=":material/error:", expanded=not succeeded):
                    st.code(stderr_text, language="text")

            meta_parts: list[str] = []
            if attempts is not None:
                meta_parts.append(f"Attempts: {attempts}")
            if isinstance(exec_time, (int, float)):
                meta_parts.append(f"Runtime: {exec_time:.2f}s")
            if meta_parts:
                st.caption(" · ".join(meta_parts))

    # Generated Office document download card
    download_url = msg.get("download_url")
    filename = msg.get("filename")
    file_type = (msg.get("file_type") or "").lower()
    if download_url:
        file_icon = _FILE_TYPE_ICONS.get(file_type, ":material/description:")
        badge_label = file_type.upper() if file_type else "FILE"
        with st.container(border=True):
            with st.container(
                horizontal=True,
                horizontal_alignment="distribute",
                vertical_alignment="center",
            ):
                with st.container(gap=None):
                    st.markdown(f"**{file_icon} {filename or 'Generated file'}**")
                    st.caption(f"Document type: {badge_label} · Ready to download")
                st.link_button(
                    "Download",
                    f"{BACKEND_URL}{download_url}",
                    icon=":material/download:",
                    type="primary",
                )

    # Uploaded file analysis metadata
    analysis_meta = msg.get("analysis_metadata")
    if analysis_meta:
        with st.expander("File analysis metadata", icon=":material/insights:"):
            st.json(analysis_meta)


def _render_sidebar(active_id: str, active_session: dict[str, Any], health: dict[str, Any] | None) -> None:
    with st.sidebar:
        st.title(APP_NAME, anchor=False)
        st.caption("AI workspace for code execution & Office automation")

        if health:
            model_id = health.get("model_id", "unknown")
            phase = health.get("phase", "ready")
            st.success(f"Backend connected (`{phase}`)", icon=":material/check_circle:")
            st.caption(f"Model: `{model_id}`")
        else:
            st.error(f"Backend unreachable at `{BACKEND_URL}`", icon=":material/error:")

        col_new, col_clear = st.columns(2)
        with col_new:
            st.button(
                "New chat",
                icon=":material/edit_square:",
                type="primary",
                width="stretch",
                on_click=_start_new_chat,
            )
        with col_clear:
            st.button(
                "Clear",
                icon=":material/delete_sweep:",
                width="stretch",
                on_click=_clear_active_chat,
            )

        # Recent conversations list (most recently active first)
        session_items = list(reversed(list(st.session_state.sessions.items())))
        non_empty = [(cid, rec) for cid, rec in session_items if rec["messages"]]
        with st.container(gap="xsmall"):
            st.caption("Recent chats")
            if not non_empty:
                st.caption("Your conversations will appear here.")
            else:
                with st.container(gap=None):
                    for cid, rec in non_empty:
                        label = rec["title"]
                        display = f"**{label}**" if cid == active_id else label
                        st.button(
                            display,
                            type="tertiary",
                            width="stretch",
                            wrap=False,
                            key=f"chat_nav_{cid}",
                            on_click=_open_chat,
                            args=(cid,),
                        )

        with st.expander("Attach file (CSV / TXT)", icon=":material/attach_file:", expanded=bool(active_session.get("selected_file_id"))):
            st.caption(f"Max size: {MAX_UPLOAD_SIZE_MB} MB")
            uploader = st.file_uploader(
                "Choose a CSV or TXT file",
                type=["csv", "txt"],
                accept_multiple_files=False,
                key="agentx_file_uploader",
            )
            if uploader is not None and st.button(
                "Upload & attach",
                icon=":material/upload_file:",
                type="primary",
                width="stretch",
            ):
                with st.spinner("Uploading and validating file..."):
                    record, error = _upload_file_to_backend(uploader)
                if error:
                    st.error(error, icon=":material/error:")
                elif record:
                    fid = record["file_id"]
                    st.session_state.uploaded_files[fid] = record
                    active_session["selected_file_id"] = fid
                    st.success(f"Attached `{record['filename']}`", icon=":material/check_circle:")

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
                    with st.container(border=True):
                        st.markdown(f"**{rec['filename']}**")
                        if rec["file_type"] == "csv":
                            cols = ", ".join(meta.get("column_names", [])[:6])
                            st.caption(f"CSV · {meta.get('row_count', 0)} rows · {cols}")
                        else:
                            st.caption(
                                f"TXT · {meta.get('line_count', 0)} lines · {meta.get('word_count', 0)} words"
                            )
                        st.caption(f"Size: {rec['size_bytes']:,} bytes · ID: `{rec['file_id']}`")

        with st.expander("Capabilities", icon=":material/build:"):
            for icon, label, desc in _SUPPORTED_TOOLS:
                st.markdown(f"{icon} **{label}** — {desc}")

        if health:
            with st.expander("System details", icon=":material/info:"):
                token_label = "Configured" if health.get("token_configured") else "Missing"
                tools_count = len(health.get("tools_registered", []))
                st.caption(f"API token: **{token_label}**")
                st.caption(f"Registered tools: **{tools_count}**")
                st.caption(f"Endpoint: `{BACKEND_URL}`")


def _render_top_bar(active_session: dict[str, Any], health: dict[str, Any] | None) -> None:
    with st.container(
        horizontal=True,
        horizontal_alignment="distribute",
        vertical_alignment="center",
    ):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            title_text = (
                active_session["title"]
                if active_session["messages"]
                else "New workspace"
            )
            st.markdown(f"**{title_text}**")
            if health:
                st.badge("Online", icon=":material/check_circle:", color="green")
                model_name = str(health.get("model_id", "")).split("/")[-1]
                if model_name:
                    st.badge(model_name, color="gray")
            else:
                st.badge("Offline", icon=":material/cloud_off:", color="red")

        with st.container(horizontal=True, vertical_alignment="center", gap="xsmall"):
            if active_session["messages"]:
                st.download_button(
                    "",
                    _format_transcript(active_session),
                    file_name="agentx-conversation.md",
                    mime="text/markdown",
                    icon=":material/download:",
                    type="tertiary",
                    help="Export conversation as Markdown",
                    on_click="ignore",
                )
            st.button(
                "",
                icon=":material/edit_square:",
                type="tertiary",
                help="Start a new chat",
                on_click=_start_new_chat,
            )
            st.button(
                "",
                icon=":material/delete_sweep:",
                type="tertiary",
                help="Clear current conversation",
                on_click=_clear_active_chat,
            )


def _render_empty_state(active_id: str) -> str | None:
    st.space("medium")
    with st.container(horizontal_alignment="center", gap="xsmall"):
        st.header("How can I help you today?", anchor=False, text_alignment="center")
        st.markdown(
            ":gray[Ask a question, execute Python in an isolated Docker sandbox, "
            "generate Office documents, or query uploaded CSV/TXT files.]",
            text_alignment="center",
        )

    st.space("small")

    selected_prompt: str | None = None
    for row_start in range(0, len(_CAPABILITY_CARDS), 2):
        col_left, col_right = st.columns(2)
        for col, card in zip((col_left, col_right), _CAPABILITY_CARDS[row_start : row_start + 2]):
            with col:
                with st.container(border=True, height="stretch"):
                    st.markdown(f"**{card['icon']} {card['title']}**")
                    st.caption(card["desc"])
                    if st.button(
                        card["cta"],
                        icon=":material/arrow_forward:",
                        key=f"{card['key']}_{active_id}",
                        width="stretch",
                        on_click=_queue_prompt,
                        args=(card["prompt"],),
                    ):
                        selected_prompt = card["prompt"]

    st.space("small")
    st.caption("Quick prompts", text_alignment="center")
    picked = st.pills(
        "Quick prompts",
        list(_QUICK_PROMPTS.keys()),
        label_visibility="collapsed",
        key=f"quick_pills_{active_id}",
    )
    if picked:
        return _QUICK_PROMPTS[picked]
    return selected_prompt


def _render_message_history(active_session: dict[str, Any]) -> None:
    messages = active_session["messages"]
    for idx, msg in enumerate(messages):
        is_last = idx == len(messages) - 1
        role = msg["role"]
        avatar = ":material/person:" if role == "user" else ":material/smart_toy:"
        with st.chat_message(role, avatar=avatar):
            if role == "user":
                st.markdown(msg["content"])
                continue

            if msg.get("tool_name"):
                st.markdown(_render_tool_badge(msg.get("tool_name"), msg.get("status")))

            _render_execution_timeline(msg)

            if not msg.get("success", True):
                st.error(msg["content"], icon=":material/error:")
                if is_last and idx > 0 and messages[idx - 1]["role"] == "user":
                    last_user_prompt = messages[idx - 1]["content"]
                    st.button(
                        "Retry request",
                        icon=":material/refresh:",
                        type="tertiary",
                        key=f"retry_{msg.get('id', idx)}",
                        on_click=_queue_retry,
                        args=(last_user_prompt,),
                    )
            else:
                st.markdown(msg["content"])
                _render_tool_artifacts(msg)
                msg_id = msg.get("id", f"legacy_{idx}")
                st.feedback(
                    "thumbs",
                    key=f"feedback_{msg_id}",
                    persist_state="session",
                    on_change=_notify_feedback,
                    args=(msg_id,),
                )


def main() -> None:
    st.set_page_config(
        page_title=f"{APP_NAME} — AI Assistant",
        page_icon=":material/smart_toy:",
        layout="centered",
        initial_sidebar_state="expanded",
    )
    _init_session_state()

    active_id = st.session_state.active_conversation_id
    active_session = _current_session()
    health = _check_backend_health()

    _render_sidebar(active_id, active_session, health)
    _render_top_bar(active_session, health)

    # Attached file banner
    active_fid = active_session.get("selected_file_id")
    if active_fid and active_fid in st.session_state.uploaded_files:
        rec = st.session_state.uploaded_files[active_fid]
        with st.container(border=True):
            with st.container(
                horizontal=True,
                horizontal_alignment="distribute",
                vertical_alignment="center",
            ):
                st.markdown(
                    f":material/attach_file: Attached file: **{rec['filename']}** "
                    f":gray[({rec['file_type'].upper()} · `{active_fid}`)]"
                )
                st.button(
                    "Detach",
                    icon=":material/close:",
                    type="tertiary",
                    on_click=_detach_active_file,
                )

    # Reserve follow-up slot directly above the sticky chat composer
    followup_slot = st.bottom.empty()
    composer_prompt = st.chat_input(
        "Message AgentX — ask a question, run Python, create files, or query your data...",
        submit_mode="disable",
    )

    queued_prompt = st.session_state.pending_prompt
    st.session_state.pending_prompt = None
    retry_prompt = st.session_state.retry_prompt
    st.session_state.retry_prompt = None

    messages = active_session["messages"]
    latest = messages[-1] if messages else None
    followup_options: dict[str, str] = {}
    if latest and latest["role"] == "assistant" and latest.get("success", True):
        followup_options = _FOLLOWUPS_BY_TOOL.get(
            latest.get("tool_name"), _FOLLOWUPS_BY_TOOL[None]
        )

    prompt = composer_prompt or queued_prompt or retry_prompt
    if prompt is None and latest and followup_options:
        followup_key = f"followup_{latest.get('id', 'latest')}"
        if picked_followup := st.session_state.get(followup_key):
            prompt = followup_options.get(picked_followup)
        else:
            with followup_slot.container():
                st.pills(
                    "Follow-up suggestions",
                    list(followup_options.keys()),
                    label_visibility="collapsed",
                    wrap=False,
                    key=followup_key,
                )

    if not messages and prompt is None:
        picked_starter = _render_empty_state(active_id)
        if picked_starter:
            prompt = picked_starter
    elif messages:
        _render_message_history(active_session)

    if prompt and prompt.strip():
        cleaned = prompt.strip()
        is_retry = retry_prompt is not None

        # Promote active conversation to top of recent chats
        st.session_state.sessions[active_id] = st.session_state.sessions.pop(active_id)

        if active_session["title"] == "New conversation":
            active_session["title"] = cleaned[:38] + ("..." if len(cleaned) > 38 else "")

        if not is_retry:
            active_session["messages"].append(
                {"id": _new_id(), "role": "user", "content": cleaned}
            )
            with st.chat_message("user", avatar=":material/person:"):
                st.markdown(cleaned)
        elif active_session["messages"] and active_session["messages"][-1]["role"] == "assistant":
            # Replace the failed assistant message on retry
            active_session["messages"].pop()

        with st.chat_message("assistant", avatar=":material/smart_toy:"):
            started = time.monotonic()
            with st.status(":shimmer[Thinking and routing request...]", type="compact", expanded=True) as status_box:
                with st.status("Sending request to AgentX backend", type="step"):
                    result = _send_agent_message(
                        cleaned,
                        conversation_id=active_id,
                        file_id=active_session.get("selected_file_id"),
                    )
                elapsed = round(time.monotonic() - started, 2)
                ok = bool(result.get("success", False))
                status_box.update(
                    label=f"Completed in {elapsed:.1f}s" if ok else f"Failed after {elapsed:.1f}s",
                    state="complete" if ok else "error",
                    expanded=False,
                )

        _store_assistant_message(active_session, result, elapsed_seconds=elapsed)
        st.rerun()


if __name__ == "__main__":
    main()
