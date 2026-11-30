from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ReservationState(StrEnum):
    # A car/brush pair holding a bay slot on its original ticket.
    RESERVED = "reserved"
    # Temporarily off the road because it cannot reach its new window.
    SUSPENDED = "suspended"
    # The unit physically entered its bay; it keeps the original ticket.
    CHECKED_IN = "checked_in"
    # A confirmed group re-draft moved the unit to its new bay.
    REBOOKED = "rebooked"

