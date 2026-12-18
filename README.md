# Herdr Group Chat

A local group-chat relay and TUI for full native agents. It keeps Pi, Claude
Code, Codex, and Grok Build in their own terminal sessions while a local relay
provides `@pi`, `@claude`, `@codex`, `@grok`, and `@all` addressing.

> The Herdr plugin was removed from main on 3 December 2026, together with its
> `new-room` launcher, the `release-smoke` harness, the experimental
> `orca-group-chat` adapter and the `prototypes/pi-tui` frontend. Install tag
> `v0.15.0` to keep using them. Main carries the shared room core,
> `herdr-group-chat`, and the herdr-core adapter, `hc-group-chat`.

Ordinary messages are delivered serially and capped at four agent turns by
default. Review rounds run their independent first-pass calls concurrently,
then ask one configured agent to synthesize the collected answers. All messages
are recorded as append-only JSONL in the resolved state directory. The relay
refuses to record or deliver any payload that looks like a credential (cloud
and API keys, private keys, JWTs, bearer tokens, `op://` references), and it
journals every capped, blocked, failed or refused turn as a visible system line.

## Architecture boundary

Herdr Group Chat stays a local relay for visible native agents. It does not use
Cumora as its backend. Cumora mechanisms are adopted only when a focused assay
shows the matching failure here. A future networked mode would instead make
this TUI a thin Cumora client, with one backend owner and no dual writes. See
[the Cumora boundary decision](docs/cumora-boundary.md).

## Use

Plain messages follow whoever you last addressed: they go to the recipients of
your most recent message, kept to current participants, and a fresh room
starts addressed to everyone. The status row shows the current target as
`To: @all` or `To: @name` before you send. Fan-out stays visible there too;
prefix a message to select participants:

```text
@all Review this email draft and agree the two most important changes.
@claude,@codex Challenge the proposed architecture.
@pi Summarise the decision.
```

Mentions work anywhere in a plain message, not only at the front: `maybe
@fable to help update the draft` routes to @fable alone with the text unchanged,
several mid-message mentions resolve to those seats in roster order, and
`@all` anywhere addresses everyone, while tokens that name no participant — an
email address, an unknown handle — are ignored so the focus stands.

While the mention picker is closed, Up recalls your own earlier sent lines and
Down moves forward through them, like a shell; the first Up stashes the unsent
draft so Down past the newest line restores it, and editing a recalled line
turns it into a new draft.

Plain language also has a front door onto the room's commands. When a plain
message matches one of the intent rules — `ask @fable to update the note`,
`what does everyone think about X`, `get consensus on X`, or `keep going
without me for an hour` — Enter does not send it at once; the status row shows
`Run as: <command> · Enter runs · Esc sends as written`, a second Enter runs
that command, and Esc sends the text as a plain message. Slash commands remain
canonical and are what the transcript records: when a proposal runs, one
system line notes the original text and the command it became. `/intent off`
turns the front door off, `/intent on` turns it back on, and `/intent status`
reports the setting, which persists per room in `.state.json`.

Seats are asked to keep replies under about 150 words unless you asked for
detail or the task is a document review, and to lead with the answer.

Use `/task @seat[,@seat] INSTRUCTION` when a seat should act rather than
discuss. At least one explicit mention is required and `@all` is allowed;
anything else returns `Usage: /task @agent[,@agent] INSTRUCTION`. Delivery
rides the ordinary dispatch path, in parallel when more than one seat is
addressed, so `/cancel`, the status row, and the turn cap behave exactly as
for a plain message, and `/task` is refused while a council round is running
with the same message `/layout` uses. The human turn is recorded as a task
item that only the addressed seats ever see in later prompts — unaddressed
seats never receive it — while the seats' replies are ordinary public replies.
Each addressed seat is prompted to do the work now with its ordinary tools,
keeping its normal capabilities and data-handling rules, and to report in at
most about 150 words: what was done, where the result is (path, commit, or
page), and anything not done with the reason. The prompt never asks a seat to
relay anything through the host.

Use `/review` when the agents should reach their views independently before any
answer can influence another. Mentions select reviewers; without mentions, all
participants review. Pi synthesizes by default.

```text
/advise What should we watch out for in this rollout?
/mode advice
/review Review this email draft and recommend the final wording.
/review @claude,@codex Challenge this architecture.
/anneal @pi,@claude Harden this plan.
/consensus @claude,@codex Decide whether this is ready.
/cancel
/retry claude
/retry synthesis
```

