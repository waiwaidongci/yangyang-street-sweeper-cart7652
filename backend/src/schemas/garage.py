from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class Leg(BaseModel):
    """Estimated mileage from one unit to one bay."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    unit_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    bay_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    estimated_km: float = Field(ge=0, le=100_000)


class WindowUpdate(BaseModel):
    """A recalibrated window for one released unit."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    unit_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    window_km: float = Field(ge=0, le=900)


class Holding(BaseModel):
    """The bay a unit currently holds on its original ticket."""
    model_config = ConfigDict(extra="forbid", strict=True)
    unit_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    bay_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    legs: list[Leg] = Field(min_length=1, max_length=20000)
    holdings: list[Holding] = Field(default_factory=list, max_length=5000)
    windows: list[WindowUpdate] = Field(default_factory=list, max_length=5000)


class Move(BaseModel):
    unit_id: str
    from_bay: str
    to_bay: str
    estimated_km: float
    window_km: float
    baseline_window_km: float | None = None
    running: bool
    resumed: bool
    changed: bool


class PlanView(BaseModel):
    run_id: str
    dataset_sha256: str | None = None
    assignments: list[Move]
    stopped: list[str]
    stopped_count: int
    placed_count: int
    resumed_count: int
    changed_count: int
    checked_in: list[str]
    locked_bays: list[str]


class CheckInInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    bay_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class ConfirmInput(BaseModel):
    """Confirm a proposed group swap; all-or-nothing."""
    model_config = ConfigDict(extra="forbid")
    request_key: Annotated[str, Field(min_length=1, max_length=96)]
    unit_ids: list[str] = Field(min_length=1, max_length=5000)


class RebookingView(BaseModel):
    run_id: str
    request_key: str
    outcome: str
    basis: str
    moves: list[dict]
    blocked_units: list[str]
    created_at: datetime
