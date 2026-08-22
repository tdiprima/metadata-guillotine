"""Domain errors raised by the scrubbing pipeline."""


class GuillotineError(Exception):
    """Base class for every error this application raises deliberately."""


class ConfigError(GuillotineError):
    """Configuration was missing, malformed, or out of range."""


class ValidationError(GuillotineError):
    """An input file failed a boundary check and was rejected."""


class ToolError(GuillotineError):
    """An external tool was missing, or exited non-zero."""


class ScrubError(GuillotineError):
    """A file was accepted but could not be cleaned."""
