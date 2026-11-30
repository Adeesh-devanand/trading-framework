import os
import json, time, urllib.request, urllib.error

tok = open(os.path.expanduser("~/.discord-watch/token")).read().strip()
ids = ['1058604837467607103', '1058608221159440424', '1058609080089972847']
guilds = {}
for i in ids:
    req = urllib.request.Request(
        'https://discord.com/api/v9/channels/' + i,
        headers={'Authorization': tok, 'User-Agent': 'discord-watch/0.1 (personal read-only poller)'})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=15))
        g = d.get('guild_id')
        if g and g not in guilds:
            time.sleep(2)
            r2 = urllib.request.Request(
                'https://discord.com/api/v9/guilds/' + g,
                headers={'Authorization': tok, 'User-Agent': 'discord-watch/0.1 (personal read-only poller)'})
            try:
                guilds[g] = json.load(urllib.request.urlopen(r2, timeout=15)).get('name')
            except urllib.error.HTTPError as e:
                guilds[g] = 'guild lookup HTTP %s' % e.code
        print(i, d.get('name'), 'type', d.get('type'), 'server:', guilds.get(g), 'topic:', (d.get('topic') or '')[:80])
    except urllib.error.HTTPError as e:
        print(i, 'HTTP', e.code)
    time.sleep(3)
