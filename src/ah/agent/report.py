"""Reports (rituals, background work): a short spoken summary where the user is (said at the desk when they're at
it, a Telegram voice note when not) and the whole thing as a styled PDF on Telegram, in the Inkwright newsprint
look. The PDF is printed by headless Edge (on every Windows PC), from a page made of the report's Markdown.
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import tempfile
import time
from pathlib import Path

from loguru import logger

from ah.config import DATA

OUT = DATA / "reports"
EDGES = [Path(os.environ.get(v, d)) / "Microsoft/Edge/Application/msedge.exe"
         for v, d in (("ProgramFiles(x86)", r"C:\Program Files (x86)"), ("ProgramFiles", r"C:\Program Files"))]


def is_report(text: str) -> bool:
    """Sections or length: a brief, research, a comparison. A reminder or a one-line answer stays a message."""
    return bool(re.search(r"^#{1,3} ", text, re.M)) or len(text) > 900


# The agent's own background work is a PDF only past this: a two-email summary under a heading made five PDFs in an
# afternoon (2026-10-31). What they asked for keeps is_report alone.
INITIATIVE_REPORT_CHARS = 2000


# One sentence, ended by a newline or not: step texts are joined as is ("…emails now.I have read…").
PROMISE = re.compile(r"\A\s*(?:I'll|I will|I'm going to|I am going to|Let me|Now I'll)\b[^.!?\n]*[.!?:]?\s*")


def strip_promise(text: str) -> str:
    """A result that opens with what it was about to do ("I'll read those two unread emails now.") became the
    PDF's title: the opening promise goes, the result stays."""
    rest = PROMISE.sub("", text, count=1)
    return rest if rest.strip() else text


def title_of(text: str) -> str:
    m = re.search(r"^# +(.+)$", text, re.M) or re.search(r"^#{2,3} +(.+)$", text, re.M)
    return (m[1] if m else text.strip().split("\n")[0])[:80].strip("*# ") or "Report"


LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)|<(https?://[^>\s]+)>|(https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?'\"])")


def _short(url: str) -> str:
    """store.steampowered.com/app/3008130/Dying_Light… : readable, still the real link underneath."""
    s = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return s if len(s) <= 60 else s[:57] + "…"


def _inline(s: str) -> str:
    # Links first, out of the way: escaping turned <https://…> (how models write them) into plain text, and the
    # bold/italic rules mangled URLs with * or _ in them.
    links: list[str] = []

    def keep(m: re.Match) -> str:
        url = m[2] or m[3] or m[4]
        text = _inline(m[1]) if m[1] else html.escape(_short(url))
        links.append(f'<a href="{html.escape(url, quote=True)}"{"" if m[1] else " class=url"}>{text}</a>')
        return f"\x00{len(links) - 1}\x00"

    s = html.escape(LINK.sub(keep, s), quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
    s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: links[int(m[1])], s)


def to_html(md: str) -> str:
    """Headings, lists, tables, paragraphs: what the model writes. ponytail: a small subset; anything else is text."""
    out, para, lst, rows = [], [], "", []

    def flush():
        nonlocal para, lst, rows
        if para:
            out.append(f"<p>{_inline(' '.join(para))}</p>")
        if lst:
            out.append(f"</{lst}>")
        if rows:
            head, *body = [r for r in rows if not re.fullmatch(r"[\s|:-]+", r)]
            cells = lambda r, t: "".join(f"<{t}>{_inline(c.strip())}</{t}>" for c in r.strip().strip("|").split("|"))  # noqa: E731
            out.append(f"<table><tr>{cells(head, 'th')}</tr>" + "".join(f"<tr>{cells(r, 'td')}</tr>" for r in body) + "</table>")
        para, lst, rows = [], "", []

    for line in md.splitlines():
        s = line.strip()
        if m := re.match(r"(#{1,4}) +(.+)", s):
            flush()
            n = len(m[1])
            out.append(f"<h{n}>{_inline(m[2])}</h{n}>")
        elif s.startswith("|"):
            if not rows:
                flush()
            rows.append(s)
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s):
            flush()
            out.append("<hr>")
        elif s.startswith(">"):
            flush()
            out.append(f"<blockquote>{_inline(s.lstrip('> '))}</blockquote>")
        elif m := re.match(r"([-*•]|\d+[.)]) +(.+)", s):
            kind = "ol" if m[1][0].isdigit() else "ul"
            sub = len(line) - len(line.lstrip()) >= 2  # "  - Link: …" under an item: one level of nesting
            if lst != kind and not (sub and lst):
                flush()
                out.append(f"<{kind}>")
                lst = kind
            out.append(f"<li{' class=sub' if sub else ''}>{_inline(m[2])}</li>")
        elif not s:
            flush()
        else:
            if lst or rows:
                flush()
            para.append(s)
    flush()
    return "\n".join(out)


