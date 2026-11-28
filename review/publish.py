from review.archive import find_published_close, store_excerpt
from review.reconcile import reconcile_meeting
from review.sources import fetch_ruling_sources, load_review_sources
from review.timeline import build_meeting_excerpt
from service import identifier, transaction
from session.close import check_session_readiness, mark_meeting_closed


def _published(excerpt):
    return {'status': 'published', 'excerpt': excerpt}


def _pending(blockers):
    return {'status': 'pending', 'blockers': blockers}


def close_meeting(conn, origin, meeting_id, request_id):
    meeting_id, request_id = identifier(meeting_id), identifier(request_id)
    with transaction(conn):
        existing = find_published_close(conn, meeting_id, request_id)
        if existing is not None:
            return _published(existing)
        rounds, blockers = check_session_readiness(conn, meeting_id)
        if blockers:
            return _pending(blockers)
    rulings = fetch_ruling_sources(origin, rounds)
    with transaction(conn, write=True):
        existing = find_published_close(conn, meeting_id, request_id)
        if existing is not None:
            return _published(existing)
        rounds, blockers = check_session_readiness(conn, meeting_id)
        if blockers:
            return _pending(blockers)
        sources = load_review_sources(conn, rounds, rulings)
        results = reconcile_meeting(conn, meeting_id, sources)
        blockers = [{'round_id': result.sources.round_item.round_id, 'reasons': list(result.reasons)}
                    for result in results if result.reasons]
        if blockers:
            return _pending(blockers)
        excerpt = build_meeting_excerpt(meeting_id, request_id, results)
        body = store_excerpt(conn, excerpt)
        mark_meeting_closed(conn, meeting_id)
        return _published(body)
