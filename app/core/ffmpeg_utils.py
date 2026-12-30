import array
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Callable, Tuple


def get_ffmpeg_exe() -> str:
    """Tìm ffmpeg.exe ưu tiên thư mục đi kèm -> PATH hệ thống -> imageio_ffmpeg."""
    base_paths = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        base_paths.extend([
            os.path.join(exe_dir, "bin", "ffmpeg.exe"),
            os.path.join(exe_dir, "ffmpeg.exe"),
            os.path.join(getattr(sys, "_MEIPASS", exe_dir), "ffmpeg.exe"),
        ])
    else:
        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        base_paths.extend([
            os.path.join(root_dir, "bin", "ffmpeg.exe"),
            os.path.join(root_dir, "ffmpeg.exe"),
        ])

    for p in base_paths:
        if os.path.isfile(p):
            return p

    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff

    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass

    raise FileNotFoundError(
        "Không tìm thấy FFmpeg. Hãy chạy 1_CAI_DAT_VA_CHAY.bat để cài imageio-ffmpeg hoặc đặt ffmpeg.exe vào thư mục bin/."
    )


def _creation_flags() -> int:
    if os.name == "nt":
        return subprocess.CREATE_NO_WINDOW
    return 0


def probe_video_info(video_path: str) -> Dict:
    """Lấy thông số video (rộng, cao, thời lượng, fps, có âm thanh) chỉ cần ffmpeg."""
    ffmpeg = get_ffmpeg_exe()
    cmd = [ffmpeg, "-i", video_path]
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="ignore",
        creationflags=_creation_flags(),
    )
    info_txt = proc.stderr

    duration = 0.0
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info_txt)
    if m_dur:
        duration = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))

    width, height = 1920, 1080
    m_res = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", info_txt)
    if m_res:
        width, height = int(m_res.group(1)), int(m_res.group(2))

    fps = 30.0
    m_fps = re.search(r"(\d+(?:\.\d+)?)\s*fps", info_txt)
    if m_fps:
        try:
            fps = float(m_fps.group(1))
        except Exception:
            fps = 30.0

    has_audio = "Audio:" in info_txt
    file_size_mb = round(os.path.getsize(video_path) / (1024 * 1024), 2) if os.path.exists(video_path) else 0.0

    return {
        "path": video_path,
        "filename": os.path.basename(video_path),
        "width": width,
        "height": height,
        "duration": round(duration, 3),
        "fps": round(fps, 2),
        "has_audio": has_audio,
        "size_mb": file_size_mb,
    }


def extract_audio_for_asr(video_path: str, out_wav: str, enhance_speech: bool = True) -> str:
    """
    Trích xuất âm thanh 16kHz mono tối ưu cho AI Whisper:
    - Lọc bỏ tiếng ù trầm dưới 90Hz & rít trên 7800Hz.
    - Nâng nhẹ âm lượng giọng thoại nhỏ bị chìm trong nhạc nền (dynaudnorm) giúp Whisper không bỏ sót câu.
    - Tự dự phòng sang trích xuất thô nếu nguồn âm thanh có định dạng đặc biệt.
    """
    ffmpeg = get_ffmpeg_exe()
    os.makedirs(os.path.dirname(out_wav), exist_ok=True)

    if enhance_speech:
        speech_af = "highpass=f=90,lowpass=f=7800,dynaudnorm=f=200:g=15:p=0.9:m=6:s=5"
        cmd_enh = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", video_path,
            "-vn", "-af", speech_af,
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            out_wav,
        ]
        res_enh = subprocess.run(
            cmd_enh,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_creation_flags(),
        )
        if res_enh.returncode == 0 and os.path.isfile(out_wav) and os.path.getsize(out_wav) > 1000:
            return out_wav

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", video_path,
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        out_wav,
    ]
    res = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_creation_flags(),
    )
    if res.returncode != 0:
        raise RuntimeError(f"Lỗi tách âm thanh từ video: {res.stderr.decode('utf-8', 'ignore')[-400:]}")
    return out_wav


def _build_atempo_chain(factor: float) -> str:
    """Chuyển hệ số tốc độ thành chuỗi bộ lọc atempo hợp lệ cho FFmpeg (mỗi bậc từ 0.5 đến 2.0)."""
    parts = []
    f = float(factor)
    while f > 2.0:
        parts.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        parts.append("atempo=0.5")
        f /= 0.5
    parts.append(f"atempo={f:.4f}")
    return ",".join(parts)