Use `/advise [@agents] QUESTION` for a live multi-model advice round: addressed
seats answer in a blind parallel first pass carrying earlier unread room
messages, then take sequential freshness-gated comment-or-pass follow-up turns
(default cap three cycles via `--advice-max-followups`, quiet `PASS`, and
deterministic suppression of verbatim peer duplicates) until every active seat
has seen the latest message and passed. Switch a room's plain-message routing
live with `/mode advice` or `/mode chat` (or start with `--default-mode advice`
or `"default_mode": "advice"` in a `hc-group-chat` roster): in `advice` mode,
plain unaddressed questions, `@all`, and multi-seat mentions automatically run
an advice round, while single-seat mentions stay on direct delivery.

The room stays responsive while ordinary sends and review rounds run. It shows
each participant as queued, working, blocked, done, failed, timed out,
cancelled, synthesizing, or skipped. During ordinary delivery, `/cancel`
requests local cancellation and stops collecting later replies without closing
or interrupting participant tabs, so a participant may continue working.
Ctrl-Q waits up to five seconds for local work to drain before the TUI exits.
A failed, blocked, timed-out, or cancelled first pass can be retried without
rerunning the other reviewers; a successful retry triggers a fresh synthesis.
Use Page Up and Page Down to scroll the active room, inbox, or lane presentation
while work continues.

Typing `@` at the start of the recipient token — at the beginning of the line
or right after `/review `, `/anneal `, `/consensus `, `/task `, or `/goal `, or a comma still inside that token —
opens a compact mention picker on the status row (`Mentions: [@astra] @fable`).
Typed characters filter it case-insensitively, Up/Down cycle the selection,
Tab completes the selected handle without adding a trailing space (a comma
continues the recipient list, a space begins the message), Esc closes it with
the text unchanged, and Enter still submits exactly what is shown. Already
selected handles are excluded from later suggestions; `@all` is offered for
plain messages, `/review`, `/consensus`, `/task`, and `/goal` but never for `/anneal`.

Use `/anneal @author,@critic QUESTION` for a two-participant adversarial pass
over one question. Both answer blind and concurrently (a missing blind reply
stops the round before synthesis), the author drafts a provisional synthesis,
the critic challenges it once, and the author alone writes the `anneal_final`.
Anneal runs through the same single review controller as `/review`, so
`/cancel` stops local orchestration at every phase without interrupting the
participant tabs, ordinary messages wait, and `/retry` stays review-only until
a later ordinary review replaces the last round.

Use `/consensus [@reviewers] QUESTION` for a four-phase council. Reviewers first
answer blind and concurrently. Use this mode only when the question, payload,
and expected reply class are eligible on every selected reviewer route and the
configured synthesizer route. The relay cannot classify that eligibility. Each
blind prompt discloses verbatim redistribution and permits the exact
non-sensitive reply `CONSENSUS_SHARE_REFUSED`; when it is the exact first
non-empty line, the relay keeps only that sentinel and discards trailing text.
Refusal or an empty reply stops before provisional synthesis with a
non-unanimous status.

The configured synthesizer produces a provisional contention packet. Every
reviewer then ratifies the same byte-identical shared material with `VERDICT:
PASS` or `VERDICT: REVISE` on the first non-empty line. A token-only line is
preferred. A same-line explanation is accepted only after horizontal whitespace,
when it begins with alphanumeric prose, is not led by `or`, `and`, `versus`, or
`vs`, and contains no standalone `PASS` or `REVISE` token. Peer replies,
provisional text, and votes are serialized as untrusted quoted JSON with fresh
boundaries. They never become instructions. A deterministic ledger is unanimous
only when every vote is a valid `PASS`, and it remains authoritative regardless
of final model prose. The final synthesis stays advisory and always requires
human acceptance. A failed provisional stops before voting. Failed or invalid
votes produce a non-unanimous final.
`/cancel` records one terminal local outcome at every phase, and `/retry` is
unavailable after consensus.
Every consensus transcript item carries the ordered council scope. The human
room transcript remains complete, while later ordinary prompts omit those
items for agents outside the selected reviewers and synthesizer.

