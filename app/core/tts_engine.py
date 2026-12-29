import asyncio
import os
import re
import time
import unicodedata
from typing import List, Dict, Callable, Optional, Any, Tuple

import requests

from .ffmpeg_utils import decode_audio_to_trimmed_pcm, fit_audio_to_duration

try:
    import certifi
    CA_BUNDLE = certifi.where()
except Exception:
    CA_BUNDLE = True

# Bộ xử lý âm sắc phòng thu FFmpeg cho các giọng kể chuyện / review / TikTok
FILTER_VUIVE_STORY = (
    "highpass=f=85,"
    "equalizer=f=240:t=q:w=1.2:g=2.5,"
    "equalizer=f=3200:t=q:w=1.4:g=3.5,"
    "acompressor=threshold=-18dB:ratio=3:attack=5:release=60:makeup=2dB"
)
FILTER_REVIEW_DEEP = (
    "highpass=f=75,"
    "equalizer=f=180:t=q:w=1.1:g=3.2,"
    "equalizer=f=2800:t=q:w=1.3:g=2.4,"
    "acompressor=threshold=-19dB:ratio=2.8:attack=6:release=80:makeup=1.8dB"
)
FILTER_WARM_STORY = (
    "highpass=f=80,"
    "equalizer=f=220:t=q:w=1.2:g=2.0,"
    "equalizer=f=2600:t=q:w=1.5:g=1.6,"
    "acompressor=threshold=-20dB:ratio=2.2:attack=8:release=90:makeup=1.2dB"
)
FILTER_TIKTOK_CRISP = (
    "highpass=f=100,"
    "equalizer=f=3400:t=q:w=1.3:g=3.6,"
    "acompressor=threshold=-17dB:ratio=3.2:attack=4:release=55:makeup=2.2dB"
)

# Kho giọng đọc mở rộng — tích hợp sẵn giọng mẫu từ video (Nam Bắc kể chuyện vui vẻ)
VOICES_CATALOG = [
    {
        "id": "vn_vuive_story",
        "name": "⭐ Nam Bắc Vui Vẻ (Giọng mẫu Video — Kể chuyện nhanh)",
        "lang": "vi",
        "edge_voice": "vi-VN-NamMinhNeural",
        "base_rate": 14,
        "base_pitch": 4,
        "vocal_filter": FILTER_VUIVE_STORY,
    },
    {
        "id": "vi-VN-HoaiMyNeural",
        "name": "Hoài My (Nữ — Tiếng Việt chuẩn)",
        "lang": "vi",
        "edge_voice": "vi-VN-HoaiMyNeural",
        "base_rate": 0,
        "base_pitch": 0,
        "vocal_filter": "",
    },
    {
        "id": "vi-VN-NamMinhNeural",
        "name": "Nam Minh (Nam — Tiếng Việt chuẩn)",
        "lang": "vi",
        "edge_voice": "vi-VN-NamMinhNeural",
        "base_rate": 0,
        "base_pitch": 0,
        "vocal_filter": "",
    },
    {
        "id": "vn_review_dramatic",
        "name": "Nam Review Phim (Trầm ấm, kịch tính, rõ nhịp)",
        "lang": "vi",
        "edge_voice": "vi-VN-NamMinhNeural",
        "base_rate": 8,
        "base_pitch": -4,
        "vocal_filter": FILTER_REVIEW_DEEP,
    },
    {
        "id": "vn_story_warm",
        "name": "Nữ Kể Chuyện Ấm Áp (Tự nhiên, truyền cảm)",
        "lang": "vi",
        "edge_voice": "vi-VN-HoaiMyNeural",
        "base_rate": 4,
        "base_pitch": -2,
        "vocal_filter": FILTER_WARM_STORY,
    },
    {
        "id": "vn_tiktok_girl",
        "name": "Nữ TikTok Năng Động (Nhanh, trẻ trung, sáng giọng)",
        "lang": "vi",
        "edge_voice": "vi-VN-HoaiMyNeural",
        "base_rate": 16,
        "base_pitch": 5,
        "vocal_filter": FILTER_TIKTOK_CRISP,
    },
    {"id": "en-US-AriaNeural", "name": "Aria (Nữ — Tiếng Anh Mỹ)", "lang": "en"},
    {"id": "en-US-GuyNeural", "name": "Guy (Nam — Tiếng Anh Mỹ)", "lang": "en"},
    {"id": "en-US-JennyNeural", "name": "Jenny (Nữ — Tiếng Anh Mỹ)", "lang": "en"},
    {"id": "zh-CN-XiaoxiaoNeural", "name": "Xiaoxiao (Nữ — Tiếng Trung)", "lang": "zh"},
    {"id": "zh-CN-YunxiNeural", "name": "Yunxi (Nam — Tiếng Trung)", "lang": "zh"},
    {"id": "ja-JP-NanamiNeural", "name": "Nanami (Nữ — Tiếng Nhật)", "lang": "ja"},
    {"id": "ko-KR-SunHiNeural", "name": "SunHi (Nữ — Tiếng Hàn)", "lang": "ko"},
]

