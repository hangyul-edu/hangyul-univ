"""Per-process caches must load on first use even when the host has just booted (time.monotonic() is close to zero)."""
import math
import subprocess
import sys

import pytest


@pytest.mark.parametrize(("module", "name"), [("app.core.localnames", "_cache"), ("app.api.common", "_PHOTO_CACHE")])
def test_cache_starts_as_never_loaded(module, name):
    # A fresh interpreter: other tests have already filled the caches of this one.
    code = f"import importlib; print(getattr(importlib.import_module({module!r}), {name!r})['at'])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert float(out.strip().splitlines()[-1]) == -math.inf


def test_name_map_loads_on_a_host_that_just_booted(monkeypatch):
    from app.core import localnames

    fresh = {"at": -math.inf, "by_id": {}, "by_en": {}, "prog": {}}
    monkeypatch.setattr(localnames, "_cache", fresh)
    monkeypatch.setattr(localnames.time, "monotonic", lambda: 5.0)
    _by_id, by_en = localnames._maps()
    assert by_en.get("Pusan National University") == "부산대학교"