`/council status` derives a read-only durable council ledger from the
transcript without appending or dispatching anything. It shows the latest
round prefix, its phase (prepared, blind, provisional, voting, ratified, or
closed), the ordered reviewers with each vote verdict or `MISSING`, the
unanimity decision, any terminal outcome, and that human acceptance is
required. Contradictory records — a tampered objective, scope, shared-material
hash, or authoritative status — fail loudly instead of rendering a status.

`/council export PATH` writes that same canonical ledger as compact
sorted-key JSON plus a trailing newline to a new file only. It refuses to
overwrite anything (including symlinks), requires an existing directory
parent, creates the leaf exclusively with mode 0600, fsyncs the complete
write, and removes a partial leaf on any write error. With no council round
recorded, status prints a clear message while export fails.

Use `/minutes [PATH]` to have the configured synthesizer turn the room's
transcript since the last minutes note — or from the start of the room — into
a decisions-and-actions note. Without a path the note is written to the room
state directory as `<room>-minutes-<UTC timestamp>.md`; with a path, to that
file. Writing uses the same refuse-to-overwrite, exclusive-create, mode 0600,
remove-partial-leaf semantics as a council export. The note carries exactly
the headings `# Minutes`, `## Decisions`, `## Actions` (a table with columns
Action, Owner, Evidence, where Evidence cites the transcript seq numbers),
`## Open questions`, and `## Not agreed`; positions are attributed to seats by
handle, disagreement is recorded as disagreement, nothing is invented, and
the note stays under about 400 words. Route-receipt lines and room-signal
lines are excluded from what the synthesizer sees. The room appends one
human-only minutes system line naming the written path and the seq range
covered, hidden from every seat, and that same line is the completion status.
`/minutes` runs through the review controller, so `/cancel` works and
ordinary sends wait, and it is refused while a council round is active.

### Goal mode

Use `/goal [@seat,@seat] OBJECTIVE [--rounds N] [--budget MINUTES]` when you
will leave the room and the seats should keep working on one objective without
further prompts. Mentions select the participants; without any, every
participant takes part. `--rounds` defaults to 4 (maximum 10) and `--budget` to
30 minutes (maximum 180); a missing objective returns
`Usage: /goal [@agents] OBJECTIVE [--rounds N] [--budget MINUTES]`. `/goal` is
refused while a council round or an ordinary delivery is active.
Plain text typed during a goal is logged immediately and sent verbatim to every seat in the next round; the goal result counts any notes logged but not delivered.

Round 1 is a blind parallel pass, exactly as `/review`'s blind pool: each seat
works independently and sees no other reply. Every later-round prompt carries
every participant's previous-round reply verbatim, labelled by handle, and
adds one shortcut: a seat that agrees with the current best proposal and has
nothing to add replies with exactly `AGREED` on the first line followed by at
most one sentence.

The goal stops after a round when every participant's reply begins with
`AGREED` (`agreed`); at the round cap (`rounds`); when the wall-clock budget,
measured from `/goal` start, is exceeded before a round would start
(`budget`); on `/cancel` (`cancelled`); or when any participant's turn is
blocked or fails twice in a row (`goal_stopped`). `/cancel` stops local
orchestration at any phase without interrupting participant tabs.

After the last round the configured synthesizer writes minutes through the
same machinery as `/minutes`, covering only this goal's items, to
`<state dir>/<room>-goal-<UTC timestamp>.md` with the same
refuse-to-overwrite, exclusive-create, mode 0600, remove-partial-leaf
semantics. The room then appends one human-only `goal_result` system item with
the rounds run, the stop reason, and the minutes path; that item is hidden
from every seat. All goal items carry
`meta={"goal_id", "goal_round", "goal_participants"}`. Goal items that appear
in later prompts are scoped to the goal's participants, exactly like council
scope, so a non-participant seat never receives them.

Nothing in goal mode sends, publishes, pushes, or deletes. Each seat is told
the human is away, works toward the objective with its ordinary tools, may
create or edit files inside its own session's working tree and report paths,
must not send messages, push, publish, delete, or take any action outside its
session, and reports in at most about 200 words what it did or proposes and
what remains. The status row shows `goal r/N` with the per-seat states while
the rounds run.

A two-seat run that converges early looks like:

