import ctypes
import os
import re
from typing import List, Dict, Callable, Optional


def format_srt_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    ms_total = int(round(seconds * 1000))
    hours = ms_total // 3600000
    ms_total %= 3600000
    minutes = ms_total // 60000
    ms_total %= 60000
    secs = ms_total // 1000
    ms = ms_total % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_short_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    cs_total = int(round(seconds * 100))
    hours = cs_total // 360000
    cs_total %= 360000
    minutes = cs_total // 6000
    cs_total %= 6000
    secs = cs_total // 100
    cs = cs_total % 100
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{cs:02d}"


def parse_srt_time(time_str: str) -> float:
    t = time_str.strip().replace(",", ".")
    parts = t.split(":")
    if len(parts) == 3:
        h, m, s = float(parts[0]), float(parts[1]), float(parts[2])
        return h * 3600 + m * 60 + s
    elif len(parts) == 2:
        m, s = float(parts[0]), float(parts[1])
        return m * 60 + s
    return float(t)


def parse_srt_content(content: str) -> List[Dict]:
    content = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", content.strip())
    items = []
    idx = 1
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        time_line_idx = -1
        for i, ln in enumerate(lines):
            if "-->" in ln:
                time_line_idx = i
                break
        if time_line_idx == -1:
            continue
        t_parts = lines[time_line_idx].split("-->")
        if len(t_parts) < 2:
            continue
        try:
            start = parse_srt_time(t_parts[0])
            end = parse_srt_time(t_parts[1].split()[0])
        except Exception:
            continue
        text = " ".join(lines[time_line_idx + 1 :]).strip()
        if not text:
            continue
        items.append({
            "id": idx,
            "start": round(start, 3),
            "end": round(max(end, start + 0.2), 3),
            "original": text,
            "translated": "",
            "audio_file": "",
            "audio_duration": 0.0,
            "fit_speed": 1.0,
            "approved": False,
        })
        idx += 1
    return items


def export_srt_content(subtitles: List[Dict], use_translated: bool = True) -> str:
    out = []
    for i, sub in enumerate(subtitles, start=1):
        text = (sub.get("translated") or "").strip() if use_translated else (sub.get("original") or "").strip()
        if not text:
            text = (sub.get("original") or "").strip()
        out.append(f"{i}\n{format_srt_time(sub['start'])} --> {format_srt_time(sub['end'])}\n{text}\n")
    return "\n".join(out)


def _lower_current_thread_priority():
    """Hạ ưu tiên luồng nền xuống Below Normal trên Windows để giao diện không bao giờ bị Not Responding."""
    if os.name == "nt":
        try:
            handle = ctypes.windll.kernel32.GetCurrentThread()
            ctypes.windll.kernel32.SetThreadPriority(handle, -1)  # THREAD_PRIORITY_BELOW_NORMAL
        except Exception:
            pass


def _can_use_cuda_safely() -> bool:
    """
    Kiểm tra thực sự máy có đủ GPU NVIDIA + thư viện CUDA 12 (cublas64_12.dll, cublasLt64_12.dll) hay không.
    Tránh lỗi 'Library cublas64_12.dll is not found or cannot be loaded'.
    """
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:
        return False

    if os.name == "nt":
        for dll_name in ("cublas64_12.dll", "cublasLt64_12.dll"):
            try:
                ctypes.WinDLL(dll_name)
            except OSError:
                return False
    return True


def _safe_cpu_threads() -> int:
    """Chừa lại ít nhất 1-2 luồng CPU cho Windows & giao diện WebView2 luôn mượt mà."""
    cores = os.cpu_count() or 4
    if cores <= 2:
        return 1
    if cores <= 4:
        return 2
    return min(6, cores - 2)


def _run_whisper_pass(
    audio_path: str,
    model_size: str,
    language: Optional[str],
    selected_device: str,
    compute_type: str,
    vad_filter: bool,
    progress_cb: Optional[Callable[[int, str], None]],
) -> List[Dict]:
    from faster_whisper import WhisperModel

    cpu_threads = _safe_cpu_threads()
    if progress_cb:
        progress_cb(
            12,
            f"Đang nạp Whisper ({model_size}) trên {selected_device.upper()} ({compute_type})...",
        )

    model = WhisperModel(
        model_size,
        device=selected_device,
        compute_type=compute_type,
        cpu_threads=cpu_threads,
        num_workers=1,
    )

    if progress_cb:
        progress_cb(18, f"Đang phân tích giọng nói trên {selected_device.upper()}...")

    lang_arg = None if (not language or language == "auto") else language
    segments, info = model.transcribe(
        audio_path,
        language=lang_arg,
        vad_filter=vad_filter,
        vad_parameters=dict(min_silence_duration_ms=400),
        beam_size=5,
    )

    total_dur = max(float(getattr(info, "duration", 0.0) or 1.0), 1.0)
    results: List[Dict] = []
    idx = 1
    for seg in segments:
        txt = (seg.text or "").strip()
        if not txt:
            continue
        results.append({
            "id": idx,
            "start": round(float(seg.start), 3),
            "end": round(float(seg.end), 3),
            "original": txt,
            "translated": "",
            "audio_file": "",
            "audio_duration": 0.0,
            "fit_speed": 1.0,
            "approved": False,
        })
        idx += 1
        if progress_cb:
            pct = min(96, 18 + int((float(seg.end) / total_dur) * 78))
            progress_cb(pct, f"Đã tách {len(results)} câu thoại ({format_short_time(seg.end)})...")
    return results


def transcribe_audio_whisper(
    audio_path: str,
    model_size: str = "small",
    language: Optional[str] = None,
    device: str = "auto",
    vad_filter: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> List[Dict]:
    _lower_current_thread_priority()

    if progress_cb:
        progress_cb(6, f"Đang kiểm tra phần cứng & chuẩn bị Whisper ({model_size})...")

    try:
        import faster_whisper  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "Chưa cài đặt thư viện 'faster-whisper'. Hãy chạy lại file 1_CAI_DAT_VA_CHAY.bat."
        ) from e

    use_cuda = False
    if device == "cuda":
        use_cuda = _can_use_cuda_safely()
    elif device == "auto":
        use_cuda = _can_use_cuda_safely()

    if use_cuda:
        try:
            results = _run_whisper_pass(
                audio_path=audio_path,
                model_size=model_size,
                language=language,
                selected_device="cuda",
                compute_type="float16",
                vad_filter=vad_filter,
                progress_cb=progress_cb,
            )
            if progress_cb:
                progress_cb(100, f"Hoàn tất tách {len(results)} câu thoại (GPU CUDA)!")
            return results
        except Exception as exc:
            err_lower = str(exc).lower()
            is_gpu_dll_err = any(
                k in err_lower
                for k in ("cublas", "cudnn", "cuda", "dll", "cannot be loaded", "float16", "out of memory")
            )
            if not is_gpu_dll_err:
                raise
            if progress_cb:
                progress_cb(10, "Không tải được thư viện CUDA 12 trên máy -> tự động chuyển sang CPU (int8)...")

    # Chạy an toàn 100% trên CPU int8 (không cần cài CUDA Toolkit)
    results = _run_whisper_pass(
        audio_path=audio_path,
        model_size=model_size,
        language=language,
        selected_device="cpu",
        compute_type="int8",
        vad_filter=vad_filter,
        progress_cb=progress_cb,
    )
    if progress_cb:
        progress_cb(100, f"Hoàn tất tách {len(results)} câu thoại (CPU)!")
    return results
