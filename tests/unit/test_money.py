import time
from datetime import date

from ah.agent.money import money, summarize


def test_summarize_signs_bills_and_formatting():
    now = time.mktime(date(2026, 10, 25).timetuple()) + 12 * 3600
    data = {
        "accounts": [{"name": "Nubank", "type": "BANK", "balance": 1234.5}],
        "transactions": [
            {"id": "a", "amount": -100, "date": "2026-10-24", "description": "Mercado", "_kind": "BANK"},
            {"id": "b", "amount": 900, "date": "2026-10-24T10:00:00Z", "description": "Monitor", "_kind": "CREDIT"},
            {"id": "c", "amount": -2000, "date": "2026-10-23", "category": "Transfer - PIX", "_kind": "BANK"},
            {"id": "d", "amount": -500, "date": "2026-10-20", "description": "Card payment", "_kind": "CREDIT"},
            {"id": "e", "amount": 5000, "date": "2026-10-05", "description": "Salário", "_kind": "BANK"},
            {"id": "f", "amount": 50, "date": "2026-09-30", "_kind": "CREDIT"},
        ],
        "bills": [{"dueDate": "2026-10-27", "totalAmount": 1500, "payments": [{"amount": 500}], "_card": "Nubank"},
                  {"dueDate": "2026-10-10", "totalAmount": 99, "_card": "Nubank"}],
    }
    s = summarize(data, big=500, now=now)
    assert s["spent_month"] == 1000  # 100 debit + 900 card; transfer, payment, income and last month left out
    assert [b["id"] for b in s["big"]] == ["b"]
    assert s["bills_due"] == [{"card": "Nubank", "amount": 1000, "due": "2026-10-27", "days": 2}]
    assert s["accounts"] == ["Nubank R$ 1.234,50"]
    assert money(-1234567.891) == "-R$ 1.234.567,89"
