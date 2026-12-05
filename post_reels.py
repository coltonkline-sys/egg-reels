"""Post due Instagram Reels from queue.json. Runs on GitHub Actions (see .github/workflows/post.yml).

queue.json: {"items": [{"slug", "account", "post_at": "YYYY-MM-DD HH:MM" (America/Chicago), "video_url",
                        "caption", "status": "queued"|"posted"|"failed", ...}]}
An item is due when post_at <= now (Chicago) and status == "queued". Instagram downloads the video from video_url
(a public GitHub release asset), so long Reels work (the direct file upload stops at ~40 s).

Env: IG_TOKEN_<ACCOUNT> (secret) and IG_USER_ID_<ACCOUNT> (variable), e.g. IG_TOKEN_INCUBATION.
     FORCE_SLUG: post this slug now even if it is not due yet (manual test run).
Never prints the token.
"""
import datetime as dt, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

API = "https://graph.facebook.com/v24.0"
TZ = ZoneInfo("America/Chicago")
QUEUE = "queue.json"


def call(method, url, params=None):
    data = urllib.parse.urlencode(params).encode() if (params and method == "POST") else None
    if params and method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", {})
        except Exception:
            err = {"message": f"HTTP {e.code}"}
        return {"error": {"message": err.get("message"), "code": err.get("code"), "sub": err.get("error_subcode")}}


def final_url(url):
    """GitHub release downloads redirect to a signed storage URL; hand Instagram the final one (no redirects)."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NoRedirect)
    try:
        op.open(urllib.request.Request(url, method="HEAD"), timeout=60)
        return url
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
            return e.headers["Location"]
        raise


def creds(account):
    acct = account.upper()
    return os.environ.get(f"IG_TOKEN_{acct}"), os.environ.get(f"IG_USER_ID_{acct}")


def norm(c):
    return " ".join((c or "").split())


def recent_media(account, limit=50):
    """The account's newest posts (id, caption, permalink, timestamp), or None if Instagram could not be read."""
    tok, ig = creds(account)
    if not tok or not ig:
        return None
    r = call("GET", f"{API}/{ig}/media", {"fields": "id,caption,permalink,timestamp", "limit": limit, "access_token": tok})
    return r.get("data") if "data" in r else None


def same_caption(media, caption):
    return [m for m in media if norm(m.get("caption")) == norm(caption)]


def post(item):
    tok, ig = creds(item["account"])
    if not tok or not ig:
        acct = item["account"].upper()
        return {"error": f"missing IG_TOKEN_{acct} / IG_USER_ID_{acct}"}
    last = None
    for attempt, url in enumerate([final_url(item["video_url"]), item["video_url"]]):
        c = call("POST", f"{API}/{ig}/media", {"media_type": "REELS", "video_url": url, "caption": item["caption"],
                                               "share_to_feed": "true", "thumb_offset": "0", "access_token": tok})
        if "id" not in c:
            last = {"error": f"create container: {c.get('error')}"}
            continue
        cid = c["id"]
        for _ in range(90):  # up to ~15 min of processing
            s = call("GET", f"{API}/{cid}", {"fields": "status_code,status", "access_token": tok})
            code = s.get("status_code")
            if code in ("FINISHED", "ERROR", "EXPIRED"):
                break
            time.sleep(10)
        if code != "FINISHED":
            last = {"error": f"processing {code}: {s.get('status') or s.get('error')} (try {attempt + 1})"}
            continue
        p = call("POST", f"{API}/{ig}/media_publish", {"creation_id": cid, "access_token": tok})
        if "id" not in p:
            return {"error": f"publish: {p.get('error')}"}
        m = call("GET", f"{API}/{p['id']}", {"fields": "permalink", "access_token": tok})
        return {"media_id": p["id"], "permalink": m.get("permalink")}
    return last


def main():
    q = json.load(open(QUEUE, encoding="utf-8"))
    now = dt.datetime.now(TZ)
    force = os.environ.get("FORCE_SLUG", "").strip()
    changed, failed = False, False
    for it in q["items"]:
        due = dt.datetime.strptime(it["post_at"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ) <= now
        if it.get("status") != "queued" or not (due or it["slug"] == force):
            continue
        # duplicate guard (2026-12-05, eggs02 went up twice): if a post with this exact caption is already on the
        # account, record it as posted instead of posting again. If Instagram cannot be read, do not post blind.
        before = recent_media(it["account"])
        if before is None:
            print(f"  SKIPPED {it['slug']}: could not read the account's posts to check for a duplicate", flush=True)
            it["last_error"] = "duplicate check: could not read the account's posts"
            failed = changed = True
            continue
        have = same_caption(before, it["caption"])
        if have:
            m = have[-1]
            it.update(status="posted", posted_at=now.strftime("%Y-%m-%d %H:%M"), media_id=m["id"], permalink=m.get("permalink"),
                      note="already on Instagram, not posted again")
            print(f"  already on Instagram ({m.get('permalink')}): not posting again", flush=True)
            changed = True
            continue
        print(f"posting {it['account']}/{it['slug']} (post_at {it['post_at']})", flush=True)
        r = post(it)
        it["attempts"] = it.get("attempts", 0) + 1
        it["last_try"] = now.strftime("%Y-%m-%d %H:%M")
        if "error" in r:
            print("  FAILED:", r["error"], flush=True)
            it["last_error"] = str(r["error"])[:500]
            if it["attempts"] >= 3:
                it["status"] = "failed"
            failed = True
        else:
            it.update(status="posted", posted_at=now.strftime("%Y-%m-%d %H:%M"), **r)
            print("  posted:", r.get("permalink"), flush=True)
        changed = True
    if not changed:
        print("nothing due")
    # after every run: each posted item must appear exactly ONCE on its account (same caption). More than once ->
    # mark it in queue.json ("duplicates") and fail the run so GitHub emails; the extra copy must be deleted by hand
    # in the Instagram app (the API cannot delete posts).
    for acct in sorted({i["account"] for i in q["items"] if i.get("status") == "posted"}):
        media = recent_media(acct)
        if media is None:
            print(f"DUPLICATE CHECK {acct}: could not read the account's posts", flush=True)
            continue
        counts = []
        for it in q["items"]:
            if it["account"] != acct or it.get("status") != "posted":
                continue
            hits = same_caption(media, it.get("caption"))
            counts.append(f"{it['slug']} x{len(hits)}")
            dup = [m.get("permalink") or m["id"] for m in hits] if len(hits) > 1 else []
            if dup:
                print(f"DUPLICATE {acct}/{it['slug']}: on Instagram {len(hits)} times: {', '.join(dup)} (keep {it.get('permalink')})", flush=True)
                failed = True
            if dup != it.get("duplicates", []):
                if dup:
                    it["duplicates"] = dup
                else:
                    it.pop("duplicates", None)
                changed = True
        print(f"DUPLICATE CHECK {acct}: done ({len(media)} recent posts read; {', '.join(counts)})", flush=True)
    if changed:
        json.dump(q, open(QUEUE, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
