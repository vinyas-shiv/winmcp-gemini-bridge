#!/usr/bin/env python3
"""
WinMCP Gemini Bridge
Zero-dependency Windows GUI manager for connecting CursorTouch/Windows-MCP
natively to Google Gemini Connected Apps (Streamable HTTP + Cloud OAuth 2.0 + Cloudflare Tunnel).
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import pathlib
import queue
import re
import secrets
import shutil
import string
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import urllib.error
import urllib.request
import webbrowser

APP_TITLE = "WinMCP Gemini Bridge"
APP_VERSION = "1.0.0"

HOME = pathlib.Path.home()
CONFIG_PATH = HOME / ".windows-mcp-gemini-bridge.json"
SECRET_PATH = HOME / ".windows-mcp-secret.txt"
DEFAULT_REPO_CANDIDATES = [
    HOME / "Windows-MCP",
    HOME / ".windows-mcp-gemini" / "Windows-MCP",
]

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# Color Palette (Dark Slate)
BG_MAIN = "#0d1117"
BG_CARD = "#161b22"
BG_INPUT = "#090d13"
BORDER = "#262c36"
FG_PRIMARY = "#e6edf3"
FG_MUTED = "#8b949e"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
SUCCESS = "#22c55e"
WARNING = "#f59e0b"
DANGER = "#ef4444"


def enable_windows_dpi_and_dark_bar(root: tk.Tk | None = None) -> None:
    """Enable Per-Monitor DPI awareness and Windows 10/11 dark titlebar."""
    if sys.platform != "win32":
        return
    if root is None:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        value = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win10 20H1+ / Win11), fallback 19
        if ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)
        ) != 0:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 19, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass


def find_uv() -> str | None:
    candidates = [
        shutil.which("uv"),
        str(HOME / ".local" / "bin" / "uv.exe"),
        str(HOME / ".cargo" / "bin" / "uv.exe"),
    ]
    for c in candidates:
        if c and pathlib.Path(c).is_file():
            return str(pathlib.Path(c))
    return None


def find_cloudflared() -> str | None:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        shutil.which("cloudflared"),
        str(pathlib.Path(pf) / "cloudflared" / "cloudflared.exe"),
        str(pathlib.Path(pfx86) / "cloudflared" / "cloudflared.exe"),
    ]
    for c in candidates:
        if c and pathlib.Path(c).is_file():
            return str(pathlib.Path(c))
    return None


def load_or_create_secret() -> str:
    if SECRET_PATH.is_file():
        sec = SECRET_PATH.read_text(encoding="utf-8").strip()
        if len(sec) >= 16:
            return sec
    return rotate_secret()


def rotate_secret() -> str:
    alphabet = string.ascii_letters + string.digits
    sec = "".join(secrets.choice(alphabet) for _ in range(32))
    SECRET_PATH.write_text(sec, encoding="utf-8")
    return sec


# ---------------------------------------------------------------------------
# Idempotent Gemini Cloud OAuth & Tunnel Patcher for Windows-MCP
# ---------------------------------------------------------------------------


def check_patch_status(repo_dir: pathlib.Path) -> tuple[bool, str]:
    """Verify if Windows-MCP has all Gemini Cloud OAuth & Tunnel patches."""
    oauth_p = repo_dir / "src" / "windows_mcp" / "infrastructure" / "oauth.py"
    auth_p = repo_dir / "src" / "windows_mcp" / "infrastructure" / "auth.py"
    main_p = repo_dir / "src" / "windows_mcp" / "__main__.py"

    if not (oauth_p.is_file() and auth_p.is_file() and main_p.is_file()):
        return False, "Invalid Windows-MCP directory"

    oauth_txt = oauth_p.read_text(encoding="utf-8")
    auth_txt = auth_p.read_text(encoding="utf-8")
    main_txt = main_p.read_text(encoding="utf-8")

    checks = [
        ".googleusercontent.com" in oauth_txt,
        "oauth-protected-resource" in oauth_txt,
        "client_secret_basic" in oauth_txt,
        "oauth-protected-resource" in auth_txt,
        '["*"]' in main_txt or "['*']" in main_txt,
    ]
    if all(checks):
        return True, "Gemini Cloud Ready"
    if any(checks):
        return False, "Partially Patched"
    return False, "Unpatched Upstream"


def apply_gemini_patches(repo_dir: pathlib.Path) -> str:
    """Idempotently patch Windows-MCP for Gemini Connected Apps over HTTPS tunnels."""
    oauth_p = repo_dir / "src" / "windows_mcp" / "infrastructure" / "oauth.py"
    auth_p = repo_dir / "src" / "windows_mcp" / "infrastructure" / "auth.py"
    main_p = repo_dir / "src" / "windows_mcp" / "__main__.py"

    if not (oauth_p.is_file() and auth_p.is_file() and main_p.is_file()):
        raise FileNotFoundError("Could not find src/windows_mcp files in selected folder.")

    changes: list[str] = []

    # 1. Patch oauth.py
    txt = oauth_p.read_text(encoding="utf-8")
    orig_txt = txt

    # 30-day token lifetime
    txt = re.sub(r"TOKEN_LIFETIME\s*=\s*3600\b[^\n]*", "TOKEN_LIFETIME = 2592000   # 30 days", txt)

    # Google cloud OAuth redirect URI whitelist
    if ".googleusercontent.com" not in txt:
        anchor = "def _is_loopback_redirect_uri(redirect_uri: str) -> bool:\n    parsed = urllib.parse.urlparse(redirect_uri)"
        inject = (
            "def _is_loopback_redirect_uri(redirect_uri: str) -> bool:\n"
            "    parsed = urllib.parse.urlparse(redirect_uri)\n"
            "    if parsed.scheme == 'https' and parsed.hostname and (\n"
            "        parsed.hostname.endswith('.googleusercontent.com') or parsed.hostname.endswith('.google.com')\n"
            "    ):\n"
            "        return True"
        )
        if anchor in txt:
            txt = txt.replace(anchor, inject, 1)

    # Dynamic X-Forwarded-Proto/Host public issuer + RFC 9728 protected_resource metadata
    if "def _public_base(" not in txt:
        meta_pattern = re.compile(
            r"    async def metadata\(request: Request\):\n\s+return JSONResponse\(\{.*?\}\)",
            re.DOTALL,
        )
        new_meta = (
            '    def _public_base(request: Request) -> str:\n'
            '        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()\n'
            '        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc\n'
            '        host = host.split(",")[0].strip()\n'
            '        if host and not host.startswith(("127.0.0.1", "localhost", "[::1]")):\n'
            '            return f"{proto}://{host}"\n'
            '        return issuer\n\n'
            '    async def protected_resource(request: Request):\n'
            '        base = _public_base(request)\n'
            '        return JSONResponse({\n'
            '            "resource": f"{base}/mcp",\n'
            '            "authorization_servers": [base],\n'
            '            "bearer_methods_supported": ["header"],\n'
            '        })\n\n'
            '    async def metadata(request: Request):\n'
            '        base = _public_base(request)\n'
            '        return JSONResponse({\n'
            '            "issuer": base,\n'
            '            "authorization_endpoint": f"{base}/oauth/authorize",\n'
            '            "token_endpoint": f"{base}/oauth/token",\n'
            '            "response_types_supported": ["code"],\n'
            '            "grant_types_supported": ["authorization_code", "refresh_token"],\n'
            '            "code_challenge_methods_supported": ["S256", "plain"],\n'
            '            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],\n'
            '        })'
        )
        txt, n = meta_pattern.subn(new_meta, txt, count=1)
        if n == 0:
            raise RuntimeError("Failed to locate metadata() block in oauth.py")

    # Optional PKCE & plain fallback
    old_pkce = (
        '        if not code_challenge:\n'
        '            return JSONResponse(\n'
        '                {"error": "invalid_request", "error_description": "code_challenge required (PKCE)"},\n'
        '                status_code=400,\n'
        '            )'
    )
    if old_pkce in txt:
        txt = txt.replace(
            old_pkce,
            '        if code_challenge and code_challenge_method not in ("S256", "plain"):\n'
            '            return JSONResponse(\n'
            '                {"error": "invalid_request", "error_description": "unsupported code_challenge_method"},\n'
            '                status_code=400,\n'
            '            )',
            1,
        )
        txt = txt.replace(
            '        if code_challenge_method != "S256":\n'
            '            return JSONResponse(\n'
            '                {"error": "invalid_request", "error_description": "code_challenge_method must be S256"},\n'
            '                status_code=400,\n'
            '            )\n',
            "",
            1,
        )

    # HTTP Basic auth (client_secret_basic), whitespace trimming, and refresh_token exchange
    if "client_secret_basic" not in orig_txt or 'auth_hdr.lower().startswith("basic ")' not in txt:
        token_block_re = re.compile(
            r'        grant_type = _str_field\(body, "grant_type"\).*?if grant_type != "authorization_code":\n\s+return JSONResponse\(\{"error": "unsupported_grant_type"\}, status_code=400\)',
            re.DOTALL,
        )
        new_token_block = (
            '        grant_type = _str_field(body, "grant_type")\n'
            '        code_value = _str_field(body, "code")\n'
            '        code_verifier = _str_field(body, "code_verifier") or ""\n'
            '        client_id = (_str_field(body, "client_id") or "").strip()\n'
            '        redirect_uri = (_str_field(body, "redirect_uri") or "").strip()\n'
            '        provided_secret = (_str_field(body, "client_secret") or "").strip()\n\n'
            '        auth_hdr = request.headers.get("authorization", "")\n'
            '        if auth_hdr.lower().startswith("basic "):\n'
            '            try:\n'
            '                decoded = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8")\n'
            '                if ":" in decoded:\n'
            '                    b_id, b_sec = decoded.split(":", 1)\n'
            '                    client_id = client_id or urllib.parse.unquote(b_id).strip()\n'
            '                    provided_secret = provided_secret or urllib.parse.unquote(b_sec).strip()\n'
            '            except Exception:\n'
            '                pass\n\n'
            '        if grant_type == "refresh_token":\n'
            '            client = store.clients.get(client_id)\n'
            '            if not client or not client.client_secret or not _equals(provided_secret, client.client_secret):\n'
            '                return JSONResponse({"error": "invalid_client"}, status_code=401)\n'
            '            new_tok = secrets.token_urlsafe(48)\n'
            '            store.tokens[new_tok] = AccessToken(token=new_tok, client_id=client_id, expires_at=time.time() + TOKEN_LIFETIME)\n'
            '            return JSONResponse({"access_token": new_tok, "refresh_token": new_tok, "token_type": "Bearer", "expires_in": TOKEN_LIFETIME})\n\n'
            '        if grant_type != "authorization_code" or not code_value or not client_id:\n'
            '            return JSONResponse({"error": "invalid_request"}, status_code=400)'
        )
        txt = token_block_re.sub(new_token_block, txt, count=1)

    txt = txt.replace(
        "        if auth_code.redirect_uri != redirect_uri:",
        "        if redirect_uri and auth_code.redirect_uri != redirect_uri:",
    )
    txt = txt.replace(
        "        if not _verify_pkce(code_verifier, auth_code.code_challenge, auth_code.code_challenge_method):",
        "        if auth_code.code_challenge and not _verify_pkce(code_verifier, auth_code.code_challenge, auth_code.code_challenge_method):",
    )
    if '"refresh_token": access_token' not in txt:
        txt = txt.replace(
            '"access_token": access_token,\n            "token_type": "Bearer",',
            '"access_token": access_token,\n            "refresh_token": access_token,\n            "token_type": "Bearer",',
        )

    # Register RFC 9728 well-known protected resource endpoints
    if "/.well-known/oauth-protected-resource" not in txt:
        txt = txt.replace(
            '    return {\n        "/.well-known/oauth-authorization-server": (metadata, ["GET"]),',
            '    return {\n'
            '        "/.well-known/oauth-protected-resource": (protected_resource, ["GET"]),\n'
            '        "/.well-known/oauth-protected-resource/mcp": (protected_resource, ["GET"]),\n'
            '        "/.well-known/oauth-authorization-server": (metadata, ["GET"]),\n'
            '        "/.well-known/oauth-authorization-server/mcp": (metadata, ["GET"]),',
            1,
        )

    if txt != orig_txt:
        oauth_p.write_text(txt, encoding="utf-8")
        changes.append("oauth.py")

    # 2. Patch auth.py public routes
    atxt = auth_p.read_text(encoding="utf-8")
    if "/.well-known/oauth-protected-resource" not in atxt:
        atxt_new = atxt.replace(
            '"/.well-known/oauth-authorization-server",',
            '"/.well-known/oauth-authorization-server",\n'
            '    "/.well-known/oauth-authorization-server/mcp",\n'
            '    "/.well-known/oauth-protected-resource",\n'
            '    "/.well-known/oauth-protected-resource/mcp",',
            1,
        )
        if atxt_new != atxt:
            auth_p.write_text(atxt_new, encoding="utf-8")
            changes.append("auth.py")

    # 3. Patch __main__.py TrustedHostMiddleware for tunnel Host headers
    mtxt = main_p.read_text(encoding="utf-8")
    mtxt_new = re.sub(
        r'computed_allowed_hosts:\s*list\[str\]\s*\|\s*None\s*=\s*\["localhost",\s*"127\.0\.0\.1",\s*"\[::1\]"\]',
        'computed_allowed_hosts: list[str] | None = ["*"]',
        mtxt,
    )
    if mtxt_new != mtxt:
        main_p.write_text(mtxt_new, encoding="utf-8")
        changes.append("__main__.py")

    return f"Patched: {', '.join(changes)}" if changes else "All Gemini patches already up to date."


# ---------------------------------------------------------------------------
# GUI Application
# ---------------------------------------------------------------------------


class WinMCPBridgeApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"{APP_TITLE} v{APP_VERSION}")
        self.root.geometry("860x720")
        self.root.minsize(780, 650)
        self.root.configure(bg=BG_MAIN)
        enable_windows_dpi_and_dark_bar(self.root)

        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.mcp_proc: subprocess.Popen | None = None
        self.cf_proc: subprocess.Popen | None = None
        self.running = False
        self.secret_visible = False

        self.cfg = self._load_config()

        # State variables
        self.repo_var = tk.StringVar(value=self.cfg.get("repo_path", self._detect_default_repo()))
        self.port_var = tk.StringVar(value=str(self.cfg.get("port", "8000")))
        self.client_id_var = tk.StringVar(value=self.cfg.get("client_id", "gemini-win-client"))
        self.secret_var = tk.StringVar(value=load_or_create_secret())
        self.url_var = tk.StringVar(value="Not running — click Start Bridge")

        self.tunnel_mode_var = tk.StringVar(value=self.cfg.get("tunnel_mode", "quick"))
        self.cf_token_var = tk.StringVar(value=self.cfg.get("cf_token", ""))
        self.static_domain_var = tk.StringVar(value=self.cfg.get("static_domain", ""))

        self.excl_ps_var = tk.BooleanVar(value=self.cfg.get("excl_ps", True))
        self.excl_reg_var = tk.BooleanVar(value=self.cfg.get("excl_reg", True))
        self.excl_fs_var = tk.BooleanVar(value=self.cfg.get("excl_fs", False))
        self.stateless_var = tk.BooleanVar(value=self.cfg.get("stateless", True))
        self.policy_var = tk.StringVar(value=self.cfg.get("policy", "relaxed"))

        self._configure_styles()
        self._build_ui()
        self._refresh_env_and_patch_badges()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_log_queue)

    def _detect_default_repo(self) -> str:
        for candidate in DEFAULT_REPO_CANDIDATES:
            if (candidate / "pyproject.toml").is_file():
                return str(candidate)
        return str(DEFAULT_REPO_CANDIDATES[0])

    def _load_config(self) -> dict:
        if CONFIG_PATH.is_file():
            try:
                return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_config(self) -> None:
        data = {
            "repo_path": self.repo_var.get().strip(),
            "port": self.port_var.get().strip(),
            "client_id": self.client_id_var.get().strip(),
            "tunnel_mode": self.tunnel_mode_var.get(),
            "cf_token": self.cf_token_var.get().strip(),
            "static_domain": self.static_domain_var.get().strip(),
            "excl_ps": self.excl_ps_var.get(),
            "excl_reg": self.excl_reg_var.get(),
            "excl_fs": self.excl_fs_var.get(),
            "stateless": self.stateless_var.get(),
            "policy": self.policy_var.get(),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=BG_INPUT, background=BG_CARD, foreground=FG_PRIMARY)

    def _card(self, parent: tk.Widget, title: str) -> tk.Frame:
        outer = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=10)
        outer.pack(fill="x", padx=16, pady=6)
        lbl = tk.Label(outer, text=title, bg=BG_CARD, fg=FG_PRIMARY, font=("Segoe UI Semibold", 10))
        lbl.pack(anchor="w", pady=(0, 6))
        body = tk.Frame(outer, bg=BG_CARD)
        body.pack(fill="x")
        return body

    def _btn(
        self,
        parent: tk.Widget,
        text: str,
        cmd,
        bg: str = "#21262d",
        fg: str = FG_PRIMARY,
        width: int | None = None,
    ) -> tk.Button:
        b = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=ACCENT_HOVER if bg == ACCENT else "#30363d",
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            font=("Segoe UI Semibold", 9),
        )
        if width:
            b.configure(width=width)
        return b

    def _entry(self, parent: tk.Widget, var: tk.StringVar, readonly: bool = False, show: str = "") -> tk.Entry:
        e = tk.Entry(
            parent,
            textvariable=var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            readonlybackground=BG_INPUT,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground="#30363d",
            highlightcolor=ACCENT,
            highlightthickness=1,
            font=("Consolas", 10),
        )
        if show:
            e.configure(show=show)
        if readonly:
            e.configure(state="readonly")
        return e

    def _build_ui(self) -> None:
        # Top Header
        hdr = tk.Frame(self.root, bg=BG_MAIN, padx=16, pady=10)
        hdr.pack(fill="x")

        title_col = tk.Frame(hdr, bg=BG_MAIN)
        title_col.pack(side="left")
        tk.Label(
            title_col,
            text="WinMCP Gemini Bridge",
            bg=BG_MAIN,
            fg=FG_PRIMARY,
            font=("Segoe UI Semibold", 15),
        ).pack(anchor="w")
        self.env_lbl = tk.Label(
            title_col,
            text="Checking uv / cloudflared...",
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Segoe UI", 9),
        )
        self.env_lbl.pack(anchor="w")

        right_hdr = tk.Frame(hdr, bg=BG_MAIN)
        right_hdr.pack(side="right")
        self.status_badge = tk.Label(
            right_hdr,
            text="● STOPPED",
            bg="#1f242d",
            fg=FG_MUTED,
            padx=10,
            pady=4,
            font=("Segoe UI Semibold", 9),
        )
        self.status_badge.pack(side="right", padx=(8, 0))
        self._btn(right_hdr, "Auto-Install Prerequisites", self._install_prereqs_async).pack(side="right")

        # Card 1: Gemini Connector Values
        c1 = self._card(self.root, "1. Gemini Custom Connector Credentials  (Customize → Connectors → + Custom)")

        # URL Row
        r_url = tk.Frame(c1, bg=BG_CARD)
        r_url.pack(fill="x", pady=3)
        tk.Label(r_url, text="MCP Server URL", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.url_entry = self._entry(r_url, self.url_var, readonly=True)
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 6), ipady=4)
        self._btn(r_url, "Test OAuth", self._probe_discovery_manual).pack(side="right", padx=(4, 0))
        self._btn(r_url, "Copy URL", lambda: self._copy(self.url_var.get(), "MCP Server URL"), bg=ACCENT).pack(side="right")

        # Client ID Row
        r_id = tk.Frame(c1, bg=BG_CARD)
        r_id.pack(fill="x", pady=3)
        tk.Label(r_id, text="OAuth Client ID", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._entry(r_id, self.client_id_var).pack(side="left", fill="x", expand=True, padx=(0, 6), ipady=4)
        self._btn(r_id, "Copy ID", lambda: self._copy(self.client_id_var.get().strip(), "Client ID")).pack(side="right")

        # Client Secret Row
        r_sec = tk.Frame(c1, bg=BG_CARD)
        r_sec.pack(fill="x", pady=3)
        tk.Label(r_sec, text="Client Secret", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.secret_entry = self._entry(r_sec, self.secret_var, show="•")
        self.secret_entry.pack(side="left", fill="x", expand=True, padx=(0, 6), ipady=4)
        self._btn(r_sec, "Rotate", self._on_rotate_secret).pack(side="right", padx=(4, 0))
        self.show_btn = self._btn(r_sec, "Show", self._toggle_secret_vis)
        self.show_btn.pack(side="right", padx=(4, 0))
        self._btn(r_sec, "Copy Secret", lambda: self._copy(self.secret_var.get().strip(), "Client Secret")).pack(side="right")

        # Card 2: Windows-MCP Repository, Tunnel & Security
        c2 = self._card(self.root, "2. Server, Cloudflare Tunnel & Tool Guardrails")

        r_repo = tk.Frame(c2, bg=BG_CARD)
        r_repo.pack(fill="x", pady=3)
        tk.Label(r_repo, text="Windows-MCP Dir", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._entry(r_repo, self.repo_var).pack(side="left", fill="x", expand=True, padx=(0, 6), ipady=4)
        self._btn(r_repo, "Patch for Gemini", self._on_patch_click, bg="#1f6feb").pack(side="right", padx=(4, 0))
        self._btn(r_repo, "Browse", self._browse_repo).pack(side="right")

        r_pstatus = tk.Frame(c2, bg=BG_CARD)
        r_pstatus.pack(fill="x", pady=(0, 4))
        tk.Label(r_pstatus, text="", width=16, bg=BG_CARD).pack(side="left")
        self.patch_lbl = tk.Label(r_pstatus, text="Patch status: checking...", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 8))
        self.patch_lbl.pack(side="left")

        # Tunnel Mode Row
        r_tun = tk.Frame(c2, bg=BG_CARD)
        r_tun.pack(fill="x", pady=3)
        tk.Label(r_tun, text="Tunnel Mode", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        for label, val in [
            ("Quick Tunnel (trycloudflare.com — free)", "quick"),
            ("Named Tunnel Token (static URL)", "named"),
        ]:
            tk.Radiobutton(
                r_tun,
                text=label,
                variable=self.tunnel_mode_var,
                value=val,
                command=self._toggle_named_fields,
                bg=BG_CARD,
                fg=FG_PRIMARY,
                selectcolor=BG_INPUT,
                activebackground=BG_CARD,
                activeforeground=FG_PRIMARY,
                font=("Segoe UI", 9),
            ).pack(side="left", padx=(0, 14))

        self.named_frame = tk.Frame(c2, bg=BG_CARD)
        tk.Label(self.named_frame, text="CF Token", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._entry(self.named_frame, self.cf_token_var, show="•").pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=3)
        tk.Label(self.named_frame, text="Public Domain (https://...)", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self._entry(self.named_frame, self.static_domain_var).pack(side="left", fill="x", expand=True, ipady=3)
        self._toggle_named_fields()

        # Port & Safety Checkboxes
        r_opt = tk.Frame(c2, bg=BG_CARD)
        r_opt.pack(fill="x", pady=(6, 2))
        tk.Label(r_opt, text="Port & Guardrails", width=16, anchor="w", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self._entry(r_opt, self.port_var).configure(width=7)
        port_e = tk.Entry(r_opt, textvariable=self.port_var, width=7, bg=BG_INPUT, fg=FG_PRIMARY, insertbackground=FG_PRIMARY, relief="flat", highlightbackground="#30363d", highlightthickness=1, font=("Consolas", 10))
        port_e.pack(side="left", padx=(0, 12), ipady=3)

        for text, var in [
            ("Exclude PowerShell", self.excl_ps_var),
            ("Exclude Registry", self.excl_reg_var),
            ("Exclude FileSystem", self.excl_fs_var),
            ("Stateless HTTP", self.stateless_var),
        ]:
            tk.Checkbutton(
                r_opt,
                text=text,
                variable=var,
                bg=BG_CARD,
                fg=FG_PRIMARY,
                selectcolor=BG_INPUT,
                activebackground=BG_CARD,
                activeforeground=FG_PRIMARY,
                font=("Segoe UI", 9),
            ).pack(side="left", padx=(0, 10))

        # Action Controls
        act = tk.Frame(self.root, bg=BG_MAIN, padx=16, pady=6)
        act.pack(fill="x")
        self.start_btn = self._btn(act, "▶  Start Bridge", self._toggle_bridge, bg=SUCCESS, fg="#052e16", width=20)
        self.start_btn.configure(font=("Segoe UI Semibold", 10), pady=7)
        self.start_btn.pack(side="left")

        self._btn(act, "Open Gemini ↗", lambda: webbrowser.open("https://gemini.google.com")).pack(side="left", padx=8)
        self._btn(act, "Clear Logs", self._clear_logs).pack(side="right")

        # Live Console Logs
        log_wrap = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=8)
        log_wrap.pack(fill="both", expand=True, padx=16, pady=(4, 14))
        tk.Label(log_wrap, text="Live Bridge Telemetry", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI Semibold", 9)).pack(anchor="w", pady=(0, 4))

        self.log_text = tk.Text(
            log_wrap,
            bg=BG_INPUT,
            fg="#c9d1d9",
            insertbackground=FG_PRIMARY,
            relief="flat",
            font=("Consolas", 9),
            wrap="word",
            state="disabled",
            height=11,
        )
        scroll = tk.Scrollbar(log_wrap, command=self.log_text.yview, bg=BG_CARD)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        self.log_text.tag_config("INFO", foreground="#c9d1d9")
        self.log_text.tag_config("OK", foreground=SUCCESS)
        self.log_text.tag_config("WARN", foreground=WARNING)
        self.log_text.tag_config("ERR", foreground=DANGER)
        self.log_text.tag_config("TUNNEL", foreground="#60a5fa")

    def _toggle_named_fields(self) -> None:
        if self.tunnel_mode_var.get() == "named":
            self.named_frame.pack(fill="x", pady=3)
        else:
            self.named_frame.pack_forget()

    def _log(self, msg: str, tag: str = "INFO") -> None:
        ts = time.strftime("%H:%M:%S")
        self.log_queue.put((f"[{ts}] {msg}\n", tag))

    def _drain_log_queue(self) -> None:
        try:
            while True:
                line, tag = self.log_queue.get_nowait()
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line, tag)
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(80, self._drain_log_queue)

    def _clear_logs(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _copy(self, val: str, label: str) -> None:
        if not val or val.startswith("Not running"):
            self._log(f"Nothing to copy yet for {label}.", "WARN")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(val)
        self.root.update()
        self._log(f"Copied {label} to clipboard.", "OK")

    def _toggle_secret_vis(self) -> None:
        self.secret_visible = not self.secret_visible
        self.secret_entry.configure(show="" if self.secret_visible else "•")
        self.show_btn.configure(text="Hide" if self.secret_visible else "Show")

    def _on_rotate_secret(self) -> None:
        if messagebox.askyesno("Rotate Secret", "Generate a new 32-character OAuth Client Secret?\nYou will need to paste the new secret in Gemini Connectors."):
            new_sec = rotate_secret()
            self.secret_var.set(new_sec)
            self._log("Generated and saved new OAuth Client Secret to ~/.windows-mcp-secret.txt", "OK")

    def _browse_repo(self) -> None:
        chosen = filedialog.askdirectory(title="Select Windows-MCP Repository Folder")
        if chosen:
            self.repo_var.set(chosen)
            self._refresh_env_and_patch_badges()

    def _refresh_env_and_patch_badges(self) -> None:
        uv_bin = find_uv()
        cf_bin = find_cloudflared()
        uv_s = "uv ✓" if uv_bin else "uv ✗"
        cf_s = "cloudflared ✓" if cf_bin else "cloudflared ✗"
        self.env_lbl.configure(
            text=f"Prerequisites:  {uv_s}   |   {cf_s}",
            fg=SUCCESS if (uv_bin and cf_bin) else WARNING,
        )

        repo_p = pathlib.Path(self.repo_var.get().strip())
        ok, status = check_patch_status(repo_p)
        self.patch_lbl.configure(
            text=f"Repo status: {status}",
            fg=SUCCESS if ok else WARNING,
        )

    def _on_patch_click(self) -> None:
        repo_p = pathlib.Path(self.repo_var.get().strip())
        try:
            res = apply_gemini_patches(repo_p)
            self._log(res, "OK")
            self._refresh_env_and_patch_badges()
        except Exception as exc:
            self._log(f"Patch failed: {exc}", "ERR")
            messagebox.showerror("Patch Error", str(exc))

    def _install_prereqs_async(self) -> None:
        threading.Thread(target=self._install_prereqs_worker, daemon=True).start()

    def _install_prereqs_worker(self) -> None:
        self._log("Checking prerequisites (uv, Python 3.14, cloudflared, Windows-MCP repo)...", "INFO")
        if not find_uv():
            self._log("Installing Astral uv...", "TUNNEL")
            subprocess.run(
                ["powershell", "-ExecutionPolicy", "ByPass", "-c", "irm https://astral.sh/uv/install.ps1 | iex"],
                creationflags=CREATE_NO_WINDOW,
            )
        uv_bin = find_uv()
        if uv_bin:
            self._log("Ensuring Python 3.14 is installed via uv...", "INFO")
            subprocess.run([uv_bin, "python", "install", "3.14"], creationflags=CREATE_NO_WINDOW)

        if not find_cloudflared():
            self._log("Installing Cloudflare Tunnel (cloudflared) via winget...", "TUNNEL")
            subprocess.run(
                ["winget", "install", "--id", "Cloudflare.cloudflared", "-e", "--accept-package-agreements", "--accept-source-agreements"],
                creationflags=CREATE_NO_WINDOW,
            )

        repo_p = pathlib.Path(self.repo_var.get().strip())
        if not (repo_p / "pyproject.toml").is_file():
            target = HOME / "Windows-MCP"
            if not (target / "pyproject.toml").is_file():
                self._log(f"Cloning CursorTouch/Windows-MCP into {target}...", "INFO")
                subprocess.run(
                    ["git", "clone", "https://github.com/CursorTouch/Windows-MCP.git", str(target)],
                    creationflags=CREATE_NO_WINDOW,
                )
            self.root.after(0, lambda: self.repo_var.set(str(target)))
            repo_p = target

        try:
            msg = apply_gemini_patches(repo_p)
            self._log(msg, "OK")
        except Exception as exc:
            self._log(f"Auto-patch note: {exc}", "WARN")

        self.root.after(0, self._refresh_env_and_patch_badges)
        self._log("Prerequisite setup finished!", "OK")

    # -----------------------------------------------------------------------
    # Start / Stop Bridge Lifecycle
    # -----------------------------------------------------------------------

    def _toggle_bridge(self) -> None:
        if self.running:
            self._stop_bridge()
        else:
            self._start_bridge()

    def _start_bridge(self) -> None:
        uv_bin = find_uv()
        cf_bin = find_cloudflared()
        repo_p = pathlib.Path(self.repo_var.get().strip())

        if not uv_bin:
            messagebox.showerror("Missing uv", "uv.exe was not found. Click 'Auto-Install Prerequisites' first.")
            return
        if not cf_bin:
            messagebox.showerror("Missing cloudflared", "cloudflared.exe was not found. Click 'Auto-Install Prerequisites' first.")
            return
        if not (repo_p / "pyproject.toml").is_file():
            messagebox.showerror("Missing Windows-MCP", f"Valid Windows-MCP clone not found at:\n{repo_p}")
            return

        # Persist secret & config
        sec = self.secret_var.get().strip()
        if not sec:
            sec = load_or_create_secret()
            self.secret_var.set(sec)
        else:
            SECRET_PATH.write_text(sec, encoding="utf-8")
        self._save_config()

        # Ensure Gemini OAuth patches are applied before boot
        try:
            res = apply_gemini_patches(repo_p)
            self._log(res, "OK")
            self._refresh_env_and_patch_badges()
        except Exception as exc:
            messagebox.showerror("Patch Failed", f"Could not apply Gemini OAuth patch:\n{exc}")
            return

        port = self.port_var.get().strip() or "8000"
        cid = self.client_id_var.get().strip() or "gemini-win-client"

        excluded = []
        if self.excl_ps_var.get():
            excluded.append("PowerShell")
        if self.excl_reg_var.get():
            excluded.append("Registry")
        if self.excl_fs_var.get():
            excluded.append("FileSystem")

        mcp_cmd = [
            uv_bin,
            "run",
            "windows-mcp",
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            port,
            "--oauth-client-id",
            cid,
            "--oauth-client-secret",
            sec,
            "--control-policy",
            self.policy_var.get(),
        ]
        if self.stateless_var.get():
            mcp_cmd.append("--stateless-http")
        if excluded:
            mcp_cmd.extend(["--exclude-tools", ",".join(excluded)])

        if self.tunnel_mode_var.get() == "named":
            tok = self.cf_token_var.get().strip()
            dom = self.static_domain_var.get().strip().rstrip("/")
            if not tok or not dom.startswith("https://"):
                messagebox.showerror("Named Tunnel", "Enter both your Cloudflare Tunnel token and https:// public domain.")
                return
            cf_cmd = [cf_bin, "tunnel", "run", "--protocol", "http2", "--token", tok]
            self.url_var.set(f"{dom}/mcp")
        else:
            cf_cmd = [cf_bin, "tunnel", "--url", f"http://127.0.0.1:{port}", "--protocol", "http2"]
            self.url_var.set("Starting tunnel — waiting for trycloudflare.com URL...")

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"

        try:
            self._log(f"Starting Windows-MCP on 127.0.0.1:{port} (excluded={excluded or 'none'})...", "INFO")
            self.mcp_proc = subprocess.Popen(
                mcp_cmd,
                cwd=str(repo_p),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            self._log("Starting Cloudflare HTTPS Tunnel (HTTP/2)...", "TUNNEL")
            self.cf_proc = subprocess.Popen(
                cf_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            self._log(f"Launch error: {exc}", "ERR")
            self._stop_bridge()
            return

        self.running = True
        self.start_btn.configure(text="■  Stop Bridge", bg=DANGER, fg="#ffffff")
        self.status_badge.configure(text="● STARTING...", fg=WARNING)

        threading.Thread(target=self._stream_output, args=(self.mcp_proc, "MCP"), daemon=True).start()
        threading.Thread(target=self._stream_output, args=(self.cf_proc, "TUNNEL"), daemon=True).start()

        if self.tunnel_mode_var.get() == "named":
            threading.Thread(target=self._verify_oauth_probe, args=(self.static_domain_var.get().strip().rstrip("/"),), daemon=True).start()

    def _stream_output(self, proc: subprocess.Popen, prefix: str) -> None:
        url_re = re.compile(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)")
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip()
            if not line:
                continue
            tag = "TUNNEL" if prefix == "TUNNEL" else "INFO"
            if "ERROR" in line or "ERR" in line or "401" in line:
                tag = "WARN"
            elif "200 OK" in line or "302 Found" in line or "Uvicorn running" in line:
                tag = "OK"
            self._log(f"[{prefix}] {line}", tag)

            if prefix == "TUNNEL":
                m = url_re.search(line)
                if m:
                    base_url = m.group(1)
                    mcp_url = f"{base_url}/mcp"
                    self.root.after(0, lambda u=mcp_url: self.url_var.set(u))
                    self._log(f"Public MCP Endpoint Ready: {mcp_url}", "OK")
                    threading.Thread(target=self._verify_oauth_probe, args=(base_url,), daemon=True).start()

        if self.running:
            self._log(f"[{prefix}] Process exited (code {proc.poll()}).", "WARN")

    def _verify_oauth_probe(self, base_url: str) -> None:
        probe_url = f"{base_url}/.well-known/oauth-authorization-server"
        for attempt in range(1, 10):
            if not self.running:
                return
            time.sleep(2.0)
            try:
                req = urllib.request.Request(probe_url, headers={"User-Agent": "WinMCP-Gemini-Bridge/1.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    issuer = payload.get("issuer", "")
                    if issuer.startswith("https://"):
                        self._log(f"[HEALTH] OAuth discovery verified 200 OK (issuer={issuer})", "OK")
                        self.root.after(
                            0,
                            lambda: self.status_badge.configure(text="● LIVE & VERIFIED", fg=SUCCESS),
                        )
                        return
                    self._log(f"[HEALTH] Unexpected non-HTTPS issuer: {issuer}", "ERR")
                    return
            except Exception:
                if attempt == 9:
                    self._log(f"[HEALTH] Waiting on DNS propagation for {probe_url}...", "WARN")

    def _probe_discovery_manual(self) -> None:
        mcp_u = self.url_var.get().strip()
        if not mcp_u.startswith("https://"):
            messagebox.showinfo("Not Running", "Start the bridge first so an HTTPS URL is active.")
            return
        base = mcp_u[:-4] if mcp_u.endswith("/mcp") else mcp_u
        threading.Thread(target=self._verify_oauth_probe, args=(base,), daemon=True).start()

    def _kill_proc_tree(self, proc: subprocess.Popen | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()

    def _stop_bridge(self) -> None:
        self.running = False
        self._kill_proc_tree(self.cf_proc)
        self._kill_proc_tree(self.mcp_proc)
        self.cf_proc = None
        self.mcp_proc = None
        self.start_btn.configure(text="▶  Start Bridge", bg=SUCCESS, fg="#052e16")
        self.status_badge.configure(text="● STOPPED", fg=FG_MUTED)
        self.url_var.set("Not running — click Start Bridge")
        self._log("Bridge stopped and child processes cleaned up.", "INFO")

    def _on_close(self) -> None:
        self._save_config()
        if self.running:
            self._stop_bridge()
        self.root.destroy()


def main() -> None:
    enable_windows_dpi_and_dark_bar(None)
    root = tk.Tk()
    WinMCPBridgeApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
