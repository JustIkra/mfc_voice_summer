# Qwen report contract

## Source contract and release boundary

The current runtime is `Qwen/Qwen3.8-27B-FP8`, served as `qwen3.8-27b`.
The canonical Compose configuration pins the model revision and uses FP8 KV cache,
a 131072-token context and a 16384-token report budget.

The source replaces client satisfaction with **dialogue emotional assessment**.
Qwen, domain, SQLite schema 2, API, artifacts and PDF now share this contract.
Schema 2 is deployed and historical reprocessing is in progress, as recorded by
the 9 November 2026 production audit. The regression corrections below are source
changes; deploying them and reprocessing affected calls remain separate operations.
See [assessment criteria](model-assessment-criteria.md).

`QwenReportGenerator.build_request(dialogue, recording_name)` builds the actual
request without invoking domain conversion. Use it for raw-response evaluation.
The domain converter retains emotional `value` and `confidence`; the staging
rejection and old satisfaction conversion have been removed.

`REPORT_JSON_SCHEMA` in
`src/call_analytics/infra/adapters/model_api/qwen.py` is the single output-schema
source. Requests use `response_format.json_schema`, schema name `call_report`,
`strict: true`, temperature 0.1 and disabled thinking. Token budget and timeout
remain constructor settings. There is no fallback to `json_object`.

## Fields

| Field | Contract |
| --- | --- |
| `file` | String |
| `client_speaker`, `operator_speaker` | `SPEAKER_00`, `SPEAKER_01` or `unknown`; roles inferred from whole-dialogue meaning, not phrase templates or speaker number |
| `caller_name` | String value and confidence 0..1; explicitly named applicant/booking owner relevant to the request, including a representative calling on their behalf; otherwise `unknown` and 0 |
| `question_resolved` | `yes`, `no`, `partial` or `unknown`; confidence 0..1 and Russian evidence with timestamps |
| `emotional_assessment` | Required fields described below |
| `summary` | Russian factual summary consistent with evidence and outcome |

The old `client_satisfaction` field and 1..5 score are absent from the model output
schema and prompts. All properties are required. Each object rejects additional
properties. A valid schema does not prove valid reasoning or Russian prose.

### Emotional assessment

- `value`: `positive`, `neutral`, `negative` or `unknown`.
- `confidence`: number 0..1, confidence in the selected dialogue category.
- `overall`: Russian description, one or two sentences.
- `client_emotions`, `operator_emotions`: arrays restricted to `neutral`,
  `positive`, `angry`, `sad`, `other`. Retain the supplied acoustic winners for
  the corresponding speaker, not every nonzero distribution class. Do not infer
  acoustic labels from text. Unknown role or missing acoustic data yields `[]`.
- `evidence`: Russian factual strings with timestamps, distinguishing acoustic
  labels from textual interaction evidence.

Negative requires profanity, insults, threats, rudeness or explicitly aggressive,
hostile or conflictual interaction supported by the transcript. Acoustic angry
or sad alone is not sufficient. Respectful working dialogue remains neutral,
including refusal or unavailable appointments. Expressed anger or a complaint
alone does not prove aggressive behavior. Positive requires expressed warmth,
joy or sincere gratitude beyond an ordinary closing thank-you. Unknown covers
insufficient meaningful interaction, silence, automated audio, early cutoff or
technical failure from the start.

Profanity is **not required** for negative. Open indignation, mockery or sarcasm
at the operator/MFC, accusations of incompetence or uselessness, and conflict
expressed in the words qualify: «Ох и ответ! Ох и специалисты! Это офигеть просто!»,
«Что за профанация», «Понятно всё с вами», sarcastic «Ну спасибо, помогли» after a
refusal, or «они тоже сидят там некомпетентные». An isolated ASR distortion without
a clear obscene root («жаря не прокатался») is not profanity. A side remark to a
third party near the phone («Ты ничего не подготовил, а звонишь») does not establish
aggression toward the operator when the actual conversation is polite and grateful.

Ordinary closings («спасибо», «спасибо большое, до свидания», «всего доброго»)
remain neutral. Personal, warm or emotional gratitude/praise is positive even when
SER is predominantly neutral: «Спасибо вам огромное, ангел-хранитель, миленькая моя»,
«Спасибо, дорогая», «Благодарю вас за исчерпывающую консультацию, за вашу доброту»,
«Дай Бог вам здоровья/счастья», or repeated sincere gratitude for help. Acoustic
arrays still preserve the actual SER classes; warmth does not rewrite those labels.

The prompt prohibits psychological explanations and claims of classifier errors,
false detections, acoustic artifacts or anomalies in overall, evidence and
summary. Courtesy neither disproves an acoustic angry label nor proves calmness.
Absent SER is not evidence of a calm voice.

### Resolution