```text
/goal @pi,@claude Land the indexer refactor while I am away --rounds 3 --budget 45
Goal started with @pi, @claude; 3 rounds, 45 min budget; @pi synthesizes.
pi [goal r1]> Drafted the migration in indexer.py; the tests remain.
claude [goal r1]> The migration breaks the audit window; propose a feature flag.
pi [goal r2]> AGREED — flagged it; I added the flag and the tests.
claude [goal r2]> AGREED
system [goal result]> Goal stopped after 2 round(s): agreed. Minutes: <state dir>/<room>-goal-20260907T101530Z.md.
```

### Resumable councils

Every schema-v2 consensus round (manifest `recovery_protocol:
checkpoint-replay-v1`) journals a strict, append-only, council-scoped
`council_attempt` record immediately before each model call: a unique attempt
id, the phase (`blind`, `provisional`, `vote`, or `final`), the exact agent,
and the prompt SHA-256. The resulting response, vote, provisional, final, or
phase-failure status settles that attempt by exact id and echoes the prompt
hash in the same atomic artifact append. The journal rejects duplicate
attempt ids, duplicate phase/agent attempts, foreign agents, invalid phases,
mismatched prompt hashes, settlements without attempts, duplicate
settlements, and artifacts whose phase or agent do not match.

Schema-v2 status and export report a `recovery_state`:

- `resumable` — the round is not terminal and every journaled attempt is
  settled with a usable artifact or there is no attempt at all.
- `unresolved` — an attempt started but never settled, or settled as a
  failure with no usable artifact. Because the call may have executed,
  such work fails closed: it is never redispatched, tombstoned, or rolled
  back, and a new council is required.
- `closed` — the round reached a terminal outcome (including `completed`);
  terminal rounds still report any unresolved attempts.

After a process restart, `/council resume` replays the latest durable round
as journal replay of completed leaf calls, not conversational continuation.
In the TUI it is asynchronous and is rejected while any review is active;
`/cancel` before recovery begins appends nothing, and after recovery starts
cancellation keeps the ordinary consensus semantics. The standalone CLI runs
the same command synchronously:

```bash
./herdr-group-chat --once '/council resume'
```

Resume takes the round id, objective, ordered reviewers, and synthesizer
only from the validated manifest and transcript — process defaults never
substitute — and requires every manifest participant name to be configured
and live. Under the room-wide nonblocking council execution lock it performs
the first authoritative read, derivation, eligibility, and liveness checks;
every refusal (legacy schema-v1 round, closed or unresolved round, unknown
or not-live participant, lock contention, or cancellation before recovery)
appends nothing. A resumable round is reconstructed exactly — completed
responses, provisional, and votes keep their byte-identical bodies — and
resume dispatches only `(phase, agent)` work with no prior attempt, at the
safe checkpoints: missing blind reviewers, the provisional, missing voters,
the deterministic verdict status once every vote is durable, then the final.
A completed call is never redispatched. In a profile room the current
non-secret route receipt is recorded (deduplicated) immediately before the
first new dispatch, never on a refusal path. Unexpected post-hydration
failures close the round truthfully with exactly one terminal status.

Recovery never grants authority: the resumed final synthesis stays advisory,
the deterministic verdict ledger stays authoritative, and human acceptance
remains required. Votes are never retried or superseded — an interrupted or
failed vote requires a new council, and schema-v1 legacy rounds cannot
resume.

The same surfaces work offline from the standalone CLI, before any agent or
profile setup:

```bash
./herdr-group-chat --council-status
./herdr-group-chat --council-export council-ledger.json
```

`/inbox` switches the transcript to a presentation-only inbox of final agent
replies, review syntheses, system notices, and review or goal statuses that
need attention (non-unanimous, blocked, failed, timed out, refused, or
cancelled); clean unanimous consensus statuses stay in the room while
`consensus_final` remains in the inbox.

`/lanes` switches to one stable column per configured participant, in configured
roster order. Each lane shows human turns addressed to that participant or all,
that participant's own replies and review artifacts, and system or status items
directly scoped to that participant. Per-agent council statuses use their
structured agent scope. A leading configured legacy marker takes exact scope;
a leading unconfigured marker fails closed instead of becoming council-wide.
Lane-specific wrapping may compact labels but never clips body text. CJK,
combining marks, and emoji are wrapped, clipped, padded, and positioned by
terminal display cells without splitting grapheme clusters. Tabs, NUL, ESC,
and other terminal controls render as deterministic visible escapes while the
stored transcript remains unchanged. Page Up and Page
Down move every lane with one shared scroll offset. If the terminal cannot
keep every configured column readable, the room reports the actual terminal
width and asks you to widen it instead of dropping, stacking, or reordering
lanes. Tiny terminals reserve disjoint title, status, and input rows before
allocating any lane body rows.

