"""Arranque local: `python run.py` (en producción se usa gunicorn)."""

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", debug=True, port=5000, threaded=True)
