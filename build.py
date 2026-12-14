"""Turn the raw feed files in data/ into compact JSON files under site/data/ and build the page.

The page loads core/logos/rosters/gamelogs at startup and fetches a game's box score
(site/data/box/<id>.json) only when that game is opened. File hashes go into the page as
?v= query strings so phones pick up new data as soon as it's published."""
import datetime, hashlib, json, pathlib, re, shutil
import rankings

ROOT = pathlib.Path(__file__).parent
DATA = ROOT / "data"


def load(name, key):
    return json.loads((DATA / name).read_text())["SiteKit"][key]


def short(nick):
    return re.sub(r"\s*U18 Prep$", "", nick).strip()


def abbr(code):
    return re.sub(r"18P$", "", code)


def teams_from(schedule):
    t = {}
    for g in schedule:
        for side, pre in (("home_team", "home_team_"), ("visiting_team", "visiting_team_")):
            t[g[side]] = {"name": short(g[pre + "nickname"]), "full": g[pre + "name"], "abbr": abbr(g[pre + "code"])}
    return t


PERIOD = {"1": "1st", "2": "2nd", "3": "3rd", "4": "OT"}


def unofficial(g):
    """Game is over but the league hasn't made it official yet."""
    return g["final"] != "1" and g["started"] == "1" and g["game_status"].strip().lower().startswith("unofficial")


def state(g):
    if g["final"] == "1":
        return "final"
    if unofficial(g):
        return "unofficial"
    return "live" if g["started"] == "1" else ""


def label(g):
    """Status text from the feed: "Final", "Unofficial final", or "In progress – 2nd 12:34"."""
    st = state(g)
    if st == "final":
        return "Final"
    if st == "unofficial":
        return "Unofficial final"
    if st == "live":
        p = g.get("period") or ""
        per = PERIOD.get(p) or ("SO" if g.get("shootout") == "1" else f"{int(p) - 3}OT" if p.isdigit() else p)
        if g.get("intermission") == "1":
            return f"In progress – {per} intermission".rstrip()
        clock = re.sub(r"^00:", "", g.get("game_clock") or "").lstrip("0") or ""
        if clock.startswith(":"):
            clock = "0" + clock
        return f"In progress – {per}" + (f" {clock}" if clock and clock != "0:00" else "")
    return ""


def finals(schedule):
    """Games that are over (official or unofficial finals), for power rankings and records."""
    return [
        dict(home_id=g["home_team"], away_id=g["visiting_team"],
             home_goals=int(g["home_goal_count"]), away_goals=int(g["visiting_goal_count"]),
             extra=g["overtime"] == "1" or g["shootout"] == "1")
        for g in schedule if g["final"] == "1" or unofficial(g)
    ]


def game_row(g):
    suffix = "SO" if g["shootout"] == "1" else ("OT" if g["overtime"] == "1" else "")
    return {
        "id": g["game_id"], "date": g["date_played"], "iso": g["GameDateISO8601"], "day": g["date_with_day"],
        "h": g["home_team"], "a": g["visiting_team"],
        "hg": int(g["home_goal_count"]), "ag": int(g["visiting_goal_count"]),
        "final": g["final"] == "1", "started": g["started"] == "1",
        "status": g["game_status"], "suffix": suffix, "state": state(g), "label": label(g),
        "tz": g.get("timezone", ""), "venue": g.get("venue_name", ""), "city": g.get("venue_location", ""),
    }


