"""Per-stall standby probabilities from a venue's past market records.

A single Probit model is fitted once on the venue history plus every stall that
has already confirmed, then used to score all still-pending stalls together.
Re-fitting after each confirmation is what makes a confirmed stall shift the
estimates of the stalls that remain ("重估余摊"): the new labelled row changes the
shared coefficients, so the whole pending set is re-scored rather than patched
stall by stall.
"""
import numpy as np

from src.domain.algorithm import fit_probabilities
from src.domain.numeric import matrix, number


FEATURES = ("confirmation_age_days", "past_occupancy", "unload_minutes")
LABEL = "needs_standby"
MIN_LABELLED = 12


def _labelled(history):
    return [row for row in history if int(row.get("observed", 1)) == 1]


def _stall_row(stall):
    return {
        "confirmation_age_days": stall["confirmation_age_days"],
        "past_occupancy": stall["past_occupancy"],
        "unload_minutes": stall["unload_minutes"],
    }


def predict(history, pending):
    """Return {stall id: probability} for pending stalls, fitted on history.

    ``history`` rows need the three features plus ``needs_standby``. Rows flagged
    ``observed == 0`` are ignored. ``pending`` rows need the three features only.
    """
    if not pending:
        return {}
    labelled = _labelled(history)
    if len(labelled) < MIN_LABELLED:
        raise ValueError(
            f"At least {MIN_LABELLED} completed same-venue records are required "
            "before standby probabilities can be estimated."
        )
    labels = np.array([int(row[LABEL]) for row in labelled], dtype=float)
    if labels.min() == labels.max():
        raise ValueError("Same-venue history must include both standby outcomes.")

    rows = list(labelled) + [_stall_row(stall) for stall in pending]
    features = matrix(rows, FEATURES)
    history_index = np.arange(len(labelled))
    pending_index = np.arange(len(labelled), len(rows))
    target = np.concatenate([labels, np.zeros(len(pending), dtype=float)])
    try:
        predictions, _ = fit_probabilities(features, target, history_index, pending_index)
        values = [float(value) for value in predictions]
    except Exception:
        # A degenerate fit should not stall the shift; fall back to the base rate.
        values = [float(labels.mean())] * len(pending)
    return {stall["id"]: number(value) for stall, value in zip(pending, values)}
