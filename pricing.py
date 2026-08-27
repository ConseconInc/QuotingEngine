"""
pricing.py

Material price table, backed by JSONBin (same pattern the shop already uses
for the shop-floor scheduler), so pricing lives in one editable place instead
of hardcoded in the quoting script -- and everyone (this app, future
CRM/scheduler integrations) reads the same numbers.

Environment variables required:
    JSONBIN_API_KEY   -- your JSONBin X-Master-Key (or X-Access-Key)
    JSONBIN_BIN_ID    -- the bin id holding the price table (create an empty
                          bin at jsonbin.io first, seed it with
                          DEFAULT_PRICES below, then paste its id here)

Bin JSON shape:
{
  "profiles": [
    {
      "label": "1\" x 1\" x 0.0625\" wall SQ tube",
      "width_in": 1.0, "height_in": 1.0, "wall_in": 0.0625,
      "material": "steel",
      "price_per_bar": 91.00,
      "stock_len_in": 240.0,
      "updated_at": "2026-08-27T00:00:00Z",
      "updated_by": "Chris"
    },
    ...
  ],
  "markup_pct": 0.15,
  "cut_cost_each": 1.00,
  "chuck_loss_in": 3.5,
  "trim_cut_in": 0.125,
  "gap_in": 0.125
}

If JSONBIN env vars are not set, this module falls back to a local
prices.json file in the same folder -- so the app still runs locally / in a
first deploy before you've wired up JSONBin.
"""

from __future__ import annotations

import json
import os
import datetime
from dataclasses import dataclass, asdict

import requests

JSONBIN_API_KEY = os.environ.get("JSONBIN_API_KEY")
JSONBIN_BIN_ID = os.environ.get("JSONBIN_BIN_ID")
JSONBIN_BASE = "https://api.jsonbin.io/v3/b"

LOCAL_FALLBACK = os.path.join(os.path.dirname(__file__), "prices.json")

STALE_AFTER_DAYS = 14  # flag a price as stale in the UI after this many days

DEFAULT_PRICES = {
    "profiles": [
        {
            "label": '1" x 1" x 0.0625" wall SQ tube (steel)',
            "width_in": 1.0, "height_in": 1.0, "wall_in": 0.0625,
            "material": "steel", "price_per_bar": 91.00, "stock_len_in": 240.0,
            "updated_at": datetime.datetime.utcnow().isoformat() + "Z",
            "updated_by": "seed",
        },
        {
            "label": '1" x 1.5" x 0.0625" wall RECT tube (steel)',
            "width_in": 1.0, "height_in": 1.5, "wall_in": 0.0625,
            "material": "steel", "price_per_bar": 95.00, "stock_len_in": 240.0,
            "updated_at": datetime.datetime.utcnow().isoformat() + "Z",
            "updated_by": "seed",
        },
    ],
    "markup_pct": 0.15,
    "cut_cost_each": 1.00,
    "chuck_loss_in": 3.5,
    "trim_cut_in": 0.125,
    "gap_in": 0.125,
}


def _jsonbin_configured() -> bool:
    return bool(JSONBIN_API_KEY and JSONBIN_BIN_ID)


def load_prices() -> dict:
    if _jsonbin_configured():
        r = requests.get(
            f"{JSONBIN_BASE}/{JSONBIN_BIN_ID}/latest",
            headers={"X-Master-Key": JSONBIN_API_KEY},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()["record"]
    # local fallback
    if os.path.exists(LOCAL_FALLBACK):
        with open(LOCAL_FALLBACK) as f:
            return json.load(f)
    save_prices(DEFAULT_PRICES)
    return DEFAULT_PRICES


def save_prices(data: dict) -> None:
    if _jsonbin_configured():
        r = requests.put(
            f"{JSONBIN_BASE}/{JSONBIN_BIN_ID}",
            headers={"X-Master-Key": JSONBIN_API_KEY, "Content-Type": "application/json"},
            json=data,
            timeout=10,
        )
        r.raise_for_status()
        return
    with open(LOCAL_FALLBACK, "w") as f:
        json.dump(data, f, indent=2)


def profile_key_for(p: dict):
    return (round(p["width_in"], 3), round(p["height_in"], 3), round(p["wall_in"], 4), False)


def material_cost_map(data: dict) -> dict:
    """profile_key -> price_per_bar, for feeding straight into PriceBook."""
    return {profile_key_for(p): p["price_per_bar"] for p in data["profiles"]}


def stale_profiles(data: dict) -> list:
    """Return profile labels whose price hasn't been touched in
    STALE_AFTER_DAYS days -- surfaced as a warning banner in the UI."""
    now = datetime.datetime.utcnow()
    stale = []
    for p in data["profiles"]:
        try:
            ts = datetime.datetime.fromisoformat(p["updated_at"].replace("Z", ""))
        except Exception:
            stale.append(p["label"])
            continue
        if (now - ts).days > STALE_AFTER_DAYS:
            stale.append(p["label"])
    return stale


def upsert_profile(data: dict, profile: dict, updated_by: str = "") -> dict:
    """Add or update a profile by (width,height,wall). Stamps updated_at now."""
    profile = dict(profile)
    profile["updated_at"] = datetime.datetime.utcnow().isoformat() + "Z"
    profile["updated_by"] = updated_by or "unknown"
    key = profile_key_for(profile)
    replaced = False
    for i, p in enumerate(data["profiles"]):
        if profile_key_for(p) == key:
            data["profiles"][i] = profile
            replaced = True
            break
    if not replaced:
        data["profiles"].append(profile)
    return data


def delete_profile(data: dict, width_in: float, height_in: float, wall_in: float) -> dict:
    key = (round(width_in, 3), round(height_in, 3), round(wall_in, 4), False)
    data["profiles"] = [p for p in data["profiles"] if profile_key_for(p) != key]
    return data
