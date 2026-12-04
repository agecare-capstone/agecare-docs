# AgeCare Core API

Backend de AgeCare. Implementa la **Especificación de Endpoints Backend v1** de Alloxentric
(82 endpoints REST + WebSocket del chat) sobre el stack que pide esa especificación:

- FastAPI (Python 3.12) + Pydantic v2
- Azure Database for PostgreSQL (Flexible Server), SQLAlchemy 2 async + asyncpg, migraciones con Alembic
- Azure Blob Storage con URLs firmadas (SAS)
- Push por FCM; asistente IA y lectura de recetas con Claude; voz con Azure AI Speech

Cualquier app que respete el contrato puede conectarse a este backend, y la app AgeCare puede
conectarse a cualquier backend que lo respete: solo cambia `API_BASE_URL`.

## Requisitos

- Python 3.12
- PostgreSQL 16 (local, Docker o Azure)

## Puesta en marcha local

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt      # en Linux/macOS: .venv/bin/pip
cp .env.example .env
alembic upgrade head
python scripts/seed_demo.py
uvicorn app.main:app --reload
```

Documentación interactiva: http://localhost:8000/docs

Con Docker: `docker compose up --build` y luego `docker compose exec api python scripts/seed_demo.py`.

### Usuarios de demo

Contraseña de todos: `agecare123`.

| Correo | Rol |
|---|---|
| demo@agecare.app | Familiar (dueña de los pacientes Elena y José) |
| cuidadora@agecare.app | Cuidadora de Elena (plan premium) |
| medico@agecare.app | Médico de Elena |
| elena@agecare.app | Adulto mayor |

## Tests

Requieren una base `agecare_test` migrada:

```bash
DATABASE_URL=postgresql+asyncpg://agecare:agecare@localhost:5432/agecare_test alembic upgrade head
pytest
```

`tests/test_contract.py` verifica que existan los 82 endpoints de `contract/endpoints_v1.txt`.
Si alguien renombra una ruta, el test falla.

## Estructura

```
app/
  api/routes/   un módulo por sección de la especificación (auth, patients, vitals, ...)
  models/       modelo de datos normalizado (47 tablas, 3FN)
  services/     alertas, dosis, semáforo, archivos, push, IA
  jobs.py       procesos en segundo plano (dosis vencidas, wearable sin datos)
alembic/        migraciones (vital_readings particionada por mes)
contract/       lista de endpoints del contrato
scripts/        seed_demo.py, export_model.py
docs/           modelo de datos (DDL y diagramas)
infra/          despliegue en Azure (deploy.ps1, make_zip.py)
.github/        CI: migraciones + tests + contrato en cada push y PR
```

## Conectar la app Flutter

La app no necesita cambios de código; la URL del backend se pasa al compilar:

```bash
flutter run --dart-define=USE_MOCKS=false --dart-define=API_BASE_URL=https://agecare-api-xnjbc.azurewebsites.net
```

Para un backend local en el emulador de Android usa `http://10.0.2.2:8000`.

## Despliegue en Azure

Recursos (grupo `agecare-rg`, región `brazilsouth`): App Service Linux B1 (`agecare-api-xnjbc`),
PostgreSQL Flexible Server B1ms y una cuenta de Blob Storage.

1. Pide al equipo el archivo `.env.azure`. Contiene contraseñas, así que **nunca se sube a GitHub**:
   se comparte por un canal privado. Déjalo en la raíz del repo.
2. `az login`
3. `./infra/deploy.ps1 app` empaqueta el código y lo publica. Al arrancar, `startup.sh`
   aplica las migraciones (`alembic upgrade head`) y levanta uvicorn.

Los pasos `db`, `storage` y `webapp` del mismo script crean la infraestructura desde cero.

## Compatibilidad con la app actual

La app Flutter tiene algunas diferencias con el contrato. Para no romper ni la app ni el contrato,
las respuestas incluyen los campos del contrato **y además** los que lee la app, y las entradas
aceptan ambas formas. Ejemplos:

| Recurso | Contrato | La app usa |
|---|---|---|
| Medicamentos | `times`, `dose` | `schedule`, `unit`, `form` |
| Alertas | `alert_id`, `detail`, `payload` | `id`, `message`, `meta` |
| Invitaciones | `token` | código de 6 dígitos (`code`) |
| Registro de dosis | `taken` / `postponed` / `missed` + `reason` | `skipped` + `note` |
| Adherencia | `date_from` / `date_to`, `daily` | `from` / `to`, `by_day` |
| Dispositivos push | `push_token` | `token` |

Cuando la app se alinee con el contrato, estos campos extra se pueden retirar.

## Permisos

La autorización sigue la matriz de la sección 2.7: por ejemplo, solo la cuidadora y el médico
crean medicamentos y solo la cuidadora y el adulto mayor activan el SOS. Para una demo con la
app actual, que muestra esas acciones al familiar, existe `DEMO_PERMISSIVE_ROLES=true`.
