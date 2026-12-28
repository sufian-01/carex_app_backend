# carex-backend

Single FastAPI backend for CareX (customer app + provider app + admin). Modular monolith. Master plan: `../carex/docs/PLAN.md`.

## Stack
Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, Pydantic v2, PostgreSQL (SQLite for tests), PyJWT. Docker Compose (api + postgis). Lint: ruff. Tests: pytest + httpx (22 passing).

## Run
- Tests (no Docker needed): `.venv\Scripts\python -m pytest -q`
- Local API on SQLite: `set DATABASE_URL=sqlite+aiosqlite:///./dev.db && alembic upgrade head && python -m app.scripts.seed --demo && uvicorn app.main:app --reload` → http://localhost:8000/docs
- Docker + Postgres: copy `.env.example` to `.env`, `docker compose up --build`, then `docker compose exec api python -m app.scripts.seed --demo`
- Dev login: `DEV_FIXED_OTP=123456` (refused at startup when `ENV=prod`). Admin: email `ADMIN_EMAIL` (created by `seed --demo`), role `admin`.
- Postgres path is written but NOT yet run against a live Postgres (Docker daemon was off). Do that first.

## Layout
`app/core` config, db (UTCDateTime), security (JWT, OTP hash), deps (auth/role), errors, storage (magic-byte sniffing), geo.
`app/models.py` all tables. `app/modules/<x>/router.py` (+ service/schemas): auth, users (me, contact linking, photo, addresses, media), catalog (services+zones), providers (profile, services, docs, submit, online), admin (review queue, audit), bookings (customer+provider routers, service, gateway), notifications.
API prefix `/v1`. Errors always `{"error":{"code","message"}}`.

## Rules (keep)
- Money = integer paise. Provider wallet is append-only (`wallet_entries`, UNIQUE(booking_id, kind) = idempotent settlement).
- Booking status changes only via `bookings.service.transition()`. First provider accept wins via conditional UPDATE (`accept_offer`). Offers expire lazily (`sweep`); move to a worker when load needs it.
- Roles are separate accounts (unique per role+phone / role+email). Login by phone OR email OTP; contacts can be linked later (`/me/contact/*`).
- KYC docs are private: only owner and admin can fetch; admin views are audit-logged. Public `/media/photos/*` serves profile photos only.
- Never trust client for price/commission; computed server-side. Customer start-code is shown only to customer; provider must enter it (5 tries).
- Payments go through `bookings/gateway.py`. MockGateway captures instantly; real Razorpay must confirm via signed webhook, never client callback.
- Never log OTPs or PII in prod. New endpoint = schema + permission test + happy path test.

## Urban Company–style design notes (research: UC engineering blog)
UC pre-computes provider capacity per slot and reserves it in real time ("capacity engine"), batches requests over a short window and matches them jointly instead of first-come ("batching & matching"), and throttles demand with circuit breakers when capacity is low. Our phases:
- P1 (done): instant dispatch, fan-out to nearest N, first-accept-wins, scheduled bookings, serviceability zones, wallet ledger, cash-lock.
- P2: provider availability slots + capacity reservation for scheduled bookings; Redis + WebSocket push; arq worker for sweep/payout.
- P3: batched matching (e.g. 5–10s window, score = distance, rating, acceptance rate, fairness) and demand throttling per zone.
- P4: Razorpay + webhooks + weekly payouts, PostGIS, S3, FCM/Web Push, SMS/email providers, support tickets/SOS ops, surge/pricing rules.

## Admin API (used by `carex-admin`)
`/v1/admin/*`: `me`, `stats`, `users` (+detail, suspend/unsuspend), `providers/{id}/approve|reject|request-info|wallet`, `documents/{id}/file`, `bookings` (+detail, cancel), `issues` (+patch), `sos`, `audit`, `security-events`, `admins`, `services`, `zones`, `wallet/dues`. Users file reports at `POST /v1/support/issues`. Every admin action writes `audit_logs`; sign-ins write `auth_events` (masked identifier + IP). Suspended users (`is_active=false`) cannot authenticate, their refresh tokens are revoked, and they are skipped in dispatch.

## Status
Phase 1 complete: 35 tests pass on SQLite and on real PostgreSQL (migration included). Production extras: Resend email OTP, MSG91 SMS hook, S3/R2 storage, `/console` admin page for provider review, payments off in prod until Razorpay (`ONLINE_PAYMENTS=false`), render.yaml + Dockerfile, DEPLOY.md lists every env var.
Next (phase 2): Razorpay + webhooks, Web Push/WebSocket for offers, provider availability slots, payouts, support/SOS ops, rate limiting, PostGIS.

## Staff roles (phase 1b)
`perms.py` defines roles (owner, manager, verifier, support, finance) and permissions (`providers.review`, `people.suspend`, `bookings.cancel`, `issues.handle`, `sos.handle`, `wallet.adjust`, `catalog.edit`, `logs.read`, `team.manage`). `users.staff_role`, `password_hash` (scrypt), `failed_logins`, `locked_until` (migration 0003). Password sign-in: `POST /v1/auth/admin/login`. Team: `GET/POST /admin/admins`, `PATCH /admin/admins/{id}` (role), `POST .../remove`, `.../reset-password`, `GET .../activity`, `POST /admin/me/password`. KYC file availability is reported as `file_ok` in `/admin/users/{id}`; a missing file returns 404 `file_missing` (happens when local-disk media was wiped by a redeploy: use S3/R2).
