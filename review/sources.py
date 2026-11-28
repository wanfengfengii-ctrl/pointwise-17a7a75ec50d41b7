from dataclasses import dataclass

from extension.receipts import read_round_extra_receipts
from extension.start import current_credit
from extension.timing import read_extra_progress
from floor.receipts import read_round_actual
from service import LinkUnavailable, query_path, request_json
from session.rounds import Round


@dataclass(frozen=True)
class ReviewSources:
    round_item: Round
    actual: dict | None
    extras: list
    ruling: dict | None
    decision: dict | None


def fetch_ruling_sources(origin, rounds):
    sources = {}
    for item in rounds:
        try:
            path = query_path('/ruling', round_id=item.round_id)
            sources[item.round_id] = request_json(origin, path)
        except LinkUnavailable:
            sources[item.round_id] = None
    return sources


def load_review_sources(conn, rounds, rulings):
    sources = []
    for item in rounds:
        actual = read_round_actual(conn, item.round_id)
        extras = [{'receipt': receipt.public(), 'progress': read_extra_progress(conn, receipt)}
                  for receipt in read_round_extra_receipts(conn, item.round_id)]
        sources.append(ReviewSources(item, actual.public() if actual else None, extras,
                                     rulings.get(item.round_id), current_credit(conn, item.round_id)))
    return sources
