from dataclasses import dataclass

from service import ApiError, identifier
from session.rules import RoundRule


@dataclass(frozen=True)
class Seat:
    seat_id: str
    position: int
    rule: RoundRule


def build_roster(entries):
    if not isinstance(entries, list) or not entries:
        raise ApiError(400, 'empty_roster')
    seen = set()
    seats = []
    for position, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ApiError(400, 'invalid_seat')
        seat_id = identifier(entry.get('seat_id'))
        if seat_id in seen:
            raise ApiError(400, 'duplicate_seat')
        seen.add(seat_id)
        seats.append(Seat(seat_id, position, RoundRule(entry.get('regular_seconds'))))
    return seats
