import ctypes
import glob
import os
import re
import socket
import sys
import time
from typing import List, Dict, Callable, Optional


LANG_INITIAL_PROMPTS = {
    "zh": "以下是普通话对话，请完整、准确地转录每一句话，使用简体中文和标点符号。",
    "vi": "Đây là hội thoại tiếng Việt, hãy ghi lại đầy đủ và chính xác từng câu thoại có dấu câu.",
    "ja": "これは日本語の会話です。すべてのセリフを正確に書き起こしてください。",
    "ko": "이것은 한국어 대화입니다. 모든 대사를 빠짐없이 정확하게 받아 적어 주세요.",
}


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


def get_whisper_cache_dir() -> str:
    """Lưu model Whisper cố định tại LocalAppData để cài đè bản mới không bao giờ phải tải lại."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        cache_dir = os.path.join(base, "DichVaLongTiengVideo", "Whisper_Models")
    else:
        cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "dich_va_long_tieng_whisper")
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _register_windows_cuda_paths():
    """Nếu máy đã cài CUDA 12 Toolkit hoặc NVIDIA pip packages ở thư mục chuẩn, tự nạp DLL vào PATH."""
    if os.name != "nt":
        return
    patterns = [
        r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.*\bin",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python*\Lib\site-packages\nvidia\cublas\bin"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python*\Lib\site-packages\nvidia\cudnn\bin"),
    ]
    for pat in patterns:
        for folder in glob.glob(pat):
            if os.path.isdir(folder):
                try:
                    os.add_dll_directory(folder)
                except Exception:
                    pass
                if folder not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")


def _can_use_cuda_safely() -> bool:
    """Kiểm tra thực sự máy có đủ GPU NVIDIA + thư viện CUDA 12 (cublas64_12.dll, cublasLt64_12.dll)."""
    _register_windows_cuda_paths()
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


def _optimal_cpu_threads() -> int:
    cores = os.cpu_count() or 4
    if cores <= 2:
        return cores
    return min(8, cores - 1)


def _host_resolvable(hostname: str) -> bool:
    try:
        socket.getaddrinfo(hostname, 443)
        return True
    except Exception:
        return False


def _load_whisper_model_resilient(
    model_size: str,
    selected_device: str,
    compute_type: str,
    cpu_threads: int,
    progress_cb: Optional[Callable[[int, str], None]],
):
    from faster_whisper import WhisperModel

    cache_dir = get_whisper_cache_dir()

    # Tầng 1: Nạp trực tiếp từ ổ cứng (Offline)
    for try_root in (cache_dir, None):
        try:
            kwargs = {
                "device": selected_device,
                "compute_type": compute_type,
                "cpu_threads": cpu_threads,
                "num_workers": 1,
                "local_files_only": True,
            }
            if try_root:
                kwargs["download_root"] = try_root
            if progress_cb:
                progress_cb(12, f"Đang nạp mô hình Whisper ({model_size}) từ ổ cứng (Offline)...")
            return WhisperModel(model_size, **kwargs)
        except Exception:
            continue

    # Tầng 2: Tải 1 lần duy nhất từ mạng (tự động chuyển sang hf-mirror.com nếu DNS lỗi)
    endpoints = [
        ("https://huggingface.co", "huggingface.co"),
        ("https://hf-mirror.com", "hf-mirror.com"),
    ]
    last_err = None

    for endpoint_url, host in endpoints:
        if not _host_resolvable(host):
            last_err = RuntimeError(f"Không phân giải được tên miền {host} ([Errno 11001] getaddrinfo failed)")
            continue
        try:
            os.environ["HF_ENDPOINT"] = endpoint_url
            if progress_cb:
                progress_cb(
                    13,
                    f"Đang tải mô hình Whisper ({model_size}) từ {host} (chỉ tải 1 lần duy nhất)...",
                )
            return WhisperModel(
                model_size,
                device=selected_device,
                compute_type=compute_type,
                cpu_threads=cpu_threads,
                num_workers=1,
                download_root=cache_dir,
                local_files_only=False,
            )
        except Exception as exc:
            last_err = exc
            continue

    err_str = str(last_err or "")
    if "11001" in err_str or "getaddrinfo" in err_str.lower() or "resolve" in err_str.lower():
        raise RuntimeError(
            f"Không thể kết nối máy chủ tải mô hình AI '{model_size}' do lỗi mạng/DNS (Mã 11001).\n\n"
            "Cách khắc phục nhanh:\n"
            "1. Kiểm tra lại kết nối Wi-Fi / mạng dây trên máy tính.\n"
            "2. Đổi DNS máy sang 8.8.8.8 hoặc 1.1.1.1 (hoặc tắt VPN/Proxy đang bật).\n"
            "3. Nếu muốn làm việc hoàn toàn không cần mạng, hãy dùng nút '📥 Nhập SRT'."
        )
    raise RuntimeError(f"Không thể tải mô hình Whisper ({model_size}): {err_str}")


def resolve_vad_config(vad_mode: str, vad_filter: bool = True):
    """
    Cấu hình ngưỡng Silero VAD tương thích mọi phiên bản faster-whisper (>=1.0.0):
    - 'gentle' (Mặc định): ngưỡng thấp 0.22 + đệm rộng 400ms -> giữ trọn câu nói nhỏ và lời thoại trên nhạc nền!
    - 'off': tắt hẳn VAD -> quét 100% toàn bộ video không bỏ sót bất kỳ câu nào.
    - 'strict': lọc mạnh (0.48) khi video quá nhiều tạp âm / nhạc không lời.
    """
    mode = (vad_mode or "").strip().lower()
    if not mode:
        mode = "gentle" if vad_filter else "off"

    if mode == "off":
        return False, None
    elif mode == "strict":
        return True, {
            "threshold": 0.48,
            "min_speech_duration_ms": 220,
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 250,
        }
    else:
        # gentle (High Recall)
        return True, {
            "threshold": 0.22,
            "min_speech_duration_ms": 80,
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 400,
        }


def _clean_and_split_long_segment(start: float, end: float, text: str) -> List[Dict]:
    """
    Nếu Whisper gom 2-3 câu liên tiếp thành 1 khối quá dài (> 7.5 giây) có dấu câu rõ ràng,
    tự động tách nhỏ theo tỷ lệ độ dài ký tự để sub hiển thị gọn và khớp lồng tiếng hơn.
    """
    text = (text or "").strip()
    if not text:
        return []
    dur = max(0.2, end - start)
    if dur <= 7.5 or len(text) < 28:
        return [{"start": round(start, 3), "end": round(end, 3), "text": text}]

    # Tách theo dấu câu kết thúc (hỗ trợ cả dấu câu Trung/Nhật lẫn Latin)
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?\.])\s*", text) if p.strip()]
    if len(parts) <= 1:
        return [{"start": round(start, 3), "end": round(end, 3), "text": text}]

    # Gom các mảnh quá ngắn lại để tránh sinh câu 1-2 chữ
    merged = []
    for p in parts:
        if merged and len(merged[-1]) < 8:
            merged[-1] = (merged[-1] + " " + p).strip()
        else:
            merged.append(p)
    if len(merged) <= 1:
        return [{"start": round(start, 3), "end": round(end, 3), "text": text}]

    total_chars = max(1, sum(len(m) for m in merged))
    out = []
    cur_t = start
    for i, chunk in enumerate(merged):
        if i == len(merged) - 1:
            nxt_t = end
        else:
            chunk_dur = max(0.45, dur * (len(chunk) / total_chars))
            nxt_t = min(end - 0.3, cur_t + chunk_dur)
        if nxt_t > cur_t + 0.15:
            out.append({"start": round(cur_t, 3), "end": round(nxt_t, 3), "text": chunk})
            cur_t = nxt_t
    return out or [{"start": round(start, 3), "end": round(end, 3), "text": text}]


def _run_whisper_pass(
    audio_path: str,
    model_size: str,
    language: Optional[str],
    selected_device: str,
    compute_type: str,
    vad_mode: str,
    vad_filter: bool,
    beam_size: int,
    progress_cb: Optional[Callable[[int, str], None]],
) -> List[Dict]:
    cpu_threads = _optimal_cpu_threads()
    model = _load_whisper_model_resilient(
        model_size=model_size,
        selected_device=selected_device,
        compute_type=compute_type,
        cpu_threads=cpu_threads,
        progress_cb=progress_cb,
    )

    use_vad, vad_params = resolve_vad_config(vad_mode, vad_filter)
    hw_label = "GPU CUDA" if selected_device == "cuda" else f"CPU · {cpu_threads} luồng"
    vad_lbl = "Quét 100%" if not use_vad else ("VAD Nhạy cao" if vad_mode != "strict" else "VAD Lọc mạnh")

    if progress_cb:
        progress_cb(18, f"Đang tách lời thoại ({model_size} · {hw_label} · {vad_lbl})...")

    lang_arg = None if (not language or language == "auto") else language
    init_prompt = LANG_INITIAL_PROMPTS.get(lang_arg) if lang_arg else None
    t0 = time.time()

    transcribe_kwargs = dict(
        language=lang_arg,
        vad_filter=use_vad,
        beam_size=max(1, min(5, int(beam_size))),
        best_of=max(1, min(3, int(beam_size))),
        temperature=[0.0, 0.2, 0.4, 0.6, 0.8],
        compression_ratio_threshold=2.6,
        log_prob_threshold=-1.5,
        no_speech_threshold=0.85,
        condition_on_previous_text=False,
        without_timestamps=False,
    )
    if use_vad and vad_params:
        transcribe_kwargs["vad_parameters"] = vad_params
    if init_prompt:
        transcribe_kwargs["initial_prompt"] = init_prompt

    segments, info = model.transcribe(audio_path, **transcribe_kwargs)

    det_lang = (getattr(info, "language", "") or "").upper()
    det_prob = int(round(float(getattr(info, "language_probability", 0.0) or 0.0) * 100))
    total_dur = max(float(getattr(info, "duration", 0.0) or 1.0), 1.0)
    lang_tag = f"{det_lang} {det_prob}%" if det_lang else ""

    if progress_cb and lang_tag:
        progress_cb(19, f"Đã nhận diện ngôn ngữ: {lang_tag} — đang tách toàn bộ lời thoại...")

    results: List[Dict] = []
    idx = 1
    for seg in segments:
        txt = (seg.text or "").strip()
        if not txt:
            continue
        sub_pieces = _clean_and_split_long_segment(float(seg.start), float(seg.end), txt)
        for piece in sub_pieces:
            results.append({
                "id": idx,
                "start": piece["start"],
                "end": piece["end"],
                "original": piece["text"],
                "translated": "",
                "audio_file": "",
                "audio_duration": 0.0,
                "fit_speed": 1.0,
                "approved": False,
            })
            idx += 1
        if progress_cb:
            pct = min(96, 19 + int((float(seg.end) / total_dur) * 77))
            elapsed = max(0.5, time.time() - t0)
            speed_x = float(seg.end) / elapsed
            progress_cb(
                pct,
                f"Đã tách {len(results)} câu ({format_short_time(seg.end)}/{format_short_time(total_dur)} · {speed_x:.1f}x · {lang_tag})...",
            )

    # Tự động quét dự phòng tắt hẳn VAD nếu chế độ có VAD trả về quá ít câu (< 1 câu / 20 giây)
    if use_vad and total_dur >= 20.0 and len(results) < max(2, int(total_dur / 25.0)):
        if progress_cb:
            progress_cb(20, f"Phát hiện ít câu ({len(results)} câu) do nhạc nền lớn -> Tự động quét lại 100% không lọc VAD...")
        return _run_whisper_pass(
            audio_path=audio_path,
            model_size=model_size,
            language=lang_arg or (det_lang.lower() if det_prob >= 60 else None),
            selected_device=selected_device,
            compute_type=compute_type,
            vad_mode="off",
            vad_filter=False,
            beam_size=beam_size,
            progress_cb=progress_cb,
        )

    return results


def transcribe_audio_whisper(
    audio_path: str,
    model_size: str = "small",
    language: Optional[str] = None,
    device: str = "auto",
    vad_filter: bool = True,
    vad_mode: str = "gentle",
    beam_size: int = 2,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> List[Dict]:
    if progress_cb:
        progress_cb(6, f"Đang kiểm tra phần cứng & chuẩn bị Whisper ({model_size})...")

    try:
        import faster_whisper  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "Chưa cài đặt thư viện 'faster-whisper'. Hãy chạy lại file 1_CAI_DAT_VA_CHAY.bat."
        ) from e

    use_cuda = False
    if device in ("cuda", "auto"):
        use_cuda = _can_use_cuda_safely()

    if use_cuda:
        try:
            results = _run_whisper_pass(
                audio_path=audio_path,
                model_size=model_size,
                language=language,
                selected_device="cuda",
                compute_type="float16",
                vad_mode=vad_mode,
                vad_filter=vad_filter,
                beam_size=beam_size,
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
                progress_cb(10, "Không tải được thư viện CUDA 12 trên máy -> chuyển sang CPU tốc độ cao...")

    results = _run_whisper_pass(
        audio_path=audio_path,
        model_size=model_size,
        language=language,
        selected_device="cpu",
        compute_type="int8",
        vad_mode=vad_mode,
        vad_filter=vad_filter,
        beam_size=beam_size,
        progress_cb=progress_cb,
    )
    if progress_cb:
        progress_cb(100, f"Hoàn tất tách {len(results)} câu thoại!")
    return results
