"""Who sent a "user" message: a person, an agent, automation, or unsure.

A harness stores four different things under the role "user": text a person typed, text
another agent sent, notices a program wrote, and copies of older messages.  This module
tells them apart in two steps, so that a better rule never needs a re-read of the logs:

  1. ``ChannelTracker.channel(row, text)`` reads the marks in one raw record and returns a
     short *channel*: how the message reached the session.  The ledger stores it.
  2. ``classify(text, channel, ...)`` runs at read time.  It splits off what a program
     attached to the message and names the sender of the rest.

Two rules keep the answer honest.  "person" needs a mark that only a person's message has;
a message that merely sounds human is "unsure".  And no message is called an agent's
because of its style: only a record mark or a sentence written by the client does that.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

PERSON, AGENT, AUTOMATION, UNSURE = "person", "agent", "automation", "unsure"

# Channels.  TERMINAL: typed into, or pushed into, a terminal client.  APP: sent through a
# client that marks messages from agents.  COPY: an earlier message repeated by the client.
CH_TERMINAL, CH_APP, CH_ANSWER, CH_COPY = "terminal", "app", "answer", "copy"
CH_SCRIPT, CH_UNKNOWN, CH_AGENT, CH_AUTOMATION = "script", "unknown", "agent", "automation"
# Answers on a question card (text from ``card_text``): in a terminal, in the app, and in a
# session that an agent started or a program runs, where that agent may have answered.
CH_CARD, CH_APP_CARD, CH_AGENT_CARD = "card", "app-card", "agent-card"
_CARDS = (CH_CARD, CH_APP_CARD, CH_AGENT_CARD)

UNSURE_REASONS = {
    CH_ANSWER: "answer to an agent's question; a person or an agent may have given it",
    CH_COPY: "copy of an earlier message",
    CH_SCRIPT: "sent by a program, on whose behalf is not recorded",
    CH_UNKNOWN: "the log does not record who sent it",
}
REASON_STYLE = "arrived as typed text but reads like a script or agent"
REASON_BEFORE_MARKS = "from before the app marked agent messages"
REASON_COMMAND = "the app cannot mark an agent message that starts with a command"
REASON_TYPED_END = "opens like a script or agent, but a person may have typed the last line"
REASON_PROGRAM_TEXT = "opens like a program's notice, but arrived as typed text"
REASON_TERMINAL = "opens with terminal output that a person may have pasted"
REASON_TEMP_FOLDER = "typed in a temporary folder, where scripts also start agents"
REASON_NOTE_INSIDE = "follows an agent's message in the same record"


@dataclass
class Attachment:
    kind: str
    text: str


@dataclass
class Verdict:
    sender: str
    words: str                       # the sender's own words, without what was attached
    reason: str = ""                 # why it is unsure; empty otherwise
    attached: list = field(default_factory=list)

    @property
    def shown(self) -> bool:
        return self.sender in (PERSON, UNSURE)


# --------------------------------------------------------------------------------------
# Step 1: marks in the record
# --------------------------------------------------------------------------------------

_PERSON_CLIENTS = ("cli", "claude-vscode", "claude-desktop")
_AGENT_ORIGINS = ("peer",)
_QUESTION_TOOLS = ("request_user_input", "request_user_input_async")


class ChannelTracker:
    """Reads the marks of one source, row by row, in file order."""

    def __init__(self, harness: str):
        self.harness = harness
        self.session = CH_UNKNOWN if harness in ("claude", "codex") else CH_TERMINAL
        self.copied_before = 0       # records with a smaller ordinal were copied from a parent
        self._head_seen = False
        self._questions: list[str] = []
        self._card_questions: dict[str, list[dict]] = {}
        self._app_turn_seen = False  # Claude: the app ran a turn in this session
        self._agent_started: Optional[bool] = None   # Claude: None before the first prompt
        self._client = None

    @property
    def settled(self) -> bool:
        """True when no further row can change how later rows are read."""
        if self.harness == "codex":
            return False
        if self.harness != "claude" or self._client not in (None, "t3-code"):
            return self.harness != "claude" or self._client is not None
        return self._app_turn_seen and self._agent_started is not None

    def channel(self, row: dict, text: str = "") -> str:
        """Channel of this row's user text.  Call it for every row: some rows only set state."""
        if self.harness == "claude":
            return self._claude(row)
        if self.harness == "codex":
            return self._codex(row, text)
        if self.harness == "claude-agent":
            return CH_AGENT          # a subagent's "user" is the agent that started it
        return CH_TERMINAL

    def _claude(self, row: dict) -> str:
        self._client = row.get("entrypoint") or self._client
        self._app_turn_seen = self._app_turn_seen or bool(row.get("turnAttributionKey"))
        if self._agent_started is None and (prompt := _claude_prompt(row)):
            self._agent_started = _opens_an_agents_session(prompt)
        if claude_card(row):
            if row.get("entrypoint") in (None, *_PERSON_CLIENTS):
                return CH_CARD
            return CH_APP_CARD if self._app_turn_seen and not self._agent_started else CH_AGENT_CARD
        attachment = row.get("attachment")
        source = attachment if isinstance(attachment, dict) else row
        origin = source.get("origin")
        kind = origin.get("kind") if isinstance(origin, dict) else None
        turn_origin = row.get("turnOrigin")
        if kind in _AGENT_ORIGINS or turn_origin in _AGENT_ORIGINS:
            return CH_AGENT
        if kind not in (None, "human") or row.get("isCompactSummary"):
            return CH_AUTOMATION
        if turn_origin not in (None, "human", "sdk"):
            return CH_AUTOMATION
        client = row.get("entrypoint")
        if client == "t3-code":
            # The app gives its turns a key.  A script that starts the CLI inside the app's
            # environment inherits the client name but not the key.  A message sent while the
            # agent worked has no key of its own; it joined a turn that has one.
            return CH_APP if self._app_turn_seen else CH_UNKNOWN
        if client is None or client in _PERSON_CLIENTS:
            return CH_TERMINAL
        return CH_SCRIPT if str(client).startswith("sdk") else CH_UNKNOWN

    def _codex(self, row: dict, text: str) -> str:
        payload = row.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if row.get("type") == "session_meta":
            if not self._head_seen:  # a fork repeats its parent's header after its own
                self._head_seen = True
                self._read_codex_head(payload)
            return self.session
        ordinal = row.get("ordinal")
        if self.copied_before and isinstance(ordinal, int):
            if ordinal < self.copied_before:
                return CH_COPY
        if payload.get("type") == "function_call" and payload.get("name") in _QUESTION_TOOLS:
            self._remember_questions(payload.get("arguments"), payload.get("call_id"))
            return self.session
        if self.session == CH_APP and text and any(text.startswith(q) for q in self._questions):
            return CH_ANSWER
        return self.session

    def _read_codex_head(self, head: dict) -> None:
        source, client = head.get("source"), str(head.get("originator") or "")
        if isinstance(source, dict) and "subagent" in source:
            detail = source["subagent"]
            spawned = isinstance(detail, dict) and "thread_spawn" in detail
            self.session = CH_AGENT if spawned else CH_AUTOMATION
            start = head.get("subagent_history_start_ordinal")
            if isinstance(start, int):
                self.copied_before = start
            elif head.get("forked_from_id"):
                self.session = CH_UNKNOWN   # copies and new text cannot be told apart
        elif source == "exec" or client == "codex_exec":
            self.session = CH_SCRIPT
        elif client == "T3 Code":
            self.session = CH_APP
        elif client.startswith("codex") or not client:
            self.session = CH_TERMINAL
        else:
            self.session = CH_SCRIPT

    def _remember_questions(self, arguments, call_id=None) -> None:
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            questions = parsed["questions"]
            if not isinstance(questions, list):
                return
            for question in questions:
                if not isinstance(question, dict):
                    continue
                for key in ("question", "title"):
                    value = question.get(key)
                    if isinstance(value, str) and len(value) >= 12:
                        self._questions.append(value.strip())
            if isinstance(call_id, str) and 0 < len(call_id) <= 128:
                # Only a bounded set of unanswered question cards.
                if len(self._card_questions) >= 64:
                    self._card_questions.pop(next(iter(self._card_questions)))
                self._card_questions[call_id] = [q for q in questions[:64] if isinstance(q, dict)]
        except (ValueError, TypeError, KeyError, AttributeError):
            return

    def may_hold_card_result(self, raw: bytes) -> bool:
        """Admit only a pending question's reply, not arbitrary tool output."""
        return (self.harness == "codex" and b'"function_call_output"' in raw
                and any(json.dumps(call_id).encode("utf-8") in raw for call_id in self._card_questions))

    def take_codex_card(self, row: dict) -> str:
        """A structured reply to a known card, with no inference of who answered."""
        if self.harness != "codex" or row.get("type") != "response_item":
            return ""
        payload = row.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "function_call_output":
            return ""
        call_id = payload.get("call_id")
        if not isinstance(call_id, str):
            return ""
        questions = self._card_questions.pop(call_id, None)
        if not questions or self.session in (CH_AGENT, CH_AUTOMATION):
            return ""
        ordinal = row.get("ordinal")
        if self.copied_before and isinstance(ordinal, int) and ordinal < self.copied_before:
            return ""
        try:
            output = payload.get("output")
            result = json.loads(output) if isinstance(output, str) else output
        except (ValueError, TypeError):
            return ""
        answers = result.get("answers") if isinstance(result, dict) else None
        if not isinstance(answers, dict):
            return ""
        cards = []
        for question in questions:
            question_id, text = question.get("id"), question.get("question")
            if not isinstance(question_id, str) or not isinstance(text, str):
                continue
            item = answers.get(question_id)
            values = item.get("answers") if isinstance(item, dict) else None
            if isinstance(values, list) and values and all(isinstance(v, str) for v in values):
                # One at a time: two questions of a card can have the same words.
                cards.append(card_text({"questions": [question], "answers": {text: values}}))
        return _ENTRY.join(filter(None, cards))


