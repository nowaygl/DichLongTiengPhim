/* DubCut Studio Pro — Frontend Controller (100% TTS Recovery + Direct Timeline Editor) */
const state = {
  project: null,
  voices: [],
  workspace: "",
  subViewMode: "both",      // both | translated | original
  subFilterMode: "all",     // all | untranslated | no_audio
  searchQuery: "",
  activeSubId: null,
  selectedSubId: null,
  selectedVidSegId: null,
  editingClipId: null,
  undoStack: [],
  timelineZoom: 1.0,
  pxPerSecBase: 8,
  manualBatches: [],
  manualBatchIdx: 0,
  manualParsedMap: {},
  manualCompareFilter: "all",
  lastExportPath: "",
};

const $ = (id) => document.getElementById(id);
const videoEl = $("videoPlayer");
const ttsAudioEl = new Audio();
ttsAudioEl.preservesPitch = true;
ttsAudioEl.mozPreservesPitch = true;
ttsAudioEl.webkitPreservesPitch = true;

let lastPlayedSubId = null;
let syncTimer = null;
let rafSyncId = null;

// ---------------- API Helpers ----------------
async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let msg = await res.text();
    try { msg = JSON.parse(msg).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

function showNotice(msg, title = "Thông báo", isError = false) {
  $("noticeTitle").textContent = title;
  const body = $("noticeBody");
  body.textContent = String(msg || "");
  body.classList.toggle("error", !!isError);
  openModal("noticeModal");
}

function showConfirmDialog(msg, title = "Xác nhận") {
  return new Promise((resolve) => {
    $("confirmTitle").textContent = title;
    $("confirmBody").textContent = String(msg || "");
    openModal("confirmModal");
    const done = (val) => {
      closeModal("confirmModal");
      $("btnConfirmOk").onclick = null;
      $("btnConfirmCancel").onclick = null;
      $("btnConfirmCancelX").onclick = null;
      resolve(val);
    };
    $("btnConfirmOk").onclick = () => done(true);
    $("btnConfirmCancel").onclick = () => done(false);
    $("btnConfirmCancelX").onclick = () => done(false);
  });
}

async function pickNativeFile(kind, defaultName = "") {
  try {
    const res = await apiPost("/api/dialog", { kind, default_name: defaultName });
    return { handled: true, path: (res && res.path) ? res.path : "" };
  } catch (e) {
    console.warn("native dialog error", e);
    return { handled: false, path: "" };
  }
}

function scheduleSync() {
  if (!state.project) return;
  clearTimeout(syncTimer);
  syncTimer = setTimeout(async () => {
    try {
      await apiPost("/api/project/sync", {
        name: state.project.name,
        settings: state.project.settings,
        overlays: state.project.overlays,
        subtitle_style: state.project.subtitle_style,
        audio_mix: state.project.audio_mix,
        subtitles: state.project.subtitles,
        video_segments: state.project.video_segments || [],
      });
    } catch (e) {
      console.error("Sync error:", e);
    }
  }, 300);
}

// ---------------- Undo History ----------------
function pushUndoSnapshot() {
  if (!state.project) return;
  state.undoStack.push({
    subtitles: JSON.parse(JSON.stringify(state.project.subtitles || [])),
    video_segments: JSON.parse(JSON.stringify(state.project.video_segments || [])),
  });
  if (state.undoStack.length > 35) state.undoStack.shift();
}

function undoTimeline() {
  if (!state.project || state.undoStack.length === 0) {
    showToast("Hoàn tác", 100, "Không có thao tác nào trước đó để hoàn tác.");
    hideToastLater(1400);
    return;
  }
  const snap = state.undoStack.pop();
  state.project.subtitles = snap.subtitles;
  state.project.video_segments = snap.video_segments;
  scheduleSync();
  renderStats();
  renderSubList();
  renderTimeline();
  updateSelectedBadge();
  updateLiveSubtitle(videoEl.currentTime || 0);
}

// ---------------- Formatters ----------------
function fmtTime(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const cs = Math.floor((sec - Math.floor(sec)) * 100);
  if (h > 0) {
    return `${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}.${String(cs).padStart(2,"0")}`;
  }
  return `${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}.${String(cs).padStart(2,"0")}`;
}

function fmtMMSS(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  if (h > 0) return `${h}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`;
  return `${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`;
}

// ---------------- UI Accordion & Modals ----------------
window.toggleStep = function(cardId) {
  $(cardId).classList.toggle("collapsed");
};

window.closeModal = function(id) {
  $(id).classList.remove("open");
};

function openModal(id) {
  $(id).classList.add("open");
}

// ---------------- Progress Toast & Job Poller ----------------
function showToast(title, pct, msg) {
  const toast = $("jobToast");
  toast.classList.add("visible");
  $("jobTitle").textContent = title;
  $("jobPct").textContent = `${pct}%`;
  $("jobFill").style.width = `${pct}%`;
  $("jobMsg").textContent = msg;
}

function hideToastLater(ms = 3200) {
  setTimeout(() => {
    $("jobToast").classList.remove("visible");
  }, ms);
}

async function pollJob(jobId, onDone) {
  let busy = false;
  const timer = setInterval(async () => {
    if (busy) return;
    busy = true;
    try {
      const job = await apiGet(`/api/jobs/${jobId}`);
      showToast(job.name || "Đang xử lý...", job.progress || 0, job.message || "");
      if (job.status === "done") {
        clearInterval(timer);
        await reloadState();
        if (onDone) onDone(job.result);
        hideToastLater(3200);
      } else if (job.status === "error") {
        clearInterval(timer);
        showToast("Lỗi thực thi", 100, job.error || job.message);
        showNotice(job.error || job.message, "Lỗi thực thi", true);
        hideToastLater(4500);
      }
    } catch (e) {
      clearInterval(timer);
      hideToastLater(1500);
    } finally {
      busy = false;
    }
  }, 600);
}

// ---------------- Video Segments Helper ----------------
function ensureVideoSegments() {
  if (!state.project || !state.project.video) return [];
  const dur = Math.max(0.5, Number(state.project.video.duration) || 10);
  if (!Array.isArray(state.project.video_segments) || state.project.video_segments.length === 0) {
    state.project.video_segments = [{ id: 1, start: 0, end: Number(dur.toFixed(3)), deleted: false }];
  }
  return state.project.video_segments;
}

// ---------------- State Load & Render ----------------
async function reloadState() {
  const data = await apiGet("/api/state");
  state.project = data.project;
  state.voices = data.voices || [];
  state.workspace = data.workspace || "";

  ensureVideoSegments();

  const voiceSel = $("ttsVoice");
  if (voiceSel.options.length === 0) {
    state.voices.forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v.id;
      opt.textContent = v.name;
      voiceSel.appendChild(opt);
    });
  }

  applyProjectToControls();
  renderStats();
  renderSubList();
  renderCustomMasksPanel();
  renderOverlaysOnStage();
  renderTimeline();
  renderVideoInfo();
  updateSelectedBadge();
}

function applyProjectToControls() {
  const p = state.project;
  if (!p) return;
  const s = p.settings || {};
  $("asrModel").value = s.asr_model || "small";
  if ($("asrBeam")) $("asrBeam").value = String(s.asr_beam || 2);
  $("asrLang").value = s.asr_lang || "auto";
  if ($("asrVadMode")) $("asrVadMode").value = s.asr_vad_mode || "gentle";
  $("targetLang").value = s.target_lang || "vi";
  $("translateProvider").value = s.translate_provider || "google_free";
  $("translateStyle").value = s.translate_style || "default";
  $("apiKeyInput").value = s.api_key || "";
  $("apiModelInput").value = s.api_model || "gemini-3.5-flash-lite";
  $("apiBaseUrlInput").value = s.api_base_url || "https://api.openai.com/v1";
  $("onlyMissingTranslate").checked = s.only_missing_translate !== false;
  $("ttsVoice").value = s.tts_voice || "vn_vuive_story";
  $("ttsRate").value = s.tts_rate || 0;
  $("ttsRateVal").textContent = `${s.tts_rate || 0}%`;
  $("ttsPitch").value = s.tts_pitch || 0;
  $("ttsPitchVal").textContent = `${s.tts_pitch || 0}Hz`;
  $("onlyMissingTts").checked = s.only_missing_tts !== false;
  $("autoFitAudio").checked = s.auto_fit_audio !== false;
  if ($("maxAudioSpeed")) {
    $("maxAudioSpeed").value = String(s.max_audio_speed || 2.5);
  }
  updateApiBoxVisibility();

  const ov = p.overlays || {};
  const sm = ov.sub_mask || {};
  document.querySelectorAll("#subMaskModeCtrl .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === (sm.mode || "blur"));
  });
  $("subMaskStrength").value = sm.strength ?? 80;
  $("subMaskStrengthVal").textContent = `${sm.strength ?? 80}%`;
  $("subMaskY").value = Math.round((sm.y_pct ?? 0.85) * 100);
  $("subMaskYVal").textContent = `${Math.round((sm.y_pct ?? 0.85) * 100)}%`;
  $("subMaskH").value = Math.round((sm.h_pct ?? 0.10) * 100);
  $("subMaskHVal").textContent = `${Math.round((sm.h_pct ?? 0.10) * 100)}%`;

  const lg = ov.logo || {};
  $("logoEnabled").checked = !!lg.enabled;
  $("logoSize").value = Math.round((lg.w_pct ?? 0.12) * 100);
  $("logoSizeVal").textContent = `${Math.round((lg.w_pct ?? 0.12) * 100)}%`;
  $("logoOpacity").value = lg.opacity ?? 100;
  $("logoOpacityVal").textContent = `${lg.opacity ?? 100}%`;

  const wm = ov.watermark || {};
  $("wmEnabled").checked = !!wm.enabled;
  $("wmText").value = wm.text || "";
  $("wmSize").value = wm.font_size || 28;
  $("wmColor").value = wm.color || "#ffffff";
  $("wmOpacity").value = wm.opacity ?? 70;
  $("wmOpacityVal").textContent = `${wm.opacity ?? 70}%`;

  const st = p.subtitle_style || {};
  $("subStyleEnabled").checked = st.enabled !== false;
  $("subFont").value = st.font_name || "Arial";
  $("subFontSize").value = st.font_size || 44;
  $("subFontSizeVal").textContent = `${st.font_size || 44}px`;
  $("subColor").value = st.color || "#ffffff";
  $("subOutlineColor").value = st.outline_color || "#000000";
  $("subOutlineW").value = st.outline_width ?? 2.5;
  $("subOutlineWVal").textContent = `${st.outline_width ?? 2.5}`;
  $("subMarginB").value = st.margin_bottom_pct ?? 5.5;
  $("subMarginBVal").textContent = `${st.margin_bottom_pct ?? 5.5}%`;
  $("subBold").checked = st.bold !== false;
  $("subBgBox").checked = !!st.bg_box;

  const am = p.audio_mix || {};
  $("audioMixMode").value = am.mode || "keep_orig";
  const ovPct = Math.round((am.orig_volume ?? 0.25) * 100);
  const dvPct = Math.round((am.dub_volume ?? 1.15) * 100);
  $("origVolume").value = ovPct;
  $("origVolVal").textContent = `${ovPct}%`;
  $("dubVolume").value = dvPct;
  $("dubVolVal").textContent = `${dvPct}%`;
  applyLiveAudioVolumes();

  if (p.video && p.video.path) {
    $("emptyDropZone").style.display = "none";
    $("videoStage").style.display = "block";
    const expectedSrc = `/api/media/video?p=${encodeURIComponent(p.video.path)}`;
    if (!videoEl.dataset.loadedPath || videoEl.dataset.loadedPath !== p.video.path) {
      videoEl.dataset.loadedPath = p.video.path;
      videoEl.src = expectedSrc;
      videoEl.load();
    }
    $("videoResBadge").textContent = `${p.video.filename} · ${p.video.width}x${p.video.height} · ${p.video.fps}fps`;
  } else {
    $("emptyDropZone").style.display = "block";
    $("videoStage").style.display = "none";
    $("videoResBadge").textContent = "Chưa nạp video";
  }
}

