import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import current_thread, main_thread
from unittest.mock import patch
from urllib.parse import urlsplit

from service import ApiError, LinkUnavailable, request_json
from tests.support import Harness


@dataclass(frozen=True)
class Scene:
    meeting: str
    a: str
    b: str
    actual_a: dict
    original_start: dict
    request: dict


def prepare(site, meeting):
    a, b = [item["round_id"] for item in site.open(meeting, ("A", "B"))["rounds"]]
    actual_a = site.actual(a, end=6)
    actual_b = site.actual(b, end=6)
    assert actual_a["spans"] == actual_b["spans"] == [[0, 6]]
    assert site.claim(actual_a, "keep", 0, 2)["refund_seconds"] == 2
    assert site.claim(actual_a, "mistake", 0, 5)["refund_seconds"] == 5
    site.extra(a, "EA", "prepare", 3)
    started = site.extra(a, "EA", "start", 3)
    assert started["status"] == "speaking" and started["used_seconds"] == 3
    assert site.extra(b, "EB", "prepare", 3)["status"] == "prepared"
    body = {"request_id": "fix-" + meeting, "from_round": a, "from_claim": "mistake",
            "to_round": b, "to_receipt": actual_b["receipt_id"], "to_claim": "corrected",
            "start": 0, "end": 3}
    return Scene(meeting, a, b, actual_a, started["receipt"], body)


def submit(site, scene):
    return site.call("ruling", "/ruling_correction", scene.request)


def lookup(site, scene):
    return site.call("ruling", "/ruling_correction", request_id=scene.request["request_id"])


def timer_refunds(site, scene):
    a = site.lookup(scene.a, "EA")
    b = site.lookup(scene.b, "EB")
    assert a["receipt"] == scene.original_start
    return a["refund_seconds"], b["refund_seconds"]


def ruling_states(site, scene):
    return [site.call("ruling", "/ruling", round_id=item) for item in (scene.a, scene.b)]


def claim_status(state):
    return {claim["claim_id"]: claim["status"] for claim in state["claims"]}


def add_overlap(site, scene):
    before = ruling_states(site, scene)[0]
    added = site.claim(scene.actual_a, "overlap", 2, 4)
    assert (added["status"], added["refund_seconds"]) == ("active", 5)
    after = ruling_states(site, scene)[0]
    assert after["revision"] > before["revision"]
    assert timer_refunds(site, scene) == (5, 0)


def check_outcome(reply, scene, applied):
    assert reply["request_id"] == scene.request["request_id"]
    assert reply["status"] == ("applied" if applied else "rejected"), reply
    for key, round_id, claim, refund, used in (
        ("from", scene.a, "mistake", 4 if applied else 5, 3),
        ("to", scene.b, "corrected", 3 if applied else 0, 0),
    ):
        side = reply[key]
        assert (side["round_id"], side["claim_id"], side["refund_seconds"], side["used_seconds"]) == (
            round_id, claim, refund, used), reply
    if not applied:
        assert reply["reason"] == "insufficient_credit", reply


def preflight():
    with Harness() as site:
        scene = prepare(site, "preflight")
        add_overlap(site, scene)
        site.extra(scene.a, "EA", "advance", 3)
        signed = site.close(meeting_id=scene.meeting)
        assert signed["status"] == "published", signed
        site.reopen()
        assert site.close(meeting_id=scene.meeting) == signed
        assert timer_refunds(site, scene) == (5, 0)
        print(json.dumps({"refunds": timer_refunds(site, scene), "review": signed["excerpt"]},
                         ensure_ascii=False))


def basic():
    with Harness() as site:
        scene = prepare(site, "refused")
        result = submit(site, scene)
        check_outcome(result, scene, False)
        assert timer_refunds(site, scene) == (5, 0)
        a, b = ruling_states(site, scene)
        assert claim_status(a) == {"keep": "active", "mistake": "active"}
        assert claim_status(b) == {}
        assert site.extra(scene.b, "EB", "start", 3)["status"] == "rejected"
        assert lookup(site, scene) == submit(site, scene) == result
        try:
            site.call("ruling", "/ruling_correction", {**scene.request, "end": 4})
        except ApiError as exc:
            assert exc.status == 409
        else:
            raise AssertionError("Changed correction parameters reused the original number")
        print(json.dumps({"rejected": result, "refunds": timer_refunds(site, scene)}, ensure_ascii=False))


