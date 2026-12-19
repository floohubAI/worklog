"""Read the trusted conversation ID from an Agy MCP request."""

from uuid import UUID


def conversation_id(value):
    if isinstance(value, str):
        try:
            canonical = UUID(value)
            if canonical.int and str(canonical) == value:
                return value
        except ValueError:
            pass
    return None


def mcp_conversation(meta):
    if isinstance(meta, dict):
        return conversation_id(meta.get("antigravity.google/conversation_id"))
    return None
