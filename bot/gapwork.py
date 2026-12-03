"""The "What's working" tab: which kinds of bets are proven to make (or lose) money, from our own
settled picks only.

Each settled pick counts as one $1 contract bought at the price Kalshi offered, after Kalshi's fee:
it makes 1 - price - fee if it wins and -(price + fee) if it loses. Picks where nothing was for sale
still count: they show whether that kind of pick was right. Wrong matches (a Kalshi game paired with
a game from another sport) are left out.

A kind of bet is judged only after MIN_PICKS settled picks. It is "working" when its average stays
above zero across the whole likely range, and "losing" when it stays below. Because every kind is
checked at once, the range is widened (Bonferroni) so that there's under a 5% chance that any kind
lands in either list by luck alone. The kinds are fixed in advance, single labels only (no
combinations), so the bar doesn't keep rising with every new slice.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from statistics import NormalDist

from .gaps import bet_sport, sport_conflict
from .strategy import fee_per_contract
from .util import parse_time

MIN_PICKS = 30
FALSE_ALARM = 0.05       # chance that anything at all shows up in either list by luck

SPORT_NAMES = {"soccer": "Soccer", "tennis": "Tennis", "basketball": "Basketball", "hockey": "Hockey",
               "football": "American football", "baseball": "Baseball", "rugby": "Rugby", "mma": "MMA",
               "boxing": "Boxing", "esports": "Esports"}
DIMENSIONS = [   # (key, title, labels in display order)
    ("all", "All picks", ["Every pick"]),
    ("sport", "Sport", list(SPORT_NAMES.values())),
    ("chance", "Pinnacle's chance for the side bought", ["Long shot (under 30%)", "Underdog (30–50%)", "Favorite (over 50%)"]),
    ("gap", "Gap when bought, after Kalshi's fee", ["3–5¢", "5–8¢", "8¢ or more"]),
    ("time", "Time before the game", ["Under 2 hours", "2–8 hours", "Over 8 hours"]),
    ("volume", "Kalshi trading in the 24 hours before", ["Quiet (under 50 contracts)", "Medium (50–1,000)", "Busy (over 1,000)"]),
    ("trigger", "What set it off", ["Pinnacle's price moved", "Kalshi's price moved", "Found when pairing games"]),
]
TRIGGERS = {"pinnacle_moved": "Pinnacle's price moved", "kalshi_moved": "Kalshi's price moved",
            "paired": "Found when pairing games"}


def labels(b: dict, vol: int | None, tie_series=frozenset()) -> dict:
    """The kinds one pick belongs to: {dimension key: label}. A dimension is skipped when the pick
    doesn't record it (e.g. what set it off, only recorded since Dec 3)."""
    out = {"all": "Every pick"}
    sport = bet_sport(b, tie_series)
    if sport in SPORT_NAMES:
        out["sport"] = SPORT_NAMES[sport]
    f = b["fair"]
    out["chance"] = "Long shot (under 30%)" if f < 0.3 else "Underdog (30–50%)" if f <= 0.5 else "Favorite (over 50%)"
    e = b["edge"]
    out["gap"] = "3–5¢" if e < 0.05 else "5–8¢" if e < 0.08 else "8¢ or more"
    mins = b.get("minutes_before")
    if mins is None and b.get("starts") and b.get("ts"):
        mins = (parse_time(b["starts"]) - parse_time(b["ts"])).total_seconds() / 60
    if mins is not None:
        out["time"] = "Under 2 hours" if mins < 120 else "2–8 hours" if mins <= 480 else "Over 8 hours"
    if vol is not None:
        out["volume"] = "Quiet (under 50 contracts)" if vol < 50 else "Medium (50–1,000)" if vol <= 1000 else "Busy (over 1,000)"
    if b.get("trigger") in TRIGGERS:
        out["trigger"] = TRIGGERS[b["trigger"]]
    return out


def per_contract(b: dict) -> float:
    """Profit of one $1 contract of this pick, after Kalshi's fee."""
    return (1.0 if b["result"] == b["side"] else 0.0) - b["price"] - fee_per_contract(b["price"])


def what_works(bets: list[dict], snaps: list[dict]) -> dict:
    vol_at = {(s["ticker"], s["ts"]): s.get("vol24") for s in snaps}
    first_vol: dict = {}
    for s in snaps:
        first_vol.setdefault(s["ticker"], s.get("vol24"))
    tie_series = {s["ticker"].split("-")[0] for s in snaps if s["ticker"].endswith("-TIE")}
    settled = [b for b in bets if b.get("result") in ("yes", "no")]
    wrong = [b for b in settled if sport_conflict(b)]
    picks = [b for b in settled if not sport_conflict(b)]
    groups: dict = defaultdict(list)
    for b in picks:
        vol = b.get("vol24")
        if vol is None:
            vol = vol_at.get((b["ticker"], b["ts"]), first_vol.get(b["ticker"]))
        for dim, lab in labels(b, vol, tie_series).items():
            groups[(dim, lab)].append(b)
    rows = []
    for dim, title, labs in DIMENSIONS:
        for lab in labs:
            g = groups.get((dim, lab))
            if not g:
                continue
            xs = [per_contract(b) for b in g]
            n, mean = len(xs), statistics.fmean(xs)
            sd = statistics.stdev(xs) if n > 1 else 0.0
            rows.append({"dim": dim, "dim_title": title, "label": lab, "n": n, "mean": mean, "sd": sd,
                         "se": sd / math.sqrt(n), "won": sum(b["result"] == b["side"] for b in g),
                         "pinnacle_expected": round(sum(b["close_fair"] if b.get("close_fair") is not None else b["fair"]
                                                        for b in g), 1),
                         "kalshi_expected": round(sum(b["price"] for b in g), 1),
                         "for_sale": round(sum((b.get("filled") or 0) > 0 for b in g) / n, 3)})
    tested = [r for r in rows if r["n"] >= MIN_PICKS]
    z = NormalDist().inv_cdf(1 - FALSE_ALARM / (2 * max(1, len(tested))))
    for r in rows:
        lo, hi = r["mean"] - z * r["se"], r["mean"] + z * r["se"]
        more = None
        if r["n"] < MIN_PICKS:
            verdict, more = "too_few", MIN_PICKS - r["n"]
        elif lo > 0:
            verdict = "working"
        elif hi < 0:
            verdict = "losing"
        else:
            verdict = "unproven"
            if r["mean"] > 0 and r["sd"] > 0:          # picks needed for this average to clear the bar
                more = max(1, math.ceil((z * r["sd"] / r["mean"]) ** 2) - r["n"])
        r.update(mean=round(r["mean"], 4), low=round(lo, 4), high=round(hi, 4), verdict=verdict, more=more)
        for k in ("sd", "se"):
            r[k] = round(r[k], 4)
    return {"picks": len(picks), "wrong_matches": len(wrong), "tested": len(tested), "z": round(z, 2),
            "min_picks": MIN_PICKS, "false_alarm": FALSE_ALARM, "rows": rows,
            "since": min((b["ts"] for b in picks), default=None)}
