# Secret Santa, Sorted 🎁

A **multi-city, zero-leak Secret Santa platform** built for **WeMakeDevs × AWS WinterHacks 2026**.

It directly solves the hard systems and graph-theory problems of a real gift exchange:
1. **Valid draw under off-limits rules** (couples, roommates, departments, and optional *no mutual 2-person swaps*) with **live feasibility diagnostics & single-rule relaxation hints**.
2. **Zero-leak late dropout repair & late-joiner splicing** — when someone drops out after the draw (`A → B → C`), it atomically splices `A → C` so **only 1 giver changes** (with minimal-disruption fallback if rules block direct splice) and **never reveals pairings** to anyone, not even the organiser.
3. **Tamper-evident SHA-256 draw commitments** — every participant can verify their own assignment hash right in the browser using WebCrypto (`crypto.subtle.digest`).

---

## Architecture

```mermaid
flowchart LR
    Browser["Browser (Mobile & Desktop)\nUnwrap · Elf Q&A · WebCrypto Proof"] -->|HTTPS| APIGW["API Gateway HTTP API\n(or EC2 / App Runner)"]
    APIGW --> Lambda["AWS Lambda / Flask WSGI\n(lambda_handler.py / app.py)"]
    Lambda --> Solver["Constraint Solver\n(matching.py)\nMRV + Cycle Splice"]
    Lambda --> Store["Storage Layer (storage.py)"]
    Store -->|STORAGE_BACKEND=dynamodb| DDB[("Amazon DynamoDB\nSingle-Table · TransactWriteItems")]
    Store -->|STORAGE_BACKEND=sqlite| SQLite[("SQLite WAL\nLocal / Dev / Tests")]
    Lambda -.->|Optional| SES["Amazon SES\n(Draw & Quiet Update Alerts)"]
    Lambda -.->|Optional| Bedrock["Amazon Bedrock\n(Gift Idea Concierge)"]
```

See [docs/architecture.md](docs/architecture.md) for the single-table DynamoDB key layout, security model, and ready-to-record **2:45 WinterHacks Demo Script**.

---

## Key Features

### The Hard Part (Matching & Zero-Leak Repair)
- **MRV Backtracking + Forward Checking (`matching.py`):** Guaranteed to find a valid assignment whenever one exists (no flaky random-retry loops).
- **Off-Limits Pairing Rules:** Bidirectional (`A ↔ B`) or one-way (`A → B`) rules with optional reasons (*"Roommates"*, *"Couples"*).
- **No Mutual 2-Person Swaps:** Toggleable constraint ensuring every cycle has length ≥ 3.
- **Pre-Draw Feasibility Diagnostics:** Live status meter (`Healthy / Balanced / Tight / Impossible`), bottleneck degrees, and **minimal single-rule relaxation hints** when rules conflict.
- **Zero-Leak Post-Draw Dropout Repair:** Atomic `O(1)` cycle splice (`A → B → C` becomes `A → C`) with minimal-disruption solver fallback. Notifies **only** affected giver(s) with a quiet update banner.
- **Zero-Leak Late Joiner Splice:** Insert a late friend into an active draw (`A → C` becomes `A → D → C`) updating only 1 existing giver whenever rules permit.
- **SHA-256 Edge & Draw Commitments:** Salted per-edge commitment preserved for untouched pairs during repairs; verifiable client-side in the browser.

### Festive Multi-City Experience
- **Zero-Leak Private QR Invite (`qr_svg.py`):** Pure-Python ISO/IEC 18004 SVG QR code generated on the server — invite URLs never leave to third-party QR APIs.
- **Structured Wishlists & Multi-City Shipping:** Interest tags, allergies/avoid alerts, optional gift link, city, shipping/hostel note, and ship-by countdown.
- **Anonymous Two-Way Elf Q&A:** Separate masked threads (*Ask my Recipient* / *From my Santa*) strictly isolated per assignment edge on the server.
- **Budget-Aware Gift Concierge (`concierge.py`):** Suggests 5 tailored gifts honoring tags, budget, cross-city shipping, and allergies/avoid terms. Supports **Amazon Bedrock** (`AWS_BEDROCK_MODEL_ID`) with a smart deterministic local fallback.
- **Interactive Gift-Unwrap Reveal + Confetti** & **Gift Progress Tracker** (`Not started → Bought → Shipped → Delivered`) with anonymous recipient notification and host aggregate progress bar.
- **Guess Your Santa & Grand Reveal Party:** Participants lock guesses; once the organiser unlocks Reveal Party, guesses are scored and the full chain appears.
- **Spoiler-Free CSV Export & Audit Timeline:** Organiser can download readiness/status summaries without ever seeing pairings.

