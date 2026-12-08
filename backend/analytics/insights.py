"""AI insights (Objective 4): a short "What this means" card on an analytics page, written by Google Gemini from the
figures that page already shows. It replaces the free-form chatbot the panel asked to remove: there is no chat, the
AI only interprets numbers the system computed, and every number it writes is checked against those figures before
the card is shown. When Gemini is not set up, busy, or fails the check, the card shows a plain summary written by the
system from the same figures, so the page never breaks.

Only aggregated figures and product/service names are sent; never customers, pets or medical records. Each card is
generated once per set of figures (branch, month and data) and then served from the cache.
"""
import calendar
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from core.permissions import IsAdmin

from . import views as av

log = logging.getLogger("vetvision.insights")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
CACHE_SECONDS = 24 * 3600
RETRY_SECONDS = 300  # a summary shown because Gemini failed is kept only briefly, so Gemini is tried again soon

SYSTEM = """You write the "What this means" card on the demand forecasting page of VET Vision, the analytics \
dashboard of EcoVet Animal Clinic (two branches: Ibaan and San Jose, Batangas), for the owner and administrator.

Write 3 or 4 insights from FACTS only. Each has a short title, one or two plain sentences that explain what the \
figures mean, and one suggested action.
- Use only numbers that appear in FACTS, copied exactly. Do not calculate new numbers, totals, differences or counts.
- Money is in Philippine pesos: write it like ₱418,160 (peso sign, thousands separators, no decimals). Write\nmonths as words, as in FACTS (December 2026).
- The system computed the forecasts (Moving Average of the previous 6 months). Explain them; do not redo them.
- Say how far each forecast can be trusted, using its reliability and MAPE (the usual miss in percent when the \
forecast was tested on past months). Treat "Rough guide" and "Use your judgment" forecasts with caution.
- likelyIllnesses are the diagnoses expected most next month: expectedCases already includes the illness's season
(seasonVsAverageMonth: how that month usually compares with an average month over the past years). Suggest how the
clinic can prepare (medicines, test kits, vet schedule) without giving medical advice for a patient.
- Never write a FACTS field name (such as inStock, suggestedOrder, expectedCases or seasonVsAverageMonth); say \
what it means in plain words ("3 in stock", "a suggested order of 17").
- Actions are suggestions: the final decision stays with the clinic's management.
- No veterinary medical advice. Plain English, short sentences."""

SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"title": {"type": "STRING"}, "text": {"type": "STRING"}, "action": {"type": "STRING"}},
        "required": ["title", "text", "action"],
    },
}

# Same tiers as the Forecasting page (MAPE, percent).
RELIABILITY = [(10, "Very reliable"), (20, "Reliable"), (50, "Rough guide"), (float("inf"), "Use your judgment")]


def reliability(mape):
    return None if mape is None else next(label for limit, label in RELIABILITY if mape < limit)


# ------------------------------- facts -------------------------------


def whole(n):
    """Figures go to the AI rounded to whole pesos or units, as the page shows them, so it copies them that way."""
    return None if n is None else round(n)


def month_name(key):
    return datetime.strptime(key, "%Y-%m").strftime("%B %Y")  # 2026-12 -> December 2026


