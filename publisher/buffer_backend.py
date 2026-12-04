#!/usr/bin/env python3
"""Posting through Buffer (https://api.buffer.com, GraphQL) instead of Meta's Graph API. stdlib only.

Why: Buffer connects to the Instagram account itself (Instagram login, no Facebook Page, no own Meta developer app) and
the personal API key does not need the 60-day Instagram token dance. Used automatically when BUFFER_API_KEY is set.

Env: BUFFER_API_KEY (secret), BUFFER_CHANNEL_ID (set it: the account may hold more than one Instagram channel; without it the
     channel named 'alwaysfact_' is used, or the only Instagram channel, and with several unnamed ones the post is refused),
     BUFFER_DRAFT=1 (create drafts only: nothing is published; used to test the whole chain safely).
Command line:  python publisher/buffer_backend.py check            lists organisation and Instagram channel, posts nothing
               python publisher/buffer_backend.py draft <row id>   puts that queue row into Buffer as a DRAFT (not published)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.buffer.com"
_CACHE = {}


def gql(query, key=None, retries=2):
    """One GraphQL call. Returns the `data` dict; raises RuntimeError with Buffer's own message on any error."""
    key = key or os.environ["BUFFER_API_KEY"]
    body = json.dumps({"query": query}).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(API, data=body, method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "alwaysfact-autopilot/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.load(r)
            break
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")[:300]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(f"Buffer HTTP {e.code}: {text}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(f"Buffer network error: {e}") from None
    if out.get("errors"):
        raise RuntimeError("Buffer error: " + "; ".join(str(e.get("message", e))[:160] for e in out["errors"]))
    return out.get("data") or {}


def lit(s):
    """A string as a GraphQL literal (JSON string syntax is valid GraphQL)."""
    return json.dumps(s, ensure_ascii=False)


def organizations(key=None):
    return (gql("query { account { organizations { id name } } }", key).get("account") or {}).get("organizations") or []


def instagram_channel(key=None):
    """(organization_id, channel_id) of the connected Instagram channel."""
    if "channel" in _CACHE:
        return _CACHE["channel"]
    found = []   # (org id, channel) for every channel in every organisation
    for org in organizations(key):
        chans = gql(f'query {{ channels(input: {{ organizationId: {lit(org["id"])} }}) {{ id name service }} }}', key).get("channels") or []
        found += [(org["id"], c) for c in chans]
    want = os.environ.get("BUFFER_CHANNEL_ID")
    if want:   # an explicit channel id is never replaced by a guess
        for oid, c in found:
            if c["id"] == want:
                _CACHE["channel"] = (oid, c["id"])
                return _CACHE["channel"]
        raise RuntimeError(f"BUFFER_CHANNEL_ID {want} is not a channel of this Buffer account")
    ig = [(oid, c) for oid, c in found if str(c.get("service", "")).lower() == "instagram"]
    name = os.environ.get("BUFFER_CHANNEL_NAME", "alwaysfact_").strip().lower()
    named = [(oid, c) for oid, c in ig if str(c.get("name", "")).strip().lower() == name]
    pick = named if named else (ig if len(ig) == 1 else [])
    if len(pick) == 1:
        _CACHE["channel"] = (pick[0][0], pick[0][1]["id"])
        return _CACHE["channel"]
    if not ig:
        raise RuntimeError("no Instagram channel is connected in Buffer (Settings > Channels)")
    # Several Instagram accounts and no way to tell which is ours: refuse instead of posting to the wrong account.
    raise RuntimeError("several Instagram channels in Buffer (" + ", ".join(str(c.get("name")) for _, c in ig) +
                       f") and none is named '{name}': set the variable BUFFER_CHANNEL_ID")


def quota_left(uid=None):
    return True   # Buffer applies its own plan limits and answers with a clear error when they are hit


def already_live(uid, caption):
    """True when this caption is already scheduled or sent in Buffer (a draft does not count): protects against double posting."""
    try:
        org, ch = instagram_channel()
        data = gql(f'query {{ posts(first: 30, input: {{ organizationId: {lit(org)}, filter: {{ channelIds: [{lit(ch)}] }} }}) '
                   f'{{ edges {{ node {{ id text status }} }} }} }}')
        key = caption.strip()[:120]
        return any((e["node"].get("text") or "").strip()[:120] == key and str(e["node"].get("status") or "").lower() != "draft"
                   for e in (data.get("posts") or {}).get("edges", []))
    except Exception:   # the duplicate check must never block posting; the queue itself also records what was posted
        return False


def build_mutation(row, channel_id, mode="shareNow", draft=False, due=None):
    urls = row["media_urls"].split()
    reel = len(urls) == 1 and urls[0].lower().split("?")[0].endswith((".mp4", ".mov"))
    if reel:
        assets = f'{{ video: {{ url: {lit(urls[0])}, metadata: {{ thumbnailOffset: 1200 }} }} }}'
        meta = "metadata: { instagram: { type: reel, shouldShareToFeed: true } }"
    else:
        assets = " ".join(f'{{ image: {{ url: {lit(u)} }} }}' for u in urls)
        meta = "metadata: { instagram: { type: post, shouldShareToFeed: true } }"
    extra = (f", dueAt: {lit(due)}" if due else "") + (", saveToDraft: true" if draft else "")
    return (f'mutation {{ createPost(input: {{ text: {lit(row["caption"])}, channelId: {lit(channel_id)}, schedulingType: automatic, '
            f'mode: {mode}{extra}, assets: [{assets}], {meta} }}) {{ ... on PostActionSuccess {{ post {{ id status dueAt }} }} '
            f'... on MutationError {{ message }} }} }}')


def create(row, draft=False):
    from datetime import timezone as tz
    org, ch = instagram_channel()
    due = (datetime.now(tz.utc) + timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # BUFFER_MODE=customScheduled (experiment): hand Buffer the post a few minutes ahead through its normal scheduler instead of
    # "share now" (the API path every post so far was flagged as spam on); if Buffer refuses that, fall back to share now.
    scheduled_first = os.environ.get("BUFFER_MODE", "").strip() == "customScheduled"
    if draft:
        attempts = [("addToQueue", None)]
    elif scheduled_first:
        attempts = [("customScheduled", due), ("shareNow", None)]
    else:
        attempts = [("shareNow", None), ("customScheduled", due)]
    last = ""
    for i, (mode, due_at) in enumerate(attempts):
        res = (gql(build_mutation(row, ch, mode, draft, due_at)).get("createPost") or {})
        post = res.get("post")
        if post:
            print(f"buffer mode used: {mode}" + (f" (due {due_at})" if due_at else ""))
            return post["id"], post.get("status", "")
        last = res.get("message", "no answer from Buffer")
        print(f"buffer refused mode {mode}: {last[:160]}")
        if scheduled_first and i == 0:
            continue   # experiment: whatever the reason, try share now before giving up
        if "mode" not in last.lower() and "enum" not in last.lower():
            break   # a real problem (media, caption, channel): the other mode would fail the same way
    raise RuntimeError("Buffer refused the post: " + last[:200])


def publish(row, uid=None):
    import publish as P
    urls = P.validate(row)
    for u in urls:
        P.purge_cdn(u)
        P.check_media(u)
    pid, status = create(row, draft=os.environ.get("BUFFER_DRAFT") == "1")
    return f"buffer:{pid}:{status}"


FIELD_SETS = ("id status text channelId dueAt sentAt createdAt schedulingType error { message }", "id status text channelId dueAt sentAt error { message }", "id status text channelId dueAt sentAt", "id status text")


def recent_posts(channel_id, org, first=15):
    """Newest posts of one channel as dicts, asking Buffer for as many fields as its schema accepts (read only)."""
    last = None
    for fields in FIELD_SETS:
        try:
            data = gql(f'query {{ posts(first: {int(first)}, input: {{ organizationId: {lit(org)}, filter: {{ channelIds: [{lit(channel_id)}] }} }}) '
                       f'{{ edges {{ node {{ {fields} }} }} }} }}')
            return [e["node"] for e in (data.get("posts") or {}).get("edges", [])]
        except RuntimeError as e:
            last = e
    raise last


def main(argv):
    if not os.environ.get("BUFFER_API_KEY"):
        print("BUFFER_API_KEY is not set")
        return 1
    if argv and argv[0] == "recent":   # read only: what Buffer itself says about the latest posts of every Instagram channel
        for o in organizations():
            chans = gql(f'query {{ channels(input: {{ organizationId: {lit(o["id"])} }}) {{ id name service }} }}').get("channels") or []
            for c in chans:
                if str(c.get("service", "")).lower() != "instagram":
                    continue
                print(f'--- channel {c["name"]} ({c["id"]})')
                for p in recent_posts(c["id"], o["id"], first=int(argv[1]) if len(argv) > 1 else 15):
                    print(json.dumps({**p, "text": (p.get("text") or "")[:50]}, ensure_ascii=False))
        return 0
    if argv and argv[0] == "check":
        for o in organizations():
            print("organization:", o["name"])
        org, ch = instagram_channel()
        print("instagram channel found; posting is possible (nothing was posted)")
        return 0
    if len(argv) >= 2 and argv[0] == "draft":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import publish as P
        row = next((r for r in P.read_queue() if r["id"] == argv[1]), None)
        if not row:
            print("no such row")
            return 1
        pid, status = create(row, draft=True)
        print(f"draft created in Buffer (status {status}); it is NOT published")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
