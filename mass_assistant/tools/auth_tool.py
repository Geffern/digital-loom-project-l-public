"""Launch the local password portal with a thread-scoped login request."""

import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
from langchain.tools import ToolRuntime, tool

from mass_assistant.auth import create_login_request, pending_login_request

PORTAL_LINK_PREFIX = "Sign in through [the local password portal]("

_portal_lock = threading.Lock()
_portal_process = None
_portal_port = None


def _portal_settings() -> tuple[str, int | None, str | None]:
    """Keep browser-facing addresses separate from the portal's listen socket."""
    host = os.environ.get("AUTH_PORTAL_HOST", "127.0.0.1").strip()
    if host not in {"127.0.0.1", "0.0.0.0"}:
        raise ValueError("AUTH_PORTAL_HOST must be 127.0.0.1 or 0.0.0.0.")
    port_text = os.environ.get("AUTH_PORTAL_PORT", "").strip()
    port = None
    if port_text:
        try:
            port = int(port_text)
        except ValueError:
            raise ValueError("AUTH_PORTAL_PORT must be an integer between 1 and 65535.") from None
        if not 1 <= port <= 65535:
            raise ValueError("AUTH_PORTAL_PORT must be an integer between 1 and 65535.")
    public_url = os.environ.get("AUTH_PORTAL_PUBLIC_URL", "").strip() or None
    if public_url:
        try:
            parsed = urlsplit(public_url)
            valid = (
                parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535)
                and not any(character.isspace() for character in public_url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("AUTH_PORTAL_PUBLIC_URL must be an HTTP or HTTPS origin without credentials, a path, a query, or a fragment.")
        public_url = f"{parsed.scheme}://{parsed.netloc}"
    return host, port, public_url


def trusted_thread_id(runtime: ToolRuntime) -> str | None:
    """Read the runtime identity; it is intentionally absent from tool input."""
    config = runtime.config.get("configurable", {})
    thread_id = config.get("thread_id")
    return thread_id if isinstance(thread_id, str) and thread_id.strip() else None


def active_portal_url(message: str, thread_id: str | None) -> str | None:
    """Recover the exact current portal URL from a tool response."""
    if not thread_id or not message.startswith(PORTAL_LINK_PREFIX):
        return None
    url, closing, _ = message[len(PORTAL_LINK_PREFIX):].partition(")")
    if not closing:
        return None
    try:
        _, _, public_url = _portal_settings()
        origin = public_url or f"http://127.0.0.1:{_portal_port}"
        parsed = urlsplit(url)
        if f"{parsed.scheme}://{parsed.netloc}" != origin or parsed.path != "/" or parsed.fragment:
            return None
        query = parse_qs(parsed.query, strict_parsing=True)
        if set(query) == {"request"} and len(query["request"]) == 1 and pending_login_request(thread_id, query["request"][0]):
            return url
    except (psycopg.Error, ValueError):
        pass
    return None


def _ensure_portal() -> int:
    global _portal_process, _portal_port
    host, port, _ = _portal_settings()
    with _portal_lock:
        if _portal_process is not None and _portal_process.poll() is None:
            return _portal_port
        if port is None:
            with socket.socket() as listener:
                listener.bind((host, 0))
                port = listener.getsockname()[1]
        app_file = Path(__file__).resolve().parent / "auth_app.py"
        project_root = app_file.parents[2]
        log_dir = project_root / "tmp"
        log_dir.mkdir(exist_ok=True)
        with (log_dir / "auth_portal.log").open("a", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", "streamlit", "run", str(app_file),
                 "--server.address", host, "--server.port", str(port),
                 "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                cwd=project_root, stdout=log_file, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        for _ in range(50):
            if process.poll() is not None:
                raise RuntimeError("The sign-in portal could not start. Check tmp/auth_portal.log.")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=0.2) as response:
                    if response.status == 200:
                        _portal_process, _portal_port = process, port
                        return port
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        process.terminate()
        raise RuntimeError("The sign-in portal did not become ready. Check tmp/auth_portal.log.")


@tool
def AUTH_TOOL(runtime: ToolRuntime) -> str:
    """Open the password sign-in portal for this assistant chat.

    Call this tool whenever the user asks to sign in or open the portal, and
    after a backend UNAUTHENTICATED result. This is the only source of a valid
    sign-in URL: show the exact returned local URL, never invent or guess one.
    The resident enters credentials in the browser, never in chat. After
    sign-in, retry the protected lookup. A portal launch alone is not sign-in.
    """
    thread_id = trusted_thread_id(runtime)
    if not thread_id:
        return "Sign-in requires a chat thread supplied by the trusted launcher. No resident is signed in."
    try:
        _, _, public_url = _portal_settings()
        port = _ensure_portal()
        request_token = create_login_request(thread_id)
    except (psycopg.Error, ValueError, OSError, RuntimeError):
        return "The sign-in portal is unavailable. Ask the demo operator to check PostgreSQL and tmp/auth_portal.log."
    base_url = public_url or f"http://127.0.0.1:{port}"
    url = f"{base_url}/?{urlencode({'request': request_token})}"
    # With a public URL, the browser lives outside this process/container.
    if public_url is None:
        try:
            webbrowser.open(url)
        except webbrowser.Error:
            pass
    return f"{PORTAL_LINK_PREFIX}{url}). The link expires in 10 minutes. Then return here and ask me to continue. Never send your password in chat."