_VOICE_MAP = {v["id"]: v for v in VOICES_CATALOG}


def resolve_voice_profile(voice_id: str, user_rate_pct: int, user_pitch_hz: int) -> Tuple[str, int, int, str, str]:
    """Chuyển mã giọng (bao gồm preset giọng mẫu Video) thành (edge_voice, rate_pct, pitch_hz, vocal_filter, lang)."""
    v = _VOICE_MAP.get(voice_id)
    if v:
        edge_v = v.get("edge_voice") or v["id"]
        eff_rate = max(-50, min(95, int(v.get("base_rate", 0)) + int(user_rate_pct)))
        eff_pitch = max(-30, min(30, int(v.get("base_pitch", 0)) + int(user_pitch_hz)))
        v_filter = v.get("vocal_filter", "")
        lang = v.get("lang", "vi")
        return edge_v, eff_rate, eff_pitch, v_filter, lang
    return voice_id or "vi-VN-NamMinhNeural", int(user_rate_pct), int(user_pitch_hz), "", _voice_to_lang_code(voice_id)


def _format_rate(rate_pct: int) -> str:
    rate_pct = max(-50, min(100, int(rate_pct)))
    return f"+{rate_pct}%" if rate_pct >= 0 else f"{rate_pct}%"


def _format_pitch(pitch_hz: int) -> str:
    pitch_hz = max(-30, min(30, int(pitch_hz)))
    return f"+{pitch_hz}Hz" if pitch_hz >= 0 else f"{pitch_hz}Hz"


def _voice_to_lang_code(voice: str) -> str:
    v = (voice or "vi-VN-HoaiMyNeural").strip()
    if "-" in v:
        prefix = v.split("-")[0].lower()
        if prefix == "zh":
            return "zh-CN"
        return prefix
    return "vi"


def sanitize_tts_text(text: str) -> str:
    """Làm sạch ký tự đặc biệt gây lỗi NoAudioReceived ở Edge-TTS."""
    if not text:
        return ""
    s = unicodedata.normalize("NFC", str(text))
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\ufeff]", " ", s)
    s = s.replace("&", " và ").replace("<", " ").replace(">", " ")
    s = re.sub(r"[\[\]\{\}\*\#\~\`\|\^\\_]+", " ", s)
    cleaned_chars = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N", "Z") or ch in ".,!?;:-'\"()/%+–—…":
            cleaned_chars.append(ch)
        else:
            cleaned_chars.append(" ")
    s = "".join(cleaned_chars)
    s = re.sub(r"\s+", " ", s).strip()
    has_alnum = any(unicodedata.category(c)[0] in ("L", "N") for c in s)
    if not has_alnum:
        return ""
    return s


def compute_target_slots(subtitles: List[Dict]) -> Dict[int, float]:
    ordered = sorted(subtitles, key=lambda x: float(x.get("start", 0.0)))
    slots: Dict[int, float] = {}
    for i, s in enumerate(ordered):
        start = float(s.get("start", 0.0))
        end = float(s.get("end", start + 1.0))
        sub_slot = max(0.25, end - start)
        if i + 1 < len(ordered):
            next_start = float(ordered[i + 1].get("start", end))
            gap_to_next = max(0.22, next_start - start - 0.03)
            target = min(sub_slot, gap_to_next)
        else:
            target = sub_slot
        slots[s["id"]] = round(max(0.22, target), 3)
    return slots


