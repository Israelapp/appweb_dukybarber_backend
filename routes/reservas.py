"""API pública de reservas.

Reglas de negocio:
- Solo se puede reservar en días/horas configurados por el barbero.
- No se puede reservar en el pasado ni con demasiada antelación.
- Un slot solo puede tener una reserva activa (índice único en la DB).
- La petición es idempotente: repetir la misma reserva devuelve la existente.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from app import db
from models.configuracion import Configuracion
from models.reserva import Reserva
from routes.email_service import queue_emails_nueva_reserva
from security import admin_api_required, rate_limit
from services.catalogo import duracion_servicio, resolver_servicio

reservas_bp = Blueprint("reservas", __name__)

TELEFONO_ES = re.compile(r"^(\+34|0034)?[6789]\d{8}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")

MAX_DAYS_AHEAD = int(os.getenv("MAX_DAYS_AHEAD", "90"))
LEAD_MINUTES = int(os.getenv("BOOKING_LEAD_MINUTES", "0"))
TIMEZONE = os.getenv("BUSINESS_TIMEZONE", "Europe/Madrid")


def now_local() -> datetime:
    """Hora local de la barbería, sin tzinfo (la DB guarda hora local naive)."""
    return datetime.now(ZoneInfo(TIMEZONE)).replace(tzinfo=None, second=0, microsecond=0)


def _parse_date(fecha_str: str) -> datetime | None:
    try:
        return datetime.strptime(fecha_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def generar_slots(
    fecha_str: str,
    cfg: Configuracion,
    ahora: datetime | None = None,
    duracion: int | None = None,
) -> list[str]:
    """Devuelve las horas de inicio libres para una fecha (YYYY-MM-DD).

    `duracion` es la duración del servicio que se quiere reservar. Los huecos
    se ofrecen en pasos de `cfg.duracion_cita`, pero solo si el servicio entero
    cabe antes del cierre, sin pisar la pausa ni otra cita en curso.
    """
    fecha = _parse_date(fecha_str)
    if fecha is None:
        return []

    dias_permitidos = [int(d) for d in (cfg.dias_trabajo or "").split(",") if d.strip().isdigit()]
    dia_semana = fecha.weekday() + 1  # 1=lunes ... 7=domingo
    if dia_semana not in dias_permitidos:
        return []

    try:
        apertura = datetime.strptime(f"{fecha_str} {cfg.hora_apertura}", "%Y-%m-%d %H:%M")
        cierre = datetime.strptime(f"{fecha_str} {cfg.hora_cierre}", "%Y-%m-%d %H:%M")
    except ValueError:
        return []

    paso = timedelta(minutes=max(5, int(cfg.duracion_cita or 30)))
    dur = timedelta(minutes=max(5, int(duracion or cfg.duracion_cita or 30)))

    pausa_ini = pausa_fin = None
    if cfg.pausa_inicio and cfg.pausa_fin:
        try:
            pausa_ini = datetime.strptime(f"{fecha_str} {cfg.pausa_inicio}", "%Y-%m-%d %H:%M")
            pausa_fin = datetime.strptime(f"{fecha_str} {cfg.pausa_fin}", "%Y-%m-%d %H:%M")
        except ValueError:
            pausa_ini = pausa_fin = None

    inicio_dia = datetime.combine(fecha.date(), datetime.min.time())
    fin_dia = inicio_dia + timedelta(days=1)

    reservas = Reserva.query.filter(
        Reserva.fecha_hora >= inicio_dia,
        Reserva.fecha_hora < fin_dia,
        Reserva.estado != "cancelada",
    ).all()

    ocupados = [
        (
            reserva.fecha_hora,
            reserva.fecha_hora
            + timedelta(minutes=max(5, int(reserva.duracion or cfg.duracion_cita or 30))),
        )
        for reserva in reservas
    ]

    ahora = ahora or now_local()
    limite = ahora + timedelta(minutes=max(0, LEAD_MINUTES))

    slots: list[str] = []
    actual = apertura
    while actual + dur <= cierre:
        fin = actual + dur

        # La cita entera debe caber fuera de la pausa del mediodía.
        if pausa_ini and pausa_fin and actual < pausa_fin and pausa_ini < fin:
            actual = pausa_fin
            continue

        choca = any(actual < fin_ocupado and inicio_ocupado < fin for inicio_ocupado, fin_ocupado in ocupados)
        if actual > limite and not choca:
            slots.append(actual.strftime("%H:%M"))

        actual += paso

    return slots


def _validar_reserva(data: dict, cfg: Configuracion) -> tuple[dict, dict]:
    """Devuelve (datos_limpios, errores)."""
    errores: dict[str, str] = {}
    duracion = int(cfg.duracion_cita or 30)

    nombre = str(data.get("nombre") or "").strip()
    email = str(data.get("email") or "").strip().lower()
    telefono = str(data.get("telefono") or "").strip()
    servicio = str(data.get("servicio") or "").strip()
    fecha_hora_str = str(data.get("fecha_hora") or "").strip()

    telefono = re.sub(r"[\s\.\-()]", "", telefono)

    if len(nombre) < 2:
        errores["nombre"] = "El nombre es obligatorio."
    elif len(nombre) > 80:
        errores["nombre"] = "El nombre es demasiado largo."

    if not email:
        errores["email"] = "El email es obligatorio."
    elif not EMAIL_RE.match(email) or len(email) > 120:
        errores["email"] = "El email no parece válido."

    if telefono and not TELEFONO_ES.match(telefono):
        errores["telefono"] = "Teléfono inválido. Debe ser un número español de 9 dígitos."

    if not servicio:
        errores["servicio"] = "Selecciona un servicio."
    elif len(servicio) > 100:
        errores["servicio"] = "Servicio inválido."
    else:
        catalogo = resolver_servicio(servicio)
        if catalogo is None:
            errores["servicio"] = "Ese servicio no existe."
        else:
            servicio = catalogo["nombre"]
            duracion = int(catalogo["duracion"])

    if not fecha_hora_str:
        errores["fecha_hora"] = "La fecha y hora son obligatorias."

    if errores:
        return {}, errores

    try:
        fecha = datetime.fromisoformat(fecha_hora_str)
    except ValueError:
        return {}, {"fecha_hora": "Formato inválido."}

    fecha = fecha.replace(second=0, microsecond=0)
    ahora = now_local()

    if fecha <= ahora:
        return {}, {"fecha_hora": "Esa hora ya ha pasado. Elige otra."}

    if fecha > ahora + timedelta(days=MAX_DAYS_AHEAD):
        return {}, {"fecha_hora": f"Solo se puede reservar con {MAX_DAYS_AHEAD} días de antelación."}

    return {
        "nombre": nombre,
        "email": email,
        "telefono": telefono or None,
        "servicio": servicio,
        "duracion": duracion,
        "fecha_hora": fecha,
        "hora_str": fecha.strftime("%H:%M"),
    }, {}


@reservas_bp.get("/slots")
@rate_limit("slots", limit=120, window_seconds=60)
def get_slots():
    fecha = request.args.get("fecha", "")
    if not _parse_date(fecha):
        return jsonify({"error": "Parámetro fecha inválido (YYYY-MM-DD)."}), 400

    cfg = Configuracion.get_or_create()
    servicio_param = request.args.get("servicio")
    servicio = resolver_servicio(servicio_param) if servicio_param else None
    duracion = duracion_servicio(servicio_param, cfg.duracion_cita)
    slots = generar_slots(fecha, cfg, duracion=duracion)
    return jsonify({
        "slots": slots,
        "duracion": duracion,
        "servicio": servicio["nombre"] if servicio else None,
    })


@reservas_bp.get("/config")
@rate_limit("config", limit=120, window_seconds=60)
def get_config_publica():
    cfg = Configuracion.get_or_create()
    return jsonify({
        "nombre_negocio": cfg.nombre_negocio,
        "hora_apertura": cfg.hora_apertura,
        "hora_cierre": cfg.hora_cierre,
        "dias_trabajo": cfg.dias_trabajo,
        "duracion_cita": cfg.duracion_cita,
        "telefono_negocio": cfg.telefono_negocio,
        "direccion": cfg.direccion,
        "pausa_inicio": cfg.pausa_inicio,
        "pausa_fin": cfg.pausa_fin,
    })


@reservas_bp.post("/reservas")
@rate_limit("nueva_reserva", limit=8, window_seconds=3600)
def crear_reserva():
    data = request.get_json(silent=True) or {}

    # Honeypot: los bots rellenan todos los campos. Los humanos no lo ven.
    if str(data.get("website") or "").strip():
        return jsonify({"ok": True, "reserva": None}), 201

    cfg = Configuracion.get_or_create()
    limpio, errores = _validar_reserva(data, cfg)
    if errores:
        return jsonify({"ok": False, "errores": errores}), 422

    fecha_hora = limpio["fecha_hora"]

    # Idempotencia: mismo email + mismo slot = devolvemos la reserva existente.
    existente = Reserva.query.filter(
        Reserva.fecha_hora == fecha_hora,
        Reserva.email == limpio["email"],
        Reserva.estado != "cancelada",
    ).first()
    if existente:
        return jsonify({"ok": True, "reserva": existente.to_dict(), "duplicada": True}), 200

    slots = generar_slots(
        fecha_hora.strftime("%Y-%m-%d"), cfg, duracion=limpio["duracion"]
    )
    if limpio["hora_str"] not in slots:
        return jsonify({
            "ok": False,
            "errores": {"fecha_hora": "Ese horario ya no está disponible. Elige otro."},
        }), 409

    reserva = Reserva(
        nombre=limpio["nombre"],
        email=limpio["email"],
        telefono=limpio["telefono"],
        servicio=limpio["servicio"],
        duracion=limpio["duracion"],
        fecha_hora=fecha_hora,
    )
    db.session.add(reserva)

    try:
        db.session.commit()
    except IntegrityError:
        # Otra petición ganó la carrera por el mismo slot.
        db.session.rollback()
        return jsonify({
            "ok": False,
            "errores": {"fecha_hora": "Ese horario acaba de ocuparse. Elige otro."},
        }), 409

    queue_emails_nueva_reserva(reserva)

    return jsonify({"ok": True, "reserva": reserva.to_dict()}), 201


# ─── Endpoints de administración (protegidos) ────────────────────────────────

@reservas_bp.get("/reservas")
@admin_api_required
def listar_reservas():
    estado = request.args.get("estado")
    limite = min(int(request.args.get("limit", 200)), 500)

    query = Reserva.query.order_by(Reserva.fecha_hora.asc())
    if estado in ("pendiente", "confirmada", "cancelada"):
        query = query.filter_by(estado=estado)

    return jsonify([r.to_dict() for r in query.limit(limite).all()])


@reservas_bp.patch("/reservas/<int:reserva_id>/estado")
@admin_api_required
def cambiar_estado(reserva_id: int):
    reserva = db.get_or_404(Reserva, reserva_id)
    data = request.get_json(silent=True) or {}
    nuevo = data.get("estado")

    if nuevo not in ("pendiente", "confirmada", "cancelada"):
        return jsonify({"ok": False, "error": "Estado inválido."}), 400

    reserva.estado = nuevo
    db.session.commit()
    return jsonify({"ok": True, "reserva": reserva.to_dict()})


@reservas_bp.delete("/reservas/<int:reserva_id>")
@admin_api_required
def eliminar_reserva(reserva_id: int):
    reserva = db.get_or_404(Reserva, reserva_id)
    db.session.delete(reserva)
    db.session.commit()
    return jsonify({"ok": True})
