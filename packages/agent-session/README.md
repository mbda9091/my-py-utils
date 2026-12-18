# agent-session

Replace `session-scan …` with `agent-session scan …` and `session_scan` imports
with `agent_session`. There is no compatibility alias. Upgrade the aggregate
installation in sync with scripts and skills that call the old command.

Check `command -v agent-session`, `agent-session scan --help` and
`agent-session usage --help` in the target environment. Update external callers
such as `summarize-sessions` before switching. A separate old tool installation
is not removed. To roll back, restore the previous package, aggregate installer,
lockfile and callers together, then resync that environment. Both versions read
the original sessions; no data migration or session rewrite is required.

`scan` finds local session files by working directory and message time. `usage`
reports model calls and DSH compactions separately. Both return a single JSON object.
Files without an independent record are ignored.

```bash
uv run agent-session scan --source codex --codex-home ~/.codex
uv run agent-session scan --source dsh --dsh-root ~/.dsh/sessions
uv run agent-session scan --directory ~/Code/project
uv run agent-session scan --directory ~/Code/a --directory ~/Code/b --exact-directory
uv run agent-session scan --since 2026-11-19 --until 2026-11-20
uv run agent-session scan --directory ~/Code/project --since 2026-11-19T10:00:00+08:00
uv run agent-session usage
uv run agent-session usage --source dsh --since 2026-11-19 --until 2026-11-19
uv run agent-session usage --source codex --directory ~/Code/project --since 2026-11-19T00:00:00Z
uv run agent-session usage --since 2026-11-19 --until 2026-11-20
```

No format flag is needed. Directory filters match the recorded working directory,
including descendants by default. Multiple directories use OR; directories and
time use AND. Paths are normalized lexically, without resolving cwd symlinks or
folding case; historical directories need not exist.

Date arguments use the system local timezone. `--since` includes its boundary;
`--until YYYY-MM-DD` includes the entire date, while a timezone-aware ISO 8601
`--until` is exclusive. Exact datetime arguments must include `Z` or an offset.
Either boundary may be omitted. Parsed UTC boundaries and local date offsets are
returned in `filters`, including any daylight-saving differences.

Both actions default to `--source all`. Use `--codex-home` to override
`CODEX_HOME` (default `~/.codex`), or `--dsh-root` to override `~/.dsh/sessions`.
Explicit roots must be existing directories. Put options after the action.

## Usage

Without a time range, `usage` reads the entire eligible history. With a range,
it looks for usage events, model outputs, inputs or DSH compaction summaries and
ends, then rereads matching or uncertain sessions and their in-scope copies from
the start. A message and its usage may fall on different days. Earlier events
still supply baselines and establish identity. Rereading prefixes can cost more I/O than a single full pass.

For the same window, `scan` can find an unanswered question but `usage.results`
will have no call for it. Check `efficiency.question_count` instead. Conversely,
a delayed usage event can appear without a matching `scan` message. To reconcile
a report, check `status` and `errors` first, then sum `known_output_tokens`
within **one** grouping (for example `models`, including null) and compare it
with `summary`. Do not add different groupings together.

- Codex: prefer `token_usage_record.payload.usage.output_tokens` by response ID
  within a session. Dual-written token counts check coverage, not extra calls.
  For count-only files, check each `last_token_usage` against the previous
  cumulative output and skip repeated snapshots. Discard pure rate-limit notices.
- DSH ordinary calls: use `data.usage.outputTokens` on appended model assistant
  messages. Skip inherited history, replacements and compactions. Deduplicate by
  sequence within a version, then compare time and usage across versions. Keep
  the longer matching sequence, or only the proven common prefix on divergence.

Schema version 1 `results` are ordered by UTC timestamp, source, session ID,
path and decoded line number. Each includes `kind`, `output_tokens` and `reason`.
The report omits titles, message bodies and tool arguments. Paths and session IDs
are local identifiers; redact them before sharing. One question can produce
several calls. Tool results do not count as outputs. This is not a billing ledger.

`sessions`, `sources` and `summary` give `known_count`, `unknown_count`,
`known_output_tokens` and `complete`. Missing amounts are `null`, not zero.
If `complete` is false, the sum is only a known subtotal. Check `errors` even
when `unknown_count` is zero: an unreadable file, ambiguous duplicate or missing
coverage need not identify a specific call. `warnings` do not invalidate totals.

For example, `agent-session usage --source codex` includes `output_distribution`
in each session, source and overall summary. Min, max, mean and nearest-rank
P50/P90/P95/P99 use `known_count` calls, including zeros. Inclusive buckets end
at 500, 1000, 2000, 4000, 8000 and infinity. With no known calls, counts are
zero and shares and statistics are null.