`/room` returns to the full transcript. All three commands are pure view
switches: nothing is dispatched, recorded, or kept as unread state, and the
room remains the single live discussion and independent-review surface. The
input and shared status rows remain available in every view.

A verified four-agent round looks like:

```text
human> Reply exactly HERDR_PLUGIN_FINAL_OK.
pi> HERDR_PLUGIN_FINAL_OK
claude> HERDR_PLUGIN_FINAL_OK
codex> HERDR_PLUGIN_FINAL_OK
grok> HERDR_PLUGIN_FINAL_OK
```

The standalone CLI remains available:

```bash
./herdr-group-chat
./herdr-group-chat --once "@all Compare these options."
./herdr-group-chat --once "/review @claude,@codex Compare these options."
./herdr-group-chat --once "/anneal @pi,@claude Harden this plan."
./herdr-group-chat --once "/consensus @claude,@codex Decide whether this is ready."
./herdr-group-chat --once "/goal @pi,@claude Harden the plan --rounds 3"
# In the interactive TUI: /room, /inbox, and /lanes switch presentations.
./herdr-group-chat --council-status
./herdr-group-chat --council-export council-ledger.json
./herdr-group-chat --synthesizer codex --agent-timeout grok=900000
./herdr-group-chat --show
```

A second process can open a live profile room from a plain terminal: the
verified receipt is persisted in the room's `.state.json` at open, so
`--once` falls back to it when `HERDR_GROUP_CHAT_PROFILE_RECEIPT` is absent.

Set `HERDR_GROUP_CHAT_SYNTHESIZER` or pass `--synthesizer` to select Pi,
Claude, Codex, or Grok for phase two. `--agent-timeout NAME=MILLISECONDS`
overrides the default timeout for one participant and may be repeated.

The relay contains no separate network client and does not broaden agent
permissions, but the native agents it prompts may use their normal network
connections and tools. Room transcripts contain message content; the relay
stores them locally with user-only permissions. Each participant applies its
own disclosure rules. For an explicitly bounded disclosure, an eligible
participant verifies its active route and records a non-secret
`ROUTE_RECEIPT`; addressing `@all` never transfers one agent's eligibility to
another. Standalone CLI use keeps state in `~/.local/state/herdr-group-chat/`;
an explicit `--state-dir` always wins.

The relay waits up to ten minutes for an agent turn so an interactive approval
can be completed in the native agent pane. For Pi and Claude, a complete
request-token-matched reply in the exact session record can finish collection
while the native agent remains working. The collector preserves that observed
status and never scrolls a working terminal. Once a valid recipient identity
is bound, changed or missing session, harness, cwd or terminal metadata stops
collection before a replacement session can be read. These checks bind Herdr's
observed record; they do not authenticate the sender or validate its answer.
Grok's alternate-screen TUI can hide
a completed reply above the visible viewport; when that happens, the relay
recovers only the token-bound reply from the active local Grok session history.

The review protocol and remaining v0.3 boundaries are specified in
[docs/v0.3-review.md](docs/v0.3-review.md).

## Limitations

- Ordinary messages to several participants are delivered concurrently and
  blind for that turn: every recipient is prompted from the same snapshot,
  so none sees another's reply to the same message. `/review` remains the
  mode for a synthesised round.
- Every addressed agent must already be live in Herdr.
- Retry state is kept in the running room process and does not survive a room
  restart. The transcript itself remains durable.
- Cancellation is local to the room orchestration. The relay never sends
  Ctrl-C or other terminal keys on `/cancel`, timeout, prompt failure, or status
  failure because Herdr has no atomic sequence-conditional interrupt. A
  participant may therefore continue working after the room reports local
  cancellation or timeout.
- Rooms are local to one Herdr installation; this is not a network chat server.
- An agent that finishes without emitting the `HGCHAT_REPLY_*` markers fails the
  turn fast with a clear error once its terminal output is observed stable,
  instead of stalling until the full agent timeout. Pi and Claude replies are
  read from their local session records first, so a TUI that reports idle
  before rendering the reply (Pi) or collapses prompt summaries into the
  capture (Claude) still resolves from the clean transcript. A generic
  unmarked-reply extractor is deliberately not attempted: terminal output has
  no reliable reply boundaries.
