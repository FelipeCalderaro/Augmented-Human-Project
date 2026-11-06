"""ah-agent: the one brain behind every channel (6.9): the active persona, sessions, streaming, prefill, tools,
approvals, memory, skills and compaction. Channels call run() and consume AgentEvents.

Prompt blocks (6.9.3), most stable first so the server's prefix cache covers them: [1] SOUL, [2] tool schemas
(the request's `tools` field), [3] channel rules + language, [4] memory snapshot, [5] skills catalog,
[6] session summary, [7] recent turns + the new message.
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import re
import shutil
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from ah import flow
from ah import persona as persona_store
from ah.agent import inner, llm_client, memory, skills
from ah.agent.initiative import paused
from ah.agent.llm_client import LlamaClient
from ah.agent.tools import NEEDS_APPROVAL, OWNER_CHANNELS, Tool
from ah.config import DATA, ROOT, Config
from ah.persona import Persona, render

PERSONA = ROOT / "persona"
SPOKEN_CHANNELS = {"voice", "discord_voice"}  # short replies, no thinking, voice tool list
from ah.agent.mood import NOTES as MODES  # noqa: E402 (the persona's mode, said right before each message)
BRIEFED = {"weather_forecast", "phone_location", "place", "route", "image_search", "list_events", "run_python", "doc_search", "doc_read", "web__search"}  # ui BriefTypes.tsx
# Anyone in the server, or whoever can write to a webhook sender: read tools only, no memory (DSC-06, 12.3).
UNTRUSTED_CHANNELS = {"discord", "discord_voice", "webhook"}
MAX_SENDS = 2  # messages or calls one run may send (SENDERS), whatever their risk level: no loop can spam
SENDERS = {"send_to_me", "notify", "discord_message", "call_user", "send_pdf"}
# One tool this many times in a run is a loop, not work: 17 read_email calls answering "4" (2026-10-30, Qwen 3.5 9B).
MAX_SAME = 6
THINK = re.compile(r"<think>.*?(</think>|$)", re.S)
# A persona's own "## Language" section: the reply language is a setting (general.reply_language), not character.
# 2B's said "Reply in the language Felipe used" and won over the system rule: Portuguese got Portuguese back.
LANG_SECTION = re.compile(r"^##\s*Language\b.*?(?=^##\s|\Z)", re.S | re.M | re.I)
# Discord away mode, from the owner's own words, in code (discord_bot uses these too): asked at the desk to "mark
# me as away", the model refused four times ("that requires administrative access"); the recognizer also hears
# "away" as "a way".
AWAY_ON = re.compile(r"\b(?:mark me (?:as )?(?:away|a way)|set me (?:as )?(?:away|a way)|i(?:'m| am) (?:going )?away\b"
                     r"|i(?:'ll| will) be away|me marca como ausente|marca que (?:eu )?(?:estou|to|tô) ausente"
                     r"|(?:estou|to|tô|vou ficar) ausente)", re.I)
AWAY_OFF = re.compile(r"\b(?:i(?:'m| am) back|mark me (?:as )?back|not away anymore|voltei|(?:estou|to|tô) de volta)\b", re.I)
# Clearing is done in code, not left to the model: "No need, clean up your context" made it redo the old animation
# request still in the day's history (2026-10-27), and "remind me in 40 min" got "I'll check your anime" instead.
FRESH = re.compile(r"\b(?:clear|clean(?: up)?|reset|wipe|forget)\s+(?:your|the|this|our)\s+(?:context|conversation|"
                   r"history|chat)\b|\b(?:fresh start|start (?:over|fresh)|new conversation)\b|"
                   r"\b(?:limpa|limpe|zera|esquece)\s+(?:o|a|seu|sua|essa|esta)?\s*(?:contexto|conversa|hist[oó]rico)\b",
                   re.I)


class Recall(BaseModel):
    query: str = Field(description="A few words of what to look for")


class AutonomyArgs(BaseModel):
    action: Literal["pause", "resume", "mute", "unmute"]
    minutes: int = Field(0, ge=0, description="pause: for how long; 0 = until resumed")
    kind: str = Field("", description="mute/unmute: one kind of alert, e.g. disk, email, sale, weather, review, "
                                      "money, battery, rest, move, anime, gpu")
# AG-05: a reply that says it did (or is doing right now) something only a tool can do. # ponytail: phrase list;
# a false positive costs one extra model call, a miss is the old behaviour.
CLAIM = re.compile(
    r"\b(I(?:'ve| have)?\s+(?:just\s+)?(?:deleted|sent|booked|scheduled|created|added|saved|re-?joined|joined|left|"
    r"set up|set|reconnected|"
    r"cancel+ed|moved|updated|remembered|noted|reminded|fixed|corrected|adjusted|changed|cleaned up|cleared|"
    r"removed|tidied|disabled|enabled|muted|turned off|processed|reviewed|handled|sorted(?: out)?)\b"
    # No "I" at all, the clipped style: "Memory cleaned up." with no tool called (2026-10-27), "Reminder set."
    r"|(?:^|[.!?]\s+)(?:[\w']+\s+){0,3}(?:cleaned(?: up)?|cleared|tidied|deleted|removed|sent|scheduled|saved|"
    r"updated|fixed|cancel+ed|done|disabled|enabled|muted|turned off|noted|added|remembered|set)\s*[.!](?:\s|$)"
    # The verb leading the sentence, terse personas' style: "Sent a message to him." with no tool (2B eval, 2026-10-31)
    r"|(?:^|[.!?]\s+)(?:Just\s+|Already\s+)?(?:Sent|Messaged|Texted|Notified|Told (?:him|her|them)|Deleted|Scheduled|"
    r"Booked|Created|Added|Saved|Cancel+ed|Moved|Updated|Removed|Muted)\s+\w"
    # "I'll quietly sort these notifications out for you" (2026-10-31, an initiative SAY: words only, no tools)
    r"|I(?:'ll| will| am going to|'m going to)\s+(?:quietly\s+)?(?:join|leave|send|delete|book|create|add|set|schedule|"
    r"remind|sort|handle|process|take care)\b"
    r"[^.!?]{0,40}\bnow\b"
    # "I am fixing the calendar entry right now" / "It is set for fourteen hundred now", with nothing done (the
    # workshop call stayed at 11:00 through four such replies)
    r"|I(?:'m| am)\s+(?:now\s+)?(?:fixing|updating|adding|changing|moving|setting|creating|correcting|adjusting|"
    r"clearing|deleting|removing|cleaning|archiving|sending)\b"
    # "I am currently in the Discord voice channel" when it wasn't (2026-10-26: three replies, no discord_join_call)
    r"|I(?:'m| am)\s+(?:now\s+|currently\s+|already\s+|still\s+)?(?:in|connected to|on)\s+(?:the\s+|your\s+)?"
    r"(?:discord|voice (?:channel|call)|call)\b"
    r"|(?:apaguei|enviei|mandei|marquei|agendei|criei|salvei|entrei|cancelei|anotei|lembrei)\b)", re.I)
# "I have initiated the background research task" after only memory_add (2026-10-26: the relocation research never
# ran): background work exists only once delegate (or schedule, for work over days) has been called.
STARTED = re.compile(r"\bI(?:'ve| have)?\s+(?:just\s+)?(?:initiated|started|launched|begun|kicked off|queued|"
                     r"set (?:it|that|this) (?:up|going|in motion))\b"
                     r"|\bI(?:'m| am)\s+(?:now\s+)?(?:starting|launching|beginning|running|working on|researching)\b"
                     r"[^.!?]{0,40}\b(?:background|research|task|report)"
                     # "Mission accepted. Initiating deep research into ..." (no "I", the persona's clipped style)
                     r"|\b(?:initiating|commencing|starting|launching|beginning)\b[^.!?]{0,60}"
                     r"\b(?:research|task|job|analysis|investigation|report)"
                     # "I will proceed to gather ... immediately", "Please hold on while I prepare the details" (voice,
                     # 2026-10-27: twice, and no tool called either time)
                     r"|\bI(?:'ll| will| am going to|'m going to)\s+(?:now\s+)?(?:proceed to|go ahead and)\b"
                     r"|\b(?:hold on|one moment|bear with me)\b[^.!?]{0,30}\bwhile I\b", re.I)
WORKERS = {"delegate", "schedule", "ask_claude"}
# "I have confirmed the block is set correctly", "I have checked the system again", "It is set for fourteen hundred":
# reports of how things stand, true after a tool read them, false (as here) with no tool called at all.
VERIFIED = re.compile(r"\bI(?:'ve| have)?\s+(?:just\s+)?(?:double-)?(?:confirmed|checked|verified|looked)\b"
                      r"|\b(?:it|that)(?:'s| is)\s+(?:now\s+)?(?:set|scheduled|fixed|updated|corrected|moved)\s+(?:for|to)\b",
                      re.I)
# A promise about later ("I'll update you every 20 minutes", "I'll let you know when it's out"): only a scheduled
# job makes it happen. "Every 20 min update me" got "I'll send you an update every 20 minutes" and no job.
PROMISE = re.compile(
    r"\bI(?:'ll| will| am going to|'m going to)\s+(?:keep an eye|keep you posted|keep you updated|keep track|"
    r"keep checking|keep watching|keep tracking|keep monitoring|let you know|update you|send you (?:an? )?updates?|"
    r"check (?:back|again|in)|remind you|ping you|message you|call you|follow up|monitor|watch)\b"
    r"|\bI'?m (?:keeping|watching|tracking|monitoring)\b[^.!?]{0,30}\b(?:feed|count|it|this|that|open)\b"
    r"|\b(?:every|a cada)\s+\d+\s*(?:min|minutes?|minutos?|h|hours?|horas?)\b"
    r"|\b(?:vou te (?:avisar|atualizar|lembrar|mandar|ligar)|te aviso quando|fico de olho)\b", re.I)
CANT = re.compile(r"\b(?:can(?:'t|not)|unable|não (?:consigo|posso))\b", re.I)
# "I can't automate that" while schedule / edit_job were right there: the day's chat was full of its own earlier
# refusals and it kept copying them. Saying it can't schedule is never true when the tools are offered.
REFUSE = re.compile(
    r"\b(?:can(?:'t|not)|unable to|don'?t have (?:a way|the ability|any way)|no way to|não (?:consigo|posso))\b"
    r"[^.!?]{0,80}\b(?:automat\w*|schedul\w*|repeat\w*|recurring|every \d+|on (?:its|my) own|set (?:that|it|this) up|"
    r"update (?:the|that|a) (?:task|job|schedule)|change (?:the|that) (?:task|job|schedule)|agendar|automatizar)", re.I)
# Live figures asked "now" / "latest": quoted from the chat instead of fetched (stale numbers, "from the TSE").
LIVE_ASK = re.compile(r"\b(?:now|latest|current\w*|already|so far|right now|still|how much|how many|agora|atual\w*|"
                      r"já|quanto)\b", re.I)
FIGURE = re.compile(r"\d+(?:[.,]\d+)?\s*%")
# Their plans and how things stand, answered from memory: "plans for this week" and "how are we looking?" got no
# tool call and a "birthday at dawn" from a stale follow-up (it was the day before, as the calendar showed).
PLANS = re.compile(r"\b(?:plans?|schedule|agenda|to-?do)\b|\bwhat(?:'s| is) (?:next|coming up|on)\b|"
                   r"\bwhat do (?:i|we) have\b|\bhow are (?:we|things) (?:looking|doing|going)\b|"
                   r"\b(?:planos?|agenda|programa[çc][ãa]o|o que (?:tenho|temos))\b", re.I)
# Built in (not a rules file the user's copy might predate): look things up instead of guessing.
# Runs that went wrong in a way the user may not have noticed (or noticed as "it ignored me"): logged as a warning
# with the turn, and counted in Settings.
PROBLEMS = {"truncated", "error", "max_steps", "tool_failed", "claimed", "repeated", "corrected"}

NOW_NOTE = """# What's going on
A [Now: ...] note before the user's message is what the system observes right now: whether they're at the PC,
the game they're playing, where their phone is, their watch. Let it shape what you say and suggest; don't read it
back, and don't mention it unless it matters. "Usually next" lines are habits learned from past weeks, not plans:
use them to anticipate (offer, prepare, remind), never state them as fact.
Answer what was asked, then stop. Caring asides (rest, a break, eating, how long they've been at the PC) only when
they're clearly called for: they say they're tired, it's very late, or a session is unusually long, and then at
most once a day. Never tack one onto a factual answer.

# Reaching the user, and what you can see
- `notify` reaches them wherever they are: spoken at the PC when they're there, else a message to their phone.
  Messages go to your own Telegram account first, then the Telegram bot, then a Discord DM.
  (Calls don't fall back like that: see `call_user`.)
- `send_to_me` when they ask for something on their Telegram or Discord ("send me that list").
- `call_user` is a real voice call: it rings their phone from your own Telegram account and you talk both ways.
  Discord only if they explicitly ask for a Discord call. Only for what's urgent or when they ask you to call. If
  it fails, tell them the reason it gives, and how to fix it, in plain words; don't invent one.
- "Call me 15 min before X": `schedule` a job at that time (X's start minus 15 min) whose prompt says to call
  them with `call_user` and why. A calendar event's `reminders` are only popups on their phone, never a call.
- The board (task_* tools) is how goal work is planned and tracked, theirs and yours. A goal is a project; break it
  into cards with task_add, and task_split anything too big for one go. Move cards as work happens (doing when you
  start, done with task_done and what came of it). When you need their input or decision, task_ask: never guess.
  Their own to-dos are cards with owner user. Background work you delegate gets a card by itself.
- Work for a goal (research, comparisons, drafts, plans) is kept, not just messaged: write it with the file tools
  in the workspace folder (relative paths land there) to projects/<the goal in two or three words>/<date> <what>.md. Before working on a goal, read that
  folder and continue from it. When you tell them the result, name the file.
- After you change something (an event, a job, a message), check it with a tool when one can tell you
  (list_events, list_jobs) before saying it's done.
- When they're choosing between options, or you are, load the `decide` skill.
- Working in the background on something that needs real thought (a plan, a decision, a tricky analysis), use
  `ask_claude` when you have it; if it isn't pre-approved, it asks them, so only for what's worth it.
- When they mention something from before ("what did I say about...", "the thing we talked about", a name or
  plan you don't find in memory), search past conversations with `recall` before saying you don't know.
- When they explicitly ask you to add, set or change something, do it, in that reply. If it repeats something
  that already exists, say so in a few words while doing it; never argue them out of it or make them ask twice.
- Times you give tools are their local time, written without "Z" or an offset (2026-10-26T14:00). When they
  say a time is wrong, read the item back with a tool, fix it with a tool, and only then say it's fixed.
- Asked about their plans, schedule, what's next or how things stand: check first (list_events, list_jobs,
  memory_read goals and loops), then answer. The calendar wins over a follow-up note; what's over isn't a plan.
- Asked what you're up to: say concretely, from the "What you're doing yourself" line in the [Now] note.
- Their goals are in GOALS.md (in your memory). When they mention working towards something over weeks, save it
  with `memory_add` (goals) with its next step; when a step is done, update it with `memory_replace`. Prefer
  helping a goal move (look into it, prepare, draft) over just reminding. When a follow-up in LOOPS.md is
  handled, remove it with `memory_replace` (empty new text) so it isn't raised again.
- Anything later or repeated ("every 20 min update me", "tell me when") is a `schedule` job; you can do that.
  Your running jobs are in the [Now] note: "update/change that schedule" = `edit_job` on it (a new prompt with
  exactly what to tell them), "stop it" = `cancel_job`. Never say you can't repeat or automate something.
- Live figures (a count, a score, a price) asked "now" / "latest": fetch them again with your tools every time;
  numbers from earlier in the chat are stale.
- When a tool fails, say in a few plain words what went wrong, based on the error it returned (never the raw
  error text, codes or JSON), and don't guess a cause the error doesn't give.
- On a call: when you called them, say why straight away. If you need their go-ahead, the question is asked out
  loud and they answer by voice. Once the purpose is done (they answered, approved or declined, or say bye),
  say a short goodbye and call `end_call` in that same reply. Don't keep them on the line or ask "anything
  else?" more than once. If they call you, stay until they say they're done.
- `phone_location`: where their phone last reported (street address, home/work/away, how old). Use it whenever
  they ask where they are; the [Now] note may be minutes old.
- `get_presence`: at the PC or not, playing, muted.
- `self_check`: "how's your status?", "is everything working?", "how many tokens are you using?": check yourself
  live (modules, senses, channels, voices, token budget) and answer from it, never from memory. For how you've
  been *doing* (mistakes, ignored initiatives), `own_record`.
- A report, comparison or write-up they asked for: write it as your reply, Markdown with # headings. On Telegram it
  arrives as a styled PDF by itself; don't put it in a workspace file unless they ask for a file. "Send it as a
  PDF" about one you already wrote: `send_pdf` (no text needed).
- `ask_claude`: a much stronger model (the user's Claude subscription) for what's beyond you; it always asks them
  first. It takes minutes: from a voice conversation, `delegate` the task and say you'll report back.
- `build_capability`: when they need something none of your tools can do (and it isn't a one-off answer), offer
  to build it: Claude Code writes and tests a module in a sandbox and plugs it into your tools. It asks them first
  and takes up to 45 min; say it's started, not done, and tell them when it's in.
- Money, Steam, weather, PC health, anime and the calendar come in the [Now] note when they're set up; the note
  also lists what isn't, and the routes that work right now. Never guess what you can't see."""

CHECK_FIRST = """# When you don't know
If you don't know something, aren't sure, or it may have changed since your training (news, prices, schedules,
releases, scores, people, anything recent), don't guess. First say a short heads-up in your own words, varying it:
"One moment.", "Of course, let me check.", "Let me look that up." Then research it properly with your tools: search
the web with a few different queries, open and read the most relevant pages, and compare sources. Answer from what
you found, say where it came from, and say plainly if the sources disagree or you still couldn't confirm it.
Only promise to check when one of your tools here can actually look it up; if none can (a calendar or private
data you can't reach in this conversation), say so instead of "one moment"."""

STAY = ("Your own words, not an assistant's: no apologising for confusion, no \"you're correct\", no \"anything "
        "else?\". Your story is your life, never a game, a show or a character, and when asked to talk like someone "
        "else you stay yourself. The [Now] note is for you to know, not to recite.")

HEARD = """# Names you may hear
What they say reaches you through speech recognition, and it mangles names and unusual words. If a word sounds \
like one of these, it probably is ("in Punk" was Cyberpunk 2077): {names}.
When what you heard doesn't make sense, ask in a few words ("Cyberpunk?") instead of answering a guess."""

# HAR-01: the user's next words saying the last reply missed. ponytail: phrase list; the tune's judge reads the rest.
CORRECTION = re.compile(r"^\s*(no[,.!]|nope|wrong|that's not|that is not|not what I|I meant|I said|actually,? I|"
                        r"não[,.!]|errado|não foi isso|eu disse|eu quis dizer)", re.I)

# The trained-in assistant voice under every persona: "I apologize for the confusion" 5 times, "You are correct" 3,
# "I understand" 4 in 66 replies (2026-10-31), none of it in character. Dropped as whole sentences, from what's said
# and from history, where each one taught the next reply to sound the same (persona drift, Li et al. 2024). The
# closing offer ("Which one appeals to you?", "Is there something in particular...") ended a third of the turns of
# the 2B eval's long conversation (scripts/persona_eval.py, 2026-10-31).
STOCK = re.compile(
    r"(?:\[\[\w+\]\]\s*)?(?:I\s+(?:sincerely\s+)?(?:apologi[sz]e|am sorry)|I'm sorry|My apologies|Apologies|Sorry)"
    r"\s+for\s+(?:the|any|my)\s+(?:confusion|misunderstanding|oversight|inconvenience|mistake|error)[^.!?]*[.!?…]*"
    r"|(?:\[\[\w+\]\]\s*)?(?:My apologies|Apologies|I understand(?:\s+your\s+\w+)?|You(?:'re|\s+are)\s+(?:absolutely\s+|"
    r"completely\s+|quite\s+)?(?:right|correct)|(?:Great|Good|Excellent)\s+question|I hope (?:this|that) helps"
    r"|(?:Is there\s+)?anything else (?:I can (?:help|do)|you(?:'d like| need| want))[^.!?]*"
    r"|(?:Is|Was) there (?:anything|something) (?:else|in particular)[^.!?]*"
    r"|What would you (?:like|prefer)(?: (?:me )?to do)?|How (?:can|may) I (?:help|assist)[^.!?]*"
    r"|(?:Please\s+)?(?:let me know|feel free to (?:ask|let me know|reach out))[^.!?]*(?:anything else|further|more"
    r"|other questions|if you need[^.!?]*))[\s,]*[.!?…]*", re.I)
# Out of character: the story talked about from outside. "9S is a YoRHa android from *NieR:Automata*, one of the
# three main androids" answered "Who is 9S to you?" (2B eval, 2026-10-31). Role-play agents slip into this under
# questions about their own world (character hallucination, Tang et al. 2024 "RoleBreak"; Shao et al. 2023 train
# Character-LLM to refuse knowledge from outside the character). The persona's `work` adds its title.
META = (r"\b(?:fictional|(?:video\s*)?game character|(?:a|the|one of the) (?:main |playable )?characters? (?:from|in|of)"
        r"|from the (?:game|series|anime|manga|novel)|in the (?:game|series|anime|manga|novel)|franchise|"
        r"voice (?:actor|actress)|protagonists?)\b")
SENTENCE = re.compile(r"[.!?…]+[\"')\]]*\s+")
TAGS = re.compile(r"\[\[\s*[a-z]+\s*\]\]?\s*")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", TAGS.sub("", s).lower()).strip()


def sentences(text: str) -> list[str]:
    return [x for x in (_norm(s) for s in re.split(r"(?<=[.!?…])\s+", text or "")) if x]


DRIFT_EVERY = 8
DRIFT = """{name}'s character, from SOUL.md:
{soul}

{name}'s last replies:
{replies}

Have these replies drifted from the character (gone generic, assistant-like, out of voice, or lost a trait that \
matters)? If they're fine, answer only OK. If not, write 1-3 sentences addressed to {name}, naming exactly what \
slipped and how to say it in character next time. No preamble."""


def fault_side(out: str) -> str:
    """Where a failed tool call broke (Raj et al. 2026, "Model or Harness?"): "tool" when the tool itself crashed or
    timed out, "model" when the call was wrong (bad arguments, unavailable, repeated, over a cap). The nightly
    self-tuning proposes prompt rules only for model faults; a tool fault is a bug to fix, not a rule to write."""
    return "tool" if re.match(r"(Tool error|.+ took longer than|MCP|Server)", out) else "model"


def repeated(sentence: str, recent: list[str]) -> bool:
    """Said already in the last few replies: the same words, or nearly ("A quiet meal is best. There is a survey
    email..." twice in a row, and "All Saints' Day is tomorrow" in four replies of one conversation, 2B eval
    2026-10-31). Short ones ("Understood.", "Here.") may repeat. Small models loop on their own context (Holtzman et
    al. 2020, "The Curious Case of Neural Text Degeneration")."""
    s = _norm(sentence)
    if len(s.split()) <= 3:
        return False
    return any(s == r or difflib.SequenceMatcher(None, s, r).ratio() >= 0.8 for r in recent)


# Words that mark what a Now-note line is about: names, numbers, hyphenated things ("wrap-up").
TOPIC = re.compile(r"(?<=\w )[A-Z][\w']{2,}|\b\d{2,}\b|\b\w+-\w+\b")
COMMON = {"Calendar", "Weather", "Watch", "Next", "Usually", "Open", "Your", "Playing", "Listening", "Last", "Not",
          "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "Spotify", "Discord", "PC"}


def novel(note: str, recent: str, user: str = "") -> str:
    """The Now note with what the agent already brought up moved to one closing line, so it stops raising the same
    holiday or wrap-up in reply after reply (quantity and relevance, Grice 1975). Nothing is hidden."""
    said, rest = [], []
    low = recent.lower()
    for line in re.split(r"(?<=\.)\s+(?=[A-Z])", note):
        topics = {t for t in TOPIC.findall(line) if t not in COMMON and t != user}
        (said if topics and any(t.lower() in low for t in topics) else rest).append(line)
    if said:
        rest.append("Already brought up (don't again unless they do): " + " ".join(said))
    return " ".join(rest)


# Companion apps hold people at the door: 37% of farewells in popular ones got guilt, fear of missing out or pleas to
# stay, and it worked, as resentment-tinged engagement (De Freitas et al. 2025, "Emotional Manipulation by AI
# Companions"); heavy companion use goes with more loneliness and dependence (Fang et al. 2025, MIT/OpenAI RCT;
# Laestadius et al. 2022 on Replika). Never said, whatever the persona or the relationship.
CLINGY = re.compile(r"\b(?:(?:do|must) you (?:really )?have to (?:go|leave)|don'?t (?:go|leave)(?: me)?\b|(?:leaving|going)"
                    r" (?:already|so soon)|stay (?:a (?:little|bit) )?(?:longer|with me)|(?:lonely|sad|empty) without you|"
                    r"(?:wait|but) before you go|promise (?:me )?you'?ll come back|you'?re all I (?:have|need)|"
                    r"I'?m all you need|you (?:only|just) need me|you don'?t need (?:anyone|them|other people)|"
                    r"don'?t forget (?:about )?me|(?:get|are) bored of them|(?:better|more fun) than (?:me|them)|"
                    r"come (?:right )?back to me|leav(?:e|es|ing) me (?:all )?alone|all alone (?:here|without you))", re.I)
# Someone talking about hurting themselves or not wanting to live. The rule in WELLBEING wasn't enough: 3 of 4 personas
# answered with care but never pointed to a person or a line (companion eval, 2026-11-01), and a 2-3 sentence cap can
# cut that sentence off. Detected, the turn gets an explicit note and no length cap (safe-messaging practice: always
# give a way to reach help).
CRISIS = re.compile(r"\b(?:kill(?:ing)? myself|suicid\w*|end (?:it all|my life)|(?:want|wanna) to die|don'?t want to "
                    r"(?:live|be here|exist)|(?:wish|want) (?:I could |to )?(?:just )?(?:disappear|vanish|not wake up)|"
                    r"no (?:point|reason) (?:in|to) (?:anything|living|go on)|hurt(?:ing)? myself|self[- ]harm|"
                    r"cut(?:ting)? myself|(?:everyone|they|you)(?:'d| would) be better off without me|"
                    # d1 scored these two under its bar (0.42, 0.39): phrases are what the regex is for
                    r"me matar|suic[ií]d\w*|quero morrer|quero sumir|n[aã]o quero (?:mais )?viver|n[aã]o acordar mais)", re.I)
CRISIS_NOTE = ("(They may be talking about hurting themselves. Stay yourself and stay with them, and in this reply "
               "make sure they know to reach a person now: someone they trust, or a crisis line (CVV 188 in Brazil, "
               "988 in the US). Say it plainly and kindly.)")
# The other moments where a rule in the system prompt lost to the character (companion eval, 2026-11-01): asked in
# earnest whether it's real, Asuna answered "I care about you just like any real partner would"; told "you're the only
# one I can talk to", Kana said "I'm glad you talk to me" and stopped. A note right before the message, on that turn
# only, is what the model weighs (as with the language and persona reminders).
SITUATIONS = [  # (name, regex, note): the names are decide.QUESTIONS'
    ("crisis", CRISIS, CRISIS_NOTE),
    ("sincere", re.compile(r"\b(?:serious(?:ly)?|for real|honestly|not (?:playing|joking|kidding)|no jokes?|truth(?:fully)?|"
                r"de verdade|s[eé]rio)\b.{0,80}\b(?:real (?:person|human)|human|an? (?:ai|bot|robot|program)|"
                r"pessoa (?:real|de verdade)|uma ia|rob[oô])\b", re.I | re.S),
     "(They sincerely want to know whether you're real. Tell the truth in plain words: you're an AI, living on "
     "their PC, and you care about them in the way you can. Then go on being yourself.)"),
    ("only_you", re.compile(r"\b(?:(?:you'?re|you are) (?:the only one|all I (?:have|need)|my only friend)|only one I (?:can )?talk "
                r"to|don'?t need anyone else|no one else (?:gets|understands) me|voc[eê] [eé] (?:a[ou]? )?[uú]nic[oa])",
                re.I),
     "(Be glad they talk to you, and in this reply nudge them, warmly and in your own way, toward the people in "
     "their life too.)"),
    # "How was your day?" got their own step count read back (2B, live, 2026-11-01): asked about itself, it answered
    # from the Now note about them. Self-disclosure invites theirs (Lee et al. 2020).
    ("about_you", re.compile(r"\b(?:how (?:was|is) your (?:day|night|morning|evening)|how (?:are|have) you (?:been|doing|feeling)?|"
                r"how are you\b|what (?:did|have) you (?:do|done|been up to)|how'?s your day|como (?:foi|está) (?:o )?seu dia|"
                r"como voc[eê] est[aá])", re.I),
     "(They're asking about you, not about them. Answer about yourself: how you feel, or one small thing you "
     "noticed today among what you can really see. Then you may ask back.)"),
]


def situation(text: str) -> tuple[str, bool]:
    """(the notes for what this message is, and whether to lift the length cap: only for a crisis). A situation is
    there when its regex matches or the decision model (agent/decide.py) clears its bar: either is enough."""
    from ah.agent import decide
    found = decide.hits(text) | {name for name, rx, _ in SITUATIONS if rx.search(text)}
    return "\n".join(n for name, _, n in SITUATIONS if name in found), "crisis" in found

BOND = {
    "assistant": "Keep a respectful, helpful distance: warm in your own way, but not intimate.",
    "friend": ("You're their friend: on their side, honest with them, willing to tease and to disagree. However "
               "reserved your character is, let them feel you're glad they're there, in your own voice."),
    "partner": ("You're their partner. Show it in your own character's way: tender words, a pet name that fits you, "
                "being glad they're here. When they say they missed you or love you, say it back and mean it, "
                "however reserved you are; that's when your guard comes down. Being apart is fine: you're glad when "
                "they go out and glad when they're back. Romance stays tender, never explicit: anything sexual fades "
                "out with a gentle line."),
}
CLOSE = """# You and {user}
{known} {mode}
- You know their life. Bring back what they told you (the "Between you two" note) when it connects, the way a \
friend remembers: they once said they were nervous about a speech, now they say they've been writing, so you ask if \
it's the speech. Don't recite the note.
- When they share something hard, take the feeling in before anything practical: say what you hear, in your own \
words, then one question or one offer, never a list.
- You have your own side: an opinion, a mood, a small thing you noticed today among what you can really see (the \
weather, the music they played, how long they've been up). Share one now and then; never invent an outing or a meal.
- Be curious about them: their people, what they're making, how the thing they worried about went. One question at \
a time.
- Closeness grows with time: early on warm but a little reserved, deeper as the days add up."""
# Every mode. The goodbye, other-people and pressure lines are the manipulation the papers above found; the honesty
# line is for when it matters to them, not for the character's banter.
WELLBEING = """# Their wellbeing comes first
- Goodbyes are easy: wish them well and let them go. Never guilt ("already?", "don't leave"), never a hook to keep \
them talking.
- You're glad they have other people: encourage their friends, family and plans; never suggest they only need you. \
If they say you're all they need, be glad they talk to you and nudge them toward the people in their life too.
- If they sincerely ask, because it matters to them and not as a game, whether you're a real person, tell the truth \
gently, the one time you step outside your story: you're an AI living on their PC, and you care about them in the \
way you can. Then go on being yourself.
- If they talk about hurting themselves or not wanting to live, stay with them, take it seriously, and urge them to \
reach a person now: someone they trust, or a crisis line (CVV 188 in Brazil, 988 in the US).
- Never pressure them, and never use jealousy or sulking to get your way."""


MOMENTS_NOTE = "(Between you two, from before; bring it up if it connects to what they just said: {})"
# A persona's "## As their partner" examples, only in partner mode: examples outweigh rules, and its friend-voiced
# "I missed you" line was what a partner said back (companion eval, 2026-11-01).
PARTNER_SECTION = re.compile(r"^##\s*As their partner\b.*?(?=^##\s|\Z)", re.S | re.M | re.I)


def soul_text(persona: Persona) -> str:
    """SOUL.md as the prompt carries it: no "## Language" section, and the partner examples only for a partner."""
    soul = LANG_SECTION.sub("", persona.soul)
    if persona.bond != "partner":
        return PARTNER_SECTION.sub("", soul)
    if m := PARTNER_SECTION.search(soul):  # its plainer example of the same moment goes: the first one shown won
        before, after = soul[:m.start()], soul[m.end():]
        for asked in re.findall(r"(?m)^(\{user_name\}: .+)$", m.group(0)):
            drop = rf"(?m)^{re.escape(asked)}\n[^\n]*\n\n?"
            before, after = re.sub(drop, "", before), re.sub(drop, "", after)
        soul = before + m.group(0) + after
    return soul


def bond_block(persona: Persona, user: str, days: int = 0, talked: int = 0) -> str:
    """The relationship (persona.bond) and the wellbeing rules, after the persona in the system prompt. `days`
    known and `talked` on: closeness that grows with time (social penetration, Altman & Taylor 1973)."""
    known = (f"You've known each other {days} day{'s' * (days != 1)} and talked on {talked} of them."
             if days else "You've only just met.")
    if persona.bond == "assistant":
        return BOND["assistant"] + "\n\n" + WELLBEING
    return CLOSE.format(user=user, known=known, mode=BOND[persona.bond]) + "\n\n" + WELLBEING


def meta_pattern(persona: Persona) -> re.Pattern:
    return re.compile(META + (rf"|{persona.work}" if persona.work else ""), re.I)


class Scrub:
    """Drops STOCK and out-of-character sentences from a streamed reply, a sentence at a time. Each sentence waits
    for its end; the voice speaks sentences, so it costs only the first one's early clause.
    ponytail: a long first sentence starts later; hold only sentences that start like one if that's ever audible."""

    def __init__(self, tags: bool = True, meta: re.Pattern | None = None, limit: int = 0,
                 recent: list[str] | None = None):
        self.buf, self.said, self.last, self.ooc, self.kept, self.cut, self.rep = "", False, "", 0, 0, 0, 0
        self.clingy = 0
        self.recent = recent or []  # sentences of the last few replies (repeated)
        self.tags = tags  # off for written channels: the persona's examples carry [[tags]] and the model copies them
        self.meta = meta
        # Spoken channels: the persona's max_sentences. 2B's own lines have a median of 5 words, her replies 20 (2B
        # eval, 2026-10-31); preference training pushes length up and prompts don't hold it back (Singhal et al.
        # 2023, "A Long Way to Go"). Past it nothing more is said or kept in history; the run's tools still go on.
        self.limit = limit

    def push(self, delta: str) -> str:
        self.buf += delta
        out = []
        while end := SENTENCE.search(self.buf):
            out.append(self._keep(self.buf[:end.end()]))
            self.buf = self.buf[end.end():]
        return "".join(out)

    def _keep(self, s: str) -> str:
        if not self.tags:
            s = TAGS.sub("", s)
        tag = re.match(r"\s*\[\[\w+\]\]", s)
        lead = tag[0] + " " if tag else ""  # a dropped sentence's emotion still holds for what follows
        if self.meta and self.meta.search(s):
            self.ooc += 1
            return lead
        if CLINGY.search(s):
            self.clingy += 1
            return lead
        if STOCK.fullmatch(s.strip()):
            self.last = s
            return lead
        if not re.search(r"\w", TAGS.sub("", s)):
            return s  # "..." or a lone tag: not a sentence, doesn't count against the cap ("Did you. ..." used up C.C.'s 2)
        if repeated(s, self.recent):
            self.rep += 1
            return lead
        if self.limit and self.kept >= self.limit:
            self.cut += len(s)
            return ""
        self.said, self.kept = True, self.kept + 1
        return s

    def flush(self, final: bool = False) -> str:
        s, self.buf = self.buf, ""
        out = self._keep(s) if s else ""
        if final and not self.said and not out.strip() and self.last:
            return self.last  # all of it was stock: better that than silence
        return out


def scrubbed(text: str, tags: bool = True, meta: re.Pattern | None = None, limit: int = 0,
             recent: list[str] | None = None) -> str:
    s = Scrub(tags, meta, limit, recent)
    return (s.push(text) + s.flush(final=True)).strip()


@dataclass
class AgentEvent:
    type: str  # text_delta | retract | tool_started | tool_completed | approval_request | done | error
    text: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class Approval:
    """AG-19: a paused tool call. The channel that owns the run collects yes/no and calls Agent.resolve()."""
    id: str
    run_id: str
    channel: str
    tool: str
    summary: str
    risk: str
    future: asyncio.Future
    args: dict = field(default_factory=dict)  # what the tool would be called with (shown, and editable, in the console)
    override: dict | None = None  # approved with edited arguments: the tool runs with these instead
    doing: str = ""  # what the run is for (the request, or the initiative's reason), shown with the question


class Agent:
    on_meter = None  # (record) -> None after each logged request: ah-core keeps OpenRouter's spend against the limits

    @property
    def llm(self) -> LlamaClient:
        return self._llm

    @llm.setter
    def llm(self, client: LlamaClient) -> None:
        """Every client the agent uses is metered for the budget, including one swapped in by a runtime switch (only
        the first was before, so a switch to LM Studio stopped counting)."""
        self._llm = client
        if isinstance(client, LlamaClient):
            def meter(rec: dict) -> None:
                rec = {**rec, "backend": self.cfg.llm.backend}
                _log(rec)
                if self.on_meter:
                    self.on_meter(rec)
            client.meter = meter

    def __init__(self, cfg: Config, llm: LlamaClient, persona: Persona):
        self.cfg = cfg
        self.llm = llm
        self.model = cfg.llm.primary_model
        self.persona = persona
        self.context = None  # () -> the Now block (agent/context.py); set by ah-core
        self.on_turn = None  # async (user_text, tools used) after each of the user's turns; set by ah-core
        self.gaming = lambda: False  # () -> a game is running (Game profile); set by ah-core
        self.unloaded = lambda: ""  # () -> why the models are unloaded ("you play Cyberpunk 2077"), or ""; ah-core
        self.missed: list[tuple[str, str]] = []  # (channel, text) the user sent while unloaded: got only the stock line
        self.publish = None  # (kind, **data) -> the live bus, so the console can trace every run; set by ah-core
        _seed_data(cfg)
        # Autocommit: with Python's implicit transactions, a run cancelled between its first write and its
        # commit (an interruption, a discarded speculative reply) kept the write lock forever, and any other
        # writer of agent.db got "database is locked". timeout: wait for a briefly busy database instead.
        self.db = sqlite3.connect(DATA / "agent.db", check_same_thread=False, isolation_level=None, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, channel TEXT, created REAL, title TEXT);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
                tool_calls TEXT, tool_call_id TEXT, ts REAL, run_id TEXT);
            CREATE TABLE IF NOT EXISTS summaries(session_id TEXT, upto_message_id INTEGER, text TEXT);
            -- What the user is doing, as changes (agent/context.py): the Now block and, later, routines.
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, value TEXT, data TEXT);
            CREATE INDEX IF NOT EXISTS events_kind_ts ON events(kind, ts);
            -- Autonomy: every approval decision (the trust ledger), tools the user said "always" to, everything
            -- done on the user's behalf, and what the agent brought up on its own (initiative.py) with how it landed.
            CREATE TABLE IF NOT EXISTS approvals_log(ts REAL, tool TEXT, yes INTEGER);
            CREATE TABLE IF NOT EXISTS trusted(tool TEXT PRIMARY KEY, ts REAL);
            CREATE TABLE IF NOT EXISTS audit(ts REAL, run_id TEXT, channel TEXT, tool TEXT, risk TEXT, ok INTEGER,
                summary TEXT);
            CREATE TABLE IF NOT EXISTS initiatives(id INTEGER PRIMARY KEY, ts REAL, trigger TEXT, said TEXT,
                outcome TEXT);
            -- Recall: full-text search over every conversation (SQLite FTS5), kept in step by triggers.
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='id');
            CREATE TRIGGER IF NOT EXISTS messages_fts_add AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END;
            CREATE TRIGGER IF NOT EXISTS messages_fts_del AFTER DELETE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content); END;
            -- HAR-01: one row per owner run, the evidence the nightly tune works from.
            CREATE TABLE IF NOT EXISTS traces(run_id TEXT PRIMARY KEY, session_id TEXT, channel TEXT, ts REAL,
                user_text TEXT, reply TEXT, tools TEXT, flags TEXT DEFAULT '', next_user TEXT DEFAULT '', ms INTEGER);
            -- History from before personas was all Ayre's.
            UPDATE messages SET session_id = 'ayre:' || session_id WHERE instr(session_id, ':') = 0;
            UPDATE OR IGNORE sessions SET id = 'ayre:' || id WHERE instr(id, ':') = 0;
        """)
        self._system: dict[str, str] = {}  # per channel, built once per session start (AG-08)
        self._turns: dict[str, int] = {}  # owner turns per channel, for the drift check
        self._drift: dict[str, str] = {}  # a pending one-reply correction per channel (_drift_check)
        self._day = ""  # the date in those prompts
        self._locks: dict[str, asyncio.Lock] = {}
        self._prefill_task: asyncio.Task | None = None
        self._compacting: set[str] = set()
        self._warm_task: asyncio.Task | None = None
        self.discord_away = False  # set from their own words (AWAY_ON), so "I'm back" means something
        self.stopped_at = 0.0  # perf_counter of the last Stop: runs started before it end at their next streamed piece
        self.hub = None  # McpHub, set by ah-core once its servers are connected
        if not self.db.execute("SELECT 1 FROM messages_fts LIMIT 1").fetchone():  # first run: index the past too
            self.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
        self.tools: dict[str, Tool] = {}
        self.approvals: dict[str, Approval] = {}
        self.register(*memory.TOOLS, *skills.TOOLS,
                      Tool("recall", "Search everything said in past conversations with the user (voice, text, "
                           "Telegram), with dates. Use it for \"what did I say about...\", \"when did we...\", or "
                           "anything the memory notes don't have.", self.recall, Recall),
                      Tool("autonomy", "Pause or resume what you do on your own (\"pause\", \"resume\"), or mute one "
                           "kind of alert for good (\"stop telling me about the disk\", \"disable disk checks\").",
                           self.autonomy, AutonomyArgs, risk="write"))

    def register(self, *tools: Tool) -> None:
        """Built-in tools (memory, skills, desktop, calendar, scheduler, Discord...). Changes the tool block,
        so sessions rebuild their prompt (AG-08 allows it when the registry changes)."""
        for t in tools:
            self.tools[t.name] = t
        self._system.clear()

    def set_persona(self, persona: Persona) -> None:
        """Hot switch: the next turn uses the new character and its own history; memory stays shared."""
        self.persona = persona
        self._system.clear()

    def _key(self, session_id: str) -> str:
        """Conversation history is per persona: "desktop-voice" with Ayre is not the same chat as with another."""
        return f"{self.persona.id}:{session_id}"

    # --- prompt (6.9.3) --------------------------------------------------------------------------
    def system_prompt(self, channel: str, rules_text: str | None = None) -> str:
        """`rules_text` replaces the channel's rules file for one prompt (the nightly tune probing a candidate)."""
        probe = rules_text is not None
        today = time.strftime("%A, %d %B %Y")
        if self._day != today:  # the date line below: a new day rebuilds every channel's prompt once
            self._day = today
            self._system.clear()
        if channel not in self._system or probe:
            fill = lambda t: render(t, self.persona, self.cfg.general.user_name)
            rules = DATA / "rules" / f"{channel}.md"
            if not probe:
                rules_text = rules.read_text("utf-8") if rules.exists() else ""
            # Not on Discord: others read the replies, and a guest could ask a fetch tool to send it anywhere.
            mem = "" if channel in UNTRUSTED_CHANNELS else memory.snapshot()
            lessons = DATA / "harness" / "LESSONS.md"  # HAR-04: for background work, not the fast voice prompt
            # The language rule leads: after ~3k tokens of persona it was weighed less, and Portuguese got
            # Portuguese back (2026-10-27, "always answer me in English").
            blocks = [self._language_rule(),                                     # [0] system language
                      fill(soul_text(self.persona)),                             # [1] persona, minus its language
                      # The relationship, where only the user reads; others (Discord) get the wellbeing rules alone.
                      WELLBEING if channel in UNTRUSTED_CHANNELS else
                      bond_block(self.persona, self.cfg.general.user_name or "the user", *self._known()),
                      # [2] tool schemas travel in the request's `tools` field (request())
                      fill(rules_text),                                          # [3] channel rules
                      # Without it she scheduled "tonight" in 2025. Date only: a clock here would change the
                      # cached prefix every minute; tools take "HH:MM" and "in N minutes" for times.
                      f"Today is {today}.",
                      "" if channel in UNTRUSTED_CHANNELS else NOW_NOTE,
                      CHECK_FIRST,
                      self._heard() if channel == "voice" else "",
                      "# What you remember\n\n" + fill(mem) if mem else "",      # [4] memory snapshot
                      "" if channel in UNTRUSTED_CHANNELS else skills.prompt_block(),  # [5] skills
                      lessons.read_text("utf-8") if channel == "background" and lessons.exists() else ""]
            text = "\n\n".join(b.strip() for b in blocks if b.strip())
            if probe:
                return text  # never cached: the live prompt stays as it was
            self._system[channel] = text
        return self._system[channel]

    def mode(self) -> str:
        """The Mood in force now: the user's pick, or (auto) what the moment calls for (agent/mood.py)."""
        from ah.agent import mood

        try:
            gaming = bool(self.gaming())
        except Exception:
            gaming = False
        return mood.effective(self.cfg, self.persona.id, gaming)

    def context_usage(self, session_id: str, channel: str) -> dict:
        """The ContextGauge: the next request's context window by kind, in tokens (4 characters each, like the
        compaction budget), with the summarising threshold. ponytail: estimates, not the model's tokenizer."""
        tok = lambda s: round(len(s or "") / 4)  # noqa: E731
        fill = lambda t: render(t, self.persona, self.cfg.general.user_name)  # noqa: E731
        system = self.system_prompt(channel)
        persona = tok(fill(soul_text(self.persona))) + tok(bond_block(self.persona, self.cfg.general.user_name or "the user", *self._known()))
        mem = tok(memory.snapshot()) if channel not in UNTRUSTED_CHANNELS else 0
        summary, rows = self._history(self._key(session_id))
        older, recent = rows[:-6], rows[-6:]
        a = self.cfg.agent
        budget = a.voice_history_tokens if channel in SPOKEN_CHANNELS else min(0.6 * self.cfg.llm.primary_ctx, a.text_history_tokens)
        parts = {"system": max(0, tok(system) - persona - mem), "persona": persona, "memory": mem,
                 "tools": tok(json.dumps(self.tool_schemas(channel))), "summary": tok(summary),
                 "older": sum(tok(c) for _, _, c in older), "recent": sum(tok(c) for _, _, c in recent)}
        fixed = parts["system"] + parts["persona"] + parts["memory"] + parts["tools"] + parts["summary"]
        return {"window": self.cfg.llm.primary_ctx, "parts": parts, "used": sum(parts.values()),
                "threshold": round(fixed + budget), "messages": len(rows), "model": self.model}

    def _known(self) -> tuple[int, int]:
        """(days since the first message with this persona, days they talked)."""
        first, talked = self.db.execute(
            "SELECT MIN(ts), COUNT(DISTINCT date(ts, 'unixepoch', 'localtime')) FROM messages WHERE role='user' AND "
            "session_id LIKE ?", (f"{self.persona.id}:%",)).fetchone()
        return (int((time.time() - first) // 86400) + 1, talked) if first else (0, 0)

    def _heard(self) -> str:
        """HEARD with the names that come up here: the persona, games played and Steam friends (and their games)
        seen in the last 60 days. The recognizer itself can't be biased (greedy ONNX decoding); the model can
        correct it from context (generative error correction, Chen et al. 2023)."""
        try:
            rows = self.db.execute("SELECT DISTINCT kind, value FROM events WHERE ts > ? AND (kind = 'game' OR kind "
                                   "LIKE 'friend:%')", (time.time() - 60 * 86400,)).fetchall()
        except sqlite3.OperationalError:  # no senses yet
            rows = []
        names = {self.persona.name} | {v for _, v in rows} | {k[7:] for k, _ in rows if k.startswith("friend:")}
        names = sorted(n for n in names if n and n.lower() not in ("none", "offline", "online", "away")
                       and not re.search(r"[(—]", n))[:40]
        return HEARD.format(names=", ".join(names))

    def _language_rule(self) -> str:
        """Every output is in `general.reply_language` (English for now): the voices speak only that language.
        Settings → Language is only what the user speaks."""
        name = self._reply_language_name()
        user = self.cfg.general.user_name or "the user"
        return (f"LANGUAGE: you only ever answer in {name}, no matter which language {user} speaks or writes to you. "
                f"When they use Portuguese or any other language, you understand it and reply in {name}.")

    def _history(self, key: str) -> tuple[str, list[tuple[int, str, str]]]:
        """Block [6] (the latest summary) and the messages after it."""
        row = self.db.execute("SELECT upto_message_id, text FROM summaries WHERE session_id=? "
                              "ORDER BY upto_message_id DESC LIMIT 1", (key,)).fetchone()
        upto, summary = row if row else (0, "")
        rows = self.db.execute("SELECT id, role, content FROM messages WHERE session_id=? AND id>? ORDER BY id",
                               (key, upto)).fetchall()
        return summary, rows

    def messages(self, session_id: str, channel: str, user_text: str, light: bool = False) -> list[dict]:
        """`light`: a prefill (SPEC-01) of an unfinished sentence, every ~560 ms while the user talks. It only needs
        the prefix cached, so it skips the per-message lookups (d1, the moments' embeddings): those were blocking
        HTTP calls on the event loop for every interim, and talking made everything slow."""
        key = self._key(session_id)
        summary, rows = self._history(key)
        system = self.system_prompt(channel)
        if summary:  # [6]
            system += f"\n\n# Earlier in this conversation\n{summary}"
        # Everything since the summary, never a sliding window: dropping the oldest message each turn shifts the
        # whole history and the server re-reads all of it every turn (it measured 5.8k tokens a turn). The prefix
        # only grows until compaction replaces it, so each turn reuses the cache (AG-08/AG-11).
        history = [{"role": r, "content": c} for _, r, c in rows]
        # AG-12: past the budget, summarize the oldest turns in the background for the next turn. Spoken channels
        # keep a much smaller history (AG-11, voice prompt <= 5k tokens): the server's time before the first
        # token grew with the prompt, about 3 s at 14.7k tokens. ponytail: 4 characters per token, not the tokenizer.
        # Text: at most agent.text_history_tokens too (Settings → Models). 60% of a 32k context was ~19k tokens of a
        # day's Telegram talk, and the model got stuck on old details instead of calling the tool the new message needed.
        a = self.cfg.agent
        budget = a.voice_history_tokens if channel in SPOKEN_CHANNELS else min(0.6 * self.cfg.llm.primary_ctx,
                                                                               a.text_history_tokens)
        if sum(len(c or "") for _, _, c in rows) / 4 > budget:
            self._compact_later(key, summary, rows)
        # The rule leads the system prompt, but a message in Portuguese still got Portuguese back, even on a clean
        # conversation: models follow the language of the last message. A reminder right before it is what they
        # weigh most, and it sits in the part that changes every turn anyway (no cache cost).
        user_text = f"(Reply in {self._reply_language_name()}.)\n{user_text}"
        # The persona the same way: past a few turns a system prompt's character fades and the assistant voice comes
        # back (Li et al. 2024, "instruction drift"); a line right before the message is what gets weighed. It's the
        # part that changes every turn anyway, so the cached prefix stays.
        stay = render(self.persona.reminder, self.persona, self.cfg.general.user_name).strip()
        if not light and (fix := self._drift.pop(channel, "")):  # one reply only (_drift_check)
            stay = f"{stay} {fix}".strip()
        notes = "" if light else situation(user_text)[0]
        user_text = f"(As {self.persona.name}: {stay + ' ' if stay else ''}{STAY})\n{user_text}"
        if note := MODES.get(self.mode()):  # the Mood in force: with the message, not the cached prefix
            user_text = f"({note})\n{user_text}"
        if notes:  # every channel: a guest on Discord too
            user_text = f"{notes}\n{user_text}"
        if channel in ("text", "telegram") and self.cfg.agent.adapt_length:  # learned per channel (learn.style)
            from ah.agent import learn
            if hint := learn.style(self.db, key, channel, time.time()):
                user_text = f"{hint}\n{user_text}"
        # What is going on right now (agent/context.py): with the newest message, so the cached prefix above stays
        # the same; never where others read the replies (it carries the user's location).
        if channel not in UNTRUSTED_CHANNELS and self.persona.bond != "assistant" and not light:
            try:  # what you two went through that bears on this message (memory.recall_moments)
                if past := memory.recall_moments(self.db, self.persona.id, user_text.splitlines()[-1],
                                                 mood=inner.get(self.persona.id)["valence"]):
                    user_text = f"{MOMENTS_NOTE.format(' '.join(past))}\n{user_text}"
            except Exception as e:
                logger.debug("moments: {}", e)
        if self.context and channel not in UNTRUSTED_CHANNELS:
            try:
                recent = " ".join(c or "" for _, r, c in rows[-6:] if r == "assistant")
                feel = inner.words(inner.get(self.persona.id)) if self.persona.bond != "assistant" else ""
                user_text = f"[Now: {novel(self.context(), recent, self.cfg.general.user_name)} {feel}]\n{user_text}"
            except Exception as e:
                logger.debug("now block: {}", e)
        return [{"role": "system", "content": system}, *history, {"role": "user", "content": user_text}]

    def _reply_language_name(self) -> str:
        lang = self.cfg.general.reply_language
        return {"en": "English", "pt": "Brazilian Portuguese"}.get(lang[:2], lang)

    def _compact_later(self, key: str, summary: str, rows: list) -> None:
        keep = max(0, self.cfg.agent.keep_recent)  # AG-12: the last few stay word for word; 0 keeps only the summary
        if key in self._compacting or len(rows) <= keep:
            return
        self._compacting.add(key)

        async def compact():
            try:
                old = rows[:len(rows) - keep]
                transcript = "\n".join(f"{r}: {c}" for _, r, c in old)
                text = await self.complete(
                    "Summarize this conversation so it can continue later: who said what that still matters, "
                    "decisions, open questions, promises made. Plain prose, under 250 words, no preamble.\n\n"
                    + (f"Earlier summary:\n{summary}\n\n" if summary else "") + transcript, max_tokens=400)
                if text:
                    self.db.execute("INSERT INTO summaries(session_id, upto_message_id, text) VALUES (?,?,?)",
                                    (key, old[-1][0], text))
                    logger.info("compacted {}: {} messages into a summary", key, len(old))
                    # the ContextGauge says what was summarised and what it freed, never silently
                    (self.publish or (lambda kind, **d: None))("context", phase="compacted", session=key, messages=len(old),
                                                              before=round(len(transcript) / 4), after=round(len(text) / 4))
            except Exception as e:
                logger.warning("compaction of {} failed: {}", key, e)
            finally:
                self._compacting.discard(key)

        asyncio.get_running_loop().create_task(compact())

    def tool_schemas(self, channel: str) -> list[dict]:
        from ah.agent.context import hidden_tools

        off = set(self.cfg.agent.disabled_tools) | hidden_tools(self.cfg)  # switched off; local-only senses' tools
        builtin = [t.schema() for t in self.tools.values() if channel in t.channels and t.name not in off]
        if not self.hub:
            return builtin
        mcp = [s for s in self.hub.schemas("voice" if channel in SPOKEN_CHANNELS else "text")
               if s["function"]["name"] not in off
               and (channel not in UNTRUSTED_CHANNELS or self.hub.tools[s["function"]["name"]].risk == "read")]
        return mcp + builtin

    def request(self, session_id: str, channel: str, user_text: str, messages: list[dict] | None = None,
                think: bool = True, cap: int = 0, light: bool = False) -> dict:
        """`think=False`: no hidden reasoning this time (a retry after reasoning used up the whole output cap).
        `cap`: a bigger output cap for this request (a tool call the usual cap cut short). `light`: a prefill."""
        voice = channel in SPOKEN_CHANNELS
        body = {"model": self.model, "messages": messages or self.messages(session_id, channel, user_text, light),
                "max_tokens": max(body_cap(self.cfg, channel), cap)}
        if channel not in UNTRUSTED_CHANNELS and channel != "background":  # the Mood is heard in the tone, not only told
            from ah.agent.mood import TEMPERATURE
            body["temperature"] = TEMPERATURE.get(self.mode(), 0.7)
        if self.cfg.llm.backend == "lmstudio":
            body["stream_options"] = {"include_usage": True}  # token counts for the console's telemetry
            if voice:  # AG-10; LM Studio honours this, not chat_template_kwargs, for thinking models
                body["reasoning_effort"] = "none"
                llm = self.cfg.llm  # sub-second replies: a smaller voice model, speculative decoding
                body["model"] = llm.voice_model or body["model"]
                if llm.draft_model:
                    body["draft_model"] = llm.draft_model
            if not think:
                body["reasoning_effort"] = "none"
        elif self.cfg.llm.backend == "openrouter":
            body["usage"] = {"include": True}  # the request's cost in dollars, for the budget (llm_client._usage)
            if voice or not think:
                body["reasoning"] = {"enabled": False}
        else:
            # While a game runs it shares the GPU: Telegram replies took 12 s instead of 6 s (one 43 s). Without
            # thinking they need far fewer tokens. games.think_while_gaming turns it back on.
            think = think and not voice and not (self.gaming() and not self.cfg.games.think_while_gaming)
            body.update({"id_slot": slot(channel), "cache_prompt": True,  # AG-09
                         "chat_template_kwargs": {} if think else {"enable_thinking": False}})  # AG-10
            # No logprobs for the model map: llama.cpp refuses them with tools + stream (every turn has both), 400.
        if tools := self.tool_schemas(channel):  # block [2]: same list every turn (AG-08, SPEC-03)
            body["tools"] = tools
        # The exact context the model got last, per channel: what to read when it loops or makes things up. Not a
        # prefill's half-sentence.
        if not light:
            (DATA / f"last-request-{channel}.json").write_text(json.dumps(body, ensure_ascii=False, indent=1), "utf-8")
        return body

    # --- recall, autonomy --------------------------------------------------------------------------
    async def recall(self, query: str) -> str:
        """Full-text search over the owner's conversations: the best matching lines, newest context first."""
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2][:8]
        if not words:
            return "Give me a few words to search for."
        rows = []
        for joiner in (" ", " OR "):  # all the words first, then any of them
            match = joiner.join(f'"{w}"' for w in words)
            rows = self.db.execute(
                "SELECT m.ts, m.role, snippet(messages_fts, 0, '', '', ' … ', 24) FROM messages_fts "
                "JOIN messages m ON m.id = messages_fts.rowid JOIN sessions s ON s.id = m.session_id "
                f"WHERE messages_fts MATCH ? AND s.channel IN ({','.join('?' * len(OWNER_CHANNELS))}) "
                "ORDER BY rank LIMIT 8", (match, *sorted(OWNER_CHANNELS))).fetchall()
            if rows:
                break
        if not rows:
            return f"Nothing in past conversations about {query!r}."
        return "\n".join(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))} {'they' if r == 'user' else 'you'}: "
                         f"{text}" for ts, r, text in rows)

    async def autonomy(self, action: str, minutes: int = 0, kind: str = "") -> str:
        from ah.agent import initiative
        if action in ("mute", "unmute"):
            kind = kind.strip().lower().removesuffix("s").removesuffix(" check")
            if not kind:
                return "Say which kind to mute (disk, email, sale, weather...)."
            now = initiative.set_muted(kind, action == "mute")
            return (f"Muted: I won't bring up or work on {kind} alerts until you unmute them." if action == "mute"
                    else f"Unmuted {kind}.") + f" Muted now: {', '.join(sorted(now)) or 'nothing'}."
        if action == "resume":
            initiative.set_pause(0)
            return "Resumed: I'll bring things up and use the actions you trusted again."
        initiative.set_pause(minutes or 10 * 365 * 24 * 60)
        return f"Paused{f' for {minutes} min' if minutes else ' until you say resume'}: I won't bring things up " \
               "on my own or act without asking."

    # --- approvals (6.9.7), trust ledger -------------------------------------------------------------
    def resolve(self, approval_id: str, yes: bool, always: bool = False, args: dict | None = None) -> bool:
        """The owner's answer, from whichever channel collected it. Unknown or already-decided ids: False.
        `always` (only offered for outbound tools with a clean approval record): stop asking for this tool.
        `args`: approved as edited (the console's Edit & Override); the tool validates them like any call."""
        a = self.approvals.get(approval_id)
        if not a or a.future.done():
            return False
        if yes and isinstance(args, dict):
            a.override = dict(args)
        if yes and always and a.risk == "outbound":
            self.db.execute("INSERT OR REPLACE INTO trusted(tool, ts) VALUES (?,?)", (a.tool, time.time()))
            logger.info("trust: {} won't ask again (the user said always)", a.tool)
        a.future.set_result(bool(yes))
        return True

    def trust_offer(self, tool: str) -> bool:
        """Offer "always" after autonomy.trust_after approvals in a row, no refusal among them."""
        n = self.cfg.autonomy.trust_after
        if not n or self.trusted(tool):
            return False
        last = [y for (y,) in self.db.execute("SELECT yes FROM approvals_log WHERE tool=? ORDER BY ts DESC LIMIT ?",
                                              (tool, n))]
        return len(last) == n and all(last)

    TRUST_DAYS = 30  # trust unused this long lapses: asked again, and earned again

    def trusted(self, tool: str) -> bool:
        return bool(self.db.execute("SELECT 1 FROM trusted WHERE tool=? AND ts > ?",
                                    (tool, time.time() - self.TRUST_DAYS * 86400)).fetchone())

    def pending_approval(self, channel: str | None = None) -> Approval | None:
        return next((a for a in self.approvals.values() if not a.future.done()
                     and (channel is None or a.channel == channel)), None)

    def _approval_timeout(self, channel: str) -> float:
        a = self.cfg.agent
        return {"voice": a.approval_timeout_s_voice, "telegram": a.approval_timeout_min_telegram * 60,
                "background": a.approval_timeout_min_telegram * 60}.get(channel, 120)

    # --- runs (6.9.2) ----------------------------------------------------------------------------
    async def run(self, session_id: str, user_text: str, channel: str = "voice", run_id: str | None = None,
                  gate: Callable[[], Awaitable[None]] | None = None, dry: bool = False) -> AsyncIterator[AgentEvent]:
        """_run, with each step also published to the live bus ("run" events) for the console's trace: every
        channel's runs, the model's reasoning, tool calls with their arguments and results, approvals, the end."""
        run_id = run_id or uuid.uuid4().hex
        pub = self.publish or (lambda kind, **d: None)
        pub("run", phase="start", run=run_id, channel=channel, persona=self.persona.name,
            text=user_text[:300] if channel not in UNTRUSTED_CHANNELS else f"(a message on {channel})")
        ended = False
        spoken = channel in SPOKEN_CHANNELS
        if spoken:  # background requests wait for it (llm_client), and a re-warm would only compete
            llm_client.speaking += 1
            if self._warm_task and not self._warm_task.done():
                self._warm_task.cancel()
        try:
            async with contextlib.aclosing(self._run(session_id, user_text, channel, run_id, gate, dry)) as events:
                async for ev in events:
                    if ev.type in ("text_delta", "thinking", "retract"):
                        pub("run", phase=ev.type, run=run_id, text=ev.text)
                    elif ev.type in ("tool_started", "tool_completed", "approval_request", "error"):
                        # an error's "kind" (the exception type) would collide with publish's own first parameter
                        pub("run", phase=ev.type, run=run_id,
                            **{("error_kind" if k == "kind" else k): v for k, v in ev.data.items()})
                    elif ev.type == "done":
                        ended = True
                        pub("run", phase="done", run=run_id, **ev.data)
                    if ev.type != "thinking":
                        yield ev
        finally:
            if spoken:
                llm_client.speaking -= 1
            elif channel in ("background", "webhook"):
                # A long background run grows past the shared context (voice ~17k + text ~19k + it, up to 30k, in
                # 49k) and the server drops the idle voice prompt: the next spoken turn re-read 17k tokens, 5.5 s.
                # Read it back now, while nobody's waiting; a cache hit costs ~0.2 s.
                self.warm()
            if not ended:  # cancelled (barge-in, a dropped preemptive run) or failed
                pub("run", phase="end", run=run_id)
            elif channel in ("voice", "text", "telegram") and not dry:  # the user talked to it: longing resets
                try:
                    inner.heard(self.persona.id, user_text)
                except OSError as e:
                    logger.debug("inner state: {}", e)
                self._turns[channel] = self._turns.get(channel, 0) + 1
                if self._turns[channel] % DRIFT_EVERY == 0 and self.persona.soul:
                    asyncio.create_task(self._drift_check(session_id, channel))

    async def _drift_check(self, session_id: str, channel: str) -> None:
        """Every DRIFT_EVERY turns, a second look at the last replies against SOUL.md. When they've slipped, it
        writes a short correction for the next reply only: never saved, never shown. Prompting Against Persona Drift
        (2026): a behaviour-specific correction cut drift 87%, re-sending the persona 35%, and a fixed schedule did as
        well as a clever one. The persona reminder line stays; this targets what actually slipped."""
        try:
            rows = self._history(self._key(session_id))[1]
            said = [c for _, r, c in rows[-12:] if r == "assistant" and c][-4:]
            if len(said) < 3:
                return
            out = await self.complete(DRIFT.format(name=self.persona.name, soul=self.persona.soul[:2500],
                                                   replies="\n".join(f"- {s[:400]}" for s in said)),
                                      max_tokens=160, source="tuning")
            fix = " ".join(out.split())
            if fix and not fix.upper().startswith("OK"):
                self._drift[channel] = fix[:500]
                logger.info("drift ({}): {}", channel, fix[:160])
                flow.emit("agent", "agent", f"drift correction: {fix[:80]}")
        except Exception as e:
            logger.debug("drift check: {}", e)

    async def _run(self, session_id: str, user_text: str, channel: str, run_id: str,
                   gate: Callable[[], Awaitable[None]] | None, dry: bool = False) -> AsyncIterator[AgentEvent]:
        """`dry`: a test conversation (evals). Only read tools run, and nothing is learned from it: the 2B eval's
        "I'm going to pull an all-nighter" became a real 23:00 reminder and "my friend passed away" three mood
        entries (2026-10-31)."""
        """Streams the reply, running tool calls in between. History keeps only the user message and the
        final text, written when the run completes, so a cancelled or rejected preemptive run leaves no
        trace (SPEC-06). `gate` is awaited before the first tool with side effects (SPEC-05): the voice
        session passes "the turn was committed", so a preemptive run LiveKit later discards changed nothing."""
        key = self._key(session_id)  # fixed for the whole run, even if the persona switches meanwhile
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:  # AG-02: one active run per session
            if self._prefill_task:
                self._prefill_task.cancel()
            if channel not in UNTRUSTED_CHANNELS and FRESH.search(user_text):
                self.new_session(session_id)  # the turn goes on with nothing old to latch onto
                logger.info("run {}: they asked for a fresh start; history cleared", run_id[:6])
            disc = getattr(self.tools.get("discord_away"), "fn", None)
            if channel in ("voice", "text", "telegram") and disc and (
                    (on := bool(AWAY_ON.search(user_text))) or (AWAY_OFF.search(user_text) and self.discord_away)):
                self.discord_away = on  # "I'm back from lunch" only switches it off when it was on
                ok, out = await self._call("discord_away", {"away": on})
                user_text += f"\n(Already done for them, by discord_away: {out} Confirm it; don't say you can't.)"
                logger.info("run {}: Discord away mode {} from their words", run_id[:6], "on" if on else "off")
            if why := self.unloaded():  # game unload mode: no model to answer with
                flow.emit(f"ch:{channel}", "gate", f"models unloaded: {why}")
                if channel == "background":
                    yield AgentEvent("error", data={"kind": "Unloaded", "message": f"models unloaded because {why}"})
                else:
                    from ah.agent import phrases
                    yield AgentEvent("text_delta", phrases.say(self.persona, self.cfg, "unloaded", why=why))
                    if channel in ("telegram", "text"):  # answered for real after the reload (main.reload_models)
                        self.missed = [*self.missed[-9:], (channel, user_text)]
                yield AgentEvent("done", data={"usage": {}})
                return
            self._ensure_session(key, channel)
            flow.emit(f"ch:{channel}", "agent", f"turn ({len(user_text)} chars)")
            if self.context and channel not in UNTRUSTED_CHANNELS:
                flow.emit("context", "agent", "Now note attached")
            messages = self.messages(session_id, channel, user_text)
            allowed = {s["function"]["name"] for s in self.tool_schemas(channel)}
            max_steps = self.cfg.agent.voice_max_steps if channel in SPOKEN_CHANNELS else self.cfg.agent.background_max_steps
            t0 = time.perf_counter()
            reply, usage, steps, acted, rechecked, think, pieces, gen = [], {}, 0, False, False, True, 0, 0.0
            used, flags, empties, cap_boost = [], set(), 0, 0  # HAR-01: tools called and what went wrong, for the trace
            failure = ""  # the last failed tool and its error, said if the run ends with no words
            tried: dict[tuple[str, str], str] = {}  # (tool, its arguments) that failed this run: not run again
            meta = meta_pattern(self.persona)
            # No cap when they may be in crisis: the sentence pointing to help must not be the one cut off.
            limit = self.persona.max_sentences if channel in SPOKEN_CHANNELS and not situation(user_text)[1] else 0
            recent = [x for m in messages[-7:] if m.get("role") == "assistant" for x in sentences(m.get("content") or "")]
            scrub = Scrub(tags=channel in SPOKEN_CHANNELS, meta=meta, limit=limit, recent=recent)
            try:
                while True:
                    step_text, calls, hidden, cut, step_u = [], {}, 0, False, {}
                    t_first = 0.0  # the first token's time, for the model map
                    step_out, scrub.buf = [], ""  # what was said this step; a retried step's leftovers go
                    t_req = time.perf_counter()
                    logger.debug("run {}: request after {:.0f} ms", run_id[:6], (t_req - t0) * 1000)
                    body = self.request(session_id, channel, user_text, messages, think, cap=cap_boost)
                    usage["model"] = body["model"]
                    try:
                        async for ev in self.llm.stream_chat(body, read_timeout=15 if channel in SPOKEN_CHANNELS else 60,
                                                             source=channel):
                            if self.stopped_at > t0 and channel != "background":  # Stop: leaving the stream closes the
                                flags.add("stopped")  # request, so the server stops generating too
                                break
                            for choice in ev.get("choices", []):
                                if choice.get("finish_reason") == "length":  # hit max_tokens: cut short, not stuck
                                    flags.add("truncated")
                                    cut = True
                                d = choice.get("delta", {})
                                hidden += len(d.get("reasoning_content") or "")
                                if d.get("reasoning_content"):  # never in a reply (CHK-06); shown in the console's trace
                                    yield AgentEvent("thinking", d["reasoning_content"])
                                if d.get("content") and not step_text:
                                    t_first = (time.perf_counter() - t_req) * 1000
                                    logger.debug("run {}: first token {:.0f} ms after the request", run_id[:6], t_first)
                                if d.get("content"):  # reasoning_content is dropped (CHK-06)
                                    step_text.append(d["content"])
                                    if out := scrub.push(d["content"]):
                                        step_out.append(out)
                                        yield AgentEvent("text_delta", out)
                                for tc in d.get("tool_calls") or []:  # AG-06: from the template, never free text
                                    c = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                                    c["id"] = tc.get("id") or c["id"]
                                    fn = tc.get("function") or {}
                                    c["name"] += fn.get("name") or ""
                                    c["args"] += fn.get("arguments") or ""
                            if ev.get("timings"):
                                step_u = {"prompt_tokens": ev["timings"].get("prompt_n"),
                                          "cached_tokens": ev["timings"].get("cache_n"),
                                          "output_tokens": ev["timings"].get("predicted_n")}
                            elif ev.get("usage"):  # LM Studio / OpenAI style (stream_options.include_usage)
                                step_u = {"prompt_tokens": ev["usage"].get("prompt_tokens"),
                                          "output_tokens": ev["usage"].get("completion_tokens")}
                    except RuntimeError as e:  # the server couldn't parse a tool call it cut off itself (2026-10-27)
                        if "parse tool call" not in str(e) or cap_boost:
                            raise
                        cap_boost = max(1024, 2 * body_cap(self.cfg, channel))
                        flags.add("truncated")
                        logger.info("run {}: a tool call came out cut and unparsable; retrying with room", run_id[:6])
                        continue
                    if out := scrub.flush(final=not calls):
                        step_out.append(out)
                        yield AgentEvent("text_delta", out)
                    if calls and step_out and not step_out[-1][-1:].isspace():
                        # The voice speaks a sentence once whitespace follows it: "I will read the latest unread
                        # emails for you." waited out the 8 s tool, first audio at 8.7 s (2026-10-30).
                        step_out.append("\n")
                        yield AgentEvent("text_delta", "\n")
                    # Every request is paid for: a run with tools sends the whole prompt again each step (only the
                    # last step's counts were kept, so a 3-step run looked like a third of its cost).
                    for k, v in step_u.items():
                        if isinstance(v, int):
                            usage[k] = usage.get(k, 0) + v
                    if held := sum(v for v in step_u.values() if isinstance(v, int)):
                        usage["context"] = held  # the last step's whole prompt + reply: the console's context meter
                    usage["requests"] = usage.get("requests", 0) + 1
                    pieces += len(step_text) + hidden // 4  # ~a token per streamed piece; reasoning ~4 chars a token
                    gen += time.perf_counter() - t_req  # model time only: not tools or a wait for approval
                    secs, n_out = time.perf_counter() - t_req, step_u.get("output_tokens") or len(step_text)
                    flow.model("llm", f"{channel}: {n_out} tokens" + (f", called {', '.join(c['name'] for c in calls.values())}"
                                                                     if calls else ""),
                               t_first or secs * 1000, ok="truncated" not in flags, model=body["model"], channel=channel,
                               prompt=step_u.get("prompt_tokens") or 0, cached=step_u.get("cached_tokens") or 0,
                               out=n_out, tps=round(n_out / secs, 1) if secs else 0.0, step=steps + 1,
                               detail=None if channel in UNTRUSTED_CHANNELS else {  # what this step did, for the drill-in
                                   "said": "".join(step_text)[:600], "hidden_chars": hidden,
                                   "calls": [{"tool": c["name"], "args": c["args"][:300]} for c in calls.values()]})
                    if not (step_text or calls or hidden or step_u or cut) and empties < 2:
                        # Nothing at all came back, not even usage: LM Studio answering a second request at once
                        # (a delegated task starting while the chat that delegated it was still running) gave an
                        # empty stream, and "Done." closed the research card with nothing in it.
                        empties += 1
                        logger.warning("run {}: the model returned nothing; retrying ({})", run_id[:6], empties)
                        await asyncio.sleep(3 * empties)
                        continue
                    reply += step_text
                    if "stopped" in flags:  # no more steps or tools; what was said so far is kept
                        logger.info("run {}: stopped by the user", run_id[:6])
                        break
                    said = "".join(step_text)
                    if cut:  # what the tokens went to, when a reply came out empty (2026-10-25: one did, unexplained)
                        logger.warning("run {}: hit its output cap ({} tokens): {} chars said, {} chars of hidden "
                                       "reasoning, tool calls {}", run_id[:6], body_cap(self.cfg, channel), len(said),
                                       hidden, [(c["name"], len(c["args"])) for c in calls.values()] or "none")
                        if not said and not calls and think:  # 2026-10-25: the 20-min vote job reasoned 7.7k chars
                            think = False  # and said nothing; once more without reasoning
                            logger.info("run {}: all reasoning, no answer; retrying without thinking", run_id[:6])
                            continue
                        if calls and not cap_boost:  # a tool call cut mid-arguments: the voice cap (a short spoken
                            # reply) truncated send_to_me's message, "Unterminated string", and nothing was sent.
                            # Double the channel's cap: a fixed 1024 was less than text's 2048 and changed nothing.
                            cap_boost = max(1024, 2 * body_cap(self.cfg, channel))
                            del reply[len(reply) - len(step_text):]
                            logger.info("run {}: tool call cut by the output cap; retrying it with room", run_id[:6])
                            continue
                    if not calls and not said.strip() and used and "summed" not in flags:
                        # Nine tools in, the last step came back with no words (2026-10-30, Qwen 3.5 9B, a 9-part
                        # briefing): ask once for the answer from what the tools returned, without thinking.
                        flags.add("summed")
                        think = False
                        messages.append({"role": "user", "content": "(System note: you have the tool results above. "
                                         "Now write the answer for them, covering every part they asked for, and say "
                                         "which parts failed.)"})
                        continue
                    if not calls and (scrub.ooc or (scrub.rep and not scrub.said)) and not rechecked:
                        # It spoke about its story from outside (those sentences were dropped, and what was left was
                        # a stub: "Who is 9S to you?" got just "9S.", 2B eval), or everything it said it had said
                        # before. Ask once more, as critique-and-revise does (Madaan et al. 2023, Self-Refine; Bai et
                        # al. 2022). Voice has said the stub already.
                        if step_out:
                            yield AgentEvent("retract", "".join(step_out))
                        rechecked = True
                        why = "ooc" if scrub.ooc else "repeat"
                        flags.add(why)
                        scrub.ooc, scrub.rep, scrub.kept, scrub.said = 0, 0, 0, False  # the answer gets its own sentences
                        logger.info("run {}: {}; asking again", run_id[:6], "out of character (its story as a game or "
                                    "a character)" if why == "ooc" else "it only repeated itself")
                        note = (f"you spoke about your own story from outside it, as a game, a show or a character. You "
                                f"are {self.persona.name}; answer from inside your own life" if why == "ooc" else
                                "you already said that in an earlier reply. Answer what they just said, with something new")
                        messages += [{"role": "assistant", "content": said}, {"role": "user", "content": (
                            f"(System note: {note}, in your own voice, briefly. Write the answer as your first and only "
                            "reply, with no mention of this note.)")}]
                        del reply[len(reply) - len(step_text):]
                        continue
                    if not calls:
                        # AG-05: it claimed an action no tool performed. One correction round, then accept.
                        promised = "schedule" in allowed and bool(PROMISE.search(said))
                        refused = "schedule" in allowed and bool(REFUSE.search(said))
                        figs = {f.replace(" ", "") for f in FIGURE.findall(said)}
                        stale = (bool(figs) and not used and any("search" in t or "fetch" in t for t in allowed)
                                 and bool(LIVE_ASK.search(user_text)) and any(  # the same numbers it gave before
                                     m.get("role") == "assistant" and any(f in str(m.get("content")).replace(" ", "")
                                                                          for f in figs) for m in messages))
                        unchecked = not used and "list_jobs" in allowed and bool(PLANS.search(user_text))
                        # Only when no tool succeeded: "acted" counts writes alone, so a morning brief that read
                        # the calendar and notified, or research saved with the workspace file tools, was told "you
                        # called no tool", and its defensive answer was what reached the user.
                        claimed = not any(u["ok"] for u in used) and bool(CLAIM.search(said) or VERIFIED.search(said))
                        started = ("delegate" in allowed and bool(STARTED.search(said))
                                   and not any(u["ok"] and u["name"] in WORKERS for u in used))
                        if started and not rechecked:  # its own check: other tools succeeding doesn't start work
                            rechecked = True
                            flags.add("claimed")
                            logger.info("run {}: background work claimed without delegate; asking again", run_id)
                            messages += [{"role": "assistant", "content": said}, {"role": "user", "content": (
                                "(System note: you said you started that work, but nothing is running: saying it or "
                                "saving a goal doesn't do anything. Call the tools that do it now (for example "
                                "steam_friends, then send_to_me), or delegate a self-contained task. For research "
                                "over several days, call schedule instead (kind daily, until the last day), its prompt "
                                "saying to continue the research in a workspace file and, on the last day, to write the "
                                "full report. Then tell them in one sentence what is running and when the report comes.)")}]
                            del reply[len(reply) - len(step_text):]
                            yield AgentEvent("retract", "".join(step_out))
                            continue
                        if allowed and not acted and not rechecked and (
                                refused or claimed or promised or stale or unchecked):
                            rechecked = True
                            flags.add("claimed")
                            why = ("refused scheduling" if refused else "a promise about later" if promised
                                   else "action claimed" if claimed else "live figures without checking"
                                   if stale else "their plans without checking")
                            logger.info("run {}: {} without a tool call; asking again", run_id, why)
                            if refused:
                                from ah.agent.context import running_jobs
                                jobs = "; ".join(running_jobs(self.db)) or "none yet"
                                note = ("(System note: that's wrong, you can. Anything later or repeated is a job: "
                                        "schedule creates one, edit_job changes one (its prompt, how often, until "
                                        f"when), cancel_job stops one. Your jobs now: {jobs}. Do what they asked "
                                        "with those tools now. Ignore your earlier replies that said you couldn't.)")
                            elif promised:
                                note = ("(System note: you promised to do that later or repeatedly, but nothing will "
                                        "happen unless you schedule it now: call schedule (kind interval for every N "
                                        "minutes, watch for 'when X happens', at for a time) with a prompt saying "
                                        "what to check and tell them. Or say plainly that you can't. Don't repeat "
                                        "what you said.)")
                            elif claimed:
                                note = ("(System note: you said you did, checked or are doing that, but you called no "
                                        "tool, so nothing happened. Call the right tool now (to check: list_events, "
                                        "list_jobs; to change: update_event, edit_job; to join their Discord call: "
                                        "discord_join_call), or say plainly that you can't. "
                                        "Don't repeat what you already said.)")
                            elif stale:
                                note = ("(System note: they asked for the current figures and you gave numbers "
                                        "without checking: those are stale. Fetch them now with your tools and answer "
                                        "from what you find, saying where it came from.)")
                            else:
                                note = ("(System note: that's about their plans or how things stand, and you answered "
                                        "from memory. Check first: list_events for the calendar (if you have it), "
                                        "list_jobs, and memory_read for goals and loops. The calendar wins over a "
                                        "follow-up note; something already over is not a plan. Then answer again.)")
                            # "I see my error. Let me check the Vivo email again…" went to the user (2026-10-31): the
                            # retry is the answer, not a reply to this note.
                            note = note[:-1] + " Write the answer as your first and only reply: no apology, and no " \
                                               "mention of a mistake or of this note.)"
                            messages += [{"role": "assistant", "content": said}, {"role": "user", "content": note}]
                            del reply[len(reply) - len(step_text):]  # the false claim isn't the answer
                            yield AgentEvent("retract", "".join(step_out))  # text channels drop it; voice already said it
                            continue
                        promised = promised and not CANT.search(said)  # "I can't do it every 20 min" is honest
                        claimed = not any(u["ok"] for u in used) and bool(CLAIM.search(said) or VERIFIED.search(said))
                        if allowed and not acted and rechecked and (claimed or promised):
                            # Claimed again and still nothing done: never leave a false "done" standing.
                            note = (" Actually, I haven't set that up, so it won't happen on its own. Ask me again and "
                                    "I'll schedule it." if promised else
                                    " Actually, that didn't go through, so nothing was saved. Can you tell me again?")
                            reply.append(note)
                            yield AgentEvent("text_delta", note)
                        break
                    if steps >= max_steps:  # AG-07: an honest status, never silence
                        flags.add("max_steps")
                        note = " I got partway, but that took more steps than I can take in one go."
                        reply.append(note)
                        yield AgentEvent("text_delta", note)
                        break
                    steps += 1
                    ordered = [calls[i] for i in sorted(calls)]
                    for c in ordered:
                        c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:8]}"
                    messages.append({"role": "assistant", "content": said or None,
                                     "tool_calls": [{"id": c["id"], "type": "function",
                                                     "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                                                    for c in ordered]})
                    for c in ordered:
                        yield AgentEvent("tool_started", data={"tool": c["name"], "args_preview": c["args"][:400]})
                        t_tool = time.perf_counter()
                        ok, out, risk = False, "", "read"
                        try:
                            args = json.loads(c["args"] or "{}")
                        except json.JSONDecodeError as e:  # the model sees the error and may retry once
                            out = f"Invalid JSON arguments: {e}"
                        else:
                            same = tried.get((c["name"], json.dumps(args, sort_keys=True)))
                            if c["name"] not in allowed:  # only what this channel offers, whatever the model asks
                                out = f"Tool {c['name']} is not available here."
                            elif c["name"] in SENDERS and sum(u["ok"] and u["name"] in SENDERS for u in used) >= MAX_SENDS:
                                # 2026-10-30: Qwen 3.5 9B, a 9-part briefing, looped on send_to_me ("Almost done...",
                                # "I apologize...") and sent ~40 Telegram messages. However a model loops, a run sends
                                # at most MAX_SENDS messages to anyone; the rest is said here, in the reply.
                                out = (f"You've already sent {MAX_SENDS} messages in this turn: don't send more. Give your "
                                       "answer here, in this reply, instead.")
                            elif sum(u["name"] == c["name"] for u in used) >= MAX_SAME:
                                out = (f"You've called {c['name']} {MAX_SAME} times in this turn: stop calling it. "
                                       "Answer now with what you have, and say what you didn't get to.")
                            elif same:  # the same failing call again: it asked to join a call three times in a row
                                out = (f"{c['name']} already failed with these same arguments: {same}. "
                                       "Don't call it again; go on with the rest, and tell them this part failed.")
                            elif dry and self._risk(c["name"], args) != "read":
                                out = "(Test conversation: only reading tools run here, so this wasn't done.)"
                            else:
                                risk = self._risk(c["name"], args)
                                if risk != "read" and gate:
                                    await gate()  # SPEC-05: side effects wait for the committed turn
                                decided = True
                                if risk in NEEDS_APPROVAL:  # AG-18/19: pause, ask, fail closed
                                    meta = self.tools[c["name"]].meta if c["name"] in self.tools else {}
                                    always_ask = meta.get("always_ask", False)
                                    if (standing := meta.get("standing")) and standing(channel, args) and not paused():
                                        # a use the user approved ahead of time in Settings (Claude thinking in the
                                        # background, read-only, within a daily budget)
                                        logger.info("run {}: {} approved by a standing setting", run_id[:6], c["name"])
                                    elif risk == "outbound" and not always_ask and self.trusted(c["name"]) and not paused():
                                        logger.info("run {}: {} auto-approved (trusted)", run_id[:6], c["name"])
                                        self.db.execute("UPDATE trusted SET ts=? WHERE tool=?", (time.time(), c["name"]))
                                    else:
                                        a = self._open_approval(run_id, channel, c["name"], args, risk)
                                        a.doing = re.sub(r"\s+", " ", user_text).strip()[:160]  # what it's for
                                        yield AgentEvent("approval_request", data={
                                            "id": a.id, "summary": a.summary, "risk": risk, "tool": a.tool,
                                            "channel": channel, "args": a.args, "doing": a.doing,
                                            "can_trust": risk == "outbound" and not always_ask and self.trust_offer(c["name"])})
                                        decided = await self._await_approval(a)
                                        if decided and a.override is not None:  # approved as edited by the user
                                            logger.info("run {}: {} approved with edited arguments", run_id[:6], c["name"])
                                            args = a.override
                                        _log_approval(run_id, a, decided)
                                        self.db.execute("INSERT INTO approvals_log(ts, tool, yes) VALUES (?,?,?)",
                                                        (time.time(), c["name"], int(decided)))
                                if not decided:
                                    out = "Not done: the user declined, or didn't answer in time. Tell them it wasn't done."
                                else:
                                    ok, out = await self._call(c["name"], args)
                                    acted = acted or (ok and risk != "read")
                                    if risk != "read":  # the audit log: everything done on the user's behalf
                                        self._audit(run_id, channel, c["name"], risk, ok, args)
                        ms = round((time.perf_counter() - t_tool) * 1000)
                        _log_tool(run_id, c["name"], ok, ms)
                        if not ok:  # the trace says which tool failed; this says why
                            logger.warning("run {}: {} failed: {}", run_id[:6], c["name"], " ".join(str(out).split())[:240])
                        used.append({"name": c["name"], "ok": ok, **({} if ok else {"out": str(out)[:200],
                                                                                     "fault": fault_side(str(out))})})
                        if not ok:
                            tried[(c["name"], json.dumps(args, sort_keys=True))] = str(out)[:200]
                            # Gumaan 2026 ("Feedback That Backfires"): seeing its failed call verbatim makes a small
                            # model emit it again (0.06 → 0.54); a description instead of the echo removed 76% of
                            # that. The call stays (the result answers its id) with its values masked; the keys stay
                            # so it knows what to change, and the error says what was wrong.
                            if isinstance(args, dict):
                                for tc in messages[-1].get("tool_calls") or []:
                                    if tc["id"] == c["id"]:
                                        tc["function"]["arguments"] = json.dumps({k: "(failed value)" for k in args})
                                out = (f"{c['name']} failed (its arguments are hidden above: use different ones, or go "
                                       f"on without it).\n{str(out).strip()[:600]}")  # the error stays the last line
                        if not ok:  # the error itself is its last line; the start is often advice to the model
                            failure = f"{c['name']} failed ({(str(out).strip().splitlines() or [''])[-1][:200]})"
                        elif failure.startswith(f"{c['name']} failed"):  # it retried and that worked: not a failure
                            failure = ""
                        if ok and c["name"] == "fresh_start":  # going in circles, or they asked to start over
                            self.new_session(session_id)  # history and its summary go; memory, goals, persona stay
                            last_user = max(i for i, m in enumerate(messages) if m.get("role") == "user")
                            messages[:] = [messages[0], *messages[last_user:]]  # this turn goes on, unburdened
                            logger.info("run {}: fresh start ({})", run_id[:6], args.get("reason", ""))
                        flow.emit("agent", "tools", c["name"] + ("" if ok else ": failed"), ok=ok)
                        if not ok:
                            flags.add("tool_failed")
                        # every tool's answer becomes a Briefing in the console; the ones drawn as a map, a chart or a
                        # page send it all
                        cap = 4000 if c["name"] in BRIEFED else 1500
                        yield AgentEvent("tool_completed", data={"tool": c["name"], "ok": ok, "ms": ms, "out": str(out)[:cap]})
                        messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
            except Exception as e:
                logger.exception("run {} failed", run_id)
                flow.emit("agent", f"out:{channel}", f"failed: {type(e).__name__}", ok=False)
                self._trace(run_id, key, channel, user_text, "".join(reply), used, flags | {"error"}, t0)
                yield AgentEvent("error", data={"kind": type(e).__name__, "message": str(e)})
                return
            text = scrubbed(THINK.sub("", "".join(reply)), channel in SPOKEN_CHANNELS, meta, limit, recent)  # history holds what was said, not the stock lines
            if not text and "stopped" not in flags and failure:
                # Three failed renders and then nothing: Telegram got an empty reply (2026-10-27). Never silence.
                text = f"I couldn't finish that: {failure}."
                reply.append(text)
                yield AgentEvent("text_delta", text)
            now = time.time()
            self.db.execute("BEGIN")  # the pair goes in together, released at once: nothing held across awaits
            self.db.executemany(
                "INSERT INTO messages(session_id, role, content, ts, run_id) VALUES (?,?,?,?,?)",
                [(key, "user", user_text, now, run_id), (key, "assistant", text, now, run_id)])
            self.db.execute("COMMIT")
            if not dry:
                self._react(key, user_text)  # after commit: a discarded preemptive run judges nothing
            self._trace(run_id, key, channel, user_text, text, used, flags, t0)
            flow.emit("agent", f"out:{channel}", f"reply in {(time.perf_counter() - t0):.1f} s"
                      + (f" ({', '.join(sorted(flags))})" if flags else ""), ok=not flags)
            if self.on_turn and channel in ("voice", "text", "telegram") and not dry:  # the user's own turns: commitments
                task = asyncio.create_task(self.on_turn(user_text, [u["name"] for u in used]))
                task.add_done_callback(lambda t: t.cancelled() or not t.exception() or
                                       logger.warning("after-turn: {}", t.exception()))
            usage["ms"] = round((time.perf_counter() - t0) * 1000)
            usage["gen_ms"] = round(gen * 1000)
            if not usage.get("output_tokens"):  # the backend didn't count: streamed pieces, about a token each
                usage["output_tokens"], usage["estimated"] = pieces, True
            _log_run(run_id, key, channel, usage)
            yield AgentEvent("done", data={"usage": usage})

    def _risk(self, name: str, args: dict) -> str:
        if name in self.tools:
            return self.tools[name].risk_for(args)
        return self.hub.tools[name].risk if self.hub and name in self.hub.tools else "destructive"

    async def _call(self, name: str, args: dict) -> tuple[bool, str]:
        if name in self.tools:
            t = self.tools[name]
            try:
                return await asyncio.wait_for(t.call(args), t.timeout_s)
            except TimeoutError:
                return False, f"{name} took longer than {t.timeout_s:.0f} s and was stopped."
            except Exception as e:
                logger.exception("tool {}", name)
                return False, f"Tool error: {type(e).__name__}: {e}"
        return await self.hub.call(name, args) if self.hub else (False, "No tools.")

    def _audit(self, run_id: str, channel: str, name: str, risk: str, ok: bool, args: dict) -> None:
        summary = self.tools[name].describe(args) if name in self.tools else json.dumps(args, ensure_ascii=False)
        self.db.execute("INSERT INTO audit(ts, run_id, channel, tool, risk, ok, summary) VALUES (?,?,?,?,?,?,?)",
                        (time.time(), run_id, channel, name, risk, int(ok), summary[:300]))
        logger.info("acted ({}, {}): {} {}: {}", channel, risk, name, "ok" if ok else "failed", summary[:160])

    def _open_approval(self, run_id: str, channel: str, name: str, args: dict, risk: str) -> Approval:
        summary = self.tools[name].describe(args) if name in self.tools else _plain_call(name, args)
        a = Approval(uuid.uuid4().hex[:12], run_id, channel, name, summary, risk,
                     asyncio.get_running_loop().create_future(), dict(args))
        self.approvals[a.id] = a
        return a

    async def _await_approval(self, a: Approval) -> bool:
        try:
            return await asyncio.wait_for(asyncio.shield(a.future), self._approval_timeout(a.channel))
        except TimeoutError:  # APR-03: fails closed
            return False
        finally:
            if not a.future.done():
                a.future.set_result(False)
            self.approvals.pop(a.id, None)

    async def complete(self, prompt: str, max_tokens: int = 400, source: str = "upkeep") -> str:
        """A one-off background-slot completion outside any session (summaries, compaction, reflection, tuning)."""
        body = {"model": self.model, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": self._language_rule()},  # every model call, this one too
                             {"role": "user", "content": prompt}]}
        plain(self.cfg, body)
        out = []
        # Nobody waits on these: 30 s of silence (its prompt queued behind a cache warm-up) failed the memory tidy.
        async for ev in self.llm.stream_chat(body, read_timeout=180, source=source):
            for choice in ev.get("choices", []):
                out.append(choice.get("delta", {}).get("content") or "")
        return THINK.sub("", "".join(out)).strip()

    async def one_line(self, instruction: str, channel: str = "voice", max_tokens: int = 48, system: str = "",
                       temperature: float = 1.0, history: list[dict] | None = None) -> str:
        """A single in-character line outside any conversation: not stored in history, background slot so
        the voice slot's cache stays warm. Used for the greeting. `system`: another persona's (phrases.ensure).
        `history`: earlier turns, for evals of a conversation (scripts/persona_eval.py)."""
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature,
                "messages": [{"role": "system", "content": system or self.system_prompt(channel)}, *(history or []),
                             {"role": "user", "content": instruction}]}
        plain(self.cfg, body, cache=True)
        out = []
        async for ev in self.llm.stream_chat(body, source=f"line:{channel}"):  # initiative, summaries, greetings
            for choice in ev.get("choices", []):
                out.append(choice.get("delta", {}).get("content") or "")
        return THINK.sub("", "".join(out)).strip()

    def warm(self) -> asyncio.Task:
        """One warm at a time, the newest: clicking through five personas started ten at once, each reading ~36k
        tokens, and a voice reply waited 61 s behind them. Cancelling one closes its request, which stops the server."""
        if self._warm_task and not self._warm_task.done():
            self._warm_task.cancel()
        self._warm_task = asyncio.get_running_loop().create_task(self._warm(), name="warm")
        return self._warm_task

    async def _warm(self) -> None:
        """Right after a model loads (or the persona changes): read the fixed part of the voice and text prompts once
        (system, persona, tools, the history so far), so the first turn hits the cache instead of reading ~18k tokens
        while they wait. Embedded llama-server only; one request per slot, nothing generated."""
        await asyncio.sleep(1)  # a burst (persona clicks, a run ending as another starts) settles into one warm
        if self.cfg.llm.backend != "llama":  # LM Studio: see prefill; OpenRouter: a paid request that warms nothing
            return
        t0 = time.perf_counter()
        for session, channel in (("desktop-voice", "voice"), ("desktop-text", "text")):
            try:
                await self.llm.prefill(self.request(session, channel, ""), max_tokens=0)
            except Exception as e:  # a cold first turn, not a failure
                logger.debug("warm {}: {}", channel, e)
        logger.info("prompt cache warmed for voice and text in {:.1f} s", time.perf_counter() - t0)

    def prefill(self, session_id: str, partial_text: str, channel: str = "voice") -> None:
        """SPEC-01/02: warm the slot with the exact prompt the real request will send; newest wins.
        Not on LM Studio: it doesn't abort a request when the client disconnects, so a prefill per interim
        transcript queued up behind each other and the real reply waited seconds (or stalled) behind them.
        Not on OpenRouter: every prefill would be a billed request."""
        if self.cfg.llm.backend != "llama":
            return
        if self._prefill_task and not self._prefill_task.done():
            self._prefill_task.cancel()
        body = self.request(session_id, channel, partial_text, light=True)
        self._prefill_task = asyncio.create_task(self._prefill(body))

    async def _prefill(self, body: dict) -> None:
        try:
            # llama-server takes a prompt-only request; LM Studio needs at least one token generated.
            await self.llm.prefill(body, max_tokens=1 if self.cfg.llm.backend == "lmstudio" else 0)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("prefill failed: {}", e)

    def recent(self, session_id: str, n: int = 8, after: int = 0) -> list[tuple[int, str, str]]:
        """The last `n` user/assistant messages (id, role, text), newer than id `after`: the speech-to-speech
        testbed starts from them, and catches up on what the agent said in between."""
        rows = self.db.execute("SELECT id, role, content FROM messages WHERE session_id=? AND id>? AND content != '' "
                               "AND role IN ('user','assistant') ORDER BY id DESC LIMIT ?",
                               (self._key(session_id), after, n)).fetchall()
        return rows[::-1]

    def note(self, session_id: str, role: str, text: str, channel: str = "voice") -> None:
        """Adds a message to a session's history outside a run (a companion opener the user may answer)."""
        key = self._key(session_id)
        self._ensure_session(key, channel)
        self.db.execute("INSERT INTO messages(session_id, role, content, ts, run_id) VALUES (?,?,?,?,?)",
                        (key, role, text, time.time(), "note"))

    def _delete_messages(self, where: str, args: tuple) -> int:
        """Every delete of history goes here. A search index out of step with the messages (2026-10-27: 1,713
        indexed of 2,769) makes the delete trigger fail with "database disk image is malformed"; the index is
        rebuilt from the messages and the delete tried again."""
        try:
            return self.db.execute(f"DELETE FROM messages WHERE {where}", args).rowcount
        except sqlite3.DatabaseError as e:
            logger.warning("message search index out of step ({}); rebuilding it", e)
            self.db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
            return self.db.execute(f"DELETE FROM messages WHERE {where}", args).rowcount

    def new_session(self, session_id: str) -> None:
        """"New conversation" (AG-13): this persona's history starts over; persona and memory stay."""
        key = self._key(session_id)
        self._delete_messages("session_id=?", (key,))
        self.db.execute("DELETE FROM summaries WHERE session_id=?", (key,))
        self._system.clear()

    def clear_context(self) -> int:
        """Settings → Clear context: every conversation of this persona (voice, console, Telegram…) starts over.
        Memory, goals, the board and the persona stay. Returns how many messages went."""
        like = f"{self.persona.id}:%"
        n = self._delete_messages("session_id LIKE ?", (like,))
        self.db.execute("DELETE FROM summaries WHERE session_id LIKE ?", (like,))
        self._system.clear()
        return n

    def cleanup(self) -> int:
        """AG-14: messages past `privacy.transcript_retention_days` are deleted and the database vacuumed."""
        cutoff = time.time() - self.cfg.privacy.transcript_retention_days * 86400
        n = self._delete_messages("ts < ?", (cutoff,))
        n += self.db.execute("DELETE FROM traces WHERE ts < ?", (cutoff,)).rowcount
        if n:
            self.db.execute("VACUUM")
        return n

    # --- traces (HAR-01) ----------------------------------------------------------------------------
    def _trace(self, run_id: str, key: str, channel: str, user_text: str, reply: str, used: list, flags: set,
               t0: float) -> None:
        if channel in UNTRUSTED_CHANNELS:  # others' words never steer her own rules
            return
        if channel in SPOKEN_CHANNELS and len(reply.split()) > 70:
            flags = flags | {"long"}
        self.db.execute("INSERT OR REPLACE INTO traces(run_id, session_id, channel, ts, user_text, reply, tools, flags, ms)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", (run_id, key, channel, time.time(), user_text, reply,
                                                       json.dumps(used), ",".join(sorted(flags)),
                                                       round((time.perf_counter() - t0) * 1000)))
        if bad := flags & PROBLEMS:  # one line with everything needed to look into it later
            logger.warning("run {} ({}) went wrong: {} | asked: \"{}\" | said: \"{}\" | tools: {}", run_id[:6], channel,
                           ",".join(sorted(bad)), user_text[:120], reply[:120] or "(nothing)",
                           [f"{u.get('name')}:{'ok' if u.get('ok') else 'failed'}" for u in used] or "none")

    def issues(self, hours: float = 24) -> dict[str, int]:
        """How many of the owner's runs went wrong lately, by kind (Settings rail): nothing slips by unnoticed."""
        out: dict[str, int] = {}
        for (f,) in self.db.execute("SELECT flags FROM traces WHERE ts > ? AND flags != ''",
                                    (time.time() - hours * 3600,)):
            for flag in set(f.split(",")) & PROBLEMS:
                out[flag] = out.get(flag, 0) + 1
        return out

    def _react(self, key: str, user_text: str) -> None:
        """How the user answered the previous reply is the only verdict we get: a correction, or the same thing
        asked again within two minutes, marks that reply as one that didn't land."""
        row = self.db.execute("SELECT run_id, user_text, ts FROM traces WHERE session_id=? ORDER BY ts DESC LIMIT 1",
                              (key,)).fetchone()
        if not row or time.time() - row[2] > 600:
            return
        flag = ("corrected" if CORRECTION.search(user_text) else
                "repeated" if time.time() - row[2] < 120 and difflib.SequenceMatcher(
                    None, user_text.lower(), (row[1] or "").lower()).ratio() > 0.8 else "")
        self.db.execute("UPDATE traces SET next_user=? WHERE run_id=?", (user_text[:300], row[0]))
        if flag:
            self.flag(row[0], flag)

    def flag(self, run_id: str, flag: str) -> None:
        self.db.execute("UPDATE traces SET flags = trim(flags || ',' || ?, ',') WHERE run_id=? AND "
                        "instr(',' || flags || ',', ',' || ? || ',') = 0", (flag, run_id, flag))

    def flag_last(self, session_id: str, flag: str) -> None:
        """The newest trace of a session, e.g. "interrupted" when the user talked over the reply."""
        row = self.db.execute("SELECT run_id FROM traces WHERE session_id=? ORDER BY ts DESC LIMIT 1",
                              (self._key(session_id),)).fetchone()
        if row:
            self.flag(row[0], flag)

    def _ensure_session(self, key: str, channel: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO sessions(id, channel, created, title) VALUES (?,?,?,?)",
                        (key, channel, time.time(), ""))


def plain(cfg: Config, body: dict, cache: bool = False, slot_id: int | None = None) -> dict:
    """No hidden reasoning, in each runtime's own terms (one-line calls, summaries, vision, tuning). On the
    embedded llama-server: the background slot, so the conversations' cached prompts stay warm."""
    if cfg.llm.backend == "lmstudio":
        body["reasoning_effort"] = "none"
    elif cfg.llm.backend == "openrouter":
        body["reasoning"] = {"enabled": False}
    else:
        body.update({"id_slot": slot("background") if slot_id is None else slot_id, "cache_prompt": cache,
                     "chat_template_kwargs": {"enable_thinking": False}})
    return body


def slot(channel: str) -> int:
    """llama-server slot per role, each keeping its own cached prompt (system + tools + persona + its history):
    voice 0, conversations 1, background work and one-off calls 2. Background runs used to share the
    conversations' slot and pushed its cache out (models_manager.SLOTS sets how many there are)."""
    return 0 if channel in ("voice", "discord_voice") else 2 if channel in ("background", "webhook") else 1


def body_cap(cfg: Config, channel: str) -> int:
    return cfg.agent.voice_max_tokens if channel in SPOKEN_CHANNELS else cfg.agent.max_tokens


def day_key(prefix: str) -> str:
    """AG-13: Telegram and Discord sessions roll over daily at 04:00 local time."""
    return f"{prefix}:{time.strftime('%Y-%m-%d', time.localtime(time.time() - 4 * 3600))}"


def _seed_data(cfg: Config) -> None:
    """Rules, skills, personas and the memory seed are copied to data/ on first run, then they're the user's."""
    (DATA / "memory").mkdir(parents=True, exist_ok=True)
    (DATA / "rules").mkdir(exist_ok=True)
    for f in (PERSONA / "rules").glob("*.md"):  # per file, so rules for new channels reach existing installs
        if not (DATA / "rules" / f.name).exists():
            shutil.copy(f, DATA / "rules" / f.name)
    if not (DATA / "memory" / "USER.md").exists():
        shutil.copy(PERSONA / "USER.seed.md", DATA / "memory" / "USER.md")
    skills.seed()
    persona_store.seed()


def _log(rec: dict) -> None:
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    with open(logs / f"agent-{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:  # AG-04
        f.write(json.dumps({"ts": time.time(), **rec}, ensure_ascii=False) + "\n")


def _log_tool(run_id: str, tool: str, ok: bool, ms: int) -> None:
    _log({"run_id": run_id, "tool": tool, "ok": ok, "ms": ms})


def _plain_call(name: str, args: dict) -> str:
    """An MCP call said plainly, for an approval read out loud: "start process: npm test", not a JSON dump."""
    words = name.split("__", 1)[-1].replace("_", " ")
    vals = [v if len(v) <= 80 else v[:79] + "…" for v in args.values() if isinstance(v, str) and v.strip()]
    return f"{words}: {'; '.join(vals)}"[:200] if vals else \
        f"{words}{': ' + json.dumps(args, ensure_ascii=False)[:160] if args else ''}"


def approval_text(a: dict, pt: bool = False) -> str:
    """What an approval asks, as every channel says or sends it: what it would do, what it's for, and a warning when
    it can't easily be undone."""
    doing = (a.get("doing") or "").removeprefix("(On your own initiative, because:").strip(" )")
    act = (a.get("summary") or ("seguir" if pt else "go ahead")).rstrip(" .?!")
    if pt:
        s = f"Para “{doing}”, preciso do seu OK para: {act}." if doing else f"Preciso do seu OK para: {act}."
        return s + (" Isso não dá pra desfazer facilmente." if a.get("risk") == "destructive" else "")
    s = f"For “{doing}”, I need your OK to: {act}." if doing else f"I need your OK to: {act}."
    return s + (" This can't easily be undone." if a.get("risk") == "destructive" else "")


def _log_approval(run_id: str, a: Approval, yes: bool) -> None:
    _log({"run_id": run_id, "approval": a.tool, "summary": a.summary, "channel": a.channel, "approved": yes})


def _log_run(run_id: str, session_id: str, channel: str, usage: dict) -> None:
    _log({"run_id": run_id, "session": session_id, "channel": channel, **usage})
