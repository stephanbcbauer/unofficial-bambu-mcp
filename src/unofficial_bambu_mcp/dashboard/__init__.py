"""A local web page to prepare prints: look at models, arrange, choose settings, slice, check the layers and hand the
plate to Bambu Studio. It runs on the same code as the MCP server, always in prepare-only mode."""
import argparse
import os


def main():
    ap = argparse.ArgumentParser(prog="unofficial-bambu-dashboard", description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--printer", default=os.environ.get("UBMCP_DEFAULT_PRINTER") or "P2S", help="printer of new projects")
    ap.add_argument("--live-status", action="store_true",
                    help="read the real printer's status on the local network (read only); without it, made-up data is shown")
    ap.add_argument("--no-browser", action="store_true", help="do not open the page")
    args = ap.parse_args()
    os.environ["UBMCP_MODE"] = "prepare"          # before the server module is loaded: it reads it then
    os.environ["UBMCP_DEFAULT_PRINTER"] = args.printer
    from . import app
    app.run(args.port, live=args.live_status, browser=not args.no_browser)
