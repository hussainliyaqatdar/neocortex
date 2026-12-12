"""Errors shared by the connectors and the OAuth layer."""


class ConnectorError(RuntimeError):
    """Message is safe to show to an admin."""
