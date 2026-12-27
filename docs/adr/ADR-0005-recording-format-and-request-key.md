# ADR-0005: Format of a recording and the request key

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

A recording must show that a request changed. Then a changed prompt makes the recording stale. A recording
must also give a clear diff in a pull request, and the same hash on each operating system.

vcrpy does not compare the body of a request by default. So a changed prompt gets the old reply [1]. Some
newer tools compare more. One uses a hash of the method, the URL, and the JSON body [2]. One uses a
normalized fingerprint [3]. One uses a SHA-256 fingerprint of the request [4].

## Decision

1. Write one JSON file for each case: `.evalpin/recordings/<suite>/<case id>.json`.
2. Each file contains the format version, the request key, the full key material, the reply, the token
   counts, and the cost. The keys are sorted and the indent is 2 spaces. The file contains no time.
3. The request key is `sha256:` and the SHA-256 of the canonical JSON of the key material.
4. The key material has fields with a meaning, not the bytes of the HTTP request: `key_version`, `kind`, the
   provider type, the base URL, the model, the params, and the messages. For the `fake` provider, it also has
   the rules and the default reply.
5. The params are the params of the config. evalpin adds no default value.
6. The key does not contain the API key, headers, timeouts, the provider id, prices, or the time.
7. The canonical JSON is UTF-8 with sorted keys and no white space. Text has the Unicode form NFC and the line
   end LF. A number with an integer value is an integer. NaN and infinity are errors.
8. evalpin sends the same normalized values that it hashes.
9. Case ids and suite names have no dots, so a file name has only one meaning.
10. A file with fixed examples protects the rules: `tests/vectors/request_key_v1.json`.
11. If it is not clear that a value belongs in the key, include it.

The reference has [the exact rules](../reference.md#request-key).

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| HTTP cassettes, as in vcrpy | Mature tools. | The default does not compare the body [1]. A new header or client version can change a cassette. |
| A hash of the bytes of the HTTP request | Simple. | A new client version can make all recordings stale. |
| One JSON Lines file for each suite | Fewer files. | More merge conflicts. The diff of one case is difficult to read. |
| A SQLite database | Fast queries. | A pull request cannot show a readable diff. |
| The provider id in the key | Two entries with equal values are different. | A new name makes recordings stale for no reason. |
| Only the key and the reply in the file | Smaller files. | `check` cannot show why a recording is stale. |

## Consequences

Good:

- For a stale recording, `check` shows the changed fields with the old and the new values.
- A new provider id, a new gate, or a checkout with the line end CRLF does not make a recording stale.
- The fixed examples show an accidental change of the hash rules.

Bad:

- A change of the hash rules makes all recordings stale. Then each user needs one full live run.
- A recording contains the prompt and the reply as plain text. See
  [Privacy](../how-it-works.md#privacy).
- A recording has no signature. See
  [ADR-0006](ADR-0006-base-score-committed-file.md#the-risk-that-we-accept).
- Rule 11 can make a recording stale when the reply cannot change. The cost is one live run.

## State on 2026-12-20

- **The key material has one more field, `object_params`.** We added it on 2026-12-17. Canonical JSON sorts the
  keys of each object, so a new key order gave the same hash. But a model can follow this order. The docs of
  OpenAI say that structured outputs keep the order of the schema properties [5]. The new field contains the
  order for each param that contains an object. `key_version` is still 1, because there was no release.
- This field has a cost: a new key order in a param such as `metadata` also makes a recording stale.
- Since 2026-12-17, evalpin also normalizes `model` and `params` before it sends them. Before that date, it did
  this only for the messages.
- The integer rule means that `1` and `1.0` give the same key. evalpin sends `1` for both.
- Added on 2026-12-27: CI tests the fixed examples on Linux, macOS ([#46](https://github.com/evalpin/evalpin/issues/46)),
  and Windows ([#73](https://github.com/evalpin/evalpin/issues/73)). The hashes are equal.
- The first text also had a file for the reply of a model that grades. Added on 2026-12-27: this file came with the
  grader `llm-rubric` ([#60](https://github.com/evalpin/evalpin/issues/60)). Its name is
  `<case id>.<grader id>.json`, and its key material has the `kind` `grading`. The keys of the other recordings did
  not change, so `key_version` is still 1.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | By default, vcrpy compares the method, scheme, host, port, path, and query. It does not compare the body. | <https://vcrpy.readthedocs.io/en/latest/configuration.html> | 2026-12-13 |
| 2 | llm-replay uses a hash of the method, the URL, and the JSON body. | <https://github.com/acus9345/llm-replay> | 2026-12-13 |
| 3 | promptecho uses a normalized fingerprint of the fields that decide the reply. | <https://github.com/shwetank/promptecho> | 2026-12-13 |
| 4 | llm-cassette uses a SHA-256 fingerprint of the request. | <https://github.com/gangjig/llm-cassette> | 2026-12-13 |
| 5 | Structured outputs keep the order of the properties in the schema. | <https://developers.openai.com/api/docs/guides/structured-outputs.md> | 2026-12-17 |
