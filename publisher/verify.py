#!/usr/bin/env python3
"""Did the posts the queue calls `posted` really reach Instagram, on the right account? stdlib only, read only.

The queue writes `posted` as soon as Buffer ACCEPTS a post. Buffer then sends it, and what Buffer reports later is the truth:
status `sent` (live), `error` (for example "Instagram flagged this post as potential spam"), or still `sending`.
Buffer often retries a failed post by itself ~30 s later as a NEW post with the same text, so a row is fine when ANY post with
its text is `sent` on our channel. This checks every row posted in the last 24 hours and exits 1 when one is not confirmed:

  ok             a `sent` post with this text exists on our channel
  wrong-channel  the text was sent, but on another Instagram channel (for example popfessor)
  failed         only `error` posts exist for it (the error text is shown)
  missing        Buffer knows no post with this text, long after it was accepted
  stuck          still not sent two hours after it was accepted
  pending        accepted less than 20 minutes ago: not judged yet

Run by the tick workflow after publishing; the workflow opens a GitHub issue when this exits 1.
"""
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

GRACE = timedelta(minutes=20)
STUCK = timedelta(hours=2)
WINDOW = timedelta(hours=24)


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()[:60]


def parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def judge(row, posts_by_channel, target, now):
    """(verdict, detail) for one posted row. posts_by_channel: {channel id: [Buffer post dicts]}."""
    key = norm(row.get("caption"))
    age = now - parse(row["posted_at"])
    mine = [(ch, p) for ch, ps in posts_by_channel.items() for p in ps if norm(p.get("text")) == key]
    status = lambda p: str(p.get("status") or "").lower()
    if any(ch == target and status(p) == "sent" for ch, p in mine):
        return "ok", ""
    if any(status(p) == "sent" for ch, p in mine):
        return "wrong-channel", "sent on channel " + ", ".join(sorted({ch for ch, p in mine if status(p) == "sent"}))
    if age < GRACE:
        return "pending", ""
    errors = [str((p.get("error") or {}).get("message") or "error") for ch, p in mine if status(p) == "error"]
    if any(status(p) != "error" for ch, p in mine):
        return ("stuck", "still not sent") if age >= STUCK else ("pending", "")
    if errors:
        return "failed", errors[0][:160]
    return "missing", "Buffer lists no post with this text"


def verify(rows, posts_by_channel, target, now):
    """Problems among the rows posted in the last 24 hours: [(row id, verdict, detail)]."""
    out = []
    for r in rows:
        if r.get("status") != "posted" or not str(r.get("result", "")).startswith("buffer:") or not r.get("posted_at"):
            continue
        if now - parse(r["posted_at"]) > WINDOW:
            continue
        verdict, detail = judge(r, posts_by_channel, target, now)
        if verdict not in ("ok", "pending"):
            out.append((r["id"], verdict, detail))
    return out


def main():
    import buffer_backend as B
    import publish as P
    if not os.environ.get("BUFFER_API_KEY"):
        print("BUFFER_API_KEY is not set: nothing to verify")
        return 0
    org, target = B.instagram_channel()
    posts = {}
    for o in B.organizations():
        for c in B.gql(f'query {{ channels(input: {{ organizationId: {B.lit(o["id"])} }}) {{ id service }} }}').get("channels") or []:
            if str(c.get("service", "")).lower() == "instagram":
                posts[c["id"]] = B.recent_posts(c["id"], o["id"], first=30)
    problems = verify(P.read_queue(), posts, target, datetime.now(timezone.utc))
    for rid, verdict, detail in problems:
        print(f"NOT CONFIRMED  row {rid}: {verdict} {detail}")
    if not problems:
        print("every post of the last 24 hours is confirmed sent on the alwaysfact_ channel (or still too recent to judge)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
