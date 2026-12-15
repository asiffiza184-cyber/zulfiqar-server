"""Create the first ZFQ server Owner over verified HTTPS using hidden prompts.

Run from a trusted computer. The setup token is one-time and must be removed
from the hosting provider's environment after successful bootstrap.
"""
from __future__ import annotations

import getpass
import json
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main() -> int:
    base_url = input("Hosted ZFQ server HTTPS URL: ").strip().rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        print("Error: provide only the HTTPS origin, for example https://your-server.example", file=sys.stderr)
        return 2

    username = input("Choose Owner username (3–40 chars): ").strip()
    setup_token = getpass.getpass("One-time setup token: ")
    password = getpass.getpass("New Owner password (12+ chars): ")
    confirm = getpass.getpass("Confirm Owner password: ")
    if password != confirm:
        print("Error: passwords did not match. No request was sent.", file=sys.stderr)
        return 2

    payload = json.dumps({"username": username, "password": password}, separators=(",", ":")).encode("utf-8")
    request = Request(
        base_url + "/v1/security/bootstrap",
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Setup-Token": setup_token,
        },
    )
    try:
        opener = build_opener(NoRedirect, ssl.create_default_context())
        with opener.open(request, timeout=15) as response:
            result = json.loads(response.read(65536).decode("utf-8"))
        if result.get("created") is not True or result.get("role") != "owner":
            print("Error: server did not confirm Owner creation. Check server logs without sharing secrets.", file=sys.stderr)
            return 1
        print(f"Owner account created: {result.get('username', username)}")
        print("NEXT: Remove ZULFIQAR_SETUP_TOKEN from the hosting provider's environment and redeploy/restart.")
        print("The bootstrap endpoint cannot create another Owner after the first account exists.")
        return 0
    except HTTPError as exc:
        print(f"Bootstrap failed (HTTP {exc.code}). Verify the URL, one-time token, and whether an Owner already exists.", file=sys.stderr)
    except (URLError, TimeoutError, ssl.SSLError, ValueError, OSError):
        print("Bootstrap failed. Check HTTPS, DNS, host allow-list and server health; no secret values were printed.", file=sys.stderr)
    finally:
        setup_token = ""
        password = ""
        confirm = ""
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
