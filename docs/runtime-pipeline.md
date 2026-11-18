# Runtime Pipeline

## Source and synchronization

`grandstream-sync` работает непосредственно на целевом сервере, где доступен `https://ucm.example.invalid/api`.

Каждый запуск:

1. получает challenge и выполняет login с API version `1.0`;
2. читает `listAccount`;
3. постранично читает CDR за `[now-30 days, now]` в Europe/Moscow;
4. локально оставляет только `QUEUE[6500]`;
5. разрешает ответившего оператора через `dstanswer → listAccount.extension`;
6. пропускает уже зарегистрированный `call_id`;
7. получает filenames через `getRecordInfosByCall` и временно скачивает `recapi`;
8. валидирует/нормализует запись и публикует job в RabbitMQ;
9. завершает logout и очищает cookie/token из памяти.

`6501 / Call_Center_Reserve` не ingest-ится. Пустые, повреждённые и безречевые вызовы получают `skipped_empty` и не входят в аналитику.

## Processing

Worker выполняет:

```text
TRANSCRIBE → DIARIZE → EMOTION → REPORT
```

Model services являются долгоживущими HTTP-процессами. Pipeline не управляет их lifecycle.

See the [Qwen report contract](qwen-report-contract.md) for the output schema and
the boundary between report instructions and structured-output constraints.

The configured HuBERT/DUSHA emotion model returns five classes: `neutral`,
`angry`, `positive`, `sad` and `other`. The worker preserves each class and its
score separately, including `POSITIVE` and `OTHER` in the domain model. Existing
`happy` labels remain supported for compatible inputs. The complete distribution
is attached to the synchronized dialogue sent to Qwen. `other` means another
model category; it does not mean neutral speech or missing data. The website and
PDF localize `positive` as «Позитив» and `other` as «Другая категория».

The earlier acoustic-label conversion fix did not change model weights. The current
source emotional-assessment contract changes Qwen instructions and report schema,
not ASR/SER weights; production has not received this coordinated migration. The request and expected report fields are
defined by `QwenReportGenerator._messages` and `REPORT_JSON_SCHEMA` in
`src/call_analytics/infra/adapters/model_api/qwen.py`. The source now uses
`response_format=json_schema`; see the contract above for the rollout boundary.

Рабочие данные находятся только в `.staging/jobs/<sha256>/`. При success/failure/skip/cancel каталог удаляется. После crash interrupted job сбрасывает completed stages, очищает workspace и начинает с TRANSCRIBE.

## Queue order and recovery

Pending work is ordered by the original call date: `started_at DESC, call_id DESC`.
Reprocessing today does not make an October call newer than a November call.
`CallProcessingJob.call_started_at` is separate from job creation time; legacy local
job JSON without this field remains readable, with creation time as its fallback.
SQLite always reads the actual date from `calls.started_at`.

Sync sorts discovered calls before downloading, ingestion and batch limiting.
Retry lists, interrupted/stale recovery and pending reconciliation use newest-first
order and publish the original date. The queue API keeps the compatible default
`publish(recording_id, *, started_at=None)`; dated in-memory messages are newest-first,
with descending IDs for equal dates, while undated legacy messages keep FIFO order.

A worker receiving an old pending FIFO token selects the newest DB pending call
using an indexed `LIMIT 1` query. The index is
`idx_calls_status_started_at(status, started_at DESC, call_id DESC)` and is added
idempotently to existing schema-2 databases. Before processing the replacement,
the worker republishes the displaced still-pending call and waits for publication
confirmation. It then acknowledges/rejects the original delivery, not a fabricated
receipt for the replacement. A failed republication requeues the old delivery
without starting the replacement. Timeout/error recovery targets the selected call.
DONE duplicate tokens are acknowledged without processing stages. RUNNING calls
are never interrupted for priority.

RabbitMQ JSON includes ISO `started_at` when known. AMQP priority is bounded 0..10:
unknown or age >= 10 days gets 0; age < 24 hours and future dates get 10; each elapsed day
reduces it by 1. These buckets do not encode exact dates; DB selection enforces the
strict date/ID order, including when an existing FIFO queue ignores AMQP priority.

`VOICE_RABBITMQ_PRIORITY_ENABLED=no` preserves the existing durable FIFO queue
declaration. Only for an explicitly new queue name, set it to `yes` in both sync
and worker to declare `x-max-priority=10`. Do not apply that argument to an existing
FIFO queue: RabbitMQ rejects inequivalent declarations. No queue deletion, volume
reset, broker restart or live migration is performed automatically.

