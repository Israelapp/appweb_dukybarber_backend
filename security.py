"""Utilidades de seguridad sin dependencias extra.

- Rate limiting en memoria (suficiente con 1 worker; para escalar, cambiar
  `storage` por Redis).
- Tokens CSRF para el panel de administración.
- Protección de los endpoints JSON de administración.
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections import deque
from functools import wraps

from flask import abort, jsonify, request, session


def client_ip() -> str:
    return request.remote_addr or "unknown"


class RateLimiter:
    """Ventana deslizante en memoria, thread-safe."""

    def __init__(self, limit: int, window_seconds: int, name: str = "default") -> None:
        self.limit = limit
        self.window = window_seconds
        self.name = name
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_cleanup = time.monotonic()

    def hit(self, key: str) -> tuple[bool, int]:
        """Devuelve (permitido, segundos_hasta_reintentar)."""
        now = time.monotonic()
        with self._lock:
            self._cleanup(now)
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > self.window:
                bucket.popleft()

            if len(bucket) >= self.limit:
                retry_after = max(1, int(self.window - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0

    def _cleanup(self, now: float) -> None:
        if now - self._last_cleanup < 60:
            return
        self._last_cleanup = now
        expired = [key for key, bucket in self._hits.items() if not bucket or now - bucket[-1] > self.window]
        for key in expired:
            del self._hits[key]


_LIMITERS: dict[str, RateLimiter] = {}


def _limiter(name: str, limit: int, window_seconds: int) -> RateLimiter:
    limiter = _LIMITERS.get(name)
    if limiter is None:
        limiter = _LIMITERS[name] = RateLimiter(limit, window_seconds, name)
    return limiter


def rate_limit(name: str, limit: int, window_seconds: int):
    """Decorador: limita por IP y nombre de regla."""

    def decorator(func):
        limiter = _limiter(name, limit, window_seconds)

        @wraps(func)
        def wrapper(*args, **kwargs):
            allowed, retry_after = limiter.hit(client_ip())
            if not allowed:
                response = jsonify({
                    "ok": False,
                    "error": "Demasiadas peticiones. Espera un momento e inténtalo de nuevo.",
                })
                response.status_code = 429
                response.headers["Retry-After"] = str(retry_after)
                return response
            return func(*args, **kwargs)

        return wrapper

    return decorator


# ─── CSRF ────────────────────────────────────────────────────────────────────

CSRF_SESSION_KEY = "_csrf"
CSRF_HEADER = "X-CSRF-Token"


def csrf_token() -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_protect() -> None:
    """Valida el token en todas las peticiones no seguras del panel."""
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return
    if not request.path.startswith("/admin"):
        return

    sent = request.form.get("_csrf") or request.headers.get(CSRF_HEADER) or ""
    expected = session.get(CSRF_SESSION_KEY) or ""

    if not sent or not expected or not hmac.compare_digest(sent, expected):
        abort(400, description="Token de seguridad inválido. Recarga la página e inténtalo de nuevo.")


# ─── Autenticación ───────────────────────────────────────────────────────────

def credentials_ok(usuario: str, clave: str) -> bool:
    expected_user = os.getenv("ADMIN_USERNAME", "admin")
    expected_password = os.getenv("ADMIN_PASSWORD")

    if not expected_password:
        return False

    return hmac.compare_digest(usuario, expected_user) and hmac.compare_digest(clave, expected_password)


def admin_api_required(func):
    """Permite sesión de panel o un Bearer token (para scripts/integraciones)."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        if session.get("admin_logged_in"):
            return func(*args, **kwargs)

        token = os.getenv("ADMIN_API_TOKEN")
        header = request.headers.get("Authorization", "")
        if token and header.startswith("Bearer ") and hmac.compare_digest(header[7:], token):
            return func(*args, **kwargs)

        return jsonify({"ok": False, "error": "No autorizado."}), 401

    return wrapper
