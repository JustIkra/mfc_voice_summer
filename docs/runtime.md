# Runtime and production HTTPS

## Production entry point

The external HTTPS origin is configured privately through `VOICE_AUTH_PUBLIC_ORIGIN` on TCP 443. `analytics.example.invalid` in this document is a placeholder, not a production address. The existing Compose `proxy` terminates TLS and forwards directly to `http://web:8000` inside the Compose network. Production publishes neither TCP 80 nor TCP 8080.

Use Docker Compose 2.20 or newer. The canonical `compose.yaml` publishes only `443:443` and includes the complete offline model runtime. It uses plain Compose fields supported by 2.20.2; no `include` or `!override` tag is required. The legacy `docker-compose.voice.yml` is a separate local-development entry; production uses only the canonical file.

## Credentials and certificates

The deployment uses the existing project `.env`. Keep its mode at 0600. Update values in that file and recreate affected containers to reload them. A plain restart does not reload environment variables. Do not copy production credentials into another checkout or into backup files.

The production project has a `.certs` directory entry that links to the existing certificate directory. The deployment creates the link with `ln -s ../certs .certs`; no private key is copied. The directory provides:

- `VOICE_TLS_CERT_FILE`: path to the server certificate and required intermediate chain.
- `VOICE_TLS_KEY_FILE`: path to the matching private key, mode 0600.
- `mfcRootCA.crt`: trusted internal CA.

Compose mounts these files read-only into the existing nginx container. They stay outside Git and image build contexts. The nginx master reads the key before worker privilege reduction. TLS 1.2 and TLS 1.3 are enabled. No self-signed fallback is generated.

## Start and validate

On an existing deployment, keep the current `.env` and provision `.certs` as described above. Validate without printing resolved secrets:

```sh
docker compose config --quiet
docker compose run --rm --no-deps proxy nginx -t
```

The canonical production file includes all four model services. See the model prerequisites below. Start it with the tested existing images:

```sh
docker compose up -d --no-build --pull never
```

Apply an HTTPS configuration change to the existing proxy only:

```sh
docker compose up -d --no-deps --no-build proxy
curl --cacert .certs/mfcRootCA.crt --fail --silent --show-error \
  https://analytics.example.invalid/health
```

Inspect the effective proxy port list and actual container bindings. The sole production web publication must be 443. Verify host listeners directly; a remote timeout does not establish that 8080 is closed. Verify dashboard/API responses, PDF download, audio Range 206 and SSE streaming after a proxy change. Keep audio muted during checks.

## Temporary regression review

The optional `regression-review` Compose service serves only saved originals and
baseline reports. It shares the production TLS origin and requires an active
Call Analytics admin session. It does not publish an additional port, query
Grandstream, or convert OGG. A missing file returns `404`.

Pull the reviewed `main` revision before starting the service. If the production
checkout has local proxy or Compose changes, reconcile them first; do not replace
working production configuration with an unreviewed checkout. Apply the reviewed
proxy configuration and verify it with `nginx -t` before exposing the service.

Set `VOICE_REGRESSION_AUDIO_DIR` and `VOICE_REGRESSION_REPORT_DIR` to the two
absolute corpus paths and `VOICE_REGRESSION_EXPIRES_AT` to a future Unix timestamp.
`VOICE_REGRESSION_CASE_LIMIT` defaults to `1` (`case-001`); raise it only after
verifying the first case and only for the authorized corpus. The corpus mounts
are read-only. The service runs as UID 0 with all capabilities dropped because
the source WAV files are root-owned and owner-readable only. Do not broaden
host filesystem permissions for review.

```sh
docker compose --profile regression-review config --quiet
docker compose up -d --no-deps --no-build --pull never regression-review
```

Check both `/dev/regression/case-001/audio` and `/dev/regression/case-001/report`:
anonymous requests must return `401`; a valid admin session must receive the
matching WAV and JSON without caching. Store downloads outside the checkout and
never share session credentials with reviewers. When review ends, stop only
`regression-review` and verify both routes return `404`. Expiry also disables
file delivery even if the service is still running.

## Rebuild application images

Production builds use the tracked `docker/web/Dockerfile.runtime` through the same
`compose.yaml`. Set `VOICE_APP_BASE_IMAGE` to the existing immutable Python 3.12
application image with the tested dependencies, ffmpeg, fonts and internal CA.
The application build removes both old package directories and `/app/src`, then
copies the complete committed source into both locations. It performs no network
installation. A changed runtime dependency list fails the build explicitly.
Prepare a new base with `docker/web/Dockerfile` in an environment that has
package access when dependencies must change, then deliver and pin that image.
The base image must be retained locally for offline rebuilds.

