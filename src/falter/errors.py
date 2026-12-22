"""Execution errors shared without importing transport or SDK implementations."""


class TargetError(Exception):
    """A target or its transport failed."""


class BudgetExceeded(TargetError):
    """A configured execution budget was exceeded."""


class RequestDeadlineExceeded(BudgetExceeded):
    """A request received no answer within its allotted time."""


class SandboxError(Exception):
    """Docker is missing, stopped, or could not build or run what was asked."""
