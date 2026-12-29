import json
import re
import time
import requests
from typing import List, Dict, Callable, Optional
from .asr_engine import format_short_time

try:
    import certifi
    CA_BUNDLE = certifi.where()
except Exception:
    CA_BUNDLE = True

STYLE_PROMPTS = {
    "default": "Dịch tự nhiên, trôi chảy, chuẩn văn phong thuyết minh/lồng tiếng tiếng Việt, ngắn gọn dễ đọc.",
    "xianxia": "Phong cách phim Tiên Hiệp / Kiếm Hiệp / Cổ Trang Trung Quốc: dùng đại từ xưng hô phù hợp (ta - ngươi, sư huynh, tiền bối, bổn tọa, tại hạ...), giữ âm Hán Việt chuẩn cho tên riêng, chiêu thức, cảnh giới.",
    "review": "Phong cách Review Phim / Tóm tắt truyện cuốn hút, nhịp điệu dứt khoát, hiện đại, dễ nghe khi đọc lồng tiếng.",
    "casual": "Phong cách đời thường, hài hước, ngôn ngữ gần gũi tự nhiên như hội thoại hàng ngày.",
    "anime": "Phong cách Anime / Hoạt hình: giữ đúng cảm xúc nhân vật, trẻ trung, biểu cảm sống động.",
    "documentary": "Phong cách Tin tức / Phim tài liệu: trang trọng, chính xác, rõ ràng, trung tính.",
}

LANG_NAMES = {
    "vi": "Tiếng Việt",
    "en": "Tiếng Anh",
    "zh-CN": "Tiếng Trung",
    "ja": "Tiếng Nhật",
    "ko": "Tiếng Hàn",
    "fr": "Tiếng Pháp",
    "es": "Tiếng Tây Ban Nha",
    "th": "Tiếng Thái",
}


def build_manual_batches(
    subtitles: List[Dict],
    max_chars: int = 45000,
    max_lines: int = 500,
    scope: str = "all_keep_approved",
) -> List[Dict]:
    filtered = []
    for sub in subtitles:
        tr = (sub.get("translated") or "").strip()
        orig = (sub.get("original") or "").strip()
        if scope == "untranslated_only" and tr and tr != orig:
            continue
        filtered.append(sub)

    if not filtered:
        return []

    batches = []
    cur_items = []
    cur_chars = 0

    for sub in filtered:
        line_str = f"#{sub['id']} [{format_short_time(sub['start'])}-{format_short_time(sub['end'])}] | {sub.get('original', '')}"
        line_len = len(line_str) + 1
        hit_char = max_chars > 0 and cur_items and (cur_chars + line_len > max_chars)
        hit_line = max_lines > 0 and len(cur_items) >= max_lines
        if hit_char or hit_line:
            batches.append(cur_items)
            cur_items = []
            cur_chars = 0
        cur_items.append(sub)
        cur_chars += line_len

    if cur_items:
        batches.append(cur_items)

    result = []
    for i, b in enumerate(batches, start=1):
        lines_text = [
            f"#{s['id']} [{format_short_time(s['start'])}-{format_short_time(s['end'])}] | {s.get('original', '')}"
            for s in b
        ]
        body = "\n".join(lines_text)
        result.append({
            "batch_index": i,
            "total_batches": len(batches),
            "count": len(b),
            "first_id": b[0]["id"],
            "last_id": b[-1]["id"],
            "start_time": format_short_time(b[0]["start"]),
            "end_time": format_short_time(b[-1]["end"]),
            "char_count": len(body),
            "est_tokens": max(1, int(len(body) / 2.6)),
            "items": b,
            "raw_lines": body,
        })
    return result


