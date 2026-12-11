(() => {
  const state = {
    currentCheckId: null,
    currentCheckData: null,
    riskFilter: "all",
    typeFilter: "all",
    selectedActId: null,
    pollTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function highlightPiiTokens(text) {
    return escapeHtml(text).replace(
      /\[(ИИН|ТЕЛЕФОН|EMAIL|СЧЕТ|ФИО)_\d+\]/g,
      '<span class="pii-token">$&</span>'
    );
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  // -------------------- Навигация по вкладкам --------------------
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      document.querySelectorAll(".nav-tab").forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-selected", b === btn ? "true" : "false");
      });
      document.querySelectorAll(".tab-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === `tab-${tab}`);
      });
      if (tab === "laws") {
        loadActs();
      }
    });
  });

  // -------------------- Статус системы --------------------
  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      const pill = $("systemStatus");
      const text = $("systemStatusText");
      const llm = data.llm || {};
      const llmLabel = llm.configured
        ? `${llm.provider}: ${llm.model}`
        : "Демо-режим (ключ ИИ не задан)";
      pill.classList.toggle("demo", !llm.configured);
      text.textContent = `Актов: ${data.acts_count} · Статей: ${data.articles_count} · ${llmLabel}`;
    } catch (err) {
      $("systemStatusText").textContent = "Ошибка соединения";
    }
  }

  // -------------------- Форма загрузки файлов --------------------
  const fileInput = $("fileInput");
  const dropzone = $("dropzone");

  function renderSelectedFiles() {
    const list = $("selectedFilesList");
    list.innerHTML = "";
    const files = fileInput.files;
    if (!files || !files.length) return;
    Array.from(files).forEach((f) => {
      const li = document.createElement("li");
      li.textContent = `${f.name} (${Math.max(1, Math.round(f.size / 1024))} КБ)`;
      list.appendChild(li);
    });
  }

  fileInput.addEventListener("change", renderSelectedFiles);
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files.length) {
      fileInput.files = e.dataTransfer.files;
      renderSelectedFiles();
    }
  });

  function buildCheckFormData() {
    const fd = new FormData();
    if (fileInput.files && fileInput.files.length) {
      Array.from(fileInput.files).forEach((f) => fd.append("files", f));
    }
    const pastedText = $("pastedText").value.trim();
    const pastedTitle = $("pastedTitle").value.trim();
    if (pastedText) {
      fd.append("pasted_text", pastedText);
      if (pastedTitle) fd.append("pasted_title", pastedTitle);
    }
    return fd;
  }

  // -------------------- 1. Предпросмотр маскирования ПДн --------------------
  $("btnPreviewPii").addEventListener("click", async () => {
    const fd = buildCheckFormData();
    const btn = $("btnPreviewPii");
    const label = btn.querySelector("span") || btn;
    btn.disabled = true;
    label.textContent = "Маскирование...";
    try {
      const res = await fetch("/api/checks/preview", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка предпросмотра");
      renderPiiPreview(data);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      label.textContent = "Предпросмотр маскирования ПДн";
    }
  });

  function renderPiiPreview(data) {
    const box = $("piiPreviewBox");
    const statsRow = $("piiStatsRow");
    const docsContainer = $("piiDocsContainer");
    const counts = data.total_counts || {};
    const totalMasked = Object.values(counts).reduce((a, b) => a + b, 0);

    statsRow.innerHTML =
      `<span class="pii-stat-pill"><strong>Всего замаскировано: ${totalMasked}</strong></span>` +
      Object.entries(counts)
        .map(([k, v]) => `<span class="pii-stat-pill">${escapeHtml(k)}: <strong>${v}</strong></span>`)
        .join("");

    docsContainer.innerHTML = (data.documents || [])
      .map(
        (d) => `
        <div style="margin-bottom: 10px;">
          <div class="small" style="margin-bottom: 4px;">
            <strong>${escapeHtml(d.doc_name)}</strong> · пунктов: ${d.clauses_count}
          </div>
          <div class="pii-doc-pre">${highlightPiiTokens(d.masked_text)}</div>
        </div>
      `
      )
      .join("");

    box.classList.remove("hidden");
  }

  $("btnClosePii").addEventListener("click", () => {
    $("piiPreviewBox").classList.add("hidden");
  });

  // -------------------- 2. Запуск проверки --------------------
  $("checkForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = buildCheckFormData();
    const btn = $("btnStartCheck");
    const label = btn.querySelector("span") || btn;
    btn.disabled = true;
    label.textContent = "Запуск...";
    try {
      const res = await fetch("/api/checks", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка запуска проверки");
      state.currentCheckId = data.check_id;
      showProgress(data.title, 5, "Проверка поставлена в очередь...");
      $("resultsSection").classList.add("hidden");
      startPolling(data.check_id);
      loadHistory();
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      label.textContent = "Запустить экспертизу";
    }
  });

  function showProgress(title, percent, message) {
    $("progressSection").classList.remove("hidden");
    $("progressTitle").textContent = title || "Выполняется проверка...";
    $("progressMessage").textContent = message || "";
    $("progressPercent").textContent = `${percent}%`;
    $("progressBar").style.width = `${Math.min(100, Math.max(0, percent))}%`;
  }

  function startPolling(checkId) {
    clearInterval(state.pollTimer);
    const poll = async () => {
      try {
        const res = await fetch(`/api/checks/${checkId}`);
        if (!res.ok) return;
        const data = await res.json();
        showProgress(data.title, data.progress || 0, data.progress_message || "");
        if (data.status === "completed") {
          clearInterval(state.pollTimer);
          $("progressSection").classList.add("hidden");
          renderCheckResults(data);
          loadHistory();
        } else if (data.status === "failed") {
          clearInterval(state.pollTimer);
          showProgress(data.title, data.progress || 0, `Ошибка: ${data.error_message}`);
          showToast(`Ошибка проверки: ${data.error_message}`);
          loadHistory();
        }
      } catch (err) {
        console.error(err);
      }
    };
    poll();
    state.pollTimer = setInterval(poll, 1200);
  }

  // -------------------- Отображение результатов --------------------
  function renderCheckResults(data) {
    state.currentCheckId = data.id;
    state.currentCheckData = data;
    state.riskFilter = "all";
    state.typeFilter = "all";
    document.querySelectorAll("#riskFilters .chip").forEach((c) => c.classList.toggle("active", c.dataset.risk === "all"));
    document.querySelectorAll("#typeFilters .chip").forEach((c) => c.classList.toggle("active", c.dataset.type === "all"));

    $("resultsSection").classList.remove("hidden");
    $("resultTitle").textContent = data.title || `Проверка №${data.id}`;

    const summary = data.summary || {};
    const modeBadge = $("resultModeBadge");
    if (summary.mode_label || summary.mode) {
      modeBadge.textContent = summary.mode_label || summary.mode;
      modeBadge.classList.remove("hidden");
    } else {
      modeBadge.classList.add("hidden");
    }

    const piiTotal = Object.values(data.pii_stats || {}).reduce((a, b) => a + b, 0);
    $("resultMeta").textContent =
      `Документов: ${(data.doc_names || []).length} · Проверено пунктов: ${summary.total_clauses ?? "—"} · Замаскировано ПДн: ${piiTotal}`;

    $("btnExportDocx").href = `/api/checks/${data.id}/export`;

    const rc = summary.risk_counts || {};
    $("summaryCards").innerHTML = `
      <div class="summary-tile">
        <div class="num">${summary.total_findings ?? (data.findings || []).length}</div>
        <div class="lbl">Всего записей</div>
      </div>
      <div class="summary-tile high">
        <div class="num">${rc["высокий"] || 0}</div>
        <div class="lbl">Высокий риск</div>
      </div>
      <div class="summary-tile medium">
        <div class="num">${rc["средний"] || 0}</div>
        <div class="lbl">Средний риск</div>
      </div>
      <div class="summary-tile low">
        <div class="num">${rc["низкий"] || 0}</div>
        <div class="lbl">Низкий риск</div>
      </div>
      <div class="summary-tile">
        <div class="num">${summary.contradictions_count ?? summary.contradictions ?? 0}</div>
        <div class="lbl">Противоречия</div>
      </div>
      <div class="summary-tile">
        <div class="num">${summary.no_basis_count ?? summary.no_basis ?? 0}</div>
        <div class="lbl">Нет основания в базе</div>
      </div>
    `;

    renderFindingsTable();
  }

  function renderFindingsTable() {
    const data = state.currentCheckData;
    const tbody = $("findingsBody");
    const emptyMsg = $("emptyFindingsMsg");
    if (!data) return;

    const filtered = (data.findings || []).filter((f) => {
      if (state.riskFilter !== "all" && f.risk_level !== state.riskFilter) return false;
      if (state.typeFilter !== "all") {
        if (state.typeFilter === "contradiction") {
          if (!["internal_contradiction", "cross_contradiction"].includes(f.finding_type)) return false;
        } else if (f.finding_type !== state.typeFilter) {
          return false;
        }
      }
      return true;
    });

    if (!filtered.length) {
      tbody.innerHTML = "";
      emptyMsg.classList.remove("hidden");
      return;
    }
    emptyMsg.classList.add("hidden");

    tbody.innerHTML = filtered
      .map((f) => {
        const riskClass =
          f.risk_level === "высокий" ? "badge-high" : f.risk_level === "средний" ? "badge-medium" : "badge-low";
        const rowClass =
          f.decision === "accepted" ? "row-accepted" : f.decision === "rejected" ? "row-rejected" : "";

        // Колонка «Акт и статья»
        let actCell = "";
        if (f.finding_type === "no_basis") {
          actCell = `<span class="badge badge-info">В базе нет основания</span>`;
        } else if (f.finding_type === "internal_contradiction" || f.finding_type === "cross_contradiction") {
          const lbl = f.finding_type === "internal_contradiction" ? "Внутреннее противоречие" : "Междокументное противоречие";
          actCell = `<span class="badge badge-medium">${lbl}</span><div class="small" style="margin-top:4px;">${escapeHtml(f.article_num)}</div>`;
        } else if (f.article_id) {
          actCell = `
            <button type="button" class="article-link" data-article-id="${f.article_id}">
              ${escapeHtml(f.act_name)}<br/>Статья ${escapeHtml(f.article_num)}${f.clause_ref ? `, ${escapeHtml(f.clause_ref)}` : ""}
            </button>
          `;
        } else {
          actCell = `<strong>${escapeHtml(f.act_name)}</strong><div>Статья ${escapeHtml(f.article_num)}</div>`;
        }

        if (f.deferred_warning) {
          actCell += `<div><span class="badge badge-deferred" title="${escapeHtml(f.deferred_warning)}">⏳ Отложенные изменения</span></div>`;
        }

        // Колонка «Цитата»
        let quoteCell = "";
        if (f.quote) {
          const verBadge = f.quote_verified
            ? `<span class="badge badge-verified">✓ Подтверждено по базе</span>`
            : `<span class="badge badge-unverified">⚠ ${escapeHtml(f.verification_note || "не подтверждено, проверить юристу")}</span>`;
          quoteCell = `<div class="quote-box">«${escapeHtml(f.quote)}»</div>${verBadge}`;
        } else if (f.finding_type === "no_basis") {
          quoteCell = `<span class="muted small">Подходящая норма в загруженной базе отсутствует</span>`;
        } else {
          quoteCell = `<span class="muted small">—</span>`;
        }

        const revisionHtml = f.suggested_revision
          ? `<div class="revision-box"><strong>Предлагаемая редакция:</strong> ${escapeHtml(f.suggested_revision)}</div>`
          : "";

        return `
          <tr class="${rowClass}" data-finding-id="${f.id}">
            <td>
              <strong>${escapeHtml(f.doc_name)}</strong>
              <div class="small">${escapeHtml(f.doc_clause)}</div>
              ${f.doc_excerpt ? `<div class="doc-excerpt">${escapeHtml(f.doc_excerpt.slice(0, 220))}${f.doc_excerpt.length > 220 ? "…" : ""}</div>` : ""}
            </td>
            <td>${actCell}</td>
            <td>${quoteCell}</td>
            <td><span class="badge ${riskClass}">${escapeHtml(f.risk_level)}</span></td>
            <td>
              <div>${escapeHtml(f.explanation)}</div>
              ${revisionHtml}
            </td>
            <td>
              <div class="decision-btns">
                <button type="button" class="btn btn-sm btn-accept ${f.decision === "accepted" ? "active" : ""}" data-decision="accepted" data-id="${f.id}">
                  ✓ Принять
                </button>
                <button type="button" class="btn btn-sm btn-reject ${f.decision === "rejected" ? "active" : ""}" data-decision="rejected" data-id="${f.id}">
                  ✕ Отклонить
                </button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  // Делегирование кликов в таблице замечаний
  $("findingsBody").addEventListener("click", async (e) => {
    const artBtn = e.target.closest(".article-link");
    if (artBtn) {
      openArticleModal(artBtn.dataset.articleId);
      return;
    }
    const decBtn = e.target.closest("button[data-decision]");
    if (decBtn) {
      const id = Number(decBtn.dataset.id);
      const targetDecision = decBtn.dataset.decision;
      const finding = (state.currentCheckData?.findings || []).find((x) => x.id === id);
      const nextDecision = finding && finding.decision === targetDecision ? "pending" : targetDecision;
      try {
        const res = await fetch(`/api/findings/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ decision: nextDecision }),
        });
        if (!res.ok) throw new Error("Не удалось сохранить решение");
        if (finding) finding.decision = nextDecision;
        renderFindingsTable();
        showToast(
          nextDecision === "accepted"
            ? "Замечание принято"
            : nextDecision === "rejected"
            ? "Замечание отклонено (не войдёт в DOCX-отчёт)"
            : "Решение сброшено"
        );
      } catch (err) {
        showToast(err.message);
      }
    }
  });

  // Фильтры
  $("riskFilters").addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    state.riskFilter = chip.dataset.risk;
    document.querySelectorAll("#riskFilters .chip").forEach((c) => c.classList.toggle("active", c === chip));
    renderFindingsTable();
  });

  $("typeFilters").addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    state.typeFilter = chip.dataset.type;
    document.querySelectorAll("#typeFilters .chip").forEach((c) => c.classList.toggle("active", c === chip));
    renderFindingsTable();
  });

  // Модалка «Что отправлено в ИИ»
  $("btnShowSentMasked").addEventListener("click", () => {
    const data = state.currentCheckData;
    if (!data) return;
    const docs = data.masked_preview || [];
    $("maskedModalBody").innerHTML = docs.length
      ? docs
          .map(
            (d) => `
            <div style="margin-bottom: 14px;">
              <strong>${escapeHtml(d.doc_name)}</strong>
              <div class="pii-doc-pre" style="margin-top:6px;">${highlightPiiTokens(d.masked_text)}</div>
            </div>
          `
          )
          .join("")
      : `<p class="muted">Нет сохранённого предпросмотра.</p>`;
    $("maskedModal").classList.remove("hidden");
  });

  function closeMaskedModal() {
    $("maskedModal").classList.add("hidden");
  }
  $("btnCloseMaskedModal").addEventListener("click", closeMaskedModal);
  $("btnCloseMaskedModalFooter").addEventListener("click", closeMaskedModal);
  $("maskedModalBackdrop").addEventListener("click", closeMaskedModal);

  // -------------------- История проверок --------------------
  async function loadHistory() {
    try {
      const res = await fetch("/api/checks?limit=15");
      const items = await res.json();
      const container = $("historyList");
      if (!items.length) {
        container.innerHTML = `<p class="muted small">Пока нет выполненных проверок.</p>`;
        return;
      }
      container.innerHTML = items
        .map((it) => {
          const stMap = { completed: "Завершена", running: "В работе", pending: "Ожидание", failed: "Ошибка" };
          const total = it.summary?.total_findings ?? "";
          return `
            <div class="history-item ${it.id === state.currentCheckId ? "active" : ""}" data-check-id="${it.id}">
              <div class="history-title">${escapeHtml(it.title)}</div>
              <div class="history-meta">
                <span>${stMap[it.status] || it.status}${total !== "" ? ` · замечаний: ${total}` : ""}</span>
                <span>#${it.id}</span>
              </div>
            </div>
          `;
        })
        .join("");
    } catch (err) {
      console.error(err);
    }
  }

  $("historyList").addEventListener("click", async (e) => {
    const item = e.target.closest(".history-item");
    if (!item) return;
    const id = Number(item.dataset.checkId);
    const res = await fetch(`/api/checks/${id}`);
    if (!res.ok) return;
    const data = await res.json();
    if (data.status === "completed") {
      $("progressSection").classList.add("hidden");
      renderCheckResults(data);
    } else if (data.status === "running" || data.status === "pending") {
      startPolling(id);
    } else {
      showToast(`Проверка #${id} завершилась с ошибкой: ${data.error_message}`);
    }
    loadHistory();
  });

  $("btnRefreshHistory").addEventListener("click", loadHistory);

  // -------------------- Модалка полного текста статьи --------------------
  async function openArticleModal(articleId) {
    try {
      const res = await fetch(`/api/articles/${articleId}`);
      if (!res.ok) throw new Error("Не удалось загрузить статью");
      const art = await res.json();

      $("modalActName").textContent = art.act_title || art.act_short_name || "";
      $("modalArticleTitle").textContent = `Статья ${art.article_num}. ${art.article_title || ""}`;
      const pathParts = [art.section, art.chapter].filter(Boolean);
      $("modalArticlePath").textContent = pathParts.join(" → ");

      const warnEl = $("modalDeferredWarning");
      if (art.has_deferred_changes && art.deferred_warning) {
        warnEl.textContent = `⏳ Внимание: ${art.deferred_warning}`;
        warnEl.classList.remove("hidden");
      } else {
        warnEl.classList.add("hidden");
      }

      $("modalExcludedBanner").classList.toggle("hidden", !art.is_excluded);
      $("modalArticleText").textContent = art.full_text || "(Текст статьи отсутствует)";

      const notesSec = $("modalNotesSection");
      if (art.notes_history && art.notes_history.trim()) {
        $("modalNotesText").textContent = art.notes_history;
        notesSec.open = false;
        notesSec.classList.remove("hidden");
      } else {
        notesSec.classList.add("hidden");
      }

      $("modalPages").textContent = `Страницы в PDF: ${art.page_start}–${art.page_end}`;
      $("articleModal").classList.remove("hidden");
    } catch (err) {
      showToast(err.message);
    }
  }

  function closeArticleModal() {
    $("articleModal").classList.add("hidden");
  }
  $("btnCloseModal").addEventListener("click", closeArticleModal);
  $("btnCloseModalFooter").addEventListener("click", closeArticleModal);
  $("modalBackdrop").addEventListener("click", closeArticleModal);

  // -------------------- Вкладка «База законов» --------------------
  async function loadActs() {
    try {
      const res = await fetch("/api/acts");
      const acts = await res.json();
      const container = $("actsList");
      if (!acts.length) {
        container.innerHTML = `<p class="muted">База законов пуста.</p>`;
        return;
      }
      const typeLabels = { law: "Закон / Кодекс", order: "Приказ / НПА", regulation: "Регламент" };
      container.innerHTML = acts
        .map(
          (a) => `
          <div class="act-card ${a.id === state.selectedActId ? "active" : ""}" data-act-id="${a.id}" data-act-title="${escapeHtml(a.title)}">
            <span class="badge badge-info">${typeLabels[a.doc_type] || a.doc_type}</span>
            <h3 style="margin-top:6px;">${escapeHtml(a.short_name || a.title)}</h3>
            <div class="muted small">${escapeHtml(a.source_filename)}</div>
            <div class="act-stats">
              <span>Статей: <strong>${a.articles_count}</strong></span>
              <span>Пунктов: <strong>${a.clauses_count}</strong></span>
              <span>Стр.: <strong>${a.total_pages}</strong></span>
              ${a.deferred_count ? `<span style="color:var(--warning);">⏳ Отлож.: <strong>${a.deferred_count}</strong></span>` : ""}
            </div>
          </div>
        `
        )
        .join("");
    } catch (err) {
      showToast("Ошибка загрузки базы законов");
    }
  }

  $("actsList").addEventListener("click", (e) => {
    const card = e.target.closest(".act-card");
    if (!card) return;
    state.selectedActId = Number(card.dataset.actId);
    $("selectedActTitle").textContent = card.dataset.actTitle;
    $("articleSearchInput").value = "";
    document.querySelectorAll(".act-card").forEach((c) => c.classList.toggle("active", c === card));
    loadActArticles(state.selectedActId, "");
  });

  async function loadActArticles(actId, q) {
    const url = q ? `/api/acts/${actId}/articles?q=${encodeURIComponent(q)}` : `/api/acts/${actId}/articles`;
    const res = await fetch(url);
    const rows = await res.json();
    $("actArticlesCard").classList.remove("hidden");
    $("selectedActMeta").textContent = `Найдено статей: ${rows.length}`;
    const list = $("articlesList");
    if (!rows.length) {
      list.innerHTML = `<div class="empty-state">Статьи не найдены.</div>`;
      return;
    }
    list.innerHTML = rows
      .map(
        (r) => `
        <div class="article-row" data-article-id="${r.id}">
          <div>
            <strong>Статья ${escapeHtml(r.article_num)}.</strong> ${escapeHtml(r.article_title)}
            <div class="muted small">${escapeHtml([r.section, r.chapter].filter(Boolean).join(" → "))} · стр. ${r.page_start}</div>
          </div>
          <div class="row-gap">
            ${r.has_deferred_changes ? `<span class="badge badge-deferred">⏳ Отлож.</span>` : ""}
            ${r.is_excluded ? `<span class="badge badge-unverified">Исключена</span>` : ""}
          </div>
        </div>
      `
      )
      .join("");
  }

  $("articlesList").addEventListener("click", (e) => {
    const row = e.target.closest(".article-row");
    if (row) openArticleModal(row.dataset.articleId);
  });

  $("btnArticleSearch").addEventListener("click", () => {
    if (state.selectedActId) loadActArticles(state.selectedActId, $("articleSearchInput").value.trim());
  });
  $("articleSearchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && state.selectedActId) {
      e.preventDefault();
      loadActArticles(state.selectedActId, $("articleSearchInput").value.trim());
    }
  });
  $("btnReloadActs").addEventListener("click", loadActs);

  // Загрузка нового PDF / DOCX в базу законов
  $("uploadActForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileEl = $("actFileInput");
    if (!fileEl.files || !fileEl.files.length) return;
    const fd = new FormData();
    fd.append("file", fileEl.files[0]);
    fd.append("doc_type", $("actDocType").value);

    const btn = $("btnUploadAct");
    const statusEl = $("uploadActStatus");
    btn.disabled = true;
    btn.textContent = "Разбор и индексация...";
    statusEl.classList.add("hidden");
    statusEl.classList.remove("error");

    try {
      const res = await fetch("/api/acts/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка загрузки акта");
      statusEl.textContent = `Акт «${data.short_name}» добавлен: статей ${data.articles_count}, пунктов ${data.clauses_count}, проиндексировано ${data.newly_indexed_clauses}.`;
      statusEl.classList.remove("hidden");
      fileEl.value = "";
      loadActs();
      loadHealth();
    } catch (err) {
      statusEl.textContent = err.message;
      statusEl.classList.add("error");
      statusEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Загрузить и проиндексировать";
    }
  });

  // Закрытие модалок по Escape
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeArticleModal();
      closeMaskedModal();
    }
  });

  // Инициализация
  loadHealth();
  loadHistory();
})();