`yes` requires an evidenced completed objective, but not a mandatory stock phrase
from the operator. It may follow explicit confirmation, an exhaustive consultation,
or convergent contextual evidence: the correct booking was found and checked,
participants understood one another, no obstacle or unfinished request is present,
and a brief overlapping/uncertain section is followed by final agreement and mutual
closing. An overlapping interval does not itself prove any action or recover
unintelligible words. Evidence and summary must distinguish observed statements
from a contextual completion inference; confidence reflects that uncertainty.

Closing thanks alone, or data verification alone, remains insufficient. Do not
invent a verbatim confirmation or treat short misattributed fragments as definite
operator speech. Preserve adjacent negation. Use unknown when outcome is not
established, and partial when assistance is genuinely incomplete.

For multiple independent questions or goals, evaluate each requested result. If at
least one receives a substantive answer or consultation and another remains unmet,
use **partial, not no**. This rule takes precedence over a failed booking or a
technical restriction. Examples: no appointment was available, but the operator
answered a separate question about the live queue, required documents or whether a
service is provided at a particular branch. Do not erase delivered help because the
main booking failed. Evidence and summary must separate the answered questions from
the unresolved remainder.

All requested goals/questions completed still means yes. Use no when the requested
action failed and no independent question received substantive help. A refusal,
its explanation or a suggestion to call again for the same sole request does not
alone establish partial assistance. Courtesy alone establishes neither partial nor
yes. This explicit multi-goal precedence is the user's 6 November amendment.

Before returning JSON, Qwen must check that `question_resolved.value` agrees with
both `summary` and `question_resolved.evidence`. A clear, complete answer to an
information question (whether a 14-year-old may collect a passport alone: «да,
может») is yes. All appointments completed at times agreed with the caller are yes,
including two bookings tomorrow at 10:50 and 11:00 when today is unavailable.

For a requested service, appointment, status check or lifting a credit self-ban,
merely reporting that the system/database/service is unavailable is no when no
other independent question was resolved. A third-party phone number (such as
Rosreestr), an explanation of refusal or «other services work» alone does not earn
partial. Partial requires another practical question answered, for example a full
consultation about a working alternative branch (service, address, hours), or the
procedure for a live queue/Gosuslugi and requested documents. Do not invent a
separate information goal from the refusal itself.

Ignore subtitle hallucinations («Продолжение следует...», «Редактор субтитров...»,
«Субтитры...»); they are not evidence of an interrupted call.

Local generated-request tests cover these instructions and the no/yes/partial
boundaries. The three production replays 1111884, 1113214 and 1242806 are prepared privately
with the amended system message and unchanged saved input. Live model validation
of this amendment is pending because the authorized PAM session is already closed;
the earlier 100-call results are not rerun, rewritten or claimed as proof for the new
prompt.

The booking/applicant name is a permitted identifier for the request even if a
relative or representative calls. An unrelated third-party name is not permitted.
This is the user's 5 November revision; the earlier strict self-identity and
mandatory-action-quote experiments are historical comparisons, not current rules.

## SER input and denominators

The user message includes synchronized utterances, source SER episode boundaries,
score, distribution, overlap seconds, alignment-quality counts and a precomputed
`ser_summary`. These are input data, not another output schema.

### ASR cleanup and shared speaker alignment

`clean_transcript()` removes subtitle/credit tails and CJK-only segments/words in
Russian calls, including CJK text with Unicode punctuation. It preserves valid
speech before a template tail. The voice adapter and assembler apply text cleanup; the pipeline clips both segments and words to
`recording.duration` before saving ASR and before report generation, including
replays of older artifacts. Out-of-range and invalid spans are discarded, crossing
spans are clipped, and text is rebuilt when words are removed. Zero-width word
timestamps inside the segment/recording retain their text; a unique diarization
speaker covering that point is retained, otherwise the speaker stays unknown.
Without word timing, the segment end is clipped while its surviving text is retained.

The final payload applies the same cleanup defensively and uses the same domain
`DialogueAssembler` as Qwen. It emits aligned utterances rather than assigning a
single majority speaker to a whole multi-speaker ASR segment. Fully covered words
shorter than 50 ms retain their speaker; missing overlap remains unknown. This
preserves attribution across both consumers but cannot correct erroneous upstream
diarization or infer words hidden by overlapping voices.

### Compact intact ASR context

`SynchronizedDialogue` retains the cleaned `TranscriptSegment` objects and detected
multi-speaker overlap spans without changing word-level assignments or SER windows.
`original_asr_context()` serializes **only** problematic source segments: more than
one aligned speaker, an UNKNOWN fragment, or a detected overlap. Clean segments
are not repeated; with no problematic segments the serialized list is `[]`.
Each retained entry has the unchanged original text, source boundaries, aligned
speaker candidates, uncertainty flags and clipped detected overlap intervals.
Touching utterance endpoints alone do not introduce a second speaker.