# --------------------------------------------------------------------------------------
# Step 2: what the client wrote into the text
# --------------------------------------------------------------------------------------

# "[T3 Code: the agent in T3 thread "x" sent this message, not the user.]" and its variants.
_NOTE = r"\[T3 Code: [^\]\n]{0,600}?,? not (?:the user\.|the user typing in this chat\.|from the user typing in this chat\.)\]"
NOTE_RE = re.compile(_NOTE)
# Notices the app's server writes.  Each is anchored on wording a person would not open with.
_SERVER_NOTICE = (
    r"Delegated tasks? (?:node:|[\w:%.-]+ (?:reached a terminal state|asked a question|is blocked on a question))"
    r"|Delegated tasks [^\n]{1,2000}? reached terminal states"
    r"|Delegated task \"[^\n]{1,500}?\" \[[\w -]{1,40}\] in child thread "
    r"|Background task completed\."
    r"|Background command completed \(exit "
    r"|Update on pull requests? #?\d*[^\n]{0,300}which T3 Code is watching for you"
    r"|T3 Code stopped watching pull request"
    r"|Pull requests? #?\d+ \([^)\n]{1,300}\) was [^\n]{1,300}, so T3 Code stopped watching"
    r"|Note: (?:the T3 server restarted|the agent runtime process exited|Stop on this thread also stopped)"
)
_SERVER_RE = re.compile(_SERVER_NOTICE)
_PERSON_PART = "User message:\n"
_PART_SPLIT_RE = re.compile(r"\n\n(?=User message:\n|" + _NOTE + "|" + _SERVER_NOTICE + ")")
_HANDOFF_RE = re.compile(r"(?:\[image\]\s*)*(?:Context handoff \(|The preceding assistant response in this thread came from )")
_HISTORY_RE = re.compile(r"\[Historical user; user_message; [^\]]*\]\s*")

