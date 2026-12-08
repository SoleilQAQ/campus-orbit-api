# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

This is a Python 3.14 asynchronous API service for campus data. It uses FastAPI, SQLAlchemy/SQLModel with PostgreSQL via `asyncpg`, Redis, HTTPX, and Alembic. Dependencies and the locked environment are managed with `uv`.

`app/main.py` is the application entry point. It creates one shared `httpx.AsyncClient` during the FastAPI lifespan, installs request ID/logging/CORS middleware and exception handlers, and mounts the weather, health, academic, geo, and platform routers.

The main request paths are:

- Weather: `app/api/weather.py` constructs `WeatherService`, which checks PostgreSQL-backed cache data, calls OpenWeatherMap, falls back to the backup weather client, and persists snapshots/cache entries. Weather history is read from PostgreSQL.
- Academic: `app/api/academic.py` delegates to `AcademicService`. `AcademicClient` talks to the external academic system and parses its HTML. `RedisAcademicSessionStore` keeps the external session cookies; `AcademicRepo` writes user snapshots, grades, and schedules to PostgreSQL while also caching response payloads in Redis. `refresh` query parameters bypass the Redis cache.
- Platform: `app/platform/routes.py` exposes JWT login, role-protected admin endpoints, student academic queries, weather configuration/switching, and AI configuration/analysis. `AuthService`, `StudentService`, and `WeatherSwitchService` use `PlatformRepo` and the shared async DB session. Student platform login first authenticates against the academic system, then stores the academic session ID in Redis and issues platform JWT/refresh tokens.
- Health and geo: `/api/health/liveness` is process-only, `/api/health/readiness` executes `SELECT 1`, and `/api/geo/reverse` calls Nominatim for reverse geocoding within a coarse China bounding box.

## Local setup and required services

Use a `.env` file or exported environment variables before importing the application. `app/core/config.py` requires:

- `DATABASE_URL`, using an async SQLAlchemy URL such as `postgresql+asyncpg://...`.
- `OPENWEATHER_API_KEY`.

Redis must also be configured before importing `app.core.session_store`: provide `REDIS_URL`, or provide the Redis host/port/database and password fields expected by `app/core/config.py`. Academic sessions and academic/platform caches require a reachable Redis instance. Academic endpoint settings, cache TTLs, and session TTLs are configurable through the corresponding `ACADEMIC_*`, `WEATHER_*`, and Redis environment variables.

Install the locked development environment with:

```bash
uv sync --dev
```

The Docker image uses Python 3.14, `uv sync --frozen --no-dev`, and starts `app.main:app` on port 8000. The local equivalent is:

```bash
uv run uvicorn app.main:app --reload
```

## Tests and checks

Pytest is configured in `pytest.ini` and `pyproject.toml` with automatic asyncio support and `app/tests` as the test path. The `integration` marker identifies tests that need PostgreSQL and applied migrations. The test client in `app/tests/conftest.py` runs the FastAPI lifespan and overrides the DB dependency with a fresh async session per request.

Run the complete suite, or select a subset, with:

```bash
uv run pytest -q
uv run pytest -q -m "not integration"
uv run pytest -q -m integration
uv run pytest -q app/tests/test_health.py
uv run pytest -q app/tests/test_health.py::test_liveness
uv run pytest --collect-only
```

There is no separate lint or formatter configuration in `pyproject.toml`; do not assume a lint command is part of CI. The GitHub Actions workflow runs non-integration tests without a database, and runs integration tests against PostgreSQL 16 after applying migrations.

## Database and migrations

Alembic reads `DATABASE_URL` from the environment in `alembic/env.py`, imports the weather, academic, and platform model modules, and uses `app.db.base.Base.metadata` as migration metadata. With PostgreSQL available:

```bash
uv run alembic upgrade head
uv run alembic current
uv run alembic history
uv run alembic downgrade -1
uv run alembic revision --autogenerate -m "describe schema change"
```

Review generated migrations carefully, especially constraints and PostgreSQL JSONB/index definitions. Keep model imports in `alembic/env.py` current when adding model modules. The integration CI job applies `uv run alembic upgrade head` before running tests.

To bootstrap an admin account after the schema exists, inspect the script options and then run the script through `uv`:

```bash
uv run python scripts/init_admin.py --help
uv run python scripts/init_admin.py
uv run python scripts/init_admin.py --reset
```

`--create-tables` exists for development-only metadata creation; normal environments should use Alembic migrations.

## Implementation notes

- Keep route handlers thin. Put external calls, cache policy, parsing, and persistence in the relevant client/service/repository layer.
- Academic HTML parsing is intentionally isolated in `app/clients/academic_client.py`; use its injectable `httpx.AsyncBaseTransport` for client unit tests instead of making live academic-system requests.
- Academic and platform authentication use different state: academic sessions contain external cookies in Redis, while platform access tokens are JWTs and refresh token records are stored in Redis.
- `AcademicRepo` must ensure an `AcademicUser` exists before inserting dependent grade/schedule/snapshot rows. Preserve its upsert and cache key conventions when extending academic data.
- Weather persistence deliberately uses a short-lived independent `AsyncSession` for snapshot/cache writes to avoid concurrent-operation conflicts with the request session. Preserve that separation when changing weather persistence.
- Services explicitly commit successful academic writes and roll back on write failures. The generic DB dependency also rolls back if a route/service raises.
- The platform routes use `require_role("admin")` or `require_role("student")` for authorization. Preserve these dependencies when adding protected endpoints.
- API response shapes are part of the client contract: weather uses Pydantic response models, while academic/platform endpoints generally return dictionaries or the platform `R`/schema wrappers. Match the existing endpoint family when extending responses.
