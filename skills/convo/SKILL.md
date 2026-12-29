---
name: convo-history
description: "Read past agent conversation history across harnesses (Claude Code, Codex CLI, Gemini CLI, Qwen Code, Pi, DeepSeek Harness) via the `convo` CLI. Use when the user asks to recall, print, search, or summarize earlier sessions — 'what did we discuss', 'print the last N messages', 'find where we talked about X', 'what did I ask you yesterday', 'what did the user say about X', 'pull up that earlier conversation', 'read our history', 'what was the conclusion in the other session'. The signature view is the clean transcript: each user prompt paired with only the agent's FINAL reply before the next prompt, tool-call noise stripped. Works cross-harness so you can read Codex/Gemini/Qwen/Pi/dsh logs from Claude and vice-versa. Triggers: 'last N messages', 'our conversation', 'previous session', 'what did we say', 'search my sessions', 'recall what I asked', 'read the transcript'."
---

# convo — cross-harness conversation history

`convo` reads your own (and sibling agents') session transcripts off disk and prints them
as a clean human/agent-readable transcript. It is the right tool whenever the user wants to
**look back at what was actually said** in this or another session — across Claude Code,
Codex CLI, Gemini CLI, Qwen Code, Pi, and the DeepSeek Harness (dsh).

The legacy `list`, `show`, and `grep` commands are direct/raw readers, not a memory
store. Use them for the *current* live turn and recent source logs. The additive local
ledger commands below retain normalized user and assistant text after an explicit sync;
that snapshot deliberately excludes tool payloads, hidden reasoning, and system text.

## The one thing to understand

The default view (`--mode final`) is the **clean transcript**: for each real user prompt it
shows that prompt plus **only the agent's last text reply** before the next user prompt —
tool calls, tool results, thinking blocks, and system/meta injections are stripped. This is
almost always what someone means by "print our last N messages" or "what did we say". Reach
for `--mode text` (all agent text) or `--mode full` (everything incl. tools) only when asked.

## Commands

```
convo list                     # recent sessions in the CURRENT project, all harnesses
convo list --all-projects --since 3d
convo show                     # clean transcript of the most recent session here
convo show -n 20               # just the last 20 exchanges (user + agent's final reply)
convo show <id-or-path>        # a specific session (id substring or file path)
convo show <id> --mode full    # debug view with tool calls/results/thinking
convo show <id> --json         # structured exchanges for programmatic use
convo grep 'god files'         # search turn text across sessions in this project
convo grep 'X' --all-projects --since 30d
convo grep 'X' --include-subagents      # also search Task-tool subagent transcripts
convo grep 'X' --from-user --all-projects --since 60d   # only what a PERSON wrote about X
convo show <id> --from-user             # only what a person wrote in one session
convo list --from-user                  # sessions a person wrote in
convo sync                     # incrementally persist normalized text from all sources
convo find 'did we pick a colour for the shed?'   # the conversations a question is about
convo search 'SQLite ledger'   # messages that hold every word, best first
convo search 'X' --from-user --since 60d   # the same, only what a person wrote
convo status                   # source presence, retained rows, and parser health
```

**To find an earlier conversation, start with `convo find` and the whole question**, in the person's
own words. It ranks conversations that match any of the words, shows each once on one line, and needs
no keywords from you. Not in the first five? Ask again with the words likely used at the time (the
product name, the outcome) before you say "not found". If it returns the conversation that is asking,
add `--before 1h`. `convo search` needs every word in the same message: use it for an exact name.

Claude Code sessions are discovered under **every** `~/.claude*/projects` config dir on this
machine, plus `$CLAUDE_CONFIG_DIR` if it points somewhere else — not just the default
`~/.claude`. This matters because Claude Code itself only writes to whichever config dir is
active for a given invocation; a machine with more than one profile (or a temporarily
repointed `CLAUDE_CONFIG_DIR`) has real sessions split across roots, and all of them are in
scope by default.

`sync`, `status`, `find`, and `search` use `$CONVO_DATA_DIR` when set (useful for isolated
tests), otherwise `$XDG_DATA_HOME/minnows/convo`. `sync` is safe to repeat. A missing
raw log stays searchable from its retained normalized snapshot and is labeled as such;
search never claims it can reconstruct raw tool traces.

`sync` exits 0 after any recorded outcome, including `skipped`, `partial`, and
`pending`, and `live` sources. Exit 2 is reserved for an access, parser, transaction, or unsafe source-race
failure that prevented the ledger from recording a valid source status; `status` separates
those failures from partial coverage.

Claude, Codex, Qwen, and Pi JSONL sources are normalized in a bounded-memory streaming pass;
they are not limited by the former whole-source 64 MiB cap. Gemini and dsh remain whole-document
parsers (dsh may be zstd-compressed), so `CONVO_MAX_SOURCE_BYTES` (64 MiB by default) still applies to Gemini only. A
malformed complete JSONL row marks that source `partial` while retaining valid surrounding
messages. An unterminated final row is `pending` until its writer completes it. Qwen
`agent-fork-call_*.jsonl` files remain separate physical sources; their filenames never
establish ancestry or merge them with another session.

The streaming pass hashes the exact initial byte boundary as it reads. If that same file
only grows before the final stat check, `sync` records the safely parsed prefix as `live`
only after a second hash of that prefix proves it was not rewritten; it then retries on
the next run without exit 2. Stable sources need no second hash. A rewrite, replacement, or
truncation remains an unsafe race and is never promoted from a guessed prefix.

Streaming keeps individual JSONL rows and normalized assistant messages bounded. An unusually large
normalized assistant reply is retained in ordered chunks and marks the source `partial`; `sync --verbose`
shows the diagnostic. Progress is interactive-only; JSON reports observed corpus bytes separately from
source bytes parsed during this run and the rare live-prefix verification bytes.

The direct/raw readers (`list`/`show`/`grep`) apply the same tolerance to Claude, Codex,
and Qwen JSONL sources: an isolated malformed row (e.g. two interleaved writes torn
together on one line) is skipped, not fatal — parsing continues to EOF and recovered
messages are still printed on stdout. A `convo: partial session ...` line on stderr (and
`parse_error_count` in `list --json`) reports how many rows were unparseable and how many
messages were recovered, so the loss is visible rather than hidden. Only a genuinely
unreadable source (permissions, a truncation mid-write with no valid trailing row) is
skipped entirely, with a `corrupt/unreadable session skipped` message.

### Flags for direct/raw read commands (`list`, `show`, `grep`)
- `--harness claude|codex|gemini|qwen|pi|dsh|claude-agent|all` (aliases `cc,cx,gm,qw,ds,cca`; default
  **all**, which deliberately EXCLUDES `claude-agent` — see Subagent transcripts below).
- `--project SUBSTR` — filter by project/cwd. **Defaults to the current directory.**
- `--all-projects` — don't filter by cwd (use when the user means "any session anywhere").
  Mutually exclusive with `--project` — pass one or the other, never both (it errors).
- `--since 7d|24h|30m|2w|<ISO date>` — time window.
- `--json` — structured output (prefer this when you'll process the result rather than show it).
- `--no-color` — plain text.
- `grep --include-subagents` — also search Claude Code subagent (Task-tool) transcripts,
  labeled distinctly from their parent session.
- `--from-user` — only what a person wrote. See the next section.

### `--from-user`: what a person said

Logs file every message to an agent under "user": what a person typed, but also what another
agent sent, what a scheduled task or hook wrote, and job results. **Before you write "the user
said X", find X with `--from-user` and quote only a `[person]` result.** The filter works for
`list`, `show`, `grep`, and `search`. It gives each message one of four senders:

- **person** — the log has the marks of a person's message. Read the whole message before you quote
  it: people also paste an agent's sentence by hand and comment on it.
- **unsure** — shown, marked `[unsure]` with the reason. Do not quote it as the person. Say that
  you are not sure, or read the session around it.
- **agent**, **automation** — left out. The count is on stderr.

What to know when you read the result:

- When a program attached something to a person's message (a hook notice, a quoted reply, a file,
  a handoff from another session), only the person's words are searched and shown. The rest is in
  `attached` in `--json`. `--json` also has `sender` and `unsure_because`.
- An answer on a Claude Code question card is included, with the question beside it. `[picked]`
  marks an option that the person chose; the agent wrote those words. Do not quote them as the
  person's own.
- `grep` and `search` list the person's messages first, then the unsure ones. `grep` reads every
  session in the window, so `--limit` does not bound it. `--since` goes by the time of the message.
- Many messages are unsure when they are older than the app's own agent marks: an unmarked message
  proves nothing from before that time. `convo` finds that time in the logs.
- A script that types into a terminal leaves the same marks as a person. Text that reads like a
  status report is therefore unsure, and so is all terminal text from a session in a temporary
  folder, where scripts often start agents. A short scripted line can still pass as a person's. To
  name your own scripts, put regular expressions for their openings in
  `~/.config/minnows/convo-senders.json` (or `$CONVO_SENDER_RULES`):
  `{"automation": ["\\[nightly-build\\]"], "agent": ["\\[planner\\]"]}`. They match at the start
  of a message and apply at once, without a new sync.
- Run `convo sync` first when speed matters. `grep` and `list` take unchanged sessions from the
  ledger and read only the new part of a log that grew. Without a ledger they read all logs in the
  window. They never create or change the ledger.

### `show --mode`
- `final` (default): user prompt + agent's **last** text reply per exchange.
- `text`: user prompt + **all** agent text blocks (no tools).
- `full`: everything, including tool calls/results/thinking (debugging a past run).

### Subagent transcripts

A Task-tool subagent's transcript is a physically separate file:
`<slug>/<sessionId>/subagents/agent-<agentId>.jsonl`. It is registered as its own harness,
`claude-agent`, rather than merged into `claude`'s turns — a project can spawn far more
subagent transcripts than top-level sessions in a single day, so folding them into the
default `list`/`grep --harness all` would bury the "recent sessions" signal those commands
exist to give. They are never silently dropped, though: use `--harness claude-agent` (alias
`cca`) to list/show them directly, or `grep --include-subagents` to fold them into a text
search. Output always labels a subagent turn distinctly (`CCA` badge, `SUBAGENT [agentType]
description`, and `(subagent of <parent-id>)` on grep hits) — never as if it were part of
the parent thread. Subagent transcripts are **not yet** synced into the durable local ledger
(`sync`/`find`/`search`/`status`) — `status` discloses this explicitly; use the direct readers for
subagent content.

## How to answer common requests

- **"print the last 20 messages we exchanged"** → `convo show -n 20` (current session is the
  most recent one in this project). If the user is mid-session and wants *this* conversation,
  that's exactly it. Show the output; don't reconstruct from memory.
- **"what did we decide about X / where did we discuss X"** → `convo find '<the question>'`,
  then `convo show <id>` on the hit to read the surrounding exchange.
- **"read my Codex session from yesterday"** → `convo list --harness codex --since 1d` then
  `convo show <id> --harness codex`.
- **"read my Qwen session"** → `convo list --harness qwen --since 1d` then
  `convo show <id> --harness qwen`.
- **Summarize a long past session** → `convo show <id> --mode final --json` and summarize the
  JSON, or pipe the text form. Use `--json` if you'll process it (keeps output structured).
  If the user asks what was done, requests key events or epics, or emphasizes brevity, read
  [the action-summary workflow](references/action-summary.md) before answering.

## Output / context hygiene

Transcripts can be large. Prefer `-n` to bound exchanges, `grep` to locate before `show`,
and `--json` when you intend to process rather than display. When the user just wants to *see*
the history, print the plain text form directly.

## Known limitations (state these if relevant)

- **Compaction history**: compaction metadata can refer to earlier logical context. `convo`
  reads the physical source file and does **not** reconstruct that pre-compaction context, so
  very long histories may be partial. It does not assume compaction creates separate physical
  session files. The older `claude-export` tool traces Claude-only links if full history is essential.
- **Compressed logs**: a cold session may be stored as `<name>.jsonl.zst` (zstd, made by
  `session-log-zstd` in dotfiles) or `<name>.jsonl.zstd`. Every command reads either exactly
  like the `.jsonl` (a plain file wins over a compressed twin, so a session is never counted
  twice); the session id and the ledger's source path stay the `.jsonl` name, and
  `show <path>` accepts either. Reading a compressed log costs a streaming decompress
  (about 1 GB/s), so it is not slower to read.
  On Tim's machine a daily job compresses logs that have been idle for weeks.
- **Going on with a compressed session**: only this needs the plain file. In a terminal, `claude --resume`
  restores it by itself (`tokensmash-launch`/`claude-resumable`). T3 Code does not: write in such a thread and
  it goes on in a new session with the thread's messages, but without the old tool results. Run
  `session-log-zstd restore <session-id>` first, also when a resume says "No conversation found". Pinned and
  unsettled T3 threads are not compressed.
- **Gemini project tag**: Gemini chat files don't store the cwd, so their project shows as a
  hash, not a path. Filter Gemini sessions by `--all-projects` + `--since` or by id.
- **`+msg` count**: in `list`, a count like `133+msg` means the message count was capped
  during the fast header scan (huge rollout files); the full transcript is still read by `show`
  and `grep` — nothing is dropped there. `list` prints a one-line reminder of this whenever
  it shows a `+msg` entry.
- **`grep`/`list --limit` is a per-harness scan bound, not "search everything"**: if a
  harness has more candidate session files than `--limit` allows, `convo` retries uncapped
  ONCE for any harness that came back completely empty (so a real session buried behind a
  pile of newer non-session files is never silently invisible). If the retry still finds
  hits within the cap but more candidates existed, `grep` prints `scan bounded by --limit
  <n> per harness` to stderr — raise `--limit` or narrow with `--project`/`--since` for a
  scan you know covers every candidate.
- **Pi** (`@earendil-works/pi-coding-agent`): sessions are
  `<agentDir>/sessions/<cwd-slug>/<ISO-ts>_<uuid>.jsonl`. Discovery scans `~/.pi/agent`,
  `$PI_CODING_AGENT_DIR`, `~/applications/*/.pi/agent`, `~/code/*/.pi/agent`, plus any
  colon-separated agent or `sessions` dirs in `$CONVO_PI_ROOTS`. A path to a Pi file passed
  to `show` is detected by content (header row), so it works from any location. Pi stores a
  tree (`id`/`parentId`); `convo` reads file order and does not separate abandoned branches.
  `[telegram] ...` prompts stay user turns. A `compaction` row shows as a marker plus its
  summary in `--mode full` only. Pi `custom` rows (web-search results etc.) are ignored.
- **dsh** (DeepSeek Harness): sessions are
  `<$DSH_HOME or ~/.dsh>/sessions/<cwd-slug>/session-<uuid>/session.jsonl[.zstd]`. Only human
  `user/message` events (`source.kind == "user"`) are prompts; runtime-context and skill
  injections are skipped. **Verified on real data only for the header, user prompts and
  error turns** (the sole real session on this machine failed on a missing API key).
  Successful assistant replies (`assistant/message`, text chunks) and `tool/*` events are
  parsed from inferred shapes and are untested against real dsh output. Reading `.zstd`
  needs Python 3.14 (`compression.zstd`) or the `zstd` CLI.
- **Task notifications without `--from-user`**: Claude Code writes background-task notices
  (`<task-notification>...</task-notification>`) as `type: "user"` rows. The unfiltered views show
  them as user messages. `--from-user` leaves them out.
- **`--from-user` gaps**: an answer to an agent's question is unsure when an agent may have given
  it: in Codex app sessions, and in Claude Code sessions that an agent or a program started. Subagent transcripts have no messages from a person, so `--from-user`
  skips them. What a client itself files as a message (project instructions, a slash command
  without arguments and its output) is left out and not counted.
- **Text that only `--from-user` shows**: the unfiltered views leave out a message that contains a
  client's marker (such as `# AGENTS.md instructions`) or starts with a pasted terminal prompt
  (`~ >`). A person can write both, so `--from-user` shows them, and the arguments of a slash command.

## Implementation

Single stdlib-only Python script: `tools/convo/convo` (vendored into the shipped skill by `sync.sh`).
To add a harness, add a `load_<h>` + `peek_<h>` and an entry in the `HARNESSES` dict.