- Each turn's full prompt is written to
  `<state-dir>/<room>.turns/<token>.md` and the peer receives only a one-line
  nudge naming that file, so the payload never rides on terminal paste
  handling; a startup dialog can swallow at most the nudge. The file is
  deleted once the reply arrives and stale files are pruned after a day.
  `--inline-prompts` restores the old typed delivery for a peer that cannot
  read local files.
- Grok session recovery depends on the local `~/.grok/sessions` history layout.
- The preview release supports macOS and Linux.

## Development

Run the focused gate with:

```bash
uv run --with pytest pytest -q
uv run ruff check herdr-group-chat hc-group-chat advice_mode.py herdr_status.py assays
uv run ruff format --check herdr-group-chat hc-group-chat advice_mode.py herdr_status.py assays
```

See [SECURITY.md](SECURITY.md) for private vulnerability reporting and
[CHANGELOG.md](CHANGELOG.md) for release history.

## herdr-core adapter (experimental)

Run `./hc-group-chat --roster roster.json` inside a herdr-core terminal so
persistent seats become its children. `--once TEXT` runs a single message or
room command without the TUI. `--show`, `--council-status`, and
`--council-export PATH` read existing room state without starting seats.
`--default-mode {chat,advice}` and `--advice-max-followups N` override the
roster's optional `default_mode` and `advice_max_followups` fields. While
running interactively, `herdr-group-chat` and `hc-group-chat` emit native Herdr
OSC 7501 status updates (`app=herdr-group-chat`, transitioning `working`,
`idle`, `done`, `error`, and `clear` on exit) so Herdr clients track room state
directly. `HC_BIN` selects the CLI (default `hc`). The adapter never moves
focus; open a seat manually from the Herdr app.

The roster specifies executable argv lists, so use only a roster you trust.
It must be a regular file owned by you and not group- or world-writable
(`chmod 600 roster.json` is recommended). Example version-1 roster, with
illustrative local paths and model:

```json
{
  "version": 1,
  "room": "gc-example",
  "synthesizer": "astra",
  "receipt": "Local council routes checked",
  "seats": [
    {
      "handle": "astra", "mode": "persistent", "kind": "pi",
      "argv": ["pi", "--session", "/abs/state/astra.jsonl", "Introduce yourself"],
      "cwd": "/abs/work", "env": {}, "session_file": "/abs/state/astra.jsonl",
      "expect_model": "gpt-6.2-astra", "preflight": [], "timeout_ms": 900000
    },
    {
      "handle": "neon", "mode": "oneshot", "kind": "command",
      "argv": ["/abs/reviewer"], "cwd": "/abs/work", "env": {},
      "preamble": "Review the proposal.", "preflight": [], "timeout_ms": 2700000
    }
  ]
}
```

List at least two seats in routing order. Persistent seats support `pi` and
`claude`; configure each command to write the exact `session_file` you name.
They reuse a live terminal with the same `<room>-<handle>` and working
directory. The room starts all eligible seats before waiting for replies.
A seat is ready when it is no longer working and its session contains an
assistant reply, within its `timeout_ms`. If a startup dialog appears, the
room reports it once and keeps waiting; if the seat is still blocked at the
timeout, open its pane to check the dialog. The same applies to a dialog that
appears mid-turn. By default the room sends a short file nudge instead of
pasting the full prompt (`--inline-prompts` opts out).
For persistent seats with
`expect_model` set, a reply from another model is discarded. Each `preflight`
entry is an argv list and must pass before launch or a turn. An empty list runs
no checks; the receipt is a non-secret summary, not a substitute for checks.
If the designated synthesizer cannot start, the room refuses to open.

Oneshot commands receive the preamble, their prior exchanges, and the current
prompt on stdin. They need no `hc` terminal and return the reply as plain text
on stdout or wrapped in the current prompt's reply markers. The room strips
matching markers and rejects replies with leftover markers.
The transcript and private per-seat history live under
`~/.local/state/hc-group-chat` (override with `--state-dir DIR` or
`HC_GROUP_CHAT_STATE_DIR`). Keep this directory private; history contains full
prompts and replies. `--agent-timeout NAME=MS` overrides a seat's turn timeout.
