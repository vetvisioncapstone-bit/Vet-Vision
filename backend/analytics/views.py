"""Read-only analytics endpoints for the admin dashboard.

All figures come straight from the database (the v_* views built on the legacy schema plus inventory) on every
request, so a sale recorded a moment ago is already in them.

The current period is the month of the latest recorded date. While that month is still running it is shown as
month-to-date and compared with the same days of the previous month. Forecasts and movers only use COMPLETE months,
and skip months in which nothing was recorded at all (a gap in the data is not a month of zero demand).
Every response says which period it covers under "asOf".
"""

import calendar
import hashlib
import math
from collections import namedtuple
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from core.clinic_calendar import opening_weight
from core.permissions import IsAdmin, branch_by_town

from . import forecast as fc

ALL = "All Branches"


# ------------------------------- helpers -------------------------------


def rows(sql, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def num(x, places=2):
    if x is None:
        return None
    if isinstance(x, Decimal):
        x = float(x)
    return round(x, places) if isinstance(x, float) else x


def add_months(d, n):
    idx = d.year * 12 + (d.month - 1) + n
    return date(idx // 12, idx % 12 + 1, 1)


def month_key(d):
    return d.strftime("%Y-%m")


def month_range(end, count):
    """`count` first-of-month dates ending at `end`, oldest first."""
    return [add_months(end, -i) for i in range(count - 1, -1, -1)]


Window = namedtuple("Window", "latest cur complete base_end")


def data_window():
    """Where the data stands. `cur` is the first day of the latest recorded month; `complete` says whether that
    month has been fully recorded (the clinic is closed every day after the latest date, so a month that ends on a
    Sunday or a holiday such as Bonifacio Day still counts); `base_end` is the last COMPLETE month.
    Returns None when nothing has been recorded."""
    latest = rows(
        "SELECT GREATEST((SELECT max(sale_date) FROM sale), (SELECT max(txn_date) FROM service_transaction)) AS d"
    )[0]["d"]
    if latest is None:
        return None
    cur = latest.replace(day=1)
    last_day = calendar.monthrange(latest.year, latest.month)[1]
    complete = not any(opening_weight(latest.replace(day=d)) for d in range(latest.day + 1, last_day + 1))
    return Window(latest, cur, complete, cur if complete else add_months(cur, -1))


def recent_months(end, count):
    """The last `count` months up to `end` in which anything was recorded, oldest first. Months with no activity
    at all are skipped, so a stretch when nobody used the system does not read as zero demand."""
    found = rows(
        "SELECT month FROM v_branch_monthly_kpi WHERE month <= %s GROUP BY month "
        "HAVING sum(sale_txns + service_txns) > 0 ORDER BY month DESC LIMIT %s",
        (end, count),
    )
    return sorted(r["month"] for r in found)


def days_in(month):
    return calendar.monthrange(month.year, month.month)[1]


# The two line views: product sales and service visits. (view, date column, transaction id, item name column)
LINES = {
    "product": ("v_sale_lines", "sale_date", "sale_id", "product_name"),
    "service": ("v_service_lines", "txn_date", "service_txn_id", "service_name"),
}


def category_filter(request):
    """('product' or 'service', category) from ?category=product:DOG FOOD or ?category=service:VACCINES, or None
    for every category (the dashboard's category filter)."""
    kind, _, name = (request.query_params.get("category") or "").partition(":")
    return (kind, name) if kind in LINES and name else None


def cat_sql(cat, kind):
    """SQL keeping only the picked category in the `kind` line view. The other view has none of it, so it gets
    nothing at all (a product category has no service visits)."""
    if not cat:
        return "", ()
    return (" AND category = %s", (cat[1],)) if cat[0] == kind else (" AND FALSE", ())


def period_totals(start, end, bsql, bparams, cat=None):
    """Revenue and transaction counts between two dates, straight from the line views (one category, if given)."""
    psql, pparams = cat_sql(cat, "product")
    ssql, sparams = cat_sql(cat, "service")
    sale = rows(
        "SELECT COALESCE(sum(line_total), 0) AS gross, COALESCE(sum(line_profit), 0) AS profit, "
        "count(DISTINCT sale_id) AS txns FROM v_sale_lines WHERE sale_date BETWEEN %s AND %s" + bsql + psql,
        (start, end, *bparams, *pparams),
    )[0]
    svc = rows(
        "SELECT COALESCE(sum(line_total), 0) AS gross, COALESCE(sum(line_profit), 0) AS profit, "
        "count(DISTINCT service_txn_id) AS txns FROM v_service_lines WHERE txn_date BETWEEN %s AND %s" + bsql + ssql,
        (start, end, *bparams, *sparams),
    )[0]
    return {
        "sales": float(sale["gross"]), "services": float(svc["gross"]),
        "total": float(sale["gross"]) + float(svc["gross"]),
        "profit": float(sale["profit"]) + float(svc["profit"]),
        "saleTxns": sale["txns"], "serviceTxns": svc["txns"],
    }


def picked_month(request, win):
    """First day of the month picked with ?month=YYYY-MM, or None for the latest (running) month. A month after the
    latest one, or anything unreadable, also means the latest."""
    try:
        month = datetime.strptime(request.query_params.get("month") or "", "%Y-%m").date()
    except ValueError:
        return None
    return month if month < win.cur else None


def active_months():
    """Every month with any sale or visit, newest first ('YYYY-MM'): the choices for the dashboard's month filter."""
    return [month_key(r["month"]) for r in rows(
        "SELECT month FROM v_branch_monthly_kpi GROUP BY month HAVING sum(sale_txns + service_txns) > 0 ORDER BY month DESC")]


def branch_filter(request):
    """(branch row or None, sql fragment, params). The UI names branches by town."""
    town = (request.query_params.get("branch") or "").strip()
    if not town or town == ALL:
        return None, "", ()
    branch = branch_by_town(town)
    return branch, " AND branch_id = %s", (branch.branch_id,)


def as_of(win, month=None):
    """`month` defaults to the current (latest) month; `partial` is true while that month is still running."""
    month = month or win.cur
    return {
        "latestDate": win.latest.isoformat(),
        "month": month_key(month),
        "partial": (month == win.cur and not win.complete),
    }


def empty():
    return Response({"asOf": {"latestDate": None, "month": None}, "empty": True})


def kpi_rows(start, end, extra="", params=()):
    return rows(
        "SELECT branch_id, branch_name, month, sale_txns, service_txns, sales_gross, service_gross, total_gross, "
        "total_profit FROM v_branch_monthly_kpi WHERE month BETWEEN %s AND %s" + extra + " ORDER BY month",
        (start, end, *params),
    )


def category_kpi_rows(start, end, bsql, bparams, cat):
    """kpi_rows for one category, added up from the line views (the monthly KPI view has no categories)."""
    out = {}
    for kind, (view, _, id_col, _) in LINES.items():
        csql, cparams = cat_sql(cat, kind)
        for r in rows(
            f"SELECT branch_id, branch_name, month, count(DISTINCT {id_col}) AS txns, sum(line_total) AS gross "
            f"FROM {view} WHERE month BETWEEN %s AND %s" + bsql + csql + " GROUP BY 1, 2, 3",
            (start, end, *bparams, *cparams),
        ):
            k = out.setdefault((r["branch_id"], r["month"]), {
                "branch_id": r["branch_id"], "branch_name": r["branch_name"], "month": r["month"],
                "sale_txns": 0, "service_txns": 0, "total_gross": 0.0})
            k["sale_txns" if kind == "product" else "service_txns"] += r["txns"]
            k["total_gross"] += float(r["gross"] or 0)
    return sorted(out.values(), key=lambda r: r["month"])


def categories():
    """The choices for the dashboard's category filter."""
    return {kind: [r["category"] for r in rows(
        f"SELECT DISTINCT category FROM {table} WHERE category IS NOT NULL AND category <> '' ORDER BY 1")]
        for kind, table in (("product", "product"), ("service", "service"))}


def sum_by_month(kpi, field):
    out = {}
    for r in kpi:
        out[r["month"]] = out.get(r["month"], 0) + float(r[field] or 0)
    return out


def same_day_last_year(d):
    """The same calendar date a year earlier (29 February becomes the 28th)."""
    return d.replace(year=d.year - 1, day=min(d.day, days_in(d.replace(year=d.year - 1, day=1))))


def branch_towns():
    return {r["branch_id"]: r["town"] for r in rows("SELECT branch_id, town FROM branch")}


# ------------------------------- overview -------------------------------


class Overview(APIView):
    """Dashboard cards, 12-month trend, branch share and most availed services for the current month, or for a past
    month picked with ?month=YYYY-MM. ?category=product:<category> or service:<category> narrows every figure to that
    category; for a product category the services table becomes the best-selling products. While the month is running the cards are month-to-date and compare with the
    same days of the last month; a past month is complete and compares with the whole month before it.
    Stock counts are today's for the current month, and for a past month as they stood at its end (rebuilt from the
    stock ledger)."""

    permission_classes = [IsAdmin]

    def get(self, request):
        win = data_window()
        if not win:
            return empty()
        _, bsql, bparams = branch_filter(request)
        cat = category_filter(request)
        picked = picked_month(request, win)
        if picked:
            cur, latest = picked, add_months(picked, 1) - timedelta(days=1)
        else:
            cur, latest = win.cur, win.latest
        partial = cur == win.cur and not win.complete
        prev = add_months(cur, -1)
        # A running month is compared with the same number of days of the month before; a complete one with all of it.
        prev_end = prev.replace(day=min(latest.day, days_in(prev)) if partial else days_in(prev))
        towns = branch_towns()

        now = period_totals(cur, latest, bsql, bparams, cat)
        before = period_totals(prev, prev_end, bsql, bparams, cat)

        kpi = (category_kpi_rows(add_months(cur, -11), cur, bsql, bparams, cat) if cat
               else kpi_rows(add_months(cur, -11), cur, bsql, bparams))
        total_by_month = sum_by_month(kpi, "total_gross")
        trend = []
        for m in month_range(cur, 12):
            per_branch = {towns.get(r["branch_id"], r["branch_name"]): num(r["total_gross"]) for r in kpi if r["month"] == m}
            trend.append({"month": month_key(m), "total": num(total_by_month.get(m, 0)), "branches": per_branch,
                          "partial": m == win.cur and not win.complete})

        share = [{
            "branch": towns.get(r["branch_id"], r["branch_name"]), "total": num(r["total_gross"]),
            "transactions": r["sale_txns"] + r["service_txns"],
        } for r in kpi if r["month"] == cur]

        if cat:  # owners who bought or availed something in the category
            view, date_col, _, _ = LINES[cat[0]]
            clients = rows(
                f"SELECT count(DISTINCT customer_id) AS n FROM {view} WHERE {date_col} BETWEEN %s AND %s"
                + bsql + " AND category = %s", (cur, latest, *bparams, cat[1]))[0]["n"]
        else:
            clients = rows(
                "SELECT count(DISTINCT customer_id) AS n FROM ("
                " SELECT customer_id FROM sale WHERE sale_date BETWEEN %s AND %s" + bsql +
                " UNION SELECT customer_id FROM service_transaction WHERE txn_date BETWEEN %s AND %s" + bsql +
                ") t WHERE customer_id IS NOT NULL",
                (cur, latest, *bparams, cur, latest, *bparams),
            )[0]["n"]
        # Stock is about products: a product category counts its own items; a service category has none.
        ssql, sparams = ((" AND i.product_id IN (SELECT product_id FROM product WHERE category = %s)", (cat[1],))
                         if cat and cat[0] == "product" else ("", ()))

        if picked and latest < win.latest:
            # A past month: stock as it stood at the month's end, rebuilt from the stock ledger (every opening count,
            # sale, delivery and adjustment). Items with no movement yet by then are not counted.
            stock = rows(
                "SELECT count(DISTINCT i.product_id) FILTER (WHERE b.q <= COALESCE(i.reorder_point, 0)) AS low, "
                "count(DISTINCT i.product_id) FILTER (WHERE b.q <= 0) AS out_of_stock, count(DISTINCT i.product_id) AS tracked "
                "FROM inventory i JOIN (SELECT product_id, branch_id, sum(quantity_change) AS q FROM inventory_transaction "
                "WHERE txn_date <= %s GROUP BY 1, 2) b USING (product_id, branch_id) WHERE TRUE"
                + bsql.replace("branch_id", "i.branch_id") + ssql,
                (latest, *bparams, *sparams),
            )[0]
        else:
            stock = rows(
                "SELECT count(DISTINCT product_id) FILTER (WHERE quantity_on_hand <= COALESCE(reorder_point, 0)) AS low, "
                "count(DISTINCT product_id) FILTER (WHERE quantity_on_hand <= 0) AS out_of_stock, "
                "count(DISTINCT product_id) AS tracked "
                "FROM inventory i WHERE TRUE" + bsql + ssql,
                (*bparams, *sparams),
            )[0]
        if cat and cat[0] == "service":
            stock = {"low": None, "out_of_stock": None, "tracked": None}

        # Most availed services, or the best-selling products when a product category is picked.
        top_kind = cat[0] if cat else "service"
        view, date_col, id_col, name_col = LINES[top_kind]
        csql, cparams = cat_sql(cat, top_kind)
        svc = {}
        for (start, end), key in (((cur, latest), "current"), ((prev, prev_end), "previous")):
            for r in rows(
                f"SELECT {name_col} AS name, branch_id, count(DISTINCT {id_col}) AS txns FROM {view} "
                f"WHERE {date_col} BETWEEN %s AND %s" + bsql + csql + " GROUP BY 1, 2",
                (start, end, *bparams, *cparams),
            ):
                svc.setdefault((r["name"], r["branch_id"]), {"current": 0, "previous": 0})[key] = r["txns"]
        top_services = [
            {"service": name, "branch": towns.get(bid, bid), "count": v["current"], "previous": v["previous"],
             "changePct": num(fc.growth_rate(v["current"], v["previous"]), 1)}
            for (name, bid), v in sorted(svc.items(), key=lambda kv: -kv[1]["current"])[:8]
        ]

        return Response({
            "asOf": as_of(win, cur),
            "months": active_months(),
            "current": {"from": cur.isoformat(), "to": latest.isoformat()},
            "comparison": {"from": prev.isoformat(), "to": prev_end.isoformat(),
                           "label": "same days last month" if partial else "previous month"},
            "kpis": {
                "totalSales": num(now["total"]),
                "previousTotalSales": num(before["total"]),
                "growthRate": num(fc.growth_rate(now["total"], before["total"]), 1),
                "clientsServed": clients,
                "lowStockItems": stock["low"],
                "outOfStockItems": stock["out_of_stock"],
                "trackedItems": stock["tracked"],
            },
            "trend": trend,
            "branchShare": share,
            "topServices": top_services,
            "topKind": top_kind,
            "categories": categories(),
        })


class Live(APIView):
    """Today's activity: cheap enough to poll every few seconds. `today` is the latest date with records, which is
    the real current day whenever the clinic is recording. With ?month=YYYY-MM (a past month) it is that month's
    last recorded day instead, and the recent transactions are the last ones of that month."""

    permission_classes = [IsAdmin]

    def get(self, request):
        win = data_window()
        if not win:
            return empty()
        branch, bsql, bparams = branch_filter(request)
        cat = category_filter(request)
        towns = branch_towns()
        picked = picked_month(request, win)
        until = add_months(picked, 1) - timedelta(days=1) if picked else win.latest
        day = win.latest
        if picked:
            day = rows(
                "SELECT GREATEST((SELECT max(sale_date) FROM sale WHERE sale_date BETWEEN %s AND %s), "
                "(SELECT max(txn_date) FROM service_transaction WHERE txn_date BETWEEN %s AND %s)) AS d",
                (picked, until, picked, until),
            )[0]["d"] or until
        totals = {
            town: {"sales": 0.0, "services": 0.0, "total": 0.0, "saleTxns": 0, "serviceTxns": 0}
            for bid, town in towns.items() if not branch or bid == branch.branch_id
        }
        for kind, money, count in (("product", "sales", "saleTxns"), ("service", "services", "serviceTxns")):
            view, date_col, id_col, _ = LINES[kind]
            csql, cparams = cat_sql(cat, kind)
            for r in rows(
                f"SELECT branch_id, sum(line_total) AS gross, count(DISTINCT {id_col}) AS txns FROM {view} "
                f"WHERE {date_col} = %s" + bsql + csql + " GROUP BY branch_id",
                (day, *bparams, *cparams),
            ):
                t = totals[towns[r["branch_id"]]]
                t[money], t[count] = float(r["gross"]), r["txns"]
                t["total"] += float(r["gross"])
        overall = {k: sum(v[k] for v in totals.values()) for k in ("sales", "services", "total", "saleTxns", "serviceTxns")}
        # With a category, only the sales and visits that include it (their whole amount is shown).
        psql, pparams = cat_sql(cat, "product")
        vsql, vparams = cat_sql(cat, "service")
        if cat:
            psql = " AND s.sale_id IN (SELECT sale_id FROM v_sale_lines WHERE TRUE" + psql + ")"
            vsql = " AND x.service_txn_id IN (SELECT service_txn_id FROM v_service_lines WHERE TRUE" + vsql + ")"
        recent = rows(
            "SELECT kind, id, d, t, branch_id, customer, amount FROM ("
            " SELECT 'Sale' AS kind, s.sale_id AS id, s.sale_date AS d, s.sale_time AS t, s.branch_id, "
            "  COALESCE(c.customer_name, 'Walk-in') AS customer, s.total_amount AS amount "
            "  FROM sale s LEFT JOIN customer c ON c.customer_id = s.customer_id WHERE TRUE" + psql +
            " UNION ALL SELECT 'Visit', x.service_txn_id, x.txn_date, x.txn_time, x.branch_id, "
            "  COALESCE(c.customer_name, 'Walk-in'), x.total_amount "
            "  FROM service_transaction x LEFT JOIN customer c ON c.customer_id = x.customer_id WHERE TRUE" + vsql +
            ") u WHERE d <= %s" + bsql + " ORDER BY d DESC, t DESC NULLS LAST, id DESC LIMIT 10",
            (*pparams, *vparams, until, *bparams),
        )
        return Response({
            "asOf": as_of(win),
            "today": day.isoformat(),
            "isToday": day == timezone.localdate(),
            "totals": overall,
            "byBranch": totals,
            "recent": [{
                "kind": r["kind"], "id": r["id"], "date": r["d"].isoformat(),
                "time": r["t"].strftime("%H:%M") if r["t"] else None,
                "branch": towns.get(r["branch_id"], r["branch_id"]), "customer": r["customer"], "amount": num(r["amount"]),
            } for r in recent],
        })


# ------------------------------- sales analytics -------------------------------


class SalesAnalytics(APIView):
    """Branch comparison for one year plus KPIs for the latest three complete months. The running month, if
    any, is listed in the monthly chart (marked partial) but kept out of the KPIs so they compare whole months."""

    permission_classes = [IsAdmin]

    def get(self, request):
        win = data_window()
        if not win:
            return empty()
        month = win.cur  # last month shown in the chart
        _, bsql, bparams = branch_filter(request)
        towns = branch_towns()

        years = [int(r["y"]) for r in rows("SELECT DISTINCT extract(year FROM month) AS y FROM v_branch_monthly_kpi ORDER BY 1 DESC")]
        try:
            year = int(request.query_params.get("year") or month.year)
        except ValueError:
            year = month.year
        if year not in years:
            year = month.year

        # The whole previous year is fetched: December for January's month-on-month growth, and every month for
        # the same-month-last-year comparison.
        kpi = kpi_rows(date(year - 1, 1, 1), date(year, 12, 1), bsql, bparams)
        monthly, by_month_total = [], sum_by_month(kpi, "total_gross")
        for m in month_range(date(year, 12, 1), 12):
            if m > month:
                break
            partial = m == win.cur and not win.complete
            last_year = add_months(m, -12)
            if partial:  # the running month against the same days of last year's month, not all of it
                ly_total = period_totals(last_year, same_day_last_year(win.latest), bsql, bparams)["total"]
            else:
                ly_total = by_month_total.get(last_year, 0)
            entry = {"month": month_key(m), "branches": {}, "partial": partial,
                     "lastYear": num(ly_total) if ly_total else None,
                     "yoyGrowth": num(fc.growth_rate(by_month_total.get(m, 0), ly_total), 1)}
            for r in kpi:
                if r["month"] == m:
                    entry["branches"][towns.get(r["branch_id"], r["branch_name"])] = {
                        "sales": num(r["sales_gross"]), "services": num(r["service_gross"]),
                        "total": num(r["total_gross"]), "profit": num(r["total_profit"]),
                        "saleTxns": r["sale_txns"], "serviceTxns": r["service_txns"],
                    }
            entry["total"] = num(by_month_total.get(m, 0))
            prev = add_months(m, -1)
            if partial:  # and against the same days of the month before, not all of it
                prev_total = period_totals(prev, prev.replace(day=min(win.latest.day, days_in(prev))), bsql, bparams)["total"]
            else:
                prev_total = by_month_total.get(prev, 0)
            entry["prevMonth"] = num(prev_total) if prev_total else None
            entry["growthRate"] = num(fc.growth_rate(by_month_total.get(m, 0), prev_total), 1)
            monthly.append(entry)

        # Year to date per branch, against the same dates a year earlier, plus size-neutral measures so a new or
        # smaller branch can be compared fairly with a bigger one (average sale, margin, revenue per month, share).
        period_end = min(date(year, 12, 31), win.latest)
        period_start = date(year, 1, 1)
        active = {}  # branch -> months with any record this year (the running month as the share of it elapsed)
        for r in kpi:
            if r["month"].year == year and r["sale_txns"] + r["service_txns"]:
                share = win.latest.day / days_in(r["month"]) if r["month"] == win.cur and not win.complete else 1
                active[r["branch_id"]] = active.get(r["branch_id"], 0) + share
        opened = {r["branch_id"]: r["date_opened"] for r in rows("SELECT branch_id, date_opened FROM branch")}
        per_branch = {}
        for bid, town in towns.items():
            if bsql and bid not in bparams:
                continue
            # A branch that opened after last year's period began has no full year to compare with: its growth
            # would only measure the opening, so it is reported as not comparable instead of, say, +300%.
            new_branch = bool(opened.get(bid) and opened[bid] > date(year - 1, 1, 1))
            only = " AND branch_id = %s"
            now = period_totals(period_start, period_end, only, (bid,))
            before = period_totals(date(year - 1, 1, 1), same_day_last_year(period_end), only, (bid,))
            txns = now["saleTxns"] + now["serviceTxns"]
            per_branch[town] = {
                **{k: num(v) for k, v in now.items()},
                "lastYear": num(before["total"]) if before["total"] else None,
                "yoyGrowth": None if new_branch else num(fc.growth_rate(now["total"], before["total"]), 1),
                "openedOn": opened[bid].isoformat() if new_branch else None,
                "margin": num(now["profit"] / now["total"] * 100, 1) if now["total"] else None,
                "avgTicket": num(now["total"] / txns) if txns else None,
                "perMonth": num(now["total"] / active[bid]) if active.get(bid) else None,
                "monthsActive": num(active.get(bid, 0), 1),
            }
        all_total = sum(b["total"] or 0 for b in per_branch.values())
        for b in per_branch.values():
            b["share"] = num(b["total"] / all_total * 100, 1) if all_total else None

        # KPI window: the last three complete months of the chosen year (the latest three for the running year)
        # versus the three before them, so every section on the page follows the year picked.
        w_months = recent_months(win.base_end if year == month.year else date(year, 12, 1), 3)
        p_months = recent_months(add_months(w_months[0], -1), 3) if w_months else []
        if not w_months:
            return empty()
        w_start, w_end = w_months[0], w_months[-1]

        def in_months(months):
            return rows(
                "SELECT sale_txns, service_txns, total_gross FROM v_branch_monthly_kpi WHERE month = ANY(%s)" + bsql,
                (months, *bparams),
            ) if months else []

        cur, prv = in_months(w_months), in_months(p_months)
        cur_total = sum(float(r["total_gross"]) for r in cur)
        prv_total = sum(float(r["total_gross"]) for r in prv)
        days = sum(days_in(m) for m in w_months)
        txns = sum(r["sale_txns"] + r["service_txns"] for r in cur)

        cat = rows(
            "SELECT category, sum(line_total) AS revenue FROM v_service_lines WHERE month = ANY(%s)" + bsql +
            " GROUP BY category ORDER BY revenue DESC LIMIT 1",
            (w_months, *bparams),
        )

        # Products and services are ranked separately (services earn far more per line, so one mixed list hid the
        # products): products by units sold, services by visits, each with its revenue and its trend against the
        # three months before.
        def ranked(view, name_col, count_sql, months):
            if not months:
                return []
            return rows(
                f"SELECT {name_col} AS name, category, branch_id, {count_sql} AS count, sum(line_total) AS revenue "
                f"FROM {view} WHERE month = ANY(%s)" + bsql + f" GROUP BY {name_col}, category, branch_id",
                (months, *bparams),
            )

        def top(view, name_col, count_sql):
            before = {(r["name"], r["branch_id"]): float(r["count"] or 0) for r in ranked(view, name_col, count_sql, p_months)}
            now = sorted(ranked(view, name_col, count_sql, w_months), key=lambda r: (-float(r["count"] or 0), -float(r["revenue"] or 0)))
            return [{
                "item": r["name"], "category": r["category"], "branch": towns.get(r["branch_id"], r["branch_id"]),
                "count": num(r["count"]), "revenue": num(r["revenue"]),
                "previous": num(before.get((r["name"], r["branch_id"]), 0)),
                "trendPct": num(fc.growth_rate(float(r["count"] or 0), before.get((r["name"], r["branch_id"]), 0)), 1),
            } for r in now[:10]]

        year_start, year_end = date(year, 1, 1), date(year, 12, 31)
        ranking = rows(
            "SELECT service_name, category, count(DISTINCT service_txn_id) AS txns, sum(quantity) AS units, "
            "sum(line_total) AS revenue FROM v_service_lines WHERE txn_date BETWEEN %s AND %s" + bsql +
            " GROUP BY service_name, category HAVING count(*) > 0 ORDER BY txns DESC, service_name",
            (year_start, year_end, *bparams),
        )
        fmt = lambda r: {"service": r["service_name"], "category": r["category"], "transactions": r["txns"],
                         "revenue": num(r["revenue"])}

        return Response({
            "asOf": as_of(win),
            "year": year,
            "years": years,
            "period": {"from": period_start.isoformat(), "to": period_end.isoformat(),
                       "lastYearTo": same_day_last_year(period_end).isoformat()},
            "monthly": monthly,
            "perBranch": per_branch,
            "kpis": {
                "window": {"from": month_key(w_start), "to": month_key(w_end),
                           "previousFrom": month_key(p_months[0]) if p_months else None,
                           "previousTo": month_key(p_months[-1]) if p_months else None},
                "avgDailyTransactions": num(txns / days if days else 0),
                "topServiceCategory": cat[0]["category"] if cat else None,
                "revenue": num(cur_total),
                "previousRevenue": num(prv_total),
                "revenueGrowth": num(fc.growth_rate(cur_total, prv_total), 1),
            },
            "topProducts": top("v_sale_lines", "product_name", "sum(quantity)"),
            "topServices": top("v_service_lines", "service_name", "count(DISTINCT service_txn_id)"),
            "mostAvailedServices": [fmt(r) for r in ranking[:5]],
            "leastAvailedServices": [fmt(r) for r in ranking[::-1][:5]],
        })


# ------------------------------- inventory -------------------------------


STOCK_OUT_MONTHS = 12


def stock_outs(win, bsql, bparams, towns):
    """Stock-out frequency (thesis KPI 6): how many times a product's stock level reached zero. The running balance
    is rebuilt from inventory_transaction; an instance is a day that ends at 0 after a day that did not."""
    months = recent_months(win.base_end, STOCK_OUT_MONTHS)
    if not months:
        return {"monthly": [], "total": {}, "worst": []}
    events = rows(
        "WITH bal AS (SELECT product_id, branch_id, txn_date, txn_id, "
        "  sum(quantity_change) OVER (PARTITION BY product_id, branch_id ORDER BY txn_date, txn_id) AS bal "
        "  FROM inventory_transaction WHERE txn_date <= %s), "
        "eod AS (SELECT DISTINCT ON (product_id, branch_id, txn_date) product_id, branch_id, txn_date, bal FROM bal "
        "  ORDER BY product_id, branch_id, txn_date, txn_id DESC), "
        "flag AS (SELECT *, lag(bal) OVER (PARTITION BY product_id, branch_id ORDER BY txn_date) AS prev FROM eod) "
        "SELECT f.branch_id, f.product_id, p.product_name AS name, date_trunc('month', f.txn_date)::date AS month "
        "FROM flag f JOIN product p ON p.product_id = f.product_id "
        "WHERE f.bal <= 0 AND COALESCE(f.prev, 1) > 0 AND f.txn_date >= %s" + bsql.replace("branch_id", "f.branch_id"),
        (win.latest, months[0], *bparams),
    )
    wanted = set(months)
    monthly = {m: {t: 0 for t in towns.values()} for m in months}
    per_item, total = {}, {t: 0 for t in towns.values()}
    for e in events:
        if e["month"] not in wanted:
            continue
        town = towns.get(e["branch_id"], e["branch_id"])
        monthly[e["month"]][town] = monthly[e["month"]].get(town, 0) + 1
        total[town] = total.get(town, 0) + 1
        key = (town, e["name"])
        per_item[key] = per_item.get(key, 0) + 1
    worst = sorted(({"branch": b, "name": n, "times": t} for (b, n), t in per_item.items()),
                   key=lambda r: (-r["times"], r["name"]))[:8]
    return {"months": STOCK_OUT_MONTHS,
            "monthly": [{"month": month_key(m), "branches": monthly[m]} for m in months],
            "total": total, "worst": worst}


class InventoryAnalytics(APIView):
    """Inventory movement, fast/slow-moving classification (tercile rule) and stock-out counts."""

    permission_classes = [IsAdmin]

    def get(self, request):
        win = data_window()
        if not win:
            return empty()
        _, bsql, bparams = branch_filter(request)
        towns = branch_towns()
        months = recent_months(win.base_end, fc.WINDOW)  # complete months with activity only
        if not months:
            return empty()
        start, month = months[0], months[-1]

        sold = {
            (r["branch_id"], r["product_id"]): float(r["units"] or 0)
            for r in rows(
                "SELECT branch_id, product_id, sum(quantity) AS units FROM v_sale_lines "
                "WHERE month = ANY(%s)" + bsql + " GROUP BY branch_id, product_id",
                (months, *bparams),
            )
        }
        inv = rows(
            "SELECT i.branch_id, i.product_id, p.product_name AS name, p.category, i.quantity_on_hand, i.reorder_point "
            "FROM inventory i JOIN product p ON p.product_id = i.product_id WHERE TRUE" + bsql.replace("branch_id", "i.branch_id"),
            bparams,
        )
        groups = {}
        for r in inv:
            units = sold.get((r["branch_id"], r["product_id"]), 0.0)
            groups.setdefault((r["branch_id"], r["category"]), []).append({
                "productId": r["product_id"], "name": r["name"], "category": r["category"],
                "branch": towns.get(r["branch_id"], r["branch_id"]),
                "unitsSold": num(units), "avg_units": units / len(months),
                "stock": num(r["quantity_on_hand"]), "reorderPoint": num(r["reorder_point"]),
            })
        items = []
        for group in groups.values():
            for row in fc.classify_movers(group):
                row["avgMonthlyUnits"] = num(row.pop("avg_units"))
                items.append(row)
        items.sort(key=lambda r: (-r["avgMonthlyUnits"], r["name"]))

        summary = {}
        for r in items:
            s = summary.setdefault(r["branch"], {"fast": 0, "moderate": 0, "slow": 0, "outOfStock": 0, "lowStock": 0})
            s[r["movement"]] += 1
            s["outOfStock"] += 1 if (r["stock"] or 0) == 0 else 0
            s["lowStock"] += 1 if (r["stock"] or 0) <= (r["reorderPoint"] or 0) else 0

        return Response({
            "asOf": as_of(win),
            "window": {"from": month_key(start), "to": month_key(month), "months": len(months)},
            "summary": summary,
            "stockOuts": stock_outs(win, bsql, bparams, towns),
            "items": items,
        })


# ------------------------------- forecasting -------------------------------

HISTORY_MONTHS = 18  # 6 to forecast from + 12 back-tested months


def _series(by_month, months):
    return [float(by_month.get(m, 0)) for m in months]


def _demand_rows(sql_source, id_col, months, bsql, bparams):
    data = {}
    for r in rows(
        f"SELECT {id_col} AS id, month, sum(quantity) AS units FROM {sql_source} "
        "WHERE month BETWEEN %s AND %s" + bsql + f" GROUP BY {id_col}, month",
        (months[0], months[-1], *bparams),
    ):
        data.setdefault(r["id"], {})[r["month"]] = float(r["units"] or 0)
    return data


def _months_between(first, last):
    out = []
    while first <= last:
        out.append(first)
        first = add_months(first, 1)
    return out


def _past_years(by_month, months, predicted, target):
    """The seasonal check from every year on record: how `target`'s calendar month usually compares with an average
    month, and the forecast scaled by that (see fc.seasonal_profile)."""
    profile = fc.seasonal_profile({m: by_month.get(m, 0.0) for m in months})
    index = profile[target.month]
    return {"index": index, "years": profile["years"], "peakMonths": fc.peak_months(profile),
            "profile": [profile[m] for m in range(1, 13)],
            "ifLikePastYears": None if index is None or predicted is None else num(predicted * index)}


def _illnesses(last, target, bsql, bparams):
    """Cases per diagnosis per month from the consultation records, each forecast with the Moving Average and
    adjusted by its season (some illnesses come in waves at the same time every year). Post-operative check-ups and
    healthy routine visits are not illnesses and are left out; a diagnosis needs 12 cases on record to be forecast."""
    found = rows("SELECT min(record_date) AS d FROM medical_record WHERE coalesce(trim(diagnosis), '') <> ''" + bsql,
                 bparams)[0]["d"]
    if found is None:
        return []
    months = _months_between(found.replace(day=1), last)
    counts, names = {}, {}
    for r in rows(
        "SELECT lower(trim(diagnosis)) AS k, min(trim(diagnosis)) AS name, "
        "date_trunc('month', record_date)::date AS month, count(*) AS n FROM medical_record "
        "WHERE coalesce(trim(diagnosis), '') <> '' AND diagnosis NOT ILIKE 'post-operative%%' "
        "AND diagnosis NOT ILIKE 'healthy%%' "
        "AND record_date < %s" + bsql + " GROUP BY 1, 3",
        (add_months(last, 1), *bparams),
    ):
        counts.setdefault(r["k"], {})[r["month"]] = float(r["n"])
        names.setdefault(r["k"], r["name"])
    recent = months[-HISTORY_MONTHS:]
    out = []
    for k, by_month in counts.items():
        if sum(by_month.values()) < 12:
            continue
        series = _series(by_month, recent)
        predicted = fc.moving_average(series) or 0.0
        season = _past_years(by_month, months, predicted, target)
        out.append({
            "name": names[k],
            "history": [{"month": month_key(m), "cases": num(v)} for m, v in zip(recent[-12:], series[-12:])],
            "forecast": num(predicted), "accuracy": fc.accuracy(series), "season": season,
            "expected": season["ifLikePastYears"] if season["ifLikePastYears"] is not None else num(predicted),
        })
    return sorted(out, key=lambda i: (-i["expected"], i["name"]))


def _categories(kind, last, target, bsql, bparams):
    """Demand per category per month, the units sold for a product category and the visits for a service category,
    forecast with the Moving Average and checked against every year on record for the months it peaks (like
    _illnesses). It tells the clinic which kinds of stock and services to prepare, not just which items."""
    view, _, id_col, _ = LINES[kind]
    measure = "sum(quantity)" if kind == "product" else f"count(DISTINCT {id_col})"
    counts = {}
    for r in rows(
        f"SELECT category, month, {measure} AS n FROM {view} "
        "WHERE month <= %s AND coalesce(category, '') <> ''" + bsql + " GROUP BY 1, 2",
        (last, *bparams),
    ):
        counts.setdefault(r["category"], {})[r["month"]] = float(r["n"] or 0)
    if not counts:
        return []
    months = _months_between(min(m for c in counts.values() for m in c), last)
    recent = months[-HISTORY_MONTHS:]
    out = []
    for name, by_month in counts.items():
        series = _series(by_month, recent)
        if not any(series[-fc.WINDOW:]):
            continue  # nothing in the last six months: no longer sold or offered
        predicted = fc.moving_average(series) or 0.0
        season = _past_years(by_month, months, predicted, target)
        out.append({
            "name": name,
            "history": [{"month": month_key(m), "value": num(v)} for m, v in zip(recent[-12:], series[-12:])],
            "forecast": num(predicted), "accuracy": fc.accuracy(series), "season": season,
            "expected": season["ifLikePastYears"] if season["ifLikePastYears"] is not None else num(predicted),
        })
    return sorted(out, key=lambda c: (-c["expected"], c["name"]))


def _order_advice(months, bsql, bparams):
    """product_id -> {stock, safety, need}, worked out branch by branch and then added up: each branch orders for
    its own shelf, so one branch's surplus never hides the other's shortage.

    need = forecast + safety stock - stock on hand, rounded up (never below 0). The safety stock is the item's
    reorder point at that branch (about ten days of its demand, see seed_stock): it covers the supplier's 3-8 day
    delivery time and a busier-than-average month. Without it, stock after ordering equals the forecast exactly
    and an average under-forecasts about half the time."""
    demand = {}
    for r in rows(
        "SELECT product_id AS id, branch_id, month, sum(quantity) AS units FROM v_sale_lines "
        "WHERE month BETWEEN %s AND %s" + bsql + " GROUP BY 1, 2, 3",
        (months[0], months[-1], *bparams),
    ):
        demand.setdefault((r["id"], r["branch_id"]), {})[r["month"]] = float(r["units"] or 0)
    shelves = {(r["product_id"], r["branch_id"]): (float(r["quantity_on_hand"] or 0), float(r["reorder_point"] or 0))
               for r in rows("SELECT product_id, branch_id, quantity_on_hand, reorder_point FROM inventory WHERE TRUE"
                             + bsql, bparams)}
    advice = {}
    for key in demand.keys() | shelves.keys():
        stock, safety = shelves.get(key, (0.0, 0.0))
        forecast = fc.moving_average(_series(demand.get(key, {}), months)) or 0.0
        a = advice.setdefault(key[0], {"stock": 0.0, "safety": 0.0, "need": 0})
        a["stock"] += stock
        a["safety"] += safety
        a["need"] += max(0, math.ceil(forecast + safety - stock))
    return advice


def _stockouts(months, bsql, bparams):
    """product_id -> {month: {"daysOut", "lost"}}: days a branch's shelf closed at zero, and the units it probably
    could not sell then (fc.lost_demand), added up over the branches in scope. Rebuilt day by day from the stock
    ledger (inventory_transaction), which records every opening count, sale, delivery and adjustment.
    ponytail: a Python day loop over every product and branch (about 400k steps, under a second); move it to SQL
    with generate_series if the catalog grows tenfold."""
    start, end = months[0], add_months(months[-1], 1) - timedelta(days=1)
    wanted = set(months)
    moves, sold = {}, {}
    for r in rows("SELECT product_id, branch_id, txn_date, sum(quantity_change) AS q FROM inventory_transaction "
                  "WHERE txn_date <= %s" + bsql + " GROUP BY 1, 2, 3", (end, *bparams)):
        moves.setdefault((r["product_id"], r["branch_id"]), {})[r["txn_date"]] = float(r["q"] or 0)
    for r in rows("SELECT product_id, branch_id, sale_date, sum(quantity) AS q FROM v_sale_lines "
                  "WHERE sale_date BETWEEN %s AND %s" + bsql + " GROUP BY 1, 2, 3", (start, end, *bparams)):
        sold[(r["product_id"], r["branch_id"], r["sale_date"])] = float(r["q"] or 0)

    out = {}
    for (pid, branch), by_day in moves.items():
        first = min(by_day)
        balance = sum(q for d, q in by_day.items() if d < start)
        tally = {}  # month -> [days in, sold in, days out, sold out]
        day = start
        while day <= end:
            balance += by_day.get(day, 0.0)
            m = day.replace(day=1)
            if day >= first and m in wanted:
                t = tally.setdefault(m, [0, 0.0, 0, 0.0])
                units = sold.get((pid, branch, day), 0.0)
                if balance <= 0:
                    t[2] += 1
                    t[3] += units
                else:
                    t[0] += 1
                    t[1] += units
            day += timedelta(days=1)
        for m, (din, sin, dout, sout) in tally.items():
            if dout:
                o = out.setdefault(pid, {}).setdefault(m, {"daysOut": 0, "lost": 0.0})
                o["daysOut"] += dout
                o["lost"] += fc.lost_demand(sin, din, sout, dout) or 0.0
    return out


class Forecast(APIView):
    """Moving Average forecasts (previous six months -> next month) with MAE / MAPE from back-testing."""

    permission_classes = [IsAdmin]

    def get(self, request):
        """The maths takes about a second, so the answer is kept for a few minutes and dropped as soon as a sale,
        visit or stock change makes it stale (the stamp below changes with the data)."""
        stamp = rows(
            "SELECT (SELECT max(sale_date) FROM sale) AS a, (SELECT count(*) FROM sale) AS b, "
            "(SELECT max(txn_date) FROM service_transaction) AS c, (SELECT count(*) FROM service_transaction) AS d, "
            "(SELECT sum(quantity_on_hand) FROM inventory) AS e, (SELECT sum(reorder_point) FROM inventory) AS f, "
            "(SELECT count(*) FROM service WHERE is_active) AS g"
        )[0]
        raw = f"{request.query_params.get('branch', '')}|{'|'.join(str(v) for v in stamp.values())}"
        key = "forecast:" + hashlib.md5(raw.encode()).hexdigest()  # cache keys must not contain spaces
        body = cache.get(key)
        if body is None:
            response = self.compute(request)
            if response.status_code == 200:
                cache.set(key, response.data, 300)
            return response
        return Response(body)

    def compute(self, request):
        win = data_window()
        if not win:
            return empty()
        _, bsql, bparams = branch_filter(request)
        months = recent_months(win.base_end, HISTORY_MONTHS)  # complete months with activity, gaps skipped
        if not months:
            return empty()
        month = months[-1]
        # Forecast the month that is running now, or the next one when the latest month is already complete.
        next_month = add_months(win.cur, 1) if win.complete else win.cur
        recent = months[-fc.WINDOW:]  # fewer than six when the data is younger than that
        last_year = add_months(next_month, -12)
        last_year_before = [add_months(last_year, -i) for i in range(fc.WINDOW, 0, -1)]

        def seasonal(by_month, predicted):
            """Last year's same month against the six months before it, and the recent trend (see fc.seasonal_check).
            Only when last year is in the history read; month keys missing from by_month had no sales (0)."""
            if last_year_before[0] < months[0]:
                return None
            return fc.seasonal_check(predicted or 0, by_month.get(last_year, 0.0),
                                     [by_month.get(m, 0.0) for m in last_year_before],
                                     [by_month.get(m, 0.0) for m in recent])


        def stock_note(pid, series):
            """Days the item ran out in the last six months, the sales probably lost then, and what the Moving
            Average would give with those sales added back. None when it never ran out in that time."""
            hit = {m: v for m, v in shortages.get(pid, {}).items() if m in recent}
            if not hit:
                return None
            lost = [hit.get(m, {}).get("lost", 0.0) for m in months]
            worst = max(hit, key=lambda m: hit[m]["daysOut"])
            return {
                "daysOut": sum(v["daysOut"] for v in hit.values()),
                "lostUnits": num(sum(v["lost"] for v in hit.values())),
                "worstMonth": month_key(worst), "worstDays": hit[worst]["daysOut"],
                "adjustedForecast": num(fc.moving_average([a + b for a, b in zip(series, lost)])),
            }

        def build(meta, demand, group, advice=None):
            out = []
            for pid, info in meta.items():
                series = _series(demand.get(pid, {}), months)
                order = None if advice is None else advice.get(pid, {"stock": 0.0, "safety": 0.0, "need": 0})
                if not any(series) and not (order and order["stock"]):
                    continue
                predicted = fc.moving_average(series)
                pairs = fc.backtest(series)
                out.append({
                    "id": pid, "name": info["name"], "category": info["category"],
                    "recent": [{"month": month_key(m), "units": num(v)} for m, v in zip(recent, series[-fc.WINDOW:])],
                    "avgPerMonth": num(sum(series[-fc.WINDOW:]) / len(series[-fc.WINDOW:])),
                    "forecast": num(predicted),
                    "stock": None if order is None else num(order["stock"]),
                    "safetyStock": None if order is None else num(order["safety"]),
                    "toOrder": None if order is None else order["need"],
                    "stockAfterOrder": None if order is None else num(order["stock"] + order["need"]),
                    "accuracy": fc.accuracy(series, pairs=pairs),
                    "seasonal": seasonal(demand.get(pid, {}), predicted),
                    "stockOuts": stock_note(pid, series) if group == "products" else None,
                    "avg_units": sum(series[-fc.WINDOW:]) / len(series[-fc.WINDOW:]),
                })
            return out

        def with_movement(items):
            groups = {}
            for it in items:
                groups.setdefault(it["category"], []).append(it)
            for g in groups.values():
                fc.classify_movers(g)
            for it in items:
                it.pop("avg_units", None)
            return sorted(items, key=lambda r: r["name"])

        products_meta = {r["product_id"]: {"name": r["product_name"], "category": r["category"]}
                         for r in rows("SELECT product_id, product_name, category FROM product")}
        advice = _order_advice(months, bsql, bparams)
        shortages = _stockouts(months, bsql, bparams)
        products = with_movement(build(products_meta, _demand_rows("v_sale_lines", "product_id", months, bsql, bparams), "products", advice))

        services_meta = {r["service_id"]: {"name": r["service_name"], "category": r["category"]}
                         for r in rows("SELECT service_id, service_name, category FROM service WHERE is_active")}  # not deleted ones
        services = with_movement(build(services_meta, _demand_rows("v_service_lines", "service_id", months, bsql, bparams), "services"))

        kpi = kpi_rows(months[0], month, bsql, bparams)
        kpi = [r for r in kpi if r["month"] in set(months)]
        so_far = period_totals(win.cur, win.latest, bsql, bparams) if not win.complete else None
        so_far_field = {"total_gross": "total", "sales_gross": "sales", "service_gross": "services",
                        "service_txns": "serviceTxns"}

        def summary(field, label):
            by_month = sum_by_month(kpi, field)
            series = _series(by_month, months)
            predicted = fc.moving_average(series)
            out = {
                "label": label,
                "history": [{"month": month_key(m), "actual": num(v)} for m, v in zip(months[-12:], series[-12:])],
                "forecast": num(predicted), "forecastMonth": month_key(next_month),
                "accuracy": fc.accuracy(series),
                "seasonal": seasonal(by_month, predicted),
            }
            if so_far is not None:  # the forecast month is running: how far along is it?
                out["inProgress"] = {
                    "soFar": num(so_far[so_far_field[field]]),
                    "dayOfMonth": win.latest.day,
                    "daysInMonth": days_in(win.cur),
                }
            return out

        # Service demand counts transactions (a visit), the natural unit for staffing and scheduling.
        for r in kpi:
            r["all_txns"] = r["sale_txns"] + r["service_txns"]
        overall = {
            "revenue": summary("total_gross", "Gross revenue (PHP)"),
            "salesRevenue": summary("sales_gross", "Product sales (PHP)"),
            "serviceRevenue": summary("service_gross", "Service fees (PHP)"),
            "serviceDemand": summary("service_txns", "Service transactions"),
        }

        # The seasonal check from every year on record, next to last year's (see _past_years).
        kpi_all = kpi_rows(date(2000, 1, 1), month, bsql, bparams)
        if kpi_all:
            all_months = _months_between(kpi_all[0]["month"], month)
            for key, field in (("revenue", "total_gross"), ("salesRevenue", "sales_gross"),
                               ("serviceRevenue", "service_gross"), ("serviceDemand", "service_txns")):
                overall[key]["pastYears"] = _past_years(sum_by_month(kpi_all, field), all_months,
                                                        overall[key]["forecast"], next_month)

        def mean_of(items, key):
            vals = [i["accuracy"][key] for i in items if i["accuracy"][key] is not None]
            return num(sum(vals) / len(vals)) if vals else None

        return Response({
            "asOf": as_of(win),
            "method": {"name": "Moving Average", "windowMonths": fc.WINDOW, "backtestMonths": fc.BACKTEST_MONTHS,
                       "forecastMonth": month_key(next_month),
                       "basedOn": {"from": month_key(months[0]), "to": month_key(months[-1]), "months": len(months)}},
            "overall": overall,
            "products": products,
            "services": services,
            "illnesses": _illnesses(month, next_month, bsql, bparams),
            # Demand behind the sales, by category: service visits and product units, with their busy months.
            "categories": {"services": _categories("service", month, next_month, bsql, bparams),
                           "products": _categories("product", month, next_month, bsql, bparams)},
            "accuracy": {
                "products": {"mae": mean_of(products, "mae"), "mape": mean_of(products, "mape"), "count": len(products)},
                "services": {"mae": mean_of(services, "mae"), "mape": mean_of(services, "mape"), "count": len(services)},
            },
        })


# ------------------------------- reports -------------------------------


def report_period(request, win):
    """(start, end, period) for a report: one day (?period=day&date=YYYY-MM-DD), one month (?year=&month=, the default)
    or one year (?period=year&year=). Anything missing or invalid falls back to the latest recorded day, month or
    year."""
    q, kind = request.query_params, request.query_params.get("period", "month")
    try:
        if kind == "day":
            start = end = date.fromisoformat(q["date"])
        elif kind == "year":
            start = date(int(q["year"]), 1, 1)
        else:
            kind, start = "month", date(int(q["year"]), int(q["month"]), 1)
    except (KeyError, ValueError):
        start = {"day": win.latest, "year": win.latest.replace(month=1, day=1)}.get(kind, win.cur)
        end = start
    if kind == "year":
        end = date(start.year, 12, 31)
        label, key = str(start.year), str(start.year)
        partial = start.year == win.latest.year and not (win.complete and win.cur.month == 12)
        if partial:
            label += f" (January 1 to {win.latest:%B} {win.latest.day})"
    elif kind == "month":
        end = add_months(start, 1) - timedelta(days=1)
        label, key, partial = start.strftime("%B %Y"), month_key(start), start == win.cur and not win.complete
    else:
        label, key, partial = f"{start:%A}, {start:%B} {start.day}, {start.year}", start.isoformat(), False
    return start, end, {"kind": kind, "key": key, "from": start.isoformat(), "to": end.isoformat(),
                        "label": label, "partial": partial}


class ReportData(APIView):
    """One day, month or year of figures for the printable Sales / Inventory / Patient reports."""

    permission_classes = [IsAdmin]

    def get(self, request):
        win = data_window()
        if not win:
            return empty()
        start, end, period = report_period(request, win)
        _, bsql, bparams = branch_filter(request)
        towns = branch_towns()
        span = (start, end, *bparams)

        totals = {}
        for view, day, txn, prefix in (("v_sale_lines", "sale_date", "sale_id", "sale"),
                                       ("v_service_lines", "txn_date", "service_txn_id", "service")):
            for r in rows(f"SELECT branch_id, count(DISTINCT {txn}) AS n, sum(line_total) AS gross, "
                          f"sum(line_profit) AS profit FROM {view} WHERE {day} BETWEEN %s AND %s" + bsql +
                          " GROUP BY branch_id", span):
                t = totals.setdefault(r["branch_id"], {"saleTxns": 0, "serviceTxns": 0, "sales": 0.0, "services": 0.0,
                                                       "profit": 0.0})
                t[f"{prefix}Txns"] = r["n"]
                t["sales" if prefix == "sale" else "services"] = float(r["gross"] or 0)
                t["profit"] += float(r["profit"] or 0)
        branches = [{"branch": towns.get(b, b), **{k: num(v) if isinstance(v, float) else v for k, v in t.items()},
                     "total": num(t["sales"] + t["services"])} for b, t in sorted(totals.items())]

        top_products = rows(
            "SELECT product_name AS name, category, sum(quantity) AS units, sum(line_total) AS revenue FROM v_sale_lines "
            "WHERE sale_date BETWEEN %s AND %s" + bsql + " GROUP BY product_name, category ORDER BY revenue DESC LIMIT 15", span)
        top_services = rows(
            "SELECT service_name AS name, category, count(DISTINCT service_txn_id) AS visits, sum(line_total) AS revenue "
            "FROM v_service_lines WHERE txn_date BETWEEN %s AND %s" + bsql +
            " GROUP BY service_name, category ORDER BY visits DESC LIMIT 15", span)
        inv = rows(
            "SELECT p.product_name AS name, p.category, b.town AS branch, i.quantity_on_hand AS stock, i.reorder_point "
            "FROM inventory i JOIN product p ON p.product_id = i.product_id JOIN branch b ON b.branch_id = i.branch_id "
            "WHERE i.quantity_on_hand <= COALESCE(i.reorder_point, 0)" + bsql.replace("branch_id", "i.branch_id") +
            " ORDER BY p.product_name LIMIT 200", bparams)
        patients = rows(
            "SELECT species, count(DISTINCT pet_id) AS pets, count(DISTINCT service_txn_id) AS visits FROM v_service_lines "
            "WHERE txn_date BETWEEN %s AND %s" + bsql + " GROUP BY species ORDER BY visits DESC", span)
        new_pets = rows(
            "SELECT count(*) AS n FROM pet p JOIN customer c ON c.customer_id = p.customer_id "
            "WHERE p.created_at::date BETWEEN %s AND %s" + bsql.replace("branch_id", "c.branch_id"), span)[0]["n"]

        return Response({
            "asOf": as_of(win),
            "period": period,
            "sales": {"branches": branches,
                      "topProducts": [{**r, "units": num(r["units"]), "revenue": num(r["revenue"])} for r in top_products]},
            "services": [{**r, "revenue": num(r["revenue"])} for r in top_services],
            "inventory": [{**r, "stock": num(r["stock"]), "reorder_point": num(r["reorder_point"])} for r in inv],
            "patients": {"bySpecies": [{"species": r["species"] or "Unknown", "pets": r["pets"], "visits": r["visits"]} for r in patients],
                         "newPets": new_pets},
        })
