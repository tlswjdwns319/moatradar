"""Read-only experimental decision-quality rubric. Never authorizes orders."""
from datetime import datetime
from math import isfinite

VERSION = "dq-shadow-v1"
RUBRIC = {
    "thesis": {"causal_thesis": 8, "horizon": 4, "falsifier": 8},
    "alternatives": {"alternative_asset": 8, "cash_comparison": 6, "relative_expected_return": 6},
    "scenarios": {"upside": 6, "base": 6, "downside": 8},
    "risk": {"sizing": 6, "portfolio_exposure": 5, "costs": 4},
    "exit": {"exit_trigger": 6, "review_date": 4, "post_exit_alternative": 5},
    "bias": {"anchoring": 3, "loss_aversion": 3, "chasing": 2, "turnover": 2},
}
WEIGHTS = {k: v for group in RUBRIC.values() for k, v in group.items()}
ACTIONS = {"buy", "add", "hold", "trim", "sell", "pass"}

def _time(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.utcoffset() is not None else None
    except (ValueError, TypeError, AttributeError):
        return None

def evaluate(record, evidence):
    """Evidence maps source ID to fetched_at timestamp; unknown never earns points.

    A human/AI review supplies criterion judgments, not numeric scores.
    Code verifies provenance and sums fixed weights, not truth of narrative.
    Output remains shadow even with a perfect score.
    """
    errors = []
    if not isinstance(record, dict) or not isinstance(evidence, dict):
        return {"version": VERSION, "mode": "shadow", "score": None,
                "coverage": 0, "errors": ["invalid input"], "authorizes_order": False}
    at = _time(record.get("observed_at"))
    if at is None:
        errors.append("invalid observed_at")
    if record.get("action") not in ACTIONS:
        errors.append("invalid action")
    if record.get("author") not in ("gpt", "claude"):
        errors.append("invalid author")
    checks = record.get("checks", {})
    if not isinstance(checks, dict):
        checks = {}
        errors.append("invalid checks")
    if set(checks) - set(WEIGHTS):
        errors.append("unknown criterion")
    result = {}
    earned = coverage = 0
    for key, weight in WEIGHTS.items():
        item = checks.get(key)
        state = "unknown"
        if isinstance(item, dict):
            status = item.get("status")
            rationale = item.get("rationale")
            ids = item.get("source_ids")
            valid = (at is not None and isinstance(rationale, str)
                     and len(rationale.strip()) >= 20 and isinstance(ids, list)
                     and bool(ids))
            if valid:
                for sid in ids:
                    stamp = _time(evidence.get(sid)) if isinstance(sid, str) else None
                    if stamp is None or stamp > at:
                        valid = False
                        break
            if valid and status in ("pass", "fail"):
                state = status
            elif status not in (None, "unknown"):
                errors.append("unverified criterion: " + key)
        if state != "unknown":
            coverage += weight
        if state == "pass":
            earned += weight
        result[key] = {"status": state, "weight": weight}
    return {"version": VERSION, "mode": "shadow", "score": earned if coverage == 100 and not errors else None,
            "verified_points": earned, "coverage": coverage,
            "possible_range": [earned, earned + 100 - coverage],
            "criteria": result, "errors": errors, "authorizes_order": False}
