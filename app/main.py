import html
import io
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser


def _setup_safe_stdio():
    """Tránh lỗi crash của Uvicorn khi đóng gói PyInstaller với console=False."""
    log_path = None
    try:
        base_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
        log_path = os.path.join(base_dir, "app_debug.log")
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


_setup_safe_stdio()

try:
    import certifi
    os.environ["SSL_CERT_FILE"] = certifi.where()
    os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
except Exception:
    pass

if getattr(sys, "frozen", False):
    BASE_PATH = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    if BASE_PATH not in sys.path:
        sys.path.insert(0, BASE_PATH)
else:
    ROOT_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if ROOT_PATH not in sys.path:
        sys.path.insert(0, ROOT_PATH)

import uvicorn

SERVER_ERROR = ""
fastapi_app = None
try:
    from app.server import app as fastapi_app
except Exception:
    SERVER_ERROR = traceback.format_exc()


def _get_icon_path() -> str:
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        candidates.extend([
            os.path.join(meipass, "assets", "app_icon.ico"),
            os.path.join(os.path.dirname(sys.executable), "assets", "app_icon.ico"),
        ])
    else:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        candidates.append(os.path.join(root, "assets", "app_icon.ico"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


def _apply_windows_icon_async(window_title: str, icon_path: str):
    """Áp dụng trực tiếp biểu tượng app_icon.ico lên thanh tiêu đề & taskbar Windows của cửa sổ PyWebView."""
    if os.name != "nt" or not icon_path or not os.path.isfile(icon_path):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        hicon_big = user32.LoadImageW(None, icon_path, IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        hicon_small = user32.LoadImageW(None, icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if not hicon_big and not hicon_small:
            return

        for _ in range(40):
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                if hicon_small:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
                if hicon_big:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                break
            time.sleep(0.15)
    except Exception:
        pass


def find_free_port(start: int = 18765) -> int:
    for port in range(start, start + 100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 18765


def start_server(port: int):
    global SERVER_ERROR
    if fastapi_app is None:
        return
    try:
        config = uvicorn.Config(
            fastapi_app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None
        server.run()
    except Exception:
        SERVER_ERROR = traceback.format_exc()


def open_chrome_or_edge_app_mode(url: str) -> bool:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for exe in candidates:
        if os.path.isfile(exe):
            subprocess.Popen([exe, f"--app={url}", "--window-size=1440,860"])
            return True
    webbrowser.open(url)
    return True


class DesktopBridge:
    """Cầu nối JS <-> Hộp thoại chọn file bản địa Windows (không bao giờ gây treo Not Responding)."""
    def __init__(self):
        self.window = None

    def pick_file(self, kind: str = "video", default_name: str = "") -> str:
        import webview
        if not self.window:
            return ""
        filters = {
            "video": ("Video Files (*.mp4;*.mkv;*.mov;*.avi;*.webm)", "All files (*.*)"),
            "srt": ("Subtitle Files (*.srt)", "All files (*.*)"),
            "image": ("Image Files (*.png;*.jpg;*.jpeg;*.webp)", "All files (*.*)"),
            "open_project": ("Du An Video (*.dubproj;*.json)", "All files (*.*)"),
            "save_project": ("Du An Video (*.dubproj)",),
            "save_video": ("MP4 Video (*.mp4)",),
        }
        ftypes = filters.get(kind, ("All files (*.*)",))
        try:
            if kind in ("save_project", "save_video"):
                res = self.window.create_file_dialog(
                    webview.SAVE_DIALOG,
                    save_filename=default_name or ("video_xuat.mp4" if kind == "save_video" else "du_an.dubproj"),
                    file_types=ftypes,
                )
                if isinstance(res, (list, tuple)):
                    return str(res[0]) if res else ""
                return str(res) if res else ""
            else:
                res = self.window.create_file_dialog(
                    webview.OPEN_DIALOG,
                    allow_multiple=False,
                    file_types=ftypes,
                )
                if isinstance(res, (list, tuple)) and len(res) > 0:
                    return str(res[0])
                return str(res) if res else ""
        except Exception:
            return ""


def main():
    port = find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    app_title = "Dịch và Lồng tiếng Video"

    if not SERVER_ERROR:
        server_thread = threading.Thread(target=start_server, args=(port,), daemon=True)
        server_thread.start()

    ready = False
    for _ in range(150):
        if SERVER_ERROR:
            break
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                ready = True
                break
        except OSError:
            time.sleep(0.1)

    icon_path = _get_icon_path()

    try:
        import webview
        bridge = DesktopBridge()
        if ready:
            win = webview.create_window(
                title=app_title,
                url=url,
                width=1480,
                height=880,
                min_size=(1160, 700),
                background_color="#0b0d12",
                js_api=bridge,
            )
            threading.Thread(target=_apply_windows_icon_async, args=(app_title, icon_path), daemon=True).start()
        else:
            err_msg = html.escape(SERVER_ERROR or "Máy chủ nội bộ không phản hồi sau 15 giây.")
            err_html = (
                "<html><body style='background:#0b0d12;color:#f8fafc;font-family:Segoe UI,sans-serif;padding:28px;'>"
                "<h2 style='color:#f59e0b;'>Không thể khởi động máy chủ nội bộ — Dịch và Lồng tiếng Video</h2>"
                "<p>Hãy chụp màn hình đoạn lỗi bên dưới để xử lý:</p>"
                f"<pre style='background:#111827;border:1px solid #374151;padding:16px;border-radius:8px;white-space:pre-wrap;color:#fca5a5;'>{err_msg}</pre>"
                "</body></html>"
            )
            win = webview.create_window(
                title="Dịch và Lồng tiếng Video — Lỗi khởi động",
                html=err_html,
                width=960,
                height=620,
                background_color="#0b0d12",
            )
        bridge.window = win
        webview.start(debug=False)
    except Exception:
        if ready:
            open_chrome_or_edge_app_mode(url)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