For a daily or project breakdown run `agent-session usage --since 2026-11-01`.
`projects` uses the exact normalized `cwd` (null for unknown); `dates` uses
`local_date` and lists observed `utc_offsets`, including DST changes. Session
counts use distinct source/session pairs with calls, so do not add daily counts.
`call_count` includes unknown outputs. Each group's `metrics` reports known and
unknown counts and `known_sum` (null if unavailable) for `input_tokens`,
`cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens` and `total_tokens`.
These are reported values, not additive components. Missing optional fields
do not change output completeness. Redact working directories before sharing.

`agent-session usage --since 2026-11-19` also counts in-window human questions
in `efficiency`, even without a reply. Scheduled and subagent inputs are
separate. Calls use their own timestamps; `turn_id` and `step` are nullable.
`turns` uses native boundaries, not text similarity. Incomplete, interrupted
and cross-window turns stay out of `averages`; each metric has its own sample
count. Unassigned calls remain in usage. `tool_call_count` counts model outputs
with at least one explicit tool call, not individual tools. Without evidence
`tool_call` is null. A small token count is not a measure of task quality.

`agent-session usage --source codex --since 2026-11-01` includes `models`
grouped by platform and recorded model, plus `model_coverage`. An explicit
record wins over a preceding same-turn Codex context or active DSH selection.
`model_source` gives that evidence. Unknown models are included as null, never
filled from current preferences. `cache_hit_rate` divides summed cache reads by
summed input on comparable calls only (`cache_sample_count`). DSH reports
separate input and cache pools; its rate is null, as is any zero denominator.
These are descriptive statistics, not a ranking of model quality.

`usage` exits 0 (`completed`) even for an empty match, 1 (`partial_failure`)
for gaps including a missing requested platform, or 2 (`unavailable`) if no
platform is accessible. Either Codex session directory suffices. Invalid options
exit 2 with stderr only. Interruption exits 130 and may produce no JSON.

### DSH compactions

```bash
uv run agent-session usage --source dsh --directory . --since 2026-12-01
```

`usage` adds a top-level `compactions` object for `--source dsh` and `--source all`
(the default). It contains only DSH data; `--source codex` omits it. Compactions
do not count as ordinary calls, questions or turns. Check `compactions.complete`
and `diagnostics` for coverage gaps, and each metric's `known_count` and
`unknown_count` before comparing distributions.

`compactions.results` has one row per session and compaction ID. The summary
timestamp determines the window, or the end timestamp if no summary exists.
`summary.summary_count` counts generated summaries even if the end reports an
error or is missing. The `normal`, `failed` and `unknown` end counts instead
partition `record_count`. An end alone contributes no summary metrics; a start
alone creates no row. Normal completion does not prove that history was replaced.
`models` groups by summary provider and model; `sessions` gives per-session counts.

`results[].agent_preset` uses the selection at the summary (at the end only if
there is no summary). Selections before the query window and in inherited
history override the creation header. Missing or conflicting IDs group under
`null`; a preset ID does not identify a particular configuration revision.
`compactions.presets[]` reports counts, token distributions and `tuning.budgets`
per preset. Its `tuning.intervals` includes only adjacent summaries in the same
uninterrupted, known preset, even if a session later switches back. Session
counts can overlap. Overall intervals and the DSH-wide cost ratio are unchanged.

`shadowed_tokens` estimates history covered, not input size or net savings.
In `request_usage`, **`effective_input_tokens = total_tokens - output_tokens`**
includes cache reads and writes. For example, 43,947 total minus 3,159 output
gives 40,788 input, even when `input_tokens` reports only 3 uncached tokens.
Subtract per request before computing percentiles. Missing or invalid operands
or a total below output give `null`. Do not add cache or reasoning again; output
is not a count of tokens retained in the summary text.

Use `compactions.tuning` to compare similar workloads before and after one change:

- `budgets`: compare P95 `output_budget_utilization` (output divided by the
  recorded summary `maxTokens`) within the same provider, model and cap. Values
  above 1 are flagged and excluded from this distribution.
- `intervals`: compare ordinary calls and elapsed milliseconds between adjacent
  in-window summaries in one session. Elapsed time includes idle time. Short
  intervals alone do not identify an automatic trigger or actual retention.
- `overhead.compaction_token_cost_ratio`: summary tokens divided by summary plus
  ordinary request tokens, using **total** tokens across all matching DSH sessions,
  including those without summaries. Unknown costs (including end-only rows),
  coverage gaps or a zero denominator give `null`. This is not a price ratio.

For DSH 0.3.0-rc.3's basic policy, let `M = contextWindow - ordinary output cap`.
The automatic threshold is `floor(min(contextWindow × thresholdRatio, M - headroomTokens))`;
the retention budget is `retainTokens` or `floor(M × retainRatio)`. With a 272,000
window, 32,000 ordinary cap, 65,536 headroom and ratios 0.8 and 0.16, these are
174,464 and 38,400. Lowering 0.8 to 0.75 alone leaves that threshold unchanged.
These are configuration examples, not recovered historical settings. The report
does not infer triggers, compression ratios or context freed.