function renderStats() {
  const p = state.project;
  if (!p) return;
  const subs = p.subtitles || [];
  const total = subs.length;
  const translated = subs.filter((s) => (s.translated || "").trim()).length;
  const dubbed = subs.filter((s) => !!(s.audio_file || "").trim()).length;
  const missingTts = total - dubbed;
  const dur = p.video ? p.video.duration : 0;

  $("statDuration").textContent = fmtMMSS(dur);
  $("statTotal").textContent = total;
  $("statTranslated").textContent = translated;
  $("statDubbed").textContent = dubbed;
  $("step1Meta").textContent = `${total} câu`;
  $("step2Meta").textContent = `${translated}/${total}`;
  $("step3Meta").textContent = `${dubbed}/${total}`;

  const missingBtn = $("btnDubMissingQuick");
  if (missingBtn) {
    missingBtn.textContent = missingTts > 0 ? `⚡ Bù ${missingTts} câu thiếu` : "✔ Đủ 100% giọng";
  }
}

function renderVideoInfo() {
  const p = state.project;
  $("workspacePathInfo").textContent = state.workspace;
  if (!p || !p.video) {
    $("videoInfoDetails").innerHTML = "Chưa có video nào được nạp.";
    return;
  }
  const v = p.video;
  $("videoInfoDetails").innerHTML = `
    <div><strong>Tên file:</strong> ${v.filename}</div>
    <div><strong>Độ phân giải:</strong> ${v.width} × ${v.height} px</div>
    <div><strong>Khung hình:</strong> ${v.fps} FPS</div>
    <div><strong>Thời lượng:</strong> ${fmtTime(v.duration)}</div>
    <div><strong>Dung lượng:</strong> ${v.size_mb} MB</div>
    <div style="word-break:break-all; margin-top:4px;"><strong>Đường dẫn:</strong><br/>${v.path}</div>
  `;
}

// ---------------- Selection Badge ----------------
function updateSelectedBadge() {
  const badge = $("tlSelectedInfo");
  if (!badge || !state.project) return;
  if (state.selectedSubId !== null) {
    const sub = (state.project.subtitles || []).find((x) => x.id === state.selectedSubId);
    if (sub) {
      badge.textContent = `Câu #${sub.id} · ${fmtTime(sub.start)}→${fmtTime(sub.end)}`;
      return;
    }
  }
  if (state.selectedVidSegId !== null) {
    const seg = (state.project.video_segments || []).find((x) => x.id === state.selectedVidSegId);
    if (seg) {
      badge.textContent = `Hình #${seg.id} (${seg.deleted ? "ĐÃ CẮT" : "GIỮ"})`;
      return;
    }
  }
  badge.textContent = "Chưa chọn câu";
}

function selectSubtitle(subId, jump = false) {
  state.selectedSubId = subId;
  state.selectedVidSegId = null;
  state.activeSubId = subId;
  const sub = (state.project && state.project.subtitles || []).find((x) => x.id === subId);
  if (sub && jump) {
    seekTo(sub.start);
  }
  updateSelectedBadge();
  highlightActiveSubCard(subId);
  renderTimelineSelectionClasses();
}

function selectVideoSegment(segId) {
  state.selectedVidSegId = segId;
  state.selectedSubId = null;
  updateSelectedBadge();
  renderTimelineSelectionClasses();
}

function renderTimelineSelectionClasses() {
  document.querySelectorAll(".tl-clip.selected").forEach((el) => el.classList.remove("selected"));
  if (state.selectedSubId !== null) {
    document.querySelectorAll(`.tl-clip[data-sub-id="${state.selectedSubId}"]`).forEach((el) => el.classList.add("selected"));
  }
  if (state.selectedVidSegId !== null) {
    const vEl = document.querySelector(`.tl-clip.vid-seg[data-seg-id="${state.selectedVidSegId}"]`);
    if (vEl) vEl.classList.add("selected");
  }
}

// ---------------- Direct Timeline Editing Operations ----------------
function getSubUnderPlayheadOrSelected() {
  const subs = (state.project && state.project.subtitles) || [];
  if (state.selectedSubId !== null) {
    const found = subs.find((s) => s.id === state.selectedSubId);
    if (found) return found;
  }
  const t = videoEl.currentTime || 0;
  return subs.find((s) => t >= s.start && t <= s.end) || null;
}

function splitSubtitleAtPlayhead() {
  if (!state.project) return;
  const subs = state.project.subtitles || [];
  const t = Number((videoEl.currentTime || 0).toFixed(3));

  // Ưu tiên câu nằm ngay dưới vạch đỏ; nếu không có mới lấy câu đang chọn
  let target = subs.find((s) => t > s.start + 0.15 && t < s.end - 0.15);
  if (!target && state.selectedSubId !== null) {
    const sel = subs.find((s) => s.id === state.selectedSubId);
    if (sel && sel.end - sel.start >= 0.4) {
      target = sel;
    }
  }
  if (!target) {
    return showNotice("Hãy kéo vạch đỏ vào bên trong một câu thoại (hoặc chọn câu thoại cần tách) rồi bấm Tách câu.");
  }

  let splitT = t;
  if (!(splitT > target.start + 0.15 && splitT < target.end - 0.15)) {
    splitT = Number(((target.start + target.end) / 2).toFixed(3));
  }

  pushUndoSnapshot();
  const ratio = Math.max(0.15, Math.min(0.85, (splitT - target.start) / Math.max(0.1, target.end - target.start)));

  const splitSentence = (txt) => {
    const words = (txt || "").trim().split(/\s+/).filter(Boolean);
    if (words.length <= 1) return [txt || "", ""];
    const cutIdx = Math.max(1, Math.min(words.length - 1, Math.round(words.length * ratio)));
    return [words.slice(0, cutIdx).join(" "), words.slice(cutIdx).join(" ")];
  };

  const [tr1, tr2] = splitSentence(target.translated);
  const [or1, or2] = splitSentence(target.original);
  const maxId = subs.reduce((m, s) => Math.max(m, s.id), 0);
  const newSub = {
    id: maxId + 1,
    start: splitT,
    end: target.end,
    original: or2 || target.original,
    translated: tr2 || target.translated,
    audio_file: "",
    audio_duration: 0,
    fit_speed: 1.0,
    approved: false,
  };

  target.end = splitT;
  target.original = or1 || target.original;
  target.translated = tr1 || target.translated;
  target.audio_file = "";
  target.audio_duration = 0;

  subs.push(newSub);
  subs.sort((a, b) => a.start - b.start);
  state.selectedSubId = newSub.id;
  scheduleSync();
  renderStats();
  renderSubList();
  renderTimeline();
  updateSelectedBadge();
  showToast("Đã tách câu thoại", 100, `Tách thành câu #${target.id} và #${newSub.id} tại ${fmtTime(splitT)}`);
  hideToastLater(1800);
}

function mergeSelectedSubtitleWithNext() {
  if (!state.project) return;
  const subs = state.project.subtitles || [];
  subs.sort((a, b) => a.start - b.start);
  const target = getSubUnderPlayheadOrSelected();
  if (!target) return showNotice("Hãy bấm chọn một câu thoại màu vàng trên thanh Timeline để gộp với câu kế tiếp.");

  const idx = subs.findIndex((s) => s.id === target.id);
  if (idx < 0 || idx + 1 >= subs.length) {
    return showNotice("Đây đã là câu cuối cùng, không có câu kế tiếp để gộp.");
  }

  pushUndoSnapshot();
  const nextSub = subs[idx + 1];
  target.end = Math.max(target.end, nextSub.end);
  target.original = [target.original, nextSub.original].map((x) => (x || "").trim()).filter(Boolean).join(" ");
  target.translated = [target.translated, nextSub.translated].map((x) => (x || "").trim()).filter(Boolean).join(" ");
  target.audio_file = "";
  target.audio_duration = 0;

  subs.splice(idx + 1, 1);
  state.selectedSubId = target.id;
  scheduleSync();
  renderStats();
  renderSubList();
  renderTimeline();
  updateSelectedBadge();
  showToast("Đã gộp câu thoại", 100, `Đã gộp câu #${nextSub.id} vào câu #${target.id}. Bấm "🔊 Đọc câu" để tạo lại giọng.`);
  hideToastLater(2200);
}

function deleteSelectedOnTimeline() {
  if (!state.project) return;
  if (state.selectedSubId !== null) {
    const subs = state.project.subtitles || [];
    const idx = subs.findIndex((s) => s.id === state.selectedSubId);
    if (idx >= 0) {
      pushUndoSnapshot();
      const delId = subs[idx].id;
      subs.splice(idx, 1);
      state.selectedSubId = null;
      scheduleSync();
      renderStats();
      renderSubList();
      renderTimeline();
      updateSelectedBadge();
      updateLiveSubtitle(videoEl.currentTime || 0);
      showToast("Đã xoá câu thoại", 100, `Đã xoá câu #${delId} (Ctrl+Z để hoàn tác).`);
      hideToastLater(1800);
      return;
    }
  }
  if (state.selectedVidSegId !== null) {
    toggleSelectedVideoSegmentCut();
    return;
  }
  showNotice("Hãy bấm chọn một câu phụ đề (màu vàng) hoặc một đoạn hình nguồn trên Timeline trước khi xoá.");
}