# Text that only a program writes, whatever the client.
_PROGRAM_RE = re.compile(
    r"<task-notification\b|<hook_prompt\b|<codex_internal_context\b|<environment_context>|<user_instructions>|<turn_aborted>"
    r"|This session is being continued from a previous conversation"
    r"|Base directory for this skill:|Stop hook feedback:|\[Request interrupted by user"
    r"|<bash-std(?:out|err)>|Subagent completed: /|The following is the Codex agent history"
    r"|This thread's goal is already set\."
    r"|Continue where you left off\.(?:\s*\Z| Your last turn was cut short)"
)
_SHELL_PROMPT = "~ >"
_ROLE_BRIEF_RE = re.compile(r"Act as the [\w -]{1,40} sub-agent for this task\.\s")

# What the client appends to a person's message.
_CITATIONS_RE = re.compile(r"<assistant_citations>\n?(.*?)\n?</assistant_citations>", re.S)
_CONTEXT_RE = re.compile(r"<t3_context\b[^>]*>.*?</t3_context>", re.S)
_PASTED_RE = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content>", re.S)
_FILE_RE = re.compile(r"\[Attached [^\]\n]{1,300}? saved at: ?[^\]\n]{1,500}\]"
                      r"|\[User attached one or more files without additional text\.[^\]\n]{0,200}\]")
