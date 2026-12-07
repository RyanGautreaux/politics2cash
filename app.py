#!/usr/bin/env python3
"""
app.py -- launch the Politics2Cash dashboard.

Starts the local server, then opens a desktop window (pywebview) or, if that
isn't installed, your browser.

    python app.py
"""

import sys
import threading
import time
import webbrowser

HOST, PORT = "127.0.0.1", 5112
URL = f"http://{HOST}:{PORT}/"


def main():
    from server import run_server
    threading.Thread(target=run_server, kwargs={"host": HOST, "port": PORT},
                     daemon=True).start()
    import urllib.request
    for _ in range(40):
        try:
            urllib.request.urlopen(URL, timeout=0.5)
            break
        except Exception:
            time.sleep(0.25)
    try:
        import webview
        webview.create_window("Politics2Cash", URL, width=1240, height=860,
                              min_size=(960, 640))
        webview.start()
        return
    except ImportError:
        pass
    print(f"\nDashboard at {URL}  (Ctrl-C to quit)\n")
    webbrowser.open(URL)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
