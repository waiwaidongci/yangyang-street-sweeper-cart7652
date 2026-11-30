CREATE TABLE garage_bays (
    id text PRIMARY KEY,
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE garage_reservations (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    unit_id text NOT NULL,
    -- The bay this reservation currently holds.  Occupancy is conserved: a
    -- stopped unit still holds its bay ("原预约仍占车位") and a checked-in unit
    -- keeps its original bay ("已进库的车照原单"), so every row holds a distinct
    -- bay.  The unique constraint is deferrable so a group swap can commit as a
    -- single closed permutation without tripping mid-update.
    bay_id text NOT NULL REFERENCES garage_bays(id),
    state text NOT NULL DEFAULT 'reserved'
        CHECK (state IN ('reserved','suspended','checked_in','rebooked')),
    -- The window this unit was first released under, kept so a plan can show the
    -- old value next to the freshly calibrated one.
    baseline_window_km double precision NOT NULL CHECK (baseline_window_km >= 0),
    window_km double precision NOT NULL CHECK (window_km >= 0),
    estimated_km double precision CHECK (estimated_km IS NULL OR estimated_km >= 0),
    -- A computed but unconfirmed move: where the plan wants to send this unit.
    proposed_bay_id text REFERENCES garage_bays(id),
    proposed_estimated_km double precision CHECK (proposed_estimated_km IS NULL OR proposed_estimated_km >= 0),
    resumed boolean NOT NULL DEFAULT false,
    checked_in_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, unit_id),
    CONSTRAINT garage_bay_once UNIQUE (run_id, bay_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE garage_rebookings (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    request_key text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('applied','blocked')),
    basis text NOT NULL,
    -- Read-back payload: per-unit old/new window, from/to bay, mileage evidence.
    moves jsonb NOT NULL DEFAULT '[]'::jsonb,
    blocked_units jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, request_key)
);

CREATE INDEX garage_rebookings_recent ON garage_rebookings (run_id, created_at DESC);
