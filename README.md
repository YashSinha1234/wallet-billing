# Wallet-based per-minute session billing

A small Django + DRF backend for paid 1:1 consultations. Users keep a prepaid wallet, book a session with a provider, and get charged per minute while the session runs. If the wallet can't cover the next minute, the system ends the session.

This is my submission for the AstroKarma Django backend assignment.

Things I paid the most attention to: the session state machine, never letting the wallet go negative, charging each minute exactly once, and making the recharge callback safe to repeat.

## Running it

You need Python 3.11+.

```bash
git clone <this repo>
cd wallet-billing

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python manage.py migrate
python manage.py runserver
```

It uses SQLite out of the box. To run on PostgreSQL instead:

```bash
docker compose up -d db
export POSTGRES_DB=billing POSTGRES_USER=billing POSTGRES_PASSWORD=billing POSTGRES_HOST=localhost
python manage.py migrate
```

(`.env.example` lists every variable. The code only reads real environment variables, it does not load the file for you.)

### Tests

```bash
python manage.py test
```

44 tests, they run in about a second on SQLite. The six scenarios from the brief are in `consultations/tests/test_required_scenarios.py`, one test method each and numbered `test_1_...` to `test_6_...`. Tests don't sleep: the billing code asks `consultations/clock.py` for the time, and the tests move that clock forward.

### Periodic billing

Billing is a plain function, so it can be triggered three ways:

- `POST /api/sessions/<id>/bill/` (what the tests mostly use)
- `python manage.py bill_active_sessions` (one pass over every in-progress session)
- `python manage.py bill_active_sessions --loop 15` (same thing, every 15 seconds, good enough for a demo)

Running any of them twice for the same minute does nothing the second time.

## How billing works