_QUOTE_REF_RE = re.compile(r"\[assistant-quote-\d+\]")
# A leading "/" or "$name" is a command for the client, so the app adds no note there.
_COMMAND_RE = re.compile(r"\s*(?:/|\$[A-Za-z0-9:_-]*[A-Za-z])")


def _split_attached(text: str) -> tuple[str, list]:
    """Separate quotes, references, pastes and files from the words around them.

    A comment written on a quote is the person's, so it moves into the words.
    """
    attached: list[Attachment] = []
    comments: list[str] = []

    def citations(match):
        body = match.group(1)
        start = body.find("[")
        try:
            entries = json.loads(body[start:]) if start >= 0 else []
            for entry in entries:
                citation = entry["citation"]
                attached.append(Attachment("quote", str(citation.get("text", ""))))
                if isinstance(citation.get("comment"), str) and citation["comment"].strip():
                    comments.append(citation["comment"].strip())
        except (ValueError, TypeError, KeyError, AttributeError):
            attached.append(Attachment("quote", body))
        return ""

    def keep(kind, placeholder=""):
        def replace(match):
            attached.append(Attachment(kind, match.group(0)))
            return placeholder
        return replace

    def split(rule, closing, replace):
        # Without the bound, each opening that is never closed would scan to the end of the text.
        end = text.rfind(closing) + len(closing) if closing in text else 0
        return rule.sub(replace, text[:end]) + text[end:]

    text = split(_CITATIONS_RE, "</assistant_citations>", citations)
    text = split(_CONTEXT_RE, "</t3_context>", keep("reference"))
    text = split(_PASTED_RE, "</pasted_content>", keep("paste", "[pasted text]"))
    text = _FILE_RE.sub(keep("file"), text)
    if attached:
        text = _QUOTE_REF_RE.sub("", text)
    words = "\n\n".join([text.strip(), *comments]).strip()
    return re.sub(r"\n{3,}", "\n\n", words), attached


# --------------------------------------------------------------------------------------
# Claude rows: the prompt that opened a session, and question cards
# --------------------------------------------------------------------------------------

_AGENTS_THREAD_RE = re.compile(r"Thread: (?:thread:delegated-task:|mcp:launch:)")
_FIELD, _ENTRY = "\x1f", "\x1e"      # separators that no typed text holds
_NO_OPTION = "(notes only)"          # the client's own words for a note without a choice


