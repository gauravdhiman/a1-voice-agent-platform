# Backend - Multi-Tenant SaaS Platform

FastAPI backend for the multi-tenant SaaS platform with health endpoints and Docker support.

Billing enforcement is system-priced for call minutes and monthly phone-number
rentals. The backend admits new calls only with one-minute credit headroom,
settles admitted calls fully at teardown, and runs a five-minute notification
outbox/retry loop for low-credit warnings at 20%, 10%, and 5%. See
[`docs/03_implementation/credit_usage_enforcement_and_notifications.md`](../docs/03_implementation/credit_usage_enforcement_and_notifications.md).

The four one-time credit packs are code-owned in `src/billing/credit_catalog.py`.
Stripe setup and the atomic database catalog sync are explicit operator actions;
see the [credit catalog rollout](../docs/05_operations/stripe_management.md#four-pack-catalog-rollout).
Catalog changes preserve purchased credit balances and historical transactions.

OAuth connections refresh through a Postgres lease and credential-generation
fence. Grants become eligible after two thirds of their lifetime or when
the configured expiry window opens, whichever comes first. Failed DNS lookups
retry on the next scheduled pass.
Ambiguous provider outcomes stop automatic reuse and notify organization
admins by email plus configured platform-admin channels. See
[`docs/03_implementation/token_refresh_lock.md`](../docs/03_implementation/token_refresh_lock.md)
for failure classification, alert routing, and recovery steps.

The recovery job requires an atomic transition from an unused reservation to
an active owner. See the [maintenance runbook](../docs/05_operations/deployment/maintenance-service.md#coordination-and-recovery)
for retry boundaries and interrupted-run handling.

The separate `src/maintenance` service runs the notification recovery, OAuth
refresh, free-plan renewal, plan migration, and phone-rental jobs when triggered
by an external scheduler. Production defaults to external maintenance;
development and staging default to in-process loops. Database claims prevent
overlap, and ambiguous failures require reconciliation. Some recovery services
still suppress internal errors, so monitor their backlogs as well as job state.
See the [maintenance service runbook](../docs/05_operations/deployment/maintenance-service.md)
for deployment, authentication, monitoring, and cutover requirements.

## 🚀 Getting Started

### Prerequisites

- Python 3.11+
- pip

### Local Development

```bash
# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies (runtime + development tools)
pip install -r requirements-dev.txt

# From the repository root, create .env.local from .env.local.example.
# Settings default to the root .env.local file. Select staging explicitly with:
# ENV_FILE=.env.staging python backend/main.py

# Run the application
python main.py
```

The API will be available at [http://localhost:8000](http://localhost:8000)

## 🏗️ Architecture

### Tech Stack

- **Framework**: FastAPI 0.115.6
- **Python**: 3.11+
- **Settings**: Pydantic Settings for type-safe configuration
- **ASGI Server**: Uvicorn with auto-reload
- **Code Quality**: Black, isort
- **Testing**: pytest with async support

### Tool Metadata Synchronization

**Feature**: Sync tool authentication metadata from code to database

**Implementation**:

- Backend startup reads tool metadata from code via `tool_registry.sync_with_db()`
- Syncs `required_auth`, `auth_type`, `auth_config` to `platform_tools` table
- Frontend uses this metadata to:
  - Show "Authenticate" button for OAuth tools
  - Configure OAuth provider settings
  - Display connection status correctly

**File**: `shared/voice_agents/tool_service.py`

```python
async def sync_with_db(self) -> None:
    """
    Sync all tool metadata from code to database.
    Creates or updates platform_tools with authentication requirements.
    """
    for tool_name, tool_class in platform_tool_registry._tools.items():
        tool_instance = tool_class()
        metadata = tool_instance.metadata

        # Upsert to database
        await self.supabase.table("platform_tools").upsert({
            "name": metadata.name,
            "description": metadata.description,
            "config_schema": metadata.config_schema,
            "requires_auth": metadata.requires_auth,  # Synced
            "auth_type": metadata.auth_type,           # Synced
            "auth_config": metadata.auth_config          # Synced
        })
```

### Project Structure

```
backend/
├── config/                 # Configuration management
│   ├── __init__.py        # Config exports
│   └── settings.py        # Pydantic settings
├── src/                   # Source code modules
│   ├── auth/              # Authentication (future)
│   └── shared/            # Shared utilities
│       ├── middleware/    # Custom middleware
│       ├── exceptions/    # Exception handlers
│       └── utils/         # Utility functions
├── scripts/               # Development and deployment scripts
├── main.py                # FastAPI application entry point
├── requirements.txt       # Python dependencies
├── ../.env.local         # Canonical local environment file (gitignored)
├── Dockerfile            # Production container
├── Dockerfile.dev        # Development container
└── README.md
```

## 🔗 API Endpoints

### Health Endpoints

| Endpoint        | Method | Description                  |
| --------------- | ------ | ---------------------------- |
| `/`             | GET    | Root API information         |
| `/health`       | GET    | Comprehensive health check   |
| `/health/ready` | GET    | Readiness check (Kubernetes) |
| `/health/live`  | GET    | Liveness check (Kubernetes)  |

### Phone Numbers

| Endpoint                                | Method | Description                     |
| --------------------------------------- | ------ | ------------------------------- |
| `/api/v1/phone-numbers/available`       | GET    | Search available phone numbers  |
| `/api/v1/phone-numbers/purchase`        | POST   | Purchase and configure a number |
| `/api/v1/phone-numbers/import`          | POST   | Connect a customer-owned number |
| `/api/v1/phone-numbers`                 | GET    | List organization phone numbers |
| `/api/v1/phone-numbers/{id}/assign`     | POST   | Assign number to agent          |
| `/api/v1/phone-numbers/{id}/assignment` | DELETE | Clear mapping without release   |
| `/api/v1/phone-numbers/{id}`            | DELETE | Release or disconnect a number  |

For detailed API documentation, see [Phone Numbers PRD](../docs/PRD-phone-numbers.md).

### Public agent pages

The unauthenticated public organization and demo-agent endpoints are described
in [Public Organization and Demo Agent Pages](../docs/02_features/voice_agents/public_agent_pages.md).
The implementation lives in `src/organization/public_routes.py` and
`src/voice_agents/demo_public_routes.py`.

### Website business-context drafts

Organization admins can request an unsaved business-context draft from a
public website with
`POST /api/v1/organizations/{org_id}/business-context-from-website`. The
backend follows same-site sitemap and page links (up to 50 pages), fetches
content through TinyFish Fetch, and drafts factual context with Gemini. The
normal organization update endpoint remains the only persistence path. Set
`TINYFISH_API_KEY` and `GEMINI_API_KEY` in the backend environment to enable
generation; without them the endpoint returns a safe unavailable response.

### Controlled-SaaS entry (gated signup + interest funnel)

While `PUBLIC_SIGNUP_ENABLED=false` (default), new email and OAuth accounts
must use an invitation or the platform-admin allowlist
(`PLATFORM_ADMIN_ALLOWLIST`). Existing Auth accounts can still sign in with
their verified credentials or OAuth provider; only genuinely new accounts are
directed to the interest form. See `src/auth/signup_gate.py`.

For an invite-only hosted project, also disable direct new-user signup in
Supabase Auth (`disable_signup=true`). The backend gate cannot intercept direct
requests to the Supabase Auth API; invited users are provisioned by the
backend's service-role flow.

| Endpoint                     | Method | Description                                                              |
| ---------------------------- | ------ | ------------------------------------------------------------------------ |
| `/api/v1/auth/signup-status` | GET    | Public flag for the signup-page redirect (backend gate is authoritative) |
| `/api/v1/public/leads`       | POST   | Submit visitor interest (fixed ack envelope, 5/min)                      |
| `/api/v1/leads`              | GET    | List interest leads, newest-first (platform admins only)                 |
| `/api/v1/leads/{id}`         | PATCH  | Advance follow-up status (platform admins only)                          |

Implementation lives in `src/leads/` (see its README); storage is the
service-role-only `interest_leads` table
(`docs/DATABASE_SCHEMA.md#interest_leads`).

### Callback escalations (soft escalation owner workflow)

When a caller needs a person, the agent's `request_human_callback` tool
alerts the owner by email and the voice runtime records one
`callback_escalations` row per accepted result (production calls only;
demos are skipped). Owners work the `new → acknowledged → resolved`
queue; org admins may also log callbacks manually.

| Endpoint                                          | Method | Description                              |
| ------------------------------------------------- | ------ | ---------------------------------------- |
| `/api/v1/organizations/{org_id}/escalations`      | GET    | List newest-first (organization members) |
| `/api/v1/organizations/{org_id}/escalations`      | POST   | Manually log one callback (org admins)   |
| `/api/v1/organizations/{org_id}/escalations/{id}` | PATCH  | Advance follow-up status (org admins)    |

Tool implementation lives in
`shared/voice_agents/tools/implementations/callback_request.py`;
persistence lives in `shared/voice_agents/callback_service.py`;
storage is documented under `docs/DATABASE_SCHEMA.md#callback_escalations`.
Deterministic coverage: `evals/callback.py` (`--suite callback`).

### Legal documents (Terms & Conditions / Privacy Policy)

Versioned legal documents with platform-admin draft/publish management and
publish-time user notification emails. See
[Legal Documents](../docs/02_features/legal-documents.md) and
`docs/DATABASE_SCHEMA.md#legal-document-tables` (migration `20261012000001`).

| Endpoint                                    | Method | Description                                                  |
| ------------------------------------------- | ------ | ------------------------------------------------------------ |
| `/api/v1/legal/{terms\|privacy}`            | GET    | Latest published version (public)                            |
| `/api/v1/admin/legal/{key}/versions`        | GET    | Version history (platform admins)                            |
| `/api/v1/admin/legal/versions/{id}`         | GET    | Version detail (platform admins)                             |
| `/api/v1/admin/legal/{key}/draft`           | POST   | Create the next draft, copying the published content (201)   |
| `/api/v1/admin/legal/versions/{id}`         | PUT    | Edit a draft (409 when published)                            |
| `/api/v1/admin/legal/versions/{id}`         | DELETE | Delete a draft (409 when published)                          |
| `/api/v1/admin/legal/versions/{id}/publish` | POST   | Publish a draft; optionally enqueue user notification emails |

Implementation lives in `src/legal/` (models, service, public/admin routes,
`update_outbox.py`). Signups require `terms_accepted` and record acceptance
rows (`legal_document_acceptances`); OAuth signups carry the acknowledgement
through the signed state and reject new users without it. The
`legal_update_notification_outbox` is drained by the notification scheduler
(`src/notifications/retry_scheduler.py`) using the `legal.documents_updated`
event.

### Example Response

```bash
curl http://localhost:8000/health
```

```json
{
  "status": "ready"
}
```

## 🔧 Configuration

### Environment Variables

```bash
# Application Settings
APP_NAME=24x7 AI
APP_VERSION=1.0.0
DEBUG=true
ENVIRONMENT=development

# Server Settings
HOST=0.0.0.0
PORT=8000
RELOAD=true

# CORS Settings
CORS_ORIGINS=["http://localhost:3000", "http://127.0.0.1:3000"]
CORS_CREDENTIALS=true

# Future integrations (commented out in requirements.txt)
# DATABASE_URL=
# SUPABASE_URL=
# SUPABASE_SERVICE_KEY=
# REDIS_URL=
# JWT_SECRET_KEY=
```

### Settings Management

The application uses Pydantic Settings for type-safe configuration:

```python
from config import settings

# Access configuration
print(settings.app_name)
print(settings.debug)
print(settings.cors_origins)
```

## 🐳 Docker

### Development

```bash
# Build development image
docker build -f Dockerfile.dev -t saas-backend-dev .

# Run development container
docker run -p 8000:8000 -v $(pwd):/app saas-backend-dev
```

### Production

```bash
# Build production image
docker build -t saas-backend .

# Run production container
docker run -p 8000:8000 saas-backend
```

### Docker Compose

```bash
# Development with hot reload
docker compose -f docker-compose.dev.yml up --build

# Production deployment
docker compose up --build -d
```

## 🧪 Testing

```bash
# Run tests
pytest

# Run with coverage
pytest --cov=src

# Run specific test file
pytest tests/test_health.py
```

## 🛠️ Development

### Code Quality

```bash
# Format code
black .

# Sort imports
isort .

# Run both
black . && isort .
```

### Adding New Endpoints

1. Create new module in `src/`
2. Define Pydantic models
3. Implement endpoints with proper error handling
4. Add to main application
5. Write tests

### Future Integrations

The backend is prepared for:

- **Supabase**: Database and authentication
- **Redis**: Caching and session storage
- **JWT**: Authentication tokens
- **Middleware**: Tenant context, rate limiting
- **Background Tasks**: Async processing

### Database Migrations

This project uses Alembic for database schema migrations while continuing to use Supabase client for runtime data operations.

### Setup

1. Install development dependencies (includes Alembic and SQLAlchemy):

   ```bash
   pip install -r requirements-dev.txt
   ```

2. Set the DATABASE_URL environment variable with your Supabase connection string:

   ```bash
   export DATABASE_URL="postgresql://postgres:[PASSWORD]@[PROJECT-REF].supabase.co:5432/postgres"
   ```

   You can find this connection string in your Supabase dashboard under Settings → Database → Connection String.

   **To get your database password**:

   1. Go to your Supabase project dashboard
   2. Navigate to "Settings" → "Database"
   3. Under "Connection Info", you'll see your database password (different from your Supabase project password)

### Running Migrations

#### Using Local Environment

```bash
# Apply all pending migrations
alembic upgrade head

# Rollback the last migration
alembic downgrade -1

# Create a new migration
alembic revision -m "Description of the migration"
```

#### Using Docker (Development Environment)

```bash
# Apply all pending migrations
docker compose -f docker-compose.dev.yml run --rm backend-dev alembic upgrade head

# Rollback the last migration
docker compose -f docker-compose.dev.yml run --rm backend-dev alembic downgrade -1

# Create a new migration
docker compose -f docker-compose.dev.yml run --rm backend-dev alembic revision -m "Description of the migration"
```

For more detailed information about using Alembic with this project, see [alembic/README.md](alembic/README.md).

## 📊 Monitoring

### Health Checks

- **Basic health**: `/health` - Dependency-aware readiness for load balancers; returns `503` when Supabase is unavailable.
- **Readiness**: `/health/ready` - The same bounded, cached dependency check used by orchestrators.
- **Liveness**: `/health/live` - Process check that does not call external dependencies.

The readiness response intentionally contains only `{"status":"ready"}` or
`{"status":"unavailable"}`. Dependency details stay in telemetry so health
probes cannot disclose provider configuration.

### Production Considerations

- Health checks included for load balancers
- Non-root user in Docker for security
- Multi-stage Docker builds for optimization
- Structured OpenTelemetry logs, metrics, traces, and correlation IDs are
  enabled through the shared observability configuration.
- Production exports telemetry through the cloud observability profile;
  local isolated worktrees can run the self-hosted collector overlay.

## 🔄 Next Steps

1. **Authentication**: JWT-based auth with Supabase
2. **Database**: Supabase integration with models
3. **Multi-tenancy**: Tenant context middleware
4. **API Endpoints**: CRUD operations for core entities
5. **Testing**: Comprehensive test suite
6. **Monitoring**: OpenTelemetry logging, metrics, traces, dashboards, and
   alerting (see [docs/05_operations/observability.md](../docs/05_operations/observability.md))
7. **Documentation**: OpenAPI schema optimization

## 📝 Skills System

The backend supports a **platform skills fork/refresh model** for managing reusable AI capabilities:

- **Platform Skills** (`platform_skills` table): Immutable templates maintained by platform admins. Seeded on startup from `backend/src/voice_agents/skill_seeds.py`.
- **Organization Skills** (`organization_skills` table): Editable copies forked from platform templates, created from scratch, or imported from GitHub/skills.sh URLs.
- **Agent Assignments** (`agent_skills` table): Junction table linking agents to their org's skills.
- **Update Logs** (`skill_update_logs` table): Audit trail for refresh operations.

### Key API Endpoints

| Endpoint                                                  | Description                                       |
| --------------------------------------------------------- | ------------------------------------------------- |
| `POST /api/v1/organizations/{id}/skills/fork`             | Fork a platform skill into an org library         |
| `POST /api/v1/organizations/{id}/skills/{id}/refresh`     | Refresh forked skill from latest platform version |
| `GET /api/v1/organizations/{id}/skills/{id}/update-check` | Check if a forked skill has updates available     |
| `GET /api/v1/platform/skills`                             | List all platform skills (platform admin)         |
| `POST /api/v1/platform/skills`                            | Create/update a platform skill (platform admin)   |

For the full architecture, see [Platform Skills Fork Model](../docs/03_implementation/platform_skills_fork_model.md).

## 🚨 Development Commands

```bash
# Start local development
source .venv/bin/activate && python main.py

# Check code quality
black --check . && isort --check .

# Run full development stack with Docker
docker compose -f docker-compose.dev.yml up --build

# View logs
docker compose -f docker-compose.dev.yml logs -f backend-dev
```

---

For more information, see the main [project README](../README.md).

## Operational observability

See the [observability operator guide](../docs/05_operations/observability.md) for
local dashboards, call correlation, privacy, alert rules and production rollout.
The isolated worktree launcher provisions the monitoring stack. Backend and voice
SDK exports are bounded and asynchronous; browser API correlation needs no public
collector credentials.

## Role-specific dashboard

See [dashboard behavior and API contracts](../docs/02_features/dashboard.md) for
role scope, live metric definitions, authorization and reporting limits.

## Production security and recovery boundaries

Application tables and RPCs are service-role only; authenticated browsers read
only tenant-scoped agent invalidation IDs. Keep backend tenant authorization on
every API. `verify_data_api_security.py` is a read-only release postcondition.

The notification retry scheduler also runs bounded expired-recording cleanup and
pending voice settlement/crash recovery. Recording expiry denies playback before
object deletion. New terminal voice calls retain a pending billing marker until
ledger linkage succeeds atomically; historical calls are not back-billed.
Admin notification settings expose saved-destination email and Telegram probes.
See the [remediation release guide](../docs/05_operations/production-readiness-remediation-2026-10-19.md).
