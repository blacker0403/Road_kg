"""H3 economic comparisons. Monetary inputs are yuan at one common price date."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .tools import Rejected

INDICES = {"pci", "rqi", "sri", "rdi"}


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise Rejected("invalid_number")
    try:
        value = Decimal(str(value))
    except InvalidOperation:
        raise Rejected("invalid_number") from None
    if not value.is_finite():
        raise Rejected("invalid_number")
    return value


def amount(value):
    value = number(value)
    if value < 0:
        raise Rejected("negative_amount")
    return value


def yuan(value):
    return str(number(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def weights(values):
    result = {k: amount(v) for k, v in values.items()}
    if sum(result.values()) != 1:
        raise Rejected("invalid_weights")
    return result


def _series(series, years):
    if not isinstance(series, (list, tuple)) or len(series) != years + 1:
        raise Rejected("incomplete_time_series")
    return list(map(amount, series))


def _area(scores, years):
    values = _series(scores, years)
    if max(values) > 100:
        raise Rejected("invalid_condition_score")
    # Linear interpolation between annual observations, including both endpoints.
    return sum((a + b) / 2 for a, b in zip(values, values[1:]))


def _benefit(response, years, evidence_mode):
    if (not response or response.get("kind") != "paired_response" or not response.get("evidence")
            or response.get("review_status") != evidence_mode):
        return None, "paired_response_required"
    if any(not response.get(k) or set(response[k]) != INDICES for k in ("baseline", "treated", "weights")):
        return None, "four_matched_curves_and_weights_required"
    w = weights(response["weights"])
    parts = {}
    for k in sorted(INDICES):
        base = _area(response["baseline"][k], years)
        if not base:
            return None, "zero_baseline_area"
        gain = _area(response["treated"][k], years) - base
        parts[k] = dict(baseline_area=base, gain_area=gain, standardized=gain/base, weight=w[k])
    return parts, None


def evaluate(cost=None, response=None):
    """5421 C.2 and 5142-01 A. Missing data block only the affected outputs."""
    result = dict(pvc_yuan=None, euac_yuan=None, pbi_benefit=None, bcr_per_yuan_year=None, gaps=[])
    required = ("evidence", "price_basis", "years", "discount", "initial", "rebuild", "maintenance",
                "last_life", "detour_differs")
    if (not cost or any(cost.get(k) in (None, "") for k in required) or cost.get("comparable") is not True
            or cost.get("review_status") not in ("approved", "synthetic")):
        result["gaps"].append("comparable_life_cycle_cost_required")
        if not response or response.get("kind") != "paired_response":
            result["gaps"].append("paired_response_required")
        return result
    n = cost["years"]
    if type(n) is not int or n < 1 or type(cost["detour_differs"]) is not bool:
        raise Rejected("invalid_analysis_basis")
    rate, initial, life = map(amount, (cost["discount"], cost["initial"], cost["last_life"]))
    rebuild, maintenance = (_series(cost[k], n) for k in ("rebuild", "maintenance"))
    if rebuild[0]:
        raise Rejected("initial_work_counted_twice")
    if cost.get("users") is None:
        if cost["detour_differs"] or not cost.get("omission_basis"):
            result["gaps"].append("user_cost_required")
            return result
        users = [0] * (n+1)
    else:
        users = _series(cost["users"], n)
    last = max((i for i, v in enumerate(rebuild) if v), default=0)
    if life <= 0 or n-last > life:
        raise Rejected("residual_life_unverified")
    residual = (1 - Decimal(n-last)/life) * (rebuild[last] if last else initial)
    pw = initial + sum((r + m + u)/(1+rate)**t
                       for t, (r, m, u) in enumerate(zip(rebuild, maintenance, users)))
    pvc = pw - residual/(1+rate)**n
    recovery = rate/(1-(1+rate)**-n) if rate else Decimal(1)/n
    euac = pvc * recovery
    result.update(pw_yuan=yuan(pw), residual_yuan=yuan(residual), pvc_yuan=yuan(pvc),
                  euac_yuan=yuan(euac), price_basis=cost["price_basis"], years=n,
                  cost_evidence=cost["evidence"], user_cost_included=cost.get("users") is not None)
    result["evidence_mode"] = cost["review_status"]
    parts, gap = _benefit(response, n, cost["review_status"])
    if gap:
        result["gaps"].append(gap)
    else:
        pbi = sum(p["standardized"] * p["weight"] for p in parts.values())
        result.update(pbi_benefit=str(pbi), response_evidence=response["evidence"],
                      components={k: {name: str(v) for name, v in p.items()} for k, p in parts.items()})
        if euac > 0:
            result["bcr_per_yuan_year"] = str(pbi/euac)
        else:
            result["gaps"].append("positive_euac_required")
    return result


def compare_life(options):
    """One need, one base date, one discount convention and one untreated path."""
    if not options:
        raise Rejected("incomparable_schemes")
    first = next(iter(options.values()))
    for opt in options.values():
        if (any(opt["cost"].get(k) != first["cost"].get(k)
                for k in ("price_basis", "years", "discount", "detour_differs", "review_status"))
                or (opt["cost"].get("users") is None) != (first["cost"].get("users") is None)
                or any((opt.get("response") or {}).get(k) != (first.get("response") or {}).get(k)
                       for k in ("baseline", "weights"))):
            raise Rejected("incomparable_schemes")
    return {key: evaluate(**opt) for key, opt in options.items()}
