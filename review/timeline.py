from dataclasses import asdict, dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class MeetingExcerpt:
    meeting_id: str
    excerpt_id: str
    request_id: str
    rounds: list

    def public(self):
        return asdict(self)


def build_meeting_excerpt(meeting_id, request_id, reconciliations):
    rounds = []
    for result in reconciliations:
        if result.reasons:
            raise ValueError('Cannot include an unsettled round in a published excerpt')
        source = result.sources
        rounds.append({'round_id': source.round_item.round_id, 'seat_id': source.round_item.seat_id,
                       'position': source.round_item.position,
                       'regular_seconds': source.round_item.regular_seconds,
                       'actual': source.actual, 'ruling': source.ruling, 'extras': source.extras})
    return MeetingExcerpt(meeting_id, f'review:{quote(meeting_id, safe="")}', request_id, rounds)