# Inkwright newsprint: ink on warm paper, one proof-red accent, the persona's color as its mark. Fonts from Google
# Fonts when online (Edge waits for them), the system's otherwise. Page numbers: @page margin boxes (Chromium 131+).
FONTS = ("https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..900"
         "&family=IBM+Plex+Mono:wght@400;500;600&display=block")
CSS = """
@page { size: A4; margin: 14mm 15mm 18mm; background: #f4f2ec;
  @bottom-left { content: var(--foot); font: 7pt "IBM Plex Mono", Consolas, monospace; letter-spacing: .08em; color: #8c897f; text-transform: uppercase; }
  @bottom-right { content: counter(page) " / " counter(pages); font: 7pt "IBM Plex Mono", Consolas, monospace; color: #8c897f; } }
* { box-sizing: border-box; }
html { background: #f4f2ec; }
body { margin: 0; color: #0e0e0d; font: 10.5pt/1.58 "Archivo", "Arial Narrow", Arial, sans-serif; counter-reset: sec;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.mono, .meta, h3, h4, th, .kicker { font-family: "IBM Plex Mono", Consolas, monospace; text-transform: uppercase; letter-spacing: .08em; }
.mast { display: flex; align-items: stretch; background: #0e0e0d; color: #f4f2ec; }
.mast .sw { width: 14mm; background: var(--c); }
.mast .id { flex: 1; padding: 9px 14px 8px; }
.kicker { font-size: 7pt; color: #a3a097; }
.name { font: 900 26pt/1 "Archivo", "Arial Narrow", Arial, sans-serif; font-stretch: 125%; text-transform: uppercase; letter-spacing: -.01em; }
.mast .when { align-self: flex-end; padding: 0 14px 9px; font: 500 7.5pt "IBM Plex Mono", Consolas, monospace; letter-spacing: .08em; text-transform: uppercase; color: #a3a097; text-align: right; }
.rule { height: 4px; background: #d42a10; margin-bottom: 18px; }
h1 { margin: 0 0 12px; font: 850 24pt/1.05 "Archivo", "Arial Narrow", Arial, sans-serif; font-stretch: 112%; letter-spacing: -.01em; }
.lede { font-size: 12.5pt; line-height: 1.5; padding: 2px 0 2px 12px; border-left: 4px solid var(--c); margin: 0 0 16px; }
h2 { counter-increment: sec; margin: 22px 0 8px; padding-top: 7px; border-top: 2px solid #0e0e0d;
  font: 750 13.5pt/1.2 "Archivo", Arial, sans-serif; font-stretch: 106%; break-after: avoid; }
h2::before { content: counter(sec, decimal-leading-zero); font: 600 8pt "IBM Plex Mono", Consolas, monospace; color: #d42a10; margin-right: 8px; vertical-align: 2px; }
h3, h4 { margin: 16px 0 6px; font-size: 8.5pt; font-weight: 600; color: #4f4d46; break-after: avoid; }
p { margin: 0 0 8px; orphans: 3; widows: 3; }
ul, ol { margin: 0 0 10px; padding-left: 18px; } ol { padding-left: 26px; } li { margin: 3px 0; break-inside: avoid; }
ul > li::marker { content: "■  "; color: var(--c); font-size: 7pt; }
ol > li::marker { font: 600 8.5pt "IBM Plex Mono", Consolas, monospace; color: #d42a10; }
li.sub { list-style: none; margin: 0 0 6px 4px; font-size: 9.5pt; color: #4f4d46; }
li.sub::marker { content: ""; }
blockquote { margin: 10px 0; padding: 8px 12px; background: #e9e6de; border-left: 3px solid #0e0e0d; font-style: italic; }
hr { border: 0; border-top: 1px dashed #b9b5aa; margin: 16px 0; }
table { width: 100%; border-collapse: collapse; margin: 6px 0 14px; font-size: 9.5pt; break-inside: auto; }
tr { break-inside: avoid; }
th { text-align: left; font-size: 7pt; font-weight: 600; color: #f4f2ec; background: #0e0e0d; padding: 6px 8px; }
td { padding: 6px 8px; border-bottom: 1px solid #b9b5aa; vertical-align: top; }
tr:nth-child(even) td { background: #ebe8e0; }
code { font: 8.5pt "IBM Plex Mono", Consolas, monospace; background: #dedbd2; padding: 1px 4px; }
a { color: #0061a0; text-decoration: none; border-bottom: 1px solid #9cc2dc; }
a.url { font: 8.5pt "IBM Plex Mono", Consolas, monospace; overflow-wrap: anywhere; }
a::after { content: " ↗"; font-size: .8em; color: #8c897f; }
b { font-weight: 750; }
"""