def trim_pcm16_silence(
    raw_pcm: bytes,
    sample_rate: int = 24000,
    threshold: int = 160,
    lead_pad_ms: int = 15,
    tail_pad_ms: int = 25,
) -> Tuple[bytes, float, float]:
    """Cắt chính xác khoảng lặng thừa đầu/cuối câu trên PCM 16-bit mono."""
    if not raw_pcm:
        return b"", 0.0, 0.0

    if len(raw_pcm) % 2 != 0:
        raw_pcm = raw_pcm[:-1]

    samples = array.array("h")
    samples.frombytes(raw_pcm)
    n = len(samples)
    if n == 0:
        return b"", 0.0, 0.0

    raw_dur = n / float(sample_rate)

    first_active = -1
    for i in range(n):
        v = samples[i]
        if v > threshold or v < -threshold:
            first_active = i
            break

    if first_active == -1:
        return raw_pcm, raw_dur, raw_dur

    last_active = n - 1
    for i in range(n - 1, first_active - 1, -1):
        v = samples[i]
        if v > threshold or v < -threshold:
            last_active = i
            break

    lead_samples = int((lead_pad_ms / 1000.0) * sample_rate)
    tail_samples = int((tail_pad_ms / 1000.0) * sample_rate)
    s_idx = max(0, first_active - lead_samples)
    e_idx = min(n, last_active + tail_samples + 1)

    if e_idx <= s_idx:
        return raw_pcm, raw_dur, raw_dur

    trimmed = samples[s_idx:e_idx]
    trimmed_dur = len(trimmed) / float(sample_rate)
    return trimmed.tobytes(), raw_dur, trimmed_dur


def decode_audio_to_trimmed_pcm(
    audio_path: str,
    sample_rate: int = 24000,
    trim_silence: bool = True,
) -> Tuple[bytes, float, float]:
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg, "-v", "error", "-i", audio_path,
        "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1",
    ]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_creation_flags())
    raw = p.stdout
    if not raw:
        return b"", 0.0, 0.0
    if trim_silence:
        return trim_pcm16_silence(raw, sample_rate=sample_rate)
    dur = len(raw) / float(2 * sample_rate)
    return raw, dur, dur


def fit_audio_to_duration(
    raw_audio_path: str,
    out_mp3_path: str,
    target_duration: Optional[float] = None,
    auto_fit: bool = True,
    max_speed: float = 2.5,
    trim_silence: bool = True,
    vocal_filter: str = "",
) -> Dict[str, float]:
    """Cắt khoảng lặng thừa + tự động nén tốc độ (giữ cao độ qua atempo) khớp khung sub."""
    ffmpeg = get_ffmpeg_exe()
    sr = 24000
    pcm, raw_dur, trimmed_dur = decode_audio_to_trimmed_pcm(
        raw_audio_path, sample_rate=sr, trim_silence=trim_silence
    )
    if not pcm or trimmed_dur <= 0.01:
        if os.path.abspath(raw_audio_path) != os.path.abspath(out_mp3_path):
            shutil.copyfile(raw_audio_path, out_mp3_path)
        return {
            "raw_duration": round(raw_dur, 3),
            "trimmed_duration": round(trimmed_dur, 3),
            "final_duration": round(raw_dur, 3),
            "speed": 1.0,
        }

    applied_speed = 1.0
    if auto_fit and target_duration and target_duration > 0.18:
        safe_target = max(0.18, float(target_duration) - 0.02)
        if trimmed_dur > safe_target * 1.01:
            needed = trimmed_dur / safe_target
            applied_speed = min(max(1.0, float(max_speed)), needed)

    os.makedirs(os.path.dirname(os.path.abspath(out_mp3_path)), exist_ok=True)
    tmp_out = out_mp3_path + ".fit_tmp.mp3"

    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-f", "s16le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0",
    ]
    a_filters = []
    if vocal_filter and vocal_filter.strip():
        a_filters.append(vocal_filter.strip())
    if applied_speed > 1.01:
        a_filters.append(_build_atempo_chain(applied_speed))
    if a_filters:
        cmd.extend(["-filter:a", ",".join(a_filters)])
    cmd.extend(["-c:a", "libmp3lame", "-b:a", "128k", "-ar", str(sr), tmp_out])

    proc = subprocess.run(
        cmd,
        input=pcm,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_creation_flags(),
    )

    if proc.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 100:
        os.replace(tmp_out, out_mp3_path)
        final_dur = trimmed_dur / applied_speed
    else:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except Exception:
                pass
        if os.path.abspath(raw_audio_path) != os.path.abspath(out_mp3_path):
            shutil.copyfile(raw_audio_path, out_mp3_path)
        final_dur = trimmed_dur
        applied_speed = 1.0

    return {
        "raw_duration": round(raw_dur, 3),
        "trimmed_duration": round(trimmed_dur, 3),
        "final_duration": round(final_dur, 3),
        "speed": round(applied_speed, 2),
    }


