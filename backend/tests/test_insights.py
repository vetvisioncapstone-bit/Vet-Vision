from accounts.models import AuditLog
from analytics import insights

from .conftest import client_for

FACTS = {
    "branch": "Both branches", "forecastMonth": "December 2026", "basedOnMonths": 6,
    "totals": [
        {"measure": "Gross revenue (PHP)", "forecast": 418160.4, "lastThreeMonths": [], "mape": 5.01,
         "reliability": "Very reliable"},
        {"measure": "Service transactions", "forecast": 344.0, "lastThreeMonths": [], "mape": 9.1,
         "reliability": "Very reliable"},
    ],
    "productsToOrder": [{"product": "Dog food 1kg", "forecastUnits": 40.0, "inStock": 12.0, "suggestedOrder": 30,
                         "mape": 22.0, "reliability": "Rough guide"}],
    "busiestServices": [],
}
GOOD = {"title": "Revenue", "text": "December 2026 should bring about ₱418,160 (MAPE 5.01%).", "action": "Plan for it."}
MADE_UP = {"title": "Orders", "text": "Order 55 bags of Dog food 1kg.", "action": "Order now."}


def test_numbers_are_checked_against_the_figures():
    allowed = insights.numbers_in(FACTS)
    assert insights.unchecked(GOOD["text"], allowed) == []  # rounding to the peso is fine, months and years count
    assert insights.unchecked(MADE_UP["text"], allowed) == [55.0]
    assert insights.wrong_months(GOOD["text"], FACTS) == []
    assert insights.wrong_months("₱418,160 in January 2027.", FACTS) == ["January 2027"]  # right number, wrong month


def test_only_insights_that_pass_the_check_are_shown(admin, settings, monkeypatch):
    settings.GEMINI_API_KEY = "test"
    monkeypatch.setitem(insights.PAGES, "forecast", lambda branch: FACTS)
    monkeypatch.setattr(insights, "ask_gemini", lambda facts: [GOOD, MADE_UP])
    r = client_for(admin).get("/api/analytics/insights/", {"page": "forecast"})
    assert r.data["source"] == "ai" and r.data["insights"] == [GOOD]
    assert AuditLog.objects.filter(action="insight.generate", detail__contains="1 of 2").exists()

    monkeypatch.setattr(insights, "ask_gemini", lambda facts: [MADE_UP])
    monkeypatch.setitem(insights.PAGES, "forecast", lambda branch: {**FACTS, "branch": "Ibaan"})
    r = client_for(admin).get("/api/analytics/insights/", {"page": "forecast", "branch": "Ibaan"})
    assert r.data["source"] == "summary" and "₱418,160" in r.data["insights"][0]["text"]  # the system's own words


def test_without_a_key_the_system_summary_is_shown_and_ratings_are_logged(admin, monkeypatch):
    monkeypatch.setitem(insights.PAGES, "forecast", lambda branch: FACTS)
    r = client_for(admin).get("/api/analytics/insights/", {"page": "forecast"})
    assert r.data["source"] == "summary" and len(r.data["insights"]) == 3
    assert client_for(admin).post("/api/analytics/insights/rate/", {"page": "forecast", "helpful": True}).status_code == 204
    assert AuditLog.objects.filter(action="insight.rate", detail="useful").exists()
