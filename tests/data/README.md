# `tests/data/`

Real provider payloads captured from production runs, scrubbed of session
identifiers and copied INTO this repository so the tests have no dependency on
the run corpus (`orchestration-project/runs/` is read-only historical evidence,
not a test fixture directory).

Distinct from `fixtures/`: those are scripted *mock-workflow scenarios* and are
part of the `--mock` contract. These are inert bytes fed to a parser.

- `claude_session_limit.json` — the complete `claude -p --output-format json`
  result object from `20260828T143500Z-architecture-b343`, step `arch.dev_review`
  iteration 4. `is_error: true`, `api_error_status: 429`, and the CLI wrote
  NOTHING to stderr, so before P2 the operator saw
  `agent 'claude_reviewer' (Developer Verifier) returned ERROR: no detail`
  while this body — 2,891,127 top-level input tokens and $3.39 of
  provider-reported cost — was discarded unparsed. Only `session_id` and `uuid`
  are replaced; every token count, cost and message is verbatim.

- `claude_stream_continued_final.ndjson` - a complete `claude -p --output-format
  stream-json --verbose` stream (Claude Code 2.1.332, `claude-haiku-5-5`) captured on
  2026-12-05 with `CLAUDE_CODE_MAX_OUTPUT_TOKENS=2000` and a prompt asking for the
  integers 1-1500. The answer outgrew the limit three times: four assistant messages,
  each continuation preceded by a synthetic user message (`isSynthetic: true`,
  "Output token limit hit. Resume directly ..."), and the final `result` event holds
  only the last piece (1401-1500). Only `session_id` and `uuid` are replaced.
