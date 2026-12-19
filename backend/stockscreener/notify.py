"""Push notifications through Firebase Cloud Messaging (HTTP v1).

Needs FCM_CREDENTIALS = path to a Firebase service-account JSON. Without it, notifications are logged only.
"""
import json
import logging

import requests

from . import config, db

log = logging.getLogger(__name__)


def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(
        config.FCM_CREDENTIALS, scopes=["https://www.googleapis.com/auth/firebase.messaging"]
    )
    project = json.load(open(config.FCM_CREDENTIALS))["project_id"]
    return AuthorizedSession(creds), project


def send_all(title: str, body: str, data: dict | None = None) -> int:
    if not config.FCM_CREDENTIALS:
        log.info("Push (not configured): %s - %s", title, body)
        return 0
    tokens = db.read_df("SELECT token FROM devices")["token"].tolist()
    if not tokens:
        log.info("Push: no registered devices")
        return 0
    s, project = _session()
    url = f"https://fcm.googleapis.com/v1/projects/{project}/messages:send"
    sent = 0
    for tok in tokens:
        msg = {"message": {"token": tok, "notification": {"title": title, "body": body},
                           "data": {k: str(v) for k, v in (data or {}).items()},
                           "android": {"priority": "high", "notification": {"channel_id": "signals"}}}}
        r = s.post(url, json=msg, timeout=20)
        if r.status_code == 200:
            sent += 1
        elif r.status_code in (400, 404) and ("UNREGISTERED" in r.text or "INVALID_ARGUMENT" in r.text):
            with db.connect() as conn:
                conn.execute("DELETE FROM devices WHERE token = %s", (tok,))
        else:
            log.warning("FCM %s: %s", r.status_code, r.text[:300])
    log.info("Push sent to %d/%d devices", sent, len(tokens))
    return sent