def add_live_totals(skaters, goalies, boxscores, schedule, rosters):
    """The league's season totals only count a game once it's official. Add games that are
    live or awaiting sign-off (final != 1) from their box scores, so the Stats tab moves during
    games. The schedule and totals come from the same run, so a game is never counted twice:
    once it turns official the league's totals include it and it's no longer added here.
    Game-winning goals wait for the official totals. Edits the lists in place."""
    roster = {p["id"]: p for p in rosters.get("players") or []}
    sk_by = {p["id"]: p for p in skaters}
    go_by = {p["id"]: p for p in goalies}
    added = []

    def mins(toi):
        try:
            m, sec = (toi or "0:0").split(":"); return int(m) + int(sec) / 60
        except Exception:
            return 0

    for g in schedule:
        b = boxscores.get(g["game_id"])
        if g["started"] != "1" or g["final"] == "1" or not b:
            continue
        over = state(g) == "unofficial"
        added.append(g["game_id"])
        for side in ("home", "away"):
            t = b.get(side) or {}
            tid = t.get("id")
            mine = [x for x in b.get("goals") or [] if x.get("team") == tid]
            for x in t.get("skaters") or []:
                p = sk_by.get(x["id"])
                if not p:
                    r = roster.get(x["id"]) or {}
                    p = {"id": x["id"], "name": x["name"], "num": x.get("num") or r.get("num", ""),
                         "pos": x.get("pos") or r.get("pos", ""), "team": tid, "gp": 0, "g": 0, "a": 0, "pts": 0,
                         "ppg": 0, "gwg": 0, "pim": 0, "pmg": 0.0,
                         "born": "'" + r["dob"][2:4] if r.get("dob") else "", "home": r.get("home", "")}
                    skaters.append(p); sk_by[p["id"]] = p
                p["gp"] += 1; p["g"] += x["g"]; p["a"] += x["a"]; p["pts"] += x["pts"]; p["pim"] += x["pim"]
                p["ppg"] += sum(1 for y in mine if (y.get("by") or {}).get("id") == x["id"] and y.get("pp"))
                p["pmg"] = round(p["pts"] / p["gp"], 2) if p["gp"] else 0.0
                p["live"] = p.get("live", 0) + 1
            gl = t.get("goalies") or []
            for x in gl:
                p = go_by.get(x["id"])
                if not p:
                    p = {"id": x["id"], "name": x["name"], "team": tid, "gp": 0, "w": 0, "l": 0, "otl": 0,
                         "sv": 0.0, "gaa": 0.0, "so": 0, "saves": 0, "min": 0}
                    goalies.append(p); go_by[p["id"]] = p
                ga_before = round(p["gaa"] * p["min"] / 60)
                p["gp"] += 1; p["saves"] += x.get("sv") or 0
                p["min"] = int(round(p["min"] + mins(x.get("toi"))))
                ga = ga_before + (x.get("ga") or 0)
                sa = p["saves"] + ga
                p["sv"] = round(p["saves"] / sa, 3) if sa else 0.0
                p["gaa"] = round(ga * 60 / p["min"], 2) if p["min"] else 0.0
                if over:
                    res = x.get("res") or ""
                    if res == "W": p["w"] += 1
                    elif res == "L": p["l"] += 1
                    elif res in ("OTL", "SOL"): p["otl"] += 1
                    if len(gl) == 1 and not x.get("ga") and x.get("sa"): p["so"] += 1
                p["live"] = p.get("live", 0) + 1
    return added


def add_box_games(gamelogs, boxscores, schedule):
    """Game logs download once a night, so fill in any started game a player's log doesn't
    have yet (live, unofficial, or finished since last night) from that game's box score,
    which refreshes every run. The next nightly download replaces these with the league's rows."""
    import copy
    gl = copy.deepcopy(gamelogs)
    gl.setdefault("skaters", {}); gl.setdefault("goalies", {})
    for g in schedule:
        b = boxscores.get(g["game_id"])
        if g["started"] != "1" or not b:
            continue
        gid, date, final = g["game_id"], g["date_played"], g["final"] == "1"
        for side, other in (("home", "away"), ("away", "home")):
            t = b.get(side) or {}
            opp, home = (b.get(other) or {}).get("id"), side == "home"
            mine = [x for x in b.get("goals") or [] if x.get("team") == t.get("id")]
            for p in t.get("skaters") or []:
                log = gl["skaters"].setdefault(p["id"], [])
                if any(r["gid"] == gid for r in log):
                    continue
                own = [x for x in mine if (x.get("by") or {}).get("id") == p["id"]]
                log.append({"gid": gid, "date": date, "home": home, "opp": opp, "box": True,
                            "g": p["g"], "a": p["a"], "pts": p["pts"],
                            "ppg": sum(x["pp"] for x in own), "shg": sum(x["sh"] for x in own),
                            "gwg": sum(x["gwg"] for x in own) if final else 0, "pim": p["pim"]})
            for p in t.get("goalies") or []:
                log = gl["goalies"].setdefault(p["id"], [])
                if any(r["gid"] == gid for r in log):
                    continue
                sa, sv = p.get("sa") or 0, p.get("sv") or 0
                dec = {"SOL": "OTL"}.get(p.get("res") or "", p.get("res") or "") if final else ""
                log.append({"gid": gid, "date": date, "home": home, "opp": opp, "box": True,
                            "dec": dec, "sa": sa, "ga": p.get("ga") or 0, "sv": sv,
                            "svpct": round(sv / sa, 3) if sa else 0.0,
                            "so": final and sa > 0 and not p.get("ga") and len(t.get("goalies")) == 1,
                            "min": p.get("toi") or ""})
    return gl


