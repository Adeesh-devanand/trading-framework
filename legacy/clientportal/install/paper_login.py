#!/usr/bin/env python3
"""Automatic login for the IBKR Client Portal Gateway, PAPER accounts only.

Run by the ibkr-paper-login.timer as the dedicated user `ibkrlogin`.

1. Asks the gateway whether it is already logged in. If so, exits.
2. Otherwise opens the gateway's login page in headless Chromium, switches the
   page to Paper, fills the username and password from the credentials file and
   submits.
3. After login, checks every account the session can see. If any account is
   not a paper (DEMO) account, it logs the session out at once and writes a
   lock file, so the timer stops trying until a human removes it.
4. After 3 failed attempts in a row it also locks, so a wrong password cannot
   get the IBKR username locked out.

Never prints or logs the password.
"""

import json
import os
import ssl
import sys
import time
import urllib.request
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

# IBKR North America reset schedule (New York time), from
# interactivebrokers.com system status: Sun-Fri 00:15-01:45 ET, Sat 00:00-02:00 ET.
# Padded by 5 minutes each side. No login attempts inside these windows.
NY = ZoneInfo("America/New_York")
WINDOW_DAILY = (dtime(0, 10), dtime(1, 50))
WINDOW_SATURDAY = (dtime(0, 0), dtime(2, 5))

GW = "https://127.0.0.1:5000"
CREDS = "/etc/ibkr-paper/credentials"
STATE_DIR = os.environ.get("STATE_DIRECTORY", "/var/lib/ibkr-login")
LOCK = os.path.join(STATE_DIR, "LOCKED")
FAILS = os.path.join(STATE_DIR, "failures")
MAX_FAILS = 3
LOGIN_URL = GW + "/sso/Login?forwardTo=22&RL=1&ip2loc=on"

_CTX = ssl.create_default_context()
_CTX.check_hostname = False   # self-signed cert on loopback
_CTX.verify_mode = ssl.CERT_NONE


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg, flush=True)


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
    req = urllib.request.Request(GW + "/v1/api" + path, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "ibkr-paper-login/1.0"})
    with urllib.request.urlopen(req, context=_CTX, timeout=20) as resp:
        return json.loads(resp.read().decode() or "null")


def authenticated():
    try:
        return bool(api("POST", "/iserver/auth/status").get("authenticated"))
    except Exception:
        return False


def read_creds():
    user = password = None
    with open(CREDS) as f:
        for line in f:
            key, _, value = line.rstrip("\n").partition("=")
            if key == "IBKR_PAPER_USER":
                user = value
            elif key == "IBKR_PAPER_PASS":
                password = value
    if not user or not password:
        raise RuntimeError("credentials file is missing IBKR_PAPER_USER or IBKR_PAPER_PASS")
    return user, password


def lock(reason):
    with open(LOCK, "w") as f:
        f.write(reason + "\n")
    log("LOCKED: " + reason + f" (remove {LOCK} to re-enable)")


def record_failure(reason):
    try:
        n = int(open(FAILS).read().strip() or 0) + 1
    except (OSError, ValueError):
        n = 1
    with open(FAILS, "w") as f:
        f.write(str(n))
    log(f"login failed ({n}/{MAX_FAILS}): {reason}")
    if n >= MAX_FAILS:
        lock(f"{n} failed logins in a row; check the paper username and password")


class CredentialError(RuntimeError):
    """IBKR rejected the login itself. Only these count toward the lockout."""


def screenshot(page, name):
    try:
        page.screenshot(path=os.path.join(STATE_DIR, name), full_page=True)
    except Exception:
        pass


def page_messages(page):
    """Visible alert/notice text on the login page, for the log. Never includes field values."""
    try:
        texts = page.locator(
            ".alert:visible, [role=alert]:visible, .xyz-errormessage:visible, "
            ".xyzblock-notification:visible, .text-danger:visible").all_inner_texts()
        texts = [" ".join(t.split()) for t in texts if t.strip()]
        return ("; ".join(texts) or "(no message shown)")[:300]
    except Exception:  # noqa: BLE001
        return "(could not read page messages)"


