"""Fábrica de la aplicación Flask de Duky Barber.

Cambios clave respecto a la versión anterior:
- La base de datos se configura por variable de entorno (DATABASE_URL), con
  SQLite solo como fallback de desarrollo.
- Logs en JSON (una línea por petición) para poder diagnosticar en Render.
- Endpoint /api/health para monitorización y para despertar el servicio.
- Cabeceras de seguridad y límite de tamaño de petición.
- Índices (incluido uno único parcial) que impiden dobles reservas del mismo
  slot incluso con dos peticiones simultáneas.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from datetime import timedelta

from dotenv import load_dotenv
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()

db = SQLAlchemy()
log = logging.getLogger("duky")

DEFAULT_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://appweb-dukybarber-frontend.vercel.app",
    "https://dukybarber.es",
    "https://www.dukybarber.es",
)

# Índices que db.create_all() no puede añadir a tablas ya existentes.
# El índice único parcial es la garantía real de que un slot no se vende dos veces.
INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS ix_reservas_fecha_hora ON reservas (fecha_hora)",
    "CREATE INDEX IF NOT EXISTS ix_reservas_estado ON reservas (estado)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_reservas_slot_activo "
    "ON reservas (fecha_hora) WHERE estado <> 'cancelada'",
)

# Columnas añadidas después del primer despliegue (create_all no las crea).
COLUMN_MIGRATIONS = (
    "ALTER TABLE configuracion ADD COLUMN qr_url VARCHAR(300) DEFAULT ''",
    "ALTER TABLE reservas ADD COLUMN duracion INTEGER DEFAULT 30",
)


class JsonFormatter(logging.Formatter):
    """Formatea cada log como una línea JSON (Render los agrupa bien)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("request_id", "method", "path", "status", "duration_ms", "ip"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _setup_logging() -> None:
    if os.getenv("LOG_FORMAT", "json").lower() == "text":
        formatter: logging.Formatter = logging.Formatter("%(levelname)s %(name)s %(message)s")
    else:
        formatter = JsonFormatter()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO"))

    # Werkzeug ya lo registramos nosotros con más detalle.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


_setup_logging()


def _database_uri() -> str:
    """Normaliza DATABASE_URL para SQLAlchemy y elige driver según el motor."""
    uri = (os.getenv("DATABASE_URL") or os.getenv("SQLALCHEMY_DATABASE_URI") or "").strip()
    if not uri:
        return "sqlite:///duky_barber.db"

    if uri.startswith("postgres://"):
        uri = "postgresql+pg8000://" + uri[len("postgres://"):]
    elif uri.startswith("postgresql://"):
        uri = "postgresql+pg8000://" + uri[len("postgresql://"):]
    elif uri.startswith("postgresql+psycopg2://"):
        uri = "postgresql+pg8000://" + uri[len("postgresql+psycopg2://"):]
    return uri


def _allowed_origins() -> list[str]:
    raw = os.getenv("ALLOWED_ORIGINS", "")
    if not raw.strip():
        origins = list(DEFAULT_ORIGINS)
    else:
        origins = [item.strip() for item in raw.split(",") if item.strip()]

    # Previews de Vercel (duky-xxx.vercel.app) sin tener que añadirlas a mano.
    if os.getenv("ALLOW_VERCEL_PREVIEWS", "true").lower() == "true":
        origins.append(r"https://.*\.vercel\.app")
    return origins


def _init_database(app: Flask) -> None:
    """Crea tablas/índices con reintentos (Render tarda en aceptar conexiones)."""
    from models.configuracion import Configuracion  # noqa: F401  (registra el modelo)
    from models.reserva import Reserva  # noqa: F401

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            with app.app_context():
                db.create_all()
                for statement in COLUMN_MIGRATIONS:
                    try:
                        db.session.execute(text(statement))
                        db.session.commit()
                    except Exception as exc:  # la columna ya existe
                        db.session.rollback()
                        log.debug("Migración omitida (%s): %s", statement, exc)

                for statement in INDEX_STATEMENTS:
                    try:
                        db.session.execute(text(statement))
                        db.session.commit()
                    except Exception as exc:  # índice ya existente / datos duplicados
                        db.session.rollback()
                        log.warning("No se pudo crear índice: %s (%s)", statement, exc)

                if Configuracion.query.first() is None:
                    db.session.add(Configuracion())
                    db.session.commit()
            return
        except Exception as exc:  # pragma: no cover - depende de la red
            last_error = exc
            log.warning("Base de datos no disponible (intento %s/3): %s", attempt, exc)
            time.sleep(2 * attempt)

    log.error("No se pudo inicializar la base de datos: %s", last_error)


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)

    debug = os.getenv("FLASK_ENV", "production").lower() == "development"
    secret_key = os.getenv("SECRET_KEY", "dev-secret")

    app.config.update(
        SECRET_KEY=secret_key,
        SQLALCHEMY_DATABASE_URI=_database_uri(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={
            "pool_pre_ping": True,
            "pool_recycle": 300,
        },
        # Cookies de sesión solo para el panel de administración.
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=not debug,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=16 * 1024,
        JSON_SORT_KEYS=False,
        PREFERRED_URL_SCHEME="https",
    )

    if test_config:
        app.config.update(test_config)
        app.config["SESSION_COOKIE_SECURE"] = False
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}

    if not debug and secret_key == "dev-secret":
        log.warning("SECRET_KEY no configurada: las sesiones del panel no serán seguras.")

    # Render pone la app detrás de un proxy: confiamos en X-Forwarded-*.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    db.init_app(app)

    CORS(
        app,
        resources={r"/api/*": {"origins": _allowed_origins()}},
        methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
        max_age=86400,
    )

    from routes.admin import admin_bp
    from routes.reservas import reservas_bp

    app.register_blueprint(reservas_bp, url_prefix="/api")
    app.register_blueprint(admin_bp, url_prefix="/admin")

    _register_request_lifecycle(app)
    _register_error_handlers(app)
    _register_health(app)

    # CSRF para todos los formularios del panel.
    from security import csrf_protect, csrf_token

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.before_request(csrf_protect)

    _init_database(app)
    return app


