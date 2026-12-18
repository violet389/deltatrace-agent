import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_mcp_roundtrip():
    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).with_name("mcp_server.py"))],
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as client,
        ):
            await client.initialize()
            assert {x.name for x in (await client.list_tools()).tools} == {
                "compare_shop",
                "metric_dictionary",
            }
            r = await client.call_tool(
                "compare_shop", {"question": "哪个渠道净销售额增长最多"}
            )
            assert not r.isError and "平台店" in r.content[0].text

    asyncio.run(run())