def forecast_facts(branch):
    """The Forecasting page's own figures, trimmed to what the card needs."""
    r = av.Forecast().get(SimpleNamespace(query_params={"branch": branch} if branch else {}))
    d = r.data if r.status_code == 200 else {}
    if not d or d.get("empty"):
        return None

    def acc(a):
        return {"mape": a["mape"], "reliability": reliability(a["mape"])}

    totals = []
    for o in d["overall"].values():
        s = o.get("seasonal") or {}
        totals.append({
            "measure": o["label"], "forecast": whole(o["forecast"]),
            "lastThreeMonths": [{"month": month_name(h["month"]), "actual": whole(h["actual"])}
                                for h in o["history"][-3:]],
            **acc(o["accuracy"]),
            "sameMonthLastYear": whole(s.get("lastYear")), "lastYearChangePercent": s.get("seasonalChange"),
            "recentTrendPercent": s.get("trendChange"),
        })
    orders = sorted((p for p in d["products"] if p.get("toOrder")), key=lambda p: -p["toOrder"])[:5]
    services = sorted(d["services"], key=lambda s: -(s["forecast"] or 0))[:3]
    return {
        "branch": branch or "Both branches",
        "forecastMonth": month_name(d["method"]["forecastMonth"]),
        "lastYearMonth": month_name(f"{int(d['method']['forecastMonth'][:4]) - 1}{d['method']['forecastMonth'][4:]}"),
        "basedOnMonths": d["method"]["windowMonths"],
        "totals": totals,
        "productsToOrder": [{"product": p["name"], "forecastUnits": whole(p["forecast"]), "inStock": whole(p["stock"]),
                             "suggestedOrder": p["toOrder"], **acc(p["accuracy"])} for p in orders],
        "likelyIllnesses": [{"illness": i["name"], "expectedCases": whole(i["expected"]),
                             "seasonVsAverageMonth": None if i["season"]["index"] is None
                             else f"{round((i['season']['index'] - 1) * 100):+d}%",
                             "usualPeakMonths": [calendar.month_name[m] for m in i["season"]["peakMonths"]],
                             **acc(i["accuracy"])} for i in d.get("illnesses", [])[:3]],
        "busiestServices": [{"service": s["name"], "forecastVisits": whole(s["forecast"]), **acc(s["accuracy"])}
                            for s in services],
    }


PAGES = {"forecast": forecast_facts}


# ------------------------------- number check -------------------------------

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(value):
    """Every number in a value: JSON numbers, and digits inside strings (months such as 2026-12 give 2026 and 12)."""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, str):
        return [float(n.replace(",", "")) for n in NUMBER.findall(value)]
    items = value.values() if isinstance(value, dict) else value
    return [n for v in items for n in numbers_in(v)]


def unchecked(text, allowed):
    """Numbers in `text` that match none of the `allowed` figures (rounding to the peso or one decimal is fine)."""
    return [n for n in numbers_in(text) if not any(abs(n - a) <= max(0.5, abs(a) * 0.001) for a in allowed)]


MONTH = re.compile(r"\b(?:" + "|".join(calendar.month_name[1:]) + r") \d{4}\b")


def wrong_months(text, facts):
    """Month-and-year names in `text` that the facts do not hold (a right number put on the wrong month)."""
    known = set(MONTH.findall(json.dumps(facts, ensure_ascii=False)))
    return [m for m in MONTH.findall(text) if m not in known]


# ------------------------------- the summary written by the system -------------------------------


def peso(n):
    return f"₱{n:,.0f}"


def plain_summary(f):
    """Insights written from the facts without the AI: used when Gemini is off, busy or fails the number check."""
    out = []
    for t in f["totals"][:1] + f["totals"][-1:]:  # gross revenue and service demand
        money = "PHP" in t["measure"]
        value = peso(t["forecast"]) if money else f"{t['forecast']:,.0f}"
        trust = f"{t['reliability']} (MAPE {t['mape']}%)" if t["mape"] is not None else "Not enough history to test"
        out.append({"title": t["measure"].replace(" (PHP)", ""),
                    "text": f"The forecast for {f['forecastMonth']} is {value}. {trust}.",
                    "action": "Plan staff and cash for this level; compare it with the month as it runs."})
    if f["productsToOrder"]:
        p = f["productsToOrder"][0]
        out.append({"title": "Stock to order",
                    "text": f"{p['product']} has the largest suggested order: {p['suggestedOrder']:,.0f} units "
                            f"({p['inStock']:,.0f} in stock, {p['forecastUnits']:,.0f} forecast).",
                    "action": "Check the full list below before placing orders."})
    return out


# ------------------------------- Gemini -------------------------------

_resting = {}  # ponytail: per-process memory; fine for one web worker, use the cache if more workers are added
REST_SECONDS = 600  # longer than the 5-minute retry of a fallback summary, so the next try skips that model
DEADLINE_SECONDS = 30


def _models():
    names = [settings.GEMINI_MODEL, *settings.GEMINI_FALLBACK_MODEL.split(",")]
    models = list(dict.fromkeys(m.strip() for m in names if m.strip()))
    ready = [m for m in models if _resting.get(m, 0) <= time.monotonic()]
    return ready or models


