import json
import poller

token = poller.read_secret(poller.BASE + "/token")
state = poller.load_json(poller.STATE, {})
for cid in poller.load_json(poller.BASE + "/filters.json", {})["channel_ids"]:
    latest = poller.discord_get(f"/channels/{cid}/messages?limit=3", token)
    newest = max((m["id"] for m in latest), key=int) if latest else None
    print(cid, "state", state.get(cid), "discord_newest", newest,
          "newest_ts", latest[0]["timestamp"] if latest else None,
          "behind" if newest and int(newest) > int(state.get(cid, 0)) else "in-sync")