def _claude_prompt(row: dict) -> str:
    """The text of a row that can be the first prompt of a session; empty for other rows."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary"):
        return ""
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "\n\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    text = content.strip() if isinstance(content, str) else ""
    return "" if text.startswith("<") else text


def _opens_an_agents_session(prompt: str) -> bool:
    return bool(NOTE_RE.match(prompt) or _ROLE_BRIEF_RE.match(prompt)
                or (_HANDOFF_RE.match(prompt) and _AGENTS_THREAD_RE.search(prompt[:1000])))


def claude_card(row: dict) -> Optional[dict]:
    """The result of a question card that somebody answered, or None."""
    result = row.get("toolUseResult")
    if row.get("type") == "user" and isinstance(result, dict) and isinstance(result.get("questions"), list) \
            and isinstance(result.get("answers"), dict) and result["answers"]:
        return result
    return None


def _card_choices(answer, labels: set[str]) -> tuple[str, str]:
    """Recognize whole labels, longest first at comma-space boundaries."""
    picked, typed = [], []
    if isinstance(answer, list):
        for item in map(str, answer):
            (picked if item in labels else typed).append(item)
    else:
        remaining = str(answer)
        ordered = sorted(labels, key=lambda label: (-len(label), label))
        while remaining:
            label = next((x for x in ordered if remaining == x or remaining.startswith(x + ", ")), None)
            if label is not None:
                picked.append(label)
                remaining = remaining[len(label):].removeprefix(", ")
            else:
                part, _, remaining = remaining.partition(", ")
                typed.append(part)
    return ", ".join(picked), ", ".join(x for x in typed if x.strip() != _NO_OPTION).strip()


def card_text(result: dict) -> str:
    """The answers of a card as one text, to store and to give to ``classify``."""
    options = {}
    for question in result["questions"]:
        if isinstance(question, dict):
            options[question.get("question")] = {
                o["label"] for o in question.get("options") or []
                if isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"]}
    notes = result.get("annotations")
    notes = notes if isinstance(notes, dict) else {}
    entries = []
    for question, answer in result["answers"].items():
        picked, words = _card_choices(answer, options.get(question, set()))
        note = notes.get(question)
        note = note.get("notes") if isinstance(note, dict) else None
        typed = [words] if words else []
        typed += [note.strip()] if isinstance(note, str) else []
        fields = (str(question), picked, "\n".join(filter(None, typed)))
        if any(fields[1:]):
            entries.append(_FIELD.join(re.sub(f"[{_FIELD}{_ENTRY}]", " ", f) for f in fields))
    return _ENTRY.join(entries)


def _card_verdict(text: str, channel: str, ts: Optional[str], marks_since: Optional[str]) -> Verdict:
    words, questions = [], []
    for entry in text.split(_ENTRY):
        question, picked, typed = (entry.split(_FIELD) + ["", ""])[:3]
        questions.append(Attachment("question", question))
        # The agent wrote the options, so a picked one is labelled: it is a choice, not a quote.
        words += [f"[picked] {picked}"] if picked else []
        words += [typed] if typed else []
    if channel == CH_AGENT_CARD:
        reason = UNSURE_REASONS[CH_ANSWER]
    elif channel == CH_APP_CARD and (not marks_since or not ts or ts < marks_since):
        reason = REASON_BEFORE_MARKS     # nothing shows yet whether an agent started the session
    else:
        reason = ""
    return Verdict(UNSURE if reason else PERSON, "\n".join(words), reason, questions)


# --------------------------------------------------------------------------------------
# Terminal text: a script that types into a terminal leaves the same marks as a person
# --------------------------------------------------------------------------------------

_LABEL_RE = re.compile(
    r"(?:\[[A-Za-z][^\]\n]{1,60}\]\s+\S"
    r"|[A-Z][\w./#-]*(?:[ ,]+[\w./#-]+){0,4}(?: \([^)\n]{1,40}\))?\s?(?::|—|--|\.)\s+\S"
    r"|From (?:the )?[\w-]+(?: [\w-]+){0,3}[,:.] )")
_TAGGED_RE = re.compile(r"\[(?!image\]|Image |Attached |Thread: )[A-Za-z][^\]\n]{1,80}\]\s+\S|[A-Z][\w-]+, \d\d:\d\dZ?\b")
_REPORT_CUES = [re.compile(p, re.S) for p in (
    r"\b\d\d:?\d\dZ\b|\b20\d\d-\d\d-\d\dT\d\d",
    r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b",
    r"`[^`\n]+`",
    r"\bP[0-3]s?\b|\bPASS(?:ED)?\b|\bFAIL(?:ED)?\b|\bBLOCK(?:ED|ER)\b|\bMERGED\b|\bAPPROVED?\b",
    r"\b(?:worktree|rebase[ds]?|HEAD|origin/|force-push|cherry-pick|lanes?|briefs?)\b",
    r"\b(?:Do not|Do NOT|DO NOT|Never|NOT|Report back|Report:|Reply with|Return only|Then stop|No reply needed"
    r"|read-only|READ-ONLY|Read and (?:follow|do))\b",
    r"/\.?tmp/|\.md\b|/home/",
    r"\(\d\) \S.*\(\d\) |\([a-d]\) \S.*\([a-d]\) ",
    r";", r" — | -- ", r"#\d{2,}",
)]
_CASUAL_RE = re.compile(
    r"(?<![\w`/.-])(?:i|im|ive|id|i'm|i’m|i'd|i'll|dont|cant|didnt|isnt|doesnt|whats|idk|idc|btw|ok|okay|hmm|hm|huh"
    r"|yeah|yep|yes|nah|lol|pls|plz|wtf|gonna|wanna|sorry|oh|ugh|kinda|tbh|fwiw|re:|Okay|Hmm|Oh|Btw|Yeah|Ok)(?![\w`/-])")
_PERSONAL_RE = re.compile(
    r"\b(?:I'm (?:not sure|confused|lost|trying)|I don't (?:know|understand|think|want|see)|not sure"
    r"|I (?:just|think|thought|hope|wish|guess|want|need|like)\b)")
_LONG = 160
_ORDER_FILE_RE = re.compile(r"Read (?:the file )?[\w./~-]+\.(?:md|txt)\b")     # how a script hands over a brief
_TEMP_FOLDER_RE = re.compile(r"/\.?tmp(?:/|\Z)|\A(?:/private)?/var/folders/")


def reads_like_a_report(text: str) -> bool:
    """True when typed text looks like a status report or order from a script or agent.

    It only ever turns "person" into "unsure", so a false alarm costs a label, not a message.
    """
    text = re.sub(r"\A(?:\s*\[(?:image|Image|Thread:)[^\]]*\])+", "", text).strip()
    label = bool(_LABEL_RE.match(text))
    if (label and text[:1] == "[") or _ORDER_FILE_RE.match(text):
        return True
    if text[:1].islower() or _CASUAL_RE.search(text):
        return False
    cues = sum(1 for cue in _REPORT_CUES if cue.search(text))
    if len(text) <= _LONG:
        return cues >= 2 or (label and cues >= 1)
    if _PERSONAL_RE.search(text) or text[:1] in "\"“'>~" or "\n< " in text or " << " in text or text.endswith("?"):
        return label and cues >= 3
    return label or cues >= 1


def ends_like_typing(text: str, lowercase: bool = False) -> bool:
    """True when the end looks typed by a person, below or behind text that a program wrote.

    A person can paste a notice and ask about it, or type into a box that a script filled.
    ``lowercase`` also accepts a last line that starts small, as program output often does.
    """
    _, joined, last = text.rstrip().rpartition("\n")
    last = last.strip()
    if last.endswith("?") or " < " in last:
        return True
    command = "/" in last or "`" in last or last.endswith(">")
    return bool(joined) and not command and (
        (lowercase and last[:1].islower()) or bool(_CASUAL_RE.search(last)))


# --------------------------------------------------------------------------------------
# Rules that belong to one machine
# --------------------------------------------------------------------------------------

class Rules:
    """Openings of this machine's own scripts, from a private file.

    ``{"automation": ["^\\\\[nightly-build\\\\]"], "agent": ["^\\\\[planner\\\\]"]}``
    """

    def __init__(self, automation: Iterable[str] = (), agent: Iterable[str] = ()):
        self._rules = [(AUTOMATION, re.compile(p)) for p in automation] + [(AGENT, re.compile(p)) for p in agent]

    def sender(self, text: str) -> Optional[str]:
        return next((sender for sender, rule in self._rules if rule.match(text)), None)

    @staticmethod
    def path() -> Path:
        override = os.environ.get("CONVO_SENDER_RULES")
        if override:
            return Path(override).expanduser()
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        return base / "minnows" / "convo-senders.json"

    @classmethod
    def load(cls) -> "Rules":
        path = cls.path()
        try:
            raw = path.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return cls()
        except OSError as exc:
            raise ValueError(f"cannot read sender rules {path}: {exc.strerror}") from exc
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) - {AUTOMATION, AGENT}:
                raise ValueError('expected an object with only "automation" and "agent"')
            lists = {key: data.get(key, []) for key in (AUTOMATION, AGENT)}
            for value in lists.values():
                if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
                    raise ValueError("each value must be a list of regular expressions")
            return cls(**lists)
        except (ValueError, re.error) as exc:
            raise ValueError(f"bad sender rules in {path}: {exc}") from exc


# --------------------------------------------------------------------------------------
# The verdict
# --------------------------------------------------------------------------------------

def has_agent_note(text: str, channel: Optional[str]) -> bool:
    """True for a message the app marked as an agent's; shows that the app was marking then."""
    return channel == CH_APP and bool(NOTE_RE.match(text))