def main():
    cur = load("schedule.json", "Schedule")
    prev = load("schedule_2526.json", "Schedule")
    teams = teams_from(prev)
    teams.update(teams_from(cur))
    logos = json.loads((DATA / "logos.json").read_text())

    rk_cur, _ = rankings.compute(finals(cur))
    rk_prev, _ = rankings.compute(finals(prev))
    rnd = lambda rows: [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()} for r in rows]

    standings = [
        {k: s[k] for k in ("team_id", "games_played", "wins", "losses", "ot_losses", "shootout_losses",
                           "regulation_wins", "points", "goals_for", "goals_against", "goals_diff",
                           "percentage", "power_play_pct", "penalty_kill_pct", "streak_wl", "past_10",
                           "power_play_goals", "power_plays", "times_short_handed", "power_play_goals_against",
                           "short_handed_goals_for", "short_handed_goals_against",
                           "home_record", "visiting_record", "rank")}
        for s in load("standings.json", "Statviewtype") if "team_id" in s
    ]

    skaters = [
        {"id": p["player_id"], "name": p["name"], "num": p["jersey_number"], "pos": p["position"], "team": p["team_id"],
         "gp": int(p["games_played"]), "g": int(p["goals"]), "a": int(p["assists"]), "pts": int(p["points"]),
         "ppg": int(p.get("power_play_goals") or 0), "gwg": int(p.get("game_winning_goals") or 0),
         "pim": int(p.get("penalty_minutes") or 0), "pmg": float(p["points_per_game"] or 0),
         "born": p.get("birthdate_year", ""), "home": p.get("hometownprov", "")}
        for p in load("scorers.json", "Statviewtype") if p.get("player_id") and int(p["games_played"] or 0) > 0
    ]
    goalies = [
        {"id": p["player_id"], "name": p["name"], "team": p["team_id"], "gp": int(p["games_played"]),
         "w": int(p["wins"] or 0), "l": int(p["losses"] or 0), "otl": int(p.get("ot_losses") or 0),
         "sv": float(p["save_percentage"] or 0), "gaa": float(p.get("goals_against_average") or 0),
         "so": int(p["shutouts"] or 0), "saves": int(p["saves"] or 0), "min": int(p.get("minutes_played") or 0)}
        for p in load("goalies.json", "Statviewtype") if p.get("player_id") and int(p["games_played"] or 0) > 0
    ]

    # rosters: refreshed weekly by fetch_rosters.py; optional so the site still builds without it
    rpath = DATA / "rosters.json"
    rosters = json.loads(rpath.read_text()) if rpath.exists() else {"fetched": None, "players": []}

    # game-by-game logs: refreshed daily by fetch_gamelogs.py; optional
    gpath = DATA / "gamelogs.json"
    gamelogs = json.loads(gpath.read_text()) if gpath.exists() else {"fetched": None, "skaters": {}, "goalies": {}}

    # box scores, one file per started game (fetch_boxscores.py)
    boxscores = {}
    for f in sorted((DATA / "games").glob("*.json")) if (DATA / "games").exists() else []:
        boxscores[f.stem] = json.loads(f.read_text())

    gamelogs = add_box_games(gamelogs, boxscores, cur)
    live_ids = add_live_totals(skaters, goalies, boxscores, cur, rosters)

    core = {
        "updated": max((g["date_played"] for g in cur if g["started"] == "1"), default=""),
        "teams": teams,
        "games": [game_row(g) for g in cur],
        "box_ids": sorted(boxscores), "rating_base": rankings.RATING_BASE,
        "standings": standings, "skaters": skaters, "goalies": goalies, "live_games": live_ids,
        "rankings": {"2026-27": rnd(rk_cur), "2025-26": rnd(rk_prev)},
    }

    out = ROOT / "site"; out.mkdir(exist_ok=True)
    od = out / "data"
    if od.exists():
        shutil.rmtree(od)
    (od / "box").mkdir(parents=True)
    dump = lambda obj: json.dumps(obj, separators=(",", ":"))
    digest = lambda text: hashlib.sha1(text.encode()).hexdigest()[:10]

    files, total = {}, 0
    # Pacific (PCH) +/- counted from game video (data/pch_plusminus.json, added by hand); optional
    pmpath = DATA / "pch_plusminus.json"
    extra = (("pm", json.loads(pmpath.read_text())),) if pmpath.exists() else ()
    for name, obj in (("core", core), ("logos", logos), ("rosters", rosters), ("gamelogs", gamelogs)) + extra:
        text = dump(obj)
        (od / f"{name}.json").write_text(text)
        files[name] = digest(text); total += len(text)
    box_hash = hashlib.sha1()
    for gid, b in boxscores.items():
        text = dump(b)
        (od / "box" / f"{gid}.json").write_text(text)
        box_hash.update(gid.encode() + text.encode())
    files["box"] = box_hash.hexdigest()[:10]
    # when this update ran; the page's refresh button compares against data/version.json
    files["built"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    (od / "version.json").write_text(dump(files))

    html = (ROOT / "template.html").read_text(encoding="utf-8").replace("/*__FILES__*/null", dump(files))
    (out / "index.html").write_text(html, encoding="utf-8")
    for f in (ROOT / "static").glob("*"):   # tab icon (crossed sticks) and home-screen icon
        shutil.copy(f, out / f.name)
    (out / "CNAME").write_text("pcha.renslip.com\n")  # custom domain for GitHub Pages
    print("built site/index.html", len(html) // 1024, "KB + startup data", total // 1024, "KB +",
          len(boxscores), "box scores;", len(skaters), "skaters,", len(goalies), "goalies,", len(core["games"]), "games")


if __name__ == "__main__":
    main()