## Persistence

SQLite работает в WAL-режиме с foreign keys и busy timeout:

- `calls` — source snapshot и job state;
- `reports` — узкая горячая проекция категорий, уверенности, статуса и метаданных;
- `report_payloads` — отдельный zlib-compressed canonical report payload по call_id;
- `report_history` — исходный JSON, schema version, дата и доступные байты старого PDF;
- `sync_runs` — lifecycle и безопасные счётчики синхронизации.

Final report и `done` job status сохраняются одной транзакцией. Payload включает operator ID/extension/name, Caller ID/name, анализ и полную расшифровку. Звуковые пути и URL отсутствуют.

Schema 2 derives emotional category from `emotional_assessment`, with
`overall_confidence=min(resolution_confidence,emotional_confidence)` and independent
`needs_review` (`<0.60`) / negative-tone attention. Physical cached flags are maintained
by mismatch-guarded INSERT/UPDATE triggers, including recursive-trigger mode.
Call metadata/status changes mirror into reports through triggers. Physical fields
are intentional: the tested SQLite planner did not report genuine covering plans
for the earlier STORED generated-column variant.

Date/tone/resolution/review/combined/operator covering indexes serve aggregation
and page keys. Only the selected page fetches bounded hot-table details by PK;
BLOBs are never part of summary/operators/list queries. Substring search is not
covered by the millisecond guarantee. Reproduce the synthetic benchmark with
`PYTHONPATH=src uv run --extra dev python tests/benchmarks/benchmark_dashboard.py`.
At 20,433 reports / five operators / 2,619-byte payloads, warm-cache adapter medians
were 0.257/0.297/0.677 ms for fully combined summary/operators/list, and
7.110/9.581/1.490 ms for the entire archive. These are local measurements, not
production HTTP latency promises.

Migration takes an original SQLite snapshot in `backups/`, then upgrades in one
transaction. Historical emotional category becomes unknown/0, never a fabricated
neutral prediction. See [migration/release constraints](qwen-report-contract.md#verification-and-rollout-boundary).

## Dashboard

The dashboard uses Onest for interface text and IBM Plex Mono for data labels. Colored summary cards use white text. On narrow screens, the call journal scrolls inside its panel. Long report metadata wraps inside the report dialog.

FastAPI выполняет server-side aggregation, operator filters, text search и pagination. Только `calls.status='done'` участвует в пользовательских показателях.

Frontend получает summary, operators, calls и sync status через HTTP. Detail dialog загружает canonical payload; PDF строится в памяти. GET audio отдаёт архивную запись с Range; URL/availability добавляются при чтении,
не хранятся в canonical payload. Upload/mutation API не добавляется.
Новые поля и точные критерии: [справка для UI](model-assessment-criteria.md).
Локальный статический UI поддерживает новый контракт и явно обозначает старый
production-формат; выпуск UI/backend/storage остаётся согласованной операцией.

## Failures

- API `-45`: одна пауза 15 секунд и один повтор.
- Истёкшая auth session: одна повторная challenge/login попытка.
- Authentication/permission error: sync останавливается без бесконечных login attempts.
- Retryable processing error: повтор до пяти попыток последующими sync runs.
- Missing operator: terminal failed call, скрытый из аналитики.
- Empty/corrupt/no-speech: terminal `skipped_empty`.

Логи содержат только technical call ID, status и error kind.

## Report history

Migration and the first replacement during reprocessing archive the original JSON
in `report_history` with `INSERT OR IGNORE`; later runs retain this first snapshot.
`GET /api/calls/{id}/report` and `/report.pdf` accept `version=current|legacy`
(default `current`). Missing versions return 404; invalid version values return 400.
The response exposes `report_versions.has_legacy` for the UI switch.
Historical schema-1 ratings are displayed without conversion to emotional tone.
The PDF endpoint delegates to `DashboardService.report_pdf`. The service checks
that the requested report version exists and returns its stored PDF when available.
If the PDF is missing, it uses the renderer for that version.
`ApplicationFactory` supplies both renderers. PDF retrieval does not access the audio archive. Both report versions share the same audio URL.
The audio endpoint requires a current report and a readable archived recording.
It returns 404 if either is missing, 200 for the full file, and 206 for a valid byte range.
