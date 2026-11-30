"""Estimate a conservative workshop window for brush-disc maintenance."""

import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeRegressor

from src.domain.numeric import matrix, number


CHANNELS = ("grit_pct", "contact_kpa", "cobbled_pct")


def weighted_shortfall(actual, forecast, cost):
    return float(np.average(np.maximum(forecast - actual, 0), weights=cost))


def leaf_deductions(overrun, nodes):
    """Per-leaf overestimate deduction, falling back to the global value.

    A brush swapped out early only proves a lower bound on its service life, so
    the recorded remaining mileage can understate the true life and the tree's
    overestimate is an upper bound on the real overrun.  We take that overrun's
    80th percentile within each leaf of the approved tree; leaves that saw no
    held-out ticket keep the original global deduction.
    """
    return {
        int(node): max(float(np.quantile(overrun[nodes == node], 0.8)), 0.0)
        for node in np.unique(nodes)
    }


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["id"])
    feature = matrix(rows, CHANNELS)
    remaining = matrix(rows, ["remaining_km"]).ravel()
    cost = matrix(rows, ["service_cost"]).ravel()
    history = np.array([index for index, row in enumerate(rows) if row["observed"]], dtype=int)
    candidates = [index for index, row in enumerate(rows) if not row["observed"]]
    if len(history) < 28:
        raise ValueError("At least 28 completed brush-life tickets are required.")

    training, validation = train_test_split(history, test_size=0.25, random_state=61)
    fit, calibration = train_test_split(training, test_size=0.23, random_state=26)
    tree = DecisionTreeRegressor(max_depth=params.tree_depth, min_samples_leaf=5, random_state=61)
    tree.fit(feature[fit], remaining[fit], sample_weight=cost[fit])
    holdout = tree.predict(feature[validation])
    # A one-sided deduction estimated from the actual overrun tail.  The global
    # value here is also the fallback for leaves without held-out samples.
    buffer_km = max(float(np.quantile(tree.predict(feature[calibration]) - remaining[calibration], 0.8)), 0.0)
    # Refine the deduction per leaf of the approved tree: early-replaced brushes
    # make the recorded mileage a lower bound, so each leaf keeps the 80th
    # percentile of its own held-out overestimate and unseen leaves fall back.
    calibration_nodes = tree.apply(feature[calibration])
    calibration_overrun = tree.predict(feature[calibration]) - remaining[calibration]
    deductions = leaf_deductions(calibration_overrun, calibration_nodes)
    validation_deduction = np.array([deductions.get(int(node), buffer_km) for node in tree.apply(feature[validation])])
    booked = np.maximum(holdout - validation_deduction, 0)
    output_indices = validation
    fitted_indices = fit
    if candidates:
        output_indices = np.asarray(candidates, dtype=int)

    estimates = tree.predict(feature[output_indices])
    nodes = tree.apply(feature[output_indices])
    leaf_support = {int(node): int(count) for node, count in
                    zip(*np.unique(tree.apply(feature[fitted_indices]), return_counts=True))}
    records = []
    for index, estimate, node in zip(output_indices, estimates, nodes):
        deduction = deductions.get(int(node), buffer_km)
        conservative = max(0.0, estimate - deduction)
        records.append({
            "id": rows[index]["id"], "replacement_window_km": number(conservative),
            "estimated_remaining_km": number(estimate), "matching_history_count": leaf_support[node],
            "service_cost": number(cost[index]), "reserve_bay": bool(conservative <= 420),
            "review": bool((conservative <= 420 and cost[index] >= 4) or leaf_support[node] <= 7),
        })

    return {
        "metrics": {
            "weighted_holdout_mae": number(np.average(np.abs(holdout - remaining[validation]), weights=cost[validation])),
            "weighted_overshoot_before_buffer": number(weighted_shortfall(remaining[validation], holdout, cost[validation])),
            "weighted_overshoot_after_buffer": number(weighted_shortfall(remaining[validation], booked, cost[validation])),
        },
        "diagnostics": {"holdout_count": len(validation), "calibration_count": len(calibration), "release_source": "pending" if candidates else "holdout",
                        "buffer_km": number(buffer_km), "tree_leaves": int(tree.get_n_leaves()),
                        "calibrated_leaves": len(deductions),
                        "fallback_leaves": int(tree.get_n_leaves()) - len(deductions),
                        "split_importance": dict(zip(CHANNELS, map(number, tree.feature_importances_)))},
        "records": records,
    }
