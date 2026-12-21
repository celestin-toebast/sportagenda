#!/usr/bin/env python3
"""Bouwt de ICS-feeds voor sport.celestintoebast.nl.

Draait dagelijks in GitHub Actions. Elke bron is los: faalt er een, dan blijft
de vorige versie van die feed staan (het script overschrijft hem dan niet).
Alleen standaardbibliotheek, geen API-sleutels.
"""
import datetime as dt
import hashlib
import json
import os
import sys
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEEDS = os.path.join(ROOT, "feeds")
AMS = ZoneInfo("Europe/Amsterdam")
UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)
UA = {"User-Agent": "sportagenda/1.0 (+https://sport.celestintoebast.nl)"}

STATUS = {}


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return s.lower()


# ---------- ICS ----------

def esc(s):
    return (str(s).replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def fold(line):
    out, b = [], line.encode("utf-8")
    while len(b) > 74:
        cut = 74
        while (b[cut] & 0xC0) == 0x80:
            cut -= 1
        out.append(b[:cut].decode("utf-8"))
        b = b" " + b[cut:]
    out.append(b.decode("utf-8"))
    return "\r\n".join(out)


def ev(title, start, end=None, allday=False, location=None, desc=None, key=None):
    """start/end: datetime (aware) of date. end bij allday = laatste dag inclusief."""
    return {"title": title, "start": start, "end": end, "allday": allday,
            "location": location, "desc": desc, "key": key or title}


def to_ics(name, events):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//celestintoebast//sportagenda//NL",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{esc(name)}",
             "X-WR-TIMEZONE:Europe/Amsterdam", "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
             "X-PUBLISHED-TTL:PT6H"]
    stamp = "20260101T000000Z"  # vast, zodat ongewijzigde feeds niet steeds opnieuw gecommit worden
    events = list({e["key"]: e for e in events}.values())
    for e in sorted(events, key=lambda e: (e["start"].isoformat() if isinstance(e["start"], dt.datetime)
                                            else e["start"].isoformat())):
        uid = hashlib.sha1(e["key"].encode()).hexdigest()[:20] + "@sport.celestintoebast.nl"
        lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"SUMMARY:{esc(e['title'])}"]
        if e["allday"]:
            end = (e["end"] or e["start"]) + dt.timedelta(days=1)
            lines += [f"DTSTART;VALUE=DATE:{e['start']:%Y%m%d}", f"DTEND;VALUE=DATE:{end:%Y%m%d}",
                      "TRANSP:TRANSPARENT"]
        else:
            s = e["start"].astimezone(UTC)
            en = (e["end"] or e["start"] + dt.timedelta(hours=2)).astimezone(UTC)
            lines += [f"DTSTART:{s:%Y%m%dT%H%M%SZ}", f"DTEND:{en:%Y%m%dT%H%M%SZ}"]
        if e.get("location"):
            lines.append(f"LOCATION:{esc(e['location'])}")
        if e.get("desc"):
            lines.append(f"DESCRIPTION:{esc(e['desc'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(l) for l in lines) + "\r\n"


def keep_future(events, days_back=14):
    cut = (NOW - dt.timedelta(days=days_back)).date()
    out = []
    for e in events:
        last = e["end"] or e["start"]
        d = last.date() if isinstance(last, dt.datetime) else last
        if d >= cut:
            out.append(e)
    return out


# ---------- bronnen ----------

def years():
    return [NOW.year, NOW.year + 1]


def f1():
    out, reached = [], False
    names = {"SprintQualifying": "sprintkwalificatie", "SprintShootout": "sprintkwalificatie",
             "Sprint": "sprintrace", "Qualifying": "kwalificatie"}
    seen_years = set()
    for y in years():
        try:
            data = get_json(f"https://api.jolpi.ca/ergast/f1/{y}/races.json?limit=100")
            reached = True
        except Exception as ex:
            print(f"F1 {y}: {ex}")
            continue
        races = data["MRData"]["RaceTable"]["Races"]
        if races:
            seen_years.add(y)
        for r in races:
            gp = r["raceName"].replace("Grand Prix", "GP")
            loc = f"{r['Circuit']['circuitName']}, {r['Circuit']['Location'].get('country', '')}"
            for k, label in names.items():
                s = r.get(k)
                if s and s.get("time"):
                    st = dt.datetime.fromisoformat(f"{s['date']}T{s['time'].replace('Z', '+00:00')}")
                    dur = 45 if k == "Sprint" else 60
                    out.append(ev(f"🏎️ F1 {gp} – {label}", st, st + dt.timedelta(minutes=dur), location=loc,
                                  key=f"f1-{y}-{r['round']}-{k}"))
            if r.get("time"):
                st = dt.datetime.fromisoformat(f"{r['date']}T{r['time'].replace('Z', '+00:00')}")
                out.append(ev(f"🏎️ F1 {gp} – race", st, st + dt.timedelta(hours=2), location=loc,
                              key=f"f1-{y}-{r['round']}-race"))
            else:
                d = dt.date.fromisoformat(r["date"])
                out.append(ev(f"🏎️ F1 {gp} – race (tijd volgt)", d, allday=True, location=loc,
                              key=f"f1-{y}-{r['round']}-race"))
    res = load_vast().get("f1_reserve")
    if res and res["jaar"] not in seen_years:
        for it in res["races"]:
            out.append(ev(it["titel"] + " · tijden volgen", dt.date.fromisoformat(it["datum"]), allday=True,
                          key=f"f1res-{it['datum']}"))
    if not reached and not out:
        raise RuntimeError("F1-bron niet bereikbaar")
    return out


def motogp():
    out, reached = [], False
    labels = {"Q2": ("kwalificatie", 15), "SPR": ("sprint", 30), "RAC": ("race", 45)}
    for y in years():
        try:
            data = get_json(f"https://api.pulselive.motogp.com/motogp/v1/events?seasonYear={y}")
            reached = True
        except Exception as ex:
            print(f"MotoGP {y}: {ex}")
            continue
        for e in data:
            if e.get("kind") != "GP":
                continue
            land = (e.get("additional_name") or e.get("name") or "").strip().title()
            loc = (e.get("circuit") or {}).get("name")
            timed = []
            for b in e.get("broadcasts") or []:
                if ((b.get("category") or {}).get("acronym") != "MGP") or b.get("type") != "SESSION":
                    continue
                sn = b.get("shortname")
                if sn not in labels:
                    continue
                label, dur = labels[sn]
                try:
                    st = dt.datetime.fromisoformat(b["date_start"])
                except Exception:
                    continue
                timed.append(ev(f"🏍️ MotoGP {land} – {label}", st, st + dt.timedelta(minutes=dur), location=loc,
                                key=f"mgp-{e.get('id')}-{sn}"))
            if timed:
                out += timed
            else:
                try:
                    ds = dt.date.fromisoformat(str(e["date_start"])[:10])
                    de = dt.date.fromisoformat(str(e["date_end"])[:10])
                except Exception:
                    continue
                out.append(ev(f"🏍️ MotoGP {land} (tijden volgen)", ds, de, allday=True, location=loc,
                              key=f"mgp-{e.get('id')}-weekend"))
    if not reached:
        raise RuntimeError("MotoGP-bron niet bereikbaar")
    return out


def season_start():
    return NOW.year if NOW.month >= 7 else NOW.year - 1


def fixtures(slug):
    """fixturedownload.com: haalt huidig seizoen (en volgend, als dat er al is)."""
    res = []
    for y in (season_start(), season_start() + 1):
        try:
            res += [(slug, y, m) for m in get_json(f"https://fixturedownload.com/feed/json/{slug}-{y}")]
        except Exception as ex:
            print(f"{slug}-{y}: {ex}")
    return res


def match_ev(prefix, comp, slug, y, m):
    st = dt.datetime.strptime(m["DateUtc"].replace("Z", ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    title = f"{prefix} {m['HomeTeam']} – {m['AwayTeam']}"
    hs, as_ = m.get("HomeTeamScore"), m.get("AwayTeamScore")
    if hs is not None and as_ is not None:
        title += f" ({hs}-{as_})"
    return ev(title, st, st + dt.timedelta(minutes=115), location=m.get("Location"),
              desc=f"{comp}, speelronde {m.get('RoundNumber', '?')}",
              key=f"{slug}-{y}-{m.get('MatchNumber')}")


def feyenoord():
    out = []
    for slug, comp in (("eredivisie", "Eredivisie"), ("champions-league", "Champions League"),
                       ("europa-league", "Europa League"), ("conference-league", "Conference League")):
        for s, y, m in fixtures(slug):
            if "feyenoord" in norm(m.get("HomeTeam")) or "feyenoord" in norm(m.get("AwayTeam")):
                out.append(match_ev("⚽", comp, s, y, m))
    if not out:
        raise RuntimeError("geen Feyenoord-wedstrijden gevonden")
    return out


def premier_league():
    out = [match_ev("⚽ PL", "Premier League", s, y, m) for s, y, m in fixtures("epl")]
    if not out:
        raise RuntimeError("geen Premier League-wedstrijden gevonden")
    return out


TOP = {
    "la-liga": ("La Liga", ["real madrid", "fc barcelona", "atletico de madrid"]),
    "bundesliga": ("Bundesliga", ["fc bayern munchen", "borussia dortmund", "bayer 04 leverkusen", "rb leipzig"]),
}


def topduels():
    out = []
    for slug, (comp, clubs) in TOP.items():
        for s, y, m in fixtures(slug):
            h, a = norm(m.get("HomeTeam")), norm(m.get("AwayTeam"))
            if h in clubs and a in clubs:
                out.append(match_ev("⚽⭐", comp, s, y, m))
    if not out:
        raise RuntimeError("geen topduels gevonden")
    return out


def load_vast():
    with open(os.path.join(ROOT, "data", "vast.json"), encoding="utf-8") as f:
        return json.load(f)


def vast(kind):
    items = load_vast()[kind]
    out = []
    for it in items:
        d = dt.date.fromisoformat(it["datum"])
        if it.get("tijd"):
            st = dt.datetime.fromisoformat(f"{it['datum']}T{it['tijd']}").replace(tzinfo=AMS)
            out.append(ev(it["titel"], st, st + dt.timedelta(minutes=it.get("duur_min", 120)),
                          location=it.get("locatie"), desc=it.get("notitie"), key=f"{kind}-{it['titel']}-{d}"))
        else:
            e = dt.date.fromisoformat(it["eind"]) if it.get("eind") else None
            out.append(ev(it["titel"], d, e, allday=True, location=it.get("locatie"),
                          desc=it.get("notitie"), key=f"{kind}-{it['titel']}-{d}"))
    return out


FEED_DEFS = [
    ("f1", "🏎️ Formule 1", f1),
    ("motogp", "🏍️ MotoGP", motogp),
    ("feyenoord", "⚽ Feyenoord", feyenoord),
    ("premier-league", "⚽ Premier League", premier_league),
    ("topduels", "⚽⭐ Topduels Spanje & Duitsland", topduels),
    ("wielrennen", "🚴 Wielrennen", lambda: vast("wielrennen")),
    ("hardlopen", "🏃 Mijn wedstrijden", lambda: vast("hardlopen")),
]


def main():
    os.makedirs(FEEDS, exist_ok=True)
    ok_any = False
    for slug, name, fn in FEED_DEFS:
        path = os.path.join(FEEDS, f"{slug}.ics")
        try:
            events = keep_future(fn())
            text = to_ics(name, events)
            old = open(path, encoding="utf-8", newline="").read() if os.path.exists(path) else None
            if text != old:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            changed = text != old or not STATUS_PREV.get(slug, {}).get("updated")
            STATUS[slug] = {"ok": True, "events": len(events),
                            "updated": NOW.isoformat(timespec="minutes") if changed else STATUS_PREV[slug]["updated"]}
            ok_any = True
            print(f"{slug}: {len(events)} events")
        except Exception as ex:
            prev = STATUS_PREV.get(slug, {})
            STATUS[slug] = {"ok": False, "error": str(ex)[:200], "events": prev.get("events"),
                            "updated": prev.get("updated")}
            print(f"{slug}: MISLUKT – {ex} (vorige feed blijft staan)", file=sys.stderr)
    # alles.ics = alle losse feeds (ook een vorige versie als een bron faalde),
    # behalve de volledige Premier League (te druk)
    blocks = []
    for slug, _, _ in FEED_DEFS:
        p = os.path.join(FEEDS, f"{slug}.ics")
        if slug == "premier-league" or not os.path.exists(p):
            continue
        txt = open(p, encoding="utf-8").read()
        i = txt.find("BEGIN:VEVENT")
        if i >= 0:
            blocks.append(txt[i:txt.rfind("END:VCALENDAR")])
    head = to_ics("🏆 Sportagenda (alles)", []).replace("END:VCALENDAR\r\n", "")
    with open(os.path.join(FEEDS, "alles.ics"), "w", encoding="utf-8", newline="") as f:
        f.write(head + "".join(blocks) + "END:VCALENDAR\r\n")
    with open(os.path.join(FEEDS, "status.json"), "w", encoding="utf-8") as f:
        json.dump({"feeds": STATUS}, f, indent=1, ensure_ascii=False)
    return 0 if ok_any else 1


STATUS_PREV = {}
try:
    with open(os.path.join(FEEDS, "status.json"), encoding="utf-8") as _f:
        STATUS_PREV = json.load(_f).get("feeds", {})
except Exception:
    pass

if __name__ == "__main__":
    sys.exit(main())
