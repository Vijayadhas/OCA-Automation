"""Start the app: python -m app  (from the poc-ucid folder)."""
from __future__ import annotations

import sys
import threading
import webbrowser

from .config import load_settings
from .server import create_server


def main() -> int:
    settings = load_settings()
    try:
        server, app = create_server(settings)
    except OSError as error:
        print(f"[ERROR] Could not start the web page: {error}")
        print("        Set POC_PORT in .env to another number (for example 8765) and start again.")
        return 1
    port = server.server_address[1]
    url = f"http://{'localhost' if settings.host in ('127.0.0.1', '0.0.0.0') else settings.host}:{port}"
    print("UCID Configurator POC")
    if port != settings.port:
        print(f"  Note:     port {settings.port} is blocked on this computer, so port {port} is used.")
    print(f"  Open:     {url}")
    print(f"  AI:       {app.ai.describe()}")
    print(f"  Models:   {', '.join(app.catalog.names())}")
    print(f"  UCIDs:    {settings.db_file}")
    print("  Stop:     Ctrl+C")
    if settings.open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        app.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
