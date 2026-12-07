# Notification Service

A FastAPI service that sits between clients and an external notification provider. It accepts
requests instantly, delivers them in the background under the provider's rate limit, retries
transient failures and exposes the state of every notification.

The problem statement is in [`docs/ENUNCIADO.md`](docs/ENUNCIADO.md) (Spanish).

## Overview

- `POST /v1/requests` registers a notification and returns `201 {"id": ...}`. No I/O beyond memory.
- `POST /v1/requests/{id}/process` enqueues it and returns `202` (or `200` with the final status
  if it already finished). It never waits for the provider.
- `GET /v1/requests/{id}` returns `{"id", "status"}` with `queued | processing | sent | failed`.
- A pool of async workers drains the queue, throttled by a client-side sliding-window limiter
  set below the provider's quota, with retries and exponential backoff for transient errors.

Under the k6 load (about 2,700 notifications created in under a minute, roughly 55-65/s on
average and more at the 200-VU peak, against a provider that accepts about 5/s), the API answers
in about 1 ms and every check passes. A backlog builds up and drains afterwards with
nothing lost (see [Results](#results)).

## Running it

Same sequence as the problem statement (`docker compose` and `docker-compose` both work):

```bash
docker compose up -d provider influxdb grafana
docker compose up -d --build app
docker compose run --rm load-test
```

Scorecard: <http://localhost:3000/d/backend-performance-scorecard/>. The API listens on
`localhost:5000` (it shares the provider's network namespace), and Swagger is at
`http://localhost:5000/docs`.

Everything is configurable with `NOTIF_*` environment variables (`app/notifications/config.py`):
`NOTIF_WORKERS` (4), `NOTIF_RATE_LIMIT_MAX` (45), `NOTIF_RATE_LIMIT_WINDOW` (10 s),
`NOTIF_MAX_ATTEMPTS` (5), `NOTIF_BACKOFF_BASE` (0.5 s), `NOTIF_BACKOFF_CAP` (30 s),
`NOTIF_CONNECT_TIMEOUT` (2 s), `NOTIF_READ_TIMEOUT` (5 s), `NOTIF_PROVIDER_URL`, `NOTIF_API_KEY`.
Unparseable values, and out-of-range worker/limiter values, fail at startup.

## Testing

```bash
python -m venv .venv          # Python 3.12+
.venv/Scripts/activate        # Windows; on Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest                        # 78 tests, < 1 s, no network: the provider is stubbed with httpx.MockTransport
ruff check .
mypy --strict app
```

The tests cover the settings, the state machine, the repository, the response classification, the limiter
(with an injected clock), the backoff, the dispatcher (retries, 429s, give-up, dedupe, recovery
from unexpected errors) and the API through the real app factory.

## Architecture

```mermaid
flowchart LR
    C[Client] -->|HTTP| API[FastAPI API]
    API -->|create / read| R[(In-memory repository)]
    API -->|enqueue id| Q[[asyncio.Queue]]
    Q --> W[Workers x N]
    W -->|read / update status| R
    W --> L{{Sliding-window limiter<br/>45 req / 10 s}}
    L --> P[External provider<br/>POST /v1/notify]
    W -. retry timer<br/>loop.call_later .-> Q
```

```
app/
  main.py                      app factory, lifespan (starts/stops the dispatcher), global 500 handler
  notifications/
    api.py                     the three endpoints
    models.py                  Notification, Status, request/response schemas
    state.py                   allowed transitions
    repository.py              repository protocol + in-memory implementation
    provider_client.py         HTTP call and response classification
    rate_limiter.py            sliding-window limiter
    retry.py                   backoff with full jitter, 429 delay
    dispatcher.py              queue, workers, retries
    config.py                  NOTIF_* settings
```

Request flow:

1. `POST /v1/requests` validates the body (422 on bad input), stores the notification as `queued`
   and returns its id.
2. `POST /process` sets an internal `enqueued` flag (the status stays `queued`) and puts the id on the queue. Calling it again while it is
   pending does not enqueue it twice. If it has already finished, the call returns `200` with the
   final status.
3. A worker takes the id, waits for a limiter slot, moves it to `processing` and calls the provider
   with a 2 s connect / 5 s read timeout, sending our id as `trace_id`.
4. Depending on the outcome, the notification ends as `sent` or `failed`, or goes back to `queued`
   with a timer that re-enqueues it later. Workers never sleep on a retry, so a slow retry
   never holds a worker.

The dispatcher keeps one invariant: an `enqueued` notification is in exactly one place, which is
the queue, a worker or a retry timer. If a worker hits an unexpected exception, it logs it and puts
the notification back on the retry path rather than leaving it stuck.

## State machine

```mermaid
stateDiagram-v2
    [*] --> queued: POST /v1/requests
    queued --> processing: worker takes it (limiter slot acquired)
    processing --> sent: provider 2xx
    processing --> queued: 429, or retryable error with attempts left
    processing --> failed: permanent error, or retries exhausted
    sent --> [*]
    failed --> [*]
```

Every transition goes through `state.transition()`, which rejects anything not in the table.
`sent` and `failed` are terminal.

## Error-handling policy

| Provider outcome | Classification | Action |
|---|---|---|
| Any `2xx` | Delivered | `sent`, store `provider_id`. A malformed body still counts as delivered, because resending would duplicate. |
| `429` | Rate limited | Back to `queued`, re-enqueued after a uniformly random delay in [1, 2) s. **Does not consume an attempt.** |
| `500`+, `408` | Retryable | Attempt +1. Backoff with full jitter: a uniformly random delay in `[0, min(30, 0.5 * 2^(n-1)))` s. After 5 attempts: `failed`. |
| Timeout, connection/network error | Retryable | Same as above. |
| Anything else (other `4xx` such as 401, 403, 422; `3xx`) | Permanent | `failed` immediately. Retrying cannot fix a bad key or a bad payload. |
| Unexpected exception in the worker | Retryable (`internal error`) | Logged with traceback, same retry path. |

On the API side, unknown ids return `404`, invalid bodies return `422`, and any unhandled
exception becomes a JSON `500` through a global handler. Stack traces are never leaked.

## Design decisions and trade-offs

- **In memory, single process.** The problem statement asks for no persistence, and the provided
  Dockerfile runs a single uvicorn process. A dict and an `asyncio.Queue` keep the pipeline
  simple and fast, and all state lives on one event loop, so no locks are needed (dedupe relies
  on there being no `await` between the check and setting the flag). Storage sits behind a
  `NotificationRepository` protocol, so it can be swapped later.
- **Workers in the FastAPI lifespan, not `BackgroundTasks`.** A fixed pool bounds the concurrency
  towards the provider and keeps a backlog in one visible place. `BackgroundTasks` would start
  one uncontrolled task per request.
- **Retries are rescheduled on the queue instead of using `tenacity`.** A `@retry` decorator
  sleeps inside the call, which would pin a worker for up to 30 s per retry and starve the rest
  of the queue. Retries go through `loop.call_later` instead, which puts the id back on the queue
  when the delay expires. It also keeps 429s (which don't count as attempts) separate from real
  failures. Since nothing used `tenacity`, it was removed from `app/requirements.txt`.
- **Own limiter at 45 requests / 10 s.** The provider allows 50 per sliding 10 s window, counts
  requests that later return 500, and rejects instantly without `Retry-After`. Throttling on our
  side at 90% of the quota leaves room for clock skew and network jitter between our timestamps
  and theirs, so 429s become the exception and don't burn round trips. 429s are still handled in
  case the quota is shared or changes.
- **At-least-once delivery.** If the provider delivers a message but the response is lost (for
  example a timeout after it processed the request), we retry and the message may go out twice.
  The alternative, at-most-once, would silently lose notifications. The provider has no
  idempotency key, so our id is sent as `trace_id` to allow deduplication or tracing downstream.
- **A backlog under load is expected.** The k6 run creates about 2,700 notifications in under a
  minute (roughly 55-65/s on average, more at the 200-VU peak), and the provider accepts about
  5/s, so no design can deliver them in real time. The goal is to accept
  everything fast, never drop anything, and drain at the maximum sustainable rate. `queued` is a
  valid answer during the test, and k6 checks it as such.
- **Idempotent `/process`.** Repeating the call is safe: it never enqueues twice, and the status
  code says whether work is still pending (`202`) or done (`200`).

## Known limitations

- State lives in memory: a restart loses every notification, including pending ones.
- Memory grows without bound with the number of notifications created (there's no TTL or
  eviction), and the queue is unbounded too, so there's no backpressure on the API.
- On shutdown, pending retry timers are dropped, and notifications in flight stay in
  `processing`. A stopped dispatcher can't be restarted.
- Running several uvicorn workers would split the state between processes: one process wouldn't
  find ids created in another.
- 429s don't consume attempts and are not capped. If the provider rate-limited forever, a
  notification would stay `queued` and be retried every 1-2 s. A production version would cap
  them or use an adaptive limiter.
- No metrics endpoint. Observability is limited to logs.

## What I would do with more time

- **Persistence and recovery:** SQLite (single node) or Redis/Postgres. On startup, re-enqueue
  everything in `queued`, and treat `processing` older than the timeout as a retry.
- **Multiple processes / horizontal scaling:** an external queue (Redis Streams, SQS, RabbitMQ)
  and a rate limiter shared through Redis, so N replicas respect one provider quota.
- **Metrics:** a Prometheus endpoint with queue depth, delivery latency, outcomes by
  classification, and 429/500 rates, plus alerts on backlog age.
- **Idempotency on creation:** an `Idempotency-Key` header on `POST /v1/requests`, so client
  retries don't create duplicate notifications.
- **Circuit breaker:** stop calling the provider after a burst of 5xx or timeouts, and probe it
  periodically, instead of spending attempts while it is down.
- **Adaptive limiter:** adjust the rate from the 429s actually observed (AIMD) instead of a fixed
  45/10 s, and honour `Retry-After` if the provider ever sends it.
- Backpressure (`429`/`503` on the API when the backlog exceeds a threshold) and TTL-based eviction
  of terminal notifications.

## Results

Run on 2026-12-07 with the unchanged `platform/k6/test.js` script (ramping up to 200 VUs over 40 s,
max 199 VUs active).

```
checks_succeeded...: 100.00% 16458 out of 16458
✓ create status is 201 or 200      ✓ id is present in response
✓ process status is 202 or 200     ✓ status is retrieved
✓ status body is valid json        ✓ status value is valid
http_req_duration..: avg=934.24µs med=737.18µs p(90)=1.35ms p(95)=1.67ms max=44.25ms
http_req_failed....: 0.00%  0 out of 8229
iterations.........: 2743
```

Scorecard (same queries as the Grafana dashboard, run against InfluxDB):

| Indicator | Value | Verdict |
|---|---|---|
| Mean latency of `/process` | 0.75 ms (p95 1.45 ms, 2743 requests) | ARCHITECTURE: **ASYNC** (threshold 500 ms) |
| Success rate (`http_req_failed`) | 100% (8229/8229) | RESILIENCE: **ALTA** (high; threshold 99%) |
| Max concurrency | 199 VUs | |

![Grafana scorecard](docs/scorecard.png)

Backlog drain after the test (the 2743 notifications created by k6):

| Time after the end of the test | queued | processing | sent | failed |
|---|---|---|---|---|
| +0 min | 2410 | 3 | 330 | 0 |
| +3 min | 1493 | 0 | 1250 | 0 |
| +6 min | 531 | 5 | 2207 | 0 |
| +9 min | 125 | 0 | 2618 | 0 |
| +12 min | 0 | 0 | 2743 | 0 |

According to the provider log, it received 3056 calls: 2753 deliveries (the 2743 from k6 plus 10
created by hand afterwards) and 303 random 500s, all recovered by retries. There were **0 429s**:
the client-side limiter kept every call within the quota, at a sustained rate of about 4.3
requests/s, close to the configured 45 / 10 s ceiling.

### Quirks found in the provided repository

- `platform/k6/health-check.js` expects an `error` field on errors, but the provider responds with
  FastAPI's `detail`. Its Swagger documents `{"error": ...}` too, which doesn't match what it
  actually returns. The client doesn't depend on the error body, only on the status code.
- The provider counts requests that end in 500 towards its quota, which is one more reason for
  throttling on our side rather than retrying aggressively.
