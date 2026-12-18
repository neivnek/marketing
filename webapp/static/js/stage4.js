(() => {
  const openBtn = () => document.getElementById("open-opencut-btn");
  const finishBtn = () => document.getElementById("finish-now-btn");
  const continueBtn = () => document.getElementById("continue-stage5-btn");
  const badgeEl = () => document.getElementById("stage4-opencut-badge");
  const previewVideo = () => document.getElementById("stage4-master-preview");
  const emptyState = () => document.getElementById("stage4-master-empty");
  const opencutInfo = () => document.getElementById("stage4-opencut-info");
  const editedPathInput = () => document.getElementById("opencut-edited-path");
  const editedFileInput = () => document.getElementById("opencut-edited-file");

  async function refreshStage4Status() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return;
    try {
      const status = await window.WebStudio.apiFetch(
        `/api/stage4/status?job_id=${encodeURIComponent(jobId)}`
      );
      const badge = badgeEl();
      if (badge) {
        if (status.opencut_running) {
          badge.className = "pill pill-ok";
          badge.textContent = "OpenCut :3000 — Đang chạy";
        } else {
          badge.className = "pill pill-warn";
          badge.textContent = "OpenCut :3000 — Sẽ tự khởi chạy khi mở";
        }
      }

      const vid = previewVideo();
      const empty = emptyState();
      if (vid && empty) {
        if (status.master_ready && status.master_url) {
          vid.src = `${status.master_url}?t=${Date.now()}`;
          vid.classList.remove("hidden");
          empty.classList.add("hidden");
        } else {
          vid.removeAttribute("src");
          vid.classList.add("hidden");
          empty.classList.remove("hidden");
        }
      }
    } catch (err) {
      const badge = badgeEl();
      if (badge) {
        badge.className = "pill pill-muted";
        badge.textContent = "OpenCut :3000 — Lỗi kiểm tra";
      }
      window.WebStudio.showToast(`Stage 4 status: ${err.message}`, "error");
    }
  }

  async function handleFinishNow() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return;
    const btn = finishBtn();
    if (btn) btn.disabled = true;
    try {
      await window.WebStudio.apiFetch("/api/stage4/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, edited_video_path: null }),
      });
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast("Hoàn thành Stage 4, chuyển sang Stage 5.", "success");
      window.WebStudio.navigateStage(5);
    } catch (err) {
      window.WebStudio.showToast(`Không thể hoàn thành Stage 4: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function handleOpenOpenCut() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return;
    const btn = openBtn();
    const info = opencutInfo();
    if (btn) btn.disabled = true;
    if (info) {
      info.textContent = "Đang kiểm tra / khởi chạy OpenCut (:3000)...";
      info.classList.remove("hidden");
    }
    try {
      const res = await window.WebStudio.apiFetch("/api/stage4/open-opencut", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, open_browser: false }),
      });
      const rawUrl = String(res.editor_url || "");
      const safeHref = /^https?:\/\//i.test(rawUrl) ? rawUrl : "#";
      if (info) {
        info.textContent = "OpenCut sẵn sàng: ";
        const link = document.createElement("a");
        link.href = safeHref;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = rawUrl;
        info.appendChild(link);
        info.classList.remove("hidden");
      }
      await refreshStage4Status();
      if (safeHref !== "#") {
        window.open(safeHref, "_blank", "noopener");
      }
      window.WebStudio.showToast("Đã mở trình dựng OpenCut (:3000).", "success");
    } catch (err) {
      if (info) {
        info.textContent = `Lỗi mở OpenCut: ${err.message}`;
        info.classList.remove("hidden");
      }
      window.WebStudio.showToast(`Lỗi mở OpenCut: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function handleContinueStage5() {
    const jobId = window.WebStudio.getJobId();
    if (!jobId) return;
    const btn = continueBtn();
    if (btn) btn.disabled = true;
    try {
      const fileEl = editedFileInput();
      const pathEl = editedPathInput();
      const chosenFile = fileEl && fileEl.files && fileEl.files[0];
      const localPath = pathEl ? pathEl.value.trim() : "";

      if (chosenFile) {
        const fd = new FormData();
        fd.append("job_id", jobId);
        fd.append("file", chosenFile);
        await window.WebStudio.apiFetch("/api/stage4/complete", {
          method: "POST",
          body: fd,
        });
      } else {
        await window.WebStudio.apiFetch("/api/stage4/complete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            job_id: jobId,
            edited_video_path: localPath || null,
          }),
        });
      }

      await window.WebStudio.refreshJob();
      window.WebStudio.showToast("Đã lưu kết quả Stage 4, chuyển sang Stage 5.", "success");
      window.WebStudio.navigateStage(5);
    } catch (err) {
      window.WebStudio.showToast(`Lỗi tiếp tục sang Stage 5: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    finishBtn()?.addEventListener("click", handleFinishNow);
    openBtn()?.addEventListener("click", handleOpenOpenCut);
    continueBtn()?.addEventListener("click", handleContinueStage5);
  });

  window.WebStudio.registerStage(4, {
    onEnter: () => {
      refreshStage4Status();
    },
    onJobLoaded: () => {
      if (document.getElementById("stage-panel-4")?.classList.contains("active")) {
        refreshStage4Status();
      }
    },
  });
})();
