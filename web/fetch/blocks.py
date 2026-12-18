"""Recognizing pages that tell crawlers to stop (finder/CLAUDE.md §3, fixed rule 2).

A challenge, CAPTCHA or login wall is never worked around: the host is marked ``blocked`` and not
asked again.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

# Challenge pages are short; a normal page with a CAPTCHA on its contact form is not.
_MAX_CHALLENGE_CHARS = 60_000
_REFUSALS = frozenset({401, 403, 405, 429, 503})

_CHALLENGE = re.compile(
    r"<title>\s*(?:just a moment|attention required! \| cloudflare|"
    r"verifying you are human|are you a robot|please wait\W|security check|human verification|"
    r"pardon our interruption|bot verification)"
    r"|_cf_chl_opt|id=[\"']px-captcha|geo\.captcha-delivery\.com",
    re.IGNORECASE,
)
# Also found on normal pages of protected sites, so these only count on a refusal.
_PROTECTION = re.compile(
    r"/cdn-cgi/challenge-platform/|cf-chl-|_Incapsula_Resource|/_sec/cp_challenge|"
    r"awswaf\.com/[^\"']*/challenge\.js",
    re.IGNORECASE,
)
_CAPTCHA = re.compile(r"g-recaptcha|h-captcha|hcaptcha\.com|cf-turnstile|recaptcha/api\.js", re.I)
_LOGIN_PATH = re.compile(
    r"/(?:log-?in|sign-?in|signin|auth|sso|oauth2?|saml|session/new|iniciar-sesion|users/sign_in)"
    r"(?:[/.?]|$)",
    re.I,
)
_LOGIN_HOST = re.compile(r"^(?:login|signin|auth|sso|accounts|id)\.", re.I)


def detect_challenge(resp: httpx.Response) -> str | None:
    """Reason when the response is a bot challenge or CAPTCHA wall, else ``None``."""
    if resp.headers.get("cf-mitigated", "").lower() == "challenge":
        return "challenge:cloudflare"
    refused = resp.status_code in _REFUSALS
    is_html = "html" in resp.headers.get("content-type", "").lower()
    if not is_html or not (refused or resp.status_code == httpx.codes.OK):
        return None
    text = resp.text
    if len(text) > _MAX_CHALLENGE_CHARS:
        return None
    return _read_challenge(text, refused)


def _read_challenge(text: str, refused: bool) -> str | None:
    if _CHALLENGE.search(text) and (refused or len(text) < _MAX_CHALLENGE_CHARS // 4):
        return "challenge"
    if refused and _PROTECTION.search(text):
        return "challenge"
    if refused and _CAPTCHA.search(text):
        return "captcha"
    return None


def is_login_url(url: str) -> bool:
    parts = urlsplit(url)
    return bool(_LOGIN_PATH.search(parts.path) or _LOGIN_HOST.match(parts.hostname or ""))


def detect_login_wall(requested_url: str, resp: httpx.Response) -> str | None:
    """Reason when a page that should be public asks for a login instead."""
    if resp.status_code == httpx.codes.UNAUTHORIZED:
        return "login_wall"
    if is_login_url(str(resp.url)) and not is_login_url(requested_url):
        return "login_wall"
    return None
