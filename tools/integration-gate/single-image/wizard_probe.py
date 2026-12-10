#!/usr/bin/env python3
#
# tools/integration-gate/single-image-spike/wizard_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Sign in with the one-time credential, change it and fetch the setup wizard step; prints one JSON line."""

from __future__ import annotations

import importlib.util
import json
import secrets
import sys
from pathlib import Path

FIRST_START_WIZARD = Path(__file__).resolve().parents[1] / "first-start" / "wizard.py"
SETUP_MARKER = "/ui/setup"


def _load_driver():
    spec = importlib.util.spec_from_file_location("first_start_wizard", FIRST_START_WIZARD)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    base, credentials_file = sys.argv[1], Path(sys.argv[2])
    driver = _load_driver()
    browser = driver.Browser(base)
    credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
    password = f"Spike-{secrets.token_urlsafe(18)}9!"
    try:
        initial = {"name": credentials["username"], "password": credentials["password"]}
        browser.step("login", "POST", "/ui/login", initial)
        browser.step(
            "change-password",
            "POST",
            "/ui/change-password",
            {"new_password": password, "confirm_password": password},
        )
        browser.step("login", "POST", "/ui/login", {"name": credentials["username"], "password": password})
        status, body = browser.call("GET", "/ui/setup/step")
    except (driver.WizardError, OSError, KeyError) as error:
        sys.stdout.write(json.dumps({"wizard_served": False, "error": f"{type(error).__name__}: {error}"}) + "\n")
        return 1
    served = status == driver.HTTP_OK and SETUP_MARKER in body
    sys.stdout.write(json.dumps({"wizard_served": served, "status": status, "bytes": len(body)}) + "\n")
    return 0 if served else 1


if __name__ == "__main__":
    sys.exit(main())
