"""Fixtures compartidas de los tests."""

from __future__ import annotations

import os

import pytest


@pytest.fixture()
def app(monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "testing")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "clave-de-prueba")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)

    from app import create_app

    application = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SQLALCHEMY_ENGINE_OPTIONS": {},
        "SECRET_KEY": "test-secret",
        "WTF_CSRF_ENABLED": False,
    })

    yield application

    from app import db

    with application.app_context():
        db.session.remove()


@pytest.fixture()
def client(app):
    return app.test_client()
