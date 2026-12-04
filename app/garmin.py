"""Garmin Connect Personal API client.

Garmin's personal API key cannot call data endpoints directly. The key is exchanged
for an access token that lasts 24 hours, and the token is sent as a Bearer header.
The token comes back as plain text, not JSON.
"""

import time
import urllib.error
import urllib.request

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"


# Garmin's token endpoint sometimes answers 500 or 504 for a while. Try it 3 times in all,
# waiting between tries. Only server errors and network failures are retried: a 401 or 403
# means the key is wrong and trying again would not help.
TOKEN_RETRY_WAITS = (5, 20)
SLEEP = time.sleep


class GarminError(Exception):
    """A readable failure; never contains the key or the token."""

    def __init__(self, message: str, code: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def _request(url: str, headers: dict[str, str], method: str = "GET") -> str:
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        wait = None
        try:
            wait = float(err.headers.get("Retry-After", "")) if err.headers else None
        except ValueError:
            wait = None
        raise GarminError(
            f"Garmin answered HTTP {err.code} for {url.split('?')[0]}", code=err.code, retry_after=wait
        ) from None
    except urllib.error.URLError as err:
        raise GarminError(f"Could not reach Garmin: {err.reason}") from None


def get_access_token(api_key: str) -> str:
    """Exchange the personal API key for a 24-hour access token."""
    token = None
    for attempt in range(len(TOKEN_RETRY_WAITS) + 1):
        try:
            token = _request(BASE_URL + TOKEN_PATH, {"Authorization": f"ApiKey {api_key}"}, "POST")
            break
        except GarminError as err:
            retryable = err.code is None or 500 <= err.code <= 599
            if not retryable or attempt == len(TOKEN_RETRY_WAITS):
                raise
            SLEEP(max(TOKEN_RETRY_WAITS[attempt], err.retry_after or 0))
    token = token.strip()
    if not token:
        raise GarminError("Garmin returned an empty token")
    return token


def get_json(token: str, path: str) -> str:
    return _request(BASE_URL + path, {"Authorization": f"Bearer {token}"})


def check_connection(api_key: str) -> list[str]:
    """Run the two calls that prove the key works. Returns human-readable lines."""
    lines = []
    token = get_access_token(api_key)
    lines.append("OK: key exchanged for an access token (valid about 24 h)")
    body = get_json(token, ACTIVITIES_PATH + "?start=0&limit=1")
    lines.append(f"OK: activity list answered ({len(body)} bytes)")
    return lines


def list_activities(token: str, start: int = 0, limit: int = 50) -> list[dict]:
    """One page of activity summaries, newest first."""
    import json

    body = get_json(token, f"{ACTIVITIES_PATH}?start={start}&limit={limit}")
    data = json.loads(body)
    if not isinstance(data, list):
        raise GarminError("Garmin's activity list was not a list; the format may have changed")
    return data


def get_json_retry(token: str, path: str, tries: int = 4, sleep=None):
    """GET + parse JSON. Waits and retries on HTTP 429/5xx. Empty body (HTTP 204) -> None."""
    import json
    import time

    sleep = sleep or time.sleep
    for attempt in range(tries):
        try:
            body = get_json(token, path)
            return json.loads(body) if body.strip() else None
        except GarminError as err:
            if err.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                sleep(min(err.retry_after or 15 * (attempt + 1), 300))
                continue
            raise
