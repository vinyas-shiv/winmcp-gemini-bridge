# WinMCP Gemini Bridge

A lightweight, **zero-dependency** dark-mode Windows GUI application that connects [CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP) natively to **Google Gemini Connected Apps** (`Customize -> Connectors -> + Custom`) in one click.

## Why This Exists

Out of the box, `Windows-MCP`'s built-in OAuth 2.0 server only permits `localhost` loopback redirects, advertises static `http://127.0.0.1:8000` discovery metadata behind reverse proxies, only parses `client_secret_post` form bodies, and blocks external tunnel `Host` headers via Starlette's `TrustedHostMiddleware`.

**WinMCP Gemini Bridge** automates the entire cloud handshake and process lifecycle in a single dark-mode desktop dashboard (~0 extra pip packages, pure Python standard library):

- **1-Click Prerequisite Installer:** Automatically installs/verifies Astral `uv`, `Python 3.14`, Cloudflare `cloudflared`, and clones `Windows-MCP`.
- **Idempotent Gemini Cloud OAuth Patcher:** Safely patches `oauth.py`, `auth.py`, and `__main__.py` to:
  - Whitelist Google's `https://*.googleusercontent.com` OAuth 2.0 callback URIs alongside `localhost`.
  - Dynamically advertise `https://<your-tunnel>` across `/.well-known/oauth-authorization-server` and RFC 9728 `/.well-known/oauth-protected-resource` (`/mcp`) via `X-Forwarded-Proto` / `Host`.
  - Support both `client_secret_post` and `client_secret_basic` (`Authorization: Basic ...`), trim accidental credential whitespace, and issue 30-day refreshable tokens.
  - Allow tunnel hostnames when bound strictly to loopback (`127.0.0.1`).
- **Hidden Process Management & Live Health Probe:** Runs `windows-mcp serve --stateless-http` and `cloudflared tunnel --protocol http2` without background terminal clutter (`CREATE_NO_WINDOW`), extracts your live `https://*.trycloudflare.com/mcp` endpoint automatically, verifies `200 OK` HTTPS OAuth discovery, and provides 1-click **Copy URL / Copy ID / Copy Secret** buttons.
- **Static Domain Support:** Supports both account-less Quick Tunnels (`trycloudflare.com`) and permanent Cloudflare Zero Trust Named Tunnel tokens so you never have to re-link your Gemini Custom Connector after rebooting.
- **Safety Guardrails:** Excludes high-risk `PowerShell` and `Registry` tools by default when exposing MCP over an internet tunnel.

---

## Quick Start

### Option A: Run Directly (Zero Install)
Double-click **`Start-Bridge.bat`** (or run `python app.py` / `uv run --python 3.14 python app.py`).

### Option B: Cloud-Built Standalone `.exe` (GitHub Actions)
Push a version tag (e.g. `git tag v1.0.0 && git push --tags`) or trigger the **Build Standalone Windows EXE** workflow in the GitHub **Actions** tab to download a single-file `WinMCP-Gemini-Bridge.exe` with zero Python setup needed.

---

## Connecting to Google Gemini Web / Mobile

1. Launch **WinMCP Gemini Bridge** and click **Auto-Install Prerequisites** (first run only).
2. Click **▶ Start Bridge** and wait ~5 seconds until the top-right badge turns **`● LIVE & VERIFIED`**.
3. Open [gemini.google.com](https://gemini.google.com) -> **Customize (or Settings) -> Connectors -> `+ Custom`**.
4. Click **Copy URL** in the app and paste it into **MCP Server URL**.
5. Expand **Additional settings -> Show more**, then paste **Copy ID** (`gemini-win-client`) and **Copy Secret**.
6. Click **Next** and approve the link. You can now invoke `@Windows` natively across multi-step desktop tasks from Gemini Web or the Gemini mobile app while your PC bridge is running.

## License

MIT
