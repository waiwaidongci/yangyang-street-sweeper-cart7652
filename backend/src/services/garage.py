"""Garage bay re-planning over an approved run's released windows.

Windows come from the approved release (``exports.publication``); the unit -> bay
mileage matrix comes from the caller because it is depot routing data, not model
output.  A request may override individual windows with freshly recalibrated
values from a newer approved run; a unit that can no longer reach its reserved
bay then stops but keeps holding the bay.

``plan`` only proposes moves (``proposed_bay_id``); ``confirm_swap`` applies a
whole closed group atomically, so a bay is never double-held between proposals.
``check_in`` is the concurrent arrival path: first confirmation wins and a
checked-in unit keeps its original ticket.
"""

from src.database import pool
from src.domain import garage
from src.errors import Problem
from src.models import garage as store
from src.services import exports


def _released_windows(run_id):
    release = exports.publication(run_id)
    windows = {row["id"]: float(row[exports.PRIMARY_OUTPUT])
               for row in release["artifact"]["records"]}
    return windows, release["dataset_sha256"]


def _units(run_id, data, existing):
    windows, checksum = _released_windows(run_id)
    overrides = {update.unit_id: update.window_km for update in data.windows}
    unknown = sorted(set(overrides) - set(windows))
    if unknown:
        raise Problem(422, "unknown_unit", f"Windows given for unreleased units: {', '.join(unknown)}")
    holdings = {hold.unit_id: hold.bay_id for hold in data.holdings}
    by_unit = {row["unit_id"]: row for row in existing}
    legs = {(leg.unit_id, leg.bay_id): leg.estimated_km for leg in data.legs}
    units = []
    for unit_id in sorted(set(windows) | set(by_unit) | set(holdings)):
        row = by_unit.get(unit_id)
        if row is not None:
            bay_id, state = row["bay_id"], row["state"]
            baseline = row["baseline_window_km"]
            window = overrides.get(unit_id, row["window_km"])
        else:
            # A first plan needs the bay the unit already holds; the legs matrix
            # says how far it is from a bay, not which bay its ticket is on.
            if unit_id not in holdings:
                raise Problem(422, "unit_without_bay",
                              f"Unit {unit_id} has no reservation and no held bay.")
            if unit_id not in windows:
                raise Problem(422, "unit_without_window",
                              f"Unit {unit_id} has no released window.")
            bay_id, state = holdings[unit_id], "reserved"
            baseline = windows[unit_id]
            window = overrides.get(unit_id, windows[unit_id])
        units.append({"id": unit_id, "bay_id": bay_id, "window_km": window,
                      "baseline_window_km": baseline, "state": state,
                      "estimated_km": row["estimated_km"] if row else None})
    if not units:
        raise Problem(422, "no_units", "No released units are available to plan.")
    if len({unit["bay_id"] for unit in units}) != len(units):
        raise Problem(422, "bay_double_held", "Two reservations cannot hold the same bay.")
    return units, legs, checksum


def plan(run_id, data):
    with pool.connection() as conn:
        existing = store.reservations(conn, run_id, lock=True)
        units, legs, _ = _units(run_id, data, existing)
        store.ensure_bays(conn, {unit["bay_id"] for unit in units}
                          | {leg.bay_id for leg in data.legs})
        result = garage.plan(units, legs)
        store.propose_plan(conn, run_id, units, result)
    return _plan_view(run_id, result)


def _plan_view(run_id, result):
    return {"run_id": str(run_id), "assignments": result["assignments"],
            "stopped": result["stopped"], "stopped_count": result["stopped_count"],
            "placed_count": result["placed_count"], "resumed_count": result["resumed_count"],
            "changed_count": result["changed_count"], "checked_in": result["checked_in"],
            "locked_bays": result["locked_bays"]}


