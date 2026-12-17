"""Decide the planning model from two rolling, pre-origin comparisons, never from the budget outcome."""
from ..portfolio_v2.decay import NAMES
from ..regional_forecast import hindcast

PERSISTENCE = "pci_standard_t"


def choose(windows, configured, pinned=None):
    """A replacement must improve both losses against both controls in each of two windows."""
    if pinned:
        return pinned, "按本轮指定的衰减模型试排，回看仅作对照。"
    if len(windows) < 2 or not all(w["comparison"] for w in windows):
        return configured, "缺少两期同口径实测回看，沿用项目模型。"
    panels = [{r["model"]: r for r in w["comparison"]} for w in windows]
    common = set.intersection(*(set(p) for p in panels))
    if not {configured, PERSISTENCE} <= common:
        return configured, "缺少项目模型或沿用上年对照，无法证明替换有利。"
    better = [k for k in NAMES if k in common and all(
        p[k][score] < min(p[configured][score], p[PERSISTENCE][score])
        for p in panels for score in ("mae", "rmse"))]
    if not better:
        return configured, "没有模型在两期回看中同时降低相对项目模型和沿用上年的两项误差，保留项目模型。"
    # Choose on predictive evidence before the optimizer sees any question of affordability.
    winner = min(better, key=lambda k: tuple(sum(p[k][score] for p in panels) for score in ("mae", "rmse")))
    return winner, "在两期共同样本上，平均绝对误差和均方根误差均低于项目模型及沿用上年，仅本轮换用。"


def audit(manager, meta, route_id=None, decay_model=None):
    configured = meta.parameters.planning.decay_model
    years = [y for y in sorted(meta.years) if y-1 in meta.years and min(meta.years) < y-1][-2:]
    windows = []
    for year in years:
        detail = hindcast(manager, meta, year, configured, compare_models=True, route_id=route_id)
        windows.append(dict(origin=year-1, target_year=year, comparison=detail.get("comparison", []),
                            reason=detail.get("reason"), missing_models=detail.get("missing_models", [])))
    model, reason = choose(windows, configured, decay_model)
    latest = windows[-1]["comparison"] if windows else []
    best = min(latest, key=lambda r: r["mae"], default=None)
    return dict(knowledge_kind="model_prediction", route_id=route_id, configured=configured, pinned=decay_model,
                selected=model, model_name=NAMES[model], reason=reason, windows=windows,
                latest_count=best["count"] if best else 0, lowest_mae=best,
                lowest_rmse=min(latest, key=lambda r: r["rmse"], default=None),
                note="按项目年度截断拟合，仅在所选范围的同口径实测配对上比较。资料当时可用性未知，"
                     "回看用于选择情景，不能据此验证多年精度或养护因果效果。")