- Provider rate is ₹/minute. Minimum balance to start is **5 × rate**.
- A minute is paid when it **begins**. Minute 1 is charged at start, minute 2 as soon as the call passes 60 seconds, and so on. A call of exactly 2:00 costs 2 minutes, 2:01 costs 3. (I chose this because it matches "can the wallet pay for the *next* minute?" in the brief, and it means a 5-second call isn't free.)
- The rate is copied onto the session at start and never read from the provider again.
- If minute N can't be paid, the session is completed with `ended_by = system`, `end_reason = insufficient_balance`. Its `ended_at` is set to the moment the paid-for time ran out, not to whenever the billing job noticed. `talk_seconds` and `billed_minutes` are saved.
- If billing runs late (say nobody called it for 4 minutes) it catches up, charging each missed minute, and stops at the first one the wallet can't cover.

Example from the brief: wallet ₹40, rate ₹50, next minute due → session ends, wallet stays ₹40, `ended_summary` is `system : Insufficient Balance`.

## State machine

![state diagram](docs/state-diagram.png)

| Action | Who | From | To |
|---|---|---|---|
| assign | user | unassigned | assigned |
| accept | assigned provider | assigned | accepted_by_provider |
| reject | assigned provider | assigned | unassigned |
| start | user | accepted_by_provider | in_progress |
| end | user or provider | in_progress | completed |
| (system end) | billing | in_progress | completed |
| cancel | user | unassigned / assigned / accepted_by_provider | cancelled |

Anything else is a `400` like:

```json
{"detail": "Cannot end a session that is 'accepted_by_provider'. A session must be 'in_progress' to end.", "code": "invalid_transition"}
```

Wrong person for the action (e.g. a provider trying to start) is `403`. A session you're not part of is `404`.

## Data model

![ER diagram](docs/er-diagram.png)

## API

All endpoints are under `/api/` and need `Authorization: Token <key>` except register, token and the webhook.

| Method | Path | Notes |
|---|---|---|
| POST | `auth/register/` | `{username, password, role, rate_per_minute?}`; providers must send a rate. Returns a token. |
| POST | `auth/token/` | username + password → token |
| GET | `providers/` | who you can book and their rate |
| GET | `wallet/` | current balance |
| GET | `wallet/ledger/` | every credit and debit |
| POST | `wallet/recharges/` | `{amount}` → creates a **pending** recharge with a reference |
| GET | `wallet/recharges/` | your recharges |
| POST | `webhooks/recharge/` | mock gateway callback, `{reference, status: success\|failed}`, needs `X-Webhook-Secret` header |
| POST/GET | `sessions/` | book (optionally with `provider_id`) / list yours |
| GET | `sessions/<id>/` | one session |
| POST | `sessions/<id>/{assign,accept,reject,start,end,cancel,bill}/` | the transitions above (`assign` takes `{provider_id}`) |

### Try it with curl

```bash
B=http://127.0.0.1:8000/api

# one user, one provider (₹50/min)
curl -s -X POST $B/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"asha","password":"pass1234","role":"USER"}'
curl -s -X POST $B/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"dr_rao","password":"pass1234","role":"PROVIDER","rate_per_minute":"50"}'
# keep the two tokens and the provider id from the responses
U=<user token>;  P=<provider token>;  PID=<provider id>

# recharge: initiate, then play the gateway and call the webhook (twice on purpose)
curl -s -X POST $B/wallet/recharges/ -H "Authorization: Token $U" \
  -H 'Content-Type: application/json' -d '{"amount":"300"}'
REF=<reference from above>
for i in 1 2; do
  curl -s -X POST $B/webhooks/recharge/ -H 'X-Webhook-Secret: dev-webhook-secret' \
    -H 'Content-Type: application/json' -d "{\"reference\":\"$REF\",\"status\":\"success\"}"; echo
done
curl -s $B/wallet/ -H "Authorization: Token $U"      # 300.00, not 600.00

# session
curl -s -X POST $B/sessions/ -H "Authorization: Token $U" \
  -H 'Content-Type: application/json' -d "{\"provider_id\":$PID}"      # note the id
SID=<session id>
curl -s -X POST $B/sessions/$SID/accept/ -H "Authorization: Token $P"
curl -s -X POST $B/sessions/$SID/start/  -H "Authorization: Token $U"   # charges minute 1
curl -s -X POST $B/sessions/$SID/bill/   -H "Authorization: Token $U"   # safe to repeat
curl -s -X POST $B/sessions/$SID/end/    -H "Authorization: Token $U"
```

## Decisions worth knowing about

**A ledger under the wallet.** Every balance change writes a `LedgerEntry` with a unique `idempotency_key`. Recharges use `recharge:<reference>`, billing uses `session:<id>:minute:<n>`. That one mechanism is what makes both the duplicate-callback and the duplicate-billing requirements hold, and it gives a full audit trail as a side effect.

**Locking, in a fixed order.** Each operation locks the session row, then the wallet row (`select_for_update`). The credit/debit helpers check the key and the balance while holding the wallet lock, so two concurrent requests can't both pass the check. The unique key and a `CHECK (balance >= 0)` constraint sit underneath as backstops. SQLite ignores row locks, so the concurrency guarantee is really about PostgreSQL; my tests cover the logic sequentially rather than with real parallel requests.

**The one-active-session rule lives in the database too.** There's a partial unique constraint on `Session(user)` where `status = 'in_progress'`, in addition to the friendly check in `start`. If two start requests race, one gets an `IntegrityError` which I turn into the same 400.

**Business rules are in `services.py`, not in views.** Views only translate HTTP. That's why the management command and the API share exactly the same billing code.

**Duplicate recharge callbacks return 200.** A gateway that retries should get a success response, not an error. The response includes `credited: false` so it's visible nothing happened. The exception: telling us the *opposite* result for a finished transaction (success after failed, or the reverse) is a 409, since that's something a person should look at.

**Webhook secret.** The gateway has no user token, so the webhook checks a shared secret header instead of being open.

**Money is `Decimal`, never float.**

**Extra states I added:** `cancelled`, and a provider `reject` that puts the session back to `unassigned`. The brief said cancellation paths were optional; these seemed the minimum for the flow to make sense.

### Not done / known limits

- Billing is only as frequent as whatever calls it. If nothing triggers it, an unpaid minute isn't noticed until the next call (the catch-up logic then settles it, and `ended_at` is still back-dated to when the money ran out).
- A provider can be in several sessions at once; the brief only restricts users.
- No admin, no frontend, no real gateway, single currency, per the brief.
- Token auth only, no expiry or refresh.

## AI usage disclosure

I used an AI assistant (Claude) while working on this: for scaffolding, for drafting parts of the code and tests, and for reviewing my design. I've read through the code and run the test suite and the curl walkthrough above myself, and I'm happy to explain any part of it.

## Layout

```
config/          settings, urls
common/          shared API exceptions + error format
accounts/        User (USER / PROVIDER roles), register, provider list
wallets/         Wallet, LedgerEntry, RechargeTransaction, credit/debit services, webhook
consultations/   Session model, state machine + billing (services.py), API, bill_active_sessions command
docs/            state and ER diagrams
```
