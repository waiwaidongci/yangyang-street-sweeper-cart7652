from uuid import UUID

from fastapi import APIRouter, Depends

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.garage import CheckInInput, ConfirmInput, PlanInput
from src.services import garage


router = APIRouter(prefix="/runs/{run_id}/garage", tags=["Garage bays"])


@router.get("")
def current(run_id: UUID, _user=Depends(current_user)):
    """Read the stored plan, including any unconfirmed proposed moves."""
    return garage.current(run_id)


@router.post("/plan")
def plan(run_id: UUID, data: PlanInput, user=Depends(require(Role.ANALYST))):
    """Propose bay moves from the unit -> bay mileage matrix.  Does not swap."""
    if not write_allowed(f"garage-plan:{user['id']}", 20):
        raise Problem(429, "plan_limited", "Plan quota reached.")
    return garage.plan(run_id, data)


@router.post("/check-in")
def check_in(run_id: UUID, data: CheckInInput, user=Depends(require(Role.ANALYST))):
    """Record a unit's arrival at a bay; the first confirmation wins."""
    if not write_allowed(f"garage-checkin:{user['id']}", 60):
        raise Problem(429, "checkin_limited", "Check-in quota reached.")
    return garage.check_in(run_id, data)


@router.post("/confirm")
def confirm(
    run_id: UUID,
    data: ConfirmInput,
    user=Depends(require(Role.REVIEWER)),
):
    """Commit a proposed group swap all-or-nothing; retries read the outcome."""
    if not write_allowed(f"garage-confirm:{user['id']}", 30):
        raise Problem(429, "confirm_limited", "Confirmation quota reached.")
    return garage.confirm_swap(run_id, data)
