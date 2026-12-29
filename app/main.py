import atexit
import io
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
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


def _run_backend_server(port: int):
    """Chế độ tiến trình nền: chạy độc lập FastAPI/Uvicorn/Whisper/FFmpeg (tách biệt hoàn toàn GIL với GUI)."""
    _setup_safe_stdio("backend_debug.log")
    _setup_ssl_cert()
    _ensure_sys_path()
    import uvicorn
    from app.server import app as fastapi_app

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
    """Dùng PostMessageW (không đồng bộ) để gắn icon — tuyệt đối không khóa luồng GUI."""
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
                    user32.PostMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
                if hicon_big:
                    user32.PostMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                break
            time.sleep(0.2)
    except Exception:
        pass


def find_free_port(start: int = 18765) -> int:
    for port in range(start, start + 120):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 18765


def _spawn_backend_process(port: int) -> subprocess.Popen:
    """Khởi chạy máy chủ nội bộ trong 1 tiến trình riêng biệt để cửa sổ GUI không bao giờ bị Not Responding."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--backend", "--port", str(port)]
    else:
        cmd = [sys.executable, os.path.abspath(__file__), "--backend", "--port", str(port)]
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def _kill_process_safely(proc: subprocess.Popen):
    if not proc:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        pass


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


def _build_splash_html(port: int) -> str:
    """Màn hình chờ mượt mở ngay trong <0.5s và tự chuyển vào giao diện chính ngay khi backend sẵn sàng."""
    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8" />
<title>Dịch và Lồng tiếng Video</title>
<style>
  html, body {{
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: #0b0d12; color: #eef2f8;
    font-family: "Segoe UI", system-ui, sans-serif;
    display: flex; align-items: center; justify-content: center;
    user-select: none;
  }}
  .box {{
    text-align: center; padding: 36px 44px;
    background: #11151d; border: 1px solid #252c3b; border-radius: 16px;
    box-shadow: 0 20px 60px rgba(0,0,0,0.65); max-width: 460px;
  }}
  .spinner {{
    width: 44px; height: 44px; margin: 0 auto 18px;
    border: 4px solid #1e293b; border-top-color: #f5b935;
    border-radius: 50%; animation: spin 0.85s linear infinite;
  }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  h2 {{ margin: 0 0 8px; font-size: 18px; color: #f8fafc; }}
  p {{ margin: 0; font-size: 13px; color: #94a3b8; line-height: 1.5; }}
  #status {{ margin-top: 12px; font-size: 12px; color: #f5b935; font-family: Consolas, monospace; }}
</style>
</head>
<body>
  <div class="box">
    <div class="spinner"></div>
    <h2>Dịch và Lồng tiếng Video</h2>
    <p>Đang khởi chạy máy chủ AI nội bộ, vui lòng đợi vài giây...</p>
    <div id="status">Đang kết nối cổng 127.0.0.1:{port}...</div>
  </div>
<script>
  const target = "http://127.0.0.1:{port}";
  let tries = 0;
  async function ping() {{
    tries++;
    try {{
      const res = await fetch(target + "/api/health", {{ cache: "no-store" }});
      if (res.ok) {{
        document.getElementById("status").textContent = "Đã sẵn sàng! Đang mở giao diện...";
        window.location.replace(target + "/");
        return;
      }}
    }} catch (e) {{}}
    if (tries > 100) {{
      document.getElementById("status").style.color = "#f87171";
      document.getElementById("status").textContent = "Khởi động quá lâu (30s). Hãy kiểm tra file backend_debug.log trong thư mục cài đặt.";
      return;
    }}
    document.getElementById("status").textContent = "Đang nạp công cụ xử lý (" + Math.round(tries * 0.3) + "s)...";
    setTimeout(ping, 300);
  }}
  ping();
</script>
</body>
</html>"""


class DesktopBridge:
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
    # Kiểm tra nếu được gọi ở chế độ tiến trình nền (--backend)
    if "--backend" in sys.argv:
        port = 18765
        try:
            p_idx = sys.argv.index("--port")
            port = int(sys.argv[p_idx + 1])
        except Exception:
            pass
        _run_backend_server(port)
        return

    _setup_safe_stdio("gui_debug.log")
    port = find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    app_title = "Dịch và Lồng tiếng Video"

    # Khởi chạy backend ở tiến trình riêng biệt -> GUI mở tức thì, không bao giờ bị Not Responding!
    backend_proc = _spawn_backend_process(port)
    atexit.register(_kill_process_safely, backend_proc)

    icon_path = _get_icon_path()

    try:
        import webview
        bridge = DesktopBridge()
        win = webview.create_window(
            title=app_title,
            html=_build_splash_html(port),
            width=1480,
            height=880,
            min_size=(1160, 700),
            background_color="#0b0d12",
            js_api=bridge,
        )
        bridge.window = win
        win.events.closed += lambda: _kill_process_safely(backend_proc)
        threading.Thread(target=_apply_windows_icon_async, args=(app_title, icon_path), daemon=True).start()
        webview.start(debug=False)
    except Exception:
        # Dự phòng mở bằng Edge/Chrome chế độ App nếu máy thiếu WebView2
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.2)
        open_chrome_or_edge_app_mode(url)
        try:
            backend_proc.wait()
        except KeyboardInterrupt:
            _kill_process_safely(backend_proc)
    finally:
        _kill_process_safely(backend_proc)


if __name__ == "__main__":
    main()
