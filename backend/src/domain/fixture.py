"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    age = rng.uniform(0, 29)
    occupancy = rng.uniform(0.1, 1)
    unloading = rng.uniform(15, 90)
    latent = (age - 13) / 5 + (0.6 - occupancy) * 4 + (unloading - 50) / 25
    required = int(latent + rng.normal(0, 0.7) > 0)
    observed = int(i % 6 != 0)
    return {"confirmation_age_days": age, "past_occupancy": occupancy, "unload_minutes": unloading,
            "needs_standby": required if observed else 0, "observed": observed}


def sample_rows():
    rng = np.random.default_rng(760)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"craft-fair-{i + 1:03d}", **values})
    return rows


MARKET_DAY_NAME = "craft-market-s14-day1"
MARKET_ZONES = ("east", "west")


def market_day():
    """A deterministic pre-market schedule with unconfirmed stalls and shifts.

    Sized so the optimised plan clears the 90% gate while relocating a few
    not-yet-started shifts, which makes the demo show both outcomes.
    """
    rng = np.random.default_rng(114)
    stalls = []
    for i in range(16):
        zone = MARKET_ZONES[i % 2]
        stalls.append({
            "id": f"stand-{i + 1:02d}",
            "zone": zone,
            "unload_start": int(rng.integers(0, 5)) * 15,
            "unload_minutes": int(rng.integers(2, 6)) * 10,
            "confirmation_age_days": round(float(rng.uniform(0, 30)), 2),
            "past_occupancy": round(float(rng.uniform(0.1, 1.0)), 2),
        })
    shifts = []
    for i in range(3):
        shifts.append({"id": f"crew-e{i + 1:02d}", "zone": "east", "start": 0, "end": 180})
        shifts.append({"id": f"crew-w{i + 1:02d}", "zone": "west", "start": 0, "end": 180})
    for i in range(3):
        shifts.append({"id": f"crew-e{i + 4:02d}", "zone": "east", "start": 60, "end": 240})
        shifts.append({"id": f"crew-w{i + 4:02d}", "zone": "west", "start": 60, "end": 240})
    return {
        "name": MARKET_DAY_NAME,
        "zones": list(MARKET_ZONES),
        "history": [row for row in sample_rows() if row["observed"]],
        "stalls": stalls,
        "shifts": shifts,
        "parameters": {"sample_draws": 8192, "sample_seed": 760},
    }