def browser_login(user, password):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_context(ignore_https_errors=True).new_page()
            # The SSO page keeps polling, so it never reaches "networkidle".
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector("#xyz-field-username", state="visible", timeout=45000)
            except Exception:
                screenshot(page, "last-failure.png")
                raise RuntimeError("login form did not appear (screenshot saved)")
            switch = page.locator("input#toggle1[name=paperSwitch]")
            if switch.count() and not switch.first.is_checked():
                page.locator("label[for=toggle1]").first.click()
            if switch.count() and not switch.first.is_checked():
                screenshot(page, "last-failure.png")
                raise RuntimeError("could not switch the login page to Paper")
            page.fill("#xyz-field-username", user)
            page.fill("#xyz-field-password", password)
            page.press("#xyz-field-password", "Enter")
            for i in range(45):  # up to ~90 s for the gateway to report success
                time.sleep(2)
                if "Client login succeeds" in page.content() or authenticated():
                    return
                if page.locator(".alert-danger:visible, .xyz-errormessage:visible").count():
                    screenshot(page, "last-failure.png")
                    raise CredentialError("IBKR showed a login error (wrong credentials or 2FA): "
                                          + page_messages(page))
                if i >= 5 and i % 5 == 0:
                    try:  # the brokerage session can lag the SSO login; nudge it
                        api("POST", "/iserver/auth/ssodh/init", {"publish": True, "compete": True})
                    except Exception:  # noqa: BLE001
                        pass
            screenshot(page, "last-failure.png")
            bounced = page.locator("#xyz-field-username:visible").count() and \
                not page.input_value("#xyz-field-username")
            if bounced:
                # The form came back empty with no recognised error: treat it like a credential
                # failure so repeated wrong passwords stop before IBKR locks the username.
                raise CredentialError("login form came back empty after submit; page said: "
                                      + page_messages(page))
            raise RuntimeError("timed out waiting for the login to succeed; page said: "
                               + page_messages(page))
        finally:
            browser.close()


def paper_only_check():
    accounts = api("GET", "/portfolio/accounts") or []
    bad = [a.get("accountId", "?") for a in accounts
           if a.get("type") != "DEMO" or not str(a.get("accountId", "")).startswith("D")]
    if not accounts or bad:
        try:
            api("POST", "/logout")
        except Exception:
            pass
        lock("session saw non-paper or no accounts " + json.dumps(bad) + "; logged out")
        return False
    return True


def in_maintenance_window(now=None):
    now = now or datetime.now(NY)
    start, end = WINDOW_SATURDAY if now.weekday() == 5 else WINDOW_DAILY
    return start <= now.time() < end


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    if os.path.exists(LOCK):
        log("locked, not attempting login: " + open(LOCK).read().strip())
        return 0
    if in_maintenance_window():
        log("inside IBKR's nightly reset window; skipping this check")
        return 0
    if authenticated():
        if not paper_only_check():
            return 1
        log("already logged in (paper only); nothing to do")
        return 0
    try:
        user, password = read_creds()
        log("gateway not logged in; attempting paper login")
        browser_login(user, password)
        # The brokerage session can lag the SSO login by several seconds, and
        # ssodh/init nudges it along. Poll for up to a minute before giving up.
        for _ in range(12):
            if authenticated():
                break
            try:
                api("POST", "/iserver/auth/ssodh/init", {"publish": True, "compete": True})
            except Exception:
                pass
            time.sleep(5)
        if not authenticated():
            raise RuntimeError("gateway still reports not authenticated after 60 s")
    except CredentialError as e:
        record_failure(str(e)[:300])
        return 1
    except Exception as e:  # noqa: BLE001
        log("login attempt failed (not counted toward lockout): " + str(e)[:300])
        return 1
    if not paper_only_check():
        return 1
    try:
        api("POST", "/iserver/auth/ssodh/init", {"publish": True, "compete": True})
    except Exception:
        pass
    try:
        os.remove(FAILS)
    except OSError:
        pass
    log("paper login OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
