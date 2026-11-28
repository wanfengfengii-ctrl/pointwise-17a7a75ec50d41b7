from dataclasses import dataclass

from review.sources import ReviewSources
from session.close import check_session_readiness


@dataclass(frozen=True)
class RoundReconciliation:
    sources: ReviewSources
    reasons: tuple


def reconcile_meeting(conn, meeting_id, sources):
    _, lifecycle_blockers = check_session_readiness(conn, meeting_id)
    reasons_by_round = {item['round_id']: item['reasons'] for item in lifecycle_blockers}
    results = []
    for item in sources:
        round_id = item.round_item.round_id
        reasons = list(reasons_by_round.get(round_id, ()))
        if item.actual is None and 'regular_open' not in reasons:
            reasons.append('actual_missing')
        ruling = item.ruling
        if ruling is None or ruling['pending'] is not None:
            reasons.append('ruling_pending')
        else:
            expected_revision = item.decision['revision'] if item.decision else 0
            expected_refund = item.decision['refund_seconds'] if item.decision else 0
            source_receipt = item.actual['receipt_id'] if item.actual else None
            if (ruling['round_id'] != round_id or ruling['decision'] != item.decision
                    or ruling['revision'] != expected_revision or ruling['refund_seconds'] != expected_refund
                    or (ruling['receipt_id'] is not None and ruling['receipt_id'] != source_receipt)
                    or any(claim['receipt_id'] != source_receipt for claim in ruling['claims'])):
                reasons.append('ruling_mismatch')
        if any(extra['progress']['finished_at'] is None for extra in item.extras):
            reasons.append('extra_speaking')
        results.append(RoundReconciliation(item, tuple(reasons)))
    return results
