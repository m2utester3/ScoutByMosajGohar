"""Google Drive / Sheets integration for Scout.

Scout may run purely locally with no public HTTPS redirect URL, so rather than a live
"Sign in with Google" popup (which needs a registered redirect endpoint), connecting uses the
standard refresh-token approach: whoever sets this up creates an OAuth client in Google Cloud
Console, generates a refresh token once (e.g. via Google's OAuth 2.0 Playground at
https://developers.google.com/oauthplayground with the Sheets API v4 scope), and pastes the
Client ID / Client Secret / Refresh Token / target Spreadsheet ID into Scout's Survey page.
From then on Scout exchanges the refresh token for short-lived access tokens itself, on every
sync - nothing here is a long-lived access token, and nothing is sent anywhere except Google's
own token/Sheets endpoints.

Implemented with plain HTTPS calls (the `requests` library) rather than the google-auth /
google-api-python-client SDKs, so there's no extra heavyweight dependency to install.
"""
import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


def get_access_token(cfg):
    """Exchanges the stored refresh token for a short-lived access token.
    Returns (access_token_or_None, error_message)."""
    try:
        resp = requests.post(TOKEN_URL, data={
            "client_id": cfg.get("client_id", ""),
            "client_secret": cfg.get("client_secret", ""),
            "refresh_token": cfg.get("refresh_token", ""),
            "grant_type": "refresh_token",
        }, timeout=15)
        if resp.status_code != 200:
            return None, f"Google token refresh failed ({resp.status_code}): {resp.text[:300]}"
        token = resp.json().get("access_token")
        if not token:
            return None, "Google did not return an access token."
        return token, ""
    except Exception as e:
        return None, str(e)


def test_connection(cfg):
    """Lightweight round-trip: exchange the refresh token, then read the sheet's own metadata
    (title) to confirm both the credentials and the spreadsheet ID are valid. Returns (ok, message)."""
    access_token, err = get_access_token(cfg)
    if not access_token:
        return False, err
    spreadsheet_id = cfg.get("spreadsheet_id", "")
    if not spreadsheet_id:
        return False, "No spreadsheet ID configured."
    try:
        resp = requests.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}",
            headers={"Authorization": f"Bearer {access_token}"}, timeout=15,
        )
        if resp.status_code != 200:
            return False, f"Could not read spreadsheet ({resp.status_code}): {resp.text[:300]}"
        title = resp.json().get("properties", {}).get("title", "(untitled)")
        return True, f'Connected - target sheet is "{title}".'
    except Exception as e:
        return False, str(e)


def append_row(cfg, values, sheet_name="Sheet1"):
    """Appends one row of `values` (a flat list) to the configured spreadsheet/tab.
    Returns (ok, error_message)."""
    access_token, err = get_access_token(cfg)
    if not access_token:
        return False, err
    spreadsheet_id = cfg.get("spreadsheet_id", "")
    if not spreadsheet_id:
        return False, "No spreadsheet ID configured."
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/"
           f"{sheet_name}!A1:append")
    try:
        resp = requests.post(
            url, params={"valueInputOption": "USER_ENTERED"},
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json={"values": [values]}, timeout=15,
        )
        if resp.status_code not in (200, 201):
            return False, f"Sheets append failed ({resp.status_code}): {resp.text[:300]}"
        return True, ""
    except Exception as e:
        return False, str(e)
