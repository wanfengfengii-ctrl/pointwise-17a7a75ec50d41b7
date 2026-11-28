from dataclasses import dataclass

from service import ApiError, integer


@dataclass(frozen=True)
class FloorClock:
    second: int = 0


def observe_second(clock, second):
    second = integer(second)
    if second < clock.second:
        raise ApiError(409, 'floor_clock_reversed')
    return FloorClock(second)


def regular_seconds_remaining(rule_seconds, completed_seconds, clock, opened_at):
    current_span = 0 if opened_at is None else clock.second - opened_at
    return max(0, rule_seconds - completed_seconds - current_span)