def classify(text: str, channel: Optional[str], ts: Optional[str] = None,
             marks_since: Optional[str] = None, rules: Optional[Rules] = None,
             folder: Optional[str] = None) -> Verdict:
    """Name the sender of one user message.  ``folder`` is where its session ran.

    ``marks_since`` is the time of the first agent note seen on this machine.  The app only
    started to mark agents at some version, so an unmarked message proves nothing before it.
    """
    channel = channel or CH_UNKNOWN
    if channel in _CARDS:
        return _card_verdict(text, channel, ts, marks_since)
    text = text.strip()
    if channel == CH_AGENT:
        return Verdict(AGENT, text)
    if channel == CH_AUTOMATION:
        return Verdict(AUTOMATION, text)
    if channel == CH_TERMINAL:
        verdict = _typed(text, rules)
        if verdict.sender == PERSON and folder and _TEMP_FOLDER_RE.search(folder):
            return Verdict(UNSURE, verdict.words, REASON_TEMP_FOLDER, verdict.attached)
        return verdict
    return _through_app(text, channel, ts, marks_since, rules)


def _fixed_sender(text: str, rules: Optional[Rules]) -> Optional[str]:
    if rules is not None and (sender := rules.sender(text)):
        return sender
    if _PROGRAM_RE.match(text):
        return AUTOMATION
    return AGENT if _ROLE_BRIEF_RE.match(text) else None


