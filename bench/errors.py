class InfrastructureAbort(RuntimeError):
    """A game has no rated result; retain its receipt and stop the pilot batch."""

class ModelForfeit(RuntimeError):
    """A documented model budget or response failure, distinct from infrastructure."""
