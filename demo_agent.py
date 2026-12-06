"""A minimal stand-in for Amber: another agent calling the ProcuraCast specialists over MCP.

It starts the ProcuraCast MCP server, lists the tools it offers, then calls three of them on
one package: each specialist alone, then the whole suite. It prints the structured fields an
agent would use (status, confidence, hand-off, sources) rather than prose.

    python demo_agent.py                 # uses eval/suite/s1
    python demo_agent.py path/to/package
    python demo_agent.py --memory        # in-memory MCP connection (no child process)
"""
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


def _data(result):
    if getattr(result, "structuredContent", None):
        d = result.structuredContent
        return d.get("result", d) if isinstance(d, dict) and set(d) == {"result"} else d
    return json.loads(result.content[0].text)


def _ev(e):
    return f'{e["file"]} line {e["lines"][0]}: "{e["quote"]}"'


async def main(folder: str, transport: str):
    if transport == "stdio":
        params = StdioServerParameters(command=sys.executable, args=["-m", "procuracast.server"], cwd=str(ROOT))
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            await talk(s, folder, "MCP (stdio, server in its own process)")
    else:
        sys.path.insert(0, str(ROOT))
        from mcp.shared.memory import create_connected_server_and_client_session
        from procuracast.server import server
        async with create_connected_server_and_client_session(server) as s:
            await talk(s, folder, "MCP (in-memory transport, same protocol)")


async def talk(s, folder: str, how: str):
    if True:
        tools = await s.list_tools()
        print(f"AMBER> connected to ProcuraCast over {how}. Tools offered:")
        for t in tools.tools:
            print(f"   - {t.name}")

        print(f"\nAMBER> calling check_compliance_folder('{folder}')")
        c = _data(await s.call_tool("check_compliance_folder", {"folder": folder}))
        print(f"   schema={c['schema']}  status={c['status']}")
        for sup in c["suppliers"]:
            bad = [f for f in sup["findings"] if f["status"] != "complies"]
            print(f"   {sup['supplier']}: {sup['verdict']}")
            for f in bad:
                print(f"      {f['status']} {f['parameter']} (confidence {f['confidence']}) source: {_ev(f['supplier_evidence'][0])}")
        print(f"   handoff={json.dumps(c['handoff'])}")

        print(f"\nAMBER> calling review_package_folder('{folder}')  (compliance -> leveling -> risk)")
        p = _data(await s.call_tool("review_package_folder", {"folder": folder}))
        lev, risk = p["specialists"]["bid_leveling"], p["specialists"]["delivery_risk"]
        rec = lev.get("recommendation") or {}
        print(f"   schema={p['schema']}  status={p['status']}")
        print(f"   bid_leveling: status={lev['status']} award={rec.get('supplier')} confidence={lev['confidence']}")
        for b in lev["bids"]:
            if b.get("eligible") is False:
                print(f"      excluded by compliance: {b['supplier']}")
        w = next((x for x in risk["suppliers"] if x["supplier"] == rec.get("supplier")), None)
        if w:
            print(f"   delivery_risk: P(miss day {w['target_day']})={w['p_miss_target']} "
                  f"interval={w['p_miss_interval_90']} confidence={w['confidence']}")
        for h in p["handoffs"]:
            print(f"   handoff: {json.dumps(h)}")
        print("\nAMBER> brief for the buyer:\n   " + p["brief"].replace("\n", "\n   "))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    pkg = args[0] if args else str(ROOT / "eval" / "suite" / "s1")
    mode = "memory" if "--memory" in sys.argv else "stdio"
    try:
        asyncio.run(main(pkg, mode))
    except BaseException as e:  # noqa: BLE001
        if mode == "memory" or isinstance(e, KeyboardInterrupt):
            raise
        # Some Windows + Python versions cannot start the server as a child process over stdio.
        print(f"(stdio connection failed on this machine: {type(e).__name__}; using the in-memory MCP connection instead)\n")
        asyncio.run(main(pkg, "memory"))