function splitVideoSegmentAtPlayhead() {
  if (!state.project || !state.project.video) return showNotice("Chưa có video nguồn.");
  const segs = ensureVideoSegments();
  const t = Number((videoEl.currentTime || 0).toFixed(3));
  const idx = segs.findIndex((s) => t > s.start + 0.2 && t < s.end - 0.2);
  if (idx < 0) {
    return showNotice("Hãy di chuyển vạch đỏ đến vị trí muốn cắt trên video rồi bấm Cắt hình.");
  }
  pushUndoSnapshot();
  const seg = segs[idx];
  const maxId = segs.reduce((m, x) => Math.max(m, x.id), 0);
  const newSeg = {
    id: maxId + 1,
    start: t,
    end: seg.end,
    deleted: seg.deleted,
  };
  seg.end = t;
  segs.splice(idx + 1, 0, newSeg);
  state.selectedVidSegId = newSeg.id;
  state.selectedSubId = null;
  scheduleSync();
  renderTimeline();
  updateSelectedBadge();
  showToast("Đã cắt rãnh hình", 100, `Đã tách video tại ${fmtTime(t)}. Bấm chọn đoạn thừa rồi bấm "🚫 Bỏ/Giữ đoạn".`);
  hideToastLater(2400);
}

function toggleSelectedVideoSegmentCut() {
  if (!state.project || !state.project.video) return;
  const segs = ensureVideoSegments();
  let seg = null;
  if (state.selectedVidSegId !== null) {
    seg = segs.find((x) => x.id === state.selectedVidSegId);
  }
  if (!seg) {
    const t = videoEl.currentTime || 0;
    seg = segs.find((x) => t >= x.start && t <= x.end);
  }
  if (!seg) return showNotice("Hãy bấm chọn một đoạn trên rãnh Hình nguồn.");

  const keptCount = segs.filter((x) => !x.deleted).length;
  if (!seg.deleted && keptCount <= 1) {
    return showNotice("Không thể cắt bỏ đoạn cuối cùng còn lại của video! Hãy bấm 'Cắt hình' để tách nhỏ video trước.");
  }

  pushUndoSnapshot();
  seg.deleted = !seg.deleted;
  state.selectedVidSegId = seg.id;
  scheduleSync();
  renderTimeline();
  updateSelectedBadge();
  showToast(
    seg.deleted ? "Đã đánh dấu cắt bỏ đoạn hình" : "Đã khôi phục đoạn hình",
    100,
    seg.deleted
      ? `Đoạn #${seg.id} (${fmtTime(seg.start)}→${fmtTime(seg.end)}) sẽ tự nhảy qua khi xem và bị cắt bỏ khi Xuất Video.`
      : `Đoạn #${seg.id} đã được giữ lại.`
  );
  hideToastLater(2400);
}

function openQuickEditClipModal(sub) {
  state.editingClipId = sub.id;
  $("clipEditTitle").textContent = `✏️ Sửa nhanh câu thoại #${sub.id}`;
  $("clipEditStart").value = Number(sub.start).toFixed(2);
  $("clipEditEnd").value = Number(sub.end).toFixed(2);
  $("clipEditOrig").value = sub.original || "";
  $("clipEditTrans").value = sub.translated || "";
  openModal("clipEditModal");
}

function saveQuickEditClip(andDub = false) {
  const subs = (state.project && state.project.subtitles) || [];
  const sub = subs.find((s) => s.id === state.editingClipId);
  if (!sub) return;

  const newStart = Math.max(0, Number($("clipEditStart").value) || 0);
  const newEnd = Math.max(newStart + 0.2, Number($("clipEditEnd").value) || (newStart + 1.0));
  pushUndoSnapshot();
  sub.start = Number(newStart.toFixed(3));
  sub.end = Number(newEnd.toFixed(3));
  sub.original = $("clipEditOrig").value.trim();
  sub.translated = $("clipEditTrans").value.trim();
  subs.sort((a, b) => a.start - b.start);

  scheduleSync();
  renderStats();
  renderSubList();
  renderTimeline();
  updateSelectedBadge();
  updateLiveSubtitle(videoEl.currentTime || 0);
  closeModal("clipEditModal");

  if (andDub) {
    runSingleTts(sub);
  }
}

