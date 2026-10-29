"""Reports go out as a spoken summary plus a PDF; reminders stay messages. The PDF page is made from the Markdown."""
import asyncio
import types

from ah.agent import report

BRIEF = """# Morning brief, Monday 26 Oct
## Body
You slept **1.7 h**: keep today light.
- Resting HR 83
- HRV low
## Weather
| Time | Temp | Rain |
|---|---|---|
| 14:00 | 24°C | 68% |
"""


def test_reports_become_a_pdf_page_and_reminders_stay_messages():
    assert report.is_report(BRIEF) and not report.is_report("Reminder: fill in your timesheet.")
    assert report.title_of(BRIEF) == "Morning brief, Monday 26 Oct"
    html = report.page(BRIEF, "BT-7274", "#36c6f4")
    assert "<h1>Morning brief" in html and "<h2>Weather</h2>" in html and "<b>1.7 h</b>" in html
    assert "<th>Time</th>" in html and "<td>68%</td>" in html and "<li>HRV low</li>" in html
    assert "<script" not in report.page("# x\n<script>alert(1)</script>", "p", "#000")  # escaped


def test_report_links_survive_every_way_models_write_them():
    from ah.agent.report import to_html
    h = to_html("- Game - 50% off!\n  - Link: <https://s.com/app/1/Dying_Light_The_Beast/>\n"
                "See [the *store*](https://s.com/?a=1&b=2) or https://s.com/x_y_z.")
    assert '<a href="https://s.com/app/1/Dying_Light_The_Beast/" class=url>s.com/app/1/Dying_Light_The_Beast</a>' in h
    assert '<a href="https://s.com/?a=1&amp;b=2"><i>store</i>' not in h and '<a href="https://s.com/?a=1&amp;b=2">the <i>store</i></a>' in h
    assert 'href="https://s.com/x_y_z"' in h and "<li class=sub>" in h and "&lt;" not in h


def test_a_report_reply_on_telegram_goes_as_a_pdf_and_a_short_one_as_text(monkeypatch, tmp_path):
    import asyncio
    import types

    from ah.agent import report
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF" + b"x" * 2000)

    async def render(md, persona, color):
        return pdf
    monkeypatch.setattr(report, "render", render)
    sent = []

    async def send_report(summary, p, text, voice):
        sent.append((summary, p, voice))
    core = types.SimpleNamespace(agent=types.SimpleNamespace(persona=types.SimpleNamespace(name="2B", color="#ccc")))
    assert asyncio.run(report.as_pdf(core, "# Hosting comparison\n\n## Hetzner\nCheap.", send_report))
    assert sent == [("Hosting comparison", pdf, False)]
    assert not asyncio.run(report.as_pdf(core, "Your reminder is set for 12:43.", send_report)) and len(sent) == 1


def test_send_pdf_uses_the_report_already_written(monkeypatch):
    import asyncio
    import sqlite3
    import types

    from ah.agent import report
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, role TEXT, content TEXT)")
    rep = "# Hostinger vs Hetzner\n\n## Price\n" + "Hetzner is cheaper for the same RAM. " * 20
    db.executemany("INSERT INTO messages(role, content) VALUES (?, ?)",
                   [("assistant", rep), ("user", "Return this as pdf"), ("assistant", "Sure, one moment." + " ok" * 120)])
    got = []

    async def as_pdf(core, text, send):
        got.append(text)
        return True
    monkeypatch.setattr(report, "as_pdf", as_pdf)
    ub = types.SimpleNamespace(ready=lambda: True, owner=1, send_report=lambda *a, **k: None)
    core = types.SimpleNamespace(agent=types.SimpleNamespace(db=db), userbot=ub, telegram=None)
    ok, out = asyncio.run(report.tools(core)[0].fn())
    assert ok and got == [rep] and "Hostinger vs Hetzner" in out


def test_report_goes_to_telegram_with_a_voice_note_when_away(monkeypatch):
    from ah.agent import desk
    sent, told = [], []

    class Ub:
        async def send_report(self, summary, pdf, text, voice):
            sent.append((summary, voice))
            return True

    async def line(*a, **k):
        return "Light day: you barely slept. Full report is on your Telegram."

    async def no_pdf(*a):
        return None
    monkeypatch.setattr(report, "render", no_pdf)
    monkeypatch.setattr(desk, "presence", lambda core: {"at_pc": False, "muted": False})
    monkeypatch.setattr(desk, "notify", lambda *a: told.append(a))
    monkeypatch.setattr(desk, "told_on_telegram", lambda *a: None)
    core = types.SimpleNamespace(agent=types.SimpleNamespace(persona=types.SimpleNamespace(name="BT"), one_line=line),
                                 cfg=types.SimpleNamespace(general=types.SimpleNamespace(user_name="Felipe")),
                                 voice=None, discord=None, profile="desk", userbot=Ub(), telegram=None)
    assert "Telegram" in asyncio.run(report.deliver(core, BRIEF))
    assert sent == [("Light day: you barely slept. Full report is on your Telegram.", True)] and not told


def test_self_check_reports_modules_senses_channels_and_tokens(monkeypatch, tmp_path):
    """"How's your status?" gets the live system, budget included, and names what's broken."""
    import json as _json
    import time as _t

    from ah import config
    from ah.agent import doctor, phone
    from ah.config import Config
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / f"agent-{_t.strftime('%Y-%m-%d')}.jsonl").write_text(_json.dumps(
        {"ts": _t.time(), "kind": "call", "source": "voice", "model": "g", "prompt_tokens": 4000, "cached_tokens": 3000,
         "output_tokens": 50, "ms": 900, "backend": "llama"}), "utf-8")
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {"place": "home", "age_min": 3, "stale": False})
    hub = types.SimpleNamespace(status=lambda: [{"name": "web", "status": "ok", "error": "", "tools": [1, 2]},
                                                {"name": "notes", "status": "error", "error": "refused", "tools": []}])
    core = types.SimpleNamespace(cfg=Config(), agent=types.SimpleNamespace(model="gemma", tools={"a": 1}), hub=hub,
                                 llm_status="", sense_status={"weather": {"ok": True, "said": "20C", "at": _t.time()},
                                                              "mail": {"ok": False, "said": "401", "fails": 1}},
                                 voice=None, userbot=types.SimpleNamespace(status="ready", ready=lambda: True),
                                 telegram=None, discord=None)
    text = asyncio.run(doctor.self_check(core))
    assert "1/2 up" in text and "notes error (refused)" in text and "mail failing (401)" in text
    assert "Tokens today: 4,000 in, 50 out" in text and "75% of input from cache" in text and "Sonnet" in text
