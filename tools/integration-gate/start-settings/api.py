#!/usr/bin/env python3
#
# tools/integration-gate/start-settings/api.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Management_API client of the start-settings gate; runs inside the manager image on the compose network.

Standard library only. Commands print ``name=value`` lines for the shell; passwords come from the environment.
    states <key>             separate states of one setting
    adoption                 adoption summary of the written start settings
    apply <key=value>...     stage, review and apply one Change_Set; ``key=@reset`` stages reset_to_default
    apply-rounds <n> <a> <b> apply the space-separated change lists a and b alternately n times after one login
"""

import http.client
import json
import os
import sys
import time
import urllib.parse

PREFIX = "/api/v1"
TIMEOUT = 60
CSRF_COOKIE = "dms_csrf"
SUCCEEDED = "succeeded"
STATES_ARGUMENTS = 2
APPLY_ROUNDS_ARGUMENTS = 4
LOGIN_ATTEMPTS = 6
LOGIN_WAIT = 20


class ApiError(Exception):
    """A request the manager refused; the text names the route and the answer."""


class Client:
    """A cookie-keeping JSON client that sends the Origin and CSRF headers like the page script."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.host = urllib.parse.urlsplit(base).netloc
        self.cookies: dict[str, str] = {}

    def call(self, method: str, path: str, body: object | None = None) -> object:
        headers = {"Origin": self.base, "Accept": "application/json"}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        if CSRF_COOKIE in self.cookies:
            headers["X-CSRF-Token"] = self.cookies[CSRF_COOKIE]
        payload = None if body is None else json.dumps(body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(self.host, timeout=TIMEOUT)
        try:
            connection.request(method, PREFIX + path, body=payload, headers=headers)
            response = connection.getresponse()
            text = response.read().decode("utf-8", "replace")
            for header in response.headers.get_all("Set-Cookie") or []:
                name, _, rest = header.partition("=")
                self.cookies[name] = rest.partition(";")[0]
        finally:
            connection.close()
        if response.status >= http.HTTPStatus.BAD_REQUEST:
            message = f"{method} {path} answered {response.status}: {' '.join(text.split())[:400]}"
            raise ApiError(message)
        return json.loads(text) if text else None

    def log_in(self) -> None:
        body = {"name": os.environ["API_USER"], "password": os.environ["API_PASSWORD"]}
        for attempt in range(LOGIN_ATTEMPTS):
            try:
                self.call("POST", "/auth/login", body)
            except ApiError as error:
                # Every gate call signs in once; the manager rate-limits logins, so wait and try again.
                if " answered 429" not in str(error) or attempt == LOGIN_ATTEMPTS - 1:
                    raise
                time.sleep(LOGIN_WAIT)
            else:
                return


def _state(value: dict | None) -> str:
    return "none" if value is None else f"{value['state']}:{value.get('value')}"


def command_states(client: Client, key: str) -> int:
    states = client.call("GET", f"/settings/{urllib.parse.quote(key, safe='')}/states")
    adoption = states["adoption"]
    print(f"desired={_state(states['desired'])}")
    print(f"written={_state(states['written'])}")
    print(f"running={_state(states['running'])}")
    print(f"running_covers={(states['running'] or {}).get('covers')}")
    print(f"adoption={'none' if adoption is None else adoption['state']}")
    print(f"adoption_note={'none' if adoption is None else ' '.join(adoption['note'].split())}")
    print(f"value_source={states['value_source'] or 'none'}")
    return 0


def command_adoption(client: Client) -> int:
    summary = client.call("GET", "/mail-server/adoption")
    print(f"writing={str(summary['writing']).lower()}")
    print(f"differing={','.join(summary['differing'])}")
    print(f"recreate_evidence={summary['recreate_evidence']}")
    print(f"reported_recreate={'none' if summary['reported_recreate'] is None else 'reported'}")
    print(f"operator_step={'none' if summary['operator_step'] is None else 'shown'}")
    for key, view in sorted(summary["settings"].items()):
        print(f"adoption.{key}={'none' if view is None else view['state']}")
    return 0


def _change(spec: str) -> dict:
    key, _, text = spec.partition("=")
    if text == "@reset":
        return {"key": key, "reset_to_default": True}
    if text.startswith("list:"):
        return {"key": key, "value": [item for item in text[5:].split(",") if item]}
    value: object = {"true": True, "false": False}.get(text, text)
    # Start settings take integers as decimal strings on the wire; every other integer key takes a JSON number.
    if isinstance(value, str) and value.isascii() and value.isdecimal() and not key.startswith("mail."):
        value = int(value)
    return {"key": key, "value": value}


def command_apply(client: Client, specs: list[str]) -> int:
    change_set = client.call("POST", "/change-sets")
    base = f"/change-sets/{change_set['id']}"
    for spec in specs:
        client.call("POST", f"{base}/changes", _change(spec))
    review = client.call("POST", f"{base}/review")
    plan = review["plan"]
    print(f"ready={str(review['ready']).lower()}")
    if not review["ready"] or plan is None:
        print(f"preflight={json.dumps(review['preflight'], sort_keys=True)[:800]}")
        return 1
    # The gate stack is a throwaway; the confirmation names the digest, base revision and plan of this review.
    confirmation = {
        "content_digest": plan["content_digest"],
        "base_revision": plan["base_revision"],
        "plan_id": plan["plan_id"],
        "risk_acknowledged": bool(plan["requires_risk_confirmation"]),
    }
    outcome = client.call("POST", f"{base}/apply", confirmation)
    print(f"status={outcome['status']}")
    print(f"message={' '.join(outcome['message'].split())}")
    print(f"operator_steps={len(outcome['operator_steps'])}")
    print(f"recreations={len(plan['recreations'])}")
    return 0 if outcome["status"] == SUCCEEDED else 1


def command_apply_rounds(client: Client, rounds: int, first: str, second: str) -> int:
    for number in range(1, rounds + 1):
        for specs in (first.split(), second.split()):
            if (code := command_apply(client, specs)) != 0:
                print(f"round={number}")
                return code
    return 0


def main(argv: list[str]) -> int:
    client = Client(os.environ["API_BASE"])
    try:
        client.log_in()
        if len(argv) == STATES_ARGUMENTS and argv[0] == "states":
            return command_states(client, argv[1])
        if argv == ["adoption"]:
            return command_adoption(client)
        if len(argv) == APPLY_ROUNDS_ARGUMENTS and argv[0] == "apply-rounds" and argv[1].isdecimal():
            return command_apply_rounds(client, int(argv[1]), argv[2], argv[3])
        if argv and argv[0] == "apply" and len(argv) > 1:
            return command_apply(client, argv[1:])
    except (ApiError, OSError, KeyError, ValueError) as error:
        print(f"error={type(error).__name__}: {error}")
        return 1
    print("error=usage: states <key> | adoption | apply <key=value>...")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
