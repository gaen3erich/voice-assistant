(() => {
  "use strict";

  const tenantId = (location.pathname.match(/^\/pwa\/([a-z0-9_-]+)/i) || [])[1];
  const MAX_RECORD_SECONDS = 300;
  const MIME_CANDIDATES = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
  ];

  const $ = (id) => document.getElementById(id);
  const cards = ["recordCard", "progressCard", "resultCard", "errorCard", "loginCard"];

  const state = {
    recording: false,
    recorder: null,
    stream: null,
    chunks: [],
    startedAt: 0,
    timerId: null,
    pollId: null,
    jobId: null,
    objectUrl: null,
    file: null,
  };

  function showCard(name) {
    cards.forEach((id) => $(id).classList.toggle("hidden", id !== name));
  }

  function showError(message) {
    $("errorText").textContent = message || "Что-то пошло не так. Попробуйте ещё раз.";
    showCard("errorCard");
  }

  async function api(path, options = {}) {
    const response = await fetch(path, { credentials: "same-origin", ...options });
    let data = null;
    if ((response.headers.get("content-type") || "").includes("application/json")) {
      data = await response.json().catch(() => null);
    }
    return { response, data };
  }

  function errorMessage(data, fallback) {
    return (data && data.error && data.error.message) || fallback;
  }

  async function checkSession() {
    try {
      const { response, data } = await api(`/api/v1/pwa/${tenantId}/session`);
      if (!response.ok) {
        showError(errorMessage(data, "Не удалось открыть страницу."));
        return;
      }
      $("companyName").textContent = data.company_name || "";
      showCard(data.authenticated ? "recordCard" : "loginCard");
    } catch (error) {
      showError("Нет связи с сервером. Проверьте интернет.");
    }
  }

  async function login() {
    const token = $("tokenInput").value.trim();
    if (!token) {
      return;
    }
    $("loginBtn").disabled = true;
    $("loginError").classList.add("hidden");
    try {
      const { response, data } = await api(`/api/v1/pwa/${tenantId}/session`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!response.ok) {
        $("loginError").textContent = errorMessage(data, "Код не подошёл.");
        $("loginError").classList.remove("hidden");
        return;
      }
      $("tokenInput").value = "";
      showCard("recordCard");
      $("companyName").textContent = data.company_name || "";
    } catch (error) {
      $("loginError").textContent = "Нет связи с сервером.";
      $("loginError").classList.remove("hidden");
    } finally {
      $("loginBtn").disabled = false;
    }
  }

  function pickMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) {
      return "";
    }
    return MIME_CANDIDATES.find((mime) => MediaRecorder.isTypeSupported(mime)) || "";
  }

  function extensionFor(mime) {
    if (mime.includes("mp4")) return "m4a";
    if (mime.includes("ogg")) return "ogg";
    return "webm";
  }

  function formatTimer(seconds) {
    const mm = String(Math.floor(seconds / 60)).padStart(2, "0");
    const ss = String(seconds % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function tick() {
    const seconds = Math.floor((Date.now() - state.startedAt) / 1000);
    $("timer").textContent = formatTimer(seconds);
    if (seconds >= MAX_RECORD_SECONDS) {
      stopRecording();
    }
  }

  async function startRecording() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      showError("Этот браузер не умеет записывать звук. Введите текст вручную.");
      return;
    }
    try {
      state.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: true },
      });
    } catch (error) {
      showError(
        "Нет доступа к микрофону. Разрешите запись в настройках браузера или введите текст."
      );
      return;
    }

    const mime = pickMime();
    state.recorder = mime ? new MediaRecorder(state.stream, { mimeType: mime }) : new MediaRecorder(state.stream);
    state.chunks = [];
    state.recorder.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) state.chunks.push(event.data);
    };
    state.recorder.onstop = () => {
      releaseStream();
      const type = state.recorder.mimeType || mime || "audio/webm";
      const blob = new Blob(state.chunks, { type });
      state.chunks = [];
      if (blob.size < 1500) {
        showError("Запись слишком короткая. Удерживайте кнопку и продиктуйте текст.");
        resetView();
        showCard("recordCard");
        return;
      }
      submitAudio(blob);
    };

    state.recorder.start();
    state.recording = true;
    state.startedAt = Date.now();
    state.timerId = setInterval(tick, 500);
    $("timer").textContent = "00:00";
    $("recordBtn").classList.add("recording");
    $("recordBtn").setAttribute("aria-label", "Остановить запись");
    $("recordState").textContent = "Идёт запись — нажмите, чтобы остановить";
    $("textBlock").classList.add("hidden");
  }

  function releaseStream() {
    if (state.stream) {
      state.stream.getTracks().forEach((track) => track.stop());
      state.stream = null;
    }
  }

  function stopRecording() {
    if (!state.recording) return;
    state.recording = false;
    clearInterval(state.timerId);
    state.timerId = null;
    $("recordBtn").classList.remove("recording");
    $("recordBtn").setAttribute("aria-label", "Начать запись");
    $("recordState").textContent = "Обрабатываю запись…";
    if (state.recorder && state.recorder.state !== "inactive") {
      state.recorder.stop();
    }
  }

  async function submitAudio(blob) {
    const form = new FormData();
    form.append("doc_type", "proposal");
    form.append("audio", blob, `voice.${extensionFor(blob.type)}`);
    await submitJob(form);
  }

  async function submitText() {
    const text = $("textInput").value.trim();
    if (!text) {
      return;
    }
    const form = new FormData();
    form.append("doc_type", "proposal");
    form.append("text_input", text);
    await submitJob(form);
  }

  async function submitJob(form) {
    showCard("progressCard");
    resetStages();
    const key = window.crypto && crypto.randomUUID ? crypto.randomUUID() : `key-${Date.now()}`;
    try {
      const { response, data } = await api(`/api/v1/pwa/${tenantId}/jobs`, {
        method: "POST",
        headers: { "X-Requested-With": "fetch", "Idempotency-Key": key },
        body: form,
      });
      if (response.status === 401) {
        showCard("loginCard");
        return;
      }
      if (!response.ok) {
        showError(errorMessage(data, "Не удалось запустить обработку."));
        return;
      }
      state.jobId = data.job_id;
      startPolling();
    } catch (error) {
      showError("Нет связи с сервером. Проверьте интернет.");
    }
  }

  function resetStages() {
    document.querySelectorAll("#stages li").forEach((item) => {
      item.classList.remove("done", "current");
    });
    $("transcriptBlock").classList.add("hidden");
    $("transcript").textContent = "";
  }

  function updateStages(stage, status) {
    const items = Array.from(document.querySelectorAll("#stages li"));
    const stages = items.map((item) => item.dataset.stage);
    const index = status === "completed" ? stages.length : stages.indexOf(stage);
    items.forEach((item, position) => {
      item.classList.toggle("done", position < index);
      item.classList.toggle("current", position === index && status !== "completed");
    });
  }

  function startPolling() {
    stopPolling();
    const poll = async () => {
      state.pollId = null;
      try {
        const { response, data } = await api(`/api/v1/pwa/${tenantId}/jobs/${state.jobId}`);
        if (!response.ok) {
          showError(errorMessage(data, "Задача потерялась. Попробуйте заново."));
          return;
        }
        updateStages(data.stage, data.status);
        if (data.transcript) {
          $("transcript").textContent = data.transcript;
          $("transcriptBlock").classList.remove("hidden");
        }
        if (data.status === "completed") {
          await showResult(data);
          return;
        }
        if (data.status === "failed") {
          showError(data.error || "Не удалось собрать документ.");
          return;
        }
      } catch (error) {
        showError("Нет связи с сервером.");
        return;
      }
      state.pollId = setTimeout(poll, 900);
    };
    poll();
  }

  function stopPolling() {
    if (state.pollId) {
      clearTimeout(state.pollId);
      state.pollId = null;
    }
  }

  async function showResult(job) {
    $("summary").textContent = job.summary || "Документ собран.";
    const warnings = job.warnings || [];
    $("warningsBlock").classList.toggle("hidden", warnings.length === 0);
    $("warnings").innerHTML = "";
    warnings.forEach((warning) => {
      const item = document.createElement("li");
      item.textContent = warning;
      $("warnings").appendChild(item);
    });

    showCard("resultCard");
    try {
      const response = await fetch(job.artifact_url, { credentials: "same-origin" });
      if (!response.ok) {
        throw new Error("artifact");
      }
      const blob = await response.blob();
      const filename = job.filename || "KP.pdf";
      if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
      state.objectUrl = URL.createObjectURL(blob);
      state.file = new File([blob], filename, { type: "application/pdf" });
      $("downloadLink").href = state.objectUrl;
      $("downloadLink").download = filename;
      const canShare = navigator.canShare && navigator.canShare({ files: [state.file] });
      $("shareBtn").classList.toggle("hidden", !canShare);
    } catch (error) {
      showError("Документ готов, но скачать его не удалось. Попробуйте ещё раз.");
    }
  }

  async function share() {
    if (!state.file || !navigator.share) return;
    try {
      await navigator.share({ files: [state.file], title: "Коммерческое предложение" });
    } catch (error) {
      /* пользователь отменил — это не ошибка */
    }
  }

  function resetView() {
    stopPolling();
    releaseStream();
    if (state.timerId) {
      clearInterval(state.timerId);
      state.timerId = null;
    }
    state.recording = false;
    state.jobId = null;
    state.file = null;
    if (state.objectUrl) {
      URL.revokeObjectURL(state.objectUrl);
      state.objectUrl = null;
    }
    $("recordBtn").classList.remove("recording");
    $("timer").textContent = "00:00";
    $("recordState").textContent = "Нажмите, чтобы начать";
    $("textInput").value = "";
    $("textBlock").classList.add("hidden");
    resetStages();
  }

  function bind() {
    $("recordBtn").addEventListener("click", () => {
      if (state.recording) {
        stopRecording();
      } else {
        startRecording();
      }
    });

    $("textToggle").addEventListener("click", () => {
      $("textBlock").classList.toggle("hidden");
    });

    $("textSubmit").addEventListener("click", submitText);
    $("loginBtn").addEventListener("click", login);
    $("tokenInput").addEventListener("keydown", (event) => {
      if (event.key === "Enter") login();
    });
    $("shareBtn").addEventListener("click", share);

    const restart = () => {
      resetView();
      showCard("recordCard");
    };
    $("againBtn").addEventListener("click", restart);
    $("retryBtn").addEventListener("click", restart);

    document.addEventListener("visibilitychange", () => {
      if (document.hidden && state.recording) stopRecording();
    });
  }

  function init() {
    if (!tenantId) {
      showError("Ссылка не содержит клиента. Откройте персональную ссылку.");
      return;
    }
    bind();
    checkSession();
  }

  init();
})();
