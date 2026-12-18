(() => {
  let currentRegions = [];
  let videoWidth = 720;
  let videoHeight = 1280;
  let previewImage = null;
  let loadedJobId = null;
  let loadingPreviewJobId = null;
  let loadedPreviewJobId = null;
  let selectedRegionIdx = -1;
  let isBusy = false;
  let pendingSavePromise = Promise.resolve();

  function escHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setBusy(busy, label) {
    isBusy = busy;
    const scanBtn = document.getElementById("ocr-scan-btn");
    const renderBtn = document.getElementById("render-master-btn");
    if (scanBtn) scanBtn.disabled = busy;
    if (renderBtn) {
      renderBtn.disabled = busy;
      if (label) {
        renderBtn.dataset.origText = renderBtn.dataset.origText || renderBtn.textContent;
        renderBtn.textContent = label;
      } else if (renderBtn.dataset.origText) {
        renderBtn.textContent = renderBtn.dataset.origText;
      }
    }
  }

  function ensureStage3Layout() {
    const panel = document.getElementById("stage-panel-3");
    if (!panel) return null;

    const card = panel.querySelector(".card-s3");
    if (card && !document.getElementById("stage3-scan-options")) {
      const actionRow = card.querySelector(".action-row");
      const opts = document.createElement("div");
      opts.id = "stage3-scan-options";
      opts.className = "stage3-scan-options";
      opts.innerHTML = `
        <label class="stage3-inline-field">
          <span>Tần suất quét (FPS):</span>
          <input id="stage3-sample-fps" type="number" min="0.2" max="5" step="0.2" value="1.0" />
        </label>
        <label class="stage3-inline-check">
          <input id="stage3-force-scan" type="checkbox" />
          <span>Quét lại từ đầu (force)</span>
        </label>
        <button type="button" class="btn btn-secondary btn-sm" id="stage3-add-region-btn">+ Thêm vùng che thủ công</button>
      `;
      if (actionRow) {
        actionRow.insertAdjacentElement("afterend", opts);
      } else {
        card.prepend(opts);
      }

      const addBtn = document.getElementById("stage3-add-region-btn");
      if (addBtn) {
        addBtn.addEventListener("click", () => {
          const w = Math.max(40, Math.round(videoWidth * 0.6));
          const h = Math.max(30, Math.round(videoHeight * 0.1));
          const x = Math.max(0, Math.round((videoWidth - w) / 2));
          const y = Math.max(0, Math.round(videoHeight * 0.78));
          const nextIdx = currentRegions.length + 1;
          currentRegions.push({
            region_id: `manual_${nextIdx}`,
            type: "hardsub",
            x,
            y,
            w,
            h,
            start: 0.0,
            end: 60.0,
            text_sample: "Vùng che thủ công",
            method: "boxblur",
            enabled: true,
          });
          selectedRegionIdx = currentRegions.length - 1;
          renderRegionsList();
          drawPreviewCanvas();
          queueRegionsSave();
        });
      }
    }

    let previewCard = document.getElementById("stage3-preview-card");
    if (!previewCard) {
      previewCard = document.createElement("div");
      previewCard.id = "stage3-preview-card";
      previewCard.className = "card card-s3 stage3-preview-card";
      previewCard.innerHTML = `
        <div class="stage3-preview-grid">
          <div class="stage3-canvas-col">
            <div class="card-head-inline">
              <h3>Khung hình mẫu &amp; Vùng phát hiện (bấm vào khung để bật/tắt)</h3>
              <span id="stage3-dims-badge" class="pill pill-muted">${videoWidth}x${videoHeight}</span>
            </div>
            <div class="stage3-canvas-wrap">
              <canvas id="stage3-preview-canvas" width="${videoWidth}" height="${videoHeight}"></canvas>
            </div>
          </div>
          <div class="stage3-master-col">
            <div class="card-head-inline">
              <h3>Video Master đã che (<code>master.mp4</code>)</h3>
              <span id="stage3-master-badge" class="pill pill-muted">Chưa render</span>
            </div>
            <div class="video-frame-916 compact">
              <video id="stage3-master-preview" controls playsinline></video>
            </div>
            <div id="stage3-master-empty" class="empty-state">
              Chưa có <code>master.mp4</code>. Chọn vùng cần che rồi bấm <strong>Che vùng đã chọn &amp; Xuất master.mp4</strong>.
            </div>
            <div class="action-row stage3-next-row">
              <button type="button" class="btn btn-s3 hidden" id="stage3-continue-stage4-btn">Tiếp tục sang Stage 4 &rarr;</button>
            </div>
          </div>
        </div>
      `;
      panel.appendChild(previewCard);

      const canvas = document.getElementById("stage3-preview-canvas");
      if (canvas) {
        canvas.addEventListener("click", handleCanvasClick);
      }
      const nextBtn = document.getElementById("stage3-continue-stage4-btn");
      if (nextBtn) {
        nextBtn.addEventListener("click", () => {
          window.WebStudio.navigateStage(4);
        });
      }
    }
    return previewCard;
  }

  function handleCanvasClick(event) {
    if (!currentRegions.length) return;
    const canvas = document.getElementById("stage3-preview-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;
    const px = (event.clientX - rect.left) * scaleX;
    const py = (event.clientY - rect.top) * scaleY;

    let hitIdx = -1;
    for (let i = currentRegions.length - 1; i >= 0; i -= 1) {
      const r = currentRegions[i];
      if (px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h) {
        hitIdx = i;
        break;
      }
    }
    if (hitIdx < 0) return;

    selectedRegionIdx = hitIdx;
    currentRegions[hitIdx].enabled = !currentRegions[hitIdx].enabled;
    const row = document.querySelector(`.mask-region-item[data-idx="${hitIdx}"]`);
    if (row) {
      const cb = row.querySelector('input[type="checkbox"]');
      if (cb) cb.checked = Boolean(currentRegions[hitIdx].enabled);
      row.classList.toggle("disabled", !currentRegions[hitIdx].enabled);
    }
    drawPreviewCanvas();
    queueRegionsSave();
  }

  function drawPreviewCanvas() {
    const canvas = document.getElementById("stage3-preview-canvas");
    if (!canvas) return;
    const w = Math.max(2, Number(videoWidth) || 720);
    const h = Math.max(2, Number(videoHeight) || 1280);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const badge = document.getElementById("stage3-dims-badge");
    if (badge) badge.textContent = `${w}x${h}`;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.clearRect(0, 0, w, h);
    if (previewImage && previewImage.complete && previewImage.naturalWidth > 0) {
      ctx.drawImage(previewImage, 0, 0, w, h);
    } else {
      ctx.fillStyle = "#0f172a";
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = "#94a3b8";
      ctx.font = "bold 24px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Chưa có khung hình mẫu", w / 2, h / 2);
    }

    currentRegions.forEach((reg, idx) => {
      const enabled = Boolean(reg.enabled);
      const isSelected = idx === selectedRegionIdx;
      const strokeColor = enabled
        ? reg.type === "hardsub"
          ? "#10b981"
          : "#f97316"
        : "#94a3b8";

      ctx.save();
      ctx.lineWidth = isSelected ? 6 : 4;
      ctx.strokeStyle = strokeColor;
      if (!enabled) {
        ctx.setLineDash([10, 6]);
      }
      ctx.fillStyle = enabled ? "rgba(249, 115, 22, 0.16)" : "rgba(148, 163, 184, 0.12)";
      ctx.fillRect(reg.x, reg.y, reg.w, reg.h);
      ctx.strokeRect(reg.x, reg.y, reg.w, reg.h);

      const label = `${reg.region_id || `reg_${idx + 1}`} (${reg.type}) ${enabled ? "ON" : "OFF"}`;
      ctx.setLineDash([]);
      ctx.font = "bold 18px sans-serif";
      const textW = ctx.measureText(label).width + 14;
      const labelY = reg.y >= 28 ? reg.y - 26 : reg.y + 4;
      ctx.fillStyle = strokeColor;
      ctx.fillRect(reg.x, labelY, Math.min(textW, w - reg.x), 24);
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "left";
      ctx.fillText(label, reg.x + 6, labelY + 18);
      ctx.restore();
    });
  }

  function loadPreviewFrameImage(jobId, force = false) {
    if (!jobId) {
      previewImage = null;
      loadingPreviewJobId = null;
      loadedPreviewJobId = null;
      drawPreviewCanvas();
      return;
    }
    if (!force && (loadingPreviewJobId === jobId || (loadedPreviewJobId === jobId && previewImage))) {
      return;
    }
    loadingPreviewJobId = jobId;
    const img = new Image();
    img.onload = () => {
      if (loadedJobId && loadedJobId !== jobId) return;
      loadingPreviewJobId = null;
      loadedPreviewJobId = jobId;
      previewImage = img;
      if (img.naturalWidth > 0 && img.naturalHeight > 0 && !currentRegions.length) {
        videoWidth = img.naturalWidth;
        videoHeight = img.naturalHeight;
      }
      drawPreviewCanvas();
    };
    img.onerror = () => {
      if (loadedJobId && loadedJobId !== jobId) return;
      loadingPreviewJobId = null;
      previewImage = null;
      drawPreviewCanvas();
    };
    img.src = `/api/stage3/preview-frame/${encodeURIComponent(jobId)}?t=${Date.now()}`;
  }

  function collectRegionsFromDom() {
    const listEl = document.getElementById("mask-regions-list");
    if (!listEl) return currentRegions;
    const rows = listEl.querySelectorAll(".mask-region-item[data-idx]");
    if (!rows.length) {
      return currentRegions;
    }

    const updated = [];
    rows.forEach((row) => {
      const idx = Number(row.getAttribute("data-idx"));
      const base = currentRegions[idx] || {};
      const cb = row.querySelector('input[type="checkbox"]');
      const methodSel = row.querySelector(".mask-region-method");
      const xIn = row.querySelector('[data-coord="x"]');
      const yIn = row.querySelector('[data-coord="y"]');
      const wIn = row.querySelector('[data-coord="w"]');
      const hIn = row.querySelector('[data-coord="h"]');

      const x = xIn ? Math.max(0, Math.round(Number(xIn.value) || 0)) : Number(base.x || 0);
      const y = yIn ? Math.max(0, Math.round(Number(yIn.value) || 0)) : Number(base.y || 0);
      const w = wIn ? Math.max(2, Math.round(Number(wIn.value) || 2)) : Number(base.w || 2);
      const h = hIn ? Math.max(2, Math.round(Number(hIn.value) || 2)) : Number(base.h || 2);

      updated.push({
        region_id: base.region_id || `reg_${idx + 1}`,
        type: base.type || "hardsub",
        x,
        y,
        w,
        h,
        start: Number(base.start ?? 0.0),
        end: Number(base.end ?? 60.0),
        text_sample: String(base.text_sample || ""),
        method: (methodSel && methodSel.value) || base.method || "boxblur",
        enabled: cb ? Boolean(cb.checked) : Boolean(base.enabled ?? true),
      });
    });
    currentRegions = updated;
    return currentRegions;
  }

  async function saveRegionsToServer() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return null;
    const payloadRegions = collectRegionsFromDom();
    const res = await window.WebStudio.apiFetch("/api/stage3/regions", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jobId, regions: payloadRegions }),
    });
    if (res && Array.isArray(res.regions)) {
      currentRegions = res.regions;
    }
    return res;
  }

  function queueRegionsSave() {
    pendingSavePromise = pendingSavePromise
      .catch(() => {})
      .then(() => saveRegionsToServer())
      .catch((err) => {
        window.WebStudio.showToast(`Lỗi lưu vùng che: ${err.message}`, "error");
      });
    return pendingSavePromise;
  }

  function renderRegionsList() {
    const listEl = document.getElementById("mask-regions-list");
    if (!listEl) return;

    if (!currentRegions.length) {
      listEl.innerHTML =
        '<div class="empty-state">Không phát hiện vùng chữ/watermark nào. Bấm <strong>Che vùng đã chọn &amp; Xuất master.mp4</strong> để xuất video giữ nguyên khung hình.</div>';
      return;
    }

    listEl.innerHTML = currentRegions
      .map((reg, idx) => {
        const enabled = Boolean(reg.enabled);
        const typeLabel =
          reg.type === "hardsub"
            ? "Hardsub"
            : reg.type === "channel_logo"
            ? "Channel Logo"
            : "Watermark";
        return `
          <div class="mask-region-item ${enabled ? "" : "disabled"}" data-idx="${idx}">
            <div class="mask-region-head">
              <label class="mask-region-check">
                <input type="checkbox" class="mask-region-toggle" ${enabled ? "checked" : ""} />
                <strong>${escHtml(reg.region_id || `reg_${idx + 1}`)}</strong>
              </label>
              <span class="mask-type-badge type-${escHtml(reg.type)}">${escHtml(typeLabel)}</span>
              <span class="segment-time">${Number(reg.start || 0).toFixed(1)}s – ${Number(reg.end || 0).toFixed(1)}s</span>
              <select class="mask-region-method" aria-label="Phương pháp che">
                <option value="boxblur" ${reg.method === "boxblur" ? "selected" : ""}>BoxBlur (Mờ tự nhiên)</option>
                <option value="delogo" ${reg.method === "delogo" ? "selected" : ""}>Delogo (Nội suy viền)</option>
                <option value="drawbox" ${reg.method === "drawbox" ? "selected" : ""}>DrawBox (Che hộp đen)</option>
              </select>
            </div>
            ${
              reg.text_sample
                ? `<div class="mask-region-text">OCR: <code>${escHtml(reg.text_sample)}</code></div>`
                : ""
            }
            <div class="mask-region-coords">
              <label>X <input type="number" class="mask-coord-input" data-coord="x" value="${Number(reg.x || 0)}" min="0" /></label>
              <label>Y <input type="number" class="mask-coord-input" data-coord="y" value="${Number(reg.y || 0)}" min="0" /></label>
              <label>W <input type="number" class="mask-coord-input" data-coord="w" value="${Number(reg.w || 16)}" min="2" /></label>
              <label>H <input type="number" class="mask-coord-input" data-coord="h" value="${Number(reg.h || 16)}" min="2" /></label>
            </div>
          </div>
        `;
      })
      .join("");

    listEl.querySelectorAll(".mask-region-item[data-idx]").forEach((row) => {
      const idx = Number(row.getAttribute("data-idx"));
      const onMutate = () => {
        selectedRegionIdx = idx;
        collectRegionsFromDom();
        row.classList.toggle("disabled", !currentRegions[idx]?.enabled);
        drawPreviewCanvas();
        queueRegionsSave();
      };
      const cb = row.querySelector('input[type="checkbox"]');
      const sel = row.querySelector(".mask-region-method");
      if (cb) cb.addEventListener("change", onMutate);
      if (sel) sel.addEventListener("change", onMutate);
      row.querySelectorAll(".mask-coord-input").forEach((inp) => {
        inp.addEventListener("change", onMutate);
      });
    });
  }

  function updateMasterPreview(jobId, hasMaster) {
    const videoEl = document.getElementById("stage3-master-preview");
    const emptyEl = document.getElementById("stage3-master-empty");
    const badgeEl = document.getElementById("stage3-master-badge");
    const nextBtn = document.getElementById("stage3-continue-stage4-btn");
    if (!videoEl) return;

    const wrap = videoEl.closest(".video-frame-916");
    if (jobId && hasMaster) {
      videoEl.src = `/api/jobs/${encodeURIComponent(jobId)}/media/master.mp4?t=${Date.now()}`;
      if (wrap) wrap.classList.remove("hidden");
      if (emptyEl) emptyEl.classList.add("hidden");
      if (badgeEl) {
        badgeEl.className = "pill pill-ok";
        badgeEl.textContent = "Đã sẵn sàng";
      }
      if (nextBtn) nextBtn.classList.remove("hidden");
    } else {
      videoEl.removeAttribute("src");
      if (wrap) wrap.classList.add("hidden");
      if (emptyEl) emptyEl.classList.remove("hidden");
      if (badgeEl) {
        badgeEl.className = "pill pill-muted";
        badgeEl.textContent = "Chưa render";
      }
      if (nextBtn) nextBtn.classList.add("hidden");
    }
  }

  async function hydrateFromJob(job) {
    ensureStage3Layout();
    const jobId = (job && job.job_id) || window.WebStudio.getJobId();
    if (!jobId) return;

    const jobChanged = jobId !== loadedJobId;
    const hasSource = Boolean(job && job.has_source);
    loadedJobId = jobId;
    if (jobChanged || !hasSource) {
      previewImage = null;
      loadingPreviewJobId = null;
      loadedPreviewJobId = null;
      if (!hasSource) {
        drawPreviewCanvas();
      }
    }

    if (hasSource && (jobChanged || (!previewImage && loadingPreviewJobId !== jobId))) {
      loadPreviewFrameImage(jobId, jobChanged);
    }

    if (job && job.has_mask_regions) {
      if (jobChanged || currentRegions.length === 0) {
        try {
          const data = await window.WebStudio.apiFetch(
            `/api/jobs/${encodeURIComponent(jobId)}/media/mask_regions.json?t=${Date.now()}`
          );
          if (data && Array.isArray(data.regions)) {
            videoWidth = Number(data.video_width || 720);
            videoHeight = Number(data.video_height || 1280);
            currentRegions = data.regions;
            renderRegionsList();
            drawPreviewCanvas();
          }
        } catch (_) {
          // Ignore transient fetch errors on hydration
        }
      }
    } else {
      currentRegions = [];
      selectedRegionIdx = -1;
      renderRegionsList();
      drawPreviewCanvas();
    }

    updateMasterPreview(jobId, Boolean(job && job.has_master));
  }

  async function handleOcrScan() {
    if (isBusy) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Chưa có Job đang hoạt động.", "error");
      return;
    }

    const fpsEl = document.getElementById("stage3-sample-fps");
    const forceEl = document.getElementById("stage3-force-scan");
    const sampleFps = fpsEl ? Number(fpsEl.value) || 1.0 : 1.0;
    const force = forceEl ? Boolean(forceEl.checked) : false;

    setBusy(true, null);
    const scanBtn = document.getElementById("ocr-scan-btn");
    const prevScanText = scanBtn ? scanBtn.textContent : "";
    if (scanBtn) scanBtn.textContent = "Đang quét OCR...";

    try {
      const res = await window.WebStudio.apiFetch("/api/stage3/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, sample_fps: sampleFps, force }),
      });
      videoWidth = Number(res.video_width || 720);
      videoHeight = Number(res.video_height || 1280);
      currentRegions = Array.isArray(res.regions) ? res.regions : [];
      selectedRegionIdx = currentRegions.length > 0 ? 0 : -1;
      renderRegionsList();
      loadPreviewFrameImage(jobId, true);
      drawPreviewCanvas();
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast(
        `Đã quét xong: phát hiện ${currentRegions.length} vùng chữ/logo.`,
        "success"
      );
    } catch (err) {
      window.WebStudio.showToast(`Lỗi quét OCR: ${err.message}`, "error");
    } finally {
      if (scanBtn) scanBtn.textContent = prevScanText || "1. Quét OCR phụ đề & Logo";
      setBusy(false, null);
    }
  }

  async function handleRenderMaster() {
    if (isBusy) return;
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Chưa có Job đang hoạt động.", "error");
      return;
    }

    setBusy(true, "Đang render master.mp4...");
    try {
      await pendingSavePromise.catch(() => {});
      const regionsPayload = collectRegionsFromDom();
      const res = await window.WebStudio.apiFetch("/api/stage3/render", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: jobId,
          regions: regionsPayload,
        }),
      });
      updateMasterPreview(jobId, true);
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast(
        `Đã xuất master.mp4 (${res.enabled_count}/${res.regions_count} vùng được che).`,
        "success"
      );
    } catch (err) {
      window.WebStudio.showToast(`Lỗi xuất master.mp4: ${err.message}`, "error");
    } finally {
      setBusy(false, null);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    ensureStage3Layout();
    const scanBtn = document.getElementById("ocr-scan-btn");
    const renderBtn = document.getElementById("render-master-btn");
    if (scanBtn) scanBtn.addEventListener("click", handleOcrScan);
    if (renderBtn) renderBtn.addEventListener("click", handleRenderMaster);

    const skipBtn = document.getElementById("skip-stage3-btn");
    if (skipBtn) {
      skipBtn.addEventListener("click", async () => {
        const jobId = window.WebStudio.getJobId();
        if (!jobId) {
          window.WebStudio.showToast("Chưa có Job nào để bỏ qua Stage 3.", "error");
          return;
        }
        skipBtn.disabled = true;
        const origText = skipBtn.textContent;
        skipBtn.textContent = "Đang xuất thẳng master.mp4...";
        try {
          await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ from_stage: 3 }),
          });
          await window.WebStudio.refreshJob();
          window.WebStudio.showToast("Đã bỏ qua che phụ đề và xuất thẳng master.mp4 → Stage 4.", "success");
          window.WebStudio.navigateStage(4);
        } catch (err) {
          window.WebStudio.showToast(`Không thể bỏ qua Stage 3: ${err.message}`, "error");
        } finally {
          skipBtn.disabled = false;
          skipBtn.textContent = origText;
        }
      });
    }
  });

  window.WebStudio.registerStage(3, {
    onEnter: ({ job }) => {
      hydrateFromJob(job || window.WebStudio.getJob());
    },
    onJobLoaded: (job) => {
      hydrateFromJob(job);
    },
  });
})();
