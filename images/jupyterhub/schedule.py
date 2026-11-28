"""Spawn schedule from a Google Sheet (Date/User table at B6:C).

Imported by jupyterhub_config.py to gate spawns, and run as a hub service
to stop servers of users who are not booked today.
"""
import datetime
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request

SHEET_ID = os.environ["SCHEDULE_SHEET_ID"]
# WIB (UTC+7), Indonesia has no DST; avoids depending on tzdata in the image.
WIB = datetime.timezone(datetime.timedelta(hours=7))


def today():
    return datetime.datetime.now(WIB).date()


def parse_gviz(text):
    """Return {date: {lowercased usernames}} from a gviz JSON response."""
    data = json.loads(text[text.index("(") + 1 : text.rindex(")")])
    booked = {}
    for row in data["table"]["rows"]:
        date_cell, user_cell = (row["c"] + [None, None])[:2]
        if not date_cell or not user_cell or not date_cell.get("v") or not user_cell.get("v"):
            continue
        y, m, d = map(int, re.findall(r"\d+", date_cell["v"]))
        # Drop notes like "(Siang)" and match case-insensitively.
        name = re.sub(r"\(.*?\)", "", str(user_cell["v"])).strip().lower()
        booked.setdefault(datetime.date(y, m + 1, d), set()).add(name)  # gviz months are 0-based
    return booked


def fetch_booked():
    """Raises on any network/parse error; callers decide how to fail."""
    query = urllib.parse.urlencode({"tqx": "out:json", "range": "B6:C", "headers": "1"})
    url = f"https://docs.google.com/spreadsheets/d/{urllib.parse.quote(SHEET_ID, safe='')}/gviz/tq?{query}"
    with urllib.request.urlopen(url, timeout=10) as resp:
        return parse_gviz(resp.read().decode())


def is_booked_today(username):
    return username.lower() in fetch_booked().get(today(), set())


def _hub_api(method, path):
    ctx = ssl.create_default_context(cafile=os.environ["JUPYTERHUB_SSL_CLIENT_CA"])
    ctx.load_cert_chain(os.environ["JUPYTERHUB_SSL_CERTFILE"], os.environ["JUPYTERHUB_SSL_KEYFILE"])
    req = urllib.request.Request(
        os.environ["JUPYTERHUB_API_URL"] + path,
        method=method,
        headers={"Authorization": f"token {os.environ['JUPYTERHUB_API_TOKEN']}"},
    )
    with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
        body = resp.read()
    return json.loads(body) if body else None


def enforce_once():
    try:
        booked = fetch_booked().get(today(), set())
    except Exception as e:
        # Don't kill everyone's running work over a Google outage; spawns are still blocked.
        print(f"schedule: sheet unreachable, skipping enforcement: {e}", flush=True)
        return
    users, offset = [], 0
    while True:  # /users is paginated and the hub may cap page size below our limit
        page = _hub_api("GET", f"/users?state=active&offset={offset}&limit=200")
        if not page:
            break
        users += page
        offset += len(page)
    for user in users:
        if user["admin"] or user["name"].lower() in booked:
            continue
        if "" in user.get("servers", {}):
            print(f"schedule: stopping {user['name']} (not booked {today()})", flush=True)
            _hub_api("DELETE", f"/users/{urllib.parse.quote(user['name'])}/server")


if __name__ == "__main__":
    try:
        while True:
            try:
                enforce_once()
            except Exception as e:
                print(f"schedule: enforcement error: {e}", flush=True)
            time.sleep(300)
    except KeyboardInterrupt:  # the hub interrupts its services on shutdown
        pass
