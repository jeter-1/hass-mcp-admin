"""Register a synthetic delegated tool, as the upstream read gateway does."""

from contextlib import contextmanager

from mcp.server.fastmcp.tools import Tool

from ha_mcp_engineering.tools import registry


@contextmanager
def advertised_tool(name, *arguments):
    """``name`` in the live registry, advertising exactly ``arguments``."""

    def synthetic():
        return None

    tool = Tool.from_function(synthetic, name=name).model_copy(update={
        "parameters": {"type": "object", "properties": {key: {"type": "string"} for key in arguments}}})
    before = dict(registry._SDK_TOOLS.snapshot())
    registry._SDK_TOOLS.replace({**before, name: tool})
    try:
        yield
    finally:
        registry._SDK_TOOLS.replace(before)
