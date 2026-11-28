from extension.receipts import read_round_extra_receipts


def approved_seconds_used(conn, round_id):
    return sum(receipt.approved_seconds for receipt in read_round_extra_receipts(conn, round_id))


def available_extra_seconds(refund_seconds, approved_seconds):
    return max(0, refund_seconds - approved_seconds)
