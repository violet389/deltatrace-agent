"""Local stdio MCP tools. Deliberately no access to private tenant data."""

from mcp.server.fastmcp import FastMCP

from agent import analyse
from ledger import METRICS
from semantic import retrieve

mcp = FastMCP("DeltaTrace demo")


@mcp.tool()
def metric_dictionary(query: str) -> list[dict]:
    """Look up two approved definitions for the synthetic shop."""
    return retrieve(query[:160], METRICS)


@mcp.tool()
def compare_shop(question: str) -> dict:
    """Compare two synthetic months, with a bounded local graph. No model or arbitrary SQL."""
    if len(question) > 160:
        raise ValueError("question too long")
    return analyse(question)


if __name__ == "__main__":
    mcp.run(transport="stdio")
