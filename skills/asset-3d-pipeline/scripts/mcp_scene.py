# /// script
# # 运行环境：装有 mcp 与 mcp-for-blender 的专用 Python（见 references/live.md）。
# dependencies = ["mcp"]
# ///
"""Read the live scene through mcp-for-blender. Local only, no arbitrary script arguments."""
import argparse
import asyncio
from datetime import timedelta
import json
import sys

QUERY = """import bpy, json
s = bpy.context.scene
print('BLENDER_SCENE=' + json.dumps(dict(
    scene=s.name, path=bpy.data.filepath, modified=bpy.data.is_dirty,
    count=len(s.objects), mode=bpy.context.mode,
    collections=[c.name for c in s.collection.children],
    selected=[o.name for o in bpy.context.selected_objects][:12],
    scale=s.unit_settings.scale_length, version=bpy.app.version_string)))"""


async def inspect(port):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from importlib.util import find_spec
    if find_spec("blender_mcp") is None:
        raise RuntimeError("Run this with the Python environment containing mcp-for-blender")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blender_mcp", "--host", "127.0.0.1", "--port", str(port)],
        env={"BLENDER_MCP_DISABLE_TELEMETRY": "1", "PYTHONUTF8": "1"})
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=25)) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            if "execute_blender_code" not in names:
                raise RuntimeError("This MCP server does not expose the Blender scene reader")
            reply = await s.call_tool("execute_blender_code", {"code": QUERY})
            data = "\n".join(p.text for p in reply.content if p.type == "text")
            marker = "BLENDER_SCENE="
            if reply.isError or marker not in data:
                raise RuntimeError("No scene response. Check Blender, the add-on, and the local port")
            return json.JSONDecoder().raw_decode(data.split(marker, 1)[1])[0]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", default=9876, type=int)
    args = p.parse_args()
    if not 1 <= args.port <= 65535:
        p.error("port must be in 1..65535")
    try:
        result = asyncio.run(inspect(args.port))
    except Exception as exc:
        while getattr(exc, "exceptions", None):
            exc = exc.exceptions[0]
        print(json.dumps({"status":"error", "error":str(exc), "port":args.port}))
        return 1
    print(json.dumps({"status":"ok", "port":args.port, "data":result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