The assembler computes temporal overlap only for distinct simultaneous known
speakers; repeated intervals for one speaker are not overlap. Adjacent overlapping
intervals are merged. A switch in exclusive diarization is an attribution warning,
not proof of real overlap. Empty overlap metadata does not prove silence or no
simultaneous speech. The diarization response now adds optional `overlap_spans` computed from regular
annotation while preserving the selected exclusive `segments` unchanged. The voice
adapter, domain diarization object and local artifact store retain this metadata;
the assembler uses it alongside intact ASR. Old API responses and artifacts default
to an empty tuple, not invented overlap. In-memory/transient stores retain the
whole object without a separate conversion.

A new dependency-free serializer in `docker/voice-model-api/diarization_output.py`
handles native dual-output and legacy Annotation forms. It merges actual temporal
intersections of distinct speaker labels; exclusive switches are not substituted.
The existing model Dockerfile packages this helper. No new model inference,
weights or runtime deployment is performed by this source change. A future rollout
must include both the worker code and diarization-service code; updating only the
worker cannot recover regular overlap from old exclusive-only artifacts.

The prompt instructs Qwen to use intact ASR for phrase meaning/negation and avoid
quoting a short uncertain fragment as established speech of the wrong participant.
This provides context, not source separation or automatic reassignment of a sentence.
The amount of duplicated text scales with problematic segments, not every segment;
if all segments are ambiguous, all can still be included. Sizes must be measured,
not assumed to be a fixed 200–300 bytes.

`ser_summary` deduplicates `(source speaker, start, end, winning label)` across
utterance attachments. It sums the full source span once rather than summing
rounded overlaps or counting repeated attachments. Unknown source speakers have
a separate `unknown` bucket; an utterance speaker does not overwrite source
attribution. Zero-length episodes contribute nothing.

Each speaker has classified source-segment seconds and all five class entries:
seconds, fraction of that speaker's classified seconds, and fraction of all
classified segment seconds. The summary exposes unique segment count, total
classified segment seconds and the denominator marker
`unique_source_segment_seconds_not_wall_clock`. No division is performed when
there are no classified episodes; the speakers map is empty.

These fractions are statistics of model output, not measured human emotions or
shares of recording wall time. Full source segments can extend beyond attached
utterances, and overlapping segment durations can add up to more than wall time.
`SynchronizedDialogue` does not carry the audio recording duration; no wall-clock
share is fabricated. Legacy `HAPPY` labels normalize to `positive`; other legacy
classes outside the five-label vocabulary normalize to `other`. Original
per-episode distributions remain input evidence without such aggregation.

`score` is a classifier softmax score for an acoustic class, not emotion strength,
conflict escalation or a calibrated probability of a person's state. Neither
high confidence nor long classified duration alone establishes a negative
interaction.

## Verification and rollout boundary

Tests cover exact schema fields, strict acoustic enums, source duration
aggregation, uncertain ASR context, actual overlap versus speaker switches, native
serialization, domain conversion, artifact roundtrips, SQLite migration/rollback
and confidence/filter boundaries. The transport fixture now uses the new schema;
raw-model semantic evaluation remains separate from fake-response tests.

Real inference must validate raw JSON against the exact schema and inspect its
meaning. Replay the saved upstream inputs for calls 1208955, 1166947 and 1166721,
with the newer 1208955 overlap replay tracked separately. Repeat disputed cases
and include synthetic aggression, acoustic-only angry, tired polite speech,
missing-SER and insufficient-dialogue controls. Report schema errors, actual
finish reasons, variability and unsupported assertions. Synthetic controls do
not measure real-call acoustic recall. Saved-upstream replay is not a new
ASR/diarization/SER pass over audio.

The domain derives `satisfaction` from emotional `value` and computes
`overall_confidence = min(question_resolved.confidence, emotional_assessment.confidence)`.
`needs_review` is strictly `< 0.60`: exactly 0.60 is not flagged; there is no
intermediate warning band. Negative-tone attention is independent of review.

Schema 2 migration first takes a unique, mode-0600 SQLite snapshot under the
database directory's `backups/`. It atomically separates BLOB payloads, removes
obsolete score fields and marks historical emotional assessment `unknown`/0,
with clearly historical description and reanalysis evidence. Old model-generated
acoustic arrays are discarded, not presented as native SER. Resolution and original
summary remain. Idempotency, concurrent startup and corrupt-payload rollback are
tested; original report bytes remain in the snapshot. Repeated failed attempts
create additional snapshots; inspect and resolve the failure rather than looping.

Before a future release, validate a production-sized copy, coordinate old/new
writers and the UI, retain the original database/image rollback pair and include
the diarization API update. An old binary cannot use schema 2. No production
migration, deployment or historical reanalysis was performed during these checks.

Transport reference: [vLLM structured outputs](https://docs.vllm.ai/en/stable/features/structured_outputs/).
