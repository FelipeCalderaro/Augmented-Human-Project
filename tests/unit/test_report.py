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
