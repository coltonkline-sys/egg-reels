"""Read Instagram Reel stats for every posted item in queue.json -> stats.json (made 2026-12-05 for the egg
experiments, see the vault note "Egg Experiments"). Runs on GitHub Actions (.github/workflows/stats.yml), because the
tokens only live there. Each metric is asked for on its own, so one missing permission doesn't lose the rest.

stats.json: {"<account>/<slug>": {"checked": "YYYY-MM-DD HH:MM", "posted_at": ..., "permalink": ...,
                                  "views": n, "reach": n, "likes": n, "comments": n, "shares": n, "saved": n,
                                  "avg_watch_ms": n, "errors": {...}}}
Never prints the token.
"""
import datetime as dt, json, os
from zoneinfo import ZoneInfo
from post_reels import API, call

TZ = ZoneInfo("America/Chicago")
METRICS = {"views": "views", "reach": "reach", "likes": "likes", "comments": "comments", "shares": "shares",
           "saved": "saved", "avg_watch_ms": "ig_reels_avg_watch_time"}


def main():
    q = json.load(open("queue.json", encoding="utf-8"))
    try:
        stats = json.load(open("stats.json", encoding="utf-8"))
    except FileNotFoundError:
        stats = {}
    now = dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    for acct in ("INCUBATION", "FACTLY"):  # which permissions each token really carries (names only, never the token)
        tok = os.environ.get(f"IG_TOKEN_{acct}")
        if tok:
            p = call("GET", f"{API}/me/permissions", {"access_token": tok})
            print(acct, "permissions:", [f"{x['permission']}:{x['status']}" for x in p.get("data", [])] or p.get("error"))
    for it in q["items"]:
        if it.get("status") != "posted" or not it.get("media_id"):
            continue
        acct = it["account"].upper()
        tok = os.environ.get(f"IG_TOKEN_{acct}")
        if not tok:
            continue
        row = {"checked": now, "posted_at": it.get("posted_at"), "permalink": it.get("permalink"), "errors": {}}
        basic = call("GET", f"{API}/{it['media_id']}", {"fields": "like_count,comments_count", "access_token": tok})
        if "error" not in basic:
            row["likes"], row["comments"] = basic.get("like_count"), basic.get("comments_count")
        for key, metric in METRICS.items():
            r = call("GET", f"{API}/{it['media_id']}/insights", {"metric": metric, "access_token": tok})
            if "error" in r:
                row["errors"][key] = (r["error"].get("message") or "")[:120]
                continue
            try:
                row[key] = r["data"][0]["values"][0]["value"]
            except (KeyError, IndexError):
                row["errors"][key] = "no value"
        if not row["errors"]:
            del row["errors"]
        stats[f"{it['account']}/{it['slug']}"] = row
        print(it["slug"], {k: v for k, v in row.items() if k not in ("errors", "permalink")}, "errors:", len(row.get("errors", {})))
    json.dump(stats, open("stats.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
