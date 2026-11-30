"""Bay reservation re-planning for 街扫刷盘更换窗口.

A newly approved run re-calibrates each unit's replacement window (see
``algorithm.evaluate``).  A unit only makes a window when the estimated mileage
from the unit to a bay is within that window::

    feasible(unit, bay) := estimated_km(unit, bay) <= window_km(unit)

A unit that can no longer reach the bay on its original ticket misses its *new*
window and stops running, but its original reservation keeps occupying that bay
("原预约仍占车位").  Occupancy is therefore conserved: every bay stays held by
exactly one reservation, so re-planning is a permutation of the units over the
bays their reservations hold.

Rules encoded here:

* Checked-in units keep their original bay untouched ("已进库的车照原单") and
  their bays leave the pool.
* A unit that stays on its own reserved bay is always allowed, even when it
  cannot reach it in time -- it simply stays stopped.
* A unit that *moves* to another bay must be feasible there; a rebooked car has
  to make its window ("改约车辆都要赶上窗口").  Moving to an unreachable bay is
  forbidden, so a group only swaps positions when every member lands inside its
  window ("整组确认才换位").
* Objective, in order: serve the most units, resume the most stopped units
  ("让最多停跑车复跑"), move the fewest units, then minimise total estimated
  unit -> bay mileage ("用各车到各车位的预计里程合排").

This module is pure: it takes plain mappings and returns a plain plan, so the
matching rules are testable without a database.
"""

from scipy.optimize import linear_sum_assignment


CHECKED_IN = "checked_in"


def _leg(legs, unit_id, bay_id):
    """Estimated mileage for one unit to one bay, or ``None`` if unrouted."""
    value = legs.get((unit_id, bay_id))
    return None if value is None else float(value)


def feasible(unit, bay_id, legs):
    leg = _leg(legs, unit["id"], bay_id)
    return leg is not None and leg <= float(unit["window_km"])


def stopped_at_original(unit, legs):
    """True when the unit cannot reach the bay on its original ticket."""
    return not feasible(unit, unit["bay_id"], legs)


def plan(units, legs):
    """Permute non-checked-in units over the bays their reservations hold."""
    locked = [unit for unit in units if unit["state"] == CHECKED_IN]
    movable = [unit for unit in units if unit["state"] != CHECKED_IN]
    locked_bays = {unit["bay_id"] for unit in locked}
    pool = [unit["bay_id"] for unit in movable]
    if len(set(pool)) != len(pool):
        raise ValueError("Each reservation must hold a distinct bay.")
    if not movable:
        return _result(units, [], locked_bays)

    # Lexicographic cost via weights, most-significant first:
    #   1. serve the most units at all ("改约车辆都要赶上窗口");
    #   2. resume the most stopped units ("让最多停跑车复跑");
    #   3. move the fewest units, so a plan is stable when nothing needs to change;
    #   4. minimise total estimated mileage ("用各车到各车位的预计里程合排").
    # Moving onto an unreachable bay is forbidden, so the identity permutation is
    # always available and every rebooked unit makes its window.
    count = len(movable)
    seen = [_leg(legs, unit["id"], bay) for unit in movable for bay in pool]
    ceiling = max((value for value in seen if value is not None), default=0.0) or 1.0
    change_penalty = count * ceiling + 1.0             # one move costs more than all mileage
    resume_bonus = (count + 1) * change_penalty        # > all change penalties together
    served_bonus = (count + 1) * resume_bonus          # > all resume bonuses together
    forbidden = (count + 1) * (served_bonus + resume_bonus)  # > all served bonuses

    matrix = []
    for unit in movable:
        revive = resume_bonus if stopped_at_original(unit, legs) else 0.0
        row = []
        for bay in pool:
            leg = _leg(legs, unit["id"], bay)
            run = leg is not None and leg <= float(unit["window_km"])
            move = leg if bay != unit["bay_id"] else 0.0
            if run:
                # Serve here; reward reviving a stopped unit; charge the move.
                row.append(move - served_bonus - revive + (change_penalty if bay != unit["bay_id"] else 0.0))
            elif bay == unit["bay_id"]:
                # Staying stopped on the reserved bay travels nothing and keeps
                # the identity permutation feasible ("原预约仍占车位").
                row.append(leg or 0.0)
            else:
                row.append(forbidden)
        matrix.append(row)

    rows, columns = linear_sum_assignment(matrix)
    assignments = []
    for row, column in zip(rows, columns):
        unit, bay = movable[row], pool[column]
        assignments.append({
            "unit_id": unit["id"],
            "from_bay": unit["bay_id"],
            "to_bay": bay,
            "estimated_km": round(_leg(legs, unit["id"], bay) or 0.0, 6),
            "baseline_window_km": unit.get("baseline_window_km"),
            "window_km": unit["window_km"],
            "running": feasible(unit, bay, legs),
            "resumed": stopped_at_original(unit, legs) and feasible(unit, bay, legs),
            "changed": bay != unit["bay_id"],
        })
    return _result(units, assignments, locked_bays)


