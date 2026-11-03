# Qwen report contract

The report adapter sends the existing eight-field report contract in
`response_format.json_schema`. The schema name is `call_report` and `strict` is
`true`. `REPORT_JSON_SCHEMA` in
`src/call_analytics/infra/adapters/model_api/qwen.py` is the single schema source.

The system message requests a Russian report and retains the existing rules for
unknown values, speaker roles and caller names. The user message contains the
recording name, synchronized dialogue and alignment-quality counts. It does not
contain an output JSON template. SER distributions and quality counts remain JSON
input data; they are not a second output schema.

## Preserved fields

| Field | Contract |
| --- | --- |
| `file` | String |
| `client_speaker`, `operator_speaker` | `SPEAKER_00`, `SPEAKER_01` or `unknown` |
| `caller_name` | String value and confidence from 0 to 1; unknown name remains the string `unknown` |
| `question_resolved` | `yes`, `no`, `partial` or `unknown`; confidence and string evidence list |
| `client_satisfaction` | `satisfied`, `neutral`, `dissatisfied` or `unknown`; integer score from 0 to 5, confidence and string evidence list |
| `emotional_assessment` | Overall text, free-form client/operator emotion lists and string evidence list |
| `summary` | String |

All properties are required. Each object rejects additional properties. Confidence
values remain numbers from 0 to 1. The emotion lists remain free-form strings;
they are not restricted to the acoustic classifier's five labels. The change does
not define new satisfaction, resolution, confidence or score criteria.

Temperature, token budget, timeout, disabled thinking, dialogue assembly and
response-to-domain conversion are unchanged. The adapter does not retry with
`json_object` if the server rejects the schema. Existing error handling remains.
The stored report payload, database schema, website and PDF contract are unchanged.

The API format follows the [vLLM structured-output interface](https://docs.vllm.ai/en/stable/features/structured_outputs/).
Compatibility must be checked against the installed server. Acceptance of the
request alone does not establish output quality: validate the returned structure
and compare the same call inputs under the old and new request formats.

The schema does not constrain the language or meaning of free-form strings.
The system message requests Russian, but an English value in `overall` still
satisfies the schema and the website displays it verbatim. Speaker attribution,
caller identity, evidence and agreement between summary and status require a
separate content check. Moving the structure out of the prompt can change these
outputs even when every returned field is structurally valid.

The 3 November 2026 live example review found English `overall` labels after
this migration and changed resolution values on two of three archive replays.
One changed value was `partial` despite evidence and summary describing a
confirmed booking without an identified remaining request. Treat this as a
source checkpoint with content regressions to resolve before production rollout,
not as evidence of unchanged report quality. No new grading criteria are added
in this change.

## Rollout boundary

This source change requires a worker image containing the updated adapter. It
does not require restarting the model services or changing Compose. Source checks
and read-only inference tests do not deploy that image or rewrite saved reports.
Historical ASR word timestamps cannot be recovered from stored final reports.
Distinguish a replay of saved model input from a new pass over archived audio.
