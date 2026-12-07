"""Recording who did what to a request, and when.

``record`` is called inside the same transaction as the change it describes, so a change is
never saved without its audit event, and an audit event never describes a change that
didn't happen.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session

from prior_auth.correlation import current_correlation_id
from prior_auth.identity import Caller
from prior_auth.models import AuditEvent, PriorAuthRequest


class Action(StrEnum):
    SUBMITTED = "request.submitted"
    CLAIMED = "request.claimed"
    REASSIGNED = "request.reassigned"
    DECIDED = "request.decided"
    # Reading a request's details is recorded too: HIPAA expects us to know who accessed
    # protected health information.
    VIEWED = "request.viewed"


def record(
    session: Session,
    request: PriorAuthRequest,
    caller: Caller,
    action: Action,
    at: datetime,
    **details: Any,
) -> None:
    session.add(
        AuditEvent(
            request_id=request.id,
            actor_id=caller.id,
            actor_role=caller.role,
            action=action.value,
            occurred_at=at,
            correlation_id=current_correlation_id(),
            details=details,
        )
    )