def _result(units, assignments, locked_bays):
    # Every movable unit keeps a bay ("原预约仍占车位"); one that cannot reach the
    # bay it ends up on simply stays stopped and is reported as stopped.
    stopped = [item["unit_id"] for item in assignments if not item["running"]]
    return {
        "assignments": assignments,
        "stopped": stopped,
        "stopped_count": len(stopped),
        "placed_count": sum(1 for item in assignments if item["running"]),
        "resumed_count": sum(1 for item in assignments if item["resumed"]),
        "changed_count": sum(1 for item in assignments if item["changed"]),
        "checked_in": sorted(unit["id"] for unit in units if unit["state"] == CHECKED_IN),
        "locked_bays": sorted(locked_bays),
    }


def confirm(members, checked_in_ids):
    """A group swaps bays only when the whole group can still confirm.

    ``members`` carry ``unit_id``, the ``from_bay`` currently held, the
    ``to_bay`` proposed, ``estimated_km`` to that bay and the unit's
    ``window_km``.  A unit that already confirmed arrival keeps its original
    ticket ("已进库的车照原单"), which blocks the whole group.  Besides the
    check-in race:

    * every *moving* member must still make its window
      ("改约车辆都要赶上窗口");
    * the group must be *closed* -- the bays the members leave are exactly the
      bays they take -- so no confirmed swap can double-book or strand a bay
      ("整组确认才换位").
    """
    blocked = sorted({member["unit_id"] for member in members} & set(checked_in_ids))
    if blocked:
        return {"applied": False, "basis": "member_checked_in", "blocked": blocked}
    late = sorted(member["unit_id"] for member in members
                  if member["to_bay"] != member["from_bay"]
                  and float(member["estimated_km"]) > float(member["window_km"]))
    if late:
        return {"applied": False, "basis": "window_missed", "blocked": late}
    leaving = sorted(member["from_bay"] for member in members)
    taking = sorted(member["to_bay"] for member in members)
    if leaving != taking:
        open_members = sorted(member["unit_id"] for member in members
                              if member["to_bay"] not in leaving)
        return {"applied": False, "basis": "group_not_closed", "blocked": open_members}
    return {"applied": True, "basis": "group_confirmed", "blocked": []}


def checkin(existing, unit_id, bay_id):
    """First confirmation wins; a repeated retry does not occupy twice.

    ``existing`` is the unit's current reservation row (or ``None``).  A unit
    that already checked in keeps its original arrival, so a retry cannot
    re-book it ("重试不重复占位").  A competing bay while a check-in is in flight
    is refused: the earlier confirmation is authoritative ("以先确认为准").
    """
    if existing is not None and existing.get("state") == CHECKED_IN:
        if existing.get("bay_id") != bay_id:
            return {"outcome": "conflict", "bay_id": existing["bay_id"],
                    "basis": "already_checked_in_elsewhere"}
        return {"outcome": "existing", "bay_id": existing["bay_id"], "basis": "already_checked_in"}
    if existing is not None and existing.get("bay_id") != bay_id:
        return {"outcome": "conflict", "bay_id": existing["bay_id"],
                "basis": "reservation_holds_other_bay"}
    return {"outcome": "apply", "bay_id": bay_id, "basis": "first_confirmation"}


def basis(move):
    """Read-back record: old/new window and the mileage that justifies the swap."""
    return {
        "unit_id": move["unit_id"],
        "old_window_km": move.get("baseline_window_km"),
        "new_window_km": move["window_km"],
        "from_bay": move["from_bay"],
        "to_bay": move["to_bay"],
        "estimated_km": move["estimated_km"],
        "running": move.get("running", False),
        "resumed": move.get("resumed", False),
    }