Build from a clean release checkout. Use versioned image names for build output;
raw `sha256:` image IDs are suitable runtime pins but cannot serve as build tags.
Keep the previous image IDs available for rollback. For example:

```sh
export VOICE_SOURCE_REVISION="$(git rev-parse HEAD)"
export VOICE_WEB_IMAGE="mfc-app:${VOICE_SOURCE_REVISION}"
export VOICE_WORKER_IMAGE="$VOICE_WEB_IMAGE"
DOCKER_BUILDKIT=0 docker compose -f compose.yaml build --no-cache web worker
```

After candidate checks pass, write these three public values into the existing
`.env`, then recreate only `web` and `worker` with `--no-deps --no-build --pull
never`. Run `docker compose exec -T proxy nginx -t` and reload nginx to refresh its
web upstream. Verify HTTPS, report JSON, PDF, audio Range and a newly completed
pipeline job. Ordinary same-schema rebuilds do not repeat model inference. The
emotional-assessment release changes the SQLite/report schema and needs the
[coordinated migration and rollback plan](qwen-report-contract.md#verification-and-rollout-boundary);
do not apply it as an ordinary independent web update.

RabbitMQ uses the existing external volume and hostname supplied through
`VOICE_RABBITMQ_DATA_VOLUME` and `VOICE_RABBITMQ_HOSTNAME`. Inspect the running
broker before setting them. Do not substitute a new empty volume or a new
hostname. An application rebuild does not require recreating the broker or model
services. Production commands must use only `compose.yaml`; local or historical
overrides are not part of this build path.
The four model services use prebuilt image pins and are not build targets in the
production Compose file. A general `docker compose build` rebuilds only the four
application services; it does not reinstall model dependencies or download weights.
Use versioned image names for all four application image variables when building
all services, including `VOICE_SYNC_IMAGE` and `VOICE_AUDIO_BACKFILL_IMAGE`.

## Local development

```sh
docker compose -f docker-compose.voice.yml up -d --build
```

This separate development configuration publishes HTTP on the local `VOICE_HTTP_PORT`. It is not a production compatibility mode.

## Local frontend with production API

No local models, analytics SQLite or Docker are needed for frontend-only work.
The server uses a separate local auth.sqlite3 and serves workspace assets through
a fixed-origin, loopback-only, read-only HTTPS data bridge:

```sh
uv sync --locked --extra dev
uv run --env-file /absolute/private/dev.env python -m call_analytics.dev_web --port 3000 \
  --ca-file "$HOME/git_projects/mfc_voice_summer/docker/certs/mfcRootCA.crt"
```

Open `http://127.0.0.1:3000/`. Edit `src/call_analytics/web_static/` and refresh;
there is no static build step. The CA path is also configurable through
`VOICE_DEV_CA_FILE`; the default is `docker/certs/mfcRootCA.crt`. Ignored certificate
files are not automatically present in a new worktree. Do not copy credentials
or private keys. Missing CA files fail startup; verification cannot be disabled.

Local `/api/auth/*` routes use the same auth service as production, but only the
local auth DB. Supply the already provisioned bootstrap hash/initial password in
the private mode0600 env file; never pass it on the command line or print it.
Sessions/CSRF/account lifecycle are documented in [auth.md](auth.md). The local UI
now includes login, required password change and account management, and waits
for a full session before requesting analytics. Production rollout remains separate.

Set `VOICE_DEV_UPSTREAM_ORIGIN` in the private development env file to the intended
HTTPS origin before starting the process. Only authorized GET/HEAD dashboard,
operator, call/report/PDF/audio, sync-status and health routes forward there. Queries, Range,
cache headers and raw streamed bytes are retained. SSE yields immediately and
closes its upstream when disconnected. Browser cookies/authorization, upstream
Set-Cookie, redirects and hop-by-hop headers do not cross this bridge. Environment
HTTP/SOCKS proxies are ignored; no production CORS change is needed. Nonlocal
clients/hosts, cross-origin access, arbitrary proxy targets and production data
mutations are rejected. Local auth mutations require session/CSRF checks and
never reach the production backend. Disabled data mutations return an explicit405. This tool uses the existing development-only `httpx2` dependency.

The proxy is deliberately transparent: production still has the old report/API
contract, while schema 2 exists only in this checkout. It does not relabel legacy
satisfaction as new emotional tone, rewrite reports or generate replacement PDFs.
New category/review filters require the coordinated backend deployment; against
old production they can fail validation. Follow the [UI contract and criteria](model-assessment-criteria.md)
before changing consumers. Do not deploy UI/backend independently on the assumption
that the bridge has migrated production.

## Authentication service rollout boundary

The source now adds `auth-api` on internal8104, its own auth.sqlite3 and targeted
application factories. Production nginx splits `/api/auth/` from analytics and
hides the internal verify route. Web depends on healthy auth, not GPU or RabbitMQ
readiness. Existing model/queue service identities and volumes are unchanged.

Use an auth-only `VOICE_AUTH_ENV_FILE` (default `.env.auth`) with mode0600. Do not
put the real admin hash/password into the shared `.env`, which other existing
containers receive. Production auth cookies are Secure and Origin uses the
configured external HTTPS origin. The default image inherits VOICE_WEB_IMAGE;
that must be a NEW candidate containing src/auth, not the old deployed web image.
The runtime Dockerfile adds that package offline without new pip requirements.

This is not an instruction to deploy the current dirty checkout. Coordinate UI,
web/auth image pins, nginx routing and report-schema migration. Preserve the old
images plus report DB snapshot and protect the new auth DB backup separately.
No production auth/user/database deployment was performed by this implementation.
For the API/session/CSRF/bootstrap contract see [auth.md](auth.md).

## Design-only web updates

`docker/web-design/Dockerfile` layers the reviewed main stylesheet, index and `assets/brand/` logo files over an existing tested web image. It preserves the installed Python code, JavaScript, fonts and runtime dependencies. Set `WEB_BASE_IMAGE` to the current immutable web image ID, `WEB_STATIC_DIR` to its installed `call_analytics/web_static` path, and `SOURCE_REVISION` to the reviewed main revision. Build with only the Dockerfile, stylesheet, index and brand assets in the context; do not include `.env`, certificate keys, recordings or database files. Offline production uses the classic Docker builder with `DOCKER_BUILDKIT=0`, `--pull=false` and `--network=none`.

Before applying the image, compare the Python package and unchanged static hashes against the existing image. Update only `VOICE_WEB_IMAGE` in the existing project `.env`, then recreate only `web` with `--no-deps --no-build --pull never`. Reload the existing proxy to refresh its upstream address. Verify CA/hostname-validated HTTPS, served asset hashes, report/PDF and silent audio Range. Restore the prior web image if verification fails. The worker, history loader, broker and four model services stay running.

## Live dashboard updates

The dashboard subscribes to `/api/dashboard/events` through SSE. The web process
checks SQLite `PRAGMA data_version` on one persistent read connection per visible
dashboard once per second. It detects committed writes from the worker and history
loader without scanning call or report tables. An initial event and subsequent
change events refresh the existing JSON endpoints. Idle streams send a heartbeat
every 15 seconds. The response disables caching and nginx buffering through
`Cache-Control: no-cache` and `X-Accel-Buffering: no`.

Background refreshes preserve applied filters, the current page, draft filter
inputs and the open report. Events are coalesced, and an active request completes
before a background refresh starts. A failed background request keeps the visible
data and retries after five seconds. EventSource reconnects after a connection
failure. Each new connection sends an initial event to catch up with missed
changes. Hidden pages close the stream and reconnect when visible. The existing
10-second status timer refreshes the whole dashboard while SSE is unavailable.
It still updates storage status while SSE is connected.

This feature changes Python code and `assets/app.js`. Use a web image containing
both changes; the design-only image described above preserves those files and
cannot deliver this feature over an older web image. `docker/web-live/Dockerfile`
layers a staged subset of Python and static files over the current tested web
image. Its build context must contain only the reviewed files from the deployment
manifest. Validate the full candidate package against that manifest before
recreating web, and keep the previous image available for rollback. No worker or
database schema change is required. Validate the stream through the deployed proxy with a bounded
`curl --no-buffer --max-time 20` request using the normal CA trust settings. Confirm
an initial `dashboard-changed` event, an idle heartbeat and an update after a new
report commits. Curl exits with code 28 at the specified time limit because the
stream stays open.

References: [SQLite data version](https://www.sqlite.org/pragma.html#pragma_data_version)
and [browser SSE behavior](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events).

## Offline FP8 model runtime

The canonical production configuration uses `Qwen/Qwen3.8-27B-FP8` at revision `017b9c7af6b5689d5dd426a76e0bc077eb5ca20a`. Place the publisher-verified files under `model-cache/qwen3.8-27b-fp8/<revision>`. The configuration mounts this directory read-only and serves the model as `qwen3.8-27b` at the internal `http://qwen-api:8000/v1` endpoint. It uses one GPU, one request at a time and a 131072-token total context. Reports can generate up to 16384 tokens, leaving up to 114688 prompt tokens including instructions. The KV cache uses FP8 with scale calculation enabled. Text-only serving skips vision components and leaves more GPU memory for speech inference. Inputs that exceed the context must fail explicitly; do not silently truncate call transcripts.

Set `VOICE_PROXY_IMAGE`, `VOICE_WEB_IMAGE`, `VOICE_AUDIO_BACKFILL_IMAGE`, `VOICE_RABBITMQ_IMAGE`, `VOICE_QWEN_IMAGE`, `VOICE_WORKER_IMAGE`, `VOICE_SYNC_IMAGE`, `VOICE_ASR_IMAGE`, `VOICE_DIARIZATION_IMAGE` and `VOICE_EMOTION_IMAGE` in the existing project `.env` to tested image IDs or immutable digests already present on the server. Set `VOICE_QWEN_REVISION` to the verified revision. The production configuration refuses missing image identities and never pulls mutable image tags. Use the canonical file for production updates. Existing multi-file configurations remain available for the separate local-development route; they do not define the current production model budget. A fresh installation must provision and validate these images and model snapshots first.

Preserve the existing RabbitMQ identity: set `VOICE_RABBITMQ_HOSTNAME` to its current container hostname and `VOICE_RABBITMQ_DATA_VOLUME` to the existing Docker volume mounted at `/var/lib/rabbitmq`. The canonical file declares that volume external and reuses it; it does not create a replacement database. Provision an explicit persistent volume and stable hostname for a fresh installation.

The 30 October trial used one NVIDIA L40S with 46068 MiB visible memory. All four models stayed on GPU. A 111450-token prompt passed; native archive replays of 375.72 and 799.02 seconds took 66.009 and 75.684 seconds of processing. The maximum sampled GPU use was 42121 MiB. These results cover the tested calls and configuration; they do not establish semantic accuracy or a worst-case memory guarantee.

ASR, diarization and emotion keep their existing model identities and cached snapshots. Their offline flags avoid metadata requests to Hugging Face when external access is unavailable. Confirm real inference with each service; a health response only proves that its HTTP process and CUDA checks are available. Measure the full pipeline with all models resident on the GPU.

## Processing operations

On 3 November 2026, production worker and web received the narrow HuBERT/DUSHA
label-conversion fix. `positive` and `other` remain distinct classes, and the
complete five-class distribution reaches report generation. The web image also
contains their Russian labels for the report dialog and PDF. The deployment
layered only the emotion enum, emotion adapter, PDF labels and JavaScript labels
over each service's existing image. It did not include the other uncommitted
application changes. Existing reports were preserved; the fix applies to new
processing. Rollback image identities are recorded in the production run directory
`.memory-base/runs/2026-11-03-ser-fix/rollback-image-pins.json`, without a copy of
the private `.env` file.

Before model delivery, check the filesystem behind the model directory, its available bytes and its free inodes. The official Qwen3.8-27B-FP8 bundle needs 28.77 GiB. Reserve 87.54 GiB for two complete copies plus 30 GiB for speech caches and temporary files during preparation. This is a conservative disk budget, not a GPU-memory estimate.

Production keeps the new weights under the project-relative `model-cache/qwen3.8-27b-fp8` entry. That entry is a relative symlink to a directory on the larger host filesystem. Existing speech caches stay in place. Verify copied bytes before replacing the directory with its symlink. Check the final publisher hashes before loading the model, and mount the verified revision read-only.

Synchronization reads queue 6500 over the preceding 30 days. Its schedule uses Europe/Moscow. `VOICE_SYNC_ENABLED` enables the scheduler and `VOICE_SYNC_RUN_ON_START` controls an immediate run. A bounded one-shot sync downloads recordings and queues processing:

```sh
docker compose run --rm --no-deps \
  grandstream-sync python -m call_analytics.sync_app --once --limit 1
```

Archive backfill downloads missing recordings for completed reports without repeating model inference:

```sh
docker compose exec \
  grandstream-sync python -m call_analytics.sync_app --backfill-audio --limit 250
```

On production, privileged Docker commands use `pamsu`. The application archives normalized Ogg/Opus audio separately, stores canonical reports in SQLite and generates PDF in memory. See [the pipeline reference](runtime-pipeline.md) for lifecycle and storage details.

## Recovery and network boundary

Before rollout, record the running proxy image identity, container bindings and previous configuration files. Restore those exact configuration files and recreate only proxy if verification fails. Keep recovery snapshots as dated operational evidence; the current configuration has no legacy HTTP mode. Do not back up `.env` or duplicate the private key for this operation.

DNS and client routing must reach the production address. Enabling HTTPS on production does not change ViPNet, PAM, jump-host routing or the client's CA trust. A successful production-local request does not establish access from Mac or jump.

## Development checks

```sh
uv run --extra dev python -m pytest -q
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .
uv run --extra dev mypy src
node --test tests/web/*.test.mjs
```
