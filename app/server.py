import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .core.asr_engine import export_srt_content, parse_srt_content, transcribe_audio_whisper
from .core.ffmpeg_utils import export_final_video, extract_audio_for_asr, probe_video_info
from .core.translator import (
    LANG_NAMES,
    STYLE_PROMPTS,
    build_manual_batches,
    build_manual_prompt,
    parse_ai_translated_text,
    translate_google_free,
    translate_with_gemini_api,
    translate_with_openai_compatible,
)
from .core.tts_engine import (
    VOICES_CATALOG,
    compute_target_slots,
    synthesize_batch,
    synthesize_one_line,
)


def get_resource_path(rel_path: str) -> str:
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return os.path.join(base, rel_path)


def get_workspace_root() -> str:
    if getattr(sys, "frozen", False):
        root = os.path.join(os.path.dirname(sys.executable), "DichVaLongTieng_Workspace")
    else:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "DichVaLongTieng_Workspace"))
    os.makedirs(root, exist_ok=True)
    return root


WEB_DIR = get_resource_path(os.path.join("app", "web"))
WORKSPACE_ROOT = get_workspace_root()

app = FastAPI(title="Dịch và Lồng tiếng Video", version="2.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def default_project() -> Dict[str, Any]:
    pid = f"proj_{int(time.time())}"
    return {
        "id": pid,
        "name": "Dự án mới",
        "video": None,
        "video_segments": [],
        "subtitles": [],
        "settings": {
            "asr_model": "small",
            "asr_beam": 2,
            "asr_lang": "auto",
            "asr_vad": True,
            "asr_vad_mode": "gentle",
            "target_lang": "vi",
            "translate_provider": "google_free",  # google_free | gemini | openai
            "translate_style": "default",
            "api_key": "",
            "api_model": "gemini-3.5-flash-lite",
            "api_base_url": "https://api.openai.com/v1",
            "movie_notes": "",
            "only_missing_translate": True,
            "tts_voice": "vn_vuive_story",
            "tts_rate": 0,
            "tts_pitch": 0,
            "only_missing_tts": True,
            "auto_fit_audio": True,
            "max_audio_speed": 2.5,
        },
        "overlays": {
            "sub_mask": {
                "mode": "blur",  # off | blur | black
                "strength": 80,
                "x_pct": 0.0,
                "y_pct": 0.85,
                "w_pct": 1.0,
                "h_pct": 0.10,
            },
            "masks": [],
            "logo": {
                "enabled": False,
                "path": "",
                "x_pct": 0.03,
                "y_pct": 0.04,
                "w_pct": 0.12,
                "opacity": 100,
            },
            "watermark": {
                "enabled": False,
                "text": "",
                "x_pct": 0.50,
                "y_pct": 0.68,
                "font_size": 28,
                "color": "#FFFFFF",
                "opacity": 70,
            },
        },
        "subtitle_style": {
            "enabled": True,
            "font_name": "Arial",
            "font_size": 44,
            "color": "#FFFFFF",
            "outline_color": "#000000",
            "outline_width": 2.5,
            "bg_box": False,
            "bg_color": "#000000",
            "bold": True,
            "margin_bottom_pct": 5.5,
        },
        "audio_mix": {
            "mode": "keep_orig",  # keep_orig | mute_orig | karaoke_bgm | orig_only
            "orig_volume": 0.25,
            "dub_volume": 1.15,
        },
    }


STATE_LOCK = threading.Lock()
CURRENT_PROJECT: Dict[str, Any] = default_project()
JOBS: Dict[str, Dict[str, Any]] = {}
CLIENT_STATE: Dict[str, Any] = {"seen": False, "last_heartbeat": time.time(), "closed_at": 0.0}


def get_project_dir(pid: Optional[str] = None) -> str:
    p = os.path.join(WORKSPACE_ROOT, pid or CURRENT_PROJECT["id"])
    os.makedirs(p, exist_ok=True)
    return p


def create_job(name: str) -> str:
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {
        "id": jid,
        "name": name,
        "status": "running",
        "progress": 0,
        "message": "Đang khởi tạo...",
        "error": "",
        "result": None,
    }
    return jid


def update_job(jid: str, progress: int, message: str):
    if jid in JOBS:
        JOBS[jid]["progress"] = max(0, min(100, int(progress)))
        JOBS[jid]["message"] = message


def finish_job(jid: str, result: Any = None, error: str = ""):
    if jid in JOBS:
        if error:
            clean_err = str(error)
            if ("11001" in clean_err or "getaddrinfo failed" in clean_err.lower()) and "Cách khắc phục" not in clean_err:
                clean_err = (
                    "Không kết nối được mạng / Lỗi phân giải DNS (Mã 11001).\n\n"
                    "Cách khắc phục nhanh:\n"
                    "1. Kiểm tra kết nối Internet (Wi-Fi / dây mạng) trên máy tính.\n"
                    "2. Đổi DNS Windows sang 8.8.8.8 hoặc 1.1.1.1, hoặc tạm tắt VPN / Proxy.\n"
                    f"(Chi tiết kỹ thuật: {clean_err})"
                )
            JOBS[jid]["status"] = "error"
            JOBS[jid]["error"] = clean_err
            JOBS[jid]["message"] = f"Lỗi: {clean_err}"
        else:
            JOBS[jid]["status"] = "done"
            JOBS[jid]["progress"] = 100
            JOBS[jid]["result"] = result


def _tk_dialog(kind: str, filetypes: List[tuple], default_name: str = "") -> str:
    """
    Mở hộp thoại chọn file Windows bản địa trong tiến trình con ngắn riêng biệt (~0.1s).
    Ưu tiên tiến trình --dialog (Tkinter isolated), tự dự phòng sang PowerShell STA nếu cần.
    Tuyệt đối không bao giờ gây treo giao diện!
    """
    payload = json.dumps(
        {"mode": kind, "filetypes": [list(ft) for ft in filetypes], "default_name": default_name or ""},
        ensure_ascii=False,
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    try:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--dialog", payload]
        else:
            main_py = os.path.abspath(os.path.join(os.path.dirname(__file__), "main.py"))
            cmd = [sys.executable, main_py, "--dialog", payload]
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=180,
        )
        if res.returncode == 0:
            return (res.stdout or b"").decode("utf-8", errors="ignore").strip()
    except Exception:
        pass

    # Dự phòng PowerShell WinForms STA trên Windows
    if os.name != "nt":
        return ""
    try:
        filter_parts = []
        for label, exts in filetypes:
            semi = ";".join(exts.split())
            filter_parts.append(f"{label} ({semi})|{semi}")
        flt_str = "|".join(filter_parts).replace("'", "''")
        def_name = (default_name or "").replace("'", "''")

        if kind == "save":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$d = New-Object System.Windows.Forms.SaveFileDialog; "
                f"$d.Filter = '{flt_str}'; "
                f"$d.FileName = '{def_name}'; "
                "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
            )
        else:
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$d = New-Object System.Windows.Forms.OpenFileDialog; "
                f"$d.Filter = '{flt_str}'; "
                "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
            )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=flags,
            timeout=180,
        )
        return (res.stdout or "").strip()
    except Exception:
        return ""