def _decode_clip_to_pcm16(
    ffmpeg: str,
    clip_path: str,
    sample_rate: int,
    max_duration: Optional[float],
    auto_fit: bool,
    max_speed: float = 2.5,
) -> bytes:
    cmd_raw = [
        ffmpeg, "-v", "error", "-i", clip_path,
        "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1",
    ]
    p = subprocess.run(cmd_raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_creation_flags())
    raw = p.stdout
    if not raw:
        return b""

    trimmed, _, actual_dur = trim_pcm16_silence(raw, sample_rate=sample_rate, threshold=140, lead_pad_ms=12, tail_pad_ms=20)
    if not trimmed:
        trimmed = raw
        actual_dur = len(raw) / float(2 * sample_rate)

    if not auto_fit or not max_duration or max_duration <= 0.15:
        return trimmed

    safe_target = max(0.18, float(max_duration) - 0.02)
    if actual_dur > safe_target * 1.02:
        factor = min(max(1.0, float(max_speed)), actual_dur / safe_target)
        if factor > 1.02:
            atempo = _build_atempo_chain(factor)
            cmd_fast = [
                ffmpeg, "-v", "error",
                "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
                "-filter:a", atempo,
                "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1",
            ]
            p2 = subprocess.run(
                cmd_fast,
                input=trimmed,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_creation_flags(),
            )
            if p2.stdout:
                return p2.stdout
    return trimmed