def page(md: str, persona: str, color: str, when: float | None = None) -> str:
    when = when or time.time()
    body = to_html(md)
    # The opening paragraph, before any section, reads as the summary.
    if (p := body.find("<p>")) != -1 and (body.find("<h2") == -1 or p < body.find("<h2")):
        body = body[:p] + '<p class="lede">' + body[p + 3:]
    stamp = time.strftime("%a %d %b %Y · %H:%M", time.localtime(when))
    foot = re.sub(r'["\\<>]', "", f"Augmented Human · {persona} · {time.strftime('%d %b %Y', time.localtime(when))}")
    css = CSS.replace("var(--foot)", f'"{foot}"')  # the page's margin boxes don't see the body's variables
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title_of(md))}</title>'
            f'<link rel="stylesheet" href="{html.escape(FONTS)}"><style>{css}</style></head>'
            f'<body style="--c:{html.escape(color)}">'
            f'<div class="mast"><span class="sw"></span><div class="id"><div class="kicker">Report</div>'
            f'<div class="name">{html.escape(persona)}</div></div><div class="when">{stamp}</div></div>'
            f'<div class="rule"></div>{body}</body></html>')


async def render(md: str, persona: str, color: str) -> Path | None:
    """The PDF, or None (no Edge, or it failed: the report still goes out as text)."""
    edge = next((e for e in EDGES if e.exists()), None)
    if not edge:
        logger.warning("report: Edge not found; sending the report as text")
        return None
    OUT.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", title_of(md).lower()).strip("-")[:40] or "report"
    pdf = OUT / f"{time.strftime('%Y-%m-%d-%H%M')}-{slug}.pdf"
    src = pdf.with_suffix(".html")
    src.write_text(page(md, persona, color), "utf-8")
    with tempfile.TemporaryDirectory() as profile:  # its own profile: never attaches to the user's open Edge
        proc = await asyncio.create_subprocess_exec(
            str(edge), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
            "--no-pdf-header-footer", "--virtual-time-budget=10000",  # time for the web fonts before printing
            f"--print-to-pdf={pdf}", src.as_uri(),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(proc.wait(), 90)
        except TimeoutError:
            proc.kill()
    src.unlink(missing_ok=True)
    if not pdf.exists() or pdf.stat().st_size < 1000:
        logger.warning("report: Edge didn't print the PDF")
        return None
    return pdf


async def as_pdf(core, text: str, send_report) -> bool:
    """A Telegram reply that is a report (headings, or long): sent as the styled PDF, its title as the caption,
    instead of raw Markdown cut at Telegram's 4,096 characters. False: send it as text (not a report, or no PDF)."""
    if not is_report(text):
        return False
    p = core.agent.persona
    pdf = await render(text, p.name, getattr(p, "color", "") or "#d42a10")
    if not pdf:
        return False
    await send_report(title_of(text), pdf, text, voice=False)
    logger.info("report {!r}: sent as a PDF in the Telegram chat", title_of(text))
    return True


def latest_report(db) -> str:
    """The agent's most recent report-like reply, from any conversation."""
    for (text,) in db.execute("SELECT content FROM messages WHERE role='assistant' AND length(content) > 300 "
                              "ORDER BY id DESC LIMIT 20"):
        if is_report(text or ""):
            return text
    return ""


def tools(core) -> list:
    """send_pdf: "return this as a PDF" about a report it already wrote. It takes no text: the report comes from the
    history. The model put the whole report in workspace__write_file as one 5,000-character argument, which the
    output cap cut mid-string, and the run failed twice (2026-10-27)."""
    from pydantic import BaseModel

    from ah.agent.tools import Tool

    class NoArgs(BaseModel):
        pass

    async def send_pdf() -> tuple[bool, str]:
        text = latest_report(core.agent.db)
        if not text:
            return False, "There's no report in the recent conversation to turn into a PDF; write the report first."
        ub, tg = getattr(core, "userbot", None), core.telegram
        send = ub.send_report if ub and ub.ready() and ub.owner else tg.send_report if tg and tg.ready() else None
        if not send:
            return False, "Telegram isn't connected, so there's nowhere to send the PDF."
        if not await as_pdf(core, text, send):
            return False, "The PDF couldn't be made (Microsoft Edge prints it, and it failed); the report is in the chat."
        return True, f"Sent \"{title_of(text)}\" to their Telegram as a PDF."

    return [Tool("send_pdf", "Send your latest report or long write-up to the user's Telegram as a styled PDF, when "
                 "they ask for a PDF of it. Takes no text: it uses the report you already wrote in the conversation.",
                 send_pdf, NoArgs, risk="read", timeout_s=120)]


async def deliver(core, text: str) -> str:
    """Summary out loud where they are, the PDF (with the summary as its caption) on Telegram. Says where it went."""
    from ah.agent import desk

    p = core.agent.persona
    user = core.cfg.general.user_name or "the user"
    summary = (await core.agent.one_line(
        f"Here is a report you prepared for {user}. Say its bottom line in two or three short spoken sentences, in "
        f"character: no lists, no links, no figures they'd need to read. End by saying the full report is on their "
        f"Telegram.\n\n{text[:6000]}", channel="background", max_tokens=160)).strip().strip('"') or title_of(text)
    logger.info("report {!r}: summary written, printing the PDF", title_of(text))  # a hang shows which step it was
    pdf = await render(text, p.name, getattr(p, "color", "") or "#d42a10")
    pres, voice = desk.presence(core), core.voice
    at_desk = bool((core.discord and core.discord.in_call()) or (
        pres["at_pc"] and voice and voice.session and not pres["muted"] and core.profile != "game"))
    where = [await desk.notify(core, summary)] if at_desk else []
    ub, tg = getattr(core, "userbot", None), core.telegram
    if ub and await ub.send_report(summary, pdf, text, voice=not at_desk):
        where.append("report on Telegram, from the agent's own account")
    elif tg and tg.ready() and await tg.send_report(summary, pdf, text, voice=not at_desk):
        where.append("report on Telegram (the bot)")
    elif not at_desk:  # no Telegram: at least the summary, wherever notify can reach
        where.append(await desk.notify(core, f"{summary}\n\n{text[:3500]}"))
    if any(w.startswith("report on Telegram") for w in where):
        desk.told_on_telegram(core, text, "Telegram")  # they reply to it there
    out = "; ".join(where) or "not delivered"
    logger.info("report {!r}: {}{}", title_of(text), out, "" if pdf else " (no PDF)")
    return out
