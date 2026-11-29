import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


def available_port(requested):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", requested))
        return listener.getsockname()[1]


def wait_for_app(process, url):
    local_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("The local app stopped before it could start.")
        try:
            with local_http.open(f"{url}/_stcore/health", timeout=1) as response:
                if response.status == 200 and response.read() == b"ok":
                    return
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.25)
    raise RuntimeError("The local app did not start within 45 seconds.")


def main():
    parser = argparse.ArgumentParser(description="Launch the portable AI Eval Lab.")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=None)
    options = parser.parse_args()
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AI Eval Lab"
    os.environ.setdefault("AI_EVAL_LAB_DB", str(local_data / "history.sqlite3"))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    app_dir = Path(__file__).resolve().parent
    if options.port is None:
        try:
            port = available_port(8765)
        except OSError:
            port = available_port(0)
    else:
        port = available_port(options.port)
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "streamlit", "run", "app.py",
         "--server.headless=true", "--server.address=127.0.0.1", f"--server.port={port}",
         "--browser.gatherUsageStats=false"],
        cwd=app_dir,
    )
    try:
        wait_for_app(process, url)
        print(f"AI Eval Lab is ready: {url}", flush=True)
        print("Leave this window open while using the app. Press Ctrl+C to stop.", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        return process.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, OverflowError) as error:
        print(f"Unable to start AI Eval Lab. {error}", file=sys.stderr)
        sys.exit(1)