def held_delivery(site, path):
    scene = prepare(site, "held")
    with ThreadPoolExecutor(max_workers=1) as executor:
        with site.relay.intercept("POST", path, "hold") as held:
            future = executor.submit(submit, site, scene)
            try:
                assert held.entered.wait(3), "Correction did not reach the selected relay route"
                add_overlap(site, scene)
            finally:
                held.release.set()
            result = future.result(timeout=12)
    if result["status"] == "pending":
        result = submit(site, scene)
    check_outcome(result, scene, True)
    assert timer_refunds(site, scene) == (4, 3)
    a, b = ruling_states(site, scene)
    assert claim_status(a) == {"keep": "active", "mistake": "withdrawn", "overlap": "active"}
    assert claim_status(b) == {"corrected": "active"}
    return result


def lost_reply(site, path):
    scene = prepare(site, "lost")
    add_overlap(site, scene)
    disconnected = False

    def relay_call(origin, target, payload=None, **options):
        nonlocal disconnected
        if current_thread() is main_thread():
            return request_json(origin, target, payload, **options)
        if disconnected:
            raise LinkUnavailable(target)
        reply = request_json(origin, target, payload, **options)
        if payload is not None and urlsplit(target).path == path:
            disconnected = True
            raise LinkUnavailable(target)
        return reply

    with patch("tests.support.request_json", new=relay_call):
        pending = submit(site, scene)
        assert disconnected, "The selected route did not return from the timer"
        assert pending["status"] == lookup(site, scene)["status"] == "pending"
        assert timer_refunds(site, scene) == (4, 3)
        a, b = ruling_states(site, scene)
        assert claim_status(a).get("mistake") == "active"
        assert "corrected" not in claim_status(b)
        started_b = site.extra(scene.b, "EB", "start", 3)
        assert started_b["status"] == "speaking"
        site.extra(scene.a, "EA", "advance", 3)
        site.extra(scene.b, "EB", "advance", 3)
        blocked = site.close(meeting_id=scene.meeting)
        assert blocked["status"] == "pending" and "excerpt" not in blocked, blocked
    site.reopen()
    result = submit(site, scene)
    check_outcome(result, scene, True)
    assert lookup(site, scene) == submit(site, scene) == result
    signed = site.close(meeting_id=scene.meeting)
    assert signed["status"] == "published", signed
    excerpt = signed["excerpt"]
    a, b = excerpt["rounds"]
    assert claim_status(a["ruling"]) == {"keep": "active", "mistake": "withdrawn", "overlap": "active"}
    assert claim_status(b["ruling"]) == {"corrected": "active"}
    assert a["extras"][0]["receipt"] == scene.original_start
    assert b["extras"][0]["receipt"] == started_b["receipt"]
    site.reopen()
    assert site.call("timer", "/review_lookup", meeting_id=scene.meeting,
                     excerpt_id=excerpt["excerpt_id"]) == excerpt
    return {"pending": pending, "outcome": result, "review": excerpt}


def demo():
    """Show the two-seat change, a lost-reply lookup and the closing receipts."""
    with Harness() as site:
        held = held_delivery(site, "/internal/correction")
        resumed = lost_reply(site, "/internal/correction")
    review = resumed["review"]
    a, b = review["rounds"]
    return {
        "two_seat": {"from": held["from"], "to": held["to"]},
        "lost_reply": {"pending": resumed["pending"], "outcome": resumed["outcome"]},
        "close": {"status": "published", "seats": [a["seat_id"], b["seat_id"]],
                  "from_claims": claim_status(a["ruling"]),
                  "to_claims": claim_status(b["ruling"]),
                  "from_start": a["extras"][0]["receipt"]["receipt_id"],
                  "to_start": b["extras"][0]["receipt"]["receipt_id"]},
    }


def main():
    parser = argparse.ArgumentParser(description="Two-seat ruling correction scenarios")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("preflight")
    commands.add_parser("basic")
    commands.add_parser("demo")
    joined = commands.add_parser("interleavings")
    joined.add_argument("--hold-path", required=True)
    joined.add_argument("--commit-path", required=True)
    args = parser.parse_args()
    if args.mode == "preflight":
        preflight()
    elif args.mode == "basic":
        basic()
    elif args.mode == "demo":
        print(json.dumps(demo(), ensure_ascii=False))
    else:
        with Harness() as site:
            held = held_delivery(site, args.hold_path)
            resumed = lost_reply(site, args.commit_path)
        print(json.dumps({"held": held, "resumed": resumed}, ensure_ascii=False))


if __name__ == "__main__":
    main()