def build_master_dub_wav(
    subtitles: List[Dict],
    total_duration: float,
    out_wav: str,
    auto_fit: bool = True,
    max_speed: float = 2.5,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> bool:
    """Trộn hàng nghìn đoạn lồng tiếng vào 1 file WAV master chuẩn xác từng mili-giây."""
    ffmpeg = get_ffmpeg_exe()
    valid_subs = [s for s in subtitles if s.get("audio_file") and os.path.isfile(s["audio_file"])]
    if not valid_subs:
        return False

    valid_subs.sort(key=lambda x: float(x["start"]))
    sr = 44100
    last_end = max([float(s["end"]) for s in valid_subs] + [float(total_duration)]) + 3.0
    total_samples = int(math.ceil(last_end * sr))
    master = array.array("h", [0]) * total_samples

    jobs = []
    for i, s in enumerate(valid_subs):
        sub_slot = max(0.25, float(s["end"]) - float(s["start"]))
        if i + 1 < len(valid_subs):
            gap_to_next = max(0.22, float(valid_subs[i + 1]["start"]) - float(s["start"]) - 0.03)
            allowed = min(sub_slot, gap_to_next)
        else:
            allowed = sub_slot
        jobs.append((s, max(0.22, allowed)))

    decoded_map: Dict[int, Tuple[float, bytes]] = {}
    total_jobs = len(jobs)

    def _task(item):
        sub, allowed = item
        pcm = _decode_clip_to_pcm16(ffmpeg, sub["audio_file"], sr, allowed, auto_fit, max_speed)
        return sub["id"], float(sub["start"]), pcm

    done = 0
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
        for sub_id, start_sec, pcm in ex.map(_task, jobs):
            if pcm:
                decoded_map[sub_id] = (start_sec, pcm)
            done += 1
            if progress_cb and (done % 15 == 0 or done == total_jobs):
                pct = 5 + int((done / total_jobs) * 25)
                progress_cb(pct, f"Đang trộn giọng lồng tiếng ({done}/{total_jobs} câu)...")

    for sub in valid_subs:
        entry = decoded_map.get(sub["id"])
        if not entry:
            continue
        start_sec, pcm = entry
        start_idx = max(0, int(round(start_sec * sr)))
        clip_arr = array.array("h")
        clip_arr.frombytes(pcm)
        clip_len = len(clip_arr)
        end_idx = min(total_samples, start_idx + clip_len)
        for j in range(end_idx - start_idx):
            mixed = master[start_idx + j] + clip_arr[j]
            if mixed > 32767:
                mixed = 32767
            elif mixed < -32768:
                mixed = -32768
            master[start_idx + j] = mixed

    os.makedirs(os.path.dirname(out_wav), exist_ok=True)
    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(master.tobytes())
    return True


def resolve_keep_ranges_and_remap_subs(
    video_segments: Optional[List[Dict]],
    subtitles: List[Dict],
    total_duration: float,
) -> Tuple[Optional[List[Tuple[float, float]]], List[Dict], float]:
    """Tính khoảng thời gian giữ lại khi cắt đoạn trên Timeline và tự dịch mốc phụ đề."""
    if not video_segments:
        return None, subtitles, total_duration

    has_deleted = any(bool(seg.get("deleted")) for seg in video_segments)
    if not has_deleted:
        return None, subtitles, total_duration

    kept_raw = []
    for seg in sorted(video_segments, key=lambda x: float(x.get("start", 0.0))):
        if seg.get("deleted"):
            continue
        s = max(0.0, float(seg.get("start", 0.0)))
        e = min(total_duration, float(seg.get("end", total_duration)))
        if e - s >= 0.05:
            if kept_raw and abs(s - kept_raw[-1][1]) < 0.02:
                kept_raw[-1] = (kept_raw[-1][0], e)
            else:
                kept_raw.append((s, e))

    if not kept_raw:
        raise ValueError("Bạn đã đánh dấu cắt bỏ toàn bộ video! Hãy giữ lại ít nhất 1 đoạn hình.")

    mapped_blocks = []
    cursor = 0.0
    for ks, ke in kept_raw:
        dur = ke - ks
        mapped_blocks.append((ks, ke, cursor))
        cursor += dur
    new_total_dur = max(0.1, round(cursor, 3))

    remapped_subs = []
    for sub in subtitles:
        orig_s = float(sub.get("start", 0.0))
        orig_e = float(sub.get("end", orig_s + 0.5))
        best_overlap = 0.0
        best_span = None
        for ks, ke, new_offset in mapped_blocks:
            ov_s = max(orig_s, ks)
            ov_e = min(orig_e, ke)
            if ov_e - ov_s > best_overlap:
                best_overlap = ov_e - ov_s
                best_span = (new_offset + (ov_s - ks), new_offset + (ov_e - ks))
        if best_span and (best_span[1] - best_span[0]) >= 0.12:
            cloned = dict(sub)
            cloned["start"] = round(best_span[0], 3)
            cloned["end"] = round(best_span[1], 3)
            remapped_subs.append(cloned)

    remapped_subs.sort(key=lambda x: float(x["start"]))
    return kept_raw, remapped_subs, new_total_dur


def _hex_to_ass_color(hex_color: str, alpha_hex: str = "00") -> str:
    h = (hex_color or "#FFFFFF").strip().lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha_hex}{b}{g}{r}".upper()


