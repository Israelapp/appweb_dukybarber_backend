"""Catálogo de servicios de la barbería.

El precio y la duración son la fuente de verdad del backend: el frontend puede
mostrarlos, pero nunca decide cuánto dura una cita ni cuánto cuesta.
"""

from __future__ import annotations

SERVICIOS = (
    {"id": "fade", "nombre": "Fade & Style", "duracion": 30, "precio": 15},
    {"id": "clasico", "nombre": "Corte a tijera", "duracion": 45, "precio": 20},
    {"id": "barba", "nombre": "Barba & perfilado", "duracion": 30, "precio": 15},
    {"id": "completo", "nombre": "Servicio completo", "duracion": 60, "precio": 25},
)

_POR_ID = {servicio["id"]: servicio for servicio in SERVICIOS}
_POR_NOMBRE = {servicio["nombre"].casefold(): servicio for servicio in SERVICIOS}


def resolver_servicio(valor: str | None) -> dict | None:
    """Acepta el id (`completo`) o el nombre antiguo (`Servicio completo`)."""
    if not valor:
        return None
    clave = str(valor).strip()
    return _POR_ID.get(clave.casefold()) or _POR_NOMBRE.get(clave.casefold())


def duracion_servicio(valor: str | None, por_defecto: int = 30) -> int:
    servicio = resolver_servicio(valor)
    return int(servicio["duracion"]) if servicio else int(por_defecto or 30)


def listar_servicios() -> list[dict]:
    return [dict(servicio) for servicio in SERVICIOS]