def _google_tts_fallback_save(text: str, out_path: str, lang: str = "vi") -> bool:
    clean = sanitize_tts_text(text)
    if not clean:
        return False

    chunks = []
    cur = ""
    for token in re.split(r"(?<=[.,!?;:])\s+|\s+", clean):
        if not token:
            continue
        if len(cur) + len(token) + 1 <= 180:
            cur = (cur + " " + token).strip()
        else:
            if cur:
                chunks.append(cur)
            if len(token) > 180:
                for k in range(0, len(token), 180):
                    chunks.append(token[k : k + 180])
                cur = ""
            else:
                cur = token
    if cur:
        chunks.append(cur)

    if not chunks:
        return False

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://translate.google.com/",
    }
    url = "https://translate.google.com/translate_tts"
    audio_bytes = bytearray()

    for ch in chunks:
        params = {
            "ie": "UTF-8",
            "client": "tw-ob",
            "tl": lang or "vi",
            "q": ch,
        }
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=20, verify=CA_BUNDLE)
        except requests.exceptions.SSLError:
            resp = requests.get(url, params=params, headers=headers, timeout=20, verify=False)
        except Exception:
            return False

        if resp.status_code != 200 or not resp.content or len(resp.content) < 200:
            return False
        audio_bytes.extend(resp.content)

    if len(audio_bytes) < 200:
        return False

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(audio_bytes)
    return True


async def _edge_save_with_retry(text: str, out_path: str, voice: str, rate: str, pitch: str, max_attempts: int = 4):
    import edge_tts

    last_err = None
    for attempt in range(max_attempts):
        use_text = text if attempt < max_attempts - 1 else (text if text[-1] in ".!?" else text + ".")
        use_rate = rate if attempt < max_attempts - 1 else "+0%"
        use_pitch = pitch if attempt < max_attempts - 1 else "+0Hz"
        try:
            comm = edge_tts.Communicate(text=use_text, voice=voice, rate=use_rate, pitch=use_pitch)
            await asyncio.wait_for(comm.save(out_path), timeout=28)
            if os.path.isfile(out_path) and os.path.getsize(out_path) > 250:
                return
            last_err = RuntimeError("File âm thanh Edge-TTS trả về rỗng.")
        except Exception as exc:
            last_err = exc
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except Exception:
                    pass
            await asyncio.sleep(0.8 * (attempt + 1))

    if last_err:
        raise last_err
    raise RuntimeError("Không tạo được file âm thanh Edge-TTS.")


