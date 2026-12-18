(() => {
  const SOURCE_LABELS = {
    youtube: "YouTube Shorts",
    bilibili: "Bilibili",
    facebook_ads: "Facebook Ads",
  };

  const STATUS_LABELS = {
    ok: "Sẵn sàng",
    empty: "Không có kết quả",
    auth_required: "Cần cookie / đăng nhập",
    blocked: "Bị giới hạn / anti-bot",
    error: "Lỗi nguồn",
  };

  let currentItems = [];
  let selectedItem = null;
  let isSearching = false;
  let isSelecting = false;
  let isUploadingLocal = false;

  function formatDuration(sec) {
    const val = Number(sec || 0);
    if (!Number.isFinite(val) || val <= 0) return "0s";
    return `${val.toFixed(1).replace(/\.0$/, "")}s`;
  }

  function formatViews(views) {
    const n = Number(views || 0);
    if (!Number.isFinite(n) || n <= 0) return "—";
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
    return String(n);
  }

  function collectCookies() {
    const bili = (document.getElementById("cookie-bilibili")?.value || "").trim();
    const fb = (document.getElementById("cookie-facebook")?.value || "").trim();
    return {
      bilibili: bili || null,
      facebook_ads: fb || null,
    };
  }

  function ensureKeywordChipsContainer() {
    let chipsEl = document.getElementById("stage1-keyword-chips");
    if (chipsEl) return chipsEl;
    const statusesEl = document.getElementById("stage1-source-statuses");
    if (!statusesEl || !statusesEl.parentNode) return null;
    chipsEl = document.createElement("div");
    chipsEl.id = "stage1-keyword-chips";
    chipsEl.className = "keyword-chips hidden";
    statusesEl.parentNode.insertBefore(chipsEl, statusesEl);
    return chipsEl;
  }

  function renderKeywordChips(keywords) {
    const container = ensureKeywordChipsContainer();
    if (!container) return;
    container.innerHTML = "";
    if (!Array.isArray(keywords) || keywords.length === 0) {
      container.classList.add("hidden");
      return;
    }

    const label = document.createElement("span");
    label.className = "keyword-chips-label";
    label.textContent = "Từ khóa gợi ý từ ảnh:";
    container.appendChild(label);

    keywords.forEach((kw) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "keyword-chip";
      btn.textContent = kw;
      btn.addEventListener("click", () => {
        const input = document.getElementById("keyword-input");
        if (input) {
          input.value = kw;
          input.focus();
        }
      });
      container.appendChild(btn);
    });
    container.classList.remove("hidden");
  }

  function renderSourceStatuses(sourceStatuses) {
    const container = document.getElementById("stage1-source-statuses");
    if (!container) return;
    container.innerHTML = "";
    if (!sourceStatuses || typeof sourceStatuses !== "object") return;

    Object.entries(sourceStatuses).forEach(([src, st]) => {
      const statusKey = (st && st.status) || "empty";
      const count = Number((st && st.count) || 0);
      const msg = (st && st.message) || STATUS_LABELS[statusKey] || statusKey;

      const badge = document.createElement("div");
      badge.className = `source-status-badge status-${statusKey}`;
      badge.setAttribute("data-source", src);
      badge.setAttribute("data-status", statusKey);
      badge.title = msg;

      const nameEl = document.createElement("strong");
      nameEl.textContent = SOURCE_LABELS[src] || src;

      const metaEl = document.createElement("span");
      metaEl.textContent = `${STATUS_LABELS[statusKey] || statusKey} (${count})`;

      badge.appendChild(nameEl);
      badge.appendChild(metaEl);

      if (msg && statusKey !== "ok") {
        const detailEl = document.createElement("small");
        detailEl.textContent = msg;
        badge.appendChild(detailEl);
      }

      container.appendChild(badge);
    });
  }

  function closePreviewModal() {
    const modal = document.getElementById("preview-modal");
    const vid = document.getElementById("preview-modal-video");
    const existingEmbed = document.getElementById("preview-modal-embed");
    if (existingEmbed) {
      existingEmbed.remove();
    }
    if (vid) {
      vid.classList.remove("hidden");
      vid.pause();
      vid.removeAttribute("src");
      vid.load();
    }
    if (modal) {
      modal.classList.add("hidden");
    }
  }

  function buildPreviewSrc(item) {
    if (!item) return "";
    if (item.requires_proxy === false && item.preview_url) {
      return item.preview_url;
    }
    const targetUrl = item.preview_url || item.url || "";
    const params = new URLSearchParams({
      url: targetUrl,
      source: item.source || "",
    });
    const cookies = collectCookies();
    const srcCookie =
      item.source === "bilibili"
        ? cookies.bilibili
        : item.source === "facebook_ads"
          ? cookies.facebook_ads
          : null;
    if (srcCookie && srcCookie.length <= 1500) {
      params.set("cookie", srcCookie);
    }
    return `/api/stage1/proxy?${params.toString()}`;
  }

  function openPreviewModal(item) {
    selectedItem = item;
    const modal = document.getElementById("preview-modal");
    const titleEl = document.getElementById("preview-modal-title");
    const metaEl = document.getElementById("preview-modal-meta");
    const vid = document.getElementById("preview-modal-video");

    if (titleEl) {
      titleEl.textContent = item.title || "Xem trước video 9:16";
    }
    if (metaEl) {
      metaEl.innerHTML = "";
      const entries = [
        `Nguồn: ${SOURCE_LABELS[item.source] || item.source}`,
        `Kênh: ${item.channel || "—"}`,
        `Khung hình: ${item.width}x${item.height} (9:16)`,
        `Thời lượng: ${formatDuration(item.duration)}`,
        `Lượt xem: ${formatViews(item.views)}`,
      ];
      entries.forEach((text) => {
        const span = document.createElement("span");
        span.className = "preview-meta-pill";
        span.textContent = text;
        metaEl.appendChild(span);
      });
    }
    if (vid) {
      const existingEmbed = document.getElementById("preview-modal-embed");
      if (existingEmbed) existingEmbed.remove();
      vid.classList.remove("hidden");

      const targetUrl = String(item.preview_url || item.url || "");
      const isRealYouTube =
        item.source === "youtube" &&
        typeof item.id === "string" &&
        /^[a-zA-Z0-9_-]{11}$/.test(item.id) &&
        (targetUrl.includes("youtube.com") || targetUrl.includes("youtu.be"));

      const mountYouTubeEmbed = () => {
        const frame = vid.parentElement;
        if (frame && !document.getElementById("preview-modal-embed")) {
          vid.pause();
          vid.classList.add("hidden");
          const iframe = document.createElement("iframe");
          iframe.id = "preview-modal-embed";
          iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(item.id)}?autoplay=1&rel=0&playsinline=1`;
          iframe.style.cssText = "width:100%;height:100%;border:0;";
          iframe.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
          iframe.allowFullscreen = true;
          frame.appendChild(iframe);
        }
      };

      const mountBilibiliEmbed = () => {
        const bvidMatch = String(item.id || targetUrl).match(/BV[0-9A-Za-z]{10}/);
        const frame = vid.parentElement;
        if (bvidMatch && frame && !document.getElementById("preview-modal-embed")) {
          vid.pause();
          vid.classList.add("hidden");
          const iframe = document.createElement("iframe");
          iframe.id = "preview-modal-embed";
          iframe.src = `https://player.bilibili.com/player.html?bvid=${encodeURIComponent(bvidMatch[0])}&autoplay=1&high_quality=1`;
          iframe.style.cssText = "width:100%;height:100%;border:0;";
          iframe.allow = "autoplay; fullscreen";
          iframe.allowFullscreen = true;
          frame.appendChild(iframe);
        }
      };

      const proxySrc = buildPreviewSrc(item);
      vid.onerror = () => {
        if (isRealYouTube || (item.source === "youtube" && item.id)) {
          mountYouTubeEmbed();
        } else if (item.source === "bilibili") {
          mountBilibiliEmbed();
        }
      };
      vid.src = proxySrc;
      vid.load();
      vid.play().catch(() => {});
    }
    if (metaEl && item.url) {
      const link = document.createElement("a");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.className = "preview-meta-pill";
      link.style.cssText = "text-decoration:underline;cursor:pointer;";
      link.textContent = "Mở link gốc ↗";
      metaEl.appendChild(link);
    }
    if (modal) {
      modal.classList.remove("hidden");
    }
  }

  function renderResultsGrid(items) {
    const grid = document.getElementById("results-grid");
    if (!grid) return;
    grid.innerHTML = "";

    if (!Array.isArray(items) || items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent =
        "Không có video 9:16 (<= 60s) phù hợp. Hãy thử từ khóa khác hoặc nạp cookie cho nguồn cần xác thực.";
      grid.appendChild(empty);
      return;
    }

    items.forEach((item, idx) => {
      const card = document.createElement("article");
      card.className = "video-card";
      card.setAttribute("data-source", item.source || "");
      card.setAttribute("data-video-id", item.id || String(idx));
      card.tabIndex = 0;

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "video-thumb-wrap";

      if (item.thumbnail_url) {
        const img = document.createElement("img");
        img.src = item.thumbnail_url;
        img.alt = item.title || "Video thumbnail";
        img.loading = "lazy";
        img.addEventListener("error", () => {
          img.style.display = "none";
        });
        thumbWrap.appendChild(img);
      } else {
        const placeholder = document.createElement("div");
        placeholder.className = "video-thumb-placeholder";
        placeholder.textContent = "9:16";
        thumbWrap.appendChild(placeholder);
      }

      const badgesTop = document.createElement("div");
      badgesTop.className = "video-badges-top";

      const srcBadge = document.createElement("span");
      srcBadge.className = `source-pill src-${item.source || "unknown"}`;
      srcBadge.textContent = SOURCE_LABELS[item.source] || item.source || "Video";

      const durBadge = document.createElement("span");
      durBadge.className = "duration-pill";
      durBadge.textContent = formatDuration(item.duration);

      badgesTop.appendChild(srcBadge);
      badgesTop.appendChild(durBadge);
      thumbWrap.appendChild(badgesTop);

      const body = document.createElement("div");
      body.className = "video-card-body";

      const titleEl = document.createElement("h4");
      titleEl.className = "video-card-title";
      titleEl.textContent = item.title || "Video không tiêu đề";

      const metaEl = document.createElement("p");
      metaEl.className = "video-card-meta";
      metaEl.textContent = `${item.channel || "—"} • ${item.width}x${item.height} • ${formatViews(item.views)} views`;

      const actionBtn = document.createElement("button");
      actionBtn.type = "button";
      actionBtn.className = "btn btn-secondary btn-sm video-preview-btn";
      actionBtn.textContent = "Xem trước & Chọn";

      body.appendChild(titleEl);
      body.appendChild(metaEl);
      body.appendChild(actionBtn);

      card.appendChild(thumbWrap);
      card.appendChild(body);

      const openHandler = (ev) => {
        if (ev) ev.stopPropagation();
        openPreviewModal(item);
      };
      card.addEventListener("click", openHandler);
      actionBtn.addEventListener("click", openHandler);
      card.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openPreviewModal(item);
        }
      });

      grid.appendChild(card);
    });
  }

  async function handleImageUpload(file) {
    if (!file) return;
    const keywordInput = document.getElementById("keyword-input");
    const hint = (keywordInput?.value || "").trim();
    const formData = new FormData();
    formData.append("file", file);
    if (hint) {
      formData.append("product_name", hint);
    }

    try {
      window.WebStudio.showToast("Đang phân tích ảnh sản phẩm...", "info");
      const res = await window.WebStudio.apiFetch("/api/stage1/extract-keywords", {
        method: "POST",
        body: formData,
      });
      if (keywordInput && res.primary_keyword) {
        keywordInput.value = res.primary_keyword;
      }
      renderKeywordChips(res.keywords || []);
      window.WebStudio.showToast(
        `Đã gợi ý từ khóa: ${res.primary_keyword || "hoàn tất"}`,
        "success"
      );
    } catch (err) {
      window.WebStudio.showToast(`Không thể nhận diện ảnh: ${err.message}`, "error");
    }
  }

  async function handleSearch() {
    if (isSearching) return;
    const keywordInput = document.getElementById("keyword-input");
    const searchBtn = document.getElementById("search-btn");
    const grid = document.getElementById("results-grid");
    const query = (keywordInput?.value || "").trim();

    if (!query) {
      window.WebStudio.showToast("Vui lòng nhập từ khóa hoặc tải ảnh sản phẩm trước.", "error");
      keywordInput?.focus();
      return;
    }

    isSearching = true;
    const origText = searchBtn ? searchBtn.textContent : "Tìm kiếm 9:16";
    if (searchBtn) {
      searchBtn.disabled = true;
      searchBtn.textContent = "Đang tìm kiếm...";
    }
    if (grid) {
      grid.innerHTML = `<div class="empty-state">Đang quét video dọc 9:16 (<= 60s) trên YouTube Shorts, Bilibili &amp; Facebook Ads Library...</div>`;
    }

    const selectedSources = Array.from(document.querySelectorAll(".stage1-source-cb:checked"))
      .map((el) => el.value)
      .filter(Boolean);
    const sourcesToSearch = selectedSources.length > 0 ? selectedSources : ["youtube", "bilibili", "facebook_ads"];
    const limitVal = parseInt(document.getElementById("stage1-limit-select")?.value || "5", 10);
    const limitPerSource = Number.isFinite(limitVal) && limitVal > 0 ? limitVal : 5;

    const allowAnyDuration = Boolean(document.getElementById("stage1-any-duration-cb")?.checked);
    const multilingualSearch = Boolean(document.getElementById("stage1-multilingual-cb")?.checked);

    try {
      const data = await window.WebStudio.apiFetch("/api/stage1/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          sources: sourcesToSearch,
          limit_per_source: limitPerSource,
          country: "ALL",
          cookies: collectCookies(),
          allow_any_duration: allowAnyDuration,
          multilingual_search: multilingualSearch,
        }),
      });
      currentItems = Array.isArray(data.items) ? data.items : [];
      renderSourceStatuses(data.source_statuses || {});
      renderResultsGrid(currentItems);
      window.WebStudio.showToast(
        `Tìm thấy ${currentItems.length} video 9:16 đạt chuẩn.`,
        currentItems.length > 0 ? "success" : "info"
      );
    } catch (err) {
      if (grid) {
        grid.innerHTML = "";
        const errDiv = document.createElement("div");
        errDiv.className = "empty-state";
        errDiv.textContent = `Lỗi tìm kiếm: ${String(err.message || err)}`;
        grid.appendChild(errDiv);
      }
      window.WebStudio.showToast(`Lỗi tìm kiếm: ${err.message}`, "error");
    } finally {
      isSearching = false;
      if (searchBtn) {
        searchBtn.disabled = false;
        searchBtn.textContent = origText;
      }
    }
  }

  async function handleSelectAndDownload() {
    if (isSelecting || !selectedItem) return;
    const btn = document.getElementById("select-download-btn");
    isSelecting = true;
    const origText = btn ? btn.textContent : "Chọn & Tải về Job";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Đang tải & chuẩn hóa MP4...";
    }

    const allowAnyDuration = Boolean(document.getElementById("stage1-any-duration-cb")?.checked);

    try {
      const res = await window.WebStudio.apiFetch("/api/stage1/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: window.WebStudio.getJobId(),
          item: selectedItem,
          cookies: collectCookies(),
          allow_any_duration: allowAnyDuration,
        }),
      });
      closePreviewModal();
      if (res.job_id) {
        window.WebStudio.setJobId(res.job_id);
      }
      await window.WebStudio.refreshJob();
      window.WebStudio.showToast("Đã tải source.mp4 đạt chuẩn 9:16!", "success");
      window.WebStudio.navigateStage(2);
    } catch (err) {
      window.WebStudio.showToast(`Lỗi tải video: ${err.message}`, "error");
    } finally {
      isSelecting = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = origText;
      }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const cookiesBtn = document.getElementById("cookies-toggle");
    const cookiesPanel = document.getElementById("cookies-panel");
    if (cookiesBtn && cookiesPanel) {
      cookiesBtn.addEventListener("click", () => {
        const hidden = cookiesPanel.classList.toggle("hidden");
        cookiesBtn.setAttribute("aria-expanded", String(!hidden));
      });
    }

    document.querySelectorAll("[data-close-modal='preview-modal']").forEach((el) => {
      el.addEventListener("click", closePreviewModal);
    });

    document.addEventListener("keydown", (ev) => {
      const modal = document.getElementById("preview-modal");
      if (ev.key === "Escape" && modal && !modal.classList.contains("hidden")) {
        closePreviewModal();
      }
    });

    const imageUpload = document.getElementById("image-upload");
    if (imageUpload) {
      imageUpload.addEventListener("change", (ev) => {
        const file = ev.target.files && ev.target.files[0];
        if (file) {
          handleImageUpload(file);
        }
      });
    }

    const searchBtn = document.getElementById("search-btn");
    if (searchBtn) {
      searchBtn.addEventListener("click", handleSearch);
    }

    const keywordInput = document.getElementById("keyword-input");
    if (keywordInput) {
      keywordInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          handleSearch();
        }
      });
    }

    const selectDownloadBtn = document.getElementById("select-download-btn");
    if (selectDownloadBtn) {
      selectDownloadBtn.addEventListener("click", handleSelectAndDownload);
    }

    const uploadStepBtn = document.getElementById("upload-local-step-btn");
    if (uploadStepBtn) {
      uploadStepBtn.addEventListener("click", () => handleLocalVideoUpload(false));
    }

    const uploadAutoBtn = document.getElementById("upload-local-auto-btn");
    if (uploadAutoBtn) {
      uploadAutoBtn.addEventListener("click", () => handleLocalVideoUpload(true));
    }
  });

  async function handleLocalVideoUpload(autoPipeline) {
    if (isUploadingLocal) return;
    const fileInput = document.getElementById("local-video-upload");
    const file = fileInput && fileInput.files && fileInput.files[0];
    if (!file) {
      window.WebStudio.showToast("Vui lòng chọn file video từ máy tính trước.", "error");
      fileInput?.focus();
      return;
    }

    const stepBtn = document.getElementById("upload-local-step-btn");
    const autoBtn = document.getElementById("upload-local-auto-btn");
    const statusEl = document.getElementById("local-upload-status");
    const targetLang = document.getElementById("local-auto-lang")?.value || "vi";
    const audioMode = document.getElementById("local-auto-audio-mode")?.value || "keep_bgm";
    const wantDub = Boolean(document.getElementById("local-opt-dub")?.checked);
    const wantMask = Boolean(document.getElementById("local-opt-mask")?.checked);
    const wantOpenCut = Boolean(document.getElementById("local-opt-opencut")?.checked);
    const wantClone = Boolean(document.getElementById("local-opt-clone")?.checked);

    const setStatus = (msg) => {
      if (statusEl) {
        statusEl.textContent = msg;
        statusEl.classList.remove("hidden");
      }
    };

    isUploadingLocal = true;
    if (stepBtn) stepBtn.disabled = true;
    if (autoBtn) autoBtn.disabled = true;

    try {
      setStatus("Đang tải video lên & chuẩn hóa MP4...");
      const formData = new FormData();
      formData.append("file", file);
      const existingJobId = window.WebStudio.getJobId();
      if (existingJobId) {
        formData.append("job_id", existingJobId);
      }
      const uploadRes = await window.WebStudio.apiFetch("/api/stage1/upload-video", {
        method: "POST",
        body: formData,
      });
      const jobId = uploadRes.job_id;
      if (jobId) {
        window.WebStudio.setJobId(jobId);
      }

      if (!autoPipeline) {
        // Step-by-step mode: jump straight to the first ticked stage, skipping unticked earlier stages cleanly
        if (wantDub) {
          await window.WebStudio.refreshJob();
          setStatus("Đã tải video lên! Chuyển sang Stage 2 để chỉnh giọng & lồng tiếng.");
          window.WebStudio.showToast("Đã tải video lên Job! Mời chỉnh ở Stage 2.", "success");
          window.WebStudio.navigateStage(2);
          return;
        }
        await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_stage: 2 }),
        });
        if (wantMask) {
          await window.WebStudio.refreshJob();
          setStatus("Đã bỏ qua Stage 2 (giữ tiếng gốc) → chuyển sang Stage 3 để quét & che phụ đề.");
          window.WebStudio.showToast("Đã tải video lên & sang Stage 3!", "success");
          window.WebStudio.navigateStage(3);
          return;
        }
        await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_stage: 3 }),
        });
        await window.WebStudio.refreshJob();
        const destStage = wantOpenCut ? 4 : wantClone ? 5 : 4;
        setStatus(`Đã chuẩn bị master.mp4 từ video gốc → chuyển sang Stage ${destStage}.`);
        window.WebStudio.showToast(`Đã tải video lên & chuyển sang Stage ${destStage}!`, "success");
        window.WebStudio.navigateStage(destStage);
        return;
      }

      // Auto mode: run ONLY the steps ticked by the user
      if (wantDub) {
        setStatus("Đang nhận diện ngôn ngữ, lời thoại & phân tách người nói (Stage 2 ASR)...");
        await window.WebStudio.apiFetch("/api/stage2/analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_id: jobId, target_language: targetLang }),
        });

        setStatus(`Đang dịch sang [${targetLang}] & lồng tiếng (${audioMode === "mute_original" ? "tắt tiếng gốc" : "giữ nhạc nền BGM"})...`);
        await window.WebStudio.apiFetch("/api/stage2/dub", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            job_id: jobId,
            target_language: targetLang,
            audio_mode: audioMode,
          }),
        });
      } else {
        setStatus("Bỏ qua Stage 2 (giữ nguyên âm thanh gốc)...");
        await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_stage: 2 }),
        });
      }

      if (wantMask) {
        setStatus("Đang quét OCR tìm phụ đề gốc & logo kênh để che (Stage 3)...");
        await window.WebStudio.apiFetch("/api/stage3/scan", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_id: jobId, sample_fps: 1.0 }),
        });

        setStatus("Đang che phụ đề/logo & xuất master.mp4...");
        await window.WebStudio.apiFetch("/api/stage3/render", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_id: jobId }),
        });
      } else {
        setStatus("Bỏ qua che phụ đề (Stage 3) — đang xuất master.mp4...");
        await window.WebStudio.apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/skip-stage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_stage: 3 }),
        });
      }

      await window.WebStudio.refreshJob();
      const targetStage = wantOpenCut ? 4 : wantClone ? 5 : 4;
      setStatus(`Hoàn tất các mục đã chọn! Chuyển sang Stage ${targetStage}.`);
      window.WebStudio.showToast("Đã xử lý xong theo đúng các mục bạn đã tick!", "success");
      window.WebStudio.navigateStage(targetStage);
    } catch (err) {
      setStatus(`Lỗi xử lý video tải lên: ${err.message}`);
      window.WebStudio.showToast(`Lỗi xử lý video tải lên: ${err.message}`, "error");
    } finally {
      isUploadingLocal = false;
      if (stepBtn) stepBtn.disabled = false;
      if (autoBtn) autoBtn.disabled = false;
    }
  }

  window.WebStudio.registerStage(1, {
    onEnter: () => {},
    onJobLoaded: () => {},
  });
})();
