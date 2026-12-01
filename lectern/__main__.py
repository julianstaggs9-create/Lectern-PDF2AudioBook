"""`python -m lectern` - start the local web app."""
from __future__ import annotations

import argparse
import ipaddress
import os
import sys
import threading
import webbrowser


def main() -> None:
    ap = argparse.ArgumentParser(prog="lectern", description="Turn PDFs into audiobooks, offline.")
    ap.add_argument("--host", default="127.0.0.1", help="interface to bind (default: loopback only)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    args = ap.parse_args()

    try:
        loopback = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        loopback = args.host == "localhost"
    if not loopback:
        print(f"WARNING: binding to {args.host} exposes Lectern to your network. It has no authentication.\n"
              "         Requests are still limited to the hosts in LECTERN_ALLOWED_HOSTS.")

    # A server never needs stdin. Some launchers hand us a pipe that native libs (espeak-ng)
    # can end up blocking on, so detach it when we're not attached to a terminal.
    if not sys.stdin or not sys.stdin.isatty():
        fd = os.open(os.devnull, os.O_RDONLY)
        os.dup2(fd, 0)
        os.close(fd)

    import uvicorn

    from .server import create_app

    url = f"http://{'127.0.0.1' if not loopback else args.host}:{args.port}/"
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"Lectern running at {url}  (Ctrl+C to stop)")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
