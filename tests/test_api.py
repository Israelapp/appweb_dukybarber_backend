"""Tests de la API y del panel de administración."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Madrid")


def _fecha_laborable(dias_adelante: int = 3) -> datetime:
    fecha = datetime.now(TZ) + timedelta(days=dias_adelante)
    while fecha.isoweekday() == 7:  # domingo: cerrado por defecto
        fecha += timedelta(days=1)
    return fecha


def _payload(fecha_hora: str, email: str = "cliente@example.com", servicio: str = "fade") -> dict:
    return {
        "nombre": "Cliente de Prueba",
        "email": email,
        "telefono": "612345678",
        "servicio": servicio,
        "fecha_hora": fecha_hora,
    }


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["db"] == "ok"


def test_config_publica(client):
    data = client.get("/api/config").get_json()
    assert data["nombre_negocio"]
    assert data["duracion_cita"] == 30


def test_slots_en_dia_laborable(client):
    fecha = _fecha_laborable().strftime("%Y-%m-%d")
    data = client.get(f"/api/slots?fecha={fecha}").get_json()
    assert data["slots"], "un día laborable debe tener huecos"
    assert data["slots"][0] >= "09:00"


def test_slots_domingo_vacio(client):
    fecha = datetime.now(TZ)
    while fecha.isoweekday() != 7:
        fecha += timedelta(days=1)
    data = client.get(f"/api/slots?fecha={fecha.strftime('%Y-%m-%d')}").get_json()
    assert data["slots"] == []


def test_reserva_valida_y_duplicada(client):
    fecha = _fecha_laborable().strftime("%Y-%m-%d")
    slots = client.get(f"/api/slots?fecha={fecha}").get_json()["slots"]
    payload = _payload(f"{fecha}T{slots[0]}")

    primera = client.post("/api/reservas", json=payload, environ_base={"REMOTE_ADDR": "10.0.0.1"})
    assert primera.status_code == 201

    segunda = client.post("/api/reservas", json=payload, environ_base={"REMOTE_ADDR": "10.0.0.1"})
    assert segunda.status_code == 200
    assert segunda.get_json()["duplicada"] is True

    # Otro cliente no puede quedarse el mismo hueco.
    otra = client.post(
        "/api/reservas",
        json=_payload(f"{fecha}T{slots[0]}", email="otro@example.com"),
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    assert otra.status_code == 409


def test_servicio_largo_bloquea_huecos_solapados(client):
    fecha = _fecha_laborable().strftime("%Y-%m-%d")
    slots = client.get(f"/api/slots?fecha={fecha}&servicio=completo").get_json()["slots"]
    assert len(slots) >= 2

    reserva = client.post(
        "/api/reservas",
        json=_payload(f"{fecha}T{slots[0]}", servicio="completo"),
        environ_base={"REMOTE_ADDR": "10.0.0.20"},
    )
    assert reserva.status_code == 201
    assert reserva.get_json()["reserva"]["duracion"] == 60

    # El siguiente hueco de 30 min queda dentro de los 60 min del servicio completo.
    solapada = client.post(
        "/api/reservas",
        json=_payload(f"{fecha}T{slots[1]}", email="otro@example.com", servicio="fade"),
        environ_base={"REMOTE_ADDR": "10.0.0.21"},
    )
    assert solapada.status_code == 409

    libres = client.get(f"/api/slots?fecha={fecha}&servicio=fade").get_json()["slots"]
    assert slots[1] not in libres


def test_servicio_desconocido_rechazado(client):
    fecha = _fecha_laborable().strftime("%Y-%m-%d")
    response = client.post(
        "/api/reservas",
        json=_payload(f"{fecha}T10:00", servicio="servicio-inventado"),
        environ_base={"REMOTE_ADDR": "10.0.0.22"},
    )
    assert response.status_code == 422
    assert "servicio" in response.get_json()["errores"]


def test_reserva_en_el_pasado_rechazada(client):
    ayer = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
    response = client.post(
        "/api/reservas",
        json=_payload(f"{ayer}T10:00"),
        environ_base={"REMOTE_ADDR": "10.0.0.3"},
    )
    assert response.status_code == 422
    assert "fecha_hora" in response.get_json()["errores"]


def test_reserva_sin_datos_rechazada(client):
    response = client.post("/api/reservas", json={}, environ_base={"REMOTE_ADDR": "10.0.0.4"})
    assert response.status_code == 422
    assert set(response.get_json()["errores"]) >= {"nombre", "email", "servicio", "fecha_hora"}


def test_reservas_requieren_autenticacion(client):
    assert client.get("/api/reservas").status_code == 401
    assert client.patch("/api/reservas/1/estado", json={"estado": "confirmada"}).status_code == 401
    assert client.delete("/api/reservas/1").status_code == 401


def test_csrf_bloquea_post_sin_token(client):
    response = client.post("/admin/login", data={"usuario": "admin", "clave": "clave-de-prueba"})
    assert response.status_code == 400


def test_login_admin_con_csrf(client):
    html = client.get("/admin/login").get_data(as_text=True)
    token = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)

    malo = client.post(
        "/admin/login",
        data={"_csrf": token, "usuario": "admin", "clave": "incorrecta"},
    )
    assert malo.status_code == 200

    bueno = client.post(
        "/admin/login",
        data={"_csrf": token, "usuario": "admin", "clave": "clave-de-prueba"},
    )
    assert bueno.status_code == 302
    assert bueno.headers["Location"].endswith("/admin/")
