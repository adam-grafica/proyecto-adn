#!/usr/bin/env python3
"""API Server — Proyecto ADN v2.1
Conecta el vault vivo de ADAM OS con el dashboard 3D.

Endpoints:
  GET /api/health    — Salud del servidor + caché + vault
  GET /api/state     — Estado completo del sistema
  GET /api/organs    — Lista de órganos con señales
  GET /api/processes — Crons/procesos activos
  GET /api/factories — Fábricas (AdamGráfica + MIDI SOFT)
  GET /api/income    — Ingresos
  GET /api/events    — Últimos eventos
  GET /api/alma      — Recomendaciones ALMA
  [*] /<file>        — Archivos estáticos (HTML, JS, CSS)
"""

import json
import os
import sys
import time
import functools
import traceback
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

# ── Import parser ──────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))
import parser

# ── Config ─────────────────────────────────────────────────────
PROJECT_DIR = Path(__file__).parent
PORT = int(os.environ.get("PORT", "8080"))
CACHE_TTL = int(os.environ.get("ADN_CACHE_TTL", "2"))
STARTUP_TIME = time.time()
VERSION = "2.1"

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

# ── CORS + Cache headers ──────────────────────────────────────
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin",
}

# ── Cache ──────────────────────────────────────────────────────
_cache = {}
_cache_meta = {}  # endpoint -> {"ttl": expiry, "last_refreshed": timestamp}


def cached_or_refresh(endpoint, fn):
    now = time.time()
    entry = _cache_meta.get(endpoint)
    if endpoint in _cache and entry and entry.get("ttl", 0) > now:
        return _cache[endpoint]
    # Cache miss — refresh
    print(f"[cache] miss {endpoint} — refreshing", file=sys.stderr)
    data = fn()
    _cache[endpoint] = data
    _cache_meta[endpoint] = {"ttl": now + CACHE_TTL, "last_refreshed": now}
    return data


def get_cache_stats():
    """Return stats about current cache state."""
    now = time.time()
    active = 0
    total_size = 0
    for ep, entry in _cache_meta.items():
        if entry.get("ttl", 0) > now:
            active += 1
            val = _cache.get(ep)
            if val is not None:
                total_size += len(json.dumps(val, ensure_ascii=False))
    return {
        "active_keys": active,
        "memory_estimate_bytes": total_size,
        "ttl_seconds": CACHE_TTL,
    }


def get_vault_stats():
    """Return basic stats about the vault directory."""
    vault_path = Path("/home/adamcloud/adam-os-system")
    files_count = 0
    last_modified = 0
    if vault_path.exists():
        for f in vault_path.rglob("*"):
            if f.is_file():
                files_count += 1
                mtime = f.stat().st_mtime
                if mtime > last_modified:
                    last_modified = mtime
    return {
        "files_count": files_count,
        "last_modified": time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(last_modified)
        )
        if last_modified
        else None,
    }


# ── Error-handling decorator ──────────────────────────────────


def api_handler(method):
    """Decorator that wraps all API handlers in try/except for graceful degradation."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._request_start = time.time()

        def send_with_elapsed(data, status=200):
            self._last_request_time = (time.time() - self._request_start) * 1000  # ms
            self._send_json(data, status)

        try:
            result = method(self, *args, **kwargs)
            # If the handler returned early (via _send_json or _send_file), result is None
            if result is not None:
                # Handler returned data — send it as JSON
                send_with_elapsed(result)
            return result
        except FileNotFoundError as e:
            print(f"[error] FileNotFoundError: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
            send_with_elapsed({"error": str(e), "status": "error"}, 500)
        except json.JSONDecodeError as e:
            print(f"[error] JSONDecodeError: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
            send_with_elapsed({"error": f"JSON error: {e}", "status": "error"}, 500)
        except Exception as e:
            print(f"[error] Unhandled exception: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
            send_with_elapsed({"error": str(e), "status": "error"}, 500)

    return wrapper


# ── HTTP Handler ───────────────────────────────────────────────


class Handler(BaseHTTPRequestHandler):

    def _send_json(self, data, status=200):
        self.send_response(status)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-ADN-Version", VERSION)
        self.send_header("Cache-Control", f"max-age={CACHE_TTL}")
        if hasattr(self, "_last_request_time"):
            self.send_header(
                "X-Request-Time", f"{self._last_request_time:.1f}ms"
            )
        elif hasattr(self, "_request_start"):
            elapsed = (time.time() - self._request_start) * 1000
            self.send_header("X-Request-Time", f"{elapsed:.1f}ms")
        self.end_headers()
        self.wfile.write(
            json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        )

    def _send_file(self, path):
        fpath = PROJECT_DIR / path
        if not fpath.exists() or not fpath.is_file():
            self._send_json({"error": "not found"}, 404)
            return

        ext = fpath.suffix
        mime = MIME_TYPES.get(ext, "application/octet-stream")

        self.send_response(200)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-cache")
        if hasattr(self, "_request_start"):
            elapsed = (time.time() - self._request_start) * 1000
            self.send_header("X-Request-Time", f"{elapsed:.1f}ms")
        self.end_headers()

        with open(fpath, "rb") as f:
            self.wfile.write(f.read())

    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    @api_handler
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        # ── Health endpoint ────────────────────────────────
        if path == "/api/health":
            uptime_secs = time.time() - STARTUP_TIME
            return {
                "status": "alive",
                "version": VERSION,
                "uptime_seconds": round(uptime_secs, 1),
                "uptime_human": _format_uptime(uptime_secs),
                "cache_stats": get_cache_stats(),
                "vault_stats": get_vault_stats(),
            }

        # ── API Routes ──────────────────────────────────────
        if path == "/api/state":
            return cached_or_refresh("state", parser.full_state)

        if path == "/api/organs":
            return cached_or_refresh("organs", lambda: {
                "organs": parser.organos(),
                "signals": parser.senales(),
            })

        if path == "/api/processes":
            return cached_or_refresh("processes", lambda: {
                "processes": parser.procesos(),
            })

        if path == "/api/factories":
            return cached_or_refresh("factories", parser.fabricas)

        if path == "/api/income":
            return cached_or_refresh("income", parser.ingresos)

        if path == "/api/events":
            ev = cached_or_refresh("state", parser.full_state)
            return {
                "events": ev.get("events", []),
                "last_decisions": ev.get("last_decisions", []),
            }

        if path == "/api/alma":
            return cached_or_refresh("alma", parser.alma_sistema)

        if path == "/api":
            return {
                "name": "Proyecto ADN API",
                "version": VERSION,
                "endpoints": [
                    "/api/health — Salud del servidor",
                    "/api/state — Estado completo del sistema",
                    "/api/organs — Órganos + señales",
                    "/api/processes — Crons activos",
                    "/api/factories — Fábricas",
                    "/api/income — Ingresos",
                    "/api/events — Eventos recientes",
                    "/api/alma — Recomendaciones ALMA",
                ],
            }

        # ── Static files ────────────────────────────────────
        if path == "/" or path == "":
            path = "index.html"
        else:
            path = path.lstrip("/")

        if not path:
            path = "index.html"

        return self._send_file(path)

    def log_message(self, fmt, *args):
        # Silencio en producción para no contaminar salida
        pass


def _format_uptime(seconds):
    """Format uptime seconds into human-readable string."""
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


# ── Main ───────────────────────────────────────────────────────


def main():
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"🧬 ADN API Server v{VERSION} — http://0.0.0.0:{PORT}")
    print(f"   Endpoints: http://0.0.0.0:{PORT}/api")
    print(f"   Cache TTL: {CACHE_TTL}s")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n⏹  Server stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