def build_manual_prompt(
    batch: Dict,
    target_lang: str = "vi",
    style: str = "default",
    movie_notes: str = "",
    compact: bool = False,
) -> str:
    lang_label = LANG_NAMES.get(target_lang, target_lang)
    style_desc = STYLE_PROMPTS.get(style, STYLE_PROMPTS["default"])
    notes_block = f"\n- Ghi chú phim / Thuật ngữ bắt buộc tuân thủ: {movie_notes.strip()}" if movie_notes.strip() else ""

    if compact and batch["batch_index"] > 1:
        header = (
            f"Tiếp tục dịch Lô {batch['batch_index']}/{batch['total_batches']} sang {lang_label} "
            f"với đúng phong cách, thuật ngữ và định dạng `#ID [mốc] | Bản dịch` như trên. "
            f"Tuyệt đối giữ nguyên đủ {batch['count']} dòng, không gộp câu, không bỏ dòng, không thêm lời giải thích.\n\n"
        )
    else:
        header = (
            f"Bạn là biên dịch viên phụ đề & kịch bản lồng tiếng chuyên nghiệp.\n"
            f"Hãy dịch toàn bộ {batch['count']} câu thoại dưới đây sang **{lang_label}**.\n"
            f"Yêu cầu bắt buộc:\n"
            f"- {style_desc}{notes_block}\n"
            f"- GIỮ NGUYÊN 100% định dạng mỗi dòng: `#ID [mốc_thời_gian] | <Bản dịch>`\n"
            f"- KHÔNG được gộp 2 dòng thành 1, KHÔNG bỏ sót bất kỳ `#ID` nào.\n"
            f"- Chỉ trả về danh sách các dòng đã dịch, không viết lời mở đầu hay kết thúc.\n"
            f"- Lô {batch['batch_index']}/{batch['total_batches']} (#{batch['first_id']} - #{batch['last_id']}):\n\n"
        )
    return header + batch["raw_lines"]


def parse_ai_translated_text(raw_text: str, valid_ids: Optional[List[int]] = None) -> Dict[int, str]:
    parsed: Dict[int, str] = {}
    valid_set = set(valid_ids) if valid_ids is not None else None
    pattern_full = re.compile(r"^\s*#?(\d+)\s*(?:\[[^\]]*\])?\s*\|\s*(.+?)\s*$")
    pattern_alt = re.compile(r"^\s*#(\d+)\s+(.+?)\s*$")

    for line in raw_text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line.startswith("```"):
            continue
        m = pattern_full.match(line)
        if not m:
            m = pattern_alt.match(line)
        if m:
            sub_id = int(m.group(1))
            text = m.group(2).strip()
            if valid_set is None or sub_id in valid_set:
                parsed[sub_id] = text
    return parsed


def _google_gtx_translate(session: requests.Session, text: str, target_lang: str) -> str:
    """Gọi thẳng Google Translate JSON API (ổn định trong file .exe, không phụ thuộc cào HTML)."""
    url = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl": "auto",
        "tl": target_lang,
        "dt": "t",
    }
    data = {"q": text}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    }

    try:
        resp = session.post(url, params=params, data=data, headers=headers, timeout=25, verify=CA_BUNDLE)
    except requests.exceptions.SSLError:
        resp = session.post(url, params=params, data=data, headers=headers, timeout=25, verify=False)

    if resp.status_code != 200:
        raise RuntimeError(f"Google Translate trả về mã lỗi HTTP {resp.status_code}")

    payload = resp.json()
    if isinstance(payload, list) and payload and isinstance(payload[0], list):
        parts = [seg[0] for seg in payload[0] if isinstance(seg, list) and seg and seg[0]]
        return "".join(parts).strip()

    raise RuntimeError("Phản hồi từ Google Translate không đúng định dạng.")


