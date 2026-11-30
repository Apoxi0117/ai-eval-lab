import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import contextmanager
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


@contextmanager
def window_instance(local_data):
    import msvcrt

    local_data.mkdir(parents=True, exist_ok=True)
    with (local_data / "native-window.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
        else:
            yield True


def main():
    parser = argparse.ArgumentParser(description="Launch the portable AI Eval Lab.")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--window", action="store_true", help="Open the Windows desktop window.")
    options = parser.parse_args()
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AI Eval Lab"
    os.environ.setdefault("AI_EVAL_LAB_DB", str(local_data / "history.sqlite3"))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if options.window:
        with window_instance(local_data) as acquired:
            return launch(options) if acquired else 0
    return launch(options)


def launch(options):
    app_dir = Path(__file__).resolve().parent
    if options.port is None:
        try:
            port = available_port(8765)
        except OSError:
            port = available_port(0)
    else:
        port = available_port(options.port)
    url = f"http://127.0.0.1:{port}"
    executable = sys.executable
    settings = {}
    if options.window:
        executable = str(Path(executable).with_name("python.exe"))
        settings = {"creationflags": subprocess.CREATE_NO_WINDOW, "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    process = subprocess.Popen(
        [executable, "-B", "-m", "streamlit", "run", "app.py",
         "--server.headless=true", "--server.address=127.0.0.1", f"--server.port={port}",
         "--browser.gatherUsageStats=false"],
        cwd=app_dir,
        **settings,
    )
    try:
        wait_for_app(process, url)
        if not options.window:
            print(f"AI Eval Lab is ready: {url}", flush=True)
            print("Leave this window open while using the app. Press Ctrl+C to stop.", flush=True)
        if not options.no_browser:
            if options.window:
                from desktop_window import open_window

                return open_window(url, app_dir / "assets" / "ai-eval-lab.ico", process)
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
    except (OSError, RuntimeError, OverflowError, ImportError) as error:
        if "--window" in sys.argv:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, f"无法启动 AI Eval Lab。\n{error}", "AI Eval Lab", 0x10)
        else:
            print(f"Unable to start AI Eval Lab. {error}", file=sys.stderr)
        sys.exit(1)
