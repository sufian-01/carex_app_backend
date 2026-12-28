# Deploying carex-backend

Target: Render (Docker + managed Postgres). Railway/Fly work the same way: they only need `Dockerfile`, a Postgres `DATABASE_URL` and the env vars below.

## 1. Create services
1. Render → New → **Blueprint** → pick this repo (`render.yaml`). It creates the API (Docker) and a Postgres database.
2. Fill the secret env vars (table below).
3. Custom domain: API service → Settings → Custom Domains → `api.carexhelper.com`. Add the CNAME Render shows to GoDaddy DNS (name `api`).
4. Health check is `/healthz`. First boot runs `alembic upgrade head`, seeds services + the South Delhi zone, and creates the admin from `ADMIN_EMAIL`.

Use a paid plan for the API. Free instances sleep, and providers poll for offers every few seconds.

## 2. Environment variables
| Variable | Value | Notes |
|---|---|---|
| `ENV` | `prod` | Turns on startup safety checks, hides `/docs`, enables HSTS |
| `DATABASE_URL` | from Render DB | `postgres://` is accepted and converted automatically |
| `JWT_SECRET` | 40+ random chars | Render can generate it. Changing it logs everyone out |
| `CORS_ORIGINS` | `https://app.carexhelper.com,https://partner.carexhelper.com,https://admin.carexhelper.com` | Exactly the app and admin origins |
| `ADMIN_EMAIL` | your email | Used to sign in to `/console` (code is emailed) |
| `EMAIL_PROVIDER` | `resend` | OTP emails |
| `RESEND_API_KEY` | from resend.com | Verify the domain `carexhelper.com` in Resend (add its DNS records in GoDaddy) |
| `EMAIL_FROM` | `CareX <noreply@carexhelper.com>` | Must be on the verified domain |
| `S3_BUCKET`, `S3_ENDPOINT`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Cloudflare R2 (or S3) | Required in prod: profile photos and KYC documents. Make the bucket PRIVATE |
| `S3_REGION` | `auto` (R2) / `ap-south-1` (S3) | |
| `ONLINE_PAYMENTS` | `false` | Keep false until Razorpay is integrated. Customers can only choose pay-after-service |
| `SMS_PROVIDER` | `console` (default) | Phone sign-in stays hidden until you set `msg91` + `MSG91_AUTHKEY` + `MSG91_TEMPLATE_ID` (needs DLT registration in India) |
| `COMMISSION_BPS` / `PLATFORM_FEE_PAISE` | `2000` / `3000` | 20% commission, ₹30 platform fee |
| `ALLOW_LOCAL_MEDIA` | leave unset | Only if you mount a persistent disk instead of S3 |

Do NOT set `DEV_FIXED_OTP` in prod: the server refuses to start.

## 3. After the first deploy
- Open `https://api.carexhelper.com/healthz` → `{"status":"ok"}` and `/readyz`.
- Sign in to the admin panel (`https://admin.carexhelper.com`) with `ADMIN_EMAIL`. `/console` on the API is a minimal fallback with provider review and SOS only.
- Apps need `VITE_API_URL=https://api.carexhelper.com`.

## Known gaps before real money / scale
- Online payments: no gateway yet (MockGateway is disabled in prod). Cash bookings are tracked in each provider's wallet; collect dues manually.
- Offers reach providers by polling (every 4s) while their app is open. Web Push / WebSocket is the next phase.
- No rate limiting beyond OTP limits; put Cloudflare in front when public.
- Address search uses OpenStreetMap Nominatim from the browser (low volume only).
- Back up Postgres (enable Render backups) and the R2 bucket.
