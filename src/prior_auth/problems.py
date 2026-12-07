from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Problem:
    """One thing wrong with what a caller sent, phrased so they can fix it.

    ``field`` points at the offending input, e.g. ``procedures[1].units`` (0-based indexes).
    ``code`` is stable and meant for programs; ``message`` is meant for people.
    """

    field: str
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)
