"""Panel de administración (HTML server-side)."""

from __future__ import annotations

import os
import re
from datetime import datetime

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app import db
from models.configuracion import Configuracion
from models.reserva import Reserva
from routes.email_service import enviar_cambio_estado
from security import client_ip, credentials_ok, rate_limit

admin_bp = Blueprint("admin", __name__)

HORA_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DURACIONES = (10, 15, 20, 25, 30, 40, 45, 50, 60, 75, 90, 120)
ESTADOS = ("pendiente", "confirmada", "cancelada")
LOGIN_LIMIT = 5
LOGIN_WINDOW = 900  # 15 minutos


def _login_limiter():
    from security import _limiter  # noqa: PLC0415 (import perezoso para evitar ciclos)

    return _limiter("admin_login", LOGIN_LIMIT, LOGIN_WINDOW)


@admin_bp.before_request
def _no_index() -> None:
    session.permanent = True


@admin_bp.route("/login", methods=["GET", "POST"])
def login():
    error = None
    username_hint = os.getenv("ADMIN_USERNAME", "admin")
    password_configurada = bool(os.getenv("ADMIN_PASSWORD"))

    if request.method == "POST":
        allowed, retry_after = _login_limiter().hit(client_ip())
        if not allowed:
            abort(429, description=f"Demasiados intentos. Prueba de nuevo en {retry_after // 60 + 1} minutos.")

        usuario = request.form.get("usuario", "")
        clave = request.form.get("clave", "")

        if not password_configurada:
            error = "El panel no está configurado: falta ADMIN_PASSWORD en el servidor."
        elif credentials_ok(usuario, clave):
            session.clear()
            session["admin_logged_in"] = True
            session.permanent = True
            return redirect(url_for("admin.panel"))
        else:
            error = "Credenciales incorrectas."

    return render_template(
        "admin/login.html",
        error=error,
        username_hint=username_hint,
        password_configurada=password_configurada,
    )


@admin_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


@admin_bp.route("/")
def panel():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    estado = request.args.get("estado", "todas")
    query = Reserva.query.order_by(Reserva.fecha_hora.asc())
    if estado in ESTADOS:
        query = query.filter_by(estado=estado)

    ahora = datetime.now()
    return render_template(
        "admin/panel.html",
        reservas=query.all(),
        estado_filtro=estado,
        totales=Reserva.query.count(),
        pendientes=Reserva.query.filter_by(estado="pendiente").count(),
        confirmadas=Reserva.query.filter_by(estado="confirmada").count(),
        canceladas=Reserva.query.filter_by(estado="cancelada").count(),
        proximas=Reserva.query.filter(Reserva.fecha_hora >= ahora, Reserva.estado != "cancelada").count(),
        ahora=ahora,
        cfg=Configuracion.get_or_create(),
    )


@admin_bp.post("/reservas/<int:reserva_id>/estado")
def cambiar_estado(reserva_id: int):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    reserva = db.get_or_404(Reserva, reserva_id)
    nuevo = request.form.get("estado")
    mensaje = (request.form.get("mensaje") or "").strip()[:500]

    if nuevo not in ESTADOS:
        flash("Estado inválido.", "error")
        return redirect(url_for("admin.panel", estado=request.form.get("filtro_actual", "todas")))

    reserva.estado = nuevo
    db.session.commit()

    if nuevo in ("confirmada", "cancelada"):
        enviar_cambio_estado(reserva, mensaje_personalizado=mensaje)

    flash(f"Reserva de {reserva.nombre} actualizada a «{nuevo}».", "success")
    return redirect(url_for("admin.panel", estado=request.form.get("filtro_actual", "todas")))


@admin_bp.post("/reservas/<int:reserva_id>/eliminar")
def eliminar(reserva_id: int):
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    reserva = db.get_or_404(Reserva, reserva_id)
    nombre = reserva.nombre
    db.session.delete(reserva)
    db.session.commit()
    flash(f"Reserva de {nombre} eliminada.", "info")
    return redirect(url_for("admin.panel"))


