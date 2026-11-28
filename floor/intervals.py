def append_spoken_span(spans, start, end):
    if end == start:
        return spans
    if spans and spans[-1][1] == start:
        return (*spans[:-1], (spans[-1][0], end))
    return (*spans, (start, end))


def spoken_seconds(spans):
    return sum(end - start for start, end in spans)
