"""Command line: python -m nexus_node {pair,run,status,share}."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from nexus_node import crypto
from nexus_node.agent import ALL_CAPABILITIES, DeviceBlocked, NodeAgent


def _root(spec: str) -> dict:
    # name=path or name=path:rw  (on Windows the drive colon is kept: C:\data:rw)
    if "=" not in spec:
        raise argparse.ArgumentTypeError("use NAME=PATH or NAME=PATH:rw")
    name, path = spec.split("=", 1)
    writable = path.endswith(":rw")
    path = path[:-3] if writable else path.removesuffix(":ro")
    full = os.path.realpath(os.path.expanduser(path))
    if not os.path.isdir(full):
        raise argparse.ArgumentTypeError(f"{full} is not a folder")
    return {"name": name, "path": full, "writable": writable}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nexus_node", description="NEXUS local node agent (outbound only)")
    ap.add_argument("--home", help="config folder (default: %%APPDATA%%/nexus-node or ~/.config/nexus-node)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pair", help="pair this device using a one-time code from the NEXUS Local Nodes page")
    p.add_argument("--server", required=True, help="NEXUS API URL, e.g. https://nexus.example.com")
    p.add_argument("--code", required=True)
    p.add_argument("--share", action="append", type=_root, default=[], metavar="NAME=PATH[:rw]",
                   help="offer a folder (read-only unless :rw); repeatable")
    p.add_argument("--allow", default=",".join(ALL_CAPABILITIES),
                   help="capabilities this device offers (comma separated)")
    s = sub.add_parser("share", help="offer another folder (an admin still has to grant it)")
    s.add_argument("root", type=_root, metavar="NAME=PATH[:rw]")
    sub.add_parser("status", help="show pairing state, fingerprint and grants")
    r = sub.add_parser("run", help="connect and process jobs until stopped")
    r.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    agent = NodeAgent(args.home)
    if args.cmd == "pair":
        agent.config["roots"] = args.share
        agent.config["capabilities"] = [c.strip() for c in args.allow.split(",") if c.strip() in ALL_CAPABILITIES]
        data = agent.pair(args.server, args.code)
        print(f"Registered as '{data['name']}' ({data['node_id']}).")
        print(f"Device fingerprint:  {data['fingerprint']}")
        print(f"Server fingerprint:  {data['server_fingerprint']}")
        print("An administrator must now compare the device fingerprint on the Local Nodes page and approve it.")
        if "code.run" in agent.config["capabilities"] and "code.run" not in agent.offered_capabilities():
            print("Note: Docker is not available, so code.run is not offered.")
        return 0
    if not agent.paired:
        print("This device is not paired yet. Run: python -m nexus_node pair --server URL --code CODE", file=sys.stderr)
        return 2
    if args.cmd == "share":
        agent.config["roots"] = [r for r in agent.config.get("roots", []) if r["name"] != args.root["name"]] + [args.root]
        agent.save_config()
        print(f"Offering '{args.root['name']}' -> {args.root['path']} ({'read/write' if args.root['writable'] else 'read-only'}).")
        return 0
    try:
        if args.cmd == "status":
            data = agent.heartbeat()
            print(f"Node {agent.config['node_id']} ({agent.config.get('name')}): {data['status']}")
            print(f"Fingerprint: {crypto.fingerprint(crypto.public_key_b64(crypto.load_key(agent.key_path)))}")
            print(f"Granted capabilities: {', '.join(data['granted']['capabilities']) or 'none'}")
            for root in data["granted"]["roots"]:
                print(f"  folder {root['name']}: {root['path']} ({'rw' if root['writable'] else 'ro'})")
            return 0
        agent.run_forever(interval=args.interval)
        return 1 if agent.status in ("revoked", "quarantined") else 0
    except DeviceBlocked as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
