class ValidationError(Exception):
    """Bad data: actionable message for the user, never retried."""


class TransientError(Exception):
    """Temporary failure (network, rate limit, 4xx): bounded retry."""


class EmailError(Exception):
    """Permanent failure for one message (bad address, auth failure)."""