def _format_ass_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    cs_total = int(round(seconds * 100))
    hours = cs_total // 360000
    cs_total %= 360000
    minutes = cs_total // 6000
    cs_total %= 6000
    secs = cs_total // 100
    cs = cs_total % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def generate_ass_file(
    subtitles: List[Dict],
    out_ass: str,
    width: int,
    height: int,
    style: Dict,
) -> str:
    font_name = style.get("font_name", "Arial")
    font_size = int(style.get("font_size", max(28, int(height * 0.042))))
    primary = _hex_to_ass_color(style.get("color", "#FFFFFF"), "00")
    outline_col = _hex_to_ass_color(style.get("outline_color", "#000000"), "00")
    outline_w = float(style.get("outline_width", 2.5))
    use_box = bool(style.get("bg_box", False))
    border_style = 3 if use_box else 1
    back_alpha = "66" if use_box else "80"
    back_col = _hex_to_ass_color(style.get("bg_color", "#000000"), back_alpha)
    bold = -1 if style.get("bold", True) else 0
    margin_v_pct = float(style.get("margin_bottom_pct", 6.0))
    margin_v = max(10, int(height * (margin_v_pct / 100.0)))
    margin_lr = max(20, int(width * 0.04))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary},&H000000FF,{outline_col},{back_col},{bold},0,0,0,100,100,0,0,{border_style},{outline_w:.1f},1.0,2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for sub in subtitles:
        txt = (sub.get("translated") or "").strip()
        if not txt:
            continue
        safe_txt = txt.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        lines.append(
            f"Dialogue: 0,{_format_ass_time(sub['start'])},{_format_ass_time(sub['end'])},Default,,0,0,0,,{safe_txt}\n"
        )

    os.makedirs(os.path.dirname(out_ass), exist_ok=True)
    with open(out_ass, "w", encoding="utf-8-sig") as f:
        f.writelines(lines)
    return out_ass


def _find_windows_font(font_name: str = "Arial") -> Optional[str]:
    win_fonts = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
    candidates = {
        "Arial": ["arialbd.ttf", "arial.ttf"],
        "Tahoma": ["tahomabd.ttf", "tahoma.ttf"],
        "Segoe UI": ["segoeuib.ttf", "segoeui.ttf"],
        "Times New Roman": ["timesbd.ttf", "times.ttf"],
    }
    for fn in candidates.get(font_name, ["arialbd.ttf", "arial.ttf"]):
        p = os.path.join(win_fonts, fn)
        if os.path.isfile(p):
            return p
    return None


def _is_nvenc_available(ffmpeg: str) -> bool:
    """Kiểm tra nhanh trong <= 6 giây xem máy có hỗ trợ GPU NVIDIA NVENC thực sự hay không."""
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1:r=25",
        "-c:v", "h264_nvenc", "-preset", "fast", "-pix_fmt", "yuv420p",
        "-f", "null", "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=6,
            creationflags=_creation_flags(),
        )
        return res.returncode == 0
    except Exception:
        return False


def _parse_ffmpeg_progress_sec(line: str) -> Optional[float]:
    """Trích mốc giây đang render từ cả dòng -progress (out_time_us/ms/out_time) lẫn dòng stderr."""
    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
        val = line.split("=", 1)[1].strip()
        if val and val != "N/A":
            try:
                return max(0.0, int(val) / 1_000_000.0)
            except Exception:
                return None
    elif line.startswith("out_time="):
        val = line.split("=", 1)[1].strip()
        m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", val)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    else:
        m = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return None


