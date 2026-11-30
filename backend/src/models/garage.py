"""Persistence for garage bays, reservations and rebooking audit rows.

Occupancy is conserved: every reservation row keeps a distinct ``bay_id`` for a
run, enforced by a deferred unique constraint so a group swap commits as one
closed permutation.  ``plan`` writes only *proposals* (``proposed_bay_id``); a
confirmed rebooking applies them to ``bay_id`` in a single transaction.
"""

from uuid import uuid4

from psycopg.types.json import Jsonb


RESERVATION = ("id, run_id, unit_id, bay_id, state, baseline_window_km, window_km, "
               "estimated_km, proposed_bay_id, proposed_estimated_km, resumed, "
               "checked_in_at, updated_at")
MOVE = ("id, run_id, request_key, outcome, basis, moves, blocked_units, created_at")


def ensure_bays(conn, bay_ids):
    for bay_id in sorted(set(bay_ids)):
        conn.execute(
            "INSERT INTO garage_bays(id) VALUES (%s) ON CONFLICT(id) DO NOTHING", (bay_id,),
        )


def reservations(conn, run_id, lock=False):
    statement = f"SELECT {RESERVATION} FROM garage_reservations WHERE run_id=%s ORDER BY unit_id"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (run_id,)).fetchall()


def upsert(conn, run_id, unit_id, bay_id, state, baseline_window_km, window_km,
           estimated_km, proposed_bay_id=None, proposed_estimated_km=None, resumed=False):
    """Create or refresh a reservation, preserving the original baseline."""
    conn.execute(
        """INSERT INTO garage_reservations
            (id, run_id, unit_id, bay_id, state, baseline_window_km, window_km,
             estimated_km, proposed_bay_id, proposed_estimated_km, resumed)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (run_id, unit_id) DO UPDATE SET
            state=EXCLUDED.state, window_km=EXCLUDED.window_km,
            estimated_km=EXCLUDED.estimated_km,
            proposed_bay_id=EXCLUDED.proposed_bay_id,
            proposed_estimated_km=EXCLUDED.proposed_estimated_km,
            resumed=EXCLUDED.resumed, updated_at=now()""",
        (uuid4(), run_id, unit_id, bay_id, state, baseline_window_km, window_km,
         estimated_km, proposed_bay_id, proposed_estimated_km, resumed),
    )


def propose_plan(conn, run_id, units, plan):
    """Record each unit's proposed bay and mileage without moving any bay yet."""
    moves = {item["unit_id"]: item for item in plan["assignments"]}
    for unit in units:
        if unit["state"] == "checked_in":
            continue  # locked in; the original ticket stands
        move = moves.get(unit["id"])
        proposed_bay = move["to_bay"] if move else unit["bay_id"]
        proposed_km = move["estimated_km"] if move else None
        running = bool(move and move["running"])
        resumed = bool(move and move["resumed"])
        upsert(conn, run_id, unit["id"], unit["bay_id"],
               "reserved" if running else "suspended",
               unit["baseline_window_km"], unit["window_km"],
               unit.get("estimated_km"), proposed_bay, proposed_km, resumed)


def mark_checked_in(conn, run_id, unit_id, bay_id):
    return conn.execute(
        """UPDATE garage_reservations
           SET state='checked_in', bay_id=%s, proposed_bay_id=NULL,
               proposed_estimated_km=NULL, checked_in_at=now(), updated_at=now()
           WHERE run_id=%s AND unit_id=%s AND state IN ('reserved','suspended')
           RETURNING {cols}""".format(cols=RESERVATION),
        (bay_id, run_id, unit_id),
    ).fetchone()


def apply_swap(conn, run_id, moves):
    """Commit confirmed moves; the deferred unique constraint checks the closure.

    A unit that stays on its own bay keeps its current state; a unit that moves
    lands in ``rebooked`` (running) or stays ``suspended`` (if it could not make
    its window, which the closure guard already rejects for real moves).
    """
    for move in moves:
        if move["to_bay"] == move["from_bay"]:
            continue  # not actually moving
        state = "rebooked" if move["running"] else "suspended"
        conn.execute(
            """UPDATE garage_reservations
               SET bay_id=%s, state=%s, estimated_km=%s,
                   proposed_bay_id=NULL, proposed_estimated_km=NULL, updated_at=now()
               WHERE run_id=%s AND unit_id=%s""",
            (move["to_bay"], state, move["estimated_km"], run_id, move["unit_id"]),
        )


def rebooking(conn, run_id, request_key):
    return conn.execute(
        f"SELECT {MOVE} FROM garage_rebookings WHERE run_id=%s AND request_key=%s",
        (run_id, request_key),
    ).fetchone()


def record_rebooking(conn, run_id, request_key, outcome, basis_value, moves, blocked):
    return conn.execute(
        """INSERT INTO garage_rebookings(id, run_id, request_key, outcome, basis, moves, blocked_units)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (run_id, request_key) DO NOTHING
        RETURNING {cols}""".format(cols=MOVE),
        (uuid4(), run_id, request_key, outcome, basis_value, Jsonb(moves), Jsonb(blocked)),
    ).fetchone()
