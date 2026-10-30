# Runtime and production HTTPS

## Production entry point

Production serves the dashboard and API at `https://call-analytics.mfcl.mfclnr.ru/` on TCP 443. The existing Compose `proxy` terminates TLS and forwards directly to `http://web:8000` inside the Compose network. Production publishes neither TCP 80 nor TCP 8080.

Use Docker Compose 2.20 or newer. The canonical `compose.yaml` publishes only `443:443` and includes the complete offline model runtime. It uses plain Compose fields supported by 2.20.2; no `include` or `!override` tag is required. The legacy `docker-compose.voice.yml` is a separate local-development entry; production uses only the canonical file.

## Credentials and certificates

The deployment uses the existing project `.env`. Keep its mode at 0600. Update values in that file and recreate affected containers to reload them. A plain restart does not reload environment variables. Do not copy production credentials into another checkout or into backup files.

The production project has a `.certs` directory entry that links to the existing certificate directory. The deployment creates the link with `ln -s ../certs .certs`; no private key is copied. The directory provides:

- `call-analytics.mfcl.mfclnr.ru.crt`: server certificate and required intermediate chain.
- `call-analytics.mfcl.mfclnr.ru.key`: matching private key, owned by rang with mode 0600.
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
  https://call-analytics.mfcl.mfclnr.ru/health
```

Inspect the effective proxy port list and actual container bindings. The sole production web publication must be 443. Verify host listeners directly; a remote timeout does not establish that 8080 is closed. Verify dashboard/API responses, PDF download, audio Range 206 and WebSocket upgrade forwarding after a proxy change. Keep audio muted during checks.

## Local development

```sh
docker compose -f docker-compose.voice.yml up -d --build
```

This separate development configuration publishes HTTP on the local `VOICE_HTTP_PORT`. It is not a production compatibility mode.

## Design-only web updates

`docker/web-design/Dockerfile` layers the reviewed main stylesheet and index over an existing tested web image. It preserves the installed Python code, JavaScript, fonts and runtime dependencies. Set `WEB_BASE_IMAGE` to the current immutable web image ID, `WEB_STATIC_DIR` to its installed `call_analytics/web_static` path, and `SOURCE_REVISION` to the reviewed main revision. Build with only the Dockerfile, stylesheet and index in the context; do not include `.env`, certificate keys, recordings or database files. Offline production uses the classic Docker builder with `DOCKER_BUILDKIT=0`, `--pull=false` and `--network=none`.

Before applying the image, compare the Python package and unchanged static hashes against the existing image. Update only `VOICE_WEB_IMAGE` in the existing project `.env`, then recreate only `web` with `--no-deps --no-build --pull never`. Reload the existing proxy to refresh its upstream address. Verify CA/hostname-validated HTTPS, served asset hashes, report/PDF and silent audio Range. Restore the prior web image if verification fails. The worker, history loader, broker and four model services stay running.

## Offline FP8 model runtime

The canonical production configuration uses `Qwen/Qwen3.8-27B-FP8` at revision `017b9c7af6b5689d5dd426a76e0bc077eb5ca20a`. Place the publisher-verified files under `model-cache/qwen3.8-27b-fp8/<revision>`. The configuration mounts this directory read-only and serves the model as `qwen3.8-27b` at the internal `http://qwen-api:8000/v1` endpoint. It uses one GPU, one request at a time and a 131072-token total context. Reports can generate up to 16384 tokens, leaving up to 114688 prompt tokens including instructions. The KV cache uses FP8 with scale calculation enabled. Text-only serving skips vision components and leaves more GPU memory for speech inference. Inputs that exceed the context must fail explicitly; do not silently truncate call transcripts.

Set `VOICE_PROXY_IMAGE`, `VOICE_WEB_IMAGE`, `VOICE_AUDIO_BACKFILL_IMAGE`, `VOICE_RABBITMQ_IMAGE`, `VOICE_QWEN_IMAGE`, `VOICE_WORKER_IMAGE`, `VOICE_SYNC_IMAGE`, `VOICE_ASR_IMAGE`, `VOICE_DIARIZATION_IMAGE` and `VOICE_EMOTION_IMAGE` in the existing project `.env` to tested image IDs or immutable digests already present on the server. Set `VOICE_QWEN_REVISION` to the verified revision. The production configuration refuses missing image identities and never pulls mutable image tags. Use the canonical file for production updates. Existing multi-file configurations remain available for the separate local-development route; they do not define the current production model budget. A fresh installation must provision and validate these images and model snapshots first.

Preserve the existing RabbitMQ identity: set `VOICE_RABBITMQ_HOSTNAME` to its current container hostname and `VOICE_RABBITMQ_DATA_VOLUME` to the existing Docker volume mounted at `/var/lib/rabbitmq`. The canonical file declares that volume external and reuses it; it does not create a replacement database. Provision an explicit persistent volume and stable hostname for a fresh installation.

The 30 October trial used one NVIDIA L40S with 46068 MiB visible memory. All four models stayed on GPU. A 111450-token prompt passed; native archive replays of 375.72 and 799.02 seconds took 66.009 and 75.684 seconds of processing. The maximum sampled GPU use was 42121 MiB. These results cover the tested calls and configuration; they do not establish semantic accuracy or a worst-case memory guarantee.

ASR, diarization and emotion keep their existing model identities and cached snapshots. Their offline flags avoid metadata requests to Hugging Face when external access is unavailable. Confirm real inference with each service; a health response only proves that its HTTP process and CUDA checks are available. Measure the full pipeline with all models resident on the GPU.

## Processing operations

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
```