def export_final_video(
    project: Dict,
    output_path: str,
    work_dir: str,
    export_opts: Dict,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> str:
    ffmpeg = get_ffmpeg_exe()
    video_info = project.get("video") or {}
    video_path = video_info.get("path")
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError("Chưa chọn file video nguồn hợp lệ.")

    width = int(video_info.get("width", 1920))
    height = int(video_info.get("height", 1080))
    orig_duration = max(float(video_info.get("duration", 1.0)), 1.0)
    has_orig_audio = bool(video_info.get("has_audio", True))
    raw_subtitles = project.get("subtitles") or []
    video_segments = project.get("video_segments") or []
    overlays = project.get("overlays") or {}
    sub_style = project.get("subtitle_style") or {}
    audio_mix = project.get("audio_mix") or {}
    settings = project.get("settings") or {}

    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    # 0. Xử lý cắt ghép đoạn video nếu người dùng có cắt bỏ đoạn trên Timeline
    keep_ranges, subtitles, duration = resolve_keep_ranges_and_remap_subs(
        video_segments=video_segments,
        subtitles=raw_subtitles,
        total_duration=orig_duration,
    )

    # 1. Trộn âm thanh lồng tiếng thành WAV master
    if progress_cb:
        progress_cb(3, "Đang chuẩn bị rãnh âm thanh lồng tiếng...")
    dub_wav = os.path.join(work_dir, "dub_master.wav")
    max_spd = float(export_opts.get("max_audio_speed", settings.get("max_audio_speed", 2.5)))
    has_dub = build_master_dub_wav(
        subtitles=subtitles,
        total_duration=duration,
        out_wav=dub_wav,
        auto_fit=bool(export_opts.get("auto_fit_audio", True)),
        max_speed=max_spd,
        progress_cb=progress_cb,
    )

    # 2. Tạo file phụ đề .ass nếu người dùng bật đốt phụ đề
    burn_subs = bool(export_opts.get("burn_subtitles", sub_style.get("enabled", True)))
    ass_rel_name = "export_subs.ass"
    ass_full_path = os.path.join(work_dir, ass_rel_name)
    has_ass = False
    if burn_subs and any((s.get("translated") or "").strip() for s in subtitles):
        generate_ass_file(subtitles, ass_full_path, width, height, sub_style)
        has_ass = True

    # 3. Kiểm tra thực tế bộ mã hóa GPU NVIDIA NVENC trước khi chạy render
    encoder = export_opts.get("encoder", "libx264")
    if encoder == "h264_nvenc":
        if progress_cb:
            progress_cb(31, "Đang kiểm tra phần cứng GPU NVIDIA (NVENC)...")
        if not _is_nvenc_available(ffmpeg):
            encoder = "libx264"
            if progress_cb:
                progress_cb(32, "GPU NVENC không khả dụng trên máy này, tự chuyển sang CPU (libx264)...")

    # 4. Dựng FFmpeg command & filter_complex
    inputs = ["-i", video_path]
    next_idx = 1

    dub_input_idx = None
    if has_dub:
        inputs.extend(["-i", dub_wav])
        dub_input_idx = next_idx
        next_idx += 1

    logo_cfg = overlays.get("logo") or {}
    logo_input_idx = None
    if logo_cfg.get("enabled") and logo_cfg.get("path") and os.path.isfile(logo_cfg["path"]):
        inputs.extend(["-i", logo_cfg["path"]])
        logo_input_idx = next_idx
        next_idx += 1

    vf_steps = []
    cur_v = "0:v"
    cur_orig_a = "0:a"
    step_id = 0

    if keep_ranges:
        concat_inputs = []
        for idx_r, (ks, ke) in enumerate(keep_ranges):
            vf_steps.append(f"[0:v]trim=start={ks:.3f}:end={ke:.3f},setpts=PTS-STARTPTS[vk{idx_r}]")
            if has_orig_audio:
                vf_steps.append(f"[0:a]atrim=start={ks:.3f}:end={ke:.3f},asetpts=PTS-STARTPTS[ak{idx_r}]")
                concat_inputs.append(f"[vk{idx_r}][ak{idx_r}]")
            else:
                concat_inputs.append(f"[vk{idx_r}]")

        if len(keep_ranges) == 1:
            cur_v = "vk0"
            if has_orig_audio:
                cur_orig_a = "ak0"
        else:
            if has_orig_audio:
                vf_steps.append(f"{''.join(concat_inputs)}concat=n={len(keep_ranges)}:v=1:a=1[vcut][acut]")
                cur_v = "vcut"
                cur_orig_a = "acut"
            else:
                vf_steps.append(f"{''.join(concat_inputs)}concat=n={len(keep_ranges)}:v=1:a=0[vcut]")
                cur_v = "vcut"

    def _add_blur_or_box(x_pct, y_pct, w_pct, h_pct, mode, strength):
        nonlocal cur_v, step_id
        x = max(0, min(width - 2, int(round(width * x_pct))))
        y = max(0, min(height - 2, int(round(height * y_pct))))
        w = max(8, min(width - x, int(round(width * w_pct))))
        h = max(8, min(height - y, int(round(height * h_pct))))
        w = max(8, w - (w % 2))
        h = max(8, h - (h % 2))
        if mode == "black":
            alpha = max(0.1, min(1.0, float(strength) / 100.0))
            out_lbl = f"v{step_id}"
            step_id += 1
            vf_steps.append(f"[{cur_v}]drawbox=x={x}:y={y}:w={w}:h={h}:color=black@{alpha:.2f}:t=fill[{out_lbl}]")
            cur_v = out_lbl
        else:
            radius = max(2, min(20, int(round((float(strength) / 100.0) * 16))))
            max_r = max(1, min(w, h) // 4 - 2)
            radius = min(radius, max_r)
            b_lbl = f"vb{step_id}"
            c_lbl = f"vc{step_id}"
            out_lbl = f"v{step_id}"
            step_id += 1
            vf_steps.append(
                f"[{cur_v}]split=2[{b_lbl}][{c_lbl}];"
                f"[{c_lbl}]crop={w}:{h}:{x}:{y},boxblur={radius}:2[{c_lbl}b];"
                f"[{b_lbl}][{c_lbl}b]overlay={x}:{y}[{out_lbl}]"
            )
            cur_v = out_lbl

    sub_mask = overlays.get("sub_mask") or {}
    if sub_mask.get("mode") in ("blur", "black"):
        _add_blur_or_box(
            x_pct=float(sub_mask.get("x_pct", 0.0)),
            y_pct=float(sub_mask.get("y_pct", 0.84)),
            w_pct=float(sub_mask.get("w_pct", 1.0)),
            h_pct=float(sub_mask.get("h_pct", 0.11)),
            mode=sub_mask.get("mode"),
            strength=float(sub_mask.get("strength", 80)),
        )

    for m in (overlays.get("masks") or []):
        if m.get("enabled", True):
            _add_blur_or_box(
                x_pct=float(m.get("x_pct", 0.05)),
                y_pct=float(m.get("y_pct", 0.05)),
                w_pct=float(m.get("w_pct", 0.15)),
                h_pct=float(m.get("h_pct", 0.08)),
                mode=m.get("mode", "blur"),
                strength=float(m.get("strength", 85)),
            )

    if logo_input_idx is not None:
        lx = int(round(width * float(logo_cfg.get("x_pct", 0.03))))
        ly = int(round(height * float(logo_cfg.get("y_pct", 0.03))))
        lw = max(16, int(round(width * float(logo_cfg.get("w_pct", 0.12)))))
        l_op = max(0.05, min(1.0, float(logo_cfg.get("opacity", 100)) / 100.0))
        lg_lbl = f"lg{step_id}"
        out_lbl = f"v{step_id}"
        step_id += 1
        vf_steps.append(
            f"[{logo_input_idx}:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa={l_op:.2f}[{lg_lbl}];"
            f"[{cur_v}][{lg_lbl}]overlay={lx}:{ly}[{out_lbl}]"
        )
        cur_v = out_lbl

    wm_cfg = overlays.get("watermark") or {}
    wm_text = (wm_cfg.get("text") or "").strip()
    if wm_cfg.get("enabled") and wm_text:
        wx = int(round(width * float(wm_cfg.get("x_pct", 0.5))))
        wy = int(round(height * float(wm_cfg.get("y_pct", 0.65))))
        w_size = max(14, int(wm_cfg.get("font_size", 32)))
        w_color = (wm_cfg.get("color", "#FFFFFF")).strip()
        w_alpha = max(0.1, min(1.0, float(wm_cfg.get("opacity", 75)) / 100.0))
        safe_wm = wm_text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        font_file = _find_windows_font("Arial")
        font_arg = ""
        if font_file:
            ff_escaped = font_file.replace("\\", "/").replace(":", "\\:")
            font_arg = f":fontfile='{ff_escaped}'"
        out_lbl = f"v{step_id}"
        step_id += 1
        vf_steps.append(
            f"[{cur_v}]drawtext=text='{safe_wm}'{font_arg}:fontsize={w_size}:fontcolor={w_color}@{w_alpha:.2f}:"
            f"borderw=2:bordercolor=black@0.6:x={wx}-text_w/2:y={wy}-text_h/2[{out_lbl}]"
        )
        cur_v = out_lbl

    if has_ass:
        out_lbl = f"v{step_id}"
        step_id += 1
        vf_steps.append(f"[{cur_v}]ass='{ass_rel_name}'[{out_lbl}]")
        cur_v = out_lbl

    # 5. Audio mixing filter
    af_steps = []
    audio_map = None
    mix_mode = audio_mix.get("mode", "keep_orig")
    orig_vol = max(0.0, min(2.0, float(audio_mix.get("orig_volume", 0.25))))
    dub_vol = max(0.0, min(3.0, float(audio_mix.get("dub_volume", 1.15))))

    if mix_mode == "orig_only" or not has_dub:
        if has_orig_audio:
            af_steps.append(f"[{cur_orig_a}]volume={orig_vol:.2f}[aout]")
            audio_map = "[aout]"
    elif mix_mode == "mute_orig" or not has_orig_audio:
        af_steps.append(f"[{dub_input_idx}:a]volume={dub_vol:.2f}[aout]")
        audio_map = "[aout]"
    elif mix_mode == "karaoke_bgm":
        af_steps.append(
            f"[{cur_orig_a}]pan=stereo|c0=c0-0.85*c1|c1=c1-0.85*c0,volume={orig_vol:.2f}[abgm];"
            f"[{dub_input_idx}:a]volume={dub_vol:.2f}[adub];"
            f"[abgm][adub]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
        audio_map = "[aout]"
    else:
        af_steps.append(
            f"[{cur_orig_a}]volume={orig_vol:.2f}[aorig];"
            f"[{dub_input_idx}:a]volume={dub_vol:.2f}[adub];"
            f"[aorig][adub]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
        audio_map = "[aout]"

    all_filters = vf_steps + af_steps
    crf = str(export_opts.get("crf", 21))
    preset = export_opts.get("preset", "fast")

    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"] + inputs
    if all_filters:
        cmd.extend(["-filter_complex", ";".join(all_filters)])

    if cur_v == "0:v":
        cmd.extend(["-map", "0:v"])
    else:
        cmd.extend(["-map", f"[{cur_v}]"])

    if audio_map:
        cmd.extend(["-map", audio_map])

    if encoder == "h264_nvenc":
        cmd.extend(["-c:v", "h264_nvenc", "-preset", "fast", "-cq", crf, "-pix_fmt", "yuv420p"])
    else:
        cmd.extend(["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p"])

    if audio_map:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "44100"])

    cmd.extend(["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", os.path.abspath(output_path)])

    if progress_cb:
        progress_cb(33, f"Đang khởi chạy FFmpeg ({encoder}) — vui lòng chờ giây lát...")

    proc = subprocess.Popen(
        cmd,
        cwd=work_dir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="ignore",
        creationflags=_creation_flags(),
    )

    # Đọc song song stderr ở luồng nền để TUYỆT ĐỐI KHÔNG BAO GIỜ bị treo đầy bộ đệm 4KB trên Windows!
    stderr_lines: List[str] = []
    last_reported_pct = [33]

    def _report_sec(cur_sec: float):
        pct = 33 + int(min(1.0, cur_sec / duration) * 65)
        pct = max(last_reported_pct[0], min(98, pct))
        last_reported_pct[0] = pct
        if progress_cb:
            render_pct = int(min(100, (cur_sec / duration) * 100))
            progress_cb(pct, f"Đang render ({encoder}): {render_pct}% ({cur_sec:.1f}s / {duration:.1f}s)")

    def _drain_stderr():
        if not proc.stderr:
            return
        for raw_ln in proc.stderr:
            ln = raw_ln.strip()
            if not ln:
                continue
            stderr_lines.append(ln)
            if len(stderr_lines) > 150:
                stderr_lines.pop(0)
            sec = _parse_ffmpeg_progress_sec(ln)
            if sec is not None:
                _report_sec(sec)

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    if proc.stdout:
        for raw_ln in proc.stdout:
            ln = raw_ln.strip()
            if not ln:
                continue
            sec = _parse_ffmpeg_progress_sec(ln)
            if sec is not None:
                _report_sec(sec)

    ret = proc.wait()
    err_thread.join(timeout=3.0)
    stderr_out = "\n".join(stderr_lines[-25:])

    if ret != 0:
        if encoder == "h264_nvenc":
            if progress_cb:
                progress_cb(34, "GPU NVENC gặp lỗi khi render, tự động chuyển sang CPU (libx264)...")
            fallback_opts = dict(export_opts)
            fallback_opts["encoder"] = "libx264"
            return export_final_video(project, output_path, work_dir, fallback_opts, progress_cb)
        raise RuntimeError(f"FFmpeg xuất video thất bại (mã lỗi {ret}):\n{stderr_out[-600:]}")

    if progress_cb:
        progress_cb(100, f"Xuất video thành công: {os.path.basename(output_path)}")
    return os.path.abspath(output_path)