def _post(body):
    """Ask each free-tier model in turn until one answers; a busy, out-of-quota, retired or unreachable model is
    rested for ten minutes. Other errors (bad key, bad request) fail the same on every model, so they stop at once."""
    models, start = _models(), time.monotonic()
    for i, model in enumerate(models):
        req = Request(GEMINI_URL.format(model=quote(model, safe="")), data=json.dumps(body).encode(), method="POST",
                      headers={"Content-Type": "application/json", "x-goog-api-key": settings.GEMINI_API_KEY})
        try:
            with urlopen(req, timeout=20) as r:
                return json.load(r)
        except (HTTPError, URLError, ConnectionError, TimeoutError) as e:
            code = getattr(e, "code", None)
            if code not in (None, 404, 429, 500, 503):
                raise
            _resting[model] = time.monotonic() + REST_SECONDS
            if i == len(models) - 1 or time.monotonic() - start > DEADLINE_SECONDS:
                raise
            log.info("event=gemini_fallback from=%s status=%s", model, code or "unreachable")


def ask_gemini(facts):
    """Gemini's insights as a list of {title, text, action}; raises on any failure."""
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": "FACTS (JSON):\n" + json.dumps(facts, separators=(",", ":"))}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192,  # thinking models spend part of it on thoughts
                             "responseMimeType": "application/json", "responseSchema": SCHEMA},
    }
    data = _post(body)
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
    items = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
    return [{k: str(i[k]).strip() for k in ("title", "text", "action")} for i in items][:4]


def generate(facts):
    """(insights, source, note). Gemini's insights that pass the number check, else the system's summary."""
    if not settings.GEMINI_API_KEY:
        return plain_summary(facts), "summary", "AI is not set up"
    try:
        items = ask_gemini(facts)
    except (HTTPError, URLError, ConnectionError, TimeoutError, ValueError, KeyError, TypeError) as e:
        log.warning("event=insights_ai_failed error=%s", type(e).__name__)
        return plain_summary(facts), "summary", "AI unavailable"
    allowed = numbers_in(facts)
    kept = [i for i in items if not unchecked(" ".join(i.values()), allowed) and not wrong_months(" ".join(i.values()), facts)]
    log.info("event=insights_checked kept=%s of=%s", len(kept), len(items))
    if not kept:
        return plain_summary(facts), "summary", f"0 of {len(items)} AI insights passed the number check"
    return kept, "ai", f"{len(kept)} of {len(items)} AI insights passed the number check"


class Insights(APIView):
    """GET ?page=forecast&branch= -> {insights: [{title, text, action}], source: ai|summary, note}. Admins only."""

    permission_classes = [IsAdmin]

    def get(self, request):
        page = request.query_params.get("page", "")
        if page not in PAGES:
            return Response({"detail": "Unknown page."}, status=400)
        facts = PAGES[page](request.query_params.get("branch", ""))
        if facts is None:
            return Response({"insights": [], "source": "summary", "note": "No records yet"})
        key = f"insights:{page}:" + hashlib.md5(json.dumps(facts, sort_keys=True).encode()).hexdigest()
        body = cache.get(key)
        if body is None:
            started = time.monotonic()
            items, source, note = generate(facts)
            body = {"insights": items, "source": source, "note": note,
                    "seconds": round(time.monotonic() - started, 1)}
            cache.set(key, body, CACHE_SECONDS if source == "ai" else RETRY_SECONDS)
            record(request, "insight.generate", target=page, detail=f"{source}: {note}, {body['seconds']} s")
        return Response(body)


class Rating(serializers.Serializer):
    page = serializers.ChoiceField(choices=list(PAGES))
    helpful = serializers.BooleanField()


class RateInsights(APIView):
    """POST {page, helpful} -> 204. The admin's rating of a card, kept in the activity log for the evaluation."""

    permission_classes = [IsAdmin]

    def post(self, request):
        s = Rating(data=request.data)
        s.is_valid(raise_exception=True)
        record(request, "insight.rate", target=s.validated_data["page"],
               detail="useful" if s.validated_data["helpful"] else "not useful")
        return Response(status=204)
