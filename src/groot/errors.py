"""Exception hierarchy. Every error Groot raises on purpose derives from GrootError."""


class GrootError(Exception):
    """Base class for expected, reportable failures."""


class ConfigError(GrootError):
    """Settings or the server registry are invalid."""


class LLMError(GrootError):
    """The model provider failed. Adapters translate vendor errors into this."""


class ToolError(GrootError):
    """A capability server could not be reached or returned an unusable result."""


class AuthError(GrootError):
    """A credential is missing, expired or rejected."""


class NotifyError(GrootError):
    """A notification could not be delivered."""


class ChatError(GrootError):
    """The chat app could not be reached, or refused a message."""


class VoiceError(GrootError):
    """Speech could not be recorded, recognised or spoken."""
