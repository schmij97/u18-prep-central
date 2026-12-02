"""One command for every update: python update.py

Each run:
  - always refreshes scores, standings, stats and new box scores (fetch.py)
  - refreshes player game logs once per day, on the 10 PM run (fetch_gamelogs.py)
  - refreshes rosters and junior rights once per week (fetch_rosters.py)
  - rebuilds the site (build.py)

Production schedule (GitHub runs `update.py --scheduled` every hour; it only
updates when due, in Mountain time):
  Fri, Sat, Sun  from 8 AM until 1 AM that night (the big game days; covers late BC/WA games)
  Mon - Thu      once a day at 10 PM
Because game logs and rosters track their own last-run date, running this
hourly never re-downloads them more than once a day / once a week.
"""
import datetime, json, os, sys
try:
    from zoneinfo import ZoneInfo
    LOCAL = ZoneInfo("America/Edmonton")
except Exception:      # Windows Python without the tzdata package: use the PC's own clock
    LOCAL = None

import fetch, fetch_gamelogs, fetch_rosters, build
from fetch import DATA

ROSTER_EVERY_DAYS = 7


def last_fetched(name):
    p = DATA / name
    try:
        return datetime.date.fromisoformat(json.loads(p.read_text())["fetched"])
    except Exception:
        return None


STAMP = DATA / "last_update.txt"   # date of the last scheduled Mon-Thu update


GAME_EARLY = datetime.timedelta(minutes=15)   # start updating this long before puck drop
GAME_LONGEST = datetime.timedelta(hours=5)    # stop after this even if a game never goes final


def game_on(now):
    """True while any game is about to start or under way: from 15 minutes before its start
    until the league marks it final (at most 5 hours after the start). Uses the schedule
    saved by the last update, so no extra download is needed to decide."""
    try:
        sched = json.loads((DATA / "schedule.json").read_text())["SiteKit"]["Schedule"]
    except Exception:
        return False
    for g in sched:
        if g.get("final") == "1":
            continue
        try:
            start = datetime.datetime.fromisoformat(g["GameDateISO8601"])
        except Exception:
            continue
        if start - GAME_EARLY <= now <= start + GAME_LONGEST:
            return True
    return False


def due_now():
    """Scheduler gate. GitHub starts a run about every 15 minutes; we only update when our
    schedule says so (Mountain time, so daylight saving is handled automatically):
      Fri-Sun: from 8 AM until 1 AM that night (so Sat/Sun/Mon 12:00-1:00 AM count too)
      Any day: whenever a game is on (15 minutes before puck drop until it's final)
      Mon-Thu: once, at 10 PM (game logs). If GitHub runs late and the job lands at 11 PM,
               it still runs once.
    Returns "" when not due, otherwise the reason."""
    now = datetime.datetime.now(LOCAL) if LOCAL else datetime.datetime.now().astimezone()
    wd = now.weekday()              # Mon=0 ... Fri=4, Sat=5, Sun=6
    if wd >= 4 and now.hour >= 8:   # Fri-Sun daytime and evening
        return "weekend"
    if wd in (5, 6, 0) and (now.hour == 0 or (now.hour == 1 and now.minute < 5)):
        return "weekend"            # after midnight following a Fri/Sat/Sun game night
    if wd < 4 and now.hour >= 22:
        last = STAMP.read_text().strip() if STAMP.exists() else ""
        if last != now.date().isoformat():
            return "nightly"
    if game_on(now):
        return "game"
    return ""


def main(force=False):
    today = datetime.datetime.now(LOCAL).date()
    print(f"== update {datetime.datetime.now():%Y-%m-%d %H:%M}")

    print("-- scores, standings, stats, box scores")
    fetch.main()
    import fetch_boxscores
    fetch_boxscores.main()

    # game logs: nightly, on the late runs (10 PM, 11 PM and the after-midnight run on
    # weekends) so late games are included; at most once an hour
    gl = last_fetched("gamelogs.json")
    now = datetime.datetime.now(LOCAL)
    try:
        gl_at = datetime.datetime.fromisoformat(json.loads((DATA / "gamelogs.json").read_text()).get("fetched_at", ""))
    except Exception:
        gl_at = None
    late = now.hour >= 22 or now.hour == 0
    stale = gl_at is None or (now - gl_at.astimezone(now.tzinfo) if gl_at.tzinfo and now.tzinfo else datetime.timedelta(hours=2)) >= datetime.timedelta(minutes=55)
    if force or gl is None or (late and stale):
        print("-- player game logs (daily)")
        fetch_gamelogs.main()
    else:
        print("-- game logs update on the late-night runs, skipping")

    ro = last_fetched("rosters.json")
    if force or ro is None or (today - ro).days >= ROSTER_EVERY_DAYS:
        print("-- rosters and junior rights (weekly)")
        fetch_rosters.main()
    else:
        print(f"-- rosters updated {ro}, next after {ro + datetime.timedelta(days=ROSTER_EVERY_DAYS)}, skipping")

    print("-- building site")
    build.main()


def tell_github(**kv):
    """Pass values to the workflow (ran = published something, fast = a game is on, so the
    relay starts the next run after ~7 minutes instead of ~15)."""
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            for k, v in kv.items():
                f.write(f"{k}={str(v).lower()}\n")


def fast_now():
    now = datetime.datetime.now(LOCAL) if LOCAL else datetime.datetime.now().astimezone()
    return game_on(now)


if __name__ == "__main__":
    why = due_now() if "--scheduled" in sys.argv else "manual"
    if not why:
        print("no games on and not a scheduled update time; nothing to do")
        tell_github(ran=False, fast=fast_now())
        sys.exit(0)
    main(force="--all" in sys.argv)
    print("updated:", why)
    if why == "nightly":   # only the 10 PM run marks the day done (game-time and manual runs don't)
        DATA.mkdir(exist_ok=True)
        STAMP.write_text(datetime.datetime.now(LOCAL).date().isoformat())
    tell_github(ran=True, fast=fast_now())   # uses the schedule just downloaded