def translate_google_free(
    subtitles: List[Dict],
    target_lang: str = "vi",
    only_missing: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[int, str]:
    targets = []
    for s in subtitles:
        orig = (s.get("original") or "").strip()
        tr = (s.get("translated") or "").strip()
        if not orig:
            continue
        if only_missing and tr and tr != orig:
            continue
        targets.append(s)

    if not targets:
        if progress_cb:
            progress_cb(100, "Tất cả câu thoại đã được dịch!")
        return {}

    session = requests.Session()
    results: Dict[int, str] = {}
    total = len(targets)
    CHUNK = 15
    done = 0
    last_error = None

    for i in range(0, total, CHUNK):
        group = targets[i : i + CHUNK]
        clean_lines = [g["original"].replace("\r", " ").replace("\n", " ").strip() for g in group]
        joined = "\n".join(clean_lines)
        translated_group = None

        try:
            res_text = _google_gtx_translate(session, joined, target_lang)
            split_lines = [ln.strip() for ln in res_text.splitlines() if ln.strip()]
            if len(split_lines) == len(group):
                translated_group = split_lines
        except Exception as exc:
            last_error = exc
            translated_group = None

        if translated_group is None:
            translated_group = []
            for idx_g, g in enumerate(group):
                tr_one = None
                for attempt in range(2):
                    try:
                        tr_one = _google_gtx_translate(session, clean_lines[idx_g], target_lang)
                        if tr_one:
                            break
                    except Exception as exc:
                        last_error = exc
                        time.sleep(0.5)
                if tr_one:
                    translated_group.append(tr_one)
                else:
                    translated_group.append(None)
                time.sleep(0.08)

        for g, tr in zip(group, translated_group):
            if tr:
                results[g["id"]] = tr

        done += len(group)
        if progress_cb:
            pct = min(98, int((done / total) * 100))
            progress_cb(pct, f"Đang dịch Google miễn phí: {done}/{total} câu...")

    if not results and last_error:
        raise RuntimeError(f"Không thể kết nối Google Translate: {last_error}")

    if progress_cb:
        progress_cb(100, f"Đã dịch xong {len(results)}/{total} câu thoại sang {LANG_NAMES.get(target_lang, target_lang)}!")
    return results


def translate_with_gemini_api(
    subtitles: List[Dict],
    api_key: str,
    model_name: str = "gemini-3.5-flash-lite",
    target_lang: str = "vi",
    style: str = "default",
    movie_notes: str = "",
    only_missing: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[int, str]:
    if not api_key or not api_key.strip():
        raise ValueError("Vui lòng nhập Gemini API Key trước khi dịch bằng Gemini.")

    scope = "untranslated_only" if only_missing else "all_keep_approved"
    batches = build_manual_batches(subtitles, max_chars=14000, max_lines=120, scope=scope)
    if not batches:
        if progress_cb:
            progress_cb(100, "Không có câu nào cần dịch.")
        return {}

    results: Dict[int, str] = {}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key.strip()}"

    for idx, batch in enumerate(batches, start=1):
        if progress_cb:
            pct = int(((idx - 1) / len(batches)) * 95)
            progress_cb(pct, f"Đang gọi Gemini ({model_name}) dịch lô {idx}/{len(batches)}...")

        prompt = build_manual_prompt(batch, target_lang=target_lang, style=style, movie_notes=movie_notes, compact=False)
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3},
        }
        try:
            resp = requests.post(url, json=payload, timeout=180, verify=CA_BUNDLE)
        except requests.exceptions.SSLError:
            resp = requests.post(url, json=payload, timeout=180, verify=False)

        if resp.status_code != 200:
            raise RuntimeError(f"Lỗi Gemini API ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        text_out = ""
        try:
            text_out = data["candidates"][0]["content"]["parts"][0]["text"]
        except Exception:
            text_out = ""

        valid_ids = [s["id"] for s in batch["items"]]
        parsed = parse_ai_translated_text(text_out, valid_ids=valid_ids)
        results.update(parsed)

    if progress_cb:
        progress_cb(100, f"Gemini đã dịch xong {len(results)} câu!")
    return results


def translate_with_openai_compatible(
    subtitles: List[Dict],
    api_key: str,
    base_url: str = "https://api.openai.com/v1",
    model_name: str = "gpt-4o-mini",
    target_lang: str = "vi",
    style: str = "default",
    movie_notes: str = "",
    only_missing: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[int, str]:
    if not api_key or not api_key.strip():
        raise ValueError("Vui lòng nhập API Key.")

    scope = "untranslated_only" if only_missing else "all_keep_approved"
    batches = build_manual_batches(subtitles, max_chars=12000, max_lines=100, scope=scope)
    if not batches:
        if progress_cb:
            progress_cb(100, "Không có câu nào cần dịch.")
        return {}

    results: Dict[int, str] = {}
    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"}

    for idx, batch in enumerate(batches, start=1):
        if progress_cb:
            pct = int(((idx - 1) / len(batches)) * 95)
            progress_cb(pct, f"Đang gọi AI ({model_name}) dịch lô {idx}/{len(batches)}...")

        prompt = build_manual_prompt(batch, target_lang=target_lang, style=style, movie_notes=movie_notes, compact=False)
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
        }
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=180, verify=CA_BUNDLE)
        except requests.exceptions.SSLError:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=180, verify=False)

        if resp.status_code != 200:
            raise RuntimeError(f"Lỗi AI API ({resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        text_out = data["choices"][0]["message"]["content"]
        valid_ids = [s["id"] for s in batch["items"]]
        parsed = parse_ai_translated_text(text_out, valid_ids=valid_ids)
        results.update(parsed)

    if progress_cb:
        progress_cb(100, f"AI đã dịch xong {len(results)} câu!")
    return results