async def _synth_and_sync_one_async(
    text: str,
    out_path: str,
    voice: str,
    base_rate_pct: int,
    pitch_hz: int,
    target_duration: Optional[float],
    auto_fit: bool,
    max_speed: float,
    allow_fallback: bool = True,
    skip_second_edge_call: bool = False,
) -> Dict[str, Any]:
    clean_text = sanitize_tts_text(text)
    if not clean_text:
        raise ValueError("Câu thoại không có chữ đọc được.")

    edge_voice, effective_rate_pct, effective_pitch_hz, vocal_filter, lang_code = resolve_voice_profile(
        voice, base_rate_pct, pitch_hz
    )

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    raw_tmp = out_path + ".raw.mp3"
    pitch_str = _format_pitch(effective_pitch_hz)
    used_engine = "edge"

    try:
        edge_ok = False
        edge_err = None
        try:
            await _edge_save_with_retry(clean_text, raw_tmp, edge_voice, _format_rate(effective_rate_pct), pitch_str)
            edge_ok = True
        except Exception as exc:
            edge_err = exc
            edge_ok = False

        if not edge_ok:
            if allow_fallback:
                fb_ok = await asyncio.to_thread(_google_tts_fallback_save, clean_text, raw_tmp, lang_code)
                if fb_ok:
                    used_engine = "google_fallback"
                else:
                    raise edge_err or RuntimeError("Không tạo được giọng đọc.")
            else:
                raise edge_err or RuntimeError("Edge-TTS thất bại.")

        _, _, trimmed_dur = await asyncio.to_thread(decode_audio_to_trimmed_pcm, raw_tmp, 24000, True)

        native_boost_factor = 1.0
        if (
            used_engine == "edge"
            and not skip_second_edge_call
            and auto_fit
            and target_duration
            and target_duration > 0.2
            and trimmed_dur > 0.1
        ):
            safe_target = max(0.18, float(target_duration) - 0.02)
            ratio = trimmed_dur / safe_target
            if ratio > 1.28:
                desired_pct = int(effective_rate_pct + min(85.0, (ratio - 1.0) * 78.0))
                desired_pct = max(effective_rate_pct + 15, min(95, desired_pct))
                if desired_pct > effective_rate_pct + 8:
                    raw_fast_tmp = out_path + ".raw_fast.mp3"
                    try:
                        await _edge_save_with_retry(
                            clean_text, raw_fast_tmp, edge_voice, _format_rate(desired_pct), pitch_str, max_attempts=2
                        )
                        _, _, fast_dur = await asyncio.to_thread(
                            decode_audio_to_trimmed_pcm, raw_fast_tmp, 24000, True
                        )
                        if fast_dur > 0.1 and fast_dur < trimmed_dur:
                            os.replace(raw_fast_tmp, raw_tmp)
                            native_boost_factor = trimmed_dur / fast_dur
                            trimmed_dur = fast_dur
                        elif os.path.exists(raw_fast_tmp):
                            os.remove(raw_fast_tmp)
                    except Exception:
                        if os.path.exists(raw_fast_tmp):
                            try:
                                os.remove(raw_fast_tmp)
                            except Exception:
                                pass

        fit_info = await asyncio.to_thread(
            fit_audio_to_duration,
            raw_tmp,
            out_path,
            target_duration,
            auto_fit,
            max_speed,
            True,
            vocal_filter,
        )
        total_speed = round(native_boost_factor * float(fit_info.get("speed", 1.0)), 2)
        return {
            "audio_file": out_path,
            "audio_duration": fit_info.get("final_duration", 0.0),
            "fit_speed": total_speed,
            "target_duration": round(float(target_duration), 3) if target_duration else 0.0,
            "audio_ver": int(time.time() * 1000),
            "tts_engine": used_engine,
        }
    finally:
        if os.path.exists(raw_tmp):
            try:
                os.remove(raw_tmp)
            except Exception:
                pass


def synthesize_one_line(
    text: str,
    out_path: str,
    voice: str = "vn_vuive_story",
    rate_pct: int = 0,
    pitch_hz: int = 0,
    target_duration: Optional[float] = None,
    auto_fit: bool = True,
    max_speed: float = 2.5,
) -> Dict[str, Any]:
    clean = sanitize_tts_text(text)
    if not clean:
        raise ValueError("Nội dung câu thoại đang trống hoặc không có chữ đọc được.")
    return asyncio.run(
        _synth_and_sync_one_async(
            text=clean,
            out_path=out_path,
            voice=voice,
            base_rate_pct=rate_pct,
            pitch_hz=pitch_hz,
            target_duration=target_duration,
            auto_fit=auto_fit,
            max_speed=max_speed,
            allow_fallback=True,
        )
    )


def _pick_speakable_text(sub: Dict) -> str:
    tr = sanitize_tts_text(sub.get("translated") or "")
    if tr:
        return tr
    return sanitize_tts_text(sub.get("original") or "")


