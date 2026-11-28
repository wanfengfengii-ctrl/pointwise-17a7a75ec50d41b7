from service import ApiError, integer


def validate_claim_interval(start, end):
    start = integer(start, maximum=None)
    end = integer(end, maximum=None)
    if end <= start:
        raise ApiError(400, 'invalid_interval')
    return start, end


def clip_to_actual(interval, actual):
    return [(max(interval[0], start), min(interval[1], end))
            for start, end in actual if max(interval[0], start) < min(interval[1], end)]


def calculate_refund_seconds(actual, intervals):
    coverage = sorted(span for interval in intervals for span in clip_to_actual(interval, actual))
    end = total = 0
    for start, stop in coverage:
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total
