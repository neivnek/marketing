(() => {
  let languageCatalog = [];
  let languagesByCode = new Map();
  let currentAsr = null;
  let lastLoadedJobId = null;
  let isBusy = false;

  function getSelectedLanguage() {
    const sel = document.getElementById("target-language-select");
    return (sel && sel.value) || "vi";
  }

  function getSelectedAudioMode() {
    const muteEl = document.getElementById("audio-mode-mute");
    if (muteEl && muteEl.checked) return "mute_original";
    return "keep_bgm";
  }

  function setSelectedAudioMode(mode) {
    const keepEl = document.getElementById("audio-mode-keep-bgm");
    const muteEl = document.getElementById("audio-mode-mute");
    if (mode === "mute_original") {
      if (muteEl) muteEl.checked = true;
    } else if (keepEl) {
      keepEl.checked = true;
    }
  }

  function getVoicesForLanguage(langCode) {
    const entry = languagesByCode.get(langCode);
    if (entry && Array.isArray(entry.voices) && entry.voices.length > 0) {
      return entry.voices;
    }
    const enEntry = languagesByCode.get("en");
    if (enEntry && Array.isArray(enEntry.voices) && enEntry.voices.length > 0) {
      return enEntry.voices;
    }
    return [
      { short_name: "vi-VN-HoaiMyNeural", gender: "Female", locale: "vi-VN" },
      { short_name: "vi-VN-NamMinhNeural", gender: "Male", locale: "vi-VN" },
      { short_name: "en-US-JennyNeural", gender: "Female", locale: "en-US" },
      { short_name: "en-US-GuyNeural", gender: "Male", locale: "en-US" },
    ];
  }

  function pickDefaultVoice(langCode, gender) {
    const want = String(gender || "female").toLowerCase() === "male" ? "Male" : "Female";
    const voices = getVoicesForLanguage(langCode);
    const match = voices.find((v) => String(v.gender).toLowerCase() === want.toLowerCase());
    return (match || voices[0])?.short_name || "vi-VN-HoaiMyNeural";
  }

  function populateLanguageSelect(preferredCode) {
    const sel = document.getElementById("target-language-select");
    if (!sel || languageCatalog.length === 0) return;

    const prev = preferredCode || sel.value || "vi";
    sel.innerHTML = "";
    languageCatalog.forEach((lang) => {
      const opt = document.createElement("option");
      opt.value = lang.code;
      opt.textContent = `${lang.name} (${lang.code})`;
      if (lang.code === prev) opt.selected = true;
      sel.appendChild(opt);
    });
    if (languagesByCode.has(prev)) {
      sel.value = prev;
    } else if (languagesByCode.has("vi")) {
      sel.value = "vi";
    }
  }

  async function loadLanguagesCatalog(preferredCode) {
    if (languageCatalog.length > 0) {
      if (preferredCode) populateLanguageSelect(preferredCode);
      return;
    }
    try {
      const res = await window.WebStudio.apiFetch("/api/stage2/languages");
      const list = Array.isArray(res.languages) ? res.languages : [];
      if (list.length > 0) {
        languageCatalog = list;
        languagesByCode = new Map(list.map((item) => [item.code, item]));
        populateLanguageSelect(preferredCode);
      }
    } catch (err) {
      window.WebStudio.showToast(`Không tải được danh sách ngôn ngữ: ${err.message}`, "error");
    }
  }

  function ensurePreviewArea() {
    let area = document.getElementById("stage2-preview-area");
    if (area) return area;
    const panel = document.getElementById("stage-panel-2");
    if (!panel) return null;
    area = document.createElement("div");
    area.id = "stage2-preview-area";
    area.className = "card card-s2 stage2-preview-card hidden";
    panel.appendChild(area);
    return area;
  }

  function renderPreviewArea(dubResult, job) {
    const area = ensurePreviewArea();
    if (!area) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      area.classList.add("hidden");
      return;
    }

    const hasDubbed = Boolean(dubResult || (job && job.has_dubbed_audio));
    if (!hasDubbed) {
      area.classList.add("hidden");
      area.innerHTML = "";
      return;
    }

    const bust = Date.now();
    const audioUrl = `/api/jobs/${encodeURIComponent(jobId)}/media/dubbed_audio.wav?t=${bust}`;
    const videoUrl = `/api/jobs/${encodeURIComponent(jobId)}/media/dubbed_preview.mp4?t=${bust}`;
    const modeLabel =
      (dubResult && dubResult.audio_mode) ||
      (currentAsr && currentAsr.audio_mode) ||
      "keep_bgm";
    const driftText =
      dubResult && typeof dubResult.duration_drift === "number"
        ? `Lệch thời lượng: ${dubResult.duration_drift.toFixed(3)}s`
        : "Đã đồng bộ thời lượng";

    area.innerHTML = `
      <div class="card-head-inline">
        <h3>Kết quả Lồng tiếng Stage 2</h3>
        <div class="action-row">
          <span class="pill pill-ok">${modeLabel === "mute_original" ? "Tắt 100% âm gốc" : "Giữ nhạc nền (bgm.wav)"}</span>
          <span class="pill pill-muted">${driftText}</span>
          <button type="button" class="btn btn-s2 btn-sm" id="stage2-continue-stage3-btn">Tiếp tục Stage 3 &rarr;</button>
        </div>
      </div>
      <div class="stage2-preview-grid">
        <div class="stage2-audio-box">
          <label>Audio lồng tiếng (<code>dubbed_audio.wav</code>)</label>
          <audio id="stage2-dubbed-audio" controls src="${audioUrl}"></audio>
        </div>
        <div class="video-frame-916 compact">
          <video id="stage2-dubbed-video" controls playsinline src="${videoUrl}"></video>
        </div>
      </div>
    `;
    area.classList.remove("hidden");

    const nextBtn = document.getElementById("stage2-continue-stage3-btn");
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        window.WebStudio.navigateStage(3);
      });
    }
  }

  function collectOverridePayloadFromDom() {
    const targetLang = getSelectedLanguage();
    const audioMode = getSelectedAudioMode();

    const speakerCards = document.querySelectorAll("#speaker-override-list .speaker-card[data-speaker-id]");
    const speakers = [];
    speakerCards.forEach((card) => {
      const sid = Number(card.getAttribute("data-speaker-id"));
      const genderSel = card.querySelector(".speaker-gender-select");
      const voiceSel = card.querySelector(".speaker-voice-select");
      const gender = (genderSel && genderSel.value) || "female";
      const voice = (voiceSel && voiceSel.value) || pickDefaultVoice(targetLang, gender);
      const existing = (currentAsr?.speakers || []).find((s) => Number(s.speaker_id) === sid);
      speakers.push({
        speaker_id: sid,
        detected_gender: (existing && existing.detected_gender) || gender,
        gender,
        voice,
      });
    });

    const genderBySpeaker = new Map(speakers.map((s) => [s.speaker_id, s.gender]));
    const segRows = document.querySelectorAll("#speaker-override-list .segment-row[data-segment-id]");
    const segments = [];
    segRows.forEach((row) => {
      const segId = Number(row.getAttribute("data-segment-id"));
      const origSeg = (currentAsr?.segments || []).find((s) => Number(s.id) === segId) || {};
      const spSel = row.querySelector(".segment-speaker-select");
      const transInput = row.querySelector(".segment-translated-input");
      const rawSid = spSel && spSel.value !== "" ? spSel.value : origSeg.speaker_id ?? 1;
      const sid = Number(rawSid);
      segments.push({
        id: segId,
        start: Number(origSeg.start || 0),
        end: Number(origSeg.end || 0.5),
        speaker_id: sid,
        speaker_gender: genderBySpeaker.get(sid) || origSeg.speaker_gender || "female",
        original: String(origSeg.original || ""),
        translated: String(transInput ? transInput.value : origSeg.translated || ""),
      });
    });

    return {
      target_language: targetLang,
      audio_mode: audioMode,
      speaker_count: speakers.length,
      speakers,
      segments,
    };
  }

  function renderSpeakersAndSegments(asr) {
    const container = document.getElementById("speaker-override-list");
    if (!container) return;

    if (!asr || typeof asr !== "object") {
      container.innerHTML =
        '<div class="empty-state">Chưa có dữ liệu phân tích. Chạy <strong>Phân tích giọng &amp; Ngôn ngữ</strong> để chỉnh từng người nói.</div>';
      return;
    }

    const targetLang = getSelectedLanguage();
    const speakers = Array.isArray(asr.speakers) ? asr.speakers : [];
    const segments = Array.isArray(asr.segments) ? asr.segments : [];
    const voicesForLang = getVoicesForLanguage(targetLang);

    container.innerHTML = "";

    // Summary & speaker count control (safe DOM construction — no unescaped innerHTML)
    const summaryBar = document.createElement("div");
    summaryBar.className = "stage2-asr-summary";

    const langPill = document.createElement("span");
    langPill.className = "pill pill-muted";
    langPill.appendChild(document.createTextNode("Ngôn ngữ gốc: "));
    const langStrong = document.createElement("strong");
    langStrong.textContent = String(asr.detected_language || "unknown");
    langPill.appendChild(langStrong);

    const srcPill = document.createElement("span");
    srcPill.className = "pill pill-muted";
    srcPill.textContent = `Nguồn ASR: ${String(asr.transcript_source || "local")}`;

    const countLabel = document.createElement("label");
    countLabel.className = "speaker-count-control";
    const countSpan = document.createElement("span");
    countSpan.textContent = "Số người nói:";
    const countInputEl = document.createElement("input");
    countInputEl.id = "stage2-speaker-count-input";
    countInputEl.type = "number";
    countInputEl.min = "0";
    countInputEl.max = "10";
    countInputEl.value = String(speakers.length);
    countLabel.appendChild(countSpan);
    countLabel.appendChild(countInputEl);

    const reanalyzeBtnEl = document.createElement("button");
    reanalyzeBtnEl.type = "button";
    reanalyzeBtnEl.className = "btn btn-secondary btn-sm";
    reanalyzeBtnEl.id = "stage2-reanalyze-btn";
    reanalyzeBtnEl.textContent = "Phân tích lại";

    summaryBar.appendChild(langPill);
    summaryBar.appendChild(srcPill);
    summaryBar.appendChild(countLabel);
    summaryBar.appendChild(reanalyzeBtnEl);
    container.appendChild(summaryBar);

    const speakersWrap = document.createElement("div");
    speakersWrap.className = "speakers-wrap";
    if (speakers.length === 0) {
      const emptySp = document.createElement("div");
      emptySp.className = "empty-state";
      emptySp.textContent = "Video không có lời thoại hoặc im lặng. Có thể tăng số người nói thủ công nếu cần.";
      speakersWrap.appendChild(emptySp);
    } else {
      speakers.forEach((sp) => {
        const sid = Number(sp.speaker_id);
        const card = document.createElement("div");
        card.className = "speaker-card";
        card.setAttribute("data-speaker-id", String(sid));

        const head = document.createElement("div");
        head.className = "speaker-card-head";
        const headStrong = document.createElement("strong");
        headStrong.textContent = `Speaker #${sid}`;
        const headSmall = document.createElement("small");
        headSmall.textContent = `Phát hiện: ${String(sp.detected_gender || sp.gender || "female")}`;
        head.appendChild(headStrong);
        head.appendChild(headSmall);
        card.appendChild(head);

        const controls = document.createElement("div");
        controls.className = "speaker-card-controls";

        const genderSel = document.createElement("select");
        genderSel.className = "speaker-gender-select";
        genderSel.setAttribute("aria-label", `Giới tính Speaker ${sid}`);
        ["female", "male"].forEach((g) => {
          const opt = document.createElement("option");
          opt.value = g;
          opt.textContent = g === "female" ? "Nữ (Female)" : "Nam (Male)";
          if (String(sp.gender || "female").toLowerCase() === g) opt.selected = true;
          genderSel.appendChild(opt);
        });

        const voiceSel = document.createElement("select");
        voiceSel.className = "speaker-voice-select";
        voiceSel.setAttribute("aria-label", `Giọng TTS Speaker ${sid}`);

        const fillVoiceOptions = (currentVoice, genderVal) => {
          voiceSel.innerHTML = "";
          const list = getVoicesForLanguage(getSelectedLanguage());
          const hasCurrent = list.some((v) => v.short_name === currentVoice);
          if (currentVoice && !hasCurrent) {
            const customOpt = document.createElement("option");
            customOpt.value = currentVoice;
            customOpt.textContent = `${currentVoice} (Đã chọn)`;
            customOpt.selected = true;
            voiceSel.appendChild(customOpt);
          }
          list.forEach((v) => {
            const opt = document.createElement("option");
            opt.value = v.short_name;
            opt.textContent = v.display_name ? `${v.display_name}` : `${v.short_name} (${v.gender})`;
            if (v.short_name === currentVoice) opt.selected = true;
            voiceSel.appendChild(opt);
          });
          if (!currentVoice || (!hasCurrent && list.length > 0 && !currentVoice.startsWith(getSelectedLanguage()))) {
            const defaultV = pickDefaultVoice(getSelectedLanguage(), genderVal);
            if (list.some((v) => v.short_name === defaultV)) {
              voiceSel.value = defaultV;
            }
          }
        };

        fillVoiceOptions(sp.voice || pickDefaultVoice(targetLang, sp.gender), sp.gender);

        genderSel.addEventListener("change", () => {
          const defaultV = pickDefaultVoice(getSelectedLanguage(), genderSel.value);
          fillVoiceOptions(defaultV, genderSel.value);
        });

        controls.appendChild(genderSel);
        controls.appendChild(voiceSel);
        card.appendChild(controls);
        speakersWrap.appendChild(card);
      });
    }
    container.appendChild(speakersWrap);

    if (segments.length > 0) {
      const segWrap = document.createElement("div");
      segWrap.className = "segments-wrap";
      segments.forEach((seg, idx) => {
        const segId = Number(seg.id ?? idx);
        const row = document.createElement("div");
        row.className = "segment-row";
        row.setAttribute("data-segment-id", String(segId));

        const meta = document.createElement("div");
        meta.className = "segment-row-meta";
        const timeSpan = document.createElement("span");
        timeSpan.className = "segment-time";
        timeSpan.textContent = `${Number(seg.start || 0).toFixed(2)}s - ${Number(seg.end || 0).toFixed(2)}s`;

        const spSel = document.createElement("select");
        spSel.className = "segment-speaker-select";
        const spPool = speakers.length > 0 ? speakers : [{ speaker_id: 1, gender: "female" }];
        spPool.forEach((sp) => {
          const opt = document.createElement("option");
          opt.value = String(sp.speaker_id);
          opt.textContent = `Speaker #${sp.speaker_id}`;
          if (Number(seg.speaker_id ?? 1) === Number(sp.speaker_id)) opt.selected = true;
          spSel.appendChild(opt);
        });
        meta.appendChild(timeSpan);
        meta.appendChild(spSel);

        const origEl = document.createElement("div");
        origEl.className = "segment-original";
        origEl.textContent = String(seg.original || "");

        const transInput = document.createElement("textarea");
        transInput.className = "segment-translated-input";
        transInput.rows = 2;
        transInput.placeholder = "Bản dịch lời thoại (tự động dịch nếu để trống)...";
        transInput.value = String(seg.translated || "");

        row.appendChild(meta);
        row.appendChild(origEl);
        row.appendChild(transInput);
        segWrap.appendChild(row);
      });
      container.appendChild(segWrap);
    }

    const footerActions = document.createElement("div");
    footerActions.className = "action-row stage2-override-actions";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "save-overrides-btn";
    saveBtn.className = "btn btn-secondary btn-sm";
    saveBtn.textContent = "Lưu Override";
    saveBtn.addEventListener("click", handleSaveOverrides);
    footerActions.appendChild(saveBtn);
    container.appendChild(footerActions);

    const countInput = document.getElementById("stage2-speaker-count-input");
    if (countInput) {
      countInput.addEventListener("change", () => {
        const nextCount = Math.max(0, Math.min(10, Number(countInput.value || 0)));
        const lang = getSelectedLanguage();
        const nextSpeakers = [...(currentAsr?.speakers || [])];
        while (nextSpeakers.length < nextCount) {
          const nextId = nextSpeakers.reduce((m, s) => Math.max(m, Number(s.speaker_id)), 0) + 1;
          const g = nextId % 2 === 0 ? "female" : "male";
          nextSpeakers.push({
            speaker_id: nextId,
            detected_gender: g,
            gender: g,
            voice: pickDefaultVoice(lang, g),
          });
        }
        if (nextSpeakers.length > nextCount) {
          nextSpeakers.length = nextCount;
        }
        currentAsr = { ...currentAsr, speaker_count: nextCount, speakers: nextSpeakers };
        renderSpeakersAndSegments(currentAsr);
      });
    }

    const reanalyzeBtn = document.getElementById("stage2-reanalyze-btn");
    if (reanalyzeBtn) {
      reanalyzeBtn.addEventListener("click", () => runAnalyze(true));
    }
  }

  async function runAnalyze(force = false) {
    if (isBusy) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Vui lòng chọn hoặc tạo Job ở Stage 1 trước.", "error");
      return;
    }

    const btn = document.getElementById("analyze-btn");
    isBusy = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Đang phân tích...";
    }

    try {
      const asr = await window.WebStudio.apiFetch("/api/stage2/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: jobId,
          force: Boolean(force),
          target_language: getSelectedLanguage(),
        }),
      });
      currentAsr = asr;
      setSelectedAudioMode(asr.audio_mode || "keep_bgm");
      renderSpeakersAndSegments(asr);
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast(`Phân tích xong (${asr.speaker_count || 0} người nói).`, "success");
    } catch (err) {
      window.WebStudio.showToast(`Lỗi phân tích Stage 2: ${err.message}`, "error");
    } finally {
      isBusy = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "1. Phân tích giọng & Ngôn ngữ";
      }
    }
  }

  async function handleSaveOverrides() {
    if (isBusy || !currentAsr) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return;

    const payload = collectOverridePayloadFromDom();
    try {
      const updated = await window.WebStudio.apiFetch("/api/stage2/overrides", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, ...payload }),
      });
      currentAsr = updated;
      renderSpeakersAndSegments(updated);
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast("Đã lưu Override người nói & giọng đọc.", "success");
    } catch (err) {
      window.WebStudio.showToast(`Lỗi lưu Override: ${err.message}`, "error");
    }
  }

  async function runDub() {
    if (isBusy) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Vui lòng chọn video ở Stage 1 trước.", "error");
      return;
    }

    const btn = document.getElementById("dub-btn");
    isBusy = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Đang dịch & lồng tiếng...";
    }

    try {
      const hasRenderedOverrides = Boolean(
        document.querySelector("#speaker-override-list .speaker-card") ||
          document.querySelector("#speaker-override-list .segment-row")
      );
      const reqBody = hasRenderedOverrides
        ? { job_id: jobId, ...collectOverridePayloadFromDom() }
        : {
            job_id: jobId,
            target_language: getSelectedLanguage(),
            audio_mode: getSelectedAudioMode(),
          };

      const res = await window.WebStudio.apiFetch("/api/stage2/dub", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      if (res.asr) {
        currentAsr = res.asr;
        renderSpeakersAndSegments(res.asr);
      }
      const job = await window.WebStudio.refreshJob();
      renderPreviewArea(res, job);
      window.WebStudio.showToast("Hoàn tất dịch & lồng tiếng Stage 2.", "success");
    } catch (err) {
      window.WebStudio.showToast(`Lỗi lồng tiếng Stage 2: ${err.message}`, "error");
    } finally {
      isBusy = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "2. Dịch & Lồng tiếng";
      }
    }
  }

  async function loadJobAsrState(job) {
    if (!job || !job.job_id) return;
    const jobChanged = lastLoadedJobId !== job.job_id;
    lastLoadedJobId = job.job_id;

    if (!job.has_asr) {
      currentAsr = null;
      renderSpeakersAndSegments(null);
      renderPreviewArea(null, job);
      return;
    }

    if (jobChanged || !currentAsr) {
      try {
        const asr = await window.WebStudio.apiFetch(
          `/api/jobs/${encodeURIComponent(job.job_id)}/media/asr.json`
        );
        currentAsr = asr;
        if (asr.target_language) {
          populateLanguageSelect(asr.target_language);
        }
        if (asr.audio_mode) {
          setSelectedAudioMode(asr.audio_mode);
        }
        renderSpeakersAndSegments(asr);
      } catch (_) {
        // Non-fatal if asr.json not readable yet
      }
    }
    renderPreviewArea(null, job);
  }

  document.addEventListener("DOMContentLoaded", () => {
    loadLanguagesCatalog();

    const analyzeBtn = document.getElementById("analyze-btn");
    if (analyzeBtn) {
      analyzeBtn.addEventListener("click", () => runAnalyze(false));
    }

    const dubBtn = document.getElementById("dub-btn");
    if (dubBtn) {
      dubBtn.addEventListener("click", runDub);
    }

    const skipBtn = document.getElementById("skip-stage2-btn");
    if (skipBtn) {
      skipBtn.addEventListener("click", async () => {
        const jobId = window.WebStudio.getJobId();
        if (!jobId) {
          window.WebStudio.showToast("Chưa có Job nào. Hãy chọn hoặc tải video ở Stage 1 trước.", "error");
          return;
        }
        skipBtn.disabled = true;
        try {
          await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ from_stage: 2 }),
          });
          await window.WebStudio.refreshJob();
          window.WebStudio.showToast("Đã bỏ qua bước lồng tiếng (giữ nguyên âm thanh gốc) → Stage 3.", "info");
          window.WebStudio.navigateStage(3);
        } catch (err) {
          window.WebStudio.showToast(`Không thể bỏ qua Stage 2: ${err.message}`, "error");
        } finally {
          skipBtn.disabled = false;
        }
      });
    }

    const langSel = document.getElementById("target-language-select");
    if (langSel) {
      langSel.addEventListener("change", () => {
        if (currentAsr) {
          const prevLang = currentAsr.target_language;
          const newLang = getSelectedLanguage();
          const langChanged = newLang !== prevLang;
          const updatedSpeakers = (currentAsr.speakers || []).map((sp) => ({
            ...sp,
            voice: pickDefaultVoice(newLang, sp.gender || "female"),
          }));
          const updatedSegments = langChanged
            ? (currentAsr.segments || []).map((seg) => ({ ...seg, translated: "" }))
            : currentAsr.segments || [];
          currentAsr = {
            ...currentAsr,
            target_language: newLang,
            speakers: updatedSpeakers,
            segments: updatedSegments,
          };
          renderSpeakersAndSegments(currentAsr);
        }
      });
    }
  });

  window.WebStudio.registerStage(2, {
    onEnter: ({ job }) => {
      loadLanguagesCatalog(currentAsr?.target_language);
      if (job) loadJobAsrState(job);
    },
    onJobLoaded: (job) => {
      loadJobAsrState(job);
    },
  });
})();