@admin_bp.route("/configuracion", methods=["GET", "POST"])
def configuracion():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    cfg = Configuracion.get_or_create()

    if request.method == "POST":
        errores = _aplicar_configuracion(cfg, request.form)
        if errores:
            for error in errores:
                flash(error, "error")
        else:
            db.session.commit()
            flash("Configuración guardada correctamente.", "success")
            return redirect(url_for("admin.configuracion"))

    dias_activos = [int(d) for d in (cfg.dias_trabajo or "").split(",") if d.strip().isdigit()]
    return render_template(
        "admin/configuracion.html",
        cfg=cfg,
        dias_activos=dias_activos,
        duraciones=DURACIONES,
    )


def _aplicar_configuracion(cfg: Configuracion, form) -> list[str]:
    """Valida y aplica el formulario. Devuelve lista de errores."""
    errores: list[str] = []

    nombre = (form.get("nombre_negocio") or "").strip()
    email = (form.get("email_negocio") or "").strip()
    telefono = (form.get("telefono_negocio") or "").strip()
    direccion = (form.get("direccion") or "").strip()
    apertura = form.get("hora_apertura", "09:00")
    cierre = form.get("hora_cierre", "20:00")
    pausa_inicio = (form.get("pausa_inicio") or "").strip()
    pausa_fin = (form.get("pausa_fin") or "").strip()
    dias = [d for d in form.getlist("dias_trabajo") if d.isdigit() and 1 <= int(d) <= 7]

    try:
        duracion = int(form.get("duracion_cita", 30))
    except (TypeError, ValueError):
        duracion = 0

    if not nombre:
        errores.append("El nombre del negocio es obligatorio.")

    for etiqueta, valor in (("apertura", apertura), ("cierre", cierre)):
        if not HORA_RE.match(valor):
            errores.append(f"La hora de {etiqueta} no es válida (HH:MM).")

    if pausa_inicio or pausa_fin:
        if not (HORA_RE.match(pausa_inicio) and HORA_RE.match(pausa_fin)):
            errores.append("La pausa debe tener hora de inicio y de fin válidas.")
        elif pausa_inicio >= pausa_fin:
            errores.append("La pausa termina antes de empezar.")

    if HORA_RE.match(apertura) and HORA_RE.match(cierre) and apertura >= cierre:
        errores.append("La hora de cierre debe ser posterior a la de apertura.")

    if duracion not in DURACIONES:
        errores.append("La duración de la cita no es válida.")

    if not dias:
        errores.append("Selecciona al menos un día de trabajo.")

    if errores:
        return errores

    cfg.nombre_negocio = nombre
    cfg.email_negocio = email
    cfg.telefono_negocio = telefono
    cfg.direccion = direccion
    cfg.hora_apertura = apertura
    cfg.hora_cierre = cierre
    cfg.duracion_cita = duracion
    cfg.pausa_inicio = pausa_inicio
    cfg.pausa_fin = pausa_fin
    cfg.dias_trabajo = ",".join(sorted(dias, key=int))
    return []


@admin_bp.route("/qr", methods=["GET", "POST"])
def qr():
    if not session.get("admin_logged_in"):
        return redirect(url_for("admin.login"))

    cfg = Configuracion.get_or_create()
    url = cfg.qr_url or os.getenv("APP_URL", "https://www.dukybarber.es/")

    if request.method == "POST":
        nueva = (request.form.get("url") or "").strip()
        if not nueva.startswith(("http://", "https://")):
            flash("La URL debe empezar por http:// o https://", "error")
        else:
            cfg.qr_url = nueva[:300]
            db.session.commit()
            flash("QR actualizado correctamente.", "success")
            return redirect(url_for("admin.qr"))

    return render_template("admin/qr.html", cfg=cfg, url=url)
