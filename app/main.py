import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser


def _setup_safe_stdio(log_filename: str = "app_debug.log"):
    """Tránh lỗi crash khi đóng gói PyInstaller với console=False."""
    log_path = None
    try:
        base_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
        log_path = os.path.join(base_dir, log_filename)
    except Exception:
        log_path = None

    if sys.stdout is None:
        try:
            sys.stdout = open(log_path, "a", encoding="utf-8", buffering=1) if log_path else io.StringIO()
        except Exception:
            sys.stdout = io.StringIO()
    if sys.stderr is None:
        try:
            sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1) if log_path else io.StringIO()
        except Exception:
            sys.stderr = io.StringIO()


def _setup_ssl_cert():
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
        os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
    except Exception:
        pass


def _ensure_sys_path():
    if getattr(sys, "frozen", False):
        base_path = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        if base_path not in sys.path:
            sys.path.insert(0, base_path)
    else:
        root_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        if root_path not in sys.path:
            sys.path.insert(0, root_path)


def _run_native_dialog_cli():
    """
    Chạy hộp thoại chọn file Windows bản địa trong 1 tiến trình ngắn riêng biệt (mở trong ~0.1s).
    Tuyệt đối không bao giờ gây treo giao diện (Not Responding) hay xung đột luồng với FastAPI.
    """
    try:
        idx = sys.argv.index("--dialog")
        payload_raw = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "{}"
        cfg = json.loads(payload_raw)
    except Exception:
        cfg = {}

    mode = cfg.get("mode", "open")
    filetypes = [tuple(ft) for ft in cfg.get("filetypes", [("All Files", "*.*")])]
    default_name = cfg.get("default_name", "")

    selected = ""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update_idletasks()
        root.lift()
        root.focus_force()

        if mode == "save":
            selected = filedialog.asksaveasfilename(
                parent=root,
                filetypes=filetypes,
                initialfile=default_name,
            ) or ""
        else:
            selected = filedialog.askopenfilename(
                parent=root,
                filetypes=filetypes,
            ) or ""
        root.destroy()
    except Exception:
        selected = ""

    try:
        sys.stdout.buffer.write(selected.encode("utf-8"))
        sys.stdout.buffer.flush()
    except Exception:
        print(selected, end="", flush=True)


def find_free_port(start: int = 18765) -> int:
    for port in range(start, start + 150):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 18765


def _find_chromium_app_browser() -> str:
    """Ưu tiên Microsoft Edge (có sẵn trên mọi Windows 10/11), kế đến Chrome / Brave / Cốc Cốc."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\CocCoc\Browser\Application\browser.exe"),
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            return exe
    return ""


def _launch_app_window(url: str):
    """
    Mở giao diện dưới dạng cửa sổ phần mềm Desktop độc lập (không thanh địa chỉ, không tab)
    chạy trên nhân C++ của Edge/Chrome -> Mượt 60fps, tuyệt đối không bao giờ dính (Not Responding)!
    """
    browser_exe = _find_chromium_app_browser()
    if browser_exe:
        profile_dir = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
            "DichVaLongTiengVideo",
            "AppWindowProfile",
        )
        os.makedirs(profile_dir, exist_ok=True)
        cmd = [
            browser_exe,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1480,880",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-features=msEdgeStartupBoost",
        ]
        try:
            return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    webbrowser.open(url)
    return None


def main():
    # Chế độ hộp thoại chọn file độc lập (được server.py gọi ngầm trong 0.1s)
    if "--dialog" in sys.argv:
        _run_native_dialog_cli()
        return

    _setup_safe_stdio("app_debug.log")
    _setup_ssl_cert()
    _ensure_sys_path()

    import uvicorn
    from app import server as srv_module

    port = find_free_port(18765)
    url = f"http://127.0.0.1:{port}"

    def _run_server():
        config = uvicorn.Config(
            srv_module.app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None
        server.run()

    server_thread = threading.Thread(target=_run_server, daemon=True)
    server_thread.start()

    # Chờ máy chủ nội bộ mở cổng (thường mất < 0.5 giây)
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)

    browser_proc = _launch_app_window(url)

    # Giám sát vòng đời cửa sổ để tự tắt sạch tiến trình nền khi người dùng bấm X đóng phần mềm
    start_ts = time.time()
    try:
        while True:
            time.sleep(1.5)
            now = time.time()
            # Nếu cửa sổ ứng dụng đã nhận tín hiệu đóng (pagehide/beforeunload) và sau 4 giây không có trang mới nạp lại (F5)
            closed_at = srv_module.CLIENT_STATE.get("closed_at", 0.0)
            last_hb = srv_module.CLIENT_STATE.get("last_heartbeat", 0.0)
            seen = srv_module.CLIENT_STATE.get("seen", False)

            if closed_at > 0 and closed_at >= last_hb and (now - closed_at) > 4.0:
                break

            # Nếu tiến trình cửa sổ Edge/Chrome riêng biệt đã đóng hẳn
            if browser_proc is not None and browser_proc.poll() is not None:
                if seen and (now - last_hb) > 5.0:
                    break
                if not seen and (now - start_ts) > 25.0:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        os._exit(0)


if __name__ == "__main__":
    main()
