# Duky Barber · API y panel de administración

Backend de [dukybarber.es](https://www.dukybarber.es/): API JSON de reservas,
gestión de la agenda y panel privado para el barbero. Está pensado para convivir
con la web de React del repositorio
[`appweb_dukybarber_frontend`](https://github.com/Israelapp/appweb_dukybarber_frontend).

## Stack

- **Flask 3** + **Flask-SQLAlchemy**.
- **PostgreSQL en producción** (driver puro `pg8000`), **SQLite en local** como fallback.
- **Resend** para emails transaccionales (opcional: sin clave, la reserva funciona igual).
- **Gunicorn** en Render, 1 worker y 4 hilos (el rate limiting es en memoria).
- Panel de administración con **sesiones, CSRF y rate limit** en el login.
- Zona horaria del negocio con `zoneinfo` (`Europe/Madrid` por defecto).

## Puesta en marcha

```bash
py -m venv .venv
.\.venv\Scripts\activate        # Windows
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements-dev.txt
copy .env.example .env           # edita SECRET_KEY y ADMIN_PASSWORD
python run.py
```

- API: `http://127.0.0.1:5000/api`
- Panel: `http://127.0.0.1:5000/admin`
- Health: `http://127.0.0.1:5000/api/health`

Sin `DATABASE_URL` se crea `instance/duky_barber.db` (SQLite). El esquema y los
índices se crean/actualizan solos al arrancar (ver más abajo).

## Variables de entorno

| Variable | Obligatoria | Descripción |
| --- | --- | --- |
| `SECRET_KEY` | Sí en producción | Clave de sesión. Genera una larga y aleatoria. |
| `ADMIN_PASSWORD` | Sí en producción | Sin ella el login del panel siempre falla. |
| `ADMIN_USERNAME` | No (`admin`) | Usuario del panel. |
| `ADMIN_API_TOKEN` | No | Bearer token para llamar a los endpoints de admin desde scripts. |
| `DATABASE_URL` | No | `postgresql://…` (Neon, Supabase, Render…). Vacío → SQLite local. |
| `ALLOWED_ORIGINS` | No | Dominios CORS separados por comas. Vacío → lista por defecto. |
| `ALLOW_VERCEL_PREVIEWS` | No (`true`) | Permite `*.vercel.app` de previews. |
| `BUSINESS_TIMEZONE` | No (`Europe/Madrid`) | Zona para calcular huecos. |
| `MAX_DAYS_AHEAD` | No (`90`) | Antelación máxima de reserva. |
| `BOOKING_LEAD_MINUTES` | No (`0`) | Margen mínimo desde “ahora” para reservar. |
| `RESEND_API_KEY` | No | Si falta, los emails se omiten sin romper la reserva. |
| `MAIL_FROM` | No | Remitente verificado en Resend. |
| `ADMIN_EMAIL` | No | Recibe aviso de cada nueva reserva. |
| `APP_URL` | No | URL pública usada por el QR del panel. |
| `LOG_LEVEL` / `LOG_FORMAT` | No | `INFO` / `json` (o `text` en local). |
| `APP_VERSION` | No | Se devuelve en `/api/health`. |

Genera la clave con:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## API

| Método | Ruta | Auth | Descripción |
| --- | --- | --- | --- |
| `GET` | `/api/health` (y `/health`) | — | Estado del servicio y de la base de datos. También despierta Render. |
| `GET` | `/api/config` | — | Configuración pública (horario, duración base, días). |
| `GET` | `/api/slots?fecha=YYYY-MM-DD&servicio=fade` | — | Huecos libres para ese servicio y día. Devuelve `slots`, `duracion` y `servicio`. |
| `POST` | `/api/reservas` | — | Crea una reserva. Valida campos, honeypot `website`, antelación y solapes. |
| `GET` | `/api/reservas?estado=&limit=` | Sesión o Bearer | Lista reservas (admin). |
| `PATCH` | `/api/reservas/<id>/estado` | Sesión o Bearer | Cambia a `pendiente`, `confirmada` o `cancelada`. |
| `DELETE` | `/api/reservas/<id>` | Sesión o Bearer | Elimina una reserva. |

Ejemplo de reserva:

```bash
curl -X POST http://127.0.0.1:5000/api/reservas \
  -H "Content-Type: application/json" \
  -d '{"nombre":"Ana","email":"ana@example.com","telefono":"600000000","servicio":"fade","fecha_hora":"2026-12-15T10:30","website":""}'
```

Respuestas relevantes:

- `201` con `{ ok: true, reserva: {...} }`.
- `200` si la misma persona (email) repite el mismo slot: devuelve la reserva existente (idempotencia).
- `422` con `{ ok: false, errores: { campo: mensaje } }`.
- `409` con `errores.fecha_hora` si el hueco se acaba de ocupar o no es válido.
- `429` si se supera el rate limit.

## Reglas de agenda

- El catálogo vive en `services/catalogo.py`: **el backend decide duración y precio**.
  El frontend solo envía el `id` (`fade`, `clasico`, `barba`, `completo`).
- Cada reserva ocupa su intervalo real (30, 45 o 60 min), así que un servicio largo
  bloquea los huecos solapados.
- Los huecos se calculan en la zona horaria del negocio, respetan días de trabajo,
  pausa de mediodía y antelación máxima/mínima.
- Un índice único parcial impide dos reservas activas en el mismo `fecha_hora`
  incluso con peticiones simultáneas:
  `uq_reservas_slot_activo ON reservas (fecha_hora) WHERE estado <> 'cancelada'`.

## Base de datos y migraciones

No hay Alembic: al arrancar, `app.py` ejecuta `db.create_all()`, crea índices con
`CREATE INDEX IF NOT EXISTS` y aplica columnas nuevas con `COLUMN_MIGRATIONS`
(`qr_url`, `reservas.duracion`). Es suficiente para este proyecto, pero **si añades
una columna nueva, añádela también a `COLUMN_MIGRATIONS`** para que llegue a bases
ya desplegadas.

Migrar de SQLite a Postgres:

1. Crea la base en Neon/Supabase/Render y copia su cadena.
2. Define `DATABASE_URL=postgresql://usuario:clave@host/db?sslmode=require`.
3. Arranca una vez: el esquema se crea solo. No hay datos que migrar si empiezas de cero.
4. (Opcional) Exporta reservas antiguas desde SQLite e insértalas respetando `fecha_hora`.

## Tests

```bash
.\.venv\Scripts\python.exe -m pytest -q
```

Cubren health, configuración pública, generación de huecos (incluido domingo),
reserva válida y duplicada, solapes por servicio largo, servicio desconocido,
fechas pasadas, validación, endpoints protegidos, CSRF y login.

## Panel de administración

- `/admin/login` → sesión con rate limit (5 intentos / 15 min por IP).
- `/admin/` → dashboard con métricas (total, pendientes, confirmadas, canceladas y próximas),
  filtros por estado, tabla responsive y cancelación con mensaje opcional al cliente.
- `/admin/configuracion` → horario, días, duración base, pausa y datos del negocio.
- `/admin/qr` → QR descargable e imprimible de la página de reservas.

El panel comparte `templates/admin/_base.html` (misma identidad negro/dorado que la web
pública): navegación lateral en escritorio, barra de iconos en móvil, estados con
badges y envío de `noindex`. El generador del QR se sirve desde `static/` sin CDN;
la licencia MIT está en `static/LICENSE-qrcode.txt`.

Todos los formularios llevan token CSRF y las páginas del panel envían `noindex`.
Detrás de Render, `ProxyFix` hace que el rate limit use la IP real del cliente.

## Deploy en Render

El repo incluye `render.yaml` y `Procfile`:

```text
gunicorn --workers 1 --threads 4 --timeout 60 --access-logfile - --error-logfile - run:app
```

1. Crea el Web Service (Python) apuntando a este repo.
2. Build: `pip install -r requirements.txt`.
3. Start: el comando de arriba.
4. Health check: `/api/health`.
5. Rellena los secretos (`SECRET_KEY`, `ADMIN_PASSWORD`, `DATABASE_URL`,
   `RESEND_API_KEY`, `MAIL_FROM`, `ADMIN_EMAIL`…).
6. Añade el dominio del frontend a `ALLOWED_ORIGINS`.

Con el plan gratuito el servicio duerme por inactividad: la web hace un `warmup()`
a `/api/health` y la reserva usa timeout de 45 s con reintento. Para eliminarlo,
sube el servicio a un plan de pago.

## Estructura

```text
backend/
├─ app.py                 # fábrica, CORS, cabeceras, logs, health, migraciones
├─ run.py                 # arranque local
├─ security.py            # rate limit, CSRF, auth admin
├─ models/                # Reserva y Configuracion
├─ routes/
│  ├─ reservas.py         # API pública + admin JSON, slots por intervalo
│  ├─ admin.py            # panel HTML (login, dashboard, config, QR)
│  └─ email_service.py    # Resend con hilos, reintentos y escape de HTML
├─ services/catalogo.py   # catálogo: ids, nombres, duración y precio
├─ templates/admin/       # _base.html + login, panel, configuración y QR
├─ static/                # generador QR local y su licencia MIT
├─ tests/                 # pytest
├─ render.yaml / Procfile
└─ requirements*.txt
```

## Contacto

Desarrollado por [Israel De Oca](https://github.com/Israelapp).