@app.get("/", response_class=HTMLResponse)
def serve_index():
    CLIENT_STATE["seen"] = True
    CLIENT_STATE["last_heartbeat"] = time.time()
    CLIENT_STATE["closed_at"] = 0.0
    idx_file = os.path.join(WEB_DIR, "index.html")
    if not os.path.isfile(idx_file):
        return HTMLResponse("<h1>Lỗi: Không tìm thấy file giao diện index.html</h1>", status_code=500)
    with open(idx_file, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/api/health")
def api_health():
    return {"ok": True, "version": "2.3.0"}


@app.post("/api/heartbeat")
def api_heartbeat():
    CLIENT_STATE["seen"] = True
    CLIENT_STATE["last_heartbeat"] = time.time()
    CLIENT_STATE["closed_at"] = 0.0
    return {"ok": True}


@app.post("/api/client-closed")
def api_client_closed():
    CLIENT_STATE["closed_at"] = time.time()
    return {"ok": True}


@app.get("/api/state")
def api_state():
    return {
        "project": CURRENT_PROJECT,
        "voices": VOICES_CATALOG,
        "styles": [
            {"id": "default", "name": "Mặc định (Tự nhiên, chuẩn lồng tiếng)"},
            {"id": "xianxia", "name": "Tiên hiệp / Cổ trang / Kiếm hiệp"},
            {"id": "review", "name": "Review phim / Tóm tắt truyện"},
            {"id": "casual", "name": "Đời thường / Hài hước"},
            {"id": "anime", "name": "Anime / Hoạt hình"},
            {"id": "documentary", "name": "Tin tức / Phim tài liệu"},
        ],
        "languages": [{"id": k, "name": v} for k, v in LANG_NAMES.items()],
        "workspace": WORKSPACE_ROOT,
    }


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ")
    return job


class DialogReq(BaseModel):
    kind: str = "video"
    default_name: str = ""


@app.post("/api/dialog")
def api_dialog(req: DialogReq):
    mapping = {
        "video": ("open", [("Video Files", "*.mp4 *.mkv *.mov *.avi *.webm *.flv *.ts"), ("All Files", "*.*")]),
        "srt": ("open", [("Subtitle Files", "*.srt"), ("All Files", "*.*")]),
        "image": ("open", [("Image Files", "*.png *.jpg *.jpeg *.webp"), ("All Files", "*.*")]),
        "open_project": ("open", [("DubCut Project", "*.dubproj *.json"), ("All Files", "*.*")]),
        "save_project": ("save", [("DubCut Project", "*.dubproj")]),
        "save_video": ("save", [("MP4 Video", "*.mp4")]),
    }
    mode, ftypes = mapping.get(req.kind, ("open", [("All Files", "*.*")]))
    path = _tk_dialog(mode, ftypes, req.default_name)
    return {"path": path}


class VideoLoadReq(BaseModel):
    path: str


@app.post("/api/video/load")
def api_video_load(req: VideoLoadReq):
    path = (req.path or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=400, detail=f"Không tìm thấy file video: {path}")
    info = probe_video_info(path)
    with STATE_LOCK:
        CURRENT_PROJECT["video"] = info
        CURRENT_PROJECT["video_segments"] = [{"id": 1, "start": 0.0, "end": round(float(info.get("duration", 0.0)), 3), "deleted": False}]
        CURRENT_PROJECT["name"] = os.path.splitext(info["filename"])[0]
        h = info.get("height", 1080)
        CURRENT_PROJECT["subtitle_style"]["font_size"] = max(24, int(round(h * 0.044)))
    return {"video": info, "project": CURRENT_PROJECT}


@app.post("/api/video/upload")
async def api_video_upload(file: UploadFile = File(...)):
    pdir = os.path.join(get_project_dir(), "media")
    os.makedirs(pdir, exist_ok=True)
    dest = os.path.join(pdir, file.filename or "video.mp4")
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    info = probe_video_info(dest)
    with STATE_LOCK:
        CURRENT_PROJECT["video"] = info
        CURRENT_PROJECT["video_segments"] = [{"id": 1, "start": 0.0, "end": round(float(info.get("duration", 0.0)), 3), "deleted": False}]
        CURRENT_PROJECT["name"] = os.path.splitext(info["filename"])[0]
    return {"video": info, "project": CURRENT_PROJECT}


@app.post("/api/logo/upload")
async def api_logo_upload(file: UploadFile = File(...)):
    pdir = os.path.join(get_project_dir(), "media")
    os.makedirs(pdir, exist_ok=True)
    dest = os.path.join(pdir, f"logo_{file.filename or 'logo.png'}")
    with open(dest, "wb") as f:
        f.write(await file.read())
    with STATE_LOCK:
        CURRENT_PROJECT["overlays"]["logo"]["path"] = dest
        CURRENT_PROJECT["overlays"]["logo"]["enabled"] = True
    return {"path": dest, "overlays": CURRENT_PROJECT["overlays"]}


@app.get("/api/media/video")
def api_stream_video(request: Request):
    v = CURRENT_PROJECT.get("video")
    if not v or not os.path.isfile(v["path"]):
        raise HTTPException(status_code=404, detail="Chưa có video")

    file_path = v["path"]
    file_size = os.path.getsize(file_path)
    content_type = mimetypes.guess_type(file_path)[0] or "video/mp4"
    range_header = request.headers.get("range")

    if range_header:
        m = range_header.replace("bytes=", "").split("-")
        start = int(m[0]) if m[0] else 0
        end = int(m[1]) if len(m) > 1 and m[1] else min(start + 2 * 1024 * 1024 - 1, file_size - 1)
        end = min(end, file_size - 1)
        length = end - start + 1

        def iterfile():
            with open(file_path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    data = f.read(min(65536, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        }
        return StreamingResponse(iterfile(), status_code=206, headers=headers, media_type=content_type)

    return FileResponse(file_path, media_type=content_type)


@app.get("/api/media/logo")
def api_get_logo():
    p = (CURRENT_PROJECT.get("overlays") or {}).get("logo", {}).get("path", "")
    if not p or not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Chưa có logo")
    return FileResponse(p)


@app.get("/api/media/audio/{sub_id}")
def api_get_sub_audio(sub_id: int):
    for s in CURRENT_PROJECT.get("subtitles", []):
        if s["id"] == sub_id and s.get("audio_file") and os.path.isfile(s["audio_file"]):
            return FileResponse(
                s["audio_file"],
                media_type="audio/mpeg",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
    raise HTTPException(status_code=404, detail="Chưa có file âm thanh cho câu này")


@app.post("/api/project/new")
def api_project_new():
    global CURRENT_PROJECT
    with STATE_LOCK:
        CURRENT_PROJECT = default_project()
    return {"project": CURRENT_PROJECT}


class PathReq(BaseModel):
    path: str


@app.post("/api/project/save")
def api_project_save(req: PathReq):
    path = req.path.strip()
    if not path:
        path = os.path.join(get_project_dir(), f"{CURRENT_PROJECT['name']}.dubproj")
    if not path.endswith(".dubproj") and not path.endswith(".json"):
        path += ".dubproj"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(CURRENT_PROJECT, f, ensure_ascii=False, indent=2)
    return {"saved": path}


@app.post("/api/project/load")
def api_project_load(req: PathReq):
    global CURRENT_PROJECT
    path = req.path.strip()
    if not os.path.isfile(path):
        raise HTTPException(status_code=400, detail="File dự án không tồn tại")
    with open(path, "r", encoding="utf-8") as f:
        loaded = json.load(f)
    with STATE_LOCK:
        CURRENT_PROJECT = loaded
    return {"project": CURRENT_PROJECT}


class SrtImportReq(BaseModel):
    path: Optional[str] = None
    content: Optional[str] = None
    as_translated: bool = False


@app.post("/api/srt/import")
def api_srt_import(req: SrtImportReq):
    raw = req.content or ""
    if req.path and os.path.isfile(req.path):
        with open(req.path, "r", encoding="utf-8-sig", errors="ignore") as f:
            raw = f.read()
    if not raw.strip():
        raise HTTPException(status_code=400, detail="Nội dung file SRT trống.")
    subs = parse_srt_content(raw)
    if req.as_translated:
        for s in subs:
            s["translated"] = s["original"]
    with STATE_LOCK:
        CURRENT_PROJECT["subtitles"] = subs
    return {"count": len(subs), "subtitles": subs}


@app.get("/api/srt/export")
def api_srt_export(translated: bool = True):
    content = export_srt_content(CURRENT_PROJECT.get("subtitles", []), use_translated=translated)
    fname = f"{CURRENT_PROJECT.get('name', 'subtitles')}_{'vi' if translated else 'goc'}.srt"
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/project/sync")
def api_project_sync(payload: Dict[str, Any]):
    """Đồng bộ cài đặt, overlays, kiểu chữ, audio_mix và danh sách phụ đề từ UI về backend."""
    with STATE_LOCK:
        for key in ("name", "settings", "overlays", "subtitle_style", "audio_mix", "subtitles", "video_segments"):
            if key in payload:
                CURRENT_PROJECT[key] = payload[key]
    return {"ok": True}


class AsrRunReq(BaseModel):
    model_size: str = "small"
    language: str = "auto"
    vad_filter: bool = True
    vad_mode: str = "gentle"
    beam_size: int = 2


@app.post("/api/asr/run")
def api_asr_run(req: AsrRunReq):
    v = CURRENT_PROJECT.get("video")
    if not v or not os.path.isfile(v["path"]):
        raise HTTPException(status_code=400, detail="Vui lòng thêm video trước khi tách lời thoại.")

    jid = create_job("Tách lời thoại AI (Whisper)")

    def _worker():
        try:
            update_job(jid, 3, "Đang trích xuất âm thanh từ video...")
            wav_path = os.path.join(get_project_dir(), "asr_audio.wav")
            extract_audio_for_asr(v["path"], wav_path)
            subs = transcribe_audio_whisper(
                audio_path=wav_path,
                model_size=req.model_size,
                language=req.language,
                vad_filter=req.vad_filter,
                vad_mode=req.vad_mode,
                beam_size=req.beam_size,
                progress_cb=lambda p, m: update_job(jid, p, m),
            )
            with STATE_LOCK:
                CURRENT_PROJECT["subtitles"] = subs
            finish_job(jid, result={"count": len(subs)})
        except Exception as exc:
            finish_job(jid, error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": jid}


class AutoTranslateReq(BaseModel):
    provider: str = "google_free"
    target_lang: str = "vi"
    style: str = "default"
    api_key: str = ""
    api_model: str = "gemini-3.5-flash-lite"
    api_base_url: str = "https://api.openai.com/v1"
    movie_notes: str = ""
    only_missing: bool = True


@app.post("/api/translate/auto")
def api_translate_auto(req: AutoTranslateReq):
    subs = CURRENT_PROJECT.get("subtitles") or []
    if not subs:
        raise HTTPException(status_code=400, detail="Chưa có phụ đề nào để dịch.")

    jid = create_job("Dịch phụ đề tự động")

    def _worker():
        try:
            if req.provider == "gemini":
                mapping = translate_with_gemini_api(
                    subs,
                    api_key=req.api_key,
                    model_name=req.api_model or "gemini-3.5-flash-lite",
                    target_lang=req.target_lang,
                    style=req.style,
                    movie_notes=req.movie_notes,
                    only_missing=req.only_missing,
                    progress_cb=lambda p, m: update_job(jid, p, m),
                )
            elif req.provider == "openai":
                mapping = translate_with_openai_compatible(
                    subs,
                    api_key=req.api_key,
                    base_url=req.api_base_url or "https://api.openai.com/v1",
                    model_name=req.api_model or "gpt-4o-mini",
                    target_lang=req.target_lang,
                    style=req.style,
                    movie_notes=req.movie_notes,
                    only_missing=req.only_missing,
                    progress_cb=lambda p, m: update_job(jid, p, m),
                )
            else:
                mapping = translate_google_free(
                    subs,
                    target_lang=req.target_lang,
                    only_missing=req.only_missing,
                    progress_cb=lambda p, m: update_job(jid, p, m),
                )

            with STATE_LOCK:
                for s in CURRENT_PROJECT["subtitles"]:
                    if s["id"] in mapping:
                        s["translated"] = mapping[s["id"]]
            finish_job(jid, result={"translated_count": len(mapping)})
        except Exception as exc:
            finish_job(jid, error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": jid}


class ManualBatchReq(BaseModel):
    max_chars: int = 45000
    max_lines: int = 500
    scope: str = "all_keep_approved"
    target_lang: str = "vi"
    style: str = "default"
    movie_notes: str = ""
    compact_from_batch2: bool = False


@app.post("/api/translate/manual-batches")
def api_manual_batches(req: ManualBatchReq):
    subs = CURRENT_PROJECT.get("subtitles") or []
    batches = build_manual_batches(
        subs,
        max_chars=req.max_chars,
        max_lines=req.max_lines,
        scope=req.scope,
    )
    out = []
    for b in batches:
        prompt = build_manual_prompt(
            b,
            target_lang=req.target_lang,
            style=req.style,
            movie_notes=req.movie_notes,
            compact=req.compact_from_batch2,
        )
        out.append({
            "batch_index": b["batch_index"],
            "total_batches": b["total_batches"],
            "count": b["count"],
            "first_id": b["first_id"],
            "last_id": b["last_id"],
            "start_time": b["start_time"],
            "end_time": b["end_time"],
            "char_count": len(prompt),
            "est_tokens": max(1, int(len(prompt) / 2.6)),
            "prompt": prompt,
            "items": [
                {
                    "id": s["id"],
                    "start": s["start"],
                    "end": s["end"],
                    "original": s["original"],
                    "translated": s.get("translated", ""),
                }
                for s in b["items"]
            ],
        })
    return {"batches": out}


class ManualParseReq(BaseModel):
    raw_text: str
    valid_ids: List[int]


@app.post("/api/translate/manual-parse")
def api_manual_parse(req: ManualParseReq):
    parsed = parse_ai_translated_text(req.raw_text, valid_ids=req.valid_ids)
    return {"parsed": parsed, "matched": len(parsed), "total": len(req.valid_ids)}


class ManualApplyReq(BaseModel):
    translations: Dict[str, str]
    overwrite_approved: bool = True


@app.post("/api/translate/manual-apply")
def api_manual_apply(req: ManualApplyReq):
    applied = 0
    with STATE_LOCK:
        for s in CURRENT_PROJECT["subtitles"]:
            key = str(s["id"])
            if key in req.translations:
                if not req.overwrite_approved and s.get("approved"):
                    continue
                s["translated"] = req.translations[key]
                applied += 1
    return {"applied": applied}


class TtsRunReq(BaseModel):
    voice: str = "vn_vuive_story"
    rate: int = 0
    pitch: int = 0
    only_missing: bool = True
    auto_fit: bool = True
    max_speed: float = 2.5


@app.post("/api/tts/run")
def api_tts_run(req: TtsRunReq):
    subs = CURRENT_PROJECT.get("subtitles") or []
    if not subs:
        raise HTTPException(status_code=400, detail="Chưa có phụ đề nào để lồng tiếng.")

    jid = create_job("Tạo giọng lồng tiếng & khớp thời gian thực")
    audio_dir = os.path.join(get_project_dir(), "tts_audio")

    def _worker():
        try:
            mapping = synthesize_batch(
                subtitles=subs,
                audio_dir=audio_dir,
                voice=req.voice,
                rate_pct=req.rate,
                pitch_hz=req.pitch,
                only_missing=req.only_missing,
                auto_fit=req.auto_fit,
                max_speed=req.max_speed,
                progress_cb=lambda p, m: update_job(jid, p, m),
            )
            with STATE_LOCK:
                for s in CURRENT_PROJECT["subtitles"]:
                    if s["id"] in mapping:
                        meta = mapping[s["id"]]
                        s["audio_file"] = meta["audio_file"]
                        s["audio_duration"] = meta.get("audio_duration", 0.0)
                        s["fit_speed"] = meta.get("fit_speed", 1.0)
                        s["audio_ver"] = meta.get("audio_ver", int(time.time() * 1000))
            finish_job(jid, result={"generated": len(mapping)})
        except Exception as exc:
            finish_job(jid, error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": jid}


class TtsSingleReq(BaseModel):
    sub_id: int
    text: str
    voice: str = "vn_vuive_story"
    rate: int = 0
    pitch: int = 0
    auto_fit: bool = True
    max_speed: float = 2.5


@app.post("/api/tts/single")
def api_tts_single(req: TtsSingleReq):
    audio_dir = os.path.join(get_project_dir(), "tts_audio")
    out_path = os.path.join(audio_dir, f"sub_{req.sub_id:05d}.mp3")
    slots = compute_target_slots(CURRENT_PROJECT.get("subtitles") or [])
    target_dur = slots.get(req.sub_id)
    meta = synthesize_one_line(
        req.text,
        out_path,
        voice=req.voice,
        rate_pct=req.rate,
        pitch_hz=req.pitch,
        target_duration=target_dur,
        auto_fit=req.auto_fit,
        max_speed=req.max_speed,
    )
    ver = meta.get("audio_ver", int(time.time() * 1000))
    with STATE_LOCK:
        for s in CURRENT_PROJECT["subtitles"]:
            if s["id"] == req.sub_id:
                s["audio_file"] = meta["audio_file"]
                s["audio_duration"] = meta.get("audio_duration", 0.0)
                s["fit_speed"] = meta.get("fit_speed", 1.0)
                s["audio_ver"] = ver
                break
    return {
        "ok": True,
        "sub_id": req.sub_id,
        "audio_duration": meta.get("audio_duration", 0.0),
        "fit_speed": meta.get("fit_speed", 1.0),
        "audio_ver": ver,
        "audio_url": f"/api/media/audio/{req.sub_id}?v={ver}",
    }


@app.post("/api/pipeline/run3steps")
def api_run_3_steps():
    """Chạy tự động liên hoàn 3 bước: 1. Tách lời thoại -> 2. Dịch -> 3. Lồng tiếng khớp thời gian thực."""
    v = CURRENT_PROJECT.get("video")
    if not v or not os.path.isfile(v["path"]):
        raise HTTPException(status_code=400, detail="Vui lòng thêm video trước.")

    jid = create_job("Quy trình tự động 3 bước")
    cfg = dict(CURRENT_PROJECT.get("settings") or {})

    def _worker():
        try:
            # Bước 1: ASR nếu chưa có sub
            if not CURRENT_PROJECT.get("subtitles"):
                update_job(jid, 2, "[Bước 1/3] Đang trích xuất âm thanh & tách lời thoại...")
                wav_path = os.path.join(get_project_dir(), "asr_audio.wav")
                extract_audio_for_asr(v["path"], wav_path)
                subs = transcribe_audio_whisper(
                    wav_path,
                    model_size=cfg.get("asr_model", "small"),
                    language=cfg.get("asr_lang", "auto"),
                    vad_filter=bool(cfg.get("asr_vad", True)),
                    vad_mode=str(cfg.get("asr_vad_mode", "gentle")),
                    beam_size=int(cfg.get("asr_beam", 2)),
                    progress_cb=lambda p, m: update_job(jid, int(p * 0.35), f"[Bước 1/3] {m}"),
                )
                with STATE_LOCK:
                    CURRENT_PROJECT["subtitles"] = subs

            # Bước 2: Dịch
            update_job(jid, 36, "[Bước 2/3] Đang dịch phụ đề...")
            subs = CURRENT_PROJECT["subtitles"]
            provider = cfg.get("translate_provider", "google_free")
            if provider == "gemini" and cfg.get("api_key"):
                tr_map = translate_with_gemini_api(
                    subs,
                    api_key=cfg["api_key"],
                    model_name=cfg.get("api_model", "gemini-3.5-flash-lite"),
                    target_lang=cfg.get("target_lang", "vi"),
                    style=cfg.get("translate_style", "default"),
                    movie_notes=cfg.get("movie_notes", ""),
                    only_missing=bool(cfg.get("only_missing_translate", True)),
                    progress_cb=lambda p, m: update_job(jid, 35 + int(p * 0.30), f"[Bước 2/3] {m}"),
                )
            else:
                tr_map = translate_google_free(
                    subs,
                    target_lang=cfg.get("target_lang", "vi"),
                    only_missing=bool(cfg.get("only_missing_translate", True)),
                    progress_cb=lambda p, m: update_job(jid, 35 + int(p * 0.30), f"[Bước 2/3] {m}"),
                )
            with STATE_LOCK:
                for s in CURRENT_PROJECT["subtitles"]:
                    if s["id"] in tr_map:
                        s["translated"] = tr_map[s["id"]]

            # Bước 3: Lồng tiếng khớp thời gian thực
            update_job(jid, 66, "[Bước 3/3] Đang tạo giọng lồng tiếng & đồng bộ tốc độ thực...")
            audio_dir = os.path.join(get_project_dir(), "tts_audio")
            tts_map = synthesize_batch(
                CURRENT_PROJECT["subtitles"],
                audio_dir=audio_dir,
                voice=cfg.get("tts_voice", "vn_vuive_story"),
                rate_pct=int(cfg.get("tts_rate", 0)),
                pitch_hz=int(cfg.get("tts_pitch", 0)),
                only_missing=bool(cfg.get("only_missing_tts", True)),
                auto_fit=bool(cfg.get("auto_fit_audio", True)),
                max_speed=float(cfg.get("max_audio_speed", 2.5)),
                progress_cb=lambda p, m: update_job(jid, 65 + int(p * 0.35), f"[Bước 3/3] {m}"),
            )
            with STATE_LOCK:
                for s in CURRENT_PROJECT["subtitles"]:
                    if s["id"] in tts_map:
                        meta = tts_map[s["id"]]
                        s["audio_file"] = meta["audio_file"]
                        s["audio_duration"] = meta.get("audio_duration", 0.0)
                        s["fit_speed"] = meta.get("fit_speed", 1.0)
                        s["audio_ver"] = meta.get("audio_ver", int(time.time() * 1000))

            finish_job(jid, result={"done": True})
        except Exception as exc:
            finish_job(jid, error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": jid}


class ExportReq(BaseModel):
    output_path: str = ""
    encoder: str = "libx264"
    preset: str = "fast"
    crf: int = 21
    burn_subtitles: bool = True
    auto_fit_audio: bool = True
    max_audio_speed: float = 2.5


@app.post("/api/export/run")
def api_export_run(req: ExportReq):
    v = CURRENT_PROJECT.get("video")
    if not v or not os.path.isfile(v["path"]):
        raise HTTPException(status_code=400, detail="Chưa có video nguồn để xuất.")

    out_path = (req.output_path or "").strip()
    if not out_path:
        out_dir = os.path.join(WORKSPACE_ROOT, "Exports")
        os.makedirs(out_dir, exist_ok=True)
        base_name = CURRENT_PROJECT.get("name") or "Video_DubCut"
        out_path = os.path.join(out_dir, f"{base_name}_DichLongTieng_{int(time.time())}.mp4")
    if not out_path.lower().endswith(".mp4"):
        out_path += ".mp4"

    jid = create_job("Xuất Video Thành Phẩm")
    work_dir = os.path.join(get_project_dir(), "export_tmp")
    proj_snapshot = json.loads(json.dumps(CURRENT_PROJECT))

    def _worker():
        try:
            final_file = export_final_video(
                project=proj_snapshot,
                output_path=out_path,
                work_dir=work_dir,
                export_opts=req.model_dump(),
                progress_cb=lambda p, m: update_job(jid, p, m),
            )
            finish_job(jid, result={"output_path": final_file})
        except Exception as exc:
            finish_job(jid, error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": jid, "output_path": out_path}


@app.post("/api/open-folder")
def api_open_folder(req: PathReq):
    p = req.path.strip()
    if os.path.isfile(p):
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", os.path.abspath(p)])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(os.path.abspath(p))])
        return {"ok": True}
    elif os.path.isdir(p):
        if os.name == "nt":
            os.startfile(os.path.abspath(p))
        return {"ok": True}
    return {"ok": False}
