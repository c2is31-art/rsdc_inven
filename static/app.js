/* 러셀대치 현장 모바일 SPA (rsdc_inven) - 무깜빡임 상태 관리 · 자동 임시저장 · 캔버스 리사이징 */
(() => {
  "use strict";

  const AUTH_STORAGE_KEY = "rsdc_auth_v1";
  const PWA_DISMISS_KEY = "rsdc_pwa_dismissed";
  const GENERIC_NAMES = new Set(["마감조교", "현장조교", "현장신고", "현장담당", "조교", "직원", "qr현장신고", "관리자"]);
  const REASON_TAGS = ["행사 대량 사용", "타 층 이동", "파손/폐기"];
  const FLOOR_TILES = ["2F", "3F", "4F", "5F", "6F", "7F", "별관"];
  const SPACE_TILES = ["남자화장실", "여자화장실", "바자관", "강의실", "로비·복도", "제빙기·복합기·비데"];
  const URG_LIST = [
    "P0 (즉시·2시간 내)",
    "P1 (당일·24시간 내)",
    "P2 (3일 이내)",
    "P3 (7일 이내)",
  ];

  const state = {
    tab: "audit",
    faultSub: "new",
    today: "",
    authenticated: false,
    authToken: "",
    userName: "",
    authModalNameOnly: false,
    auditItems: [],
    submittedFloors: {},
    activeAuditFloor: "2F",
    draftValues: {}, // key -> { boxes, pieces, confirmed, reasonTag }
    stockItems: [],
    activeStockFloor: "전체",
    tickets: [],
    selectedFloorTile: "7F",
    selectedSpaceTile: "남자화장실",
    selectedUrgency: "P1 (당일·24시간 내)",
    faultPhotos: [], // { name, blob, dataUrl }
    currentStockAlert: null,
    deferredInstallPrompt: null,
    pendingProtectedTab: null,
  };

  // ---------------------------------------------------------------------------
  // Utilities
  // ---------------------------------------------------------------------------
  function isValidRealName(name) {
    const clean = String(name || "").trim();
    return clean.length >= 2 && !GENERIC_NAMES.has(clean.toLowerCase());
  }

  function $(id) {
    return document.getElementById(id);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  let toastTimer = null;
  function showToast(msg, duration = 3000) {
    const el = $("toastBar");
    el.textContent = msg;
    el.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), duration);
  }

  function getDraftKey() {
    const d = state.today || new Date().toISOString().slice(0, 10);
    return `rsdc_closing_draft_${d}`;
  }

  function loadStoredAuth() {
    try {
      const raw = localStorage.getItem(AUTH_STORAGE_KEY);
      if (!raw) return null;
      const obj = JSON.parse(raw);
      if (!obj || !obj.token || (obj.expiresAt && Date.now() > obj.expiresAt)) {
        localStorage.removeItem(AUTH_STORAGE_KEY);
        return null;
      }
      return obj;
    } catch {
      return null;
    }
  }

  function saveStoredAuth(token, userName, ttlDays = 30) {
    const expiresAt = Date.now() + ttlDays * 24 * 60 * 60 * 1000;
    localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ token, userName, expiresAt }));
  }

  function composeTotal(item, val) {
    const pq = Math.max(1, Number(item.박스당_입수량) || 1);
    const b = Math.max(0, Number(val.boxes) || 0);
    const p = Math.max(0, Number(val.pieces) || 0);
    if (item.실사_입력단위 === "박스 전용") return b * pq;
    if (item.실사_입력단위 === "낱개 전용") return p;
    return b * pq + p;
  }

  // ---------------------------------------------------------------------------
  // Draft Auto-Save (localStorage)
  // ---------------------------------------------------------------------------
  function saveDraft() {
    try {
      const payload = {
        today: state.today,
        activeAuditFloor: state.activeAuditFloor,
        auditorName: $("auditorNameInput").value || state.userName,
        draftValues: state.draftValues,
        savedAt: Date.now(),
      };
      localStorage.setItem(getDraftKey(), JSON.stringify(payload));
      const b = $("auditDraftBadge");
      if (b) b.textContent = "임시저장 완료 ✓";
    } catch {
      // ignore storage quota errors
    }
  }

  function restoreDraftIfPresent() {
    try {
      const raw = localStorage.getItem(getDraftKey());
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.draftValues) return false;
      let restoredCount = 0;
      for (const item of state.auditItems) {
        const d = parsed.draftValues[item.key];
        if (d) {
          state.draftValues[item.key] = {
            boxes: Math.max(0, Number(d.boxes) || 0),
            pieces: Math.max(0, Number(d.pieces) || 0),
            confirmed: Boolean(d.confirmed),
            reasonTag: String(d.reasonTag || ""),
          };
          restoredCount += 1;
        }
      }
      if (parsed.activeAuditFloor) state.activeAuditFloor = parsed.activeAuditFloor;
      if (parsed.auditorName) $("auditorNameInput").value = parsed.auditorName;
      return restoredCount > 0;
    } catch {
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // API Calls
  // ---------------------------------------------------------------------------
  async function apiFetch(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.authToken) headers["X-RSDC-Auth"] = state.authToken;
    const resp = await fetch(url, Object.assign({}, options, { headers }));
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        detail = j.detail || j.message || detail;
      } catch {
        // ignore
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  async function loadBootstrap(urlToken = "") {
    const query = urlToken ? `?token=${encodeURIComponent(urlToken)}` : "";
    const data = await apiFetch(`/api/bootstrap${query}`);
    state.today = data.today;
    state.authenticated = Boolean(data.authenticated);
    state.auditItems = data.audit_items || [];
    state.submittedFloors = data.submitted_floors || {};
    state.stockItems = data.stock_items || [];
    state.tickets = data.tickets || [];
    state.qrZones = data.qr_zones || {};
    if ($("appVersionBadge") && data.app_version) {
      $("appVersionBadge").textContent = `${data.app_version} · ${data.app_updated_at || ""}`.trim();
    }

    for (const item of state.auditItems) {
      if (!state.draftValues[item.key]) {
        state.draftValues[item.key] = {
          boxes: Number(item.초기_박스) || 0,
          pieces: Number(item.초기_낱개) || 0,
          confirmed: Boolean(item.기제출여부),
          reasonTag: String(item.기제출사유 || "").replace("현장정수실사 | 급감사유:", ""),
        };
      }
    }

    const hadDraft = restoreDraftIfPresent();
    updateAuthHeaderUI();
    renderAll();

    if (hadDraft && state.authenticated) {
      showToast("이전 작성 중인 실사 내역을 불러왔습니다", 3500);
    }
  }

  function updateAuthHeaderUI() {
    const pill = $("btnAuthStatus");
    const real = isValidRealName(state.userName) ? state.userName.trim() : "";
    if (state.authenticated) {
      pill.textContent = real ? `✓ ${real} (변경)` : "실명 등록";
      pill.classList.add("ok");
    } else {
      pill.textContent = "조교 인증";
      pill.classList.remove("ok");
    }
    if (real) {
      if (!isValidRealName($("auditorNameInput").value)) $("auditorNameInput").value = real;
      if ($("buyRequesterInput") && !isValidRealName($("buyRequesterInput").value)) $("buyRequesterInput").value = real;
      if ($("faultReporter") && !isValidRealName($("faultReporter").value)) $("faultReporter").value = real;
    }
  }

  // ---------------------------------------------------------------------------
  // Navigation
  // ---------------------------------------------------------------------------
  function switchTab(tabName) {
    if ((tabName === "audit" || tabName === "purchase" || tabName === "stock") && !state.authenticated) {
      state.pendingProtectedTab = tabName;
      openAuthModal();
      return;
    }
    state.tab = tabName;
    document.querySelectorAll(".tab-panel").forEach((el) => el.classList.add("hidden"));
    $(`tab-${tabName}`).classList.remove("hidden");

    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });

    const submitBar = $("stickyAuditSubmitBar");
    submitBar.classList.toggle("hidden", tabName !== "audit" || !state.authenticated);
  }

  // ---------------------------------------------------------------------------
  // TAB 1: 마감실사 Render & Instant Touch Updates (0ms flicker-free)
  // ---------------------------------------------------------------------------
  function computeAuditStats() {
    const byFloor = {};
    const floors = ["2F", "6F", "7F", "바자관"];
    floors.forEach((f) => (byFloor[f] = { total: 0, confirmed: 0 }));

    let totalAll = 0;
    let confAll = 0;
    for (const it of state.auditItems) {
      const fl = it.floor;
      if (!byFloor[fl]) byFloor[fl] = { total: 0, confirmed: 0 };
      byFloor[fl].total += 1;
      totalAll += 1;
      const v = state.draftValues[it.key];
      if (v && v.confirmed) {
        byFloor[fl].confirmed += 1;
        confAll += 1;
      }
    }
    return { byFloor, totalAll, confAll };
  }

  function updateAuditProgressUI() {
    const { byFloor, totalAll, confAll } = computeAuditStats();
    $("auditProgressText").textContent = `전체 진행률: ${confAll} / ${totalAll} 품목 확인 완료`;
    const pct = totalAll > 0 ? Math.round((confAll / totalAll) * 100) : 0;
    const fill = $("auditProgressFill");
    fill.style.width = `${pct}%`;
    fill.classList.toggle("done", totalAll > 0 && confAll === totalAll);

    const chipsEl = $("auditFloorChips");
    chipsEl.innerHTML = "";
    ["2F", "6F", "7F", "바자관"].forEach((fl) => {
      const st = byFloor[fl] || { total: 0, confirmed: 0 };
      const done = st.total > 0 && st.confirmed === st.total;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `floor-chip ${state.activeAuditFloor === fl ? "active" : ""} ${done ? "complete" : ""}`;
      btn.dataset.floor = fl;
      btn.textContent = done ? `${fl} ✅` : `${fl} ${st.confirmed}/${st.total}`;
      btn.addEventListener("click", () => {
        state.activeAuditFloor = fl;
        saveDraft();
        renderAuditSection();
      });
      chipsEl.appendChild(btn);
    });

    const subInfo = state.submittedFloors[state.activeAuditFloor];
    const banner = $("auditSubmittedBanner");
    if (subInfo && subInfo.submitted) {
      banner.textContent = `[오늘 마감실사 완료 · 수정 재제출 가능] ${state.activeAuditFloor} (${subInfo.time} · ${subInfo.auditor})`;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  }

  function renderAuditSection() {
    updateAuditProgressUI();
    const listEl = $("auditList");
    if (!state.authenticated) {
      listEl.innerHTML = `<div class="card" style="text-align:center;padding:24px;">
        <p style="font-weight:800;margin:0 0 10px;">🔐 조교 인증 후 일일마감실사를 진행할 수 있습니다.</p>
        <button type="button" class="btn-primary" onclick="document.getElementById('btnAuthStatus').click()">조교 PIN 인증하기</button>
      </div>`;
      return;
    }

    const items = state.auditItems.filter((it) => it.floor === state.activeAuditFloor);
    if (!items.length) {
      listEl.innerHTML = `<div class="card">선택된 층(${esc(state.activeAuditFloor)})에 지정된 마감실사 품목이 없습니다.</div>`;
      return;
    }

    listEl.innerHTML = items.map((it) => buildAuditCardHTML(it)).join("");
    listEl.querySelectorAll(".audit-card").forEach((card) => {
      const key = card.dataset.key;
      const item = state.auditItems.find((x) => x.key === key);
      if (!item) return;

      card.querySelectorAll(".btn-step").forEach((btn) => {
        btn.addEventListener("click", () => {
          const field = btn.dataset.field;
          const delta = Number(btn.dataset.delta);
          const v = state.draftValues[key];
          v[field] = Math.max(0, (Number(v[field]) || 0) + delta);
          v.confirmed = true;
          saveDraft();
          refreshAuditCardDOM(card, item);
          updateAuditProgressUI();
        });
      });

      const unchgBtn = card.querySelector(".btn-unchanged");
      if (unchgBtn) {
        unchgBtn.addEventListener("click", () => {
          const v = state.draftValues[key];
          const pq = Math.max(1, Number(item.박스당_입수량) || 1);
          const prev = Math.max(0, Number(item.전일마감수량) || 0);
          if (item.실사_입력단위 === "박스 전용") {
            v.boxes = Math.floor(prev / pq);
            v.pieces = 0;
          } else if (item.실사_입력단위 === "낱개 전용") {
            v.boxes = 0;
            v.pieces = prev;
          } else {
            v.boxes = Math.floor(prev / pq);
            v.pieces = prev % pq;
          }
          v.confirmed = true;
          v.reasonTag = "";
          saveDraft();
          refreshAuditCardDOM(card, item);
          updateAuditProgressUI();
        });
      }

      card.querySelectorAll(".reason-tag").forEach((tBtn) => {
        tBtn.addEventListener("click", () => {
          const v = state.draftValues[key];
          const tag = tBtn.dataset.tag;
          v.reasonTag = v.reasonTag === tag ? "" : tag;
          saveDraft();
          refreshAuditCardDOM(card, item);
        });
      });
    });
  }

  function getCardComputedState(it, v) {
    const curTot = composeTotal(it, v);
    const prevTot = Math.max(0, Number(it.전일마감수량) || 0);
    const inQty = Math.max(0, Number(it.금일입고량) || 0);
    const used = prevTot + inQty - curTot;
    const isModified = curTot !== prevTot;
    const isSharpDrop = prevTot > 0 && used >= Math.max(5, Math.floor(prevTot * 0.45));
    const isLow = curTot < (Number(it.안전재고_기준) || 0);
    return { curTot, prevTot, inQty, used, isModified, isSharpDrop, isLow };
  }

  function refreshAuditCardDOM(card, it) {
    const v = state.draftValues[it.key];
    const calc = getCardComputedState(it, v);
    card.className = `audit-card ${calc.isModified ? "modified" : ""} ${v.confirmed ? "confirmed" : ""}`;

    const bSpan = card.querySelector("[data-qty='boxes']");
    if (bSpan) bSpan.textContent = String(v.boxes);
    const pSpan = card.querySelector("[data-qty='pieces']");
    if (pSpan) pSpan.textContent = String(v.pieces);

    const meta = card.querySelector(".audit-meta-line");
    if (meta) {
      meta.innerHTML = buildAuditMetaInner(it, calc);
    }

    const ub = card.querySelector(".btn-unchanged");
    if (ub) {
      ub.classList.toggle("active", Boolean(v.confirmed));
      ub.textContent = v.confirmed ? "확인됨 ✓" : "변동 없음 ✓";
    }

    const dropEl = card.querySelector(".drop-reason-box");
    if (dropEl) {
      dropEl.classList.toggle("hidden", !calc.isSharpDrop);
      dropEl.querySelectorAll(".reason-tag").forEach((tb) => {
        tb.classList.toggle("selected", v.reasonTag === tb.dataset.tag);
      });
    }
  }

  function buildAuditMetaInner(it, calc) {
    const u = esc(it.낱개_단위명 || "개");
    const usedTxt = calc.used > 0 ? `금일 사용 <span class="used-hi">${calc.used}${u}</span>` : `사용 ${calc.used}${u}`;
    const lowTxt = calc.isLow ? ` · <span class="low-hi">안전재고 미만</span>` : "";
    return `총 <b>${calc.curTot}${u}</b> (전일 ${calc.prevTot}${u}) · ${usedTxt}${lowTxt}`;
  }

  function buildAuditCardHTML(it) {
    const v = state.draftValues[it.key];
    const calc = getCardComputedState(it, v);
    const mode = it.실사_입력단위;
    const boxU = esc(it.박스_단위명 || "박스");
    const pieceU = esc(it.낱개_단위명 || "개");
    const pq = Math.max(1, Number(it.박스당_입수량) || 1);

    let steppersHtml = "";
    if (mode === "박스 전용") {
      steppersHtml = `
        <div class="stepper-group">
          <span class="stepper-label">${boxU}</span>
          <button type="button" class="btn-step minus" data-field="boxes" data-delta="-1" aria-label="박스 감소">−</button>
          <span class="qty-box" data-qty="boxes">${v.boxes}</span>
          <button type="button" class="btn-step" data-field="boxes" data-delta="1" aria-label="박스 증가">+</button>
          <span class="unit-suffix">${boxU} (${pq}${pieceU})</span>
        </div>`;
    } else if (mode === "낱개 전용") {
      steppersHtml = `
        <div class="stepper-group">
          <span class="stepper-label">수량</span>
          <button type="button" class="btn-step minus" data-field="pieces" data-delta="-1" aria-label="낱개 감소">−</button>
          <span class="qty-box" data-qty="pieces">${v.pieces}</span>
          <button type="button" class="btn-step" data-field="pieces" data-delta="1" aria-label="낱개 증가">+</button>
          <span class="unit-suffix">${pieceU}</span>
        </div>`;
    } else {
      steppersHtml = `
        <div class="stepper-group">
          <span class="stepper-label">${boxU}</span>
          <button type="button" class="btn-step minus" data-field="boxes" data-delta="-1" aria-label="박스 감소">−</button>
          <span class="qty-box" data-qty="boxes">${v.boxes}</span>
          <button type="button" class="btn-step" data-field="boxes" data-delta="1" aria-label="박스 증가">+</button>
        </div>
        <div class="stepper-group">
          <span class="stepper-label">${pieceU}</span>
          <button type="button" class="btn-step minus" data-field="pieces" data-delta="-1" aria-label="낱개 감소">−</button>
          <span class="qty-box" data-qty="pieces">${v.pieces}</span>
          <button type="button" class="btn-step" data-field="pieces" data-delta="1" aria-label="낱개 증가">+</button>
        </div>`;
    }

    const tagsHtml = REASON_TAGS.map(
      (t) => `<button type="button" class="reason-tag ${v.reasonTag === t ? "selected" : ""}" data-tag="${esc(t)}">${esc(t)}</button>`
    ).join("");

    return `
      <div class="audit-card ${calc.isModified ? "modified" : ""} ${v.confirmed ? "confirmed" : ""}" data-key="${esc(it.key)}">
        <div class="audit-card-top">
          <div class="audit-title-group">
            <div class="audit-item-name">${esc(it.품목명)}</div>
            <div class="audit-meta-line">${buildAuditMetaInner(it, calc)}</div>
          </div>
          <button type="button" class="btn-unchanged ${v.confirmed ? "active" : ""}">${v.confirmed ? "확인됨 ✓" : "변동 없음 ✓"}</button>
        </div>
        <div class="audit-controls-row">${steppersHtml}</div>
        <div class="drop-reason-box ${calc.isSharpDrop ? "" : "hidden"}">
          <div class="drop-reason-title">⚠️ 전일 대비 급감 감지 — 사유 태그 선택</div>
          <div class="tag-row">${tagsHtml}</div>
        </div>
      </div>`;
  }

  async function executeAuditSubmit(confirmAllUnconfirmed = false) {
    const auditor = $("auditorNameInput").value.trim() || state.userName;
    if (!isValidRealName(auditor)) {
      showToast("⚠️ 실사자 실명(2자 이상)을 입력해 주세요.", 3500);
      $("auditorNameInput").focus();
      return;
    }

    const floorItems = state.auditItems.filter((it) => it.floor === state.activeAuditFloor);
    const unconfirmed = floorItems.filter((it) => !state.draftValues[it.key]?.confirmed);

    if (unconfirmed.length > 0 && !confirmAllUnconfirmed) {
      $("unconfirmedMsg").textContent = `아직 확인하지 않은 품목이 ${unconfirmed.length}개 있습니다. 전일 수량 그대로 제출할까요?`;
      $("unconfirmedModal").classList.remove("hidden");
      return;
    }

    const entries = state.auditItems.map((it) => {
      const v = state.draftValues[it.key] || { boxes: 0, pieces: 0, confirmed: true, reasonTag: "" };
      v.confirmed = true;
      return {
        floor: it.floor,
        품목ID: it.품목ID,
        품목명: it.품목명,
        실사_입력단위: it.실사_입력단위,
        박스당_입수량: it.박스당_입수량,
        박스_단위명: it.박스_단위명,
        낱개_단위명: it.낱개_단위명,
        금일마감_박스: v.boxes,
        금일마감_낱개: v.pieces,
        전일마감수량: it.전일마감수량,
        금일입고량: it.금일입고량,
        안전재고_기준: it.안전재고_기준,
        급감_사유: v.reasonTag || "",
      };
    });

    const btn = $("btnAuditSubmit");
    btn.disabled = true;
    btn.textContent = "제출 중...";
    try {
      const auditor = $("auditorNameInput").value.trim() || state.userName;
      const res = await apiFetch("/api/audit/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          auditor_name: auditor,
          target_floors: ["2F", "6F", "7F", "바자관"],
          entries,
        }),
      });
      saveDraft();
      showToast(`✅ ${res.message}`, 4000);
      await loadBootstrap();
    } catch (err) {
      showToast(`❌ 제출 실패: ${err.message}`, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "✅ 금일 마감실사 제출 및 두레이 전송";
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 2: 구매요청 (AI 링크·캡처 파싱 + 보유재고/보관장소 경고)
  // ---------------------------------------------------------------------------
  function applyStockMatchUI(data) {
    const alertCard = $("buyStockAlert");
    const alertDetail = $("buyStockAlertDetail");
    const zeroNote = $("buyZeroStockNote");
    const chk = $("buyOverrideChk");

    if (data && data.in_stock_alert) {
      const hit = data.in_stock_alert;
      state.currentStockAlert = hit;
      alertDetail.textContent = `${hit.품목명}: ${hit.포맷수량} | 보관장소: ${hit.보관장소}`;
      alertCard.classList.remove("hidden");
      zeroNote.classList.add("hidden");
      chk.checked = false;
      $("btnBuySubmit").disabled = true;
    } else if (data && data.matches && data.matches.length > 0) {
      const hit = data.matches[0];
      state.currentStockAlert = null;
      alertCard.classList.add("hidden");
      zeroNote.textContent = `ℹ️ 마스터 품목(${hit.품목명}) 현재 재고: 0 · 보관위치: ${hit.보관장소} — 바로 구매요청 가능합니다.`;
      zeroNote.classList.remove("hidden");
      $("btnBuySubmit").disabled = false;
    } else {
      state.currentStockAlert = null;
      alertCard.classList.add("hidden");
      zeroNote.classList.add("hidden");
      $("btnBuySubmit").disabled = false;
    }
  }

  let matchDebounce = null;
  function scheduleStockMatchLookup(queryText) {
    if (matchDebounce) clearTimeout(matchDebounce);
    const q = (queryText || "").trim();
    if (!q) {
      applyStockMatchUI(null);
      return;
    }
    matchDebounce = setTimeout(async () => {
      try {
        const res = await apiFetch(`/api/stock/match?q=${encodeURIComponent(q)}`);
        applyStockMatchUI(res);
      } catch {
        // ignore transient lookup error
      }
    }, 200);
  }

  async function handleParseProduct() {
    const url = $("buyUrl").value.trim();
    const imgFile = $("buyImageInput").files[0] || null;
    const hint = $("buyItemName").value.trim();
    if (!url && !imgFile && !hint) {
      showToast("상품 링크 또는 캡처 이미지를 입력해 주세요.");
      return;
    }

    const btn = $("btnParseProduct");
    btn.disabled = true;
    btn.textContent = "분석 중...";
    try {
      const fd = new FormData();
      fd.append("url", url);
      fd.append("hint_text", hint);
      if (imgFile) {
        const compressed = await compressImageToBlob(imgFile);
        fd.append("image", compressed, imgFile.name || "capture.jpg");
      }
      const res = await apiFetch("/api/parse-product", { method: "POST", body: fd });
      if (res.item_name) $("buyItemName").value = res.item_name;
      if (res.spec) $("buySpec").value = res.spec;
      if (res.est_price) $("buyPrice").value = String(res.est_price);
      if (res.est_qty) $("buyQty").value = String(res.est_qty);
      $("parseStatusNote").textContent = `분석 완료 (${res.engine || "AI 파서"})${res.raw_title ? ` · ${res.raw_title}` : ""}`;
      applyStockMatchUI(res);
      showToast("✨ 상품 정보 및 실시간 재고 확인 완료");
    } catch (err) {
      showToast(`❌ 자동 불러오기 실패: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ 링크·이미지 자동 불러오기";
    }
  }

  async function handlePurchaseSubmit() {
    const itemName = $("buyItemName").value.trim();
    if (!itemName) {
      showToast("품목명을 입력해 주세요.");
      return;
    }
    if (state.currentStockAlert && !$("buyOverrideChk").checked) {
      showToast("⚠️ 기존 보유 재고 확인 체크 후 요청해 주세요.");
      return;
    }
    const requester = ($("buyRequesterInput")?.value || state.userName || "").trim();
    if (!isValidRealName(requester)) {
      showToast("⚠️ 요청자 실명(2자 이상)을 입력해 주세요.", 3500);
      if ($("buyRequesterInput")) $("buyRequesterInput").focus();
      return;
    }
    const btn = $("btnBuySubmit");
    btn.disabled = true;
    btn.textContent = "등록 중...";
    try {
      const res = await apiFetch("/api/purchase/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          requester,
          floor: $("buyFloor").value,
          item_name: itemName,
          spec: $("buySpec").value.trim(),
          qty: Math.max(1, Number($("buyQty").value) || 1),
          est_price: Math.max(0, Number($("buyPrice").value) || 0),
          urgency: $("buyUrgency").value,
          reason: $("buyReason").value.trim(),
          product_url: $("buyUrl").value.trim(),
          override_confirmed: Boolean($("buyOverrideChk").checked),
        }),
      });
      showToast(`✅ ${res.message}`, 4000);
      $("buyUrl").value = "";
      $("buyImageInput").value = "";
      $("buyItemName").value = "";
      $("buySpec").value = "";
      $("buyPrice").value = "0";
      $("buyReason").value = "";
      $("parseStatusNote").textContent = "";
      applyStockMatchUI(null);
      await loadBootstrap();
    } catch (err) {
      showToast(`❌ ${err.message}`, 4000);
      btn.disabled = false;
    } finally {
      btn.textContent = "🛒 구매요청 등록";
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 3: 고장신고 (2단계 타일 + 캔버스 리사이징 + 타임라인)
  // ---------------------------------------------------------------------------
  function compressImageToBlob(file, maxDim = 1200, quality = 0.75) {
    return new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = (e) => {
        const img = new Image();
        img.onload = () => {
          let w = img.width;
          let h = img.height;
          if (w > maxDim || h > maxDim) {
            if (w >= h) {
              h = Math.round((h * maxDim) / w);
              w = maxDim;
            } else {
              w = Math.round((w * maxDim) / h);
              h = maxDim;
            }
          }
          const canvas = document.createElement("canvas");
          canvas.width = w;
          canvas.height = h;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0, w, h);
          canvas.toBlob(
            (blob) => resolve(blob || file),
            "image/jpeg",
            quality
          );
        };
        img.onerror = () => resolve(file);
        img.src = e.target.result;
      };
      reader.onerror = () => resolve(file);
      reader.readAsDataURL(file);
    });
  }

  function renderFaultTiles() {
    const flGrid = $("faultFloorTiles");
    flGrid.innerHTML = FLOOR_TILES.map(
      (f) => `<button type="button" class="tile-btn ${state.selectedFloorTile === f ? "active" : ""}" data-floor="${f}">${f}</button>`
    ).join("");
    flGrid.querySelectorAll(".tile-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.selectedFloorTile = b.dataset.floor;
        renderFaultTiles();
      });
    });

    const spGrid = $("faultSpaceTiles");
    spGrid.innerHTML = SPACE_TILES.map(
      (s) => `<button type="button" class="tile-btn ${state.selectedSpaceTile === s ? "active" : ""}" data-space="${esc(s)}">${esc(s)}</button>`
    ).join("");
    spGrid.querySelectorAll(".tile-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.selectedSpaceTile = b.dataset.space;
        renderFaultTiles();
      });
    });

    const ugGrid = $("faultUrgTiles");
    ugGrid.innerHTML = URG_LIST.map((u) => {
      const isP0 = u.startsWith("P0");
      return `<button type="button" class="tile-btn ${isP0 ? "urg-p0" : ""} ${state.selectedUrgency === u ? "active" : ""}" data-urg="${esc(u)}">${esc(u)}</button>`;
    }).join("");
    ugGrid.querySelectorAll(".tile-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.selectedUrgency = b.dataset.urg;
        renderFaultTiles();
      });
    });
  }

  function renderFaultPhotoPreviews() {
    const box = $("faultPhotoPreview");
    box.innerHTML = state.faultPhotos
      .map(
        (p, idx) => `
      <div class="photo-thumb-wrap">
        <img src="${p.dataUrl}" alt="첨부사진 ${idx + 1}" />
        <button type="button" class="photo-remove-btn" data-idx="${idx}">×</button>
      </div>`
      )
      .join("");
    box.querySelectorAll(".photo-remove-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.faultPhotos.splice(Number(b.dataset.idx), 1);
        renderFaultPhotoPreviews();
      });
    });
  }

  async function handleFaultPhotoSelect(evt) {
    const files = Array.from(evt.target.files || []);
    for (const f of files) {
      if (state.faultPhotos.length >= 3) {
        showToast("사진은 최대 3장까지 첨부 가능합니다.");
        break;
      }
      const blob = await compressImageToBlob(f, 1200, 0.75);
      const dataUrl = URL.createObjectURL(blob);
      state.faultPhotos.push({ name: f.name || "fault.jpg", blob, dataUrl });
    }
    evt.target.value = "";
    renderFaultPhotoPreviews();
  }

  async function handleFaultSubmit() {
    const desc = $("faultDesc").value.trim();
    if (!desc) {
      showToast("고장 증상 내용을 입력해 주세요.");
      $("faultDesc").focus();
      return;
    }
    const reporter = ($("faultReporter").value || (state.authenticated ? state.userName : "")).trim();
    if (!isValidRealName(reporter)) {
      showToast("⚠️ 신고자 실명(2자 이상)을 입력해 주세요.", 3500);
      $("faultReporter").focus();
      return;
    }
    const btn = $("btnFaultSubmit");
    btn.disabled = true;
    btn.textContent = "접수 중...";
    try {
      const fd = new FormData();
      fd.append("floor", state.selectedFloorTile);
      fd.append("space", state.selectedSpaceTile);
      fd.append("detail_loc", $("faultDetailLoc").value.trim());
      fd.append("urgency", state.selectedUrgency);
      fd.append("description", desc);
      fd.append("reporter", reporter);
      for (const p of state.faultPhotos.slice(0, 3)) {
        fd.append("photos", p.blob, p.name);
      }
      const res = await apiFetch("/api/tickets/submit", { method: "POST", body: fd });
      showToast(`✅ ${res.message}`, 4000);
      $("faultDesc").value = "";
      $("faultDetailLoc").value = "";
      state.faultPhotos = [];
      renderFaultPhotoPreviews();
      await refreshTicketsOnly();
      switchFaultSub("list");
    } catch (err) {
      showToast(`❌ 접수 실패: ${err.message}`, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "🚨 고장 신고 등록";
    }
  }

  function switchFaultSub(mode) {
    state.faultSub = mode;
    $("btnFaultSubNew").classList.toggle("active", mode === "new");
    $("btnFaultSubList").classList.toggle("active", mode === "list");
    $("faultNewView").classList.toggle("hidden", mode !== "new");
    $("faultListView").classList.toggle("hidden", mode !== "list");
    if (mode === "list") renderTicketsList();
  }

  async function refreshTicketsOnly() {
    try {
      const res = await apiFetch("/api/tickets");
      state.tickets = res.tickets || [];
      renderTicketsList();
    } catch {
      // ignore
    }
  }

  function renderTicketsList() {
    const onlyMine = $("chkOnlyMyTickets").checked;
    const myName = ($("faultReporter").value.trim() || state.userName || "").toLowerCase();
    let list = state.tickets || [];
    if (onlyMine && myName) {
      list = list.filter((t) => String(t.신고자 || "").toLowerCase().includes(myName));
    }

    const box = $("ticketsContainer");
    if (!list.length) {
      box.innerHTML = `<div class="card">표시할 고장 신고 내역이 없습니다.</div>`;
      return;
    }

    box.innerHTML = list
      .map((t) => {
        const st = t.상태 || "접수완료";
        const badgeCls = st === "완료" ? "badge-done" : st === "처리중" ? "badge-progress" : "badge-open";
        const step1 = "done";
        const step2 = st === "처리중" || st === "완료" ? "done" : "";
        const step3 = st === "완료" ? "finish" : "";

        const donePhotosHtml = (t.completion_photos || [])
          .map((u) => `<img src="${esc(u)}" class="thumb-img" data-full="${esc(u)}" alt="조치 완료 사진" />`)
          .join("");
        const repPhotosHtml = (t.report_photos || [])
          .map((u) => `<img src="${esc(u)}" class="thumb-img" data-full="${esc(u)}" alt="신고 사진" />`)
          .join("");

        return `
          <div class="ticket-card">
            <div class="ticket-head">
              <b>[${esc(t.구역유형)}] ${esc(t.세부위치)}</b>
              <span class="badge ${badgeCls}">${esc(st)}</span>
            </div>
            <div style="font-size:13px;color:#1E293B;margin-bottom:4px;">${esc(t.상세내용)}</div>
            <div style="font-size:11px;color:#64748B;">
              ${esc(t.티켓ID)} · ${esc(t.접수일시)} · 신고: ${esc(t.신고자)} · 처리: ${esc(t.처리주체)}
            </div>
            <div class="timeline-steps">
              <div class="tl-step ${step1}">1. 접수</div>
              <div class="tl-step ${step2}">2. 진행 중</div>
              <div class="tl-step ${step3}">3. 조치 완료</div>
            </div>
            ${t.현장공개_메모 ? `<div class="public-memo-box">💬 <b>조치 진행메모:</b> ${esc(t.현장공개_메모)}</div>` : ""}
            ${donePhotosHtml ? `<div style="font-size:11px;font-weight:800;color:#059669;margin-top:6px;">📷 조치 완료 사진 (터치하여 확대)</div><div class="thumb-strip">${donePhotosHtml}</div>` : ""}
            ${repPhotosHtml ? `<div style="font-size:11px;color:#64748B;margin-top:6px;">접수 현장 사진</div><div class="thumb-strip">${repPhotosHtml}</div>` : ""}
          </div>`;
      })
      .join("");

    box.querySelectorAll(".thumb-img").forEach((img) => {
      img.addEventListener("click", () => {
        $("photoModalImg").src = img.dataset.full;
        $("photoModal").classList.remove("hidden");
      });
    });
  }

  // ---------------------------------------------------------------------------
  // TAB 4: 재고조회 (직원 인증 필수 읽기 전용)
  // ---------------------------------------------------------------------------
  async function refreshStockOnly() {
    if (!state.authenticated) {
      openAuthModal();
      return;
    }
    try {
      const res = await apiFetch("/api/inventory");
      state.stockItems = res.stock_items || [];
      renderStockTab();
    } catch (err) {
      showToast(`❌ 재고 조회 실패: ${err.message}`);
    }
  }

  function renderStockTab() {
    const box = $("stockListContainer");
    const chips = $("stockFloorChips");
    if (!state.authenticated) {
      chips.innerHTML = "";
      box.innerHTML = `<div class="card" style="text-align:center;padding:24px;">
        <p style="font-weight:800;margin:0 0 10px;">🔐 직원 · 조교 인증 후 재고 조회를 이용할 수 있습니다.</p>
        <button type="button" class="btn-primary" onclick="document.getElementById('btnAuthStatus').click()">4자리 PIN 인증하기</button>
      </div>`;
      return;
    }

    const floors = ["전체", "2F", "6F", "7F", "바자관"];
    chips.style.gridTemplateColumns = `repeat(${floors.length}, 1fr)`;
    chips.innerHTML = floors
      .map((f) => `<button type="button" class="floor-chip ${state.activeStockFloor === f ? "active" : ""}" data-sf="${f}">${f}</button>`)
      .join("");
    chips.querySelectorAll(".floor-chip").forEach((b) => {
      b.addEventListener("click", () => {
        state.activeStockFloor = b.dataset.sf;
        renderStockTab();
      });
    });

    const kw = ($("stockSearchInput").value || "").trim().toLowerCase();
    const filtered = state.stockItems.filter((it) => {
      if (kw && !String(it.품목명).toLowerCase().includes(kw) && !String(it.보관장소).toLowerCase().includes(kw)) {
        return false;
      }
      if (state.activeStockFloor !== "전체") {
        const col = `${state.activeStockFloor}_재고`;
        return (Number(it[col]) || 0) > 0 || !it.부족여부;
      }
      return true;
    });

    if (!filtered.length) {
      box.innerHTML = `<div class="card">조건에 맞는 재고 품목이 없습니다.</div>`;
      return;
    }

    box.innerHTML = filtered
      .map((it) => {
        const floorVal =
          state.activeStockFloor === "전체"
            ? it.포맷수량
            : `${state.activeStockFloor} ${it[`${state.activeStockFloor}_재고`] || 0}${it.낱개_단위명} (전체 ${it.포맷수량})`;
        return `
          <div class="stock-row-card ${it.부족여부 ? "low" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <b>${esc(it.품목명)}</b>
              <span class="badge ${it.부족여부 ? "badge-open" : "badge-done"}">${it.부족여부 ? "부족 주의" : "정상"}</span>
            </div>
            <div style="font-size:13px;font-weight:800;color:#1D4ED8;margin-top:3px;">${esc(floorVal)}</div>
            <div style="font-size:11px;color:#64748B;margin-top:2px;">보관장소: ${esc(it.보관장소)} · 카테고리: ${esc(it.카테고리 || "일반")}</div>
          </div>`;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // Auth Modal & URL Query Handling
  // ---------------------------------------------------------------------------
  function openAuthModal(nameOnly = false) {
    state.authModalNameOnly = Boolean(nameOnly && state.authenticated);
    $("authErrorMsg").textContent = "";
    $("authNameInput").value = isValidRealName(state.userName) ? state.userName : "";
    $("authPinInput").value = "";
    if (state.authModalNameOnly) {
      $("authModalTitle").textContent = "✍️ 근무자 실명 등록 · 변경";
      $("authModalDesc").innerHTML = "전용 토큰 인증이 확인되었습니다. 마감실사 · 구매요청 · 고장신고에 기록될 <b>본인 실명</b>을 입력해 주세요. (30일 유지)";
      $("authPinWrap").classList.add("hidden");
    } else {
      $("authModalTitle").textContent = "🔐 조교 · 직원 현장 인증";
      $("authModalDesc").innerHTML = "마감실사 · 구매요청 · 재고조회는 직원 인증이 필요합니다 (30일 유지).<br/>고장신고만 로그인 없이 바로 이용 가능합니다.";
      $("authPinWrap").classList.remove("hidden");
    }
    $("authModal").classList.remove("hidden");
    $("authNameInput").focus();
  }

  async function submitAuthModal() {
    const uName = $("authNameInput").value.trim();
    if (!isValidRealName(uName)) {
      $("authErrorMsg").textContent = "실명(2자 이상, '마감조교' 등 일반명칭 불가)을 입력해 주세요.";
      $("authNameInput").focus();
      return;
    }

    if (state.authModalNameOnly && state.authenticated && state.authToken) {
      state.userName = uName;
      state.authModalNameOnly = false;
      saveStoredAuth(state.authToken, uName, 30);
      $("authModal").classList.add("hidden");
      updateAuthHeaderUI();
      showToast(`✅ ${uName}님 실명 저장 완료`);
      return;
    }

    const pin = $("authPinInput").value.trim();
    if (!pin) {
      $("authErrorMsg").textContent = "PIN 번호를 입력해 주세요.";
      return;
    }
    try {
      const res = await apiFetch("/api/auth/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin, user_name: uName }),
      });
      state.authToken = res.auth_token;
      state.userName = uName;
      state.authenticated = true;
      saveStoredAuth(res.auth_token, uName, 30);
      $("authModal").classList.add("hidden");
      await loadBootstrap();
      switchTab(state.pendingProtectedTab || "audit");
      state.pendingProtectedTab = null;
      showToast(`✅ ${uName}님 인증 완료 (30일 유지)`);
    } catch (err) {
      $("authErrorMsg").textContent = err.message;
    }
  }

  function applyQrQueryParams(qrCatalog) {
    const params = new URLSearchParams(window.location.search);
    const zone = (params.get("zone") || "").trim();
    const qr = (params.get("qr") || "").trim();
    const tabParam = (params.get("tab") || "").trim();

    if (zone || qr === "1") {
      const meta = (qrCatalog && qrCatalog[zone]) || null;
      if (meta) {
        state.selectedFloorTile = meta.층 || "4F";
        if (meta.구역유형 === "화장실") {
          state.selectedSpaceTile = String(meta.세부위치).includes("여자") ? "여자화장실" : "남자화장실";
        } else if (meta.구역유형 === "바자관") {
          state.selectedSpaceTile = "바자관";
        } else if (meta.구역유형 === "주요설비") {
          state.selectedSpaceTile = "제빙기·복합기·비데";
        }
        $("faultDetailLoc").value = meta.세부위치 || "";
        $("qrBanner").innerHTML = `<b>📱 QR 구역 자동 지정:</b> [${esc(meta.구역유형)}] ${esc(meta.세부위치)} (무로그인 바로 신고)`;
        $("qrBanner").classList.remove("hidden");
      }
      renderFaultTiles();
      switchTab("fault");
      return true;
    }
    if (tabParam && ["fault", "stock", "audit", "purchase"].includes(tabParam)) {
      if (tabParam === "fault" || state.authenticated) {
        switchTab(tabParam);
        return true;
      }
      switchTab("fault");
      switchTab(tabParam);
      return true;
    }
    return false;
  }

  function renderAll() {
    renderAuditSection();
    renderFaultTiles();
    renderTicketsList();
    renderStockTab();
  }

  // ---------------------------------------------------------------------------
  // PWA Registration & Install Banner
  // ---------------------------------------------------------------------------
  function openPwaGuideModal() {
    const ua = navigator.userAgent || "";
    const isInApp = /KAKAOTALK|NAVER|Instagram|Line|FBAN|FBAV/i.test(ua);
    const isIOS = /iPhone|iPad|iPod/i.test(ua);
    const isAndroid = /Android/i.test(ua);

    const bodyEl = $("pwaGuideBody");
    const actionsEl = $("pwaGuideActions");
    let extraBtn = "";

    if (isInApp) {
      bodyEl.innerHTML = isAndroid
        ? `<p style="margin:0 0 8px;color:#DC2626;font-weight:800;">⚠️ 카카오톡/네이버 등 인앱 브라우저에서는 앱 설치가 차단됩니다.</p>
           <p style="margin:0;">1) 아래 <b>[Chrome으로 열기]</b>를 누르거나, 우측 상단/하단 <b>[⋮] → [다른 브라우저로 열기]</b>를 선택하세요.<br/>2) Chrome에서 상단 <b>[설치]</b> 또는 우측 상단 <b>[⋮] → [홈 화면에 추가 / 앱 설치]</b>를 누르세요.</p>`
        : `<p style="margin:0 0 8px;color:#DC2626;font-weight:800;">⚠️ 카카오톡 등 인앱 브라우저에서는 홈 화면 추가가 제한됩니다.</p>
           <p style="margin:0;">1) 우측 하단/상단 <b>공유(□↑) 또는 [⋮] → [Safari로 열기]</b>를 먼저 누르세요.<br/>2) Safari 하단 가운데 <b>공유(□↑) → [홈 화면에 추가] → [추가]</b>를 누르세요.</p>`;
      if (isAndroid) {
        const cleanHref = window.location.href.replace(/^https?:\/\//i, "");
        const intentUrl = `intent://${cleanHref}#Intent;scheme=https;package=com.android.chrome;end`;
        extraBtn = `<a href="${esc(intentUrl)}" class="btn-primary blue" style="flex:1;display:inline-flex;align-items:center;justify-content:center;text-decoration:none;">Chrome으로 열기</a>`;
      }
    } else if (isIOS) {
      bodyEl.innerHTML = `<p style="margin:0;"><b>아이폰 (Safari) 설치 순서:</b><br/>
        1. 화면 하단 가운데 <b>공유 아이콘 [□↑]</b>을 누르세요.<br/>
        2. 메뉴를 아래로 내려 <b>[홈 화면에 추가]</b>를 선택하세요.<br/>
        3. 우측 상단 <b>[추가]</b>를 누르면 바탕화면에 앱 아이콘이 생성됩니다.</p>`;
    } else if (isAndroid) {
      bodyEl.innerHTML = `<p style="margin:0;"><b>안드로이드 (Chrome / 삼성인터넷) 설치 순서:</b><br/>
        1. 브라우저 우측 상단 <b>[⋮] 메뉴</b> (또는 하단 <b>[≡]</b>)를 누르세요.<br/>
        2. <b>[홈 화면에 추가]</b> 또는 <b>[앱 설치]</b>를 선택하세요.<br/>
        3. <b>[설치]</b>를 누르면 주소창 없는 전용 앱으로 실행됩니다.</p>`;
    } else {
      bodyEl.innerHTML = `<p style="margin:0;"><b>PC (Chrome / Edge) 설치:</b><br/>
        주소창 오른쪽 끝의 <b>[앱 설치(모니터+화살표)]</b> 아이콘을 클릭하거나, 우측 상단 <b>[⋮] → [저장 및 공유] → [앱 설치]</b>를 선택하세요.</p>`;
    }

    actionsEl.innerHTML = `${extraBtn}<button type="button" id="btnPwaGuideClose" class="btn-secondary" style="flex:1;">닫기</button>`;
    $("btnPwaGuideClose").addEventListener("click", () => $("pwaGuideModal").classList.add("hidden"));
    $("pwaGuideModal").classList.remove("hidden");
  }

  async function triggerPwaInstall() {
    if (state.deferredInstallPrompt) {
      state.deferredInstallPrompt.prompt();
      const choice = await state.deferredInstallPrompt.userChoice;
      state.deferredInstallPrompt = null;
      if (choice && choice.outcome === "accepted") {
        $("pwaBanner").classList.add("hidden");
        $("btnHeaderInstall").classList.add("hidden");
        showToast("✅ 앱 설치가 완료되었습니다.");
      }
      return;
    }
    openPwaGuideModal();
  }

  function setupPWA() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => null);
    }
    const isStandalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone;
    if (!isStandalone) {
      $("btnHeaderInstall").classList.remove("hidden");
      if (/KAKAOTALK|NAVER|Instagram|Line|FBAN|FBAV/i.test(navigator.userAgent || "")) {
        $("pwaBanner").querySelector("span").innerHTML = "⚠️ 카톡/인앱 브라우저에서는 <b>Chrome/Safari로 열기</b> 후 설치하세요.";
        $("pwaBanner").classList.remove("hidden");
      } else if (!localStorage.getItem(PWA_DISMISS_KEY)) {
        $("pwaBanner").classList.remove("hidden");
      }
    }
    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      $("btnHeaderInstall").classList.remove("hidden");
      if (!localStorage.getItem(PWA_DISMISS_KEY)) {
        $("pwaBanner").classList.remove("hidden");
      }
    });
    window.addEventListener("appinstalled", () => {
      $("pwaBanner").classList.add("hidden");
      $("btnHeaderInstall").classList.add("hidden");
    });
    $("btnPwaDismiss").addEventListener("click", () => {
      localStorage.setItem(PWA_DISMISS_KEY, "1");
      $("pwaBanner").classList.add("hidden");
    });
    $("btnPwaInstall").addEventListener("click", triggerPwaInstall);
    $("btnHeaderInstall").addEventListener("click", triggerPwaInstall);
  }

  // ---------------------------------------------------------------------------
  // Boot
  // ---------------------------------------------------------------------------
  async function init() {
    setupPWA();

    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $("btnAuthStatus").addEventListener("click", () => openAuthModal(state.authenticated));
    $("btnAuthCancel").addEventListener("click", () => $("authModal").classList.add("hidden"));
    $("btnAuthConfirm").addEventListener("click", submitAuthModal);
    $("authNameInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && state.authModalNameOnly) submitAuthModal();
    });
    $("authPinInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") submitAuthModal();
    });

    $("auditorNameInput").addEventListener("input", () => saveDraft());
    $("btnAuditSubmit").addEventListener("click", () => executeAuditSubmit(false));
    $("btnUnconfBack").addEventListener("click", () => $("unconfirmedModal").classList.add("hidden"));
    $("btnUnconfProceed").addEventListener("click", () => {
      $("unconfirmedModal").classList.add("hidden");
      executeAuditSubmit(true);
    });

    $("btnParseProduct").addEventListener("click", handleParseProduct);
    $("buyItemName").addEventListener("input", (e) => scheduleStockMatchLookup(e.target.value));
    $("buyOverrideChk").addEventListener("change", (e) => {
      if (state.currentStockAlert) {
        $("btnBuySubmit").disabled = !e.target.checked;
      }
    });
    $("btnBuySubmit").addEventListener("click", handlePurchaseSubmit);

    $("btnFaultSubNew").addEventListener("click", () => switchFaultSub("new"));
    $("btnFaultSubList").addEventListener("click", () => switchFaultSub("list"));
    $("faultPhotoInput").addEventListener("change", handleFaultPhotoSelect);
    $("btnFaultSubmit").addEventListener("click", handleFaultSubmit);
    $("btnRefreshTickets").addEventListener("click", refreshTicketsOnly);
    $("chkOnlyMyTickets").addEventListener("change", renderTicketsList);

    $("stockSearchInput").addEventListener("input", renderStockTab);
    $("btnRefreshStock").addEventListener("click", refreshStockOnly);

    $("btnPhotoModalClose").addEventListener("click", () => $("photoModal").classList.add("hidden"));
    $("photoModal").addEventListener("click", (e) => {
      if (e.target === $("photoModal")) $("photoModal").classList.add("hidden");
    });

    // URL token or 30-day stored auth check
    const params = new URLSearchParams(window.location.search);
    const urlToken = (params.get("token") || "").trim();
    const stored = loadStoredAuth();
    if (stored && stored.token) {
      state.authToken = stored.token;
      state.userName = isValidRealName(stored.userName) ? stored.userName : "";
    }
    if (urlToken) {
      try {
        const ver = await apiFetch("/api/auth/verify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token: urlToken, user_name: state.userName || "" }),
        });
        state.authToken = ver.auth_token;
        state.userName = isValidRealName(ver.user_name) ? ver.user_name : (isValidRealName(state.userName) ? state.userName : "");
        saveStoredAuth(ver.auth_token, state.userName, 30);
      } catch {
        // invalid URL token ignored
      }
    }

    await loadBootstrap(urlToken);

    const handledByQuery = applyQrQueryParams(state.qrZones);
    if (!handledByQuery) {
      if (state.authenticated) {
        switchTab("audit");
      } else {
        switchTab("fault");
      }
    }
    if (state.authenticated && !isValidRealName(state.userName)) {
      openAuthModal(true);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