def current(run_id):
    with pool.connection() as conn:
        rows = store.reservations(conn, run_id)
    if not rows:
        raise Problem(404, "plan_missing", "This run has no garage plan yet.")
    assignments = [{
        "unit_id": row["unit_id"], "from_bay": row["bay_id"],
        "to_bay": row["proposed_bay_id"] or row["bay_id"],
        "estimated_km": (row["proposed_estimated_km"] if row["proposed_estimated_km"] is not None
                         else row["estimated_km"]) or 0.0,
        "window_km": row["window_km"], "baseline_window_km": row["baseline_window_km"],
        "running": row["state"] != "suspended", "resumed": row["resumed"],
        "changed": (row["proposed_bay_id"] or row["bay_id"]) != row["bay_id"],
    } for row in rows]
    return {"run_id": str(run_id), "assignments": assignments,
            "stopped": [a["unit_id"] for a in assignments if not a["running"]],
            "stopped_count": sum(1 for a in assignments if not a["running"]),
            "placed_count": sum(1 for a in assignments if a["running"]),
            "resumed_count": sum(1 for a in assignments if a["resumed"]),
            "changed_count": sum(1 for a in assignments if a["changed"]),
            "checked_in": sorted(row["unit_id"] for row in rows if row["state"] == garage.CHECKED_IN),
            "locked_bays": sorted(row["bay_id"] for row in rows if row["state"] == garage.CHECKED_IN)}


def check_in(run_id, data):
    """Record first arrival at a bay; a retry never occupies a second bay."""
    with pool.connection() as conn:
        rows = store.reservations(conn, run_id, lock=True)
        row = next((item for item in rows if item["unit_id"] == data.unit_id), None)
        if row is None:
            raise Problem(404, "reservation_missing", "No reservation for that unit on this run.")
        decision = garage.checkin(row, data.unit_id, data.bay_id)
        if decision["outcome"] == "conflict":
            raise Problem(409, "check_in_conflict",
                          "The unit is already committed to a different bay.")
        if decision["outcome"] == "apply":
            store.mark_checked_in(conn, run_id, data.unit_id, data.bay_id)
    return {"unit_id": data.unit_id, "bay_id": decision["bay_id"], "basis": decision["basis"]}


def confirm_swap(run_id, data):
    """Apply a proposed group swap all-or-nothing; idempotent by request key."""
    with pool.connection() as conn:
        previous = store.rebooking(conn, run_id, data.request_key)
        if previous is not None:
            return previous  # retry reads back the recorded outcome, no re-booking
        rows = store.reservations(conn, run_id, lock=True)
        by_unit = {row["unit_id"]: row for row in rows}
        unknown = sorted(set(data.unit_ids) - set(by_unit))
        if unknown:
            raise Problem(404, "reservation_missing", f"No reservation for: {', '.join(unknown)}")
        checked_in = {row["unit_id"] for row in rows if row["state"] == garage.CHECKED_IN}
        members = [_member(by_unit[unit]) for unit in data.unit_ids]
        decision = garage.confirm(members, checked_in)
        moves = [garage.basis(member) for member in members] if decision["applied"] else []
        stored = store.record_rebooking(
            conn, run_id, data.request_key,
            "applied" if decision["applied"] else "blocked", decision["basis"],
            moves, decision["blocked"],
        )
        if stored is None:  # another request with this key won the insert race
            return store.rebooking(conn, run_id, data.request_key)
        if decision["applied"]:
            store.apply_swap(conn, run_id, members)
        return stored


def _member(row):
    """A proposed closed move: leave the held bay for the proposed one."""
    return {"unit_id": row["unit_id"], "from_bay": row["bay_id"],
            "to_bay": row["proposed_bay_id"] or row["bay_id"],
            "estimated_km": (row["proposed_estimated_km"] if row["proposed_estimated_km"] is not None
                             else row["estimated_km"]) or 0.0,
            "baseline_window_km": row["baseline_window_km"], "window_km": row["window_km"],
            "running": row["state"] != "suspended", "resumed": row["resumed"]}