def _typed(text: str, rules: Optional[Rules]) -> Verdict:
    # The record says a person typed this, so wording alone may not hide it.  Only the owner's
    # own rules can, because the owner knows which openings are never typed here.
    sender = rules.sender(text) if rules is not None else None
    if sender:
        if ends_like_typing(text, lowercase=True):
            return Verdict(UNSURE, text, REASON_TYPED_END)
        return Verdict(sender, text)
    if _PROGRAM_RE.match(text) or _ROLE_BRIEF_RE.match(text):
        return Verdict(UNSURE, text, REASON_PROGRAM_TEXT)
    words, attached = _split_attached(text)
    if text.startswith(_SHELL_PROMPT):
        return Verdict(UNSURE, words, REASON_TERMINAL, attached)
    if NOTE_RE.match(text) or _SERVER_RE.match(text) or reads_like_a_report(words):
        return Verdict(UNSURE, words, REASON_STYLE, attached)
    return Verdict(PERSON, words, "", attached)


def _through_app(text: str, channel: str, ts: Optional[str], marks_since: Optional[str],
                 rules: Optional[Rules]) -> Verdict:
    attached: list[Attachment] = []
    if _HANDOFF_RE.match(text):
        # The handoff quotes the whole conversation, so only the last separator is the real one.
        head, found, rest = text.rpartition("\n\n" + _PERSON_PART)
        if not found:
            return Verdict(AUTOMATION, text)
        attached.append(Attachment("handoff", head))
        text = rest.strip()
    history = _HISTORY_RE.match(text)
    if history:
        channel, text = CH_COPY, text[history.end():].strip()

    own: list[str] = []
    others: list[tuple[str, str]] = []
    after_agent = typed_end = False
    parts = _PART_SPLIT_RE.split(text)
    for part in parts:
        body = part[len(_PERSON_PART):].strip() if part.startswith(_PERSON_PART) else part.strip()
        note = NOTE_RE.match(body)
        if note:
            scheduled = "scheduled task" in note.group(0)
            others.append((AUTOMATION if scheduled else AGENT, body))
        elif sender := AUTOMATION if _SERVER_RE.match(body) else _fixed_sender(body, rules):
            # The app marks an agent's message, but it does not mark its own notices.
            if part is parts[-1] and ends_like_typing(body, lowercase=channel == CH_SCRIPT):
                typed_end = True
                own.append(body)
            else:
                others.append((sender, body))
        elif body:
            own.append(body)
            # An agent's own text can contain the separator, so its presence proves nothing here.
            after_agent = after_agent or any(who == AGENT for who, _ in others)
    attached.extend(Attachment(who, body) for who, body in others)
    if not own:
        sender = AGENT if any(who == AGENT for who, _ in others) else AUTOMATION
        return Verdict(sender, "\n\n".join(body for _, body in others) or text, "",
                       [a for a in attached if a.kind == "handoff"])
    raw = "\n\n".join(own)
    words, client_added = _split_attached(raw)
    attached.extend(client_added)

    if after_agent:
        reason = REASON_NOTE_INSIDE
    elif typed_end:
        reason = REASON_TYPED_END
    elif channel != CH_APP:
        reason = UNSURE_REASONS.get(channel, UNSURE_REASONS[CH_UNKNOWN])
    elif _COMMAND_RE.match(raw):
        reason = REASON_COMMAND
    elif raw.startswith(_SHELL_PROMPT):
        reason = REASON_TERMINAL
    elif any(a.kind in ("quote", "reference") for a in client_added):
        reason = ""                  # only the app's message box can attach these
    elif not marks_since or not ts or ts < marks_since:
        reason = REASON_BEFORE_MARKS
    elif _TAGGED_RE.match(words):
        reason = REASON_STYLE
    else:
        reason = ""
    return Verdict(UNSURE if reason else PERSON, words, reason, attached)
