#!/usr/bin/env python3
"""Launch the ChatWith Government Local Interactive Investigation App & Read-Only API."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.server import create_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch ChatWith Government local investigation app.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default 8765)")
    parser.add_argument("--data-dir", type=Path, default=None, help="Local state directory")
    parser.add_argument("--demo", action="store_true", help="Opt in to fictional schema demo fixtures (disabled by default)")
    parser.add_argument("--offline", action="store_true", help="Disable outbound live API queries (strictly offline mode)")
    parser.add_argument("--api-base-url", default=None, help="Override ChatWith Public API base URL (default https://chatwithcongress.com)")
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    parser.add_argument("--explore", action="store_true", help="Start on the connection explorer")
    parser.add_argument("--companies", action="store_true", help="Open the company lookup and review queue")
    parser.add_argument("--cases", action="store_true", help="Open local investigation case files")
    args = parser.parse_args(argv)

    server, _ = create_server(
        host=args.host,
        port=args.port,
        data_dir=args.data_dir,
        allow_demo=args.demo,
        api_base_url=args.api_base_url,
        offline=True if args.offline else None,
    )
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    if args.cases:
        url += "cases"
    elif args.companies:
        url += "companies"
    elif args.explore:
        url += "explore"
    print(f"ChatWith Government local investigation app running at {url} (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ChatWith Government local app.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
