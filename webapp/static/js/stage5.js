(() => {
  const downloadMasterBtn = () => document.getElementById("download-master-btn");
  const cloneCountInput = () => document.getElementById("clone-count-input");
  const cloneBtn = () => document.getElementById("clone-btn");
  const batchDownloadBtn = () => document.getElementById("batch-download-btn");
  const variantsGrid = () => document.getElementById("variants-grid");

  let lastRenderedJobId = null;

  function renderEmptyState(message) {
    const grid = variantsGrid();
    if (!grid) return;
    grid.replaceChildren();
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent =
      message ||
      "Chưa có biến thể nhân bản. Chọn Tải về Master hoặc nhập số lượng N rồi bấm Nhân bản N biến thể.";
    grid.appendChild(empty);
  }

  function renderVariants(variants, jobId) {
    const grid = variantsGrid();
    if (!grid) return;
    lastRenderedJobId = jobId || null;

    if (!Array.isArray(variants) || variants.length === 0) {
      renderEmptyState();
      return;
    }

    const cacheBust = Date.now();
    grid.replaceChildren();

    variants.forEach((variant) => {
      if (!variant || variant.variant_id == null) return;
      const vid = Number(variant.variant_id);

      const card = document.createElement("article");
      card.className = "video-card variant-card";
      card.setAttribute("data-variant-id", String(vid));

      // Header with checkbox + strategy badge
      const head = document.createElement("div");
      head.className = "variant-card-head";

      const cbLabel = document.createElement("label");
      cbLabel.className = "variant-checkbox-label";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "variant-select-cb";
      cb.setAttribute("data-variant-id", String(vid));
      cb.value = String(vid);
      cb.checked = true;

      const cbText = document.createElement("span");
      cbText.textContent = `Biến thể #${vid}`;
      cbLabel.appendChild(cb);
      cbLabel.appendChild(cbText);

      const badge = document.createElement("span");
      badge.className = "variant-strategy-badge";
      badge.textContent = String(variant.strategy || "smart_clone");

      head.appendChild(cbLabel);
      head.appendChild(badge);
      card.appendChild(head);

      // 9:16 Video preview
      const thumbWrap = document.createElement("div");
      thumbWrap.className = "video-thumb-wrap";

      const video = document.createElement("video");
      video.className = "variant-video";
      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";

      const rawUrl =
        variant.media_url ||
        (jobId && variant.output_file
          ? `/api/jobs/${encodeURIComponent(jobId)}/media/${variant.output_file}`
          : "");
      if (rawUrl) {
        const sep = rawUrl.includes("?") ? "&" : "?";
        video.src = `${rawUrl}${sep}t=${cacheBust}`;
      }
      thumbWrap.appendChild(video);
      card.appendChild(thumbWrap);

      // Metadata & script preview
      const body = document.createElement("div");
      body.className = "video-card-body";

      const orderArr = Array.isArray(variant.scene_order) ? variant.scene_order : [];
      const durNum = Number(variant.duration || 0);
      const meta = document.createElement("div");
      meta.className = "video-card-meta";
      meta.textContent = `Thứ tự cảnh: ${orderArr.join(" → ") || "1"} • ${durNum.toFixed(1)}s`;
      body.appendChild(meta);

      const segs = Array.isArray(variant.script_segments) ? variant.script_segments : [];
      const fullScript = segs
        .map((s) => (s && s.text ? String(s.text).trim() : ""))
        .filter(Boolean)
        .join(" ");
      if (fullScript) {
        const scriptBox = document.createElement("p");
        scriptBox.className = "variant-script-preview";
        scriptBox.textContent = fullScript;
        body.appendChild(scriptBox);
      }

      card.appendChild(body);
      grid.appendChild(card);
    });
  }

  async function syncVariantsFromJob(job) {
    const activeJob = job || window.WebStudio.getJob();
    const jobId = (activeJob && activeJob.job_id) || window.WebStudio.getJobId();
    if (!jobId) {
      renderEmptyState();
      return;
    }

    if (activeJob && Array.isArray(activeJob.variants) && activeJob.variants.length > 0) {
      renderVariants(activeJob.variants, jobId);
      return;
    }

    if (activeJob && activeJob.has_scenes) {
      try {
        const scenesData = await window.WebStudio.apiFetch(
          `/api/jobs/${encodeURIComponent(jobId)}/media/scenes.json`
        );
        if (scenesData && Array.isArray(scenesData.variants) && scenesData.variants.length > 0) {
          renderVariants(scenesData.variants, jobId);
          return;
        }
      } catch (_) {
        // Fallback to empty state
      }
    }

    if (lastRenderedJobId !== jobId) {
      renderEmptyState();
    } else if (!activeJob || !activeJob.has_scenes) {
      renderEmptyState();
    }
  }

  async function handleDownloadMaster() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Chưa có Job đang hoạt động.", "error");
      return;
    }
    try {
      const job = await window.WebStudio.refreshJob();
      if (!job || !job.has_master) {
        window.WebStudio.showToast("Chưa có file master.mp4 cho Job này.", "error");
        return;
      }
      const link = document.createElement("a");
      link.href = `/api/stage5/download-master/${encodeURIComponent(jobId)}`;
      link.download = `${jobId}_master.mp4`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.WebStudio.showToast("Đang tải về master.mp4...", "success");
    } catch (err) {
      window.WebStudio.showToast(`Lỗi tải master: ${err.message}`, "error");
    }
  }

  async function handleClone() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Chưa có Job đang hoạt động.", "error");
      return;
    }

    const inputEl = cloneCountInput();
    const rawCount = Number(inputEl ? inputEl.value : 2);
    if (!Number.isInteger(rawCount) || rawCount < 1) {
      window.WebStudio.showToast("Số lượng biến thể N phải >= 1.", "error");
      return;
    }
    const numVariants = Math.min(rawCount, 10);
    if (inputEl && numVariants !== rawCount) {
      inputEl.value = String(numVariants);
    }

    const btn = cloneBtn();
    if (btn) btn.disabled = true;
    window.WebStudio.showToast(`Đang tách cảnh, viết lại thoại & tạo ${numVariants} biến thể...`, "info");

    try {
      const res = await window.WebStudio.apiFetch("/api/stage5/clone", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: jobId,
          num_variants: numVariants,
          force_scene_detect: false,
        }),
      });
      renderVariants(res.variants || [], jobId);
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast(
        `Đã tạo xong ${(res.variants || []).length} biến thể chuẩn MP4!`,
        "success"
      );
    } catch (err) {
      window.WebStudio.showToast(`Lỗi nhân bản biến thể: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function handleBatchDownload() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) {
      window.WebStudio.showToast("Chưa có Job đang hoạt động.", "error");
      return;
    }

    const grid = variantsGrid();
    const checkedBoxes = grid
      ? Array.from(grid.querySelectorAll("input.variant-select-cb:checked"))
      : [];
    const variantIds = checkedBoxes
      .map((cb) => Number(cb.getAttribute("data-variant-id") || cb.value))
      .filter((n) => Number.isInteger(n) && n > 0);

    if (variantIds.length === 0) {
      window.WebStudio.showToast("Vui lòng tick chọn ít nhất 1 biến thể để tải về.", "error");
      return;
    }

    const btn = batchDownloadBtn();
    if (btn) btn.disabled = true;

    try {
      const resp = await fetch("/api/stage5/batch-download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: jobId,
          variant_ids: variantIds,
        }),
      });
      if (!resp.ok) {
        const errText = await resp.text();
        throw new Error(errText || resp.statusText);
      }
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objUrl;
      link.download = `${jobId}_variants.zip`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
      window.WebStudio.showToast(`Đã tải gói ${variantIds.length} biến thể (.zip).`, "success");
    } catch (err) {
      window.WebStudio.showToast(`Lỗi tải hàng loạt: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    downloadMasterBtn()?.addEventListener("click", handleDownloadMaster);
    cloneBtn()?.addEventListener("click", handleClone);
    batchDownloadBtn()?.addEventListener("click", handleBatchDownload);
  });

  window.WebStudio.registerStage(5, {
    onEnter: ({ job }) => {
      syncVariantsFromJob(job);
    },
    onJobLoaded: (job) => {
      syncVariantsFromJob(job);
    },
  });
})();
