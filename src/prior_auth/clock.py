from datetime import UTC, datetime
from typing import Annotated, Protocol

from fastapi import Depends, Request


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def get_clock(request: Request) -> Clock:
    # Kept on the app so tests can pin "now" by giving the app a fixed clock.
    return request.app.state.clock


ClockDep = Annotated[Clock, Depends(get_clock)]
