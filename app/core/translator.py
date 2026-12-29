import json
import re
import time
import requests
from typing import List, Dict, Callable, Optional, Tuple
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

EDGE_LANG_MAP = {
    "vi": "vi",
    "en": "en",
    "zh-CN": "zh-Hans",
    "zh": "zh-Hans",
    "ja": "ja",
    "ko": "ko",
    "fr": "fr",
    "es": "es",
    "th": "th",
}

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def _safe_request(session: requests.Session, method: str, url: str, **kwargs) -> requests.Response:
    kwargs.setdefault("timeout", 25)
    kwargs.setdefault("verify", CA_BUNDLE)
    try:
        return session.request(method, url, **kwargs)
    except requests.exceptions.SSLError:
        kwargs["verify"] = False
        return session.request(method, url, **kwargs)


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


# ================= MULTI-ENGINE FREE TRANSLATION (ANTI HTTP 429) =================

class _RateLimitError(RuntimeError):
    """Đánh dấu máy chủ trả về HTTP 429 hoặc 403 để chuyển ngay sang nguồn miễn phí khác."""


def _google_gtx_translate_lines(session: requests.Session, lines: List[str], target_lang: str) -> List[str]:
    """Nguồn 1: Google Translate JSON API (client=gtx) — gom cả nhóm trong 1 request."""
    url = "https://translate.googleapis.com/translate_a/single"
    joined = "\n".join(lines)
    params = {"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t"}
    resp = _safe_request(session, "POST", url, params=params, data={"q": joined}, headers=DEFAULT_HEADERS)
    if resp.status_code in (429, 403, 503):
        raise _RateLimitError(f"Google GTX HTTP {resp.status_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"Google GTX HTTP {resp.status_code}")

    payload = resp.json()
    if isinstance(payload, list) and payload and isinstance(payload[0], list):
        full_text = "".join(seg[0] for seg in payload[0] if isinstance(seg, list) and seg and seg[0]).strip()
        parts = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
        if len(parts) == len(lines):
            return parts
    raise RuntimeError("Google GTX trả về số dòng không khớp.")


def _google_clients5_translate_lines(session: requests.Session, lines: List[str], target_lang: str) -> List[str]:
    """Nguồn 2: Google Translate Chrome Extension endpoint (clients5) — hạn mức tách biệt với gtx."""
    url = "https://clients5.google.com/translate_a/t"
    params = {"client": "dict-chrome-ex", "sl": "auto", "tl": target_lang}
    # clients5 hỗ trợ gửi nhiều tham số q cùng lúc -> trả về mảng khớp đúng 1-1 số câu!
    form_data = [("q", ln) for ln in lines]
    resp = _safe_request(session, "POST", url, params=params, data=form_data, headers=DEFAULT_HEADERS)
    if resp.status_code in (429, 403, 503):
        raise _RateLimitError(f"Google Clients5 HTTP {resp.status_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"Google Clients5 HTTP {resp.status_code}")

    payload = resp.json()
    out: List[str] = []
    if isinstance(payload, list):
        if len(lines) == 1 and payload and isinstance(payload[0], str):
            out = [payload[0].strip()]
        else:
            for item in payload:
                if isinstance(item, list) and item:
                    out.append(str(item[0]).strip())
                elif isinstance(item, str):
                    out.append(item.strip())
    if len(out) == len(lines):
        return out
    raise RuntimeError("Google Clients5 trả về số dòng không khớp.")


class _EdgeTranslatorClient:
    """Nguồn 3: Microsoft Edge Free Translator — hỗ trợ dịch mảng JSON 1-1 cực nhanh, không dính 429 của Google."""
    def __init__(self):
        self._token = ""
        self._token_ts = 0.0

    def _get_token(self, session: requests.Session) -> str:
        now = time.time()
        if self._token and (now - self._token_ts) < 420:
            return self._token
        resp = _safe_request(
            session,
            "GET",
            "https://edge.microsoft.com/translate/auth",
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        if resp.status_code != 200 or not resp.text.strip():
            raise RuntimeError(f"Edge Auth HTTP {resp.status_code}")
        self._token = resp.text.strip()
        self._token_ts = now
        return self._token

    def translate_lines(self, session: requests.Session, lines: List[str], target_lang: str) -> List[str]:
        token = self._get_token(session)
        edge_lang = EDGE_LANG_MAP.get(target_lang, target_lang)
        url = "https://api-edge.cognitive.microsofttranslator.com/translate"
        params = {"api-version": "3.0", "to": edge_lang, "includeSentenceLength": "false"}
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": DEFAULT_HEADERS["User-Agent"],
        }
        body = [{"Text": ln} for ln in lines]
        resp = _safe_request(session, "POST", url, params=params, headers=headers, json=body, timeout=25)
        if resp.status_code == 401:
            # Làm mới token 1 lần nếu hết hạn
            self._token = ""
            token = self._get_token(session)
            headers["Authorization"] = f"Bearer {token}"
            resp = _safe_request(session, "POST", url, params=params, headers=headers, json=body, timeout=25)
        if resp.status_code in (429, 403, 503):
            raise _RateLimitError(f"Microsoft Edge Translator HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise RuntimeError(f"Microsoft Edge Translator HTTP {resp.status_code}")

        data = resp.json()
        if isinstance(data, list) and len(data) == len(lines):
            out = []
            for item in data:
                trs = item.get("translations") or []
                out.append(str(trs[0].get("text", "")).strip() if trs else "")
            if all(out):
                return out
        raise RuntimeError("Microsoft Edge Translator phản hồi không khớp.")


def _mymemory_translate_one(session: requests.Session, text: str, target_lang: str) -> str:
    """Nguồn 4: MyMemory Free API (dự phòng cuối cho từng câu ngắn)."""
    url = "https://api.mymemory.translated.net/get"
    # Tự đoán sơ bộ ngôn ngữ nguồn để MyMemory hoạt động tốt hơn
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    src_lang = "zh-CN" if has_cjk else "en"
    params = {"q": text[:480], "langpair": f"{src_lang}|{target_lang}"}
    resp = _safe_request(session, "GET", url, params=params, headers=DEFAULT_HEADERS, timeout=20)
    if resp.status_code == 429:
        raise _RateLimitError("MyMemory HTTP 429")
    if resp.status_code != 200:
        raise RuntimeError(f"MyMemory HTTP {resp.status_code}")
    data = resp.json()
    tr = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if tr and "MYMEMORY WARNING" not in tr.upper():
        return tr
    raise RuntimeError("MyMemory vượt hạn mức miễn phí.")


def _chunk_targets(targets: List[Dict], max_lines: int = 30, max_chars: int = 2400) -> List[List[Dict]]:
    """Gom các câu thành lô hợp lý (tối đa 30 câu / 2400 ký tự) để giảm 3-4 lần số request."""
    chunks: List[List[Dict]] = []
    cur: List[Dict] = []
    cur_len = 0
    for s in targets:
        txt = s["original"].replace("\r", " ").replace("\n", " ").strip()
        if cur and (len(cur) >= max_lines or cur_len + len(txt) + 2 > max_chars):
            chunks.append(cur)
            cur = []
            cur_len = 0
        cur.append(s)
        cur_len += len(txt) + 2
    if cur:
        chunks.append(cur)
    return chunks


def translate_google_free(
    subtitles: List[Dict],
    target_lang: str = "vi",
    only_missing: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[int, str]:
    """
    Dịch tự động miễn phí chống lỗi HTTP 429 đa tầng:
    Tự động xoay vòng mượt giữa Microsoft Edge Translator (dịch mảng JSON 1-1 siêu nhanh),
    Google GTX, Google Clients5 và MyMemory. Khi 1 máy chủ báo 429 sẽ lập tức chuyển sang máy chủ khác.
    """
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
    edge_client = _EdgeTranslatorClient()
    results: Dict[int, str] = {}
    total = len(targets)
    chunks = _chunk_targets(targets, max_lines=28, max_chars=2200)

    # Danh sách nguồn miễn phí ưu tiên: nếu Google đang bị 429 trên IP người dùng -> lập tức sang Edge!
    providers: List[Tuple[str, str, Callable[[List[str]], List[str]]]] = [
        ("edge", "Microsoft Edge (Miễn phí)", lambda ls: edge_client.translate_lines(session, ls, target_lang)),
        ("google_c5", "Google Clients5", lambda ls: _google_clients5_translate_lines(session, ls, target_lang)),
        ("google_gtx", "Google Translate", lambda ls: _google_gtx_translate_lines(session, ls, target_lang)),
    ]
    cooldown_until: Dict[str, float] = {}
    done = 0
    last_error = None
    active_label = "Miễn phí"

    for group in chunks:
        clean_lines = [g["original"].replace("\r", " ").replace("\n", " ").strip() for g in group]
        translated_group: Optional[List[str]] = None

        now = time.time()
        # Thử lần lượt các nguồn chưa bị phạt 429
        for pid, plabel, pfn in providers:
            if cooldown_until.get(pid, 0.0) > now:
                continue
            try:
                translated_group = pfn(clean_lines)
                active_label = plabel
                break
            except _RateLimitError as exc:
                last_error = exc
                # Tạm cho nguồn này nghỉ 90 giây để tránh tiếp tục dính 429
                cooldown_until[pid] = time.time() + 90.0
                continue
            except Exception as exc:
                last_error = exc
                continue

        # Nếu cả nhóm lỗi số dòng (nhưng chưa bị chặn hết), thử tách nhỏ nhóm làm đôi hoặc dịch lẻ
        if translated_group is None:
            translated_group = []
            for ln in clean_lines:
                tr_one = None
                now_i = time.time()
                for pid, plabel, pfn in providers:
                    if cooldown_until.get(pid, 0.0) > now_i:
                        continue
                    try:
                        res_list = pfn([ln])
                        if res_list and res_list[0]:
                            tr_one = res_list[0]
                            active_label = plabel
                            break
                    except _RateLimitError as exc:
                        last_error = exc
                        cooldown_until[pid] = time.time() + 90.0
                    except Exception as exc:
                        last_error = exc

                if not tr_one and cooldown_until.get("mymemory", 0.0) <= time.time():
                    try:
                        tr_one = _mymemory_translate_one(session, ln, target_lang)
                        active_label = "MyMemory (Dự phòng)"
                    except _RateLimitError as exc:
                        last_error = exc
                        cooldown_until["mymemory"] = time.time() + 120.0
                    except Exception as exc:
                        last_error = exc

                translated_group.append(tr_one)
                time.sleep(0.15)

        for g, tr in zip(group, translated_group):
            if tr:
                results[g["id"]] = tr

        done += len(group)
        if progress_cb:
            pct = min(98, int((done / total) * 100))
            progress_cb(pct, f"Đang dịch ({active_label}): {done}/{total} câu...")

        # Giãn nhịp nhẹ giữa các lô để không bao giờ kích hoạt chặn 429
        time.sleep(0.45)

    if not results and last_error:
        raise RuntimeError(
            f"Các máy chủ dịch miễn phí đang tạm giới hạn IP của bạn ({last_error}).\n\n"
            "Cách xử lý ngay:\n"
            "1. Dùng nút '📋 Dịch thủ công (Copy / Dán AI)...' (miễn phí 100%, không giới hạn và dịch phim hay hơn).\n"
            "2. Hoặc tắt/bật lại Wi-Fi/4G để đổi IP, hoặc chọn nguồn Gemini API."
        )

    if progress_cb:
        progress_cb(
            100,
            f"Đã dịch xong {len(results)}/{total} câu sang {LANG_NAMES.get(target_lang, target_lang)} ({active_label})!",
        )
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

    session = requests.Session()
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
        resp = None
        for attempt in range(3):
            resp = _safe_request(session, "POST", url, json=payload, timeout=180)
            if resp.status_code == 429 and attempt < 2:
                wait_s = 6 * (attempt + 1)
                if progress_cb:
                    progress_cb(pct, f"Gemini tạm giới hạn tốc độ (429), tự chờ {wait_s}s rồi thử lại...")
                time.sleep(wait_s)
                continue
            break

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

    session = requests.Session()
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
        resp = None
        for attempt in range(3):
            resp = _safe_request(session, "POST", endpoint, headers=headers, json=payload, timeout=180)
            if resp.status_code == 429 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            break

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