---

## Run Locally (Zero Config)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://localhost:5000`. Uses SQLite automatically in local mode.

Run tests:
```bash
pytest -v
```

---

## Run with LocalStack (DynamoDB Locally — No AWS Account Needed)

```bash
docker compose --profile aws-local up --build
```

Create the single-table DynamoDB table against LocalStack:
```bash
aws --endpoint-url=http://localhost:4566 dynamodb create-table \
  --table-name secretsanta-local \
  --attribute-definitions AttributeName=PK,AttributeType=S AttributeName=SK,AttributeType=S \
  --key-schema AttributeName=PK,KeyType=HASH AttributeName=SK,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST \
  --region ap-south-1
```

Then start the app with `STORAGE_BACKEND=dynamodb`, `AWS_DDB_TABLE=secretsanta-local`, and `AWS_ENDPOINT_URL=http://localhost:4566`.

---

## Deploy on AWS (Serverless via AWS SAM)

`infra/template.yaml` provisions a production **API Gateway HTTP API + AWS Lambda (Python 3.12, arm64) + single-table Amazon DynamoDB** (with PITR backups & encryption):

```bash
sam build -t infra/template.yaml
sam deploy --guided --template-file .aws-sam/build/template.yaml
```

Optional environment parameters:
- `SesFromEmail` — enable live **Amazon SES** emails for draw ready, quiet reassignment, and gift shipped alerts.
- `BedrockModelId` — e.g. `amazon.nova-micro-v1:0` to power the gift concierge via **Amazon Bedrock**.

### Or Deploy as a Container (EC2 / App Runner / ECS)
```bash
docker build -t secretsanta .
docker run -p 8080:8080 \
  -e APP_ENV=production \
  -e COOKIE_SECURE=1 \
  -e FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  -e STORAGE_BACKEND=dynamodb \
  -e AWS_DDB_TABLE=secretsanta-data \
  -e AWS_REGION=ap-south-1 \
  secretsanta
```

---

## Security Highlights
- Passphrases & organiser access keys hashed with `scrypt` (automatic `pbkdf2:sha256:600000` fallback on LibreSSL Python builds).
- Raw hashes are **never** placed in session cookies — only HMAC-derived session markers.
- `HttpOnly`, `SameSite=Lax`, optional `Secure` cookies + `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`.
- Sliding-window rate limiting on auth/create/join endpoints.
- Case-insensitive unique active participant names (with clean rejoin after removal).
- Non-root container user + `HEALTHCHECK`.

---

## Project Structure

```text
app.py                # Flask 3 routes, auth, security headers, API endpoints
matching.py           # MRV solver, diagnostics, dropout splice, late-join insert, SHA-256 proofs
storage.py            # Dual backend: SQLite (BEGIN IMMEDIATE) & DynamoDB (TransactWriteItems)
concierge.py          # Allergy-safe gift concierge (Amazon Bedrock optional + local engine)
aws_services.py       # AWS status, DynamoDB audit hook, Amazon SES email helper
qr_svg.py             # Pure-Python ISO/IEC 18004 SVG QR code generator
lambda_handler.py     # Zero-dependency API Gateway HTTP API v2 WSGI adapter
infra/template.yaml   # AWS SAM serverless stack
docker-compose.yml    # Local app + optional LocalStack DynamoDB profile
tests/                # Matching solver, API privacy/repair, QR vector & Lambda tests
docs/architecture.md  # DynamoDB schema, security notes & 2:45 demo script
```