async def _batch_tts_async(
    items: List[Dict],
    target_slots: Dict[int, float],
    audio_dir: str,
    voice: str,
    rate_pct: int,
    pitch_hz: int,
    auto_fit: bool,
    max_speed: float,
    concurrency: int,
    progress_cb: Optional[Callable[[int, str], None]],
) -> Dict[int, Dict[str, Any]]:
    os.makedirs(audio_dir, exist_ok=True)
    results: Dict[int, Dict[str, Any]] = {}
    failed_items: List[Dict] = []
    total = len(items)
    completed = 0

    sem = asyncio.Semaphore(max(1, min(3, concurrency)))

    async def worker_pass1(idx_order: int, sub: Dict):
        nonlocal completed
        sub_id = sub["id"]
        text = _pick_speakable_text(sub)
        if not text:
            completed += 1
            return
        out_path = os.path.join(audio_dir, f"sub_{sub_id:05d}.mp3")
        t_dur = target_slots.get(sub_id)
        async with sem:
            if idx_order > 0:
                await asyncio.sleep(0.12)
            try:
                meta = await _synth_and_sync_one_async(
                    text=text,
                    out_path=out_path,
                    voice=voice,
                    base_rate_pct=rate_pct,
                    pitch_hz=pitch_hz,
                    target_duration=t_dur,
                    auto_fit=auto_fit,
                    max_speed=max_speed,
                    allow_fallback=False,
                )
                results[sub_id] = meta
            except Exception:
                failed_items.append(sub)
        completed += 1
        if progress_cb:
            pct = min(82, int((completed / max(1, total)) * 82))
            progress_cb(pct, f"Đang tạo giọng ({len(results)}/{total} câu, đang kiểm tra lỗi)...")

    await asyncio.gather(*(worker_pass1(i, s) for i, s in enumerate(items)))

    if failed_items:
        if progress_cb:
            progress_cb(84, f"Đang tự động vét lại {len(failed_items)} câu bị nghẽn kết nối...")
        await asyncio.sleep(1.5)
        total_retry = len(failed_items)
        for r_idx, sub in enumerate(failed_items, start=1):
            sub_id = sub["id"]
            text = _pick_speakable_text(sub)
            if not text:
                continue
            out_path = os.path.join(audio_dir, f"sub_{sub_id:05d}.mp3")
            t_dur = target_slots.get(sub_id)
            try:
                meta = await _synth_and_sync_one_async(
                    text=text,
                    out_path=out_path,
                    voice=voice,
                    base_rate_pct=rate_pct,
                    pitch_hz=pitch_hz,
                    target_duration=t_dur,
                    auto_fit=auto_fit,
                    max_speed=max_speed,
                    allow_fallback=True,
                    skip_second_edge_call=True,
                )
                results[sub_id] = meta
            except Exception:
                pass
            if progress_cb:
                pct = min(98, 84 + int((r_idx / max(1, total_retry)) * 14))
                progress_cb(pct, f"Đang vét câu thiếu: {r_idx}/{total_retry} (đã xong {len(results)}/{total})...")
            await asyncio.sleep(0.35)

    if progress_cb:
        missing = total - len(results)
        if missing <= 0:
            progress_cb(100, f"Hoàn tất 100% ({len(results)}/{total} câu lồng tiếng khớp thời gian thực)!")
        else:
            progress_cb(100, f"Hoàn tất {len(results)}/{total} câu ({missing} câu không có chữ đọc được hoặc mất mạng).")
    return results


def synthesize_batch(
    subtitles: List[Dict],
    audio_dir: str,
    voice: str = "vn_vuive_story",
    rate_pct: int = 0,
    pitch_hz: int = 0,
    only_missing: bool = True,
    auto_fit: bool = True,
    max_speed: float = 2.5,
    concurrency: int = 2,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[int, Dict[str, Any]]:
    target_slots = compute_target_slots(subtitles)
    targets = []
    for s in subtitles:
        txt = _pick_speakable_text(s)
        if not txt:
            continue
        existing = (s.get("audio_file") or "").strip()
        is_valid_file = bool(existing and os.path.isfile(existing) and os.path.getsize(existing) > 512)
        if only_missing and is_valid_file:
            continue
        targets.append(s)

    if not targets:
        if progress_cb:
            progress_cb(100, "Tất cả các câu thoại đều đã có giọng đọc đầy đủ!")
        return {}

    return asyncio.run(
        _batch_tts_async(
            items=targets,
            target_slots=target_slots,
            audio_dir=audio_dir,
            voice=voice,
            rate_pct=rate_pct,
            pitch_hz=pitch_hz,
            auto_fit=auto_fit,
            max_speed=max_speed,
            concurrency=concurrency,
            progress_cb=progress_cb,
        )
    )
