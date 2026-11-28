from dataclasses import dataclass

from service import integer


def validate_regular_limit(seconds):
    return integer(seconds, minimum=1)


@dataclass(frozen=True)
class RoundRule:
    regular_seconds: int

    def __post_init__(self):
        validate_regular_limit(self.regular_seconds)
