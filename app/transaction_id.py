"""The shape of a cash desk transaction id.

Both services need this rule: the workspace rejects a malformed id as soon as
it is typed, and the report refuses to publish a case that has none. Keeping it
here means neither service imports the other.
"""
import re

# `D` for a deposit, `W` for a payout, then the cash desk's digits.
TRANSACTION_ID = re.compile(r'^[DW]\d{4,64}$')


def normalize(value) -> str:
    """Trim, uppercase the letter and reject anything that is not an id.

    An empty string means "not filled yet" and is allowed, so a case can be
    saved before the tester has a transaction to point at.
    """
    text = (value or '').strip().upper()
    if not text:
        return ''
    if not TRANSACTION_ID.match(text):
        raise ValueError('Transaction ID must look like D123456789 or W123456789')
    return text
