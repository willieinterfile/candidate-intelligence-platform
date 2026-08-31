"""The only package that talks to Claude.

Nothing outside `gateway/` imports the `anthropic` SDK. Everything else calls
`gateway.client`. This is what makes "only redacted text leaves the box"
auditable — there is exactly one door.
"""
from gateway.client import GatewayClient, GatewayResult  # noqa: F401
from gateway.redaction import redact, rehydrate  # noqa: F401
