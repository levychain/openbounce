"""openbounce: free, open-source email verification for people and AI agents."""

from .batch import verify_many
from .verifier import (
    DELIVERABLE,
    RISKY,
    UNDELIVERABLE,
    UNKNOWN,
    Settings,
    VerificationResult,
    Verifier,
    verify_email,
)

__version__ = "0.2.0"

__all__ = [
    "DELIVERABLE",
    "RISKY",
    "UNDELIVERABLE",
    "UNKNOWN",
    "Settings",
    "VerificationResult",
    "Verifier",
    "verify_email",
    "verify_many",
    "__version__",
]