## Scan

Without time conditions, only headers and necessary index metadata are read.
With time conditions, directory exclusions happen first; remaining files are
scanned lazily for an actual user/assistant message in the interval. File mtime
and index update time do not pre-exclude old messages in a long-running session.
The first matching message in **file order** stops the scan; results include its
time, decoded JSONL line number and available ordinal/seq, not a full count or
transcript. A file with incomplete time information is reported as indeterminate,
not a confirmed non-match; a valid hit can still be returned with errors.

Output contains `results`, effective `filters`, `summary`, `warnings` and `errors`.
No matches still returns JSON with an empty results array. Unknown cwd is excluded
only by directory queries. The summary separates metadata-only reads, body scans,
early stops, directory exclusions and incomplete time scans; incomplete files can
also have valid matches, so those counts overlap. Metadata-only results sort by
last update time; time matches sort by the first encountered hit, descending, then
by source and absolute path. Message content is never included.

Codex files under `sessions/` and `archived_sessions/` are included, even without
an index row. Index rows without files are ignored. DSH filenames and headers
must agree on version 0, 3 or 4; both `.jsonl` and `.jsonl.zstd` are supported.
DSH's persistence backend defaults to Zstandard and also supports explicitly
configured uncompressed storage. This reader does not change either setting.

Codex index queries run against a private temporary copy of the database and its
WAL/rollback journal, so SQLite cannot create or update sidecars in the source
directory. Copies are bounded to the observed sizes and removed after use. A
source change during copying reports an index error and preserves file-header
metadata. This adds temporary disk I/O proportional to the index and its journals.

## Python API and reader limits

The Python API keeps discovery separate from message reading. For repeatable
reads use `agent_session.scan.service.open_session(session)`: it bounds each
pass to the file size observed during discovery and checks the file identity.
`scan(found, filters)` in that module matches dialogue. Its internal
`usage_evidence` strategy instead looks for usage events or assistant outputs.
`usage` uses `requests`, which adds user inputs and separately flags DSH
compaction candidates.
`batch.candidates()` retains uncertain matches and related versions of a
session. This is not a CLI flag; normal scans still match dialogue only.

```python
from pathlib import Path
from agent_session.discovery import discover
from agent_session.scan.messages import iter_messages
from agent_session.reader import SessionReader

found = discover(codex_home=Path("~/.codex").expanduser())
for session in found.files:
    with SessionReader(session.header.path, session.header.source) as reader:
        for message in iter_messages(reader):
            # Consume only as far as needed; no dialogue text is returned.
            print(message.timestamp, message.line_number)
            break
        # Errors encountered so far remain visible even if an iteration stops early.
        print(reader.errors)
```

Message adapters:

- Codex: native user/agent message events and completed `UserMessage` /
  `AgentMessage` items. Legacy `response_item/message` records are accepted;
  paginated response items are excluded as context/projection mirrors, as are
  records with retained-source or replay markers. Top-level `timestamp` is used.
- DSH 0/3/4: appended `user/message` with source `user`, or appended
  `assistant/message` with source `model`. Configuration, tools, context sources,
  replacements and packed streaming deltas do not themselves count as dialogue.
  Source-attributed `runtime-context`, `time-context` and `tool-jobs` user-role
  records are context injections, not human messages.
  Scheduled deliveries, approval-policy notices, workflow context and Codex
  subagent placeholder notices are also excluded by their explicit source kinds.
  Message events use millisecond `time`. Model `replayState` is provider state,
  not an inherited-history flag, and does not suppress a model's live message.
- Legacy `seedLength` excludes inherited sequence numbers. `isSeeded` without a
  numeric cut requires a complete streaming boundary prepass to locate the last
  inherited `session/end-seed`, then a second lazy pass on the same bounded source.
  This prepass happens only when messages are requested. A missing or unreadable
  boundary yields errors rather than attributing inherited dialogue to the child.

Unknown message origins and missing/invalid message times are reported, never
replaced with file modification times. Events are yielded in file order, which
need not be chronological. Header limit: 1 MiB; message-row limit: 16 MiB.
Reads are bounded to the source's opening size, with constant-sized decoder
buffers. Fully consumed compressed streams check frame boundaries as well as
decoder errors; early termination does not validate unvisited tails.

The reader does not guarantee historical send times, complete transcripts,
cross-file snapshots or successful Codex resume. It does not reconstruct
historical packed deltas or expand history from a different file. Errors are
structured and contain locations, not dialogue content.

`scan` exits 0 on completion (including no matches), 1 on partial failure,
2 for invalid arguments/source and 130 on interruption. A missing default
platform is only a warning if another root is available. `--help` and argument
errors do not inspect session data.
