(() => {
  const STORAGE_JOB_KEY = "web_studio_job_id";
  const STORAGE_STAGE_KEY = "web_studio_active_stage";

  const state = {
    jobId: null,
    job: null,
    activeStage: 1,
    stages: new Map(),
    userNavigated: false,
  };

  function showToast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    window.setTimeout(() => {
      el.remove();
    }, 3600);
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    const contentType = resp.headers.get("content-type") || "";
    const isJson = contentType.includes("application/json");
    const body = isJson ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const detail = isJson && body && body.detail ? body.detail : String(body || resp.statusText);
      throw new Error(detail);
    }
    return body;
  }

  function syncUrlQuery(jobId) {
    try {
      const url = new URL(window.location.href);
      if (jobId) {
        url.searchParams.set("job_id", jobId);
      } else {
        url.searchParams.delete("job_id");
      }
      window.history.replaceState({}, "", url.toString());
    } catch (_) {
      // Ignore history restrictions in embedded contexts
    }
  }

  function setJobId(jobId) {
    state.jobId = jobId || null;
    if (state.jobId) {
      window.localStorage.setItem(STORAGE_JOB_KEY, state.jobId);
    } else {
      window.localStorage.removeItem(STORAGE_JOB_KEY);
    }
    syncUrlQuery(state.jobId);
    const badge = document.getElementById("job-id-badge");
    if (badge) {
      badge.textContent = state.jobId ? `job: ${state.jobId}` : "job: —";
    }
    const selector = document.getElementById("job-selector");
    if (selector && state.jobId) {
      selector.value = state.jobId;
    }
  }

  function updateArtifactPills(job) {
    const pills = document.querySelectorAll(".artifact-pill[data-artifact]");
    pills.forEach((pill) => {
      const key = pill.getAttribute("data-artifact");
      const ready = Boolean(job && job[key]);
      pill.classList.toggle("ready", ready);
    });
  }

  async function refreshJobsList() {
    const selector = document.getElementById("job-selector");
    if (!selector) return;
    try {
      const res = await apiFetch("/api/jobs");
      const jobs = Array.isArray(res.jobs) ? res.jobs : [];
      selector.innerHTML = "";
      jobs.forEach((job) => {
        const opt = document.createElement("option");
        opt.value = job.job_id;
        opt.textContent = `${job.job_id} (Stage ${job.current_stage || 1})`;
        if (job.job_id === state.jobId) opt.selected = true;
        selector.appendChild(opt);
      });
    } catch (_) {
      // Non-fatal
    }
  }

  async function refreshJob() {
    if (!state.jobId) return null;
    const job = await apiFetch(`/api/jobs/${encodeURIComponent(state.jobId)}`);
    state.job = job;
    updateArtifactPills(job);
    state.stages.forEach((handler) => {
      if (handler && typeof handler.onJobLoaded === "function") {
        handler.onJobLoaded(job);
      }
    });
    await refreshJobsList();
    return job;
  }

  async function createNewJob() {
    const job = await apiFetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    setJobId(job.job_id);
    state.job = job;
    updateArtifactPills(job);
    await refreshJobsList();
    state.stages.forEach((handler) => {
      if (handler && typeof handler.onJobLoaded === "function") {
        handler.onJobLoaded(job);
      }
    });
    return job;
  }

  async function ensureActiveJob() {
    const urlParams = new URLSearchParams(window.location.search);
    const fromQuery = urlParams.get("job_id");
    const fromStorage = window.localStorage.getItem(STORAGE_JOB_KEY);
    const candidate = (fromQuery || fromStorage || "").trim();

    if (candidate) {
      try {
        setJobId(candidate);
        return await refreshJob();
      } catch (_) {
        // Stale job_id; fall through to create a valid workspace
      }
    }
    return createNewJob();
  }

  function navigateStage(stageNum, options = {}) {
    const n = Number(stageNum);
    if (!Number.isInteger(n) || n < 1 || n > 5) return;
    if (!options.isInitialAuto) {
      state.userNavigated = true;
    }
    state.activeStage = n;
    window.localStorage.setItem(STORAGE_STAGE_KEY, String(n));

    document.querySelectorAll(".stepper .step-btn[data-stage]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.getAttribute("data-stage")) === n);
    });
    document.querySelectorAll(".stage-panel[data-stage-panel]").forEach((panel) => {
      panel.classList.toggle("active", Number(panel.getAttribute("data-stage-panel")) === n);
    });

    const handler = state.stages.get(n);
    if (handler && typeof handler.onEnter === "function") {
      handler.onEnter({ jobId: state.jobId, job: state.job });
    }
  }

  async function checkServerHealth() {
    const pill = document.getElementById("server-health-pill");
    const textEl = document.getElementById("server-health-text");
    try {
      const data = await apiFetch("/api/health");
      if (pill) pill.classList.add("ok");
      if (textEl) textEl.textContent = `Studio v${data.version || "1.0.0"} Sẵn sàng`;
    } catch (_) {
      if (pill) pill.classList.remove("ok");
      if (textEl) textEl.textContent = "Mất kết nối server";
    }
  }

  function registerStage(stageNum, handler) {
    state.stages.set(Number(stageNum), handler || {});
  }

  window.WebStudio = {
    registerStage,
    getJobId: () => state.jobId,
    getJob: () => state.job,
    setJobId,
    createNewJob,
    refreshJob,
    navigateStage,
    apiFetch,
    showToast,
  };

  document.addEventListener("DOMContentLoaded", async () => {
    document.querySelectorAll(".stepper .step-btn[data-stage]").forEach((btn) => {
      btn.addEventListener("click", () => {
        navigateStage(Number(btn.getAttribute("data-stage")));
      });
    });

    const newJobBtn = document.getElementById("new-job-btn");
    if (newJobBtn) {
      newJobBtn.addEventListener("click", async () => {
        try {
          await createNewJob();
          navigateStage(1);
          showToast("Đã tạo Job làm việc mới.", "success");
        } catch (err) {
          showToast(`Lỗi tạo Job: ${err.message}`, "error");
        }
      });
    }

    const jobSelector = document.getElementById("job-selector");
    if (jobSelector) {
      jobSelector.addEventListener("change", async (e) => {
        const nextId = e.target.value;
        if (!nextId) return;
        setJobId(nextId);
        try {
          const job = await refreshJob();
          if (job && job.current_stage) {
            navigateStage(job.current_stage);
          }
        } catch (err) {
          showToast(`Không thể tải Job: ${err.message}`, "error");
        }
      });
    }

    const urlParams = new URLSearchParams(window.location.search);
    const explicitQueryJobId = (urlParams.get("job_id") || "").trim();
    const prevStoredJobId = (window.localStorage.getItem(STORAGE_JOB_KEY) || "").trim();
    const initialCandidate = (explicitQueryJobId || prevStoredJobId || "").trim();
    if (initialCandidate) {
      setJobId(initialCandidate);
    }

    const healthPromise = checkServerHealth();
    let activeJob = null;
    try {
      activeJob = await ensureActiveJob();
    } catch (err) {
      showToast(`Không thể khởi tạo Job: ${err.message}`, "error");
    }
    await healthPromise;

    const savedStage = Number(window.localStorage.getItem(STORAGE_STAGE_KEY) || "1");
    let targetStage = savedStage >= 1 && savedStage <= 5 ? savedStage : 1;
    if (
      activeJob &&
      activeJob.current_stage &&
      ((explicitQueryJobId && explicitQueryJobId !== prevStoredJobId) ||
        activeJob.job_id !== prevStoredJobId)
    ) {
      targetStage = Number(activeJob.current_stage) || 1;
    }
    if (!state.userNavigated) {
      navigateStage(targetStage, { isInitialAuto: true });
    }
    if (document.body) {
      document.body.dataset.studioReady = "true";
    }
  });
})();
