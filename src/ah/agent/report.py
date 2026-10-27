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


def title_of(text: str) -> str:
    m = re.search(r"^# +(.+)$", text, re.M) or re.search(r"^#{2,3} +(.+)$", text, re.M)
    return (m[1] if m else text.strip().split("\n")[0])[:80].strip("*# ") or "Report"


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*", r"<i>\1</i>", s)
    s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
    return re.sub(r"\[(.+?)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', s)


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
        elif m := re.match(r"([-*•]|\d+[.)]) +(.+)", s):
            kind = "ol" if m[1][0].isdigit() else "ul"
            if lst != kind:
                flush()
                out.append(f"<{kind}>")
                lst = kind
            out.append(f"<li>{_inline(m[2])}</li>")
        elif not s:
            flush()
        else:
            if lst or rows:
                flush()
            para.append(s)
    flush()
    return "\n".join(out)


CSS = """
@page { size: A4; margin: 16mm 16mm 18mm; }
* { box-sizing: border-box; }
body { margin: 0; color: #0e0e0d; font: 10.5pt/1.55 "Archivo", "Arial Narrow", Arial, sans-serif;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.mast { display: flex; align-items: center; gap: 10px; padding-bottom: 8px; border-bottom: 4px solid #0e0e0d; }
.sw { width: 18px; height: 18px; background: var(--c); border: 1px solid #0e0e0d; }
.name { font: 900 24pt/1 "Archivo", "Arial Narrow", Arial, sans-serif; font-stretch: 125%; text-transform: uppercase; letter-spacing: -.01em; }
.meta, h3, th, .foot { font-family: "IBM Plex Mono", Consolas, monospace; text-transform: uppercase; letter-spacing: .08em; }
.meta { margin: 6px 0 18px; padding-bottom: 6px; border-bottom: 1px solid #b9b5aa; font-size: 8pt; color: #4f4d46; display: flex; justify-content: space-between; }
h1 { margin: 0 0 14px; font: 800 22pt/1.08 "Archivo", "Arial Narrow", Arial, sans-serif; font-stretch: 112%; }
h2 { margin: 22px 0 8px; font: 700 13pt/1.2 "Archivo", Arial, sans-serif; break-after: avoid; }
h2::before { content: ""; display: block; width: 28px; height: 3px; margin-bottom: 6px; background: #d42a10; }
h3, h4 { margin: 16px 0 6px; font-size: 8.5pt; color: #4f4d46; break-after: avoid; }
p { margin: 0 0 8px; } ul, ol { margin: 0 0 10px; padding-left: 18px; } li { margin: 2px 0; }
ul li::marker { content: "■  "; color: #d42a10; font-size: 7pt; }
table { width: 100%; border-collapse: collapse; margin: 6px 0 14px; font-size: 9.5pt; break-inside: avoid; }
th { text-align: left; font-size: 7.5pt; font-weight: 500; color: #4f4d46; padding: 6px 8px; border-bottom: 2px solid #0e0e0d; }
td { padding: 6px 8px; border-bottom: 1px solid #b9b5aa; vertical-align: top; }
tr:nth-child(even) td { background: #efede7; }
code { font: 9pt "IBM Plex Mono", Consolas, monospace; background: #d6d3ca; padding: 0 3px; }
a { color: #0079ad; }
.foot { margin-top: 24px; padding-top: 6px; border-top: 1px solid #b9b5aa; font-size: 7pt; color: #8c897f; }
"""


def page(md: str, persona: str, color: str, when: float | None = None) -> str:
    when = when or time.time()
    body = to_html(md)
    stamp = time.strftime("%a %d %b %Y · %H:%M", time.localtime(when))
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title_of(md))}</title>'
            f"<style>{CSS}</style></head><body style=\"--c:{html.escape(color)}\">"
            f'<div class="mast"><span class="sw"></span><span class="name">{html.escape(persona)}</span></div>'
            f'<div class="meta"><span>Report</span><span>{stamp}</span></div>{body}'
            f'<div class="foot">Augmented Human · {html.escape(persona)} · {stamp}</div></body></html>')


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
            "--no-pdf-header-footer", f"--print-to-pdf={pdf}", src.as_uri(),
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


async def deliver(core, text: str) -> str:
    """Summary out loud where they are, the PDF (with the summary as its caption) on Telegram. Says where it went."""
    from ah.agent import desk

    p = core.agent.persona
    user = core.cfg.general.user_name or "the user"
    summary = (await core.agent.one_line(
        f"Here is a report you prepared for {user}. Say its bottom line in two or three short spoken sentences, in "
        f"character: no lists, no links, no figures they'd need to read. End by saying the full report is on their "
        f"Telegram.\n\n{text[:6000]}", channel="background", max_tokens=160)).strip().strip('"') or title_of(text)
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