// ---------------- Subtitle List ----------------
function renderSubList() {
  const listEl = $("subList");
  const subs = (state.project && state.project.subtitles) || [];
  if (subs.length === 0) {
    listEl.innerHTML = `<div style="text-align:center; color:var(--text-muted); padding:32px 12px;">
      Chưa có phụ đề. Hãy bấm <strong>Tách lời thoại từ Video</strong> hoặc <strong>Nhập SRT</strong>.
    </div>`;
    return;
  }

  const q = state.searchQuery.trim().toLowerCase();
  const filtered = subs.filter((s) => {
    if (state.subFilterMode === "untranslated" && (s.translated || "").trim()) return false;
    if (state.subFilterMode === "no_audio" && (s.audio_file || "").trim()) return false;
    if (q) {
      const hay = `${s.id} ${s.original || ""} ${s.translated || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const frag = document.createDocumentFragment();
  filtered.forEach((s) => {
    const card = document.createElement("div");
    card.className = "sub-card" + (s.id === state.activeSubId ? " active" : "");
    card.dataset.subId = s.id;

    const hasAud = !!(s.audio_file || "").trim();
    const slotSec = Math.max(0.1, (Number(s.end) || 0) - (Number(s.start) || 0));
    let syncBadge = "";
    if (hasAud && s.audio_duration) {
      const spdTxt = s.fit_speed && Number(s.fit_speed) > 1.02 ? ` · x${Number(s.fit_speed).toFixed(2)}` : "";
      const isFit = Number(s.audio_duration) <= slotSec + 0.05;
      const badgeColor = isFit ? "#10b981" : "#f59e0b";
      syncBadge = `<span style="font-size:10px;color:${badgeColor};margin-left:4px;" title="Thời lượng đọc / Thời lượng sub">${Number(s.audio_duration).toFixed(2)}s/${slotSec.toFixed(2)}s${spdTxt}</span>`;
    } else if (!hasAud) {
      syncBadge = `<span style="font-size:10px;color:#f87171;margin-left:4px;">Thiếu giọng</span>`;
    }

    const head = document.createElement("div");
    head.className = "sub-card-head";
    head.innerHTML = `
      <span>#${s.id} · <span class="ts">${fmtTime(s.start)} → ${fmtTime(s.end)}</span>${syncBadge}</span>
      <span class="sub-card-actions">
        <button class="icon-btn ${hasAud ? "has-audio" : ""}" title="Tạo lại & Nghe thử câu này (tự khớp thời gian)" data-act="tts">🔊</button>
        <button class="icon-btn" title="Xoá câu này" data-act="del">🗑</button>
      </span>
    `;
    head.addEventListener("click", (ev) => {
      const act = ev.target.dataset.act;
      if (act === "tts") {
        ev.stopPropagation();
        runSingleTts(s);
      } else if (act === "del") {
        ev.stopPropagation();
        pushUndoSnapshot();
        state.project.subtitles = state.project.subtitles.filter((x) => x.id !== s.id);
        scheduleSync();
        renderStats();
        renderSubList();
        renderTimeline();
      } else {
        selectSubtitle(s.id, true);
      }
    });
    card.appendChild(head);

    if (state.subViewMode === "both" || state.subViewMode === "original") {
      const origDiv = document.createElement("div");
      origDiv.className = "sub-orig";
      origDiv.textContent = s.original || "(Trống)";
      origDiv.addEventListener("click", () => selectSubtitle(s.id, true));
      card.appendChild(origDiv);
    }

    if (state.subViewMode === "both" || state.subViewMode === "translated") {
      const ta = document.createElement("textarea");
      ta.className = "sub-trans-input";
      ta.rows = 2;
      ta.placeholder = "Chưa dịch... (nhập bản dịch tại đây)";
      ta.value = s.translated || "";
      ta.addEventListener("input", () => {
        s.translated = ta.value;
        scheduleSync();
        renderStats();
        updateLiveSubtitle(videoEl.currentTime);
      });
      ta.addEventListener("focus", () => {
        selectSubtitle(s.id, false);
      });
      card.appendChild(ta);
    }

    frag.appendChild(card);
  });

  listEl.innerHTML = "";
  listEl.appendChild(frag);
}

async function runSingleTts(sub) {
  const txt = (sub.translated || sub.original || "").trim();
  if (!txt) return showNotice("Câu thoại đang trống.");
  const st = state.project.settings;
  try {
    await apiPost("/api/project/sync", state.project);
    showToast("Đang đọc & khớp thời gian...", 45, `Tạo giọng đọc câu #${sub.id}...`);
    const res = await apiPost("/api/tts/single", {
      sub_id: sub.id,
      text: txt,
      voice: st.tts_voice || "vn_vuive_story",
      rate: Number(st.tts_rate || 0),
      pitch: Number(st.tts_pitch || 0),
      auto_fit: $("autoFitAudio").checked,
      max_speed: Number(($("maxAudioSpeed") && $("maxAudioSpeed").value) || st.max_audio_speed || 2.5),
    });
    sub.audio_file = "generated";
    sub.audio_duration = res.audio_duration || 0;
    sub.fit_speed = res.fit_speed || 1.0;
    sub.audio_ver = res.audio_ver || Date.now();
    renderStats();
    renderSubList();
    renderTimeline();
    ttsAudioEl.playbackRate = 1.0;
    ttsAudioEl.src = res.audio_url;
    ttsAudioEl.play().catch(() => {});
    const spdMsg = res.fit_speed > 1.02 ? ` (tốc độ khớp x${res.fit_speed})` : "";
    showToast("Hoàn tất", 100, `Đang phát câu #${sub.id} (${res.audio_duration}s${spdMsg})`);
    hideToastLater(2000);
  } catch (e) {
    showNotice("Lỗi tạo giọng đọc: " + e.message);
    hideToastLater(1000);
  }
}

// ---------------- WYSIWYG Overlays on Video ----------------
function renderOverlaysOnStage() {
  if (!state.project) return;
  const ov = state.project.overlays;

  const sm = ov.sub_mask;
  const smEl = $("ovSubMask");
  if (sm.mode === "off") {
    smEl.style.display = "none";
  } else {
    smEl.style.display = "block";
    smEl.style.left = `${(sm.x_pct || 0) * 100}%`;
    smEl.style.top = `${(sm.y_pct || 0.85) * 100}%`;
    smEl.style.width = `${(sm.w_pct || 1.0) * 100}%`;
    smEl.style.height = `${(sm.h_pct || 0.10) * 100}%`;
    if (sm.mode === "black") {
      smEl.style.backdropFilter = "none";
      smEl.style.background = `rgba(0,0,0,${(sm.strength || 80) / 100})`;
    } else {
      const px = Math.max(2, Math.round(((sm.strength || 80) / 100) * 16));
      smEl.style.background = "rgba(15,20,30,0.22)";
      smEl.style.backdropFilter = `blur(${px}px)`;
    }
  }

  const container = $("ovCustomMasksContainer");
  container.innerHTML = "";
  (ov.masks || []).forEach((m) => {
    if (m.enabled === false) return;
    const box = document.createElement("div");
    box.className = "ov-custom-mask";
    box.style.left = `${m.x_pct * 100}%`;
    box.style.top = `${m.y_pct * 100}%`;
    box.style.width = `${m.w_pct * 100}%`;
    box.style.height = `${m.h_pct * 100}%`;
    if (m.mode === "black") {
      box.style.background = `rgba(0,0,0,${(m.strength || 85) / 100})`;
    } else {
      box.style.background = "rgba(244,63,94,0.12)";
      box.style.backdropFilter = `blur(${Math.round(((m.strength || 85) / 100) * 14)}px)`;
    }
    const handle = document.createElement("div");
    handle.className = "ov-resize-handle";
    box.appendChild(handle);

    makeDraggableAndResizable(box, handle, m, () => {
      scheduleSync();
    });
    container.appendChild(box);
  });

  const lg = ov.logo;
  const lgBox = $("ovLogoBox");
  if (lg.enabled && lg.path) {
    lgBox.style.display = "block";
    lgBox.style.left = `${(lg.x_pct || 0.03) * 100}%`;
    lgBox.style.top = `${(lg.y_pct || 0.04) * 100}%`;
    lgBox.style.width = `${(lg.w_pct || 0.12) * 100}%`;
    lgBox.style.opacity = `${(lg.opacity ?? 100) / 100}`;
    const imgSrc = `/api/media/logo?p=${encodeURIComponent(lg.path)}`;
    if ($("ovLogoImg").dataset.p !== lg.path) {
      $("ovLogoImg").dataset.p = lg.path;
      $("ovLogoImg").src = imgSrc;
    }
  } else {
    lgBox.style.display = "none";
  }

  const wm = ov.watermark;
  const wmEl = $("ovWatermark");
  if (wm.enabled && (wm.text || "").trim()) {
    wmEl.style.display = "block";
    wmEl.textContent = wm.text;
    wmEl.style.left = `${(wm.x_pct ?? 0.5) * 100}%`;
    wmEl.style.top = `${(wm.y_pct ?? 0.68) * 100}%`;
    const scaleRatio = getVideoDisplayScale();
    wmEl.style.fontSize = `${Math.max(10, Math.round((wm.font_size || 28) * scaleRatio))}px`;
    wmEl.style.color = wm.color || "#ffffff";
    wmEl.style.opacity = `${(wm.opacity ?? 70) / 100}`;
  } else {
    wmEl.style.display = "none";
  }

  updateLiveSubtitle(videoEl.currentTime || 0);
}

function getVideoDisplayScale() {
  const vH = (state.project && state.project.video && state.project.video.height) || 1080;
  const dispH = videoEl.clientHeight || 480;
  return dispH / vH;
}

function makeDraggableAndResizable(el, handleEl, targetObj, onDone) {
  el.onmousedown = (e) => {
    if (e.target === handleEl) return;
    e.preventDefault();
    const layer = $("overlayLayer").getBoundingClientRect();
    const startX = e.clientX, startY = e.clientY;
    const origX = targetObj.x_pct, origY = targetObj.y_pct;
    const onMove = (ev) => {
      const dx = (ev.clientX - startX) / layer.width;
      const dy = (ev.clientY - startY) / layer.height;
      targetObj.x_pct = Math.max(0, Math.min(1 - (targetObj.w_pct || 0.05), origX + dx));
      targetObj.y_pct = Math.max(0, Math.min(1 - (targetObj.h_pct || 0.05), origY + dy));
      el.style.left = `${targetObj.x_pct * 100}%`;
      el.style.top = `${targetObj.y_pct * 100}%`;
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      if (onDone) onDone();
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  if (handleEl) {
    handleEl.onmousedown = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const layer = $("overlayLayer").getBoundingClientRect();
      const startX = e.clientX, startY = e.clientY;
      const origW = targetObj.w_pct, origH = targetObj.h_pct || 0.1;
      const onMove = (ev) => {
        const dx = (ev.clientX - startX) / layer.width;
        const dy = (ev.clientY - startY) / layer.height;
        targetObj.w_pct = Math.max(0.03, Math.min(1 - targetObj.x_pct, origW + dx));
        el.style.width = `${targetObj.w_pct * 100}%`;
        if ("h_pct" in targetObj) {
          targetObj.h_pct = Math.max(0.03, Math.min(1 - targetObj.y_pct, origH + dy));
          el.style.height = `${targetObj.h_pct * 100}%`;
        }
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        if (onDone) onDone();
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    };
  }
}

function setupStaticOverlayDrags() {
  const lgBox = $("ovLogoBox");
  const lgHandle = lgBox.querySelector(".ov-resize-handle");
  lgBox.onmousedown = (e) => {
    if (e.target === lgHandle || !state.project) return;
    e.preventDefault();
    const lg = state.project.overlays.logo;
    const layer = $("overlayLayer").getBoundingClientRect();
    const sx = e.clientX, sy = e.clientY, ox = lg.x_pct, oy = lg.y_pct;
    const onMove = (ev) => {
      lg.x_pct = Math.max(0, Math.min(0.95, ox + (ev.clientX - sx) / layer.width));
      lg.y_pct = Math.max(0, Math.min(0.95, oy + (ev.clientY - sy) / layer.height));
      renderOverlaysOnStage();
    };
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); scheduleSync(); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };
  lgHandle.onmousedown = (e) => {
    if (!state.project) return;
    e.preventDefault(); e.stopPropagation();
    const lg = state.project.overlays.logo;
    const layer = $("overlayLayer").getBoundingClientRect();
    const sx = e.clientX, ow = lg.w_pct;
    const onMove = (ev) => {
      lg.w_pct = Math.max(0.03, Math.min(0.6, ow + (ev.clientX - sx) / layer.width));
      $("logoSize").value = Math.round(lg.w_pct * 100);
      $("logoSizeVal").textContent = `${Math.round(lg.w_pct * 100)}%`;
      renderOverlaysOnStage();
    };
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); scheduleSync(); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const wmEl = $("ovWatermark");
  wmEl.onmousedown = (e) => {
    if (!state.project) return;
    e.preventDefault();
    const wm = state.project.overlays.watermark;
    const layer = $("overlayLayer").getBoundingClientRect();
    const sx = e.clientX, sy = e.clientY, ox = wm.x_pct, oy = wm.y_pct;
    const onMove = (ev) => {
      wm.x_pct = Math.max(0.05, Math.min(0.95, ox + (ev.clientX - sx) / layer.width));
      wm.y_pct = Math.max(0.05, Math.min(0.95, oy + (ev.clientY - sy) / layer.height));
      renderOverlaysOnStage();
    };
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); scheduleSync(); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const smEl = $("ovSubMask");
  smEl.onmousedown = (e) => {
    if (!state.project) return;
    e.preventDefault();
    const sm = state.project.overlays.sub_mask;
    const layer = $("overlayLayer").getBoundingClientRect();
    const sy = e.clientY, oy = sm.y_pct;
    const onMove = (ev) => {
      sm.y_pct = Math.max(0, Math.min(1 - sm.h_pct, oy + (ev.clientY - sy) / layer.height));
      $("subMaskY").value = Math.round(sm.y_pct * 100);
      $("subMaskYVal").textContent = `${Math.round(sm.y_pct * 100)}%`;
      renderOverlaysOnStage();
    };
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); scheduleSync(); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };
}

function renderCustomMasksPanel() {
  const list = $("customMaskList");
  const masks = (state.project && state.project.overlays && state.project.overlays.masks) || [];
  if (masks.length === 0) {
    list.innerHTML = `<div style="font-size:11.5px; color:var(--text-muted);">Chưa có vùng che phụ nào.</div>`;
    return;
  }
  list.innerHTML = "";
  masks.forEach((m, idx) => {
    const row = document.createElement("div");
    row.className = "mask-item-row";
    row.innerHTML = `
      <span style="font-size:12px;">Vùng #${idx + 1}</span>
      <select style="width:92px; padding:3px 5px; font-size:11px;" data-idx="${idx}">
        <option value="blur" ${m.mode === "blur" ? "selected" : ""}>Làm mờ</option>
        <option value="black" ${m.mode === "black" ? "selected" : ""}>Nền đen</option>
      </select>
      <button class="btn btn-sm btn-danger" data-del="${idx}">Xoá</button>
    `;
    row.querySelector("select").onchange = (ev) => {
      m.mode = ev.target.value;
      renderOverlaysOnStage();
      scheduleSync();
    };
    row.querySelector("button").onclick = () => {
      state.project.overlays.masks.splice(idx, 1);
      renderCustomMasksPanel();
      renderOverlaysOnStage();
      renderTimeline();
      scheduleSync();
    };
    list.appendChild(row);
  });
}

// ---------------- Real-Time 60fps Subtitle, Audio Sync & Cut-Segment Skip ----------------
function skipDeletedVideoSegmentIfNeeded(curTime) {
  if (!state.project || videoEl.paused) return false;
  const segs = state.project.video_segments || [];
  const delSeg = segs.find((s) => s.deleted && curTime >= s.start && curTime < s.end - 0.04);
  if (delSeg) {
    const nextKept = segs.find((s) => !s.deleted && s.start >= delSeg.end - 0.05);
    ttsAudioEl.pause();
    lastPlayedSubId = null;
    if (nextKept) {
      videoEl.currentTime = nextKept.start;
    } else {
      videoEl.pause();
    }
    return true;
  }
  return false;
}

function playSyncedSubAudio(activeSub, curTime) {
  const mixMode = (state.project.audio_mix && state.project.audio_mix.mode) || "keep_orig";
  if (mixMode === "orig_only" || !activeSub.audio_file) return;

  const autoFit = state.project.settings ? state.project.settings.auto_fit_audio !== false : true;
  const maxSpd = Math.min(3.5, Number((state.project.settings && state.project.settings.max_audio_speed) || 2.5));
  const targetSubId = activeSub.id;
  const ver = activeSub.audio_ver || 1;
  const lateOffset = Math.max(0, curTime - Number(activeSub.start));

  const subs = state.project.subtitles || [];
  let hardEnd = Number(activeSub.end);
  const idx = subs.findIndex((x) => x.id === activeSub.id);
  if (idx >= 0 && idx + 1 < subs.length) {
    const nextStart = Number(subs[idx + 1].start) - 0.03;
    if (nextStart > Number(activeSub.start) + 0.15) {
      hardEnd = Math.min(hardEnd, nextStart);
    }
  }

  ttsAudioEl.pause();
  ttsAudioEl.playbackRate = 1.0;
  ttsAudioEl.volume = Math.min(1, Math.max(0, Number((state.project.audio_mix && state.project.audio_mix.dub_volume) || 1)));

  const startPlayback = () => {
    if (videoEl.paused || lastPlayedSubId !== targetSubId) return;
    const realDur = Number.isFinite(ttsAudioEl.duration) && ttsAudioEl.duration > 0
      ? ttsAudioEl.duration
      : Number(activeSub.audio_duration || 0);

    let startOffset = 0;
    if (lateOffset > 0.25 && realDur > lateOffset + 0.08) {
      startOffset = lateOffset;
      try { ttsAudioEl.currentTime = startOffset; } catch (_) {}
    }

    const nowRemSlot = Math.max(0.15, hardEnd - videoEl.currentTime);
    const remAudio = Math.max(0.05, realDur - startOffset);
    if (autoFit && realDur > 0 && remAudio > nowRemSlot * 1.02) {
      const rate = Math.min(maxSpd, Math.max(1.0, remAudio / nowRemSlot));
      ttsAudioEl.playbackRate = rate;
    } else {
      ttsAudioEl.playbackRate = 1.0;
    }

    ttsAudioEl.play().catch(() => {});
  };

  ttsAudioEl.onloadedmetadata = startPlayback;
  ttsAudioEl.src = `/api/media/audio/${targetSubId}?v=${ver}`;
  ttsAudioEl.load();
}

function updateLiveSubtitle(curTime) {
  const el = $("ovSubtitleLive");
  const span = el.querySelector("span");
  if (!state.project) return;
  const st = state.project.subtitle_style || {};
  const subs = state.project.subtitles || [];
  const active = subs.find((s) => curTime >= s.start && curTime <= s.end);

  if (active) {
    if (st.enabled) {
      const txt = (active.translated || active.original || "").trim();
      span.style.display = txt ? "inline-block" : "none";
      span.textContent = txt;
      const scale = getVideoDisplayScale();
      span.style.fontFamily = st.font_name || "Arial";
      span.style.fontSize = `${Math.max(11, Math.round((st.font_size || 44) * scale))}px`;
      span.style.color = st.color || "#ffffff";
      span.style.fontWeight = st.bold !== false ? "700" : "400";
      const ow = Math.max(0.5, (st.outline_width || 2.5) * scale);
      const oc = st.outline_color || "#000000";
      span.style.textShadow = `-${ow}px -${ow}px 0 ${oc}, ${ow}px -${ow}px 0 ${oc}, -${ow}px ${ow}px 0 ${oc}, ${ow}px ${ow}px 0 ${oc}, 0 2px 6px rgba(0,0,0,0.85)`;
      span.style.background = st.bg_box ? "rgba(0,0,0,0.68)" : "transparent";
      el.style.bottom = `${st.margin_bottom_pct ?? 5.5}%`;
    } else {
      span.textContent = "";
      span.style.display = "none";
    }

    if (state.activeSubId !== active.id) {
      state.activeSubId = active.id;
      highlightActiveSubCard(active.id);
    }

    if (!videoEl.paused && active.audio_file && lastPlayedSubId !== active.id) {
      lastPlayedSubId = active.id;
      playSyncedSubAudio(active, curTime);
    }
  } else {
    span.textContent = "";
    span.style.display = "none";
  }
}

function startRafSyncLoop() {
  stopRafSyncLoop();
  const tick = () => {
    if (!videoEl.paused && !videoEl.ended) {
      const t = videoEl.currentTime;
      if (!skipDeletedVideoSegmentIfNeeded(t)) {
        updatePlayhead(t);
        updateLiveSubtitle(t);
      }
      rafSyncId = requestAnimationFrame(tick);
    }
  };
  rafSyncId = requestAnimationFrame(tick);
}

function stopRafSyncLoop() {
  if (rafSyncId !== null) {
    cancelAnimationFrame(rafSyncId);
    rafSyncId = null;
  }
}

function highlightActiveSubCard(subId) {
  document.querySelectorAll(".sub-card.active").forEach((c) => c.classList.remove("active"));
  const card = document.querySelector(`.sub-card[data-sub-id="${subId}"]`);
  if (card) {
    card.classList.add("active");
    if ($("autoScrollSub").checked) {
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }
}

function applyLiveAudioVolumes() {
  if (!state.project) return;
  const am = state.project.audio_mix || {};
  if (am.mode === "mute_orig") {
    videoEl.muted = true;
  } else {
    videoEl.muted = false;
    videoEl.volume = Math.min(1, Math.max(0, Number(am.orig_volume ?? 0.25)));
  }
  ttsAudioEl.volume = Math.min(1, Math.max(0, Number(am.dub_volume ?? 1.0)));
}

// ---------------- Interactive Timeline Renderer (Drag / Trim / Split / Merge / Video Cuts) ----------------
function getTimelinePxPerSec() {
  const dur = Math.max(10, (state.project && state.project.video && state.project.video.duration) || 120);
  const availW = Math.max(600, $("timelineScroll").clientWidth - 20);
  const fitPx = availW / dur;
  return Math.max(fitPx, state.pxPerSecBase * state.timelineZoom);
}

function showDragTooltip(x, y, text) {
  const tip = $("tlDragTooltip");
  tip.textContent = text;
  tip.style.left = `${x + 12}px`;
  tip.style.top = `${y - 28}px`;
  tip.style.display = "block";
}

function hideDragTooltip() {
  $("tlDragTooltip").style.display = "none";
}

function attachSubClipInteractions(clipEl, sub, pxPerSec, maxDur) {
  const handleL = clipEl.querySelector(".tl-trim-handle.left");
  const handleR = clipEl.querySelector(".tl-trim-handle.right");

  const startDrag = (mode, ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    selectSubtitle(sub.id, false);

    const startX = ev.clientX;
    const origStart = Number(sub.start);
    const origEnd = Number(sub.end);
    const origLen = origEnd - origStart;
    let moved = false;
    let snapshotTaken = false;

    const onMove = (me) => {
      const dxPx = me.clientX - startX;
      if (!moved && Math.abs(dxPx) < 3) return;
      if (!snapshotTaken) {
        pushUndoSnapshot();
        snapshotTaken = true;
      }
      moved = true;
      const dt = dxPx / pxPerSec;

      if (mode === "move") {
        let ns = Math.max(0, Math.min(maxDur - origLen, origStart + dt));
        let ne = ns + origLen;
        sub.start = Number(ns.toFixed(3));
        sub.end = Number(ne.toFixed(3));
      } else if (mode === "left") {
        let ns = Math.max(0, Math.min(origEnd - 0.25, origStart + dt));
        sub.start = Number(ns.toFixed(3));
      } else if (mode === "right") {
        let ne = Math.max(origStart + 0.25, Math.min(maxDur, origEnd + dt));
        sub.end = Number(ne.toFixed(3));
      }

      clipEl.style.left = `${sub.start * pxPerSec}px`;
      clipEl.style.width = `${Math.max(6, (sub.end - sub.start) * pxPerSec)}px`;

      // Di chuyển luôn thanh xanh giọng đọc đi kèm theo thời gian thực
      const ttsClip = document.querySelector(`.tl-clip.tts[data-sub-id="${sub.id}"]`);
      if (ttsClip) {
        ttsClip.style.left = `${sub.start * pxPerSec}px`;
        const aDur = sub.audio_duration ? Math.min(sub.end - sub.start, sub.audio_duration) : (sub.end - sub.start);
        ttsClip.style.width = `${Math.max(4, aDur * pxPerSec)}px`;
      }

      updateSelectedBadge();
      showDragTooltip(me.clientX, me.clientY, `#${sub.id}  ${fmtTime(sub.start)} → ${fmtTime(sub.end)} (${(sub.end - sub.start).toFixed(2)}s)`);
    };

    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      hideDragTooltip();
      if (moved) {
        state.project.subtitles.sort((a, b) => a.start - b.start);
        scheduleSync();
        renderSubList();
        renderTimeline();
        updateLiveSubtitle(videoEl.currentTime || 0);
      } else {
        seekTo(sub.start);
      }
    };

    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  clipEl.addEventListener("mousedown", (e) => {
    if (e.target === handleL) startDrag("left", e);
    else if (e.target === handleR) startDrag("right", e);
    else startDrag("move", e);
  });

  clipEl.addEventListener("dblclick", (e) => {
    e.stopPropagation();
    openQuickEditClipModal(sub);
  });
}

function renderTimeline() {
  if (!state.project) return;
  const dur = Math.max(10, (state.project.video && state.project.video.duration) || 120);
  const pxPerSec = getTimelinePxPerSec();
  const totalW = Math.max($("timelineScroll").clientWidth, Math.ceil(dur * pxPerSec) + 40);

  const canvas = $("timelineCanvas");
  canvas.style.width = `${totalW}px`;

  const ruler = $("tlRuler");
  ruler.innerHTML = "";
  let stepSec = 10;
  if (pxPerSec > 35) stepSec = 2;
  else if (pxPerSec > 15) stepSec = 5;
  else if (pxPerSec < 3) stepSec = 60;
  else if (pxPerSec < 6) stepSec = 30;

  for (let t = 0; t <= dur; t += stepSec) {
    const tick = document.createElement("div");
    tick.className = "ruler-tick";
    tick.style.left = `${t * pxPerSec}px`;
    tick.textContent = fmtMMSS(t);
    ruler.appendChild(tick);
  }

  const laneSub = $("laneSub");
  const laneTts = $("laneTts");
  laneSub.innerHTML = "";
  laneTts.innerHTML = "";
  const subs = state.project.subtitles || [];
  const subFrag = document.createDocumentFragment();
  const ttsFrag = document.createDocumentFragment();

  subs.forEach((s) => {
    const left = s.start * pxPerSec;
    const width = Math.max(6, (s.end - s.start) * pxPerSec);
    const clip = document.createElement("div");
    const hasAudio = !!(s.audio_file || "").trim();
    clip.className = "tl-clip sub" + (s.id === state.selectedSubId ? " selected" : "") + (!hasAudio ? " missing-tts" : "");
    clip.dataset.subId = s.id;
    clip.style.left = `${left}px`;
    clip.style.width = `${width}px`;
    clip.title = `#${s.id} (${fmtTime(s.start)}→${fmtTime(s.end)})\n${s.translated || s.original}\n[Kéo di chuyển · Kéo mép co giãn · Bấm đúp sửa chữ]`;

    const hL = document.createElement("div");
    hL.className = "tl-trim-handle left";
    const hR = document.createElement("div");
    hR.className = "tl-trim-handle right";
    const lbl = document.createElement("span");
    lbl.textContent = width > 28 ? (s.translated || s.original || `#${s.id}`) : "";
    clip.appendChild(hL);
    clip.appendChild(lbl);
    clip.appendChild(hR);

    attachSubClipInteractions(clip, s, pxPerSec, dur);
    subFrag.appendChild(clip);

    if (hasAudio) {
      const aDur = s.audio_duration ? Math.min(s.end - s.start, s.audio_duration) : (s.end - s.start);
      const tWidth = Math.max(4, aDur * pxPerSec);
      const tClip = document.createElement("div");
      tClip.className = "tl-clip tts" + (s.id === state.selectedSubId ? " selected" : "");
      tClip.dataset.subId = s.id;
      tClip.style.left = `${left}px`;
      tClip.style.width = `${tWidth}px`;
      tClip.title = s.fit_speed > 1.02 ? `Giọng #${s.id} (${s.audio_duration}s · x${s.fit_speed})` : `Giọng #${s.id}`;
      tClip.textContent = tWidth > 32 ? `🔊 #${s.id}` : "";
      tClip.onclick = () => selectSubtitle(s.id, true);
      tClip.ondblclick = () => runSingleTts(s);
      ttsFrag.appendChild(tClip);
    }
  });
  laneSub.appendChild(subFrag);
  laneTts.appendChild(ttsFrag);

  const laneText = $("laneText");
  laneText.innerHTML = "";
  const ov = state.project.overlays || {};
  if ((ov.watermark && ov.watermark.enabled && ov.watermark.text) || (ov.logo && ov.logo.enabled && ov.logo.path)) {
    const c = document.createElement("div");
    c.className = "tl-clip text";
    c.style.left = "0px";
    c.style.width = `${dur * pxPerSec}px`;
    c.textContent = `Logo / Chữ: ${ov.watermark?.text || "Logo PNG"}`;
    laneText.appendChild(c);
  }

  const laneMask = $("laneMask");
  laneMask.innerHTML = "";
  const hasMask = (ov.sub_mask && ov.sub_mask.mode !== "off") || (ov.masks && ov.masks.length > 0);
  if (hasMask) {
    const c = document.createElement("div");
    c.className = "tl-clip mask";
    c.style.left = "0px";
    c.style.width = `${dur * pxPerSec}px`;
    c.textContent = `Lớp che (${ov.sub_mask.mode !== "off" ? "Che sub cũ" : ""}${ov.masks.length ? ` + ${ov.masks.length} vùng` : ""})`;
    laneMask.appendChild(c);
  }

  const laneVid = $("laneVid");
  laneVid.innerHTML = "";
  if (state.project.video) {
    const segs = ensureVideoSegments();
    segs.forEach((seg) => {
      const c = document.createElement("div");
      c.className = "tl-clip vid-seg" + (seg.deleted ? " deleted" : "") + (seg.id === state.selectedVidSegId ? " selected" : "");
      c.dataset.segId = seg.id;
      c.style.left = `${seg.start * pxPerSec}px`;
      c.style.width = `${Math.max(8, (seg.end - seg.start) * pxPerSec - 2)}px`;
      c.title = `Đoạn hình #${seg.id}: ${fmtTime(seg.start)}→${fmtTime(seg.end)} (${seg.deleted ? "ĐÃ ĐÁNH DẤU CẮT BỎ" : "GIỮ LẠI"})\n[Bấm chọn · Bấm đúp để bật/tắt cắt bỏ]`;
      c.textContent = seg.deleted
        ? `✂ BỎ #${seg.id} (${fmtMMSS(seg.end - seg.start)})`
        : (segs.length === 1 ? `🎬 ${state.project.video.filename} (${fmtMMSS(dur)})` : `🎬 Đoạn #${seg.id} (${fmtMMSS(seg.end - seg.start)})`);
      c.onclick = () => {
        selectVideoSegment(seg.id);
        seekTo(seg.start);
      };
      c.ondblclick = (e) => {
        e.stopPropagation();
        selectVideoSegment(seg.id);
        toggleSelectedVideoSegmentCut();
      };
      laneVid.appendChild(c);
    });
  }

  updatePlayhead(videoEl.currentTime || 0);
}

function updatePlayhead(sec) {
  const pxPerSec = getTimelinePxPerSec();
  $("playhead").style.left = `${sec * pxPerSec}px`;
  const dur = (state.project && state.project.video && state.project.video.duration) || videoEl.duration || 0;
  $("timecodeDisplay").textContent = `${fmtTime(sec)} / ${fmtTime(dur)}`;
}

function seekTo(sec) {
  if (!videoEl.src) return;
  videoEl.currentTime = Math.max(0, sec);
  lastPlayedSubId = null;
  ttsAudioEl.pause();
  updatePlayhead(videoEl.currentTime);
  updateLiveSubtitle(videoEl.currentTime);
}

// ---------------- Manual Web AI Modal ----------------
async function openManualAiModal() {
  if (!state.project || !(state.project.subtitles || []).length) {
    return showNotice("Chưa có phụ đề nào. Hãy tách lời thoại từ video hoặc nhập file SRT trước!");
  }
  openModal("manualAiModal");
  await recalcManualBatches();
}

async function recalcManualBatches() {
  const req = {
    max_chars: Number($("manualMaxChars").value || 45000),
    max_lines: Number($("manualMaxLines").value || 500),
    scope: $("manualScope").value,
    target_lang: $("targetLang").value,
    style: $("translateStyle").value,
    movie_notes: $("manualNotes").value,
    compact_from_batch2: $("manualCompact").checked,
  };
  const res = await apiPost("/api/translate/manual-batches", req);
  state.manualBatches = res.batches || [];
  state.manualBatchIdx = 0;
  renderManualBatchUI();
}

function renderManualBatchUI() {
  const pillsEl = $("batchPills");
  pillsEl.innerHTML = "";
  const subs = state.project.subtitles || [];
  const trCount = subs.filter((s) => (s.translated || "").trim()).length;
  $("manualProgressText").textContent = `Tiến độ phim: ${trCount}/${subs.length} câu đã dịch · Còn ${subs.length - trCount} câu chưa dịch`;

  if (state.manualBatches.length === 0) {
    pillsEl.innerHTML = `<span style="color:var(--accent-green);">Tất cả câu thoại trong phạm vi đã được dịch xong!</span>`;
    $("promptPreviewArea").value = "";
    $("manualCompareBody").innerHTML = "";
    return;
  }

  state.manualBatches.forEach((b, idx) => {
    const btn = document.createElement("button");
    btn.className = "batch-pill" + (idx === state.manualBatchIdx ? " active" : "");
    btn.textContent = `Lô ${b.batch_index} (${b.count} câu · #${b.first_id}-#${b.last_id})`;
    btn.onclick = () => {
      state.manualBatchIdx = idx;
      $("manualPasteInput").value = "";
      state.manualParsedMap = {};
      renderManualBatchUI();
    };
    pillsEl.appendChild(btn);
  });

  const cur = state.manualBatches[state.manualBatchIdx];
  $("batchMetaInfo").textContent =
    `Lô ${cur.batch_index}/${cur.total_batches} · ${cur.count} câu (#${cur.first_id}-#${cur.last_id}) · ${cur.start_time}-${cur.end_time} · ${cur.char_count.toLocaleString()} ký tự (~${cur.est_tokens.toLocaleString()} token)`;
  $("btnCopyPrompt").textContent = `📋 Copy Prompt + Sub Lô ${cur.batch_index} (${cur.count} câu)`;
  $("promptPreviewArea").value = cur.prompt;
  renderManualCompareTable();
}

async function parseManualPaste() {
  const cur = state.manualBatches[state.manualBatchIdx];
  if (!cur) return;
  const raw = $("manualPasteInput").value;
  if (!raw.trim()) {
    state.manualParsedMap = {};
    renderManualCompareTable();
    return;
  }
  const validIds = cur.items.map((x) => x.id);
  const res = await apiPost("/api/translate/manual-parse", { raw_text: raw, valid_ids: validIds });
  state.manualParsedMap = res.parsed || {};
  renderManualCompareTable();
}

function renderManualCompareTable() {
  const cur = state.manualBatches[state.manualBatchIdx];
  const tbody = $("manualCompareBody");
  if (!cur) {
    tbody.innerHTML = "";
    return;
  }
  const matched = Object.keys(state.manualParsedMap).length;
  $("manualMatchCount").textContent = `${matched}/${cur.count} câu`;
  $("btnApplyBatch").textContent =
    state.manualBatchIdx + 1 < state.manualBatches.length
      ? `✔ Áp dụng ${matched} câu & sang Lô ${state.manualBatchIdx + 2}`
      : `✔ Áp dụng ${matched} câu & Hoàn tất`;

  const rows = [];
  cur.items.forEach((item) => {
    const tr = state.manualParsedMap[String(item.id)] || state.manualParsedMap[item.id] || "";
    if (state.manualCompareFilter === "missing" && tr) return;
    rows.push(`
      <tr class="${tr ? "" : "missing"}">
        <td><strong>#${item.id}</strong><br/><span style="color:#64748b;font-size:10.5px;">${fmtTime(item.start)}-${fmtTime(item.end)}</span></td>
        <td>${escapeHtml(item.original)}</td>
        <td>${tr ? escapeHtml(tr) : "(Chưa khớp / thiếu)"}</td>
      </tr>
    `);
  });
  tbody.innerHTML = rows.join("");
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[c]));
}

// ---------------- Event Bindings ----------------
function updateApiBoxVisibility() {
  const prov = $("translateProvider").value;
  $("apiConfigBox").style.display = prov === "google_free" ? "none" : "flex";
  $("apiBaseUrlField").style.display = prov === "openai" ? "flex" : "none";
  if (prov === "gemini" && !$("apiModelInput").value) $("apiModelInput").value = "gemini-3.5-flash-lite";
  if (prov === "openai" && $("apiModelInput").value.startsWith("gemini")) $("apiModelInput").value = "gpt-4o-mini";
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(btn.dataset.tab).classList.add("active");
    };
  });

  const triggerOpenVideo = async () => {
    const r = await pickNativeFile("video");
    if (r.path) {
      showToast("Đang nạp video...", 40, r.path);
      await apiPost("/api/video/load", { path: r.path });
      await reloadState();
      hideToastLater(1200);
    } else if (!r.handled) {
      $("fallbackVideoInput").click();
    }
  };
  $("btnAddVideo").onclick = triggerOpenVideo;
  $("emptyDropZone").onclick = triggerOpenVideo;

  $("fallbackVideoInput").onchange = async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    showToast("Đang nạp video...", 50, f.name);
    await fetch("/api/video/upload", { method: "POST", body: fd });
    await reloadState();
    hideToastLater(1200);
    ev.target.value = "";
  };

  $("btnImportSrt").onclick = async () => {
    const r = await pickNativeFile("srt");
    if (r.path) {
      await apiPost("/api/srt/import", { path: r.path });
      await reloadState();
    } else if (!r.handled) {
      $("fallbackSrtInput").click();
    }
  };

  $("fallbackSrtInput").onchange = async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    const content = await f.text();
    await apiPost("/api/srt/import", { content });
    await reloadState();
    ev.target.value = "";
  };

  $("btnExportSrt").onclick = () => {
    window.open("/api/srt/export?translated=true", "_blank");
  };

  $("btnNewProject").onclick = async () => {
    if (!(await showConfirmDialog("Tạo dự án mới? Các thay đổi chưa lưu sẽ bị đặt lại."))) return;
    await apiPost("/api/project/new");
    videoEl.removeAttribute("src");
    delete videoEl.dataset.loadedPath;
    state.undoStack = [];
    state.selectedSubId = null;
    state.selectedVidSegId = null;
    await reloadState();
  };

  $("btnSaveProject").onclick = async () => {
    await apiPost("/api/project/sync", state.project);
    const r = await pickNativeFile("save_project", `${state.project.name || "project"}.dubproj`);
    if (r.handled && !r.path) return;
    const res = await apiPost("/api/project/save", { path: r.path || "" });
    showToast("Đã lưu dự án", 100, res.saved);
    hideToastLater(2200);
  };

  $("btnOpenProject").onclick = async () => {
    const r = await pickNativeFile("open_project");
    if (!r.path) return;
    await apiPost("/api/project/load", { path: r.path });
    delete videoEl.dataset.loadedPath;
    state.undoStack = [];
    await reloadState();
  };

  const bindSetting = (elId, key, transform = (v) => v) => {
    const el = $(elId);
    if (!el) return;
    const evName = el.type === "checkbox" || el.tagName === "SELECT" ? "change" : "input";
    el.addEventListener(evName, () => {
      if (!state.project) return;
      state.project.settings[key] = transform(el.type === "checkbox" ? el.checked : el.value);
      scheduleSync();
    });
  };
  bindSetting("asrModel", "asr_model");
  bindSetting("asrBeam", "asr_beam", (v) => Number(v || 2));
  bindSetting("asrLang", "asr_lang");
  bindSetting("asrVadMode", "asr_vad_mode");
  bindSetting("targetLang", "target_lang");
  bindSetting("translateProvider", "translate_provider");
  bindSetting("translateStyle", "translate_style");
  bindSetting("apiKeyInput", "api_key");
  bindSetting("apiModelInput", "api_model");
  bindSetting("apiBaseUrlInput", "api_base_url");
  bindSetting("onlyMissingTranslate", "only_missing_translate");
  bindSetting("ttsVoice", "tts_voice");
  bindSetting("onlyMissingTts", "only_missing_tts");
  bindSetting("autoFitAudio", "auto_fit_audio");
  bindSetting("maxAudioSpeed", "max_audio_speed", (v) => Number(v || 2.5));

  $("translateProvider").addEventListener("change", updateApiBoxVisibility);
  $("ttsRate").oninput = () => {
    $("ttsRateVal").textContent = `${$("ttsRate").value}%`;
    state.project.settings.tts_rate = Number($("ttsRate").value);
    scheduleSync();
  };
  $("ttsPitch").oninput = () => {
    $("ttsPitchVal").textContent = `${$("ttsPitch").value}Hz`;
    state.project.settings.tts_pitch = Number($("ttsPitch").value);
    scheduleSync();
  };

  // Workflow Run Buttons
  $("btnRunAsr").onclick = async () => {
    try {
      const vadMode = ($("asrVadMode") && $("asrVadMode").value) || "gentle";
      const res = await apiPost("/api/asr/run", {
        model_size: $("asrModel").value,
        language: $("asrLang").value,
        vad_filter: vadMode !== "off",
        vad_mode: vadMode,
        beam_size: Number(($("asrBeam") && $("asrBeam").value) || 2),
      });
      pollJob(res.job_id);
    } catch (e) { showNotice(e.message); }
  };

  $("btnAutoTranslate").onclick = async () => {
    try {
      const res = await apiPost("/api/translate/auto", {
        provider: $("translateProvider").value,
        target_lang: $("targetLang").value,
        style: $("translateStyle").value,
        api_key: $("apiKeyInput").value,
        api_model: $("apiModelInput").value,
        api_base_url: $("apiBaseUrlInput").value,
        movie_notes: $("manualNotes").value,
        only_missing: $("onlyMissingTranslate").checked,
      });
      pollJob(res.job_id);
    } catch (e) { showNotice(e.message); }
  };

  $("btnOpenManualAi").onclick = openManualAiModal;
  $("btnRecalcBatches").onclick = recalcManualBatches;
  $("manualPasteInput").oninput = parseManualPaste;

  $("btnCopyPrompt").onclick = async () => {
    const cur = state.manualBatches[state.manualBatchIdx];
    if (!cur) return;
    await navigator.clipboard.writeText(cur.prompt);
    const btn = $("btnCopyPrompt");
    const old = btn.textContent;
    btn.textContent = "✔ Đã copy Prompt vào Clipboard!";
    setTimeout(() => (btn.textContent = old), 1800);
  };

  $("btnPasteClipboard").onclick = async () => {
    try {
      const txt = await navigator.clipboard.readText();
      $("manualPasteInput").value = txt;
      await parseManualPaste();
    } catch (e) {
      showNotice("Hãy bấm Ctrl+V trực tiếp vào ô dán.");
    }
  };

  $("btnClearPaste").onclick = () => {
    $("manualPasteInput").value = "";
    state.manualParsedMap = {};
    renderManualCompareTable();
  };

  document.querySelectorAll("#manualCompareFilter .pill").forEach((p) => {
    p.onclick = () => {
      document.querySelectorAll("#manualCompareFilter .pill").forEach((x) => x.classList.remove("active"));
      p.classList.add("active");
      state.manualCompareFilter = p.dataset.val;
      renderManualCompareTable();
    };
  });

  $("btnApplyBatch").onclick = async () => {
    const count = Object.keys(state.manualParsedMap).length;
    if (count === 0) return showNotice("Chưa có câu dịch nào khớp để áp dụng.");
    await apiPost("/api/translate/manual-apply", {
      translations: state.manualParsedMap,
      overwrite_approved: true,
    });
    await reloadState();
    if (state.manualBatchIdx + 1 < state.manualBatches.length) {
      state.manualBatchIdx += 1;
      $("manualPasteInput").value = "";
      state.manualParsedMap = {};
      renderManualBatchUI();
    } else {
      closeModal("manualAiModal");
      showToast("Hoàn tất dịch thủ công", 100, `Đã nạp thành công bản dịch vào dự án!`);
      hideToastLater(2500);
    }
  };

  const triggerBatchTts = async (forceOnlyMissing = null) => {
    try {
      await apiPost("/api/project/sync", state.project);
      const res = await apiPost("/api/tts/run", {
        voice: $("ttsVoice").value,
        rate: Number($("ttsRate").value),
        pitch: Number($("ttsPitch").value),
        only_missing: forceOnlyMissing !== null ? forceOnlyMissing : $("onlyMissingTts").checked,
        auto_fit: $("autoFitAudio").checked,
        max_speed: Number(($("maxAudioSpeed") && $("maxAudioSpeed").value) || 2.5),
      });
      pollJob(res.job_id);
    } catch (e) { showNotice(e.message); }
  };

  $("btnRunTts").onclick = () => triggerBatchTts(null);
  $("btnDubMissingQuick").onclick = () => triggerBatchTts(true);

  $("btnRun3Steps").onclick = async () => {
    try {
      await apiPost("/api/project/sync", state.project);
      const res = await apiPost("/api/pipeline/run3steps");
      pollJob(res.job_id);
    } catch (e) { showNotice(e.message); }
  };

  // Player controls
  $("btnPlayPause").onclick = () => {
    if (!videoEl.src) return;
    if (videoEl.paused) {
      lastPlayedSubId = null;
      videoEl.play();
    } else {
      videoEl.pause();
      ttsAudioEl.pause();
    }
  };
  videoEl.onplay = () => {
    $("btnPlayPause").textContent = "⏸ Tạm dừng";
    startRafSyncLoop();
  };
  videoEl.onpause = () => {
    $("btnPlayPause").textContent = "▶ Phát";
    stopRafSyncLoop();
    ttsAudioEl.pause();
  };
  videoEl.onended = () => {
    $("btnPlayPause").textContent = "▶ Phát";
    stopRafSyncLoop();
    ttsAudioEl.pause();
  };
  videoEl.ontimeupdate = () => {
    updatePlayhead(videoEl.currentTime);
    updateLiveSubtitle(videoEl.currentTime);
  };
  videoEl.onloadedmetadata = () => {
    renderOverlaysOnStage();
    renderTimeline();
  };
  window.addEventListener("resize", () => {
    renderOverlaysOnStage();
    renderTimeline();
  });

  $("btnBack5s").onclick = () => seekTo((videoEl.currentTime || 0) - 5);
  $("btnFwd5s").onclick = () => seekTo((videoEl.currentTime || 0) + 5);

  // Global Keyboard Shortcuts (Space, S=Split, M=Merge, Del=Delete, Ctrl+Z=Undo)
  window.addEventListener("keydown", (e) => {
    const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName);
    if (inInput) return;
    if (e.code === "Space") {
      e.preventDefault();
      $("btnPlayPause").click();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      undoTimeline();
    } else if (e.key.toLowerCase() === "s" && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      splitSubtitleAtPlayhead();
    } else if (e.key.toLowerCase() === "m" && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      mergeSelectedSubtitleWithNext();
    } else if (e.key === "Delete" || e.key === "Backspace") {
      if (state.selectedSubId !== null || state.selectedVidSegId !== null) {
        e.preventDefault();
        deleteSelectedOnTimeline();
      }
    }
  });

  // Direct Timeline Toolbar Buttons
  $("btnAddSubLine").onclick = () => {
    if (!state.project) return;
    pushUndoSnapshot();
    const subs = state.project.subtitles;
    const t = Number((videoEl.currentTime || 0).toFixed(2));
    const maxId = subs.reduce((m, s) => Math.max(m, s.id), 0);
    const newSub = {
      id: maxId + 1,
      start: t,
      end: Number((t + 2.5).toFixed(2)),
      original: "Câu thoại mới",
      translated: "Bản dịch câu thoại mới",
      audio_file: "",
      audio_duration: 0,
      fit_speed: 1.0,
      approved: false,
    };
    subs.push(newSub);
    subs.sort((a, b) => a.start - b.start);
    state.selectedSubId = newSub.id;
    scheduleSync();
    renderStats();
    renderSubList();
    renderTimeline();
    updateSelectedBadge();
    openQuickEditClipModal(newSub);
  };

  $("btnSplitSub").onclick = splitSubtitleAtPlayhead;
  $("btnMergeSub").onclick = mergeSelectedSubtitleWithNext;
  $("btnDeleteSelected").onclick = deleteSelectedOnTimeline;
  $("btnSplitVideo").onclick = splitVideoSegmentAtPlayhead;
  $("btnToggleVideoCut").onclick = toggleSelectedVideoSegmentCut;
  $("btnUndoTimeline").onclick = undoTimeline;

  $("btnDubSelected").onclick = () => {
    const sub = getSubUnderPlayheadOrSelected();
    if (!sub) return showNotice("Hãy bấm chọn một câu thoại trên Timeline trước.");
    runSingleTts(sub);
  };

  // Quick Edit Clip Modal buttons
  $("btnClipEditSave").onclick = () => saveQuickEditClip(false);
  $("btnClipEditSaveAndDub").onclick = () => saveQuickEditClip(true);
  $("btnClipEditDelete").onclick = () => {
    state.selectedSubId = state.editingClipId;
    closeModal("clipEditModal");
    deleteSelectedOnTimeline();
  };

  $("subSearch").oninput = () => {
    state.searchQuery = $("subSearch").value;
    renderSubList();
  };
  document.querySelectorAll("#subViewMode .pill").forEach((p) => {
    p.onclick = () => {
      document.querySelectorAll("#subViewMode .pill").forEach((x) => x.classList.remove("active"));
      p.classList.add("active");
      state.subViewMode = p.dataset.val;
      renderSubList();
    };
  });
  document.querySelectorAll("#subFilterMode .pill").forEach((p) => {
    p.onclick = () => {
      document.querySelectorAll("#subFilterMode .pill").forEach((x) => x.classList.remove("active"));
      p.classList.add("active");
      state.subFilterMode = p.dataset.val;
      renderSubList();
    };
  });

  document.querySelectorAll("#subMaskModeCtrl .seg-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#subMaskModeCtrl .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.project.overlays.sub_mask.mode = btn.dataset.mode;
      renderOverlaysOnStage();
      renderTimeline();
      scheduleSync();
    };
  });
  $("subMaskStrength").oninput = () => {
    const v = Number($("subMaskStrength").value);
    $("subMaskStrengthVal").textContent = `${v}%`;
    state.project.overlays.sub_mask.strength = v;
    renderOverlaysOnStage();
    scheduleSync();
  };
  $("subMaskY").oninput = () => {
    const v = Number($("subMaskY").value);
    $("subMaskYVal").textContent = `${v}%`;
    state.project.overlays.sub_mask.y_pct = v / 100;
    renderOverlaysOnStage();
    scheduleSync();
  };
  $("subMaskH").oninput = () => {
    const v = Number($("subMaskH").value);
    $("subMaskHVal").textContent = `${v}%`;
    state.project.overlays.sub_mask.h_pct = v / 100;
    renderOverlaysOnStage();
    scheduleSync();
  };

  $("btnAddMask").onclick = () => {
    state.project.overlays.masks.push({
      enabled: true,
      mode: "blur",
      strength: 85,
      x_pct: 0.04,
      y_pct: 0.05,
      w_pct: 0.18,
      h_pct: 0.08,
    });
    renderCustomMasksPanel();
    renderOverlaysOnStage();
    renderTimeline();
    scheduleSync();
  };

  $("logoEnabled").onchange = () => {
    state.project.overlays.logo.enabled = $("logoEnabled").checked;
    renderOverlaysOnStage();
    renderTimeline();
    scheduleSync();
  };
  $("btnPickLogo").onclick = async () => {
    const r = await pickNativeFile("image");
    if (r.path) {
      state.project.overlays.logo.path = r.path;
      state.project.overlays.logo.enabled = true;
      $("logoEnabled").checked = true;
      await apiPost("/api/project/sync", state.project);
      renderOverlaysOnStage();
      renderTimeline();
    } else if (!r.handled) {
      $("fallbackLogoInput").click();
    }
  };
  $("fallbackLogoInput").onchange = async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    const res = await fetch("/api/logo/upload", { method: "POST", body: fd }).then((r) => r.json());
    state.project.overlays = res.overlays;
    $("logoEnabled").checked = true;
    renderOverlaysOnStage();
    renderTimeline();
    ev.target.value = "";
  };
  $("logoSize").oninput = () => {
    const v = Number($("logoSize").value);
    $("logoSizeVal").textContent = `${v}%`;
    state.project.overlays.logo.w_pct = v / 100;
    renderOverlaysOnStage();
    scheduleSync();
  };
  $("logoOpacity").oninput = () => {
    const v = Number($("logoOpacity").value);
    $("logoOpacityVal").textContent = `${v}%`;
    state.project.overlays.logo.opacity = v;
    renderOverlaysOnStage();
    scheduleSync();
  };

  const updateWm = () => {
    const wm = state.project.overlays.watermark;
    wm.enabled = $("wmEnabled").checked;
    wm.text = $("wmText").value;
    wm.font_size = Number($("wmSize").value || 28);
    wm.color = $("wmColor").value;
    wm.opacity = Number($("wmOpacity").value || 70);
    $("wmOpacityVal").textContent = `${wm.opacity}%`;
    renderOverlaysOnStage();
    renderTimeline();
    scheduleSync();
  };
  ["wmEnabled", "wmText", "wmSize", "wmColor", "wmOpacity"].forEach((id) => {
    $(id).addEventListener($(id).type === "checkbox" ? "change" : "input", updateWm);
  });

  const updateSubStyle = () => {
    const st = state.project.subtitle_style;
    st.enabled = $("subStyleEnabled").checked;
    st.font_name = $("subFont").value;
    st.font_size = Number($("subFontSize").value);
    $("subFontSizeVal").textContent = `${st.font_size}px`;
    st.color = $("subColor").value;
    st.outline_color = $("subOutlineColor").value;
    st.outline_width = Number($("subOutlineW").value);
    $("subOutlineWVal").textContent = `${st.outline_width}`;
    st.margin_bottom_pct = Number($("subMarginB").value);
    $("subMarginBVal").textContent = `${st.margin_bottom_pct}%`;
    st.bold = $("subBold").checked;
    st.bg_box = $("subBgBox").checked;
    updateLiveSubtitle(videoEl.currentTime || 0);
    scheduleSync();
  };
  ["subStyleEnabled", "subFont", "subFontSize", "subColor", "subOutlineColor", "subOutlineW", "subMarginB", "subBold", "subBgBox"].forEach((id) => {
    $(id).addEventListener($(id).type === "checkbox" || $(id).tagName === "SELECT" ? "change" : "input", updateSubStyle);
  });

  $("audioMixMode").onchange = () => {
    state.project.audio_mix.mode = $("audioMixMode").value;
    applyLiveAudioVolumes();
    scheduleSync();
  };
  $("origVolume").oninput = () => {
    const v = Number($("origVolume").value);
    $("origVolVal").textContent = `${v}%`;
    state.project.audio_mix.orig_volume = v / 100;
    applyLiveAudioVolumes();
    scheduleSync();
  };
  $("dubVolume").oninput = () => {
    const v = Number($("dubVolume").value);
    $("dubVolVal").textContent = `${v}%`;
    state.project.audio_mix.dub_volume = v / 100;
    applyLiveAudioVolumes();
    scheduleSync();
  };

  $("btnZoomIn").onclick = () => {
    state.timelineZoom = Math.min(8, state.timelineZoom * 1.4);
    $("zoomLabel").textContent = `${Math.round(state.timelineZoom * 100)}%`;
    renderTimeline();
  };
  $("btnZoomOut").onclick = () => {
    state.timelineZoom = Math.max(0.25, state.timelineZoom / 1.4);
    $("zoomLabel").textContent = `${Math.round(state.timelineZoom * 100)}%`;
    renderTimeline();
  };
  $("btnZoomFit").onclick = () => {
    state.timelineZoom = 0.25;
    $("zoomLabel").textContent = "Vừa";
    renderTimeline();
  };

  const ruler = $("tlRuler");
  const scrubAt = (clientX) => {
    const rect = ruler.getBoundingClientRect();
    const x = Math.max(0, clientX - rect.left);
    seekTo(x / getTimelinePxPerSec());
  };
  ruler.onmousedown = (e) => {
    scrubAt(e.clientX);
    const onMove = (ev) => scrubAt(ev.clientX);
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  $("btnOpenExportModal").onclick = () => {
    if (!state.project || !state.project.video) return showNotice("Vui lòng thêm video trước khi xuất.");
    $("exportResultBox").style.display = "none";
    $("exportBurnSubs").checked = state.project.subtitle_style.enabled !== false;
    $("exportAutoFit").checked = $("autoFitAudio").checked;
    openModal("exportModal");
  };
  $("exportCrf").oninput = () => ($("exportCrfVal").textContent = $("exportCrf").value);
  $("btnPickExportPath").onclick = async () => {
    const r = await pickNativeFile("save_video", `${state.project.name || "Video"}_DichLongTieng.mp4`);
    if (r.path) $("exportPathInput").value = r.path;
  };
  $("btnStartExport").onclick = async () => {
    try {
      await apiPost("/api/project/sync", state.project);
      const res = await apiPost("/api/export/run", {
        output_path: $("exportPathInput").value.trim(),
        encoder: $("exportEncoder").value,
        preset: $("exportPreset").value,
        crf: Number($("exportCrf").value),
        burn_subtitles: $("exportBurnSubs").checked,
        auto_fit_audio: $("exportAutoFit").checked,
        max_audio_speed: Number(($("maxAudioSpeed") && $("maxAudioSpeed").value) || 2.5),
      });
      pollJob(res.job_id, (result) => {
        if (result && result.output_path) {
          state.lastExportPath = result.output_path;
          $("exportResultPath").textContent = result.output_path;
          $("exportResultBox").style.display = "block";
        }
      });
    } catch (e) {
      showNotice("Lỗi xuất video: " + e.message);
    }
  };
  $("btnOpenExportFolder").onclick = async () => {
    if (state.lastExportPath) {
      await apiPost("/api/open-folder", { path: state.lastExportPath });
    }
  };
  $("btnNoticeOk").onclick = () => closeModal("noticeModal");
  $("btnNoticeCloseX").onclick = () => closeModal("noticeModal");
}

// ---------------- App Window Heartbeat & Clean Shutdown ----------------
function startAppHeartbeat() {
  const sendHb = () => fetch("/api/heartbeat", { method: "POST" }).catch(() => {});
  sendHb();
  setInterval(sendHb, 4000);
  window.addEventListener("pagehide", () => {
    try { navigator.sendBeacon("/api/client-closed"); } catch (_) {}
  });
}

// Init
setupStaticOverlayDrags();
bindEvents();
startAppHeartbeat();
reloadState();
