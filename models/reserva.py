"""Modelos de datos."""

from __future__ import annotations

from datetime import datetime, timezone

from app import db


class Reserva(db.Model):
    __tablename__ = "reservas"

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    telefono = db.Column(db.String(30), nullable=True)
    servicio = db.Column(db.String(100), nullable=False)
    duracion = db.Column(db.Integer, default=30, nullable=False)
    fecha_hora = db.Column(db.DateTime, nullable=False, index=True)
    estado = db.Column(db.String(20), default="pendiente", nullable=False, index=True)
    creada_en = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        nullable=False,
    )

    __table_args__ = (
        db.CheckConstraint(
            "estado IN ('pendiente','confirmada','cancelada')",
            name="ck_reservas_estado",
        ),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "nombre": self.nombre,
            "email": self.email,
            "telefono": self.telefono,
            "servicio": self.servicio,
            "duracion": self.duracion,
            "fecha_hora": self.fecha_hora.strftime("%Y-%m-%dT%H:%M"),
            "fecha_hora_legible": self.fecha_hora.strftime("%d/%m/%Y %H:%M"),
            "estado": self.estado,
            "creada_en": self.creada_en.strftime("%Y-%m-%dT%H:%M:%S"),
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Reserva {self.id} {self.nombre} {self.fecha_hora}>"
