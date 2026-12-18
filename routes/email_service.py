"""Envío de emails transaccionales con Resend.

- Se ejecutan en un pool de hilos: la respuesta HTTP no espera al email.
- Escapan los datos del cliente antes de meterlos en el HTML.
- Reintentan con backoff si Resend falla puntualmente.
"""

from __future__ import annotations

import atexit
import html
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

import resend

log = logging.getLogger("duky.email")

resend.api_key = os.getenv("RESEND_API_KEY")

REMITENTE = os.getenv("MAIL_FROM", "Duky Barber <reservas@dukybarber.es>")
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="email")
atexit.register(_executor.shutdown, wait=False)

_FOOTER = (
    '<hr style="border-color:rgba(201,168,76,0.2);margin:24px 0;">'
    '<p style="color:#888880;font-size:0.78rem;text-align:center;">'
    "© 2026 Duky Barber · Todos los derechos reservados</p>"
)

_WRAPPER_OPEN = (
    '<div style="font-family:sans-serif;max-width:500px;margin:auto;background:#181818;'
    'color:#F0EDE6;padding:32px;border-radius:8px;">'
    '<h1 style="font-size:2rem;color:#C9A84C;margin-bottom:4px;">Duky Barber</h1>'
    '<p style="color:#888880;margin-bottom:24px;">Barbería profesional · Desde 2018</p>'
)


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


def _send(payload: dict, label: str) -> bool:
    if not resend.api_key:
        log.warning("RESEND_API_KEY no configurada: email '%s' no enviado.", label)
        return False

    for attempt in range(1, 4):
        try:
            resend.Emails.send(payload)
            log.info("Email '%s' enviado a %s", label, payload.get("to"))
            return True
        except Exception as exc:  # pragma: no cover - depende del proveedor
            log.warning("Email '%s' falló (intento %s/3): %s", label, attempt, exc)
            if attempt < 3:
                time.sleep(1.5 * attempt)

    log.error("Email '%s' descartado tras 3 intentos.", label)
    return False


def _enviar_en_hilo(payload: dict, label: str) -> None:
    _executor.submit(_send, payload, label)


def _detalle_reserva(reserva) -> str:
    return (
        '<div style="background:#222;border:1px solid rgba(201,168,76,0.3);'
        'border-radius:6px;padding:20px;margin:24px 0;">'
        f'<p style="margin:6px 0;"><strong>Servicio:</strong> {_esc(reserva.servicio)}</p>'
        f'<p style="margin:6px 0;"><strong>Fecha y hora:</strong> '
        f'{reserva.fecha_hora.strftime("%d/%m/%Y a las %H:%M")}</p>'
        "</div>"
    )


def enviar_confirmacion(reserva) -> None:
    """Email al cliente al crear la reserva (estado pendiente)."""
    body = (
        _WRAPPER_OPEN
        + f'<h2 style="font-size:1.1rem;margin-bottom:16px;">¡Hola, {_esc(reserva.nombre)}!</h2>'
        '<p>Tu reserva ha sido recibida y está '
        '<strong style="color:#C9A84C;">pendiente de confirmación</strong>.</p>'
        + _detalle_reserva(reserva)
        + '<p style="color:#888880;font-size:0.85rem;">'
        "Te avisaremos por email en cuanto confirmemos tu cita.</p>"
        + _FOOTER
        + "</div>"
    )
    _send({
        "from": REMITENTE,
        "to": [reserva.email],
        "subject": "✂️ Reserva recibida — Duky Barber",
        "html": body,
    }, "confirmacion")


def enviar_notificacion_admin(reserva) -> None:
    """Avisa al barbero de una nueva reserva."""
    admin_email = os.getenv("ADMIN_EMAIL")
    if not admin_email:
        log.warning("ADMIN_EMAIL no configurada: no se avisa de la nueva reserva.")
        return

    body = (
        '<div style="font-family:sans-serif;padding:24px;">'
        "<h2>Nueva reserva recibida</h2><ul>"
        f"<li><strong>Nombre:</strong> {_esc(reserva.nombre)}</li>"
        f"<li><strong>Email:</strong> {_esc(reserva.email)}</li>"
        f"<li><strong>Teléfono:</strong> {_esc(reserva.telefono or '—')}</li>"
        f"<li><strong>Servicio:</strong> {_esc(reserva.servicio)}</li>"
        f"<li><strong>Fecha/Hora:</strong> {reserva.fecha_hora.strftime('%d/%m/%Y %H:%M')}</li>"
        "</ul></div>"
    )
    _send({
        "from": REMITENTE,
        "to": [admin_email],
        "subject": f"🔔 Nueva reserva — {reserva.nombre}",
        "html": body,
    }, "admin")


def enviar_cambio_estado(reserva, mensaje_personalizado: str = "") -> None:
    """Email al cliente cuando el barbero confirma o cancela (síncrono: lo espera el panel)."""
    if reserva.estado == "confirmada":
        asunto = "✅ Tu reserva está confirmada — Duky Barber"
        titulo = "¡Tu cita está confirmada!"
        color = "#5cb85c"
        cuerpo = "Tu reserva ha sido <strong style='color:#5cb85c;'>confirmada</strong>. ¡Te esperamos!"
    elif reserva.estado == "cancelada":
        asunto = "❌ Tu reserva fue cancelada — Duky Barber"
        titulo = "Tu cita fue cancelada"
        color = "#e05555"
        cuerpo = "Lamentamos informarte de que tu reserva ha sido <strong style='color:#e05555;'>cancelada</strong>."
    else:
        return

    mensaje_extra = ""
    if mensaje_personalizado:
        mensaje_extra = (
            f'<div style="background:#222;border-left:3px solid {color};border-radius:4px;'
            'padding:16px 20px;margin:20px 0;">'
            '<p style="margin:0;color:#F0EDE6;font-size:0.92rem;"><strong>Mensaje del barbero:</strong></p>'
            f'<p style="margin:8px 0 0;color:#ccc;font-size:0.9rem;">{_esc(mensaje_personalizado)}</p></div>'
        )

    body = (
        _WRAPPER_OPEN
        + f'<h2 style="font-size:1.1rem;margin-bottom:16px;color:{color};">{titulo}</h2>'
        + f"<p>Hola {_esc(reserva.nombre)}, {cuerpo}</p>"
        + _detalle_reserva(reserva)
        + mensaje_extra
        + '<p style="color:#888880;font-size:0.85rem;">'
        "Si tienes dudas, responde a este correo o contáctanos por Instagram.</p>"
        + _FOOTER
        + "</div>"
    )
    _send({
        "from": REMITENTE,
        "to": [reserva.email],
        "subject": asunto,
        "html": body,
    }, "cambio_estado")


def queue_emails_nueva_reserva(reserva) -> None:
    """Encola los dos emails de una reserva nueva sin bloquear la respuesta."""
    # Los datos se leen aquí, dentro de la petición y con la sesión activa.
    datos = {
        "nombre": reserva.nombre,
        "email": reserva.email,
        "telefono": reserva.telefono,
        "servicio": reserva.servicio,
        "fecha_hora": reserva.fecha_hora,
    }

    class _Snapshot:
        def __init__(self, values: dict) -> None:
            self.__dict__.update(values)

    snapshot = _Snapshot(datos)
    _executor.submit(enviar_confirmacion, snapshot)
    _executor.submit(enviar_notificacion_admin, snapshot)