def _register_request_lifecycle(app: Flask) -> None:
    @app.before_request
    def _start_timer() -> None:
        g.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        g.start_time = time.perf_counter()

    @app.after_request
    def _finish(response):
        elapsed_ms = round((time.perf_counter() - getattr(g, "start_time", time.perf_counter())) * 1000, 1)
        response.headers["X-Request-ID"] = getattr(g, "request_id", "-")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")

        if request.path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store"
        elif request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"

        log.info(
            "request",
            extra={
                "request_id": getattr(g, "request_id", "-"),
                "method": request.method,
                "path": request.path,
                "status": response.status_code,
                "duration_ms": elapsed_ms,
                "ip": request.headers.get("X-Forwarded-For", request.remote_addr),
            },
        )
        return response


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(Exception)
    def _handle(exc):  # noqa: ANN001
        if isinstance(exc, HTTPException):
            code = exc.code or 500
            message = exc.description
        else:
            code = 500
            message = "Error interno del servidor."
            log.exception("Excepción no controlada en %s", request.path)

        if request.path.startswith("/api/") or request.is_json:
            return jsonify({"ok": False, "error": message}), code

        if isinstance(exc, HTTPException):
            return exc
        return "Error interno del servidor.", 500


def _register_health(app: Flask) -> None:
    @app.get("/")
    def _root():
        return jsonify({
            "service": "dukybarber-api",
            "status": "ok",
            "health": "/api/health",
        })

    @app.get("/health")
    @app.get("/api/health")
    def _health():
        db_ok = True
        try:
            db.session.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - depende de la DB
            db_ok = False
            log.error("Healthcheck DB: %s", exc)

        return (
            jsonify({
                "ok": db_ok,
                "status": "ok" if db_ok else "degraded",
                "db": "ok" if db_ok else "error",
                "version": os.getenv("APP_VERSION", "2.0.0"),
            }),
            200 if db_ok else 503,
        )
