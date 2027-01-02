/* 러셀대치 현장 모바일 SPA (rsdc_inven) - 무깜빡임 상태 관리 · 자동 임시저장 · 캔버스 리사이징 */
(() => {
  "use strict";

  const AUTH_STORAGE_KEY = "rsdc_auth_v1";
  const PARKING_AUTH_STORAGE_KEY = "rsdc_parking_portal_auth_v1";
  const PWA_DISMISS_KEY = "rsdc_pwa_dismissed";
  const RECENT_NAMES_KEY = "rsdc_recent_names_v1";
  const CLIENT_APP_VERSION = "v5.0.35";
  const AUTO_RELOAD_GUARD_KEY = "rsdc_auto_reload_build_v1";
  const IDB_NAME = "rsdc_offline_db";
  const IDB_STORE = "queue";
  const DEFAULT_AUDIT_FLOORS = ["2F", "5층 창고", "7F"];
  const DEFAULT_STOCK_FLOORS = ["2F", "5층 창고", "6F", "7F", "바자관"];
  let AUDIT_FLOORS = [...DEFAULT_AUDIT_FLOORS];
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
    staffNames: [],
    authModalNameOnly: false,
    auditItems: [],
    auditFloors: [...DEFAULT_AUDIT_FLOORS],
    stockFloors: [...DEFAULT_STOCK_FLOORS],
    submittedFloors: {},
    activeAuditFloor: "2F",
    draftValues: {}, // key -> { boxes, pieces, confirmed, reasonTag, transferTo, transferQty }
    stockItems: [],
    activeStockFloor: "전체",
    tickets: [],
    qrZones: {},
    selfGuides: {},
    selectedFloorTile: "7F",
    selectedSpaceTile: "남자화장실",
    selectedUrgency: "P1 (당일·24시간 내)",
    faultEquipUnit: "",
    faultPhotos: [], // { name, blob, dataUrl }
    currentStockAlert: null,
    deferredInstallPrompt: null,
    pendingProtectedTab: null,
    scheduleDate: "",
    scheduleData: null,
    scheduleSlotFilter: "전체",
    scheduleFloorFilter: "전체",
    scheduleSetupOnlyPending: false,
    setupModalClass: null,
    scheduleLoaded: false,
    scheduleLoadedAt: 0,
    scheduleAutoRefreshTimer: null,
    scheduleLastSig: "",
    hvacLoaded: false,
    hvacLoadedAt: 0,
    hvacData: null,
    hvacSchedulesLoaded: false,
    hvacUserSchedules: [],
    hvacControllerSchedules: [],
    hvacSchedPreset: null,
    hvacSchedAction: "ON",
    hvacSchedRepeat: "매일",
    hvacFloorFilter: "전체",
    hvacDeviceFilter: "전체",
    hvacOduFilter: "전체",
    hvacPollTimer: null,
    hvacAutoRefreshTimer: null,
    hvacFollowupTimer: null,
    hvacActiveJobs: [],
    hvacModalUnit: null,
    hvacSelectMode: false,
    hvacSelectedIds: [],
    portraits: null,
    portraitsLoading: false,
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
    const d = getTodayKstIso() || state.today;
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

  function saveStoredAuth(token, userName, ttlDays = 30, role = "staff") {
    const expiresAt = Date.now() + ttlDays * 24 * 60 * 60 * 1000;
    localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ token, userName, role, expiresAt }));
  }

  function redirectToIsolatedParkingPortal(role, token, userName, allowedTicket, subject = "") {
    try {
      const ticket = allowedTicket || "1시간";
      localStorage.setItem(
        PARKING_AUTH_STORAGE_KEY,
        JSON.stringify({ role, token, userName, subject, allowedTicket: ticket })
      );
      saveStoredAuth(token, userName, 30, role);
    } catch {
      // ignore storage errors
    }
    const headerEl = document.querySelector("header.app-header");
    const mainEl = document.querySelector("main.main-container");
    const navEl = document.querySelector("nav.bottom-nav");
    const auditBar = $("stickyAuditSubmitBar");
    const authModal = $("authModal");
    if (headerEl) headerEl.classList.add("hidden");
    if (mainEl) mainEl.classList.add("hidden");
    if (navEl) navEl.classList.add("hidden");
    if (auditBar) auditBar.classList.add("hidden");
    if (authModal) authModal.classList.add("hidden");
    window.location.replace("/parking/visitor");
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
            transferTo: String(d.transferTo || ""),
            transferQty: Math.max(0, Number(d.transferQty) || 0),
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
  // Recent Real Names & Offline Queue (IndexedDB)
  // ---------------------------------------------------------------------------
  function loadRecentNames() {
    try {
      const arr = JSON.parse(localStorage.getItem(RECENT_NAMES_KEY) || "[]");
      return Array.isArray(arr) ? arr.filter(isValidRealName) : [];
    } catch {
      return [];
    }
  }

  function recordRecentName(name) {
    const clean = String(name || "").trim();
    if (!isValidRealName(clean)) return;
    const next = [clean, ...loadRecentNames().filter((x) => x !== clean)].slice(0, 8);
    try {
      localStorage.setItem(RECENT_NAMES_KEY, JSON.stringify(next));
    } catch {
      // ignore
    }
  }

  function getQuickNamesList() {
    const merged = [];
    const seen = new Set();
    const sources = state.authenticated ? [...(state.staffNames || []), ...loadRecentNames()] : loadRecentNames();
    for (const nm of sources) {
      const c = String(nm || "").trim();
      if (isValidRealName(c) && !seen.has(c)) {
        seen.add(c);
        merged.push(c);
      }
    }
    return merged.slice(0, 12);
  }

  function renderQuickNameChips(containerId, targetInputId, onPick) {
    const box = $(containerId);
    const inp = $(targetInputId);
    if (!box || !inp) return;
    const list = getQuickNamesList();
    if (!list.length) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const curVal = inp.value.trim();
    box.classList.remove("hidden");
    box.innerHTML = list
      .map((nm) => `<button type="button" class="quick-name-chip ${curVal === nm ? "active" : ""}" data-qname="${esc(nm)}">${esc(nm)}</button>`)
      .join("");
    box.querySelectorAll(".quick-name-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nm = btn.dataset.qname;
        inp.value = nm;
        if (onPick) onPick(nm);
        renderAllQuickNameBars();
      });
    });
  }

  function renderAllQuickNameBars() {
    renderQuickNameChips("auditQuickNames", "auditorNameInput", (nm) => {
      state.userName = nm;
      saveDraft();
    });
    renderQuickNameChips("buyQuickNames", "buyRequesterInput");
    renderQuickNameChips("faultQuickNames", "faultReporter");
    renderQuickNameChips("authQuickNames", "authNameInput");
  }

  function idbOpen() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) return reject(new Error("IndexedDB unavailable"));
      const req = indexedDB.open(IDB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(IDB_STORE)) {
          db.createObjectStore(IDB_STORE, { keyPath: "id", autoIncrement: true });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB open error"));
    });
  }

  async function idbGetAll() {
    try {
      const db = await idbOpen();
      return await new Promise((resolve) => {
        const tx = db.transaction(IDB_STORE, "readonly");
        const r = tx.objectStore(IDB_STORE).getAll();
        r.onsuccess = () => resolve(r.result || []);
        r.onerror = () => resolve([]);
      });
    } catch {
      return [];
    }
  }

  async function idbAdd(item) {
    const db = await idbOpen();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, "readwrite");
      const r = tx.objectStore(IDB_STORE).add(item);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  }

  async function idbDelete(id) {
    const db = await idbOpen();
    return new Promise((resolve) => {
      const tx = db.transaction(IDB_STORE, "readwrite");
      tx.objectStore(IDB_STORE).delete(id);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
    });
  }

  async function refreshOfflineBanner() {
    const items = await idbGetAll();
    const banner = $("offlineQueueBanner");
    const txt = $("offlineQueueText");
    if (!banner || !txt) return;
    if (items.length > 0) {
      txt.textContent = `📡 오프라인 임시 대기 ${items.length}건 (네트워크 복구 시 자동 전송)`;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  }

  function isNetworkFailure(err) {
    if (!navigator.onLine) return true;
    const msg = String(err && err.message ? err.message : err || "").toLowerCase();
    return err instanceof TypeError || msg.includes("failed to fetch") || msg.includes("network") || msg.includes("load failed");
  }

  async function flushOfflineQueue(manual = false) {
    const items = await idbGetAll();
    if (!items.length) {
      await refreshOfflineBanner();
      return 0;
    }
    let sent = 0;
    for (const q of items) {
      try {
        if (q.kind === "audit") {
          await apiFetch("/api/audit/submit", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(q.payload),
          });
          await idbDelete(q.id);
          sent += 1;
        } else if (q.kind === "fault") {
          const fd = new FormData();
          for (const [k, v] of Object.entries(q.fields || {})) {
            fd.append(k, v);
          }
          for (const p of (q.photos || []).slice(0, 3)) {
            if (p && p.blob) fd.append("photos", p.blob, p.name || "fault.jpg");
          }
          await apiFetch("/api/tickets/submit", { method: "POST", body: fd });
          await idbDelete(q.id);
          sent += 1;
        }
      } catch (err) {
        if (isNetworkFailure(err)) {
          break;
        }
        if (String(err.message || "").includes("401")) break;
      }
    }
    await refreshOfflineBanner();
    if (sent > 0) {
      showToast(`✅ 오프라인 대기 ${sent}건을 자동 전송했습니다.`, 4000);
      await loadBootstrap();
    } else if (manual && items.length > 0) {
      showToast("⚠️ 아직 서버에 연결되지 않았습니다.", 3000);
    }
    return sent;
  }

  // ---------------------------------------------------------------------------
  // API Calls
  // ---------------------------------------------------------------------------
  async function apiFetch(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.authToken) headers["X-RSDC-Auth"] = state.authToken;
    const resp = await fetch(url, Object.assign({ cache: "no-store" }, options, { headers }));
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
    state.auditFloors = (Array.isArray(data.audit_floors) && data.audit_floors.length)
      ? data.audit_floors
      : ((Array.isArray(data.floors) && data.floors.length) ? data.floors : [...DEFAULT_AUDIT_FLOORS]);
    AUDIT_FLOORS = [...state.auditFloors];
    state.stockFloors = (Array.isArray(data.stock_floors) && data.stock_floors.length)
      ? data.stock_floors
      : [...DEFAULT_STOCK_FLOORS];
    state.submittedFloors = data.submitted_floors || {};
    state.stockItems = data.stock_items || [];
    state.tickets = data.tickets || [];
    state.qrZones = data.qr_zones || {};
    state.selfGuides = data.self_guides || {};
    state.staffNames = state.authenticated ? (data.staff_names || []) : [];
    if ($("appVersionBadge") && data.app_version) {
      const cTag = data.git_commit ? ` (${data.git_commit})` : "";
      $("appVersionBadge").textContent = `${data.app_version}${cTag} · ${data.app_updated_at || ""}`.trim();
    }
    if (isServerNewerBuild(data.app_version, data.git_commit)) {
      const nextBuild = data.git_commit ? `${data.app_version}-${data.git_commit}` : data.app_version;
      triggerAutoUpdateReload(nextBuild);
    }

    for (const item of state.auditItems) {
      if (!state.draftValues[item.key]) {
        state.draftValues[item.key] = {
          boxes: Number(item.초기_박스) || 0,
          pieces: Number(item.초기_낱개) || 0,
          confirmed: Boolean(item.기제출여부),
          reasonTag: String(item.기제출사유 || "").replace("현장정수실사 | 급감사유:", ""),
          transferTo: "",
          transferQty: 0,
        };
      }
    }

    const hadDraft = restoreDraftIfPresent();
    if (!state.auditFloors.includes(state.activeAuditFloor)) {
      state.activeAuditFloor = state.auditFloors[0] || "2F";
    }
    updateAuthHeaderUI();
    renderAll();

    if (hadDraft && state.authenticated) {
      showToast("이전 작성 중인 실사 내역을 불러왔습니다", 3500);
    }
  }

  function updateAuthHeaderUI() {
    const pill = $("btnAuthStatus");
    const histBtn = $("btnMyHistory");
    const parkBtn = $("btnParkingReq");
    const schedNav = $("navScheduleBtn");
    const hvacNav = $("navHvacBtn");
    const real = isValidRealName(state.userName) ? state.userName.trim() : "";
    if (state.authenticated) {
      pill.textContent = real ? `✓ ${real} (변경)` : "실명 등록";
      pill.classList.add("ok");
      if (histBtn) histBtn.classList.remove("hidden");
      if (parkBtn) parkBtn.classList.remove("hidden");
      if (schedNav) schedNav.classList.remove("hidden");
      if (hvacNav) hvacNav.classList.remove("hidden");
    } else {
      pill.textContent = "직원·조교 인증";
      pill.classList.remove("ok");
      if (histBtn) histBtn.classList.add("hidden");
      if (parkBtn) parkBtn.classList.add("hidden");
      if (schedNav) schedNav.classList.add("hidden");
      if (hvacNav) hvacNav.classList.add("hidden");
    }
    if (real) {
      if (!isValidRealName($("auditorNameInput").value)) $("auditorNameInput").value = real;
      if ($("buyRequesterInput") && !isValidRealName($("buyRequesterInput").value)) $("buyRequesterInput").value = real;
      if ($("faultReporter") && !isValidRealName($("faultReporter").value)) $("faultReporter").value = real;
    }
    renderAllQuickNameBars();
  }

  // ---------------------------------------------------------------------------
  // Navigation
  // ---------------------------------------------------------------------------
  function switchTab(tabName) {
    if ((tabName === "audit" || tabName === "purchase" || tabName === "stock" || tabName === "schedule" || tabName === "hvac") && !state.authenticated) {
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
    if (typeof syncHvacMultiBar === "function") syncHvacMultiBar();

    if (tabName === "schedule") {
      if (!state.scheduleLoaded) {
        loadTodaySchedule(false);
      } else if ((Date.now() - (state.scheduleLoadedAt || 0)) > 15000) {
        loadTodaySchedule(false, { silent: true });
      }
      if (typeof ensureScheduleAutoRefreshTimer === "function") ensureScheduleAutoRefreshTimer();
    }
    if (tabName === "hvac") {
      if (!state.hvacLoaded || (Date.now() - (state.hvacLoadedAt || 0)) > 15000) {
        loadHvacStatus(state.hvacLoaded);
      }
      if (typeof ensureHvacAutoRefreshTimer === "function") ensureHvacAutoRefreshTimer();
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 1: 마감실사 Render & Instant Touch Updates (0ms flicker-free)
  // ---------------------------------------------------------------------------
  function computeAuditStats() {
    const byFloor = {};
    const floors = state.auditFloors && state.auditFloors.length ? state.auditFloors : DEFAULT_AUDIT_FLOORS;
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
    const floors = state.auditFloors && state.auditFloors.length ? state.auditFloors : DEFAULT_AUDIT_FLOORS;
    chipsEl.style.gridTemplateColumns = `repeat(${Math.max(1, floors.length)}, 1fr)`;
    chipsEl.innerHTML = "";
    floors.forEach((fl) => {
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
          if (v.reasonTag === "타 층 이동" && !v.transferTo) {
            const firstOther = AUDIT_FLOORS.find((f) => f !== item.floor);
            if (firstOther) v.transferTo = firstOther;
            if (!v.transferQty) v.transferQty = 1;
          }
          saveDraft();
          refreshAuditCardDOM(card, item);
        });
      });

      card.querySelectorAll(".tr-floor-chip").forEach((fBtn) => {
        fBtn.addEventListener("click", () => {
          const v = state.draftValues[key];
          v.transferTo = fBtn.dataset.dst;
          if (!v.transferQty) v.transferQty = 1;
          v.confirmed = true;
          saveDraft();
          refreshAuditCardDOM(card, item);
          updateAuditProgressUI();
        });
      });

      card.querySelectorAll(".btn-tr-step").forEach((sBtn) => {
        sBtn.addEventListener("click", () => {
          const v = state.draftValues[key];
          const delta = Number(sBtn.dataset.delta) || 0;
          v.transferQty = Math.max(0, (Number(v.transferQty) || 0) + delta);
          v.confirmed = true;
          saveDraft();
          refreshAuditCardDOM(card, item);
          updateAuditProgressUI();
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
      dropEl.classList.toggle("hidden", !calc.isSharpDrop && v.reasonTag !== "타 층 이동");
      dropEl.querySelectorAll(".reason-tag").forEach((tb) => {
        tb.classList.toggle("selected", v.reasonTag === tb.dataset.tag);
      });
      const trPanel = dropEl.querySelector(".transfer-panel");
      if (trPanel) {
        trPanel.classList.toggle("hidden", v.reasonTag !== "타 층 이동");
        trPanel.querySelectorAll(".tr-floor-chip").forEach((fb) => {
          fb.classList.toggle("selected", v.transferTo === fb.dataset.dst);
        });
        const qSpan = trPanel.querySelector("[data-tr-qty]");
        if (qSpan) qSpan.textContent = String(Number(v.transferQty) || 0);
      }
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
    const dstFloorChips = AUDIT_FLOORS.filter((f) => f !== it.floor)
      .map((f) => `<button type="button" class="tr-floor-chip ${v.transferTo === f ? "selected" : ""}" data-dst="${esc(f)}">→ ${esc(f)}</button>`)
      .join("");
    const trUnitLabel = mode === "박스 전용" ? boxU : pieceU;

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
        <div class="drop-reason-box ${calc.isSharpDrop || v.reasonTag === "타 층 이동" ? "" : "hidden"}">
          <div class="drop-reason-title">⚠️ 전일 대비 급감 감지 — 사유 태그 선택</div>
          <div class="tag-row">${tagsHtml}</div>
          <div class="transfer-panel ${v.reasonTag === "타 층 이동" ? "" : "hidden"}">
            <div class="tr-floor-row">
              <span style="font-size:11px;font-weight:800;color:#1E3A8A;">이동 도착층:</span>
              ${dstFloorChips}
            </div>
            <div class="stepper-group">
              <span class="stepper-label">이동수량</span>
              <button type="button" class="btn-step minus btn-tr-step" data-delta="-1" aria-label="이동 감소">−</button>
              <span class="qty-box" data-tr-qty>${Number(v.transferQty) || 0}</span>
              <button type="button" class="btn-step btn-tr-step" data-delta="1" aria-label="이동 증가">+</button>
              <span class="unit-suffix">${trUnitLabel}</span>
            </div>
          </div>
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
      const v = state.draftValues[it.key] || { boxes: 0, pieces: 0, confirmed: true, reasonTag: "", transferTo: "", transferQty: 0 };
      v.confirmed = true;
      const pq = Math.max(1, Number(it.박스당_입수량) || 1);
      const rawTr = v.reasonTag === "타 층 이동" && v.transferTo && Number(v.transferQty) > 0 ? Number(v.transferQty) : 0;
      const trPcs = rawTr > 0 ? (it.실사_입력단위 === "박스 전용" ? rawTr * pq : rawTr) : 0;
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
        transfer_to_floor: v.reasonTag === "타 층 이동" ? (v.transferTo || "") : "",
        transfer_qty: trPcs,
      };
    });

    const btn = $("btnAuditSubmit");
    btn.disabled = true;
    btn.textContent = "제출 중...";
    recordRecentName(auditor);
    const submitBody = {
      auditor_name: auditor,
      target_floors: [...(state.auditFloors && state.auditFloors.length ? state.auditFloors : DEFAULT_AUDIT_FLOORS)],
      entries,
    };
    try {
      const res = await apiFetch("/api/audit/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(submitBody),
      });
      saveDraft();
      showToast(`✅ ${res.message}`, 4000);
      await loadBootstrap();
    } catch (err) {
      if (isNetworkFailure(err)) {
        try {
          await idbAdd({ kind: "audit", payload: submitBody, createdAt: Date.now() });
          await refreshOfflineBanner();
          saveDraft();
          showToast("📡 오프라인 대기함에 저장되었습니다 (연결 복구 시 자동 전송)", 4500);
        } catch {
          showToast(`❌ 제출 실패: ${err.message}`, 4000);
        }
      } else {
        showToast(`❌ 제출 실패: ${err.message}`, 4000);
      }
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
      recordRecentName(requester);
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
    renderFaultSelfGuide();
  }

  function renderFaultSelfGuide() {
    const box = $("faultSelfGuideBox");
    const sumEl = $("faultSelfGuideSummary");
    const listEl = $("faultSelfGuideList");
    if (!box || !listEl || !sumEl) return;
    const sp = String(state.selectedSpaceTile || "");
    let cat = "강의실";
    if (sp.includes("화장실")) cat = "화장실";
    else if (sp.includes("바자")) cat = "바자관";
    else if (sp.includes("제빙기") || sp.includes("복합기") || sp.includes("비데")) cat = "주요설비";
    const tips = (state.selfGuides && state.selfGuides[cat]) || [];
    if (!tips.length) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    sumEl.textContent = `🔧 [${cat}] 신고 전 10초 자가점검 가이드 (터치하여 보기)`;
    listEl.innerHTML = tips.map((t) => `<li>${esc(t)}</li>`).join("");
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
    recordRecentName(reporter);
    const equipUnitVal = ($("faultEquipUnit")?.value || state.faultEquipUnit || "").trim();
    const detailLocVal = $("faultDetailLoc").value.trim();
    const fieldsObj = {
      floor: state.selectedFloorTile,
      space: state.selectedSpaceTile,
      detail_loc: detailLocVal,
      equip_unit: equipUnitVal,
      urgency: state.selectedUrgency,
      description: desc,
      reporter,
    };
    try {
      const fd = new FormData();
      for (const [k, v] of Object.entries(fieldsObj)) fd.append(k, v);
      for (const p of state.faultPhotos.slice(0, 3)) {
        fd.append("photos", p.blob, p.name);
      }
      const res = await apiFetch("/api/tickets/submit", { method: "POST", body: fd });
      showToast(`✅ ${res.message}`, 4000);
      $("faultDesc").value = "";
      $("faultDetailLoc").value = "";
      if ($("faultEquipUnit")) $("faultEquipUnit").value = "";
      state.faultEquipUnit = "";
      state.faultPhotos = [];
      renderFaultPhotoPreviews();
      await refreshTicketsOnly();
      switchFaultSub("list");
    } catch (err) {
      if (isNetworkFailure(err)) {
        try {
          await idbAdd({
            kind: "fault",
            fields: fieldsObj,
            photos: state.faultPhotos.slice(0, 3).map((p) => ({ name: p.name, blob: p.blob })),
            createdAt: Date.now(),
          });
          await refreshOfflineBanner();
          $("faultDesc").value = "";
          state.faultPhotos = [];
          renderFaultPhotoPreviews();
          showToast("📡 오프라인 대기함에 고장신고를 임시 저장했습니다 (연결 시 자동 전송)", 4500);
        } catch {
          showToast(`❌ 접수 실패: ${err.message}`, 4000);
        }
      } else {
        showToast(`❌ 접수 실패: ${err.message}`, 4000);
      }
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
      img.addEventListener("error", () => {
        if (img.dataset.errHandled) return;
        img.dataset.errHandled = "1";
        img.style.display = "none";
        const fb = document.createElement("span");
        fb.className = "badge badge-progress";
        fb.style.fontSize = "11px";
        fb.textContent = "📷 이전 서버 재배포 시 유실된 사진 (신규 접수는 영구보존)";
        img.parentElement && img.parentElement.appendChild(fb);
      });
      img.addEventListener("click", () => {
        if (img.dataset.errHandled) return;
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

    const floors = ["전체", ...(state.stockFloors && state.stockFloors.length ? state.stockFloors : DEFAULT_STOCK_FLOORS)];
    const stockColForFloor = (fl) => (String(fl || "").replace(/\s+/g, "") === "5층창고" ? "5층창고_재고" : `${fl}_재고`);
    chips.style.gridTemplateColumns = floors.length > 4 ? "repeat(3, 1fr)" : `repeat(${floors.length}, 1fr)`;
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
      if (
        kw &&
        !String(it.품목명).toLowerCase().includes(kw) &&
        !String(it.보관장소).toLowerCase().includes(kw) &&
        !String(it.품목ID || "").toLowerCase().includes(kw)
      ) {
        return false;
      }
      if (state.activeStockFloor !== "전체") {
        const col = stockColForFloor(state.activeStockFloor);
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
            : `${state.activeStockFloor} ${it[stockColForFloor(state.activeStockFloor)] || 0}${it.낱개_단위명} (전체 ${it.포맷수량})`;
        return `
          <div class="stock-row-card ${it.부족여부 ? "low" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <b>${esc(it.품목명)}</b>
              <span class="badge ${it.부족여부 ? "badge-open" : "badge-done"}">${it.부족여부 ? "부족 주의" : "정상"}</span>
            </div>
            <div style="font-size:13px;font-weight:800;color:#1D4ED8;margin-top:3px;">${esc(floorVal)}</div>
            <div style="font-size:11px;color:#64748B;margin-top:2px;">보관장소: ${esc(it.보관장소)} · 카테고리: ${esc(it.카테고리 || "일반")}</div>
            <div style="margin-top:6px;display:flex;justify-content:flex-end;">
              <button type="button" class="btn-outline btn-xs" onclick="window.__rsdcQuickPurchaseFromStock && window.__rsdcQuickPurchaseFromStock('${esc(it.품목명)}')">🛒 이 품목 구매요청</button>
            </div>
          </div>`;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // TAB 5: 당일 수업 · 강의실 조회 (직원·조교 전용 · 사이니지 배정표 동기화)
  // ---------------------------------------------------------------------------
  function getTodayKstIso(nowMs = Date.now()) {
    // epoch(ms)는 이미 UTC 기준이므로 로컬 오프셋 보정 없이 +9시간만 적용해 KST 날짜 산출
    const kst = new Date(Number(nowMs) + 9 * 3600000);
    return kst.toISOString().slice(0, 10);
  }

  function shiftScheduleDate(deltaDays) {
    const baseStr = state.scheduleDate || ($("scheduleDateInput") && $("scheduleDateInput").value) || getTodayKstIso();
    const parts = baseStr.split("-").map((n) => Number(n));
    const dt = new Date(Date.UTC(parts[0], (parts[1] || 1) - 1, parts[2] || 1));
    dt.setUTCDate(dt.getUTCDate() + deltaDays);
    const nextIso = dt.toISOString().slice(0, 10);
    state.scheduleDate = nextIso;
    if ($("scheduleDateInput")) $("scheduleDateInput").value = nextIso;
    loadTodaySchedule(false);
  }

  function ensureScheduleAutoRefreshTimer() {
    if (state.scheduleAutoRefreshTimer) return;
    state.scheduleAutoRefreshTimer = setInterval(() => {
      if (state.tab !== "schedule" || !state.authenticated || document.hidden) return;
      const modal = $("classSetupModal");
      if (modal && !modal.classList.contains("hidden")) return;
      loadTodaySchedule(false, { silent: true });
    }, 20000);
  }

  async function loadTodaySchedule(forceRefresh = false, opts = {}) {
    if (!state.authenticated) {
      openAuthModal();
      return;
    }
    const silent = Boolean(opts && opts.silent);
    ensurePortraitsLoaded();
    const targetD = state.scheduleDate || ($("scheduleDateInput") && $("scheduleDateInput").value) || getTodayKstIso() || state.today;
    state.scheduleDate = targetD;
    if ($("scheduleDateInput")) $("scheduleDateInput").value = targetD;

    const listBox = $("scheduleListContainer");
    if (listBox && (!silent || !state.scheduleData)) {
      listBox.innerHTML = `<div class="card" style="text-align:center;color:#64748B;padding:20px;">📡 강의실 배정표 수업 데이터를 불러오는 중...</div>`;
    }

    try {
      const qs = new URLSearchParams({ target_date: targetD, refresh: forceRefresh ? "true" : "false" });
      const res = await apiFetch(`/api/schedule/today?${qs.toString()}`);
      const sig = JSON.stringify({
        d: res.target_date,
        m: res.material_summary,
        s: res.setup_summary,
        c: (res.classes || []).map((x) => [
          x.강의실_표준,
          x.선생님,
          x.수업시간,
          x.비고,
          x.status,
          x.assigned_assistant || "",
          x.material_info || null,
          x.setup_status || null,
        ]),
      });
      state.scheduleData = res;
      state.scheduleLoaded = true;
      state.scheduleLoadedAt = Date.now();
      if (!silent || sig !== state.scheduleLastSig) {
        state.scheduleLastSig = sig;
        renderScheduleTab();
      }
    } catch (err) {
      if (listBox && !silent) {
        listBox.innerHTML = `<div class="card" style="color:#DC2626;font-weight:700;">❌ 수업 시간표 조회 실패: ${esc(err.message)}</div>`;
      }
    }
  }

  // ---------------------------------------------------------------------------
  // 사이니지 강사진 썸네일(81명) 지연 로드 · 이름 매칭
  // ---------------------------------------------------------------------------
  async function ensurePortraitsLoaded() {
    if (state.portraits || state.portraitsLoading || !state.authenticated) return;
    state.portraitsLoading = true;
    try {
      const res = await apiFetch("/api/signage/portraits");
      state.portraits = res && res.portraits ? res : { portraits: {}, aliases: {}, group_names: [] };
      if (state.tab === "schedule" && state.scheduleData) renderScheduleTab();
    } catch {
      state.portraits = { portraits: {}, aliases: {}, group_names: [] };
    } finally {
      state.portraitsLoading = false;
    }
  }

  function resolvePortrait(rawName) {
    const bundle = state.portraits;
    if (!bundle || !bundle.portraits) return null;
    const first = String(rawName || "").split("\n")[0].trim();
    const key = first.replace(/\s+/g, "").replace(/,/g, "·").replace(/&/g, "·");
    if (!key || key === "-") return null;
    const canon = bundle.portraits[key] ? key : (bundle.aliases && bundle.aliases[key]) || "";
    if (canon && bundle.portraits[canon]) {
      return { src: bundle.portraits[canon], isGroup: (bundle.group_names || []).includes(canon) };
    }
    const base = key.replace(/\(.*\)$/, "");
    if (base && base !== key && bundle.portraits[base]) return { src: bundle.portraits[base], isGroup: false };
    return null;
  }

  function classifyClassBadges(c) {
    const txt = `${c.비고 || ""} ${c.과목 || ""} ${c.선생님 || ""}`;
    const out = [];
    if (txt.includes("휴강")) out.push(['sched-tag-cancel', '휴강']);
    if (txt.includes("보강")) out.push(['sched-tag-amber', '보강']);
    if (txt.includes("설명회")) out.push(['sched-tag-violet', '설명회']);
    if (txt.includes("특강")) out.push(['sched-tag-blue', '특강']);
    if (txt.includes("라이브")) out.push(['sched-tag-teal', '라이브']);
    if (c.material_info && c.material_info.material_type) {
      out.push(['sched-tag-material', `📚 자료 ${c.material_info.material_type}`]);
    }
    const asstName = String(c.assigned_assistant || (c.material_info && c.material_info.to_assistant) || "").trim();
    if (asstName) {
      out.push(['sched-tag-assistant', `👤 ${asstName}`]);
    }
    return out
      .map(([cls, lbl]) => `<span class="sched-tag ${cls}">${esc(lbl)}</span>`)
      .join("");
  }

  function renderScheduleTab() {
    const box = $("scheduleListContainer");
    const slotChips = $("scheduleSlotChips");
    const floorChips = $("scheduleFloorChips");
    const summaryEl = $("scheduleSummaryBar");
    const syncBadge = $("scheduleSyncBadge");
    const emptyBody = $("scheduleEmptyRoomsBody");
    if (!box) return;

    if (!state.authenticated) {
      box.innerHTML = `<div class="card" style="text-align:center;padding:24px;">
        <p style="font-weight:800;margin:0 0 10px;">🔐 직원 · 조교 인증 후 당일 수업·강의실 조회를 이용할 수 있습니다.</p>
        <button type="button" class="btn-primary" onclick="document.getElementById('btnAuthStatus').click()">인증하기</button>
      </div>`;
      return;
    }

    const data = state.scheduleData;
    if (!data) {
      box.innerHTML = `<div class="card" style="text-align:center;color:#64748B;">조회 버튼을 눌러 수업 일정을 불러오세요.</div>`;
      return;
    }

    if (syncBadge) {
      const srcTxt = data.source === "signage_gas_live" ? "실시간 배정표 연동" : "로컬 배정표 스냅샷";
      syncBadge.textContent = `${srcTxt} · ${data.target_date_label || data.target_date}`;
    }

    const slots = ["전체", "오전", "오후", "저녁"];
    if (slotChips) {
      slotChips.style.gridTemplateColumns = `repeat(${slots.length}, 1fr)`;
      slotChips.innerHTML = slots
        .map((sl) => {
          const cnt = sl === "전체" ? data.today_count || 0 : ((data.slot_counts && data.slot_counts[sl]) || 0);
          return `<button type="button" class="floor-chip ${state.scheduleSlotFilter === sl ? "active" : ""}" data-ss="${sl}">${sl}(${cnt})</button>`;
        })
        .join("");
      slotChips.querySelectorAll(".floor-chip").forEach((b) => {
        b.addEventListener("click", () => {
          state.scheduleSlotFilter = b.dataset.ss;
          renderScheduleTab();
        });
      });
    }

    const fls = ["전체", ...((data.floors && data.floors.length) ? data.floors : ["2층", "6층", "7층", "별관"])];
    if (floorChips) {
      floorChips.style.gridTemplateColumns = `repeat(${fls.length}, 1fr)`;
      floorChips.innerHTML = fls
        .map((fl) => `<button type="button" class="floor-chip ${state.scheduleFloorFilter === fl ? "active" : ""}" data-sf="${esc(fl)}">${esc(fl)}</button>`)
        .join("");
      floorChips.querySelectorAll(".floor-chip").forEach((b) => {
        b.addEventListener("click", () => {
          state.scheduleFloorFilter = b.dataset.sf;
          renderScheduleTab();
        });
      });
    }

    const kw = ($("scheduleSearchInput") ? $("scheduleSearchInput").value : "").trim().toLowerCase();
    const list = (data.classes || []).filter((c) => {
      if (state.scheduleSlotFilter !== "전체" && c.시간대구분 !== state.scheduleSlotFilter) return false;
      if (state.scheduleFloorFilter !== "전체" && c.층 !== state.scheduleFloorFilter) return false;
      if (state.scheduleSetupOnlyPending) {
        const isCanceled = String(c.비고 || "").includes("휴강");
        const isDone = Boolean(c.setup_status && c.setup_status.completed);
        if (!c.setup_guide || isCanceled || isDone) return false;
      }
      if (kw) {
        const setupNote = (c.setup_guide && c.setup_guide.raw_note) ? c.setup_guide.raw_note : "";
        const attEmailTxt = c.attendance_email_info
          ? `${c.attendance_email_info.display_emails || ""} ${(c.attendance_email_info.emails || []).join(" ")} ${c.attendance_email_info.note || ""}`
          : "";
        const matTxt = c.material_info ? `${c.material_info.material_type || ""} ${c.material_info.to_assistant || ""} 자료` : "";
        const hay = `${c.선생님 || ""} ${c.강의실_표준 || ""} ${c.강의실 || ""} ${c.과목 || ""} ${c.비고 || ""} ${c.층 || ""} ${setupNote} ${attEmailTxt} ${matTxt}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    if (summaryEl) {
      const aeSum = data.attendance_email_summary || {};
      const aeTag = Number(aeSum.linked || 0) > 0 ? ` · 📧 출석부메일 ${aeSum.linked}건` : "";
      const matSum = data.material_summary || {};
      const matTag = Number(matSum.matched_count || 0) > 0 ? ` · 📚 자료 ${matSum.matched_count}건` : "";
      const asstTag = Number(matSum.assistant_matched_count || 0) > 0 ? ` · 👤 지정조교 ${matSum.assistant_matched_count}건` : "";
      summaryEl.textContent = `${data.target_date_label || data.target_date} 수업 ${list.length}건 (전체 ${data.today_count || 0}건 · 진행중 ${data.live_count || 0}건${aeTag}${matTag}${asstTag})`;
    }
    const setupBanner = $("scheduleSetupBanner");
    if (setupBanner) {
      const ssSum = data.setup_summary || {};
      if (Number(ssSum.total || 0) > 0) {
        setupBanner.innerHTML = `
          <span>🧰 <b>조교 수업세팅</b>: 완료 <b style="color:#166534;">${ssSum.completed || 0}</b> / ${ssSum.total}건 · 미세팅 <b style="color:#B45309;">${ssSum.pending || 0}건</b> (특이사항 ${ssSum.special_count || 0}건)</span>
          <button type="button" id="btnToggleSetupPending" class="hvac-mini-btn ${state.scheduleSetupOnlyPending ? "on" : ""}" style="min-height:26px;padding:0 8px;font-size:11px;">${state.scheduleSetupOnlyPending ? "✅ 미세팅만 보기 ON" : "🔍 미세팅만 보기"}</button>
        `;
        setupBanner.classList.remove("hidden");
        const togBtn = $("btnToggleSetupPending");
        if (togBtn) {
          togBtn.addEventListener("click", () => {
            state.scheduleSetupOnlyPending = !state.scheduleSetupOnlyPending;
            renderScheduleTab();
          });
        }
      } else {
        setupBanner.classList.add("hidden");
        setupBanner.textContent = "";
      }
    }

    if (!list.length) {
      box.innerHTML = `<div class="card" style="text-align:center;padding:22px;color:#64748B;">해당 날짜 · 조건에 배정된 수업이 없습니다.</div>`;
    } else {
      const statusLabel = {
        live: "🟢 진행중",
        upcoming: "🕒 예정",
        ended: "종료",
        scheduled: "배정",
      };
      box.innerHTML = list
        .map((c) => {
          const stKey = c.status || "scheduled";
          const stTxt = statusLabel[stKey] || "배정";
          const pInfo = resolvePortrait(c.선생님);
          const avatarHtml = pInfo
            ? `<img class="sched-avatar${pInfo.isGroup ? " is-group" : ""}" src="${pInfo.src}" alt="${esc(c.선생님 || "")}" loading="lazy" />`
            : "";
          const tagsHtml = classifyClassBadges(c);
          const isCanceled = String(c.비고 || "").includes("휴강");
          return `
            <div class="sched-card ${esc(stKey)}${isCanceled ? " is-canceled" : ""}">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:5px;">
                <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
                  <span class="sched-room-badge">${esc(c.강의실_표준 || c.강의실 || "-")}</span>
                  <span class="sched-slot-badge">${esc(c.시간대구분 || "-")}</span>
                  ${c.층 ? `<span style="font-size:11.5px;font-weight:700;color:#475569;">${esc(c.층)}</span>` : ""}
                  ${tagsHtml}
                </div>
                <span class="sched-live-badge ${esc(stKey)}">${esc(stTxt)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:8px;font-size:15px;font-weight:800;color:#0F172A;">
                ${avatarHtml}
                <span>${esc(c.과목 || "단과")} · ${esc(c.선생님 || "-")}</span>
              </div>
              <div style="font-size:12.5px;color:#334155;margin-top:3px;">
                🕒 <b>${esc(c.수업시간 || "시간 미지정")}</b>${c.비고 ? ` &nbsp;│&nbsp; <span style="color:#B45309;font-weight:700;">${esc(c.비고)}</span>` : ""}
              </div>
              ${(() => {
                const sg = c.setup_guide;
                if (!sg || isCanceled) return "";
                const sst = c.setup_status || {};
                const isDone = Boolean(sst.completed);
                const pills = (sg.summary_badges || [])
                  .map((b) => `<span class="setup-pill ${esc(b.tone || "slate")}">${esc(b.text || "")}</span>`)
                  .join("");
                const doneMeta = isDone
                  ? `<span style="font-size:11px;font-weight:800;color:#166534;">✅ 세팅완료 (${esc(sst.actor || "-")} · ${esc(String(sst.completed_at || "").slice(11, 16))})</span>`
                  : `<span style="font-size:11px;font-weight:800;color:${sg.has_special ? "#92400E" : "#475569"};">🧰 ${sg.has_special ? "세팅 특이사항 확인 필요" : "기본 세팅 진행"}</span>`;
                return `
                  <div class="sched-setup-box ${isDone ? "is-done" : (sg.has_special ? "has-special" : "")}">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px;">
                      ${doneMeta}
                      <button type="button" class="hvac-mini-btn ${isDone ? "on" : ""} sched-setup-btn" style="min-height:26px;padding:0 9px;font-size:11px;flex-shrink:0;" data-setup-id="${esc(c.setup_id || "")}">${isDone ? "✅ 세팅확인·수정" : "🧰 수업세팅 진행"}</button>
                    </div>
                    ${pills ? `<div class="setup-pill-row">${pills}</div>` : ""}
                    <div style="font-size:11.5px;color:#1E293B;line-height:1.4;white-space:pre-line;">${esc(sg.display_note || "")}</div>
                    ${sst.memo ? `<div style="font-size:11px;color:#047857;margin-top:3px;">📝 ${esc(sst.memo)}</div>` : ""}
                  </div>`;
              })()}
              ${(() => {
                if (isCanceled) return "";
                const asstName = String(c.assigned_assistant || (c.material_info && c.material_info.to_assistant) || "").trim();
                const matType = String((c.material_info && c.material_info.material_type) || "").trim();
                if (!asstName) {
                  if (!c.setup_id) return "";
                  return `<div class="sched-asst-box is-missing">
                    <span>👤 <b>지정조교:</b> 미배정 (TO시트 공란)</span>
                    ${matType ? `<span>📚 자료 ${esc(matType)}</span>` : ""}
                  </div>`;
                }
                return `<div class="sched-asst-box">
                  <span>👤 <b>지정조교:</b> ${esc(asstName)}</span>
                  ${matType ? `<span>📚 자료 ${esc(matType)}</span>` : ""}
                </div>`;
              })()}
              ${(() => {
                const ae = c.attendance_email_info;
                if (!ae) return "";
                const emList = Array.isArray(ae.emails) ? ae.emails : [];
                if (!ae.has_email || !emList.length) {
                  return `<div class="sched-email-box is-missing">
                    <div class="sched-email-head">
                      <span>📧 <b>출석부 전송 메일:</b> ${ae.matched ? "시트 공란 (미등록)" : "시트 미등록"}</span>
                    </div>
                  </div>`;
                }
                const joinedEmails = emList.join(", ");
                const subjTxt = `${data.target_date_label || data.target_date || ""} ${c.선생님 || ""}T 출석부`;
                const mailHref = `mailto:${emList.map((x) => encodeURIComponent(x)).join(",")}?subject=${encodeURIComponent(subjTxt)}`;
                const verTag = ae.version && ae.version !== "2027" ? ` <span style="font-size:10px;color:#64748B;">(${esc(ae.version)})</span>` : "";
                return `<div class="sched-email-box">
                  <div class="sched-email-head">
                    <span>📧 <b>출석부 메일 (${emList.length}건)</b>${verTag}</span>
                    <div style="display:flex;gap:4px;">
                      <button type="button" class="hvac-mini-btn sched-copy-email-btn" style="min-height:24px;padding:0 7px;font-size:10.5px;" data-emails="${esc(joinedEmails)}" data-teacher="${esc(c.선생님 || "")}">📋 복사</button>
                      <a href="${esc(mailHref)}" class="hvac-mini-btn" style="min-height:24px;padding:0 7px;font-size:10.5px;text-decoration:none;display:inline-flex;align-items:center;">✉️ 메일</a>
                    </div>
                  </div>
                  <div class="sched-email-addr">${esc(ae.display_emails || joinedEmails)}</div>
                  ${ae.note ? `<div class="sched-email-note">⚠️ ${esc(ae.note)}</div>` : ""}
                </div>`;
              })()}
              ${
                c.hvac_info
                  ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-top:7px;padding-top:6px;border-top:1px dashed #E2E8F0;font-size:11.5px;">
                      <span>❄️ <b>${c.hvac_info.avg_temp ?? "-"}°C</b> · 가동 <b style="color:${c.hvac_info.on_count > 0 ? "#166534" : "#64748B"};">${c.hvac_info.on_count}/${c.hvac_info.total}대</b></span>
                      <div style="display:flex;gap:4px;">
                        <button type="button" class="hvac-mini-btn on sched-hvac-btn" style="min-height:28px;padding:0 8px;font-size:11px;" data-act="ON" data-room="${esc(c.hvac_info.room)}" data-ids='${esc(JSON.stringify(c.hvac_info.unit_ids || []))}'>❄️ 예냉ON</button>
                        <button type="button" class="hvac-mini-btn off sched-hvac-btn" style="min-height:28px;padding:0 8px;font-size:11px;" data-act="OFF" data-room="${esc(c.hvac_info.room)}" data-ids='${esc(JSON.stringify(c.hvac_info.unit_ids || []))}'>⏹️ OFF</button>
                      </div>
                    </div>`
                  : ""
              }
            </div>`;
        })
        .join("");

      box.querySelectorAll(".sched-hvac-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const act = btn.dataset.act;
          const room = btn.dataset.room;
          const ids = JSON.parse(btn.dataset.ids || "[]");
          if (!confirm(`[${room}] 에어컨 ${ids.length}대 전원을 ${act} 할까요?`)) return;
          submitHvacControl(ids, `${room} 수업준비 ${act}`, { power: act });
        });
      });

      box.querySelectorAll(".sched-setup-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sid = (btn.dataset.setupId || "").trim();
          const clsObj = (data.classes || []).find((x) => String(x.setup_id || "") === sid);
          if (clsObj) openClassSetupModal(clsObj);
        });
      });

      box.querySelectorAll(".sched-copy-email-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const emailsStr = (btn.dataset.emails || "").trim();
          const tNm = (btn.dataset.teacher || "").trim();
          if (!emailsStr) return;
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(emailsStr);
            } else {
              const ta = document.createElement("textarea");
              ta.value = emailsStr;
              document.body.appendChild(ta);
              ta.select();
              document.execCommand("copy");
              document.body.removeChild(ta);
            }
            showToast(`📧 ${tNm ? tNm + " " : ""}출석부 메일 복사됨: ${emailsStr}`);
          } catch {
            prompt(`${tNm ? tNm + " " : ""}출석부 전송 메일주소 (복사해 주세요)`, emailsStr);
          }
        });
      });
    }

    if (emptyBody && data.empty_rooms_by_slot) {
      const kstHour = Number(String(data.server_time_kst || "").slice(11, 13));
      const nowSlot = !isNaN(kstHour) ? (kstHour < 13 ? "오전" : (kstHour < 18 ? "오후" : "저녁")) : "";
      const slotOrder = ["오전", "오후", "저녁"];
      emptyBody.innerHTML = slotOrder
        .map((sl) => {
          const isNow = sl === nowSlot;
          const rms = data.empty_rooms_by_slot[sl] || [];
          const chips = rms.length
            ? rms.map((r) => `<span class="sched-empty-chip${isNow ? " is-now" : ""}">${esc(r)}</span>`).join("")
            : `<span style="color:#94A3B8;">여유 강의실 없음</span>`;
          return `<div style="margin-bottom:6px;"><b>${sl}${isNow ? " <span style='color:#166534;font-size:11px;'>(현재 추천 공실)</span>" : ""}:</b> ${chips}</div>`;
        })
        .join("");
    }
  }

  function openClassSetupModal(clsObj) {
    state.setupModalClass = clsObj;
    const modal = $("classSetupModal");
    if (!modal || !clsObj) return;
    const sg = clsObj.setup_guide || {};
    const sst = clsObj.setup_status || {};
    const room = clsObj.강의실_표준 || clsObj.강의실 || "-";
    const tName = clsObj.선생님 || "-";
    const subj = clsObj.과목 || "단과";
    const cTime = clsObj.수업시간 || "";
    if ($("classSetupModalTitle")) {
      $("classSetupModalTitle").textContent = `🧰 ${room} · ${tName} 수업세팅`;
    }
    if ($("classSetupModalMeta")) {
      $("classSetupModalMeta").textContent = `${state.scheduleData?.target_date_label || ""} ${clsObj.시간대구분 || ""} · ${subj} · ${cTime}`;
    }
    const baseRules = (state.scheduleData?.setup_summary?.base_rule_lines) || [
      "*기본 세팅값 : 빔/노트북 (리모컨+포인터+충전기는 세트), 생수 2병, 지우개, 분필 3세트(흰5/빨3/노3/파3)",
      "*개인 지참 품목 제외하고 세팅 (단, 개인 노트북은 노트북 외 나머지 전부 세팅 필수)",
    ];
    if ($("setupBaseRuleBox")) {
      $("setupBaseRuleBox").innerHTML = baseRules.map((ln) => esc(ln)).join("<br/>");
    }
    const matBox = $("setupMaterialBox");
    if (matBox) {
      const mi = clsObj.material_info;
      if (mi && mi.material_type) {
        const taPart = mi.to_assistant ? ` · 담당조교 ${esc(mi.to_assistant)}` : "";
        const tabPart = mi.tab_name ? ` <span style="font-size:10.5px;color:#475569;font-weight:600;">(TO ${esc(mi.tab_name)})</span>` : "";
        matBox.innerHTML = `📚 <b>수업 자료종류:</b> ${esc(mi.material_type)}${taPart}${tabPart}`;
        matBox.classList.remove("hidden");
      } else {
        matBox.classList.add("hidden");
        matBox.innerHTML = "";
      }
    }
    const emailBox = $("setupAttendanceEmailBox");
    if (emailBox) {
      const ae = clsObj.attendance_email_info;
      if (ae && ae.has_email && (ae.emails || []).length) {
        const joined = ae.emails.join(", ");
        emailBox.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <b>📧 출석부 전송 메일 (${ae.emails.length}건)</b>
            <button type="button" id="btnModalCopyAttEmail" class="hvac-mini-btn" style="min-height:24px;padding:0 8px;font-size:10.5px;">📋 복사</button>
          </div>
          <div class="sched-email-addr">${esc(ae.display_emails || joined)}</div>
          ${ae.note ? `<div class="sched-email-note">⚠️ ${esc(ae.note)}</div>` : ""}
        `;
        emailBox.classList.remove("hidden");
        const cpBtn = $("btnModalCopyAttEmail");
        if (cpBtn) {
          cpBtn.addEventListener("click", async () => {
            try {
              if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(joined);
                showToast(`📧 메일 복사됨: ${joined}`);
              }
            } catch {
              prompt("출석부 메일주소", joined);
            }
          });
        }
      } else if (ae) {
        emailBox.innerHTML = `📧 <b>출석부 전송 메일:</b> ${ae.matched ? "시트 공란 (미등록)" : "시트 미등록"}`;
        emailBox.classList.remove("hidden");
      } else {
        emailBox.classList.add("hidden");
        emailBox.innerHTML = "";
      }
    }
    const qHvac = $("setupQuickHvacWrap");
    const hasClassroomHvac = Boolean(clsObj.hvac_info && (clsObj.hvac_info.unit_ids || []).length);
    if (qHvac) {
      if (hasClassroomHvac) {
        qHvac.classList.remove("hidden");
        const qBtn = $("btnSetupQuickHvacOn");
        if (qBtn) {
          qBtn.textContent = sg.needs_hvac_ac
            ? "❄️ 이 강의실 실내기 예냉 ON (요청사항 반영)"
            : `❄️ ${clsObj.hvac_info.room || room} 실내기 예냉 ON (${clsObj.hvac_info.on_count || 0}/${clsObj.hvac_info.total || 0}대 가동중)`;
        }
      } else {
        qHvac.classList.add("hidden");
      }
    }
    if ($("btnSetupSaveAndHvacOn")) {
      $("btnSetupSaveAndHvacOn").classList.toggle("hidden", !hasClassroomHvac);
    }

    const prevChecked = new Set(Array.isArray(sst.checked_items) ? sst.checked_items : []);
    const isDone = Boolean(sst.completed);
    const body = $("setupChecklistBody");
    if (body) {
      const baseHtml = (sg.base_items || []).map((it) => {
        const isExcl = Boolean(it.excluded);
        const chkAttr = (isDone && !isExcl && (prevChecked.size === 0 || prevChecked.has(it.id))) ? "checked" : "";
        return `
          <label class="setup-check-row ${isExcl ? "is-excluded" : ""}">
            <input type="checkbox" value="${esc(it.id)}" data-label="${esc(it.label)}" ${isExcl ? "disabled" : ""} ${chkAttr} />
            <div style="flex:1;font-size:12px;">
              <div style="font-weight:800;color:${isExcl ? "#64748B" : "#0F172A"};${isExcl ? "text-decoration:line-through;" : ""}">${esc(it.label)}</div>
              <div style="font-size:11px;color:${isExcl ? "#B91C1C" : "#475569"};font-weight:700;">${isExcl ? "⛔ " : "• "}${esc(it.status_note || "")}</div>
            </div>
          </label>`;
      }).join("");

      const spHtml = (sg.special_items || []).map((it) => {
        const chkAttr = (isDone && (prevChecked.size === 0 || prevChecked.has(it.id))) ? "checked" : "";
        return `
          <label class="setup-check-row is-special">
            <input type="checkbox" value="${esc(it.id)}" data-label="${esc(it.label)}" ${chkAttr} />
            <div style="flex:1;font-size:12px;">
              <div style="font-weight:800;color:#92400E;">★ ${esc(it.label)}</div>
            </div>
          </label>`;
      }).join("");

      const isLiveSetupRoom = String(room || "").includes("별관") || String(clsObj.층 || "").includes("별관") || String(clsObj.비고 || "").includes("라이브");
      const liveCheckHtml = isLiveSetupRoom
        ? `
          <label class="setup-check-row is-special">
            <input type="checkbox" value="sp_live_stream" data-label="🎥 라이브 중계 송출·카메라/음향 사전 점검" ${(isDone && (prevChecked.size === 0 || prevChecked.has("sp_live_stream"))) ? "checked" : ""} />
            <div style="flex:1;font-size:12px;">
              <div style="font-weight:800;color:#6D28D9;">🎥 라이브 중계 송출 · 카메라/오디오/모니터 점검</div>
              <div style="font-size:11px;color:#475569;font-weight:700;">• 별관·라이브 연동 수업 사전 송출 확인</div>
            </div>
          </label>`
        : "";

      body.innerHTML = baseHtml + spHtml + liveCheckHtml;
    }

    if ($("setupMemoInput")) $("setupMemoInput").value = sst.memo || "";
    if ($("setupStatusNote")) {
      $("setupStatusNote").textContent = isDone
        ? `✅ 완료 기록: ${sst.actor || "-"} (${sst.completed_at || ""})`
        : "";
    }
    if ($("btnSetupUndo")) {
      $("btnSetupUndo").classList.toggle("hidden", !isDone);
    }
    modal.classList.remove("hidden");
  }

  async function submitClassSetupModal(completed, alsoHvacOn = false) {
    const clsObj = state.setupModalClass;
    if (!clsObj) return;
    const actor = (state.userName || $("auditorNameInput")?.value || "").trim();
    if (!isValidRealName(actor)) {
      openAuthModal(true);
      showToast("⚠️ 세팅 완료 저장 전 작업자 실명을 먼저 등록해 주세요.");
      return;
    }
    const checkedIds = [];
    document.querySelectorAll("#setupChecklistBody input[type='checkbox']:not(:disabled):checked").forEach((chk) => {
      checkedIds.push(chk.value);
    });
    const memo = ($("setupMemoInput")?.value || "").trim();
    const targetD = state.scheduleData?.target_date || state.scheduleDate || getTodayKstIso();

    try {
      const resp = await apiFetch("/api/schedule/setup-complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_date: targetD,
          time_slot: clsObj.시간대구분 || "",
          class_time: clsObj.수업시간 || "",
          room: clsObj.강의실_표준 || clsObj.강의실 || "",
          teacher_name: clsObj.선생님 || "",
          subject: clsObj.과목 || "",
          actor,
          completed: Boolean(completed),
          checked_items: checkedIds,
          memo,
        }),
      });
      clsObj.setup_status = resp.setup_status || { completed: Boolean(completed), actor, memo };
      // Recompute setup summary in state so UI updates immediately without extra network roundtrip
      if (state.scheduleData && Array.isArray(state.scheduleData.classes)) {
        let tot = 0, done = 0, sp = 0;
        state.scheduleData.classes.forEach((c) => {
          const isCanc = String(c.비고 || "").includes("휴강");
          if (c.setup_guide && !isCanc) {
            tot += 1;
            if (c.setup_guide.has_special) sp += 1;
            if (c.setup_status && c.setup_status.completed) done += 1;
          }
        });
        state.scheduleData.setup_summary = {
          ...(state.scheduleData.setup_summary || {}),
          total: tot,
          completed: done,
          pending: Math.max(0, tot - done),
          special_count: sp,
        };
      }
      $("classSetupModal")?.classList.add("hidden");
      renderScheduleTab();
      if (completed && alsoHvacOn && clsObj.hvac_info && (clsObj.hvac_info.unit_ids || []).length) {
        const rmLbl = clsObj.hvac_info.room || clsObj.강의실_표준 || "";
        await submitHvacControl(clsObj.hvac_info.unit_ids, `${rmLbl} 수업세팅 완료+예냉 ON`, { power: "ON" });
        showToast("✅ 수업세팅 완료 저장 & 실내기 예냉 ON 전송 완료");
      } else {
        showToast(resp.message || "✅ 수업세팅 상태 저장 완료");
      }
    } catch (err) {
      alert(`❌ 저장 실패: ${err.message}`);
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 6: 직원·조교 전용 에어컨 원격 관제 (Lazy Load · 원격 큐)
  // ---------------------------------------------------------------------------
  async function loadHvacStatus(forceRefresh = false) {
    if (!state.authenticated) {
      openAuthModal();
      return;
    }
    const box = $("hvacGroupsContainer");
    if (box && !state.hvacData) {
      box.innerHTML = `<div class="card" style="text-align:center;color:#64748B;padding:20px;">❄️ 전 층 에어컨 상태를 불러오는 중...</div>`;
    }
    try {
      const res = await apiFetch(`/api/hvac/status?refresh=${forceRefresh ? "true" : "false"}`);
      state.hvacData = res;
      state.hvacLoaded = true;
      state.hvacLoadedAt = Date.now();
      if (Array.isArray(res.controller_schedules)) {
        state.hvacControllerSchedules = res.controller_schedules;
      }
      renderHvacTab();
      loadHvacSchedules(true);
    } catch (err) {
      if (box) {
        box.innerHTML = `<div class="card" style="color:#DC2626;font-weight:700;">❌ 에어컨 상태 조회 실패: ${esc(err.message)}</div>`;
      }
    }
  }

  function renderHvacJobsBanner() {
    const banner = $("hvacCmdBanner");
    if (!banner) return;
    const jobs = state.hvacActiveJobs || [];
    if (!jobs.length) {
      banner.classList.add("hidden");
      return;
    }
    banner.classList.remove("hidden");
    const pendingJobs = jobs.filter((j) => j.status === "PENDING");
    const lines = jobs.slice(-4).reverse().map((j) => {
      if (j.status === "DONE") {
        return `✅ <b>[${esc(j.label)}]</b> 완료 (${esc(j.executedAt || "")}) · ${esc(j.result || "")}`;
      }
      if (j.status === "ERROR") {
        return `❌ <b>[${esc(j.label)}]</b> 확인필요 · ${esc(j.result || "")}`;
      }
      if (j.status === "TIMEOUT") {
        return `⏱️ <b>[${esc(j.label)}]</b> 지연 대기중 (${esc(j.commandId)}) — 우측 🔄 버튼으로 확인`;
      }
      const elapsedSec = Math.max(0, Math.round((Date.now() - j.startedAt) / 1000));
      return `📡 <b>[${esc(j.label)}]</b> 학원 PC 실행/검증중... (${elapsedSec}초)`;
    });
    const head = pendingJobs.length > 0
      ? `<div style="margin-bottom:4px;font-size:11.5px;color:#1E3A8A;">⏳ 진행중 ${pendingJobs.length}건 · 최근 요청 ${jobs.length}건</div>`
      : "";
    banner.innerHTML = `${head}${lines.map((l) => `<div style="margin-top:2px;line-height:1.4;">${l}</div>`).join("")}`;
  }

  async function submitHvacControl(unitIds, summaryLabel, payload) {
    if (!state.authenticated) {
      openAuthModal();
      return;
    }
    const actor = (state.userName || $("auditorNameInput")?.value || "").trim();
    if (!isValidRealName(actor)) {
      openAuthModal(true);
      showToast("⚠️ 원격 제어 전 작업자 실명(2자 이상)을 먼저 등록해 주세요.");
      return;
    }
    if (!unitIds || !unitIds.length) {
      showToast("⚠️ 제어할 에어컨 기기가 없습니다.");
      return;
    }
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const targetUnits = allUnits.filter((u) => unitIds.includes(u.id));
    if (targetUnits.length && targetUnits.every((u) => u.is_offline)) {
      const okOff = confirm(`⚠️ [${summaryLabel}] 대상 기기(${targetUnits.length}대)가 현재 중앙제어기 연결불가 상태입니다.\n네트워크 응답이 지연/실패할 수 있습니다. 그래도 전송할까요?`);
      if (!okOff) return;
    }
    const targetKey = `${[...unitIds].sort().join(",")}::${JSON.stringify(payload || {})}`;
    if ((state.hvacActiveJobs || []).some((j) => j.status === "PENDING" && j.targetKey === targetKey)) {
      showToast(`ℹ️ [${summaryLabel}] 제어 명령이 이미 실행 대기중입니다.`);
      renderHvacJobsBanner();
      return;
    }
    const banner = $("hvacCmdBanner");
    if (banner) {
      banner.classList.remove("hidden");
      banner.textContent = `⏳ [${summaryLabel}] 원격 제어 명령을 등록하는 중...`;
    }
    try {
      const res = await apiFetch("/api/hvac/control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          actor,
          target_summary: summaryLabel,
          unit_ids: unitIds,
          power: payload.power || null,
          mode: payload.mode || null,
          settemp: payload.settemp !== undefined && payload.settemp !== null && payload.settemp !== "" ? Number(payload.settemp) : null,
          fanspeed: payload.fanspeed || null,
        }),
      });
      if (!(state.hvacActiveJobs || []).some((j) => j.commandId === res.command_id)) {
        const actLbl = payload.power
          ? String(payload.power).toUpperCase()
          : (payload.settemp !== undefined && payload.settemp !== null && payload.settemp !== ""
              ? `${payload.settemp}°C`
              : (payload.mode || "설정"));
        state.hvacActiveJobs.push({
          commandId: res.command_id,
          label: summaryLabel,
          targetKey,
          unitIds: [...unitIds],
          actionLabel: actLbl,
          startedAt: Date.now(),
          status: "PENDING",
          executedAt: "",
          result: "",
        });
        if (state.hvacActiveJobs.length > 8) {
          state.hvacActiveJobs = state.hvacActiveJobs.slice(-8);
        }
      }
      renderHvacJobsBanner();
      if (state.hvacData) renderHvacTab();
      showToast(`❄️ [${summaryLabel}] 제어 명령 접수됨`);
      scheduleHvacJobsPoll();
    } catch (err) {
      if (banner) {
        banner.classList.remove("hidden");
        banner.textContent = `❌ 제어 요청 실패: ${err.message}`;
      }
      showToast(`❌ ${err.message}`);
    }
  }

  function getPendingHvacActionLabel(unitId) {
    const uid = String(unitId || "").trim();
    if (!uid) return "";
    const pending = (state.hvacActiveJobs || []).filter((j) => j.status === "PENDING");
    for (let i = pending.length - 1; i >= 0; i -= 1) {
      const ids = Array.isArray(pending[i].unitIds) ? pending[i].unitIds : [];
      if (ids.includes(uid) || ids.includes("__ALL_ON__") || ids.includes("__ALL_FORCE__")) {
        return String(pending[i].actionLabel || "제어");
      }
    }
    return "";
  }

  function ensureHvacAutoRefreshTimer() {
    if (state.hvacAutoRefreshTimer) return;
    state.hvacAutoRefreshTimer = setInterval(() => {
      if (state.tab !== "hvac" || !state.authenticated || document.hidden || state.hvacSelectMode) return;
      if ((state.hvacActiveJobs || []).some((j) => j.status === "PENDING")) return;
      loadHvacStatus(false);
    }, 30000);
  }

  function scheduleHvacJobsPoll() {
    if (state.hvacPollTimer) return;
    const pendingJobs = (state.hvacActiveJobs || []).filter((j) => j.status === "PENDING");
    if (!pendingJobs.length) return;
    renderHvacJobsBanner();
    state.hvacPollTimer = setTimeout(async () => {
      state.hvacPollTimer = null;
      const curPending = (state.hvacActiveJobs || []).filter((j) => j.status === "PENDING");
      if (!curPending.length) return;
      let anyFinished = false;
      await Promise.all(
        curPending.map(async (job) => {
          if (Date.now() - job.startedAt > 120000) {
            job.status = "TIMEOUT";
            return;
          }
          try {
            const st = await apiFetch(`/api/hvac/command/${encodeURIComponent(job.commandId)}`);
            if (st.status === "DONE" || st.status === "ERROR") {
              job.status = st.status;
              job.executedAt = st.executed_at || "";
              job.result = st.result || "";
              anyFinished = true;
            }
          } catch {
            // transient poll error ignored until budget expires
          }
        })
      );
      renderHvacJobsBanner();
      if (anyFinished) {
        loadHvacStatus(true);
        if (state.hvacFollowupTimer) clearTimeout(state.hvacFollowupTimer);
        state.hvacFollowupTimer = setTimeout(() => {
          state.hvacFollowupTimer = null;
          if (state.tab === "hvac" && state.authenticated && !document.hidden) {
            loadHvacStatus(true);
          }
        }, 5000);
      }
      if ((state.hvacActiveJobs || []).some((j) => j.status === "PENDING")) {
        scheduleHvacJobsPoll();
      }
    }, 1500);
  }

  function isHvacClassroomGroup(fl, grp) {
    const f = String(fl || "").trim();
    const g = String(grp || "").trim();
    if (!g) return false;
    if (f === "4층") return false;
    if (g.includes("교무") || g.includes("사무") || g.includes("복사실") || g.includes("복도") || g.includes("로비") || g.includes("화장실")) {
      return false;
    }
    if (f === "별관") return /^별관\s*60[12]호$/.test(g);
    return /(?:^|\s)(?:20[1-4]|60[1-3]|70[1-4])호$/.test(g);
  }

  function syncHvacMultiBar() {
    const bar = $("hvacMultiBar");
    const cntEl = $("hvacMultiCount");
    const selBtn = $("btnHvacSelectMode");
    const selList = Array.isArray(state.hvacSelectedIds) ? state.hvacSelectedIds : [];
    if (selBtn) {
      selBtn.classList.toggle("active", Boolean(state.hvacSelectMode));
      selBtn.textContent = state.hvacSelectMode ? "☑️ 선택중" : "☑️ 선택";
    }
    if (!bar) return;
    const show = state.tab === "hvac" && state.authenticated && Boolean(state.hvacSelectMode) && selList.length > 0;
    bar.classList.toggle("hidden", !show);
    if (cntEl) cntEl.textContent = `${selList.length}대 선택됨`;
  }

  function openHvacBatchModal() {
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const selSet = new Set(state.hvacSelectedIds || []);
    const picked = allUnits.filter((u) => selSet.has(u.id));
    if (!picked.length) {
      showToast("⚠️ 먼저 제어할 기기를 선택해 주세요.");
      return;
    }
    const indoorCnt = picked.filter((u) => String(u.unit_type || "") !== "전열교환기").length;
    const ventCnt = picked.filter((u) => String(u.unit_type || "") === "전열교환기").length;
    const onlyVent = ventCnt > 0 && indoorCnt === 0;
    const onlyIndoor = indoorCnt > 0 && ventCnt === 0;

    if ($("hvacBatchModalMeta")) {
      const sampleNames = picked.slice(0, 3).map((u) => u.name).join(", ");
      const moreTxt = picked.length > 3 ? ` 외 ${picked.length - 3}대` : "";
      $("hvacBatchModalMeta").textContent = `총 ${picked.length}대 (실내기 ${indoorCnt} · 전열교환기 ${ventCnt}) — ${sampleNames}${moreTxt}`;
    }
    if ($("hvacBatchPowerSel")) $("hvacBatchPowerSel").value = "";
    const modeSel = $("hvacBatchModeSel");
    if (modeSel) {
      const modeOpts = onlyVent
        ? [["", "모드유지"], ["전열환기", "전열환기"], ["일반환기", "일반환기"], ["자동환기", "자동환기"]]
        : onlyIndoor
          ? [["", "모드유지"], ["냉방", "냉방"], ["난방", "난방"], ["송풍", "송풍"], ["자동", "자동"]]
          : [["", "모드유지"], ["냉방", "냉방"], ["난방", "난방"], ["송풍", "송풍"], ["자동", "자동"], ["전열환기", "전열환기"], ["일반환기", "일반환기"]];
      modeSel.innerHTML = modeOpts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
      modeSel.value = "";
    }
    const tempWrap = $("hvacBatchTempWrap");
    const tempSel = $("hvacBatchTempSel");
    if (tempWrap) tempWrap.classList.toggle("hidden", onlyVent);
    if (tempSel) {
      const tOpts = [`<option value="">온도유지</option>`];
      for (let t = 18; t <= 30; t += 0.5) {
        const val = Number.isInteger(t) ? String(t) : t.toFixed(1);
        tOpts.push(`<option value="${val}">${val}°C</option>`);
      }
      tempSel.innerHTML = tOpts.join("");
      tempSel.value = "";
    }
    const fanSel = $("hvacBatchFanSel");
    if (fanSel) {
      const fanOpts = onlyIndoor
        ? [["", "풍량유지"], ["약", "약"], ["중", "중"], ["강", "강"], ["자동", "자동"]]
        : [["", "풍량유지"], ["약", "약"], ["중", "중"], ["강", "강"], ["자동", "자동"], ["파워", "파워(환기)"]];
      fanSel.innerHTML = fanOpts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
      fanSel.value = "";
    }
    if ($("hvacBatchMixedHint")) {
      $("hvacBatchMixedHint").classList.toggle("hidden", !(indoorCnt > 0 && ventCnt > 0));
    }
    $("hvacBatchModal")?.classList.remove("hidden");
  }

  async function submitHvacBatchModal() {
    const ids = [...(state.hvacSelectedIds || [])];
    if (!ids.length) return;
    const pwr = $("hvacBatchPowerSel")?.value || "";
    const mode = $("hvacBatchModeSel")?.value || "";
    const temp = $("hvacBatchTempSel")?.value || "";
    const fan = $("hvacBatchFanSel")?.value || "";
    if (!pwr && !mode && !temp && !fan) {
      showToast("변경할 항목을 1개 이상 선택해 주세요.");
      return;
    }
    const desc = [pwr || null, mode || null, temp ? `${temp}°C` : null, fan ? `풍량 ${fan}` : null].filter(Boolean).join(" · ");
    if (!confirm(`선택한 ${ids.length}대에 [${desc}] 설정을 일괄 적용할까요?`)) return;
    $("hvacBatchModal")?.classList.add("hidden");
    await submitHvacControl(ids, `선택 ${ids.length}대(${desc})`, {
      power: pwr || null,
      mode: mode || null,
      settemp: temp || null,
      fanspeed: fan || null,
    });
  }

  function renderHvacTab() {
    const data = state.hvacData;
    const kpiEl = $("hvacKpiBar");
    const flChips = $("hvacFloorChips");
    const syncBadge = $("hvacSyncBadge");
    const box = $("hvacGroupsContainer");
    const histBody = $("hvacCmdHistoryBody");
    if (!box || !data) return;

    if (syncBadge) {
      syncBadge.textContent = `${data.fetched_at || "-"}`;
    }
    const warnBanner = $("hvacSyncWarnBanner");
    if (warnBanner) {
      if (data.stale_warning) {
        warnBanner.classList.remove("hidden");
        const ageMin = data.snapshot_age_sec !== null && data.snapshot_age_sec !== undefined ? Math.floor(data.snapshot_age_sec / 60) : null;
        warnBanner.textContent = ageMin !== null
          ? `⚠️ 학원 PC(Ops Hub) 동기화가 ${ageMin}분 지연중입니다 (마지막 갱신: ${data.fetched_at}). 학원 PC 켜짐 여부를 확인하세요.`
          : `⚠️ 학원 PC(Ops Hub) 실시간 스냅샷 미연결 상태입니다 (마지막: ${data.fetched_at || "없음"}).`;
      } else {
        warnBanner.classList.add("hidden");
      }
    }
    const allUnits = data.units || [];
    const extractUnitErrCode = (u) => {
      if (!u) return "";
      if (u.error_code) return String(u.error_code).trim();
      const st = String(u.status || "");
      if (!st.includes("오류")) return "";
      const m = st.match(/오류\(([^)]+)\)/);
      return m ? m[1].trim() : "오류";
    };
    const isVentUnit = (u) => String(u?.unit_type || "").trim() === "전열교환기";
    const allIndoorUnits = allUnits.filter((u) => !isVentUnit(u));
    const allVentUnits = allUnits.filter((u) => isVentUnit(u));
    const indoorOnTotal = allIndoorUnits.filter((u) => u.power === "ON").length;
    const ventOnTotal = allVentUnits.filter((u) => u.power === "ON").length;
    const indoorErrTotal = allIndoorUnits.filter((u) => Boolean(extractUnitErrCode(u))).length;
    const ventErrTotal = allVentUnits.filter((u) => Boolean(extractUnitErrCode(u))).length;
    const totalErrUnits = indoorErrTotal + ventErrTotal;

    if (kpiEl) {
      const inErrTile = indoorErrTotal > 0 ? ` <span style="color:#DC2626;font-size:11px;">(오류 ${indoorErrTotal})</span>` : "";
      const veErrTile = ventErrTotal > 0 ? ` <span style="color:#DC2626;font-size:11px;">(오류 ${ventErrTotal})</span>` : "";
      kpiEl.innerHTML = `
        <div class="hvac-kpi-cell"><div class="hvac-kpi-val" style="color:#0369A1;">${esc(indoorOnTotal)} / ${esc(allIndoorUnits.length)}${inErrTile}</div><div class="hvac-kpi-lbl">❄️ 냉난방기 ON</div></div>
        <div class="hvac-kpi-cell"><div class="hvac-kpi-val" style="color:#0F766E;">${esc(ventOnTotal)} / ${esc(allVentUnits.length)}${veErrTile}</div><div class="hvac-kpi-lbl">🌬️ 전열교환기 ON</div></div>
        <div class="hvac-kpi-cell"><div class="hvac-kpi-val">${data.avg_temp !== null && data.avg_temp !== undefined ? `${esc(data.avg_temp)}°C` : "-"}</div><div class="hvac-kpi-lbl">평균 실내온도</div></div>`;
    }

    const devChips = $("hvacDeviceChips");
    if (devChips) {
      const devOpts = [
        { val: "전체", cls: "", label: `전체 (${allUnits.length}대)` },
        { val: "실내기", cls: "is-indoor", label: `❄️ 냉난방기 (${allIndoorUnits.length})` },
        { val: "전열교환기", cls: "is-vent", label: `🌬️ 전열교환기 (${allVentUnits.length})` },
      ];
      devChips.innerHTML = devOpts
        .map((opt) => {
          const active = state.hvacDeviceFilter === opt.val ? "active" : "";
          return `<button type="button" class="hvac-dev-chip ${opt.cls} ${active}" data-hd="${esc(opt.val)}">${esc(opt.label)}</button>`;
        })
        .join("");
      devChips.querySelectorAll(".hvac-dev-chip").forEach((b) => {
        b.addEventListener("click", () => {
          state.hvacDeviceFilter = b.dataset.hd || "전체";
          renderHvacTab();
        });
      });
    }

    const FLOOR_ORDER = { "2층": 0, "3층": 1, "4층": 2, "5층": 3, "6층": 4, "7층": 5, "별관": 6 };
    const sortFloorNames = (list) =>
      [...list].sort((a, b) => {
        const oa = Object.prototype.hasOwnProperty.call(FLOOR_ORDER, a) ? FLOOR_ORDER[a] : 99;
        const ob = Object.prototype.hasOwnProperty.call(FLOOR_ORDER, b) ? FLOOR_ORDER[b] : 99;
        if (oa !== ob) return oa - ob;
        return String(a).localeCompare(String(b), "ko");
      });

    const onGroupCount = (data.groups || []).filter((g) => Number(g.on_count || 0) > 0).length;
    const rawFloors = (data.floors && data.floors.length) ? data.floors : ["2층", "3층", "4층", "5층", "6층", "7층", "별관"];
    const baseFloors = sortFloorNames(rawFloors);
    const floors = ["전체", "🏫 강의실", `🔥 가동중(${onGroupCount})`, ...(totalErrUnits > 0 ? [`🚨 오류(${totalErrUnits})`] : []), ...baseFloors];
    if (state.hvacFloorFilter.startsWith("🚨 오류") && totalErrUnits === 0) state.hvacFloorFilter = "전체";
    if (flChips) {
      flChips.style.gridTemplateColumns = `repeat(${Math.min(floors.length, 4)}, 1fr)`;
      flChips.innerHTML = floors
        .map((fl) => {
          const isErrChip = fl.startsWith("🚨 오류");
          const isOnChip = fl.startsWith("🔥 가동중");
          const isClassChip = fl === "🏫 강의실";
          const chipVal = isErrChip ? "오류" : (isOnChip ? "가동중" : (isClassChip ? "강의실" : fl));
          const isActive = state.hvacFloorFilter === chipVal;
          let extraStyle = "";
          if (isErrChip && !isActive) {
            extraStyle = ' style="color:#B91C1C;border-color:#FCA5A5;background:#FEF2F2;"';
          } else if (isOnChip && !isActive && onGroupCount > 0) {
            extraStyle = ' style="color:#166534;border-color:#86EFAC;background:#F0FDF4;"';
          } else if (isClassChip && !isActive) {
            extraStyle = ' style="color:#1D4ED8;border-color:#93C5FD;background:#EFF6FF;"';
          }
          return `<button type="button" class="floor-chip ${isActive ? "active" : ""}" data-hf="${esc(chipVal)}"${extraStyle}>${esc(fl)}</button>`;
        })
        .join("");
      flChips.querySelectorAll(".floor-chip").forEach((b) => {
        b.addEventListener("click", () => {
          state.hvacFloorFilter = b.dataset.hf;
          renderHvacTab();
        });
      });
    }

    const oduSel = $("hvacOduFilter");
    const idleBtn = $("btnHvacIdleOff");
    if (idleBtn) {
      const idleIds = Array.isArray(data.idle_on_unit_ids) ? data.idle_on_unit_ids : [];
      if (idleIds.length > 0) {
        idleBtn.classList.remove("hidden");
        idleBtn.textContent = `🪑 공실 OFF(${idleIds.length})`;
      } else {
        idleBtn.classList.add("hidden");
      }
    }
    if (oduSel) {
      const oduList = (data.odus && data.odus.length) ? data.odus : Array.from(new Set(allUnits.map((u) => u.odu).filter((x) => x && x !== "-"))).sort();
      if (state.hvacOduFilter !== "전체" && !oduList.includes(state.hvacOduFilter)) state.hvacOduFilter = "전체";
      oduSel.innerHTML = `<option value="전체">실외기(ODU): 전체 계통 (${oduList.length}개)</option>` + oduList.map((o) => `<option value="${esc(o)}"${state.hvacOduFilter === o ? " selected" : ""}>실외기: ${esc(o)}</option>`).join("");
      if (!oduSel.dataset.bound) {
        oduSel.dataset.bound = "1";
        oduSel.addEventListener("change", () => {
          state.hvacOduFilter = oduSel.value || "전체";
          renderHvacTab();
        });
      }
    }

    const kw = ($("hvacSearchInput") ? $("hvacSearchInput").value : "").trim().toLowerCase();
    const groups = (data.groups || []).filter((g) => {
      if (state.hvacFloorFilter === "오류") {
        if (!(g.err_count > 0)) return false;
      } else if (state.hvacFloorFilter === "가동중") {
        if (!(g.on_count > 0)) return false;
      } else if (state.hvacFloorFilter === "강의실") {
        if (!isHvacClassroomGroup(g.floor, g.group)) return false;
      } else if (state.hvacFloorFilter !== "전체" && g.floor !== state.hvacFloorFilter) {
        return false;
      }
      const unitsInGrp = allUnits.filter((u) => u.floor === g.floor && u.group === g.group);
      if (state.hvacOduFilter !== "전체" && !unitsInGrp.some((u) => u.odu === state.hvacOduFilter)) {
        return false;
      }
      if (kw) {
        const hay = `${g.floor} ${g.group} ${(g.odus || []).join(" ")} ${(g.err_codes || []).join(" ")}`.toLowerCase();
        const unitMatch = unitsInGrp.some(
          (u) =>
            String(u.name || "").toLowerCase().includes(kw) ||
            String(u.odu || "").toLowerCase().includes(kw) ||
            String(u.status || "").toLowerCase().includes(kw) ||
            extractUnitErrCode(u).toLowerCase().includes(kw)
        );
        if (!hay.includes(kw) && !unitMatch) return false;
      }
      return true;
    });

    if (!groups.length) {
      box.innerHTML = `<div class="card" style="text-align:center;color:#64748B;">조건에 해당하는 냉난방 구역이 없습니다.</div>`;
    } else {
      const unitsByKey = {};
      for (const u of allUnits) {
        const k = `${u.floor}||${u.group}`;
        if (!unitsByKey[k]) unitsByKey[k] = [];
        unitsByKey[k].push(u);
      }

      const tempOpts = [];
      for (let t = 18; t <= 30; t++) tempOpts.push(`<option value="${t}" ${t === 24 ? "selected" : ""}>${t}°C</option>`);

      const validUnitIdSet = new Set(allUnits.map((u) => u.id).filter(Boolean));
      if (allUnits.length) {
        state.hvacSelectedIds = (state.hvacSelectedIds || []).filter((id) => validUnitIdSet.has(id));
      }
      const selectedIdSet = new Set(state.hvacSelectedIds || []);
      const buildUnitRowsHtml = (uList) =>
        uList
          .map((u) => {
            const errCode = extractUnitErrCode(u);
            const isOffline = Boolean(u.is_offline) || String(u.status || "").includes("연결불가");
            const isSel = state.hvacSelectMode && selectedIdSet.has(u.id);
            const errStyle = (errCode || isOffline)
              ? "background:#FEF2F2;border-left:3px solid #DC2626;padding-left:7px;"
              : "";
            const errBadge = errCode
              ? `<span class="badge badge-danger" style="font-size:10px;padding:1px 5px;margin-left:4px;">🚨 ${esc(errCode)}</span>`
              : (isOffline ? `<span class="badge badge-danger" style="font-size:10px;padding:1px 5px;margin-left:4px;">연결불가</span>` : "");
            const schedBadge = u.scheduled ? `<span class="hvac-sched-tag">⏰예약</span>` : "";
            const oduTag = u.odu && u.odu !== "-" ? ` · ${esc(u.odu)}` : "";
            const pendAct = typeof getPendingHvacActionLabel === "function" ? getPendingHvacActionLabel(u.id) : "";
            const pendBadge = pendAct
              ? ` <span style="background:#EFF6FF;color:#1D4ED8;border:1px solid #BFDBFE;border-radius:2px;padding:1px 5px;font-size:10px;font-weight:700;">📡 ${esc(pendAct)} 전송중</span>`
              : "";
            const chkHtml = state.hvacSelectMode
              ? `<input type="checkbox" class="hvac-unit-chk" data-id="${esc(u.id)}" aria-label="${esc(u.name)} 선택" ${isSel ? "checked" : ""} />`
              : "";
            return `<div class="hvac-unit-pill${isSel ? " is-selected" : ""}" style="${errStyle}">
              ${chkHtml}
              <div style="min-width:0;flex:1;">
                <div><b>${esc(u.name)}</b> <span style="color:#64748B;">(${esc(u.unit_type)}${oduTag})</span>${schedBadge}${errBadge}${pendBadge}</div>
                <div style="font-size:10.5px;color:#475569;"><b style="color:${u.power === "ON" ? "#166534" : (isOffline ? "#B91C1C" : "#64748B")};">${isOffline ? "연결불가" : esc(u.power)}</b> · ${esc(u.mode)} · ${esc(u.fan)} · ${u.room_temp ?? "-"}°C (설정 ${u.set_temp ?? "-"}°C)</div>
              </div>
              <div style="display:flex;gap:4px;flex-shrink:0;">
                ${errCode ? `<button type="button" class="hvac-mini-btn hvac-unit-fault-btn" style="min-height:28px;padding:0 8px;font-size:11px;flex-shrink:0;color:#B91C1C;border-color:#FCA5A5;background:#FEF2F2;" data-id="${esc(u.id)}" data-code="${esc(errCode)}">🔧 수리접수</button>` : ""}
                <button type="button" class="hvac-mini-btn hvac-unit-edit-btn" style="min-height:28px;padding:0 8px;font-size:11px;flex-shrink:0;" data-id="${esc(u.id)}">⚙️ 조정</button>
                <button type="button" class="hvac-mini-btn ${u.power === "ON" ? "off" : "on"} hvac-unit-act-btn" style="min-height:28px;padding:0 8px;font-size:11px;flex-shrink:0;" data-act="${u.power === "ON" ? "OFF" : "ON"}" data-id="${esc(u.id)}" data-name="${esc(u.name)}">${u.power === "ON" ? "⏹️ 끄기" : "▶️ 켜기"}</button>
              </div>
            </div>`;
          })
          .join("");

      const summarizeSlice = (sliceUnits) => {
        const onCnt = sliceUnits.filter((u) => u.power === "ON").length;
        const errCodes = Array.from(new Set(sliceUnits.map(extractUnitErrCode).filter(Boolean)));
        const errCnt = sliceUnits.filter((u) => Boolean(extractUnitErrCode(u))).length;
        const odus = Array.from(new Set(sliceUnits.map((u) => u.odu).filter((x) => x && x !== "-"))).sort();
        const rTemps = sliceUnits.map((u) => Number(u.room_temp)).filter((n) => Number.isFinite(n) && n > -20 && n < 60);
        const sTemps = sliceUnits.map((u) => Number(u.set_temp)).filter((n) => Number.isFinite(n) && n >= 10 && n <= 40);
        const avgR = rTemps.length ? (rTemps.reduce((a, b) => a + b, 0) / rTemps.length).toFixed(1) : "-";
        const avgS = sTemps.length ? (sTemps.reduce((a, b) => a + b, 0) / sTemps.length).toFixed(1) : "-";
        const modeCounts = {};
        sliceUnits.forEach((u) => {
          const m = String(u.mode || "-").trim() || "-";
          modeCounts[m] = (modeCounts[m] || 0) + 1;
        });
        const topMode = Object.entries(modeCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || "-";
        return { onCnt, errCnt, errCodes, odus, avgR, avgS, topMode };
      };

      const buildIndoorControls = (cid, idsJson, grpLabel) => `<div class="hvac-ctrl-row">
              <button type="button" class="hvac-mini-btn on hvac-act-btn" data-act="ON" data-ids='${idsJson}' data-label="${esc(grpLabel)}">▶️ 켜기</button>
              <button type="button" class="hvac-mini-btn off hvac-act-btn" data-act="OFF" data-ids='${idsJson}' data-label="${esc(grpLabel)}">⏹️ 관별 OFF</button>
              <select class="hvac-temp-sel" id="hvacTempSel_${cid}">${tempOpts.join("")}</select>
              <select class="hvac-temp-sel" id="hvacModeSel_${cid}">
                <option value="">모드유지</option>
                <option value="냉방">냉방</option>
                <option value="난방">난방</option>
                <option value="송풍">송풍</option>
                <option value="자동">자동</option>
              </select>
              <select class="hvac-temp-sel" id="hvacFanSel_${cid}">
                <option value="">풍량유지</option>
                <option value="약">약</option>
                <option value="중">중</option>
                <option value="강">강</option>
                <option value="자동">자동</option>
              </select>
              <button type="button" class="hvac-mini-btn hvac-apply-btn" data-cid="${cid}" data-kind="indoor" data-ids='${idsJson}' data-label="${esc(grpLabel)}">🌡️ 적용</button>
            </div>`;

      const buildVentControls = (cid, idsJson, grpLabel) => `<div class="hvac-ctrl-row">
              <button type="button" class="hvac-mini-btn vent-on hvac-act-btn" data-act="ON" data-ids='${idsJson}' data-label="${esc(grpLabel)}">🌬️ 환기 ON</button>
              <button type="button" class="hvac-mini-btn vent-off hvac-act-btn" data-act="OFF" data-ids='${idsJson}' data-label="${esc(grpLabel)}">⏹️ 관별 OFF</button>
              <select class="hvac-temp-sel" id="hvacVentModeSel_${cid}">
                <option value="">환기모드유지</option>
                <option value="전열환기">전열환기</option>
                <option value="일반환기">일반환기</option>
                <option value="자동환기">자동환기</option>
              </select>
              <select class="hvac-temp-sel" id="hvacVentFanSel_${cid}">
                <option value="">풍량유지</option>
                <option value="약">약</option>
                <option value="중">중</option>
                <option value="강">강</option>
                <option value="파워">파워(환기)</option>
              </select>
              <button type="button" class="hvac-mini-btn hvac-apply-btn" data-cid="${cid}" data-kind="vent" data-ids='${idsJson}' data-label="${esc(grpLabel)}">🌬️ 적용</button>
            </div>`;

      let cardSeq = 0;
      const renderSeparatedGroupCard = (g, rawSlice, cardKind) => {
        const cid = `${cardKind === "vent" ? "ve" : "in"}_${++cardSeq}`;
        const uList = [...rawSlice].sort((a, b) => {
          const ae = extractUnitErrCode(a) ? 0 : 1;
          const be = extractUnitErrCode(b) ? 0 : 1;
          if (ae !== be) return ae - be;
          return String(a.name || "").localeCompare(String(b.name || ""), "ko");
        });
        const ids = uList.map((u) => u.id).filter(Boolean);
        const idsJson = esc(JSON.stringify(ids));
        const st = summarizeSlice(uList);
        const isVent = cardKind === "vent";
        const typeTag = isVent ? "전열교환기" : "실내기";
        const grpLabel = `${g.floor} ${g.group} ${typeTag}`;
        const grpErrCodes = st.errCodes.length ? ` (${st.errCodes.join(", ")})` : "";
        const detailsOpen = (st.errCnt > 0 || state.hvacSelectMode) ? " open" : "";
        const allGrpSel = ids.length > 0 && ids.every((id) => selectedIdSet.has(id));
        const grpSelBtn = state.hvacSelectMode
          ? `<button type="button" class="hvac-mini-btn hvac-grp-sel-btn${allGrpSel ? " is-all" : ""}" style="min-height:22px;padding:0 6px;font-size:10.5px;" data-ids='${idsJson}'>${allGrpSel ? "☑ 해제" : "☐ 전체선택"}</button>`
          : "";
        const unitRows = buildUnitRowsHtml(uList);

        const ctrlRow = isVent
          ? buildVentControls(cid, idsJson, grpLabel)
          : buildIndoorControls(cid, idsJson, grpLabel);

        const typeBadge = isVent
          ? `<span class="badge" style="background:#CCFBF1;color:#0F766E;border:1px solid #99F6E4;font-size:10px;">🌬️ 전열교환기</span>`
          : `<span class="badge" style="background:#E0F2FE;color:#0369A1;border:1px solid #BAE6FD;font-size:10px;">❄️ 실내기</span>`;

        const onColor = st.onCnt > 0 ? (isVent ? "#0F766E" : "#166534") : "#64748B";
        const metaLine = isVent
          ? `${esc(g.floor)} · 가동 <b style="color:${onColor};">${st.onCnt}/${uList.length}대</b> · 모드 ${esc(st.topMode)}`
          : `${esc(g.floor)} · 가동 <b style="color:${onColor};">${st.onCnt}/${uList.length}대</b> · 실내 ${st.avgR}°C · 설정 ${st.avgS}°C (${esc(st.topMode)})`;

        return `
          <div class="card hvac-grp-card ${isVent ? "is-vent-card" : "is-indoor-card"}" data-device-kind="${cardKind}" data-floor="${esc(g.floor)}" data-cid="${cid}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;">
              <div style="min-width:0;flex:1;">
                <div style="font-size:14px;font-weight:800;color:#0F172A;">${esc(g.group)}${(st.odus.length) ? ` <span style="font-size:11px;font-weight:700;color:#0369A1;">[${esc(st.odus.join(", "))}]</span>` : ""}</div>
                <div style="font-size:11.5px;color:#475569;">${metaLine}</div>
              </div>
              <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex-shrink:0;">
                <div style="display:flex;align-items:center;gap:4px;">
                  ${grpSelBtn}
                  ${typeBadge}
                  <button type="button" class="hvac-mini-btn hvac-sched-open-btn" style="min-height:22px;padding:0 6px;font-size:10.5px;" data-kind="${cardKind}" data-ids='${idsJson}' data-label="${esc(grpLabel)}" title="이 구역 예약 등록">⏰</button>
                </div>
                ${st.errCnt > 0 ? `<span class="badge badge-danger">오류 ${st.errCnt}${esc(grpErrCodes)}</span>` : ""}
              </div>
            </div>
            ${ctrlRow}
            <details style="margin-top:7px;"${detailsOpen}>
              <summary style="font-size:11.5px;color:${st.errCnt > 0 ? "#B91C1C" : "#475569"};font-weight:700;cursor:pointer;">개별 ${typeTag} ${uList.length}대 상세·단독 제어${st.errCnt > 0 ? ` (🚨 오류 ${st.errCnt}대)` : ""}</summary>
              <div style="margin-top:5px;">${unitRows}</div>
            </details>
          </div>`;
      };

      const sectionsByFloor = new Map();
      const sortedGroups = [...groups].sort((a, b) => {
        const oa = Object.prototype.hasOwnProperty.call(FLOOR_ORDER, a.floor) ? FLOOR_ORDER[a.floor] : 99;
        const ob = Object.prototype.hasOwnProperty.call(FLOOR_ORDER, b.floor) ? FLOOR_ORDER[b.floor] : 99;
        if (oa !== ob) return oa - ob;
        return String(a.group || "").localeCompare(String(b.group || ""), "ko");
      });

      for (const g of sortedGroups) {
        const uRaw = unitsByKey[`${g.floor}||${g.group}`] || [];
        const uFiltered = state.hvacOduFilter !== "전체" ? uRaw.filter((u) => u.odu === state.hvacOduFilter) : uRaw;
        let indoorSlice = state.hvacDeviceFilter === "전열교환기" ? [] : uFiltered.filter((u) => !isVentUnit(u));
        let ventSlice = (state.hvacDeviceFilter === "실내기" || (state.hvacFloorFilter === "강의실" && g.floor === "4층"))
          ? []
          : uFiltered.filter((u) => isVentUnit(u));

        if (state.hvacFloorFilter === "오류") {
          if (!indoorSlice.some((u) => Boolean(extractUnitErrCode(u)))) indoorSlice = [];
          if (!ventSlice.some((u) => Boolean(extractUnitErrCode(u)))) ventSlice = [];
        } else if (state.hvacFloorFilter === "가동중") {
          if (!indoorSlice.some((u) => u.power === "ON")) indoorSlice = [];
          if (!ventSlice.some((u) => u.power === "ON")) ventSlice = [];
        }

        if (!indoorSlice.length && !ventSlice.length) continue;
        if (!sectionsByFloor.has(g.floor)) {
          sectionsByFloor.set(g.floor, { indoor: [], vent: [] });
        }
        const entry = sectionsByFloor.get(g.floor);
        if (indoorSlice.length) entry.indoor.push({ g, slice: indoorSlice });
        if (ventSlice.length) entry.vent.push({ g, slice: ventSlice });
      }

      const orderedFloorKeys = sortFloorNames(Array.from(sectionsByFloor.keys()));
      if (!orderedFloorKeys.length) {
        box.innerHTML = `<div class="card" style="text-align:center;color:#64748B;">선택한 기기 유형/조건에 해당하는 구역이 없습니다.</div>`;
      } else {
        box.innerHTML = orderedFloorKeys
          .map((fl) => {
            const bucket = sectionsByFloor.get(fl);
            const flIndoorUnits = bucket.indoor.flatMap((x) => x.slice);
            const flVentUnits = bucket.vent.flatMap((x) => x.slice);
            const flIndoorIds = flIndoorUnits.map((u) => u.id).filter(Boolean);
            const flVentIds = flVentUnits.map((u) => u.id).filter(Boolean);
            const flIndoorOn = flIndoorUnits.filter((u) => u.power === "ON").length;
            const flVentOn = flVentUnits.filter((u) => u.power === "ON").length;

            const indoorBlock = bucket.indoor.length
              ? `<div class="hvac-type-subhdr is-indoor">
                  <span>❄️ ${esc(fl)} 냉난방기 · 가동 ${flIndoorOn}/${flIndoorIds.length}대</span>
                  <div class="hvac-hdr-actions">
                    <button type="button" class="hvac-mini-btn hvac-sched-open-btn" style="min-height:26px;padding:0 6px;font-size:11px;" data-kind="indoor" data-ids='${esc(JSON.stringify(flIndoorIds))}' data-label="${esc(fl)} 냉난방기 전체" title="${esc(fl)} 실내기 예약">⏰</button>
                    <button type="button" class="hvac-mini-btn on hvac-act-btn" style="min-height:26px;padding:0 8px;font-size:11px;" data-act="ON" data-ids='${esc(JSON.stringify(flIndoorIds))}' data-label="${esc(fl)} 냉난방기 전체">층 실내기 ON</button>
                    <button type="button" class="hvac-mini-btn off hvac-act-btn" style="min-height:26px;padding:0 8px;font-size:11px;" data-act="OFF" data-ids='${esc(JSON.stringify(flIndoorIds))}' data-label="${esc(fl)} 냉난방기 전체">층 실내기 OFF</button>
                  </div>
                </div>
                ${bucket.indoor.map((x) => renderSeparatedGroupCard(x.g, x.slice, "indoor")).join("")}`
              : "";

            const ventBlock = bucket.vent.length
              ? `<div class="hvac-type-subhdr is-vent">
                  <span>🌬️ ${esc(fl)} 전열교환기 · 가동 ${flVentOn}/${flVentIds.length}대</span>
                  <div class="hvac-hdr-actions">
                    <button type="button" class="hvac-mini-btn hvac-sched-open-btn" style="min-height:26px;padding:0 6px;font-size:11px;" data-kind="vent" data-ids='${esc(JSON.stringify(flVentIds))}' data-label="${esc(fl)} 전열교환기 전체" title="${esc(fl)} 전열교환기 예약">⏰</button>
                    <button type="button" class="hvac-mini-btn vent-on hvac-act-btn" style="min-height:26px;padding:0 8px;font-size:11px;" data-act="ON" data-ids='${esc(JSON.stringify(flVentIds))}' data-label="${esc(fl)} 전열교환기 전체">층 환기 ON</button>
                    <button type="button" class="hvac-mini-btn vent-off hvac-act-btn" style="min-height:26px;padding:0 8px;font-size:11px;" data-act="OFF" data-ids='${esc(JSON.stringify(flVentIds))}' data-label="${esc(fl)} 전열교환기 전체">층 환기 OFF</button>
                  </div>
                </div>
                ${bucket.vent.map((x) => renderSeparatedGroupCard(x.g, x.slice, "vent")).join("")}`
              : "";

            const flSummaryParts = [];
            if (flIndoorIds.length) flSummaryParts.push(`❄️ ${flIndoorOn}/${flIndoorIds.length}`);
            if (flVentIds.length) flSummaryParts.push(`🌬️ ${flVentOn}/${flVentIds.length}`);

            return `<section class="hvac-floor-section" data-floor-section="${esc(fl)}">
              <div class="hvac-floor-hdr">
                <span>🏢 ${esc(fl)}</span>
                <span style="font-size:11.5px;font-weight:700;color:#CBD5E1;">${flSummaryParts.join(" · ")}</span>
              </div>
              ${indoorBlock}
              ${ventBlock}
            </section>`;
          })
          .join("");
      }

      box.querySelectorAll(".hvac-unit-chk").forEach((chk) => {
        chk.addEventListener("change", () => {
          const uid = chk.dataset.id;
          if (!uid) return;
          const set = new Set(state.hvacSelectedIds || []);
          if (chk.checked) set.add(uid);
          else set.delete(uid);
          state.hvacSelectedIds = Array.from(set);
          renderHvacTab();
        });
      });

      box.querySelectorAll(".hvac-grp-sel-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const ids = JSON.parse(btn.dataset.ids || "[]");
          const set = new Set(state.hvacSelectedIds || []);
          const allIn = ids.length > 0 && ids.every((id) => set.has(id));
          ids.forEach((id) => {
            if (allIn) set.delete(id);
            else set.add(id);
          });
          state.hvacSelectedIds = Array.from(set);
          renderHvacTab();
        });
      });

      box.querySelectorAll(".hvac-act-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const act = btn.dataset.act;
          const label = btn.dataset.label;
          const ids = JSON.parse(btn.dataset.ids || "[]");
          if (!confirm(`[${label}] ${ids.length}대 전원을 ${act} 할까요?`)) return;
          submitHvacControl(ids, `${label} ${act}`, { power: act });
        });
      });

      box.querySelectorAll(".hvac-unit-edit-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          openHvacUnitModal(btn.dataset.id);
        });
      });

      box.querySelectorAll(".hvac-sched-open-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const ids = JSON.parse(btn.dataset.ids || "[]");
          openHvacScheduleModal({
            label: btn.dataset.label || "선택 구역",
            unitIds: ids,
            kind: btn.dataset.kind || "indoor",
          });
        });
      });

      box.querySelectorAll(".hvac-unit-fault-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          prefillHvacFaultTicket(btn.dataset.id, btn.dataset.code);
        });
      });

      box.querySelectorAll(".hvac-unit-act-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const act = btn.dataset.act;
          const uid = btn.dataset.id;
          const uName = btn.dataset.name;
          if (!confirm(`[${uName}] 단독 전원을 ${act} 할까요?`)) return;
          submitHvacControl([uid], `${uName} ${act}`, { power: act });
        });
      });

      box.querySelectorAll(".hvac-apply-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const cid = btn.dataset.cid || btn.dataset.idx;
          const kind = btn.dataset.kind || "indoor";
          const label = btn.dataset.label;
          const ids = JSON.parse(btn.dataset.ids || "[]");
          const curUnits = ((state.hvacData && state.hvacData.units) || []).filter((u) => ids.includes(u.id));
          const allCurrentlyOff = curUnits.length > 0 && curUnits.every((u) => String(u.power || "").toUpperCase() === "OFF");
          if (kind === "vent") {
            const modeVal = $(`hvacVentModeSel_${cid}`)?.value || "";
            const fanVal = $(`hvacVentFanSel_${cid}`)?.value || "";
            const parts = [modeVal, fanVal ? `풍량 ${fanVal}` : ""].filter(Boolean);
            if (!parts.length) {
              alert("변경할 환기 모드 또는 풍량을 선택해 주세요.");
              return;
            }
            let alsoPowerOn = false;
            if (allCurrentlyOff) {
              alsoPowerOn = confirm(`[${label}] 기기가 현재 꺼져(OFF) 있습니다.\n전원을 함께 켜면서(${parts.join(" · ")}) 작동시킬까요?\n(취소 = 전원 OFF 유지한 채 설정만 적용)`);
            } else if (!confirm(`[${label}] ${ids.length}대에 ${parts.join(" · ")} 설정을 적용할까요?`)) {
              return;
            }
            submitHvacControl(ids, `${label} ${parts.join(" ")}${alsoPowerOn ? " ON" : ""}`, {
              power: alsoPowerOn ? "ON" : null,
              mode: modeVal || null,
              fanspeed: fanVal || null,
            });
            return;
          }
          const tempVal = $(`hvacTempSel_${cid}`)?.value;
          const modeVal = $(`hvacModeSel_${cid}`)?.value;
          const fanVal = $(`hvacFanSel_${cid}`)?.value;
          let alsoIndoorOn = false;
          const desc = `${tempVal}°C${modeVal ? " · " + modeVal : ""}${fanVal ? " · 풍량 " + fanVal : ""}`;
          if (allCurrentlyOff) {
            alsoIndoorOn = confirm(`[${label}] 실내기가 현재 꺼져(OFF) 있습니다.\n전원을 함께 켜면서(${desc}) 작동시킬까요?\n(취소 = 전원 OFF 유지한 채 설정만 적용)`);
          } else if (!confirm(`[${label}] ${ids.length}대에 ${desc} 설정을 적용할까요?`)) {
            return;
          }
          submitHvacControl(ids, `${label} ${tempVal}°C${alsoIndoorOn ? " ON" : ""}`, {
            power: alsoIndoorOn ? "ON" : null,
            settemp: tempVal,
            mode: modeVal || null,
            fanspeed: fanVal || null,
          });
        });
      });
    }

    if (histBody) {
      const cmds = data.recent_commands || [];
      histBody.innerHTML = cmds.length
        ? cmds
            .map(
              (c) => `<div style="padding:5px 0;border-bottom:1px solid #E2E8F0;">
                <b>[${esc(c.status)}]</b> ${esc(c.target_summary)} · <span style="color:#475569;">${esc(c.actor)} (${esc(c.requested_at)})</span>
                ${c.result ? `<div style="color:#64748B;">${esc(c.result)}</div>` : ""}
              </div>`
            )
            .join("")
        : `<span style="color:#94A3B8;">최근 원격 제어 이력이 없습니다.</span>`;
    }
    renderHvacSchedulesBox();
    syncHvacMultiBar();
  }

  async function loadHvacSchedules(silent = true) {
    if (!state.authenticated) return;
    try {
      const res = await apiFetch("/api/hvac/schedules");
      state.hvacUserSchedules = Array.isArray(res.user_schedules) ? res.user_schedules : [];
      if (Array.isArray(res.controller_schedules)) {
        state.hvacControllerSchedules = res.controller_schedules;
      }
      state.hvacSchedulesLoaded = true;
      renderHvacSchedulesBox();
    } catch (err) {
      if (!silent) showToast(`❌ 예약 목록 조회 실패: ${err.message}`);
    }
  }

  function renderHvacSchedulesBox() {
    const body = $("hvacSchedulesBody");
    const badge = $("hvacSchedulesSummaryBadge");
    if (!body) return;
    const uList = state.hvacUserSchedules || [];
    const cList = state.hvacControllerSchedules || [];
    const activeUserCnt = uList.filter((r) => String(r.활성여부 || "Y").toUpperCase() === "Y").length;
    if (badge) {
      badge.textContent = `중앙 ${cList.length} · 퀵체크 ${activeUserCnt}건`;
    }

    const ctrlHtml = cList.length
      ? cList
          .map(
            (c) => `<div class="hvac-ctrl-sched-row">
              <b style="color:#0369A1;">[${esc(c.controller || "-")}]</b> ${esc(c.summary || "")}
            </div>`
          )
          .join("")
      : `<div style="color:#94A3B8;padding:3px 0;">조회된 중앙제어기 활성 예약이 없습니다.</div>`;

    const userHtml = uList.length
      ? uList
          .map((r) => {
            const sid = String(r.예약ID || "");
            const active = String(r.활성여부 || "Y").toUpperCase() === "Y";
            const actPwr = String(r.동작 || "OFF").toUpperCase();
            const rep = String(r.반복구분 || "매일");
            const datePart = rep === "1회" && r.예약일자 ? ` ${r.예약일자}` : "";
            const optParts = [
              r.운전모드 ? String(r.운전모드) : "",
              r.희망온도 ? `${r.희망온도}°C` : "",
              r.풍량 ? `풍량 ${r.풍량}` : "",
            ].filter(Boolean);
            const pwrColor = actPwr === "ON" ? "#166534" : "#B91C1C";
            return `<div class="hvac-sched-item ${active ? "" : "is-paused"}">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;">
                <div style="min-width:0;flex:1;">
                  <div style="font-weight:800;color:#0F172A;">
                    <span style="color:${pwrColor};">[${esc(actPwr)}]</span> ${esc(r.실행시각 || "")} · ${esc(rep)}${esc(datePart)} · ${esc(r.예약명 || r.대상요약 || "")}
                  </div>
                  <div style="font-size:10.5px;color:#475569;margin-top:2px;">
                    대상: ${esc(r.대상요약 || "-")}${optParts.length ? ` · ${esc(optParts.join(" · "))}` : ""} · ${esc(r.등록자 || "")}
                  </div>
                  ${r.최근결과 ? `<div style="font-size:10px;color:#64748B;margin-top:1px;">최근(${esc(r.최근실행일시 || "-")}) ${esc(r.최근결과)}</div>` : ""}
                </div>
                <div style="display:flex;gap:4px;flex-shrink:0;">
                  <button type="button" class="hvac-mini-btn hvac-sch-toggle-btn" style="min-height:26px;padding:0 7px;font-size:10.5px;" data-sid="${esc(sid)}">${active ? "✅ 활성" : "⏸️ 중지"}</button>
                  <button type="button" class="hvac-mini-btn off hvac-sch-del-btn" style="min-height:26px;padding:0 7px;font-size:10.5px;" data-sid="${esc(sid)}">삭제</button>
                </div>
              </div>
            </div>`;
          })
          .join("")
      : `<div style="color:#94A3B8;padding:4px 0;">등록된 퀵체크 · Ops Hub 예약이 없습니다.</div>`;

    body.innerHTML = `
      <div class="hvac-sched-sec-hdr">
        <span>🏢 중앙제어기 자체 예약 <span style="font-weight:500;color:#64748B;">(읽기전용 · 2~7층)</span></span>
      </div>
      ${ctrlHtml}
      <div class="hvac-sched-sec-hdr" style="margin-top:10px;">
        <span>📱 퀵체크 · Ops Hub 예약 ON/OFF</span>
        <button type="button" id="btnHvacAddSchedule" class="hvac-mini-btn on" style="min-height:26px;padding:0 8px;font-size:11px;">+ 새 예약</button>
      </div>
      ${userHtml}`;

    const addBtn = $("btnHvacAddSchedule");
    if (addBtn) {
      addBtn.addEventListener("click", () => openHvacScheduleModal());
    }
    body.querySelectorAll(".hvac-sch-toggle-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sid = btn.dataset.sid;
        if (!sid) return;
        try {
          const res = await apiFetch(`/api/hvac/schedules/${encodeURIComponent(sid)}/toggle`, { method: "POST" });
          showToast(`⏰ ${res.message || "예약 상태 변경 완료"}`);
          await loadHvacSchedules(true);
        } catch (err) {
          showToast(`❌ ${err.message}`);
        }
      });
    });
    body.querySelectorAll(".hvac-sch-del-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sid = btn.dataset.sid;
        if (!sid || !confirm("이 예약을 삭제할까요?")) return;
        try {
          const res = await apiFetch(`/api/hvac/schedules/${encodeURIComponent(sid)}`, { method: "DELETE" });
          showToast(`🗑️ ${res.message || "예약 삭제 완료"}`);
          await loadHvacSchedules(true);
        } catch (err) {
          showToast(`❌ ${err.message}`);
        }
      });
    });
  }

  function syncHvacScheduleModalVisibility() {
    const action = state.hvacSchedAction || "ON";
    const repeat = state.hvacSchedRepeat || "매일";
    const scopeSel = $("hvacSchedScopeSel");
    const kind = scopeSel?.selectedOptions?.[0]?.dataset?.kind || state.hvacSchedPreset?.kind || "indoor";

    document.querySelectorAll("#hvacSchedPowerGroup .hvac-seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.val === action);
    });
    document.querySelectorAll("#hvacSchedRepeatGroup .hvac-seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.val === repeat);
    });
    const dateWrap = $("hvacSchedDateWrap");
    if (dateWrap) dateWrap.classList.toggle("hidden", repeat !== "1회");

    const optsWrap = $("hvacSchedOptionsWrap");
    const inOpts = $("hvacSchedIndoorOpts");
    const veOpts = $("hvacSchedVentOpts");
    if (optsWrap) optsWrap.classList.toggle("hidden", action === "OFF");
    if (inOpts && veOpts) {
      inOpts.classList.toggle("hidden", kind === "vent");
      veOpts.classList.toggle("hidden", kind !== "vent");
    }
    const selOpt = scopeSel?.selectedOptions?.[0];
    if ($("hvacSchedTargetInfo") && selOpt) {
      const cnt = Number(selOpt.dataset.cnt || 0);
      $("hvacSchedTargetInfo").textContent = `${selOpt.textContent} (${cnt}대)`;
    }
  }

  function openHvacScheduleModal(preset = null) {
    if (!state.authenticated) {
      openAuthModal();
      return;
    }
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const indoorAll = allUnits.filter((u) => String(u.unit_type || "") !== "전열교환기");
    const ventAll = allUnits.filter((u) => String(u.unit_type || "") === "전열교환기");
    const scopeSel = $("hvacSchedScopeSel");

    const scopeOptions = [];
    if (preset && Array.isArray(preset.unitIds) && preset.unitIds.length) {
      scopeOptions.push({
        val: "preset",
        label: preset.label || "선택 구역",
        ids: preset.unitIds,
        kind: preset.kind || "indoor",
      });
    }
    const floorsList = (state.hvacData && state.hvacData.floors) || [];
    for (const fl of floorsList) {
      const fIn = indoorAll.filter((u) => u.floor === fl).map((u) => u.id);
      const fVe = ventAll.filter((u) => u.floor === fl).map((u) => u.id);
      if (fIn.length) scopeOptions.push({ val: `fl_in_${fl}`, label: `${fl} 냉난방기 전체`, ids: fIn, kind: "indoor" });
      if (fVe.length) scopeOptions.push({ val: `fl_ve_${fl}`, label: `${fl} 전열교환기 전체`, ids: fVe, kind: "vent" });
    }
    if (indoorAll.length) {
      scopeOptions.push({ val: "all_indoor", label: "전 층 냉난방기(실내기) 전체", ids: indoorAll.map((u) => u.id), kind: "indoor" });
    }
    if (ventAll.length) {
      scopeOptions.push({ val: "all_vent", label: "전 층 전열교환기 전체", ids: ventAll.map((u) => u.id), kind: "vent" });
    }
    if (allUnits.length) {
      scopeOptions.push({ val: "all_units", label: "전 층 냉난방·전열교환기 전체", ids: allUnits.map((u) => u.id), kind: "mixed" });
    }

    state.hvacSchedPreset = preset || (scopeOptions[0] ? { label: scopeOptions[0].label, unitIds: scopeOptions[0].ids, kind: scopeOptions[0].kind } : { label: "", unitIds: [], kind: "indoor" });
    if (scopeSel) {
      scopeSel.innerHTML = scopeOptions.length
        ? scopeOptions
            .map(
              (o) => `<option value="${esc(o.val)}" data-kind="${esc(o.kind)}" data-cnt="${o.ids.length}" data-ids='${esc(JSON.stringify(o.ids))}'>${esc(o.label)}</option>`
            )
            .join("")
        : `<option value="" data-kind="indoor" data-cnt="0" data-ids="[]">기기 정보 불러오는 중</option>`;
    }

    const tSel = $("hvacSchedTempSel");
    if (tSel && !tSel.options.length) {
      const tOpts = [`<option value="">온도유지</option>`];
      for (let t = 18; t <= 30; t++) tOpts.push(`<option value="${t}">${t}°C</option>`);
      tSel.innerHTML = tOpts.join("");
    }
    if ($("hvacSchedTitleInput")) $("hvacSchedTitleInput").value = "";
    if ($("hvacSchedTimeInput") && !$("hvacSchedTimeInput").value) $("hvacSchedTimeInput").value = "08:00";
    if ($("hvacSchedDateInput") && !$("hvacSchedDateInput").value) {
      $("hvacSchedDateInput").value = state.today || new Date().toISOString().slice(0, 10);
    }
    state.hvacSchedAction = "ON";
    state.hvacSchedRepeat = "매일";
    syncHvacScheduleModalVisibility();
    $("hvacScheduleModal")?.classList.remove("hidden");
  }

  async function submitHvacScheduleModal() {
    const actor = (state.userName || $("auditorNameInput")?.value || "").trim();
    if (!isValidRealName(actor)) {
      openAuthModal(true);
      showToast("⚠️ 예약 등록 전 작업자 실명(2자 이상)을 먼저 등록해 주세요.");
      return;
    }
    const scopeOpt = $("hvacSchedScopeSel")?.selectedOptions?.[0];
    const unitIds = scopeOpt ? JSON.parse(scopeOpt.dataset.ids || "[]") : [];
    const targetSummary = scopeOpt ? scopeOpt.textContent.trim() : "";
    const kind = scopeOpt?.dataset?.kind || "indoor";
    if (!unitIds.length) {
      showToast("⚠️ 예약 대상 기기가 없습니다.");
      return;
    }
    const action = state.hvacSchedAction || "ON";
    const execTime = ($("hvacSchedTimeInput")?.value || "").trim();
    if (!/^\d{2}:\d{2}$/.test(execTime)) {
      showToast("⚠️ 실행 시각을 선택해 주세요.");
      return;
    }
    const repeat = state.hvacSchedRepeat || "매일";
    const targetDate = repeat === "1회" ? ($("hvacSchedDateInput")?.value || "") : "";
    const title = ($("hvacSchedTitleInput")?.value || "").trim() || `${targetSummary} ${execTime} ${action}`;

    let mode = null;
    let settemp = null;
    let fanspeed = null;
    if (action === "ON") {
      if (kind === "vent") {
        mode = $("hvacSchedVentModeSel")?.value || null;
        fanspeed = $("hvacSchedVentFanSel")?.value || null;
      } else {
        mode = $("hvacSchedModeSel")?.value || null;
        const tRaw = $("hvacSchedTempSel")?.value || "";
        settemp = tRaw ? Number(tRaw) : null;
        fanspeed = $("hvacSchedFanSel")?.value || null;
      }
    }

    try {
      const res = await apiFetch("/api/hvac/schedules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          actor,
          title,
          repeat_type: repeat,
          target_date: targetDate,
          exec_time: execTime,
          action_power: action,
          unit_ids: unitIds,
          target_summary: targetSummary,
          mode,
          settemp,
          fanspeed,
        }),
      });
      $("hvacScheduleModal")?.classList.add("hidden");
      if ($("hvacSchedulesBox")) $("hvacSchedulesBox").open = true;
      showToast(`✅ ${res.message || "예약 등록 완료"}`);
      await loadHvacSchedules(true);
    } catch (err) {
      showToast(`❌ 예약 등록 실패: ${err.message}`);
    }
  }

  function prefillHvacFaultTicket(uid, errCode) {
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const u = allUnits.find((x) => String(x.id) === String(uid));
    if (!u) {
      showToast("해당 기기 정보를 찾을 수 없습니다.");
      return;
    }
    if (!confirm(`[${u.floor} ${u.group} › ${u.name}] 에러코드 ${errCode}\n고장신고(시설 티켓) 화면으로 자동 입력할까요?`)) return;
    const flMatch = String(u.floor || "").match(/(\d)\s*층/);
    const floorTile = flMatch ? `${flMatch[1]}F` : (String(u.floor || "").includes("별관") ? "별관" : state.selectedFloorTile);
    if (FLOOR_TILES.includes(floorTile)) state.selectedFloorTile = floorTile;
    state.selectedSpaceTile = "강의실";
    state.selectedUrgency = "P1 (당일·24시간 내)";
    switchTab("fault");
    if (typeof renderFaultTiles === "function") renderFaultTiles();
    if ($("faultDetailLoc")) $("faultDetailLoc").value = `${u.floor || ""} ${u.group || ""}`.trim();
    if ($("faultEquipUnit")) $("faultEquipUnit").value = `에어컨-${u.name || u.id}`;
    if ($("faultDesc")) {
      $("faultDesc").value = `[에어컨 중앙제어 에러] ${u.floor || ""} ${u.group || ""} › ${u.name || ""} 에러코드 ${errCode} 발생 (현재 ${u.power || "-"} · ${u.mode || "-"} · 실내 ${u.room_temp ?? "-"}°C). 퀵체크 원격관제에서 자동 접수됨.`;
    }
    if ($("faultReporter") && !isValidRealName($("faultReporter").value) && isValidRealName(state.userName)) {
      $("faultReporter").value = state.userName;
    }
    showToast("🔧 에어컨 에러 정보가 고장신고에 자동 입력되었습니다. 확인 후 등록해 주세요.", 3500);
  }

  function updateHvacModalConflictWarning() {
    const warnEl = $("hvacUnitConflictWarn");
    const u = state.hvacModalUnit;
    if (!warnEl || !u) return;
    const isVent = String(u.unit_type || "") === "전열교환기";
    if (isVent) {
      warnEl.classList.add("hidden");
      warnEl.textContent = "";
      return;
    }
    const selPower = $("hvacUnitPowerSel")?.value || "";
    const selMode = $("hvacUnitModeSel")?.value || "";
    if (selPower === "OFF") {
      warnEl.classList.add("hidden");
      warnEl.textContent = "";
      return;
    }
    const targetMode = selMode || (selPower === "ON" || u.power === "ON" ? String(u.mode || "") : "");
    if (targetMode !== "냉방" && targetMode !== "난방") {
      warnEl.classList.add("hidden");
      warnEl.textContent = "";
      return;
    }
    const oppositeMode = targetMode === "냉방" ? "난방" : "냉방";
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const uOdu = String(u.odu || "").trim();
    const useOduScope = Boolean(uOdu && uOdu !== "-" && uOdu !== "VENT" && !uOdu.startsWith("전열교환기"));
    const conflicts = allUnits.filter(
      (s) =>
        String(s.id) !== String(u.id) &&
        String(s.unit_type || "") !== "전열교환기" &&
        (useOduScope
          ? (s.controller === u.controller && String(s.odu || "").trim() === uOdu)
          : (s.floor === u.floor && s.group === u.group)) &&
        s.power === "ON" &&
        String(s.mode || "") === oppositeMode
    );
    if (!conflicts.length) {
      warnEl.classList.add("hidden");
      warnEl.textContent = "";
      return;
    }
    const names = conflicts
      .slice(0, 3)
      .map((c) => c.name)
      .join(", ");
    const suffix = conflicts.length > 3 ? ` 외 ${conflicts.length - 3}대` : "";
    const scopeTxt = useOduScope ? `동일 실외기(${uOdu})` : `동일 구역(${u.group})`;
    warnEl.textContent = `⚠️ ${scopeTxt} 내 가동 중인 실내기(${names}${suffix})가 '${oppositeMode}' 운전 중입니다. 동일 실외기 계통 내 냉방·난방 모드 충돌에 주의하세요.`;
    warnEl.classList.remove("hidden");
  }

  function openHvacUnitModal(uid) {
    const allUnits = (state.hvacData && state.hvacData.units) || [];
    const u = allUnits.find((x) => String(x.id) === String(uid));
    if (!u) {
      showToast("기기 정보를 찾을 수 없습니다.");
      return;
    }
    state.hvacModalUnit = u;
    const isVent = String(u.unit_type || "") === "전열교환기";

    if ($("hvacUnitModalTitle")) $("hvacUnitModalTitle").textContent = `⚙️ ${u.name} (${u.unit_type})`;
    if ($("hvacUnitModalMeta")) {
      $("hvacUnitModalMeta").textContent = `${u.floor} · ${u.group} · 현재 ${u.power} · ${u.mode || "-"} · ${u.fan || "-"} · 실내 ${u.room_temp ?? "-"}°C (설정 ${u.set_temp ?? "-"}°C)`;
    }
    const errBanner = $("hvacUnitErrorBanner");
    const modalFaultBtn = $("btnHvacModalFault");
    if (errBanner) {
      const mErr = String(u.status || "").match(/오류\(([^)]+)\)/);
      const errCodeModal = u.error_code ? String(u.error_code).trim() : (mErr ? mErr[1].trim() : (String(u.status || "").includes("오류") ? "오류" : ""));
      if (errCodeModal) {
        const g = u.error_guide || null;
        if (g && g.title) {
          errBanner.innerHTML =
            `<div style="font-weight:800;margin-bottom:3px;">🚨 [${esc(g.code || errCodeModal)}] ${esc(g.title)}</div>` +
            `<div style="font-size:11px;line-height:1.4;font-weight:500;">` +
            `• <b>원인:</b> ${esc(g.cause || "-")}<br/>` +
            `• <b>1차 점검:</b> ${esc(g.first_check || "-")}<br/>` +
            `• <b>조치 권고:</b> ${esc(g.triage || "-")} (${esc(g.urgency || "P1")})` +
            `</div>`;
        } else {
          errBanner.textContent = `🚨 현재 기기 에러코드 감지: ${errCodeModal} — 제어 전 원내 시설·중앙제어 상태를 확인하세요.`;
        }
        errBanner.classList.remove("hidden");
        if (modalFaultBtn) {
          modalFaultBtn.classList.remove("hidden");
          modalFaultBtn.onclick = () => {
            $("hvacUnitModal")?.classList.add("hidden");
            prefillHvacFaultTicket(u.id, errCodeModal);
          };
        }
      } else {
        errBanner.textContent = "";
        errBanner.classList.add("hidden");
        if (modalFaultBtn) {
          modalFaultBtn.classList.add("hidden");
          modalFaultBtn.onclick = null;
        }
      }
    }

    const powerSel = $("hvacUnitPowerSel");
    if (powerSel) {
      powerSel.innerHTML = `<option value="">변경 안함 (현재 ${esc(u.power)})</option><option value="ON">ON (켜기)</option><option value="OFF">OFF (끄기)</option>`;
      powerSel.value = "";
    }

    const modeSel = $("hvacUnitModeSel");
    if (modeSel) {
      const modes = isVent
        ? [
            ["", `모드유지 (현재 ${u.mode || "-"})`],
            ["전열환기", "전열환기"],
            ["일반환기", "일반환기"],
            ["자동환기", "자동환기"],
          ]
        : [
            ["", `모드유지 (현재 ${u.mode || "-"})`],
            ["냉방", "냉방"],
            ["난방", "난방"],
            ["송풍", "송풍"],
            ["자동", "자동"],
          ];
      modeSel.innerHTML = modes.map(([val, lbl]) => `<option value="${esc(val)}">${esc(lbl)}</option>`).join("");
      modeSel.value = "";
    }

    const tempWrap = $("hvacUnitTempWrap");
    const tempSel = $("hvacUnitTempSel");
    if (tempWrap) tempWrap.classList.toggle("hidden", isVent);
    if (tempSel) {
      if (isVent) {
        tempSel.innerHTML = `<option value="">온도 없음</option>`;
        tempSel.value = "";
      } else {
        const tOpts = [`<option value="">온도유지 (현재 ${esc(u.set_temp ?? "-")}°C)</option>`];
        for (let t = 18; t <= 30; t += 0.5) {
          const val = Number.isInteger(t) ? String(t) : t.toFixed(1);
          tOpts.push(`<option value="${val}">${val}°C</option>`);
        }
        tempSel.innerHTML = tOpts.join("");
        tempSel.value = "";
      }
    }

    const fanSel = $("hvacUnitFanSel");
    if (fanSel) {
      const fans = isVent
        ? [
            ["", `풍량유지 (현재 ${u.fan || "-"})`],
            ["약", "약"],
            ["중", "중"],
            ["강", "강"],
            ["자동", "자동"],
            ["파워", "파워"],
          ]
        : [
            ["", `풍량유지 (현재 ${u.fan || "-"})`],
            ["약", "약"],
            ["중", "중"],
            ["강", "강"],
            ["자동", "자동"],
          ];
      fanSel.innerHTML = fans.map(([val, lbl]) => `<option value="${esc(val)}">${esc(lbl)}</option>`).join("");
      fanSel.value = "";
    }

    updateHvacModalConflictWarning();
    $("hvacUnitModal")?.classList.remove("hidden");
  }

  function submitHvacUnitModal() {
    const u = state.hvacModalUnit;
    if (!u) return;
    const isVent = String(u.unit_type || "") === "전열교환기";
    const power = $("hvacUnitPowerSel")?.value || "";
    const mode = $("hvacUnitModeSel")?.value || "";
    const tempStr = isVent ? "" : $("hvacUnitTempSel")?.value || "";
    const fan = $("hvacUnitFanSel")?.value || "";

    if (!power && !mode && !tempStr && !fan) {
      showToast("변경할 항목을 1개 이상 선택하세요.");
      return;
    }
    const summaryParts = [];
    if (power) summaryParts.push(power);
    if (mode) summaryParts.push(mode);
    if (tempStr) summaryParts.push(`${tempStr}°C`);
    if (fan) summaryParts.push(`풍량 ${fan}`);
    const summaryText = summaryParts.join(" · ");
    if (!confirm(`[${u.name}] 단독으로 '${summaryText}' 설정을 적용할까요?`)) return;

    $("hvacUnitModal")?.classList.add("hidden");
    submitHvacControl([u.id], `${u.name} ${summaryParts.join(" ")}`, {
      power: power || null,
      mode: mode || null,
      settemp: tempStr ? Number(tempStr) : null,
      fanspeed: fan || null,
    });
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
      $("authModalTitle").textContent = "🔐 직원 · 조교 로그인";
      $("authModalDesc").innerHTML = "마감실사 · 구매요청 · 재고조회는 직원·조교 인증이 필요합니다 (30일 유지).";
      $("authPinWrap").classList.remove("hidden");
    }
    $("authModal").classList.remove("hidden");
    renderQuickNameChips("authQuickNames", "authNameInput");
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
      recordRecentName(uName);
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
      if (res.role === "visitor_parking") {
        recordRecentName(res.user_name || uName);
        redirectToIsolatedParkingPortal(res.role, res.auth_token, res.user_name || uName, res.allowed_ticket, res.subject || "");
        return;
      }
      state.authToken = res.auth_token;
      state.userName = uName;
      state.authenticated = true;
      saveStoredAuth(res.auth_token, uName, 30, res.role || "staff");
      recordRecentName(uName);
      $("authModal").classList.add("hidden");
      await loadBootstrap();
      if (state.pendingQrItem) {
        applyPendingQrItem();
      } else {
        switchTab(state.pendingProtectedTab || "audit");
      }
      state.pendingProtectedTab = null;
      showToast(`✅ ${uName}님 인증 완료 (30일 유지)`);
    } catch (err) {
      $("authErrorMsg").textContent = err.message;
    }
  }

  window.__rsdcQuickPurchaseFromStock = function (itemName) {
    if ($("buyItemName")) {
      $("buyItemName").value = itemName || "";
    }
    switchTab("purchase");
    scheduleStockMatchLookup(itemName || "");
  };

  function applyPendingQrItem() {
    const qItem = (state.pendingQrItem || "").trim();
    if (!qItem) return false;
    state.pendingQrItem = "";
    const hit = (state.stockItems || []).find(
      (it) =>
        String(it.품목ID || "").toLowerCase() === qItem.toLowerCase() ||
        String(it.품목명 || "").toLowerCase() === qItem.toLowerCase()
    );
    const searchVal = hit ? hit.품목명 : qItem;
    if ($("stockSearchInput")) $("stockSearchInput").value = searchVal;
    state.activeStockFloor = "전체";
    switchTab("stock");
    renderStockTab();
    showToast(`📦 바구니 QR 품목 연결: ${searchVal}`);
    return true;
  }

  function applyQrQueryParams(qrCatalog) {
    const params = new URLSearchParams(window.location.search);
    const zone = (params.get("zone") || "").trim();
    const unit = (params.get("unit") || "").trim();
    const qr = (params.get("qr") || "").trim();
    const tabParam = (params.get("tab") || "").trim();
    const itemParam = (params.get("item") || "").trim();

    if (itemParam) {
      state.pendingQrItem = itemParam;
      if (state.authenticated) {
        return applyPendingQrItem();
      }
      switchTab("stock");
      return true;
    }

    if (zone || unit || qr === "1") {
      const legacyWcMap = {
        "5F_WC": { 구역유형: "화장실", 층: "5F", 세부위치: "5층 화장실" },
        "4F_WC": { 구역유형: "화장실", 층: "4F", 세부위치: "4층 화장실" },
        "3F_WC": { 구역유형: "화장실", 층: "3F", 세부위치: "3층 화장실" },
        "2F_WC": { 구역유형: "화장실", 층: "2F", 세부위치: "2층 화장실" },
      };
      const meta = (qrCatalog && qrCatalog[zone]) || legacyWcMap[zone] || null;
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
      }
      state.faultEquipUnit = unit;
      if ($("faultEquipUnit")) $("faultEquipUnit").value = unit;

      const unitTag = unit ? ` · <b>[기기: ${esc(unit)}]</b>` : "";
      if (meta || unit) {
        const locTxt = meta ? `[${esc(meta.구역유형)}] ${esc(meta.세부위치)}` : esc(zone || "현장 QR");
        $("qrBanner").innerHTML = `<b>📱 QR 구역 자동 지정:</b> ${locTxt}${unitTag} (무로그인 바로 신고)`;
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

  async function openMyHistoryModal() {
    const uName = ($("auditorNameInput").value || state.userName || "").trim();
    const modal = $("myHistoryModal");
    const body = $("myHistoryBody");
    if (!isValidRealName(uName)) {
      showToast("⚠️ 실명(2자 이상) 입력 후 내 이력을 확인할 수 있습니다.");
      return;
    }
    body.innerHTML = `<div style="padding:12px;text-align:center;color:#64748B;">조회 중...</div>`;
    modal.classList.remove("hidden");
    try {
      const res = await apiFetch(`/api/my-history?name=${encodeURIComponent(uName)}&limit=15`);
      const aud = res.audits || [];
      const pur = res.purchases || [];
      const audHtml = aud.length
        ? aud
            .map(
              (a) => `<div class="history-row">
                <div><b>[${esc(a.대상층)}] ${esc(a.품목명)}</b> · 마감 ${esc(a.금일마감수량)} (사용 ${esc(a.금일사용량)})</div>
                <div style="font-size:11px;color:#64748B;">${esc(a.실사일자)} ${esc(a.실사시각)} · ${esc(a.비고 || "")}</div>
              </div>`
            )
            .join("")
        : `<div style="color:#64748B;font-size:11px;">최근 마감실사 제출 내역이 없습니다.</div>`;
      const purHtml = pur.length
        ? pur
            .map(
              (p) => `<div class="history-row" style="border-left-color:#2563EB;">
                <div><b>${esc(p.품목명)}</b> (${esc(p.요청수량)}${esc(p.요청단위)}) · <span class="badge badge-progress">${esc(p.상태)}</span></div>
                <div style="font-size:11px;color:#64748B;">${esc(p.요청일시)} · ${esc(p.필요층_위치)} · ${esc(p.요청사유 || "")}</div>
              </div>`
            )
            .join("")
        : `<div style="color:#64748B;font-size:11px;">최근 구매요청 내역이 없습니다.</div>`;
      body.innerHTML = `
        <div style="margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;">
          <b>👤 ${esc(uName)}님 최근 기록</b>
          <button type="button" id="btnJumpMyFaults" class="btn-secondary" style="min-height:28px;padding:0 8px;font-size:11px;">🔧 내 고장신고 보기</button>
        </div>
        <div style="font-weight:800;margin:6px 0 4px;">📋 마감실사 (${aud.length}건)</div>
        ${audHtml}
        <div style="font-weight:800;margin:10px 0 4px;">🛒 구매요청 (${pur.length}건)</div>
        ${purHtml}`;
      const jmp = $("btnJumpMyFaults");
      if (jmp) {
        jmp.addEventListener("click", () => {
          modal.classList.add("hidden");
          $("chkOnlyMyTickets").checked = true;
          if (!isValidRealName($("faultReporter").value)) $("faultReporter").value = uName;
          switchTab("fault");
          switchFaultSub("list");
        });
      }
    } catch (err) {
      body.innerHTML = `<div style="color:#DC2626;font-weight:700;">❌ 조회 실패: ${esc(err.message)}</div>`;
    }
  }

  async function openParkingReqModal(keepMsg = false) {
    const uName = (state.userName || $("buyRequesterInput")?.value || $("auditorNameInput")?.value || "").trim();
    const modal = $("parkingReqModal");
    const curBox = $("parkingCurrentBox");
    const msgEl = $("parkingReqMsg");
    if (!modal) return;
    if (msgEl && !keepMsg) msgEl.textContent = "";
    if (!isValidRealName(uName)) {
      showToast("⚠️ 실명(2자 이상) 등록 후 차량 변경 요청이 가능합니다.");
      return;
    }
    modal.classList.remove("hidden");
    if (curBox) curBox.innerHTML = `<span style="color:#64748B;">${esc(uName)}님의 등록 차량 조회 중...</span>`;
    try {
      const res = await apiFetch(`/api/parking/my-status?name=${encodeURIComponent(uName)}`);
      const regs = res.registered || [];
      const reqs = res.requests || [];
      const regHtml = regs.length
        ? regs.map((r) => {
          const isDel = String(r.삭제예정 || "").trim().toUpperCase() === "Y";
          const delBadge = isDel
            ? ` <span style="display:inline-block;padding:1px 5px;border-radius:2px;background:#FEE2E2;color:#B91C1C;font-size:10.5px;font-weight:800;">🗑️ 삭제예정</span>`
            : "";
          return `<div>✅ 현재 등록: <b>슬롯 ${esc(r.슬롯번호)}</b> · <code>${esc(r.차량번호)}</code> (${esc(r.구분)})${delBadge}</div>`;
        }).join("")
        : `<div>ℹ️ <b>${esc(uName)}</b>님 명의로 등록된 정기주차 슬롯이 아직 없습니다.</div>`;
      const reqHtml = reqs.length
        ? `<div style="margin-top:4px;color:#475569;">최근 요청: ${esc(reqs[0].변경유형)} · ${esc(reqs[0].신규차량번호)} (${esc(reqs[0].처리상태)})</div>`
        : "";
      if (curBox) curBox.innerHTML = regHtml + reqHtml;
      if ($("parkingOldLast4Wrap")) {
        if (regs.length) {
          $("parkingOldLast4Wrap").classList.remove("hidden");
        } else {
          $("parkingOldLast4Wrap").classList.add("hidden");
          if ($("parkingTypeSel")) $("parkingTypeSel").value = "신규 등록 신청";
        }
      }
      if (regs.length && $("parkingCategorySel") && ["강사", "직원", "기타"].includes(regs[0].구분)) {
        $("parkingCategorySel").value = regs[0].구분;
      }
    } catch (err) {
      if (curBox) curBox.innerHTML = `<span style="color:#DC2626;">조회 오류: ${esc(err.message)}</span>`;
    }
  }

  async function submitParkingRequest() {
    const uName = (state.userName || $("buyRequesterInput")?.value || $("auditorNameInput")?.value || "").trim();
    const newPlate = ($("parkingNewPlate")?.value || "").replace(/\s+/g, "");
    const oldLast4 = ($("parkingOldLast4")?.value || "").replace(/\D/g, "");
    const needsLast4 = $("parkingOldLast4Wrap") && !$("parkingOldLast4Wrap").classList.contains("hidden");
    const msgEl = $("parkingReqMsg");
    if (!isValidRealName(uName)) {
      if (msgEl) { msgEl.style.color = "#DC2626"; msgEl.textContent = "⚠️ 실명(2자 이상)이 필요합니다."; }
      return;
    }
    if (needsLast4 && oldLast4.length !== 4) {
      if (msgEl) { msgEl.style.color = "#DC2626"; msgEl.textContent = "⚠️ 본인 확인용 기존 차량번호 뒷 4자리를 입력하세요."; }
      return;
    }
    if (!newPlate) {
      if (msgEl) { msgEl.style.color = "#DC2626"; msgEl.textContent = "⚠️ 신규·대차 차량번호를 입력하세요."; }
      return;
    }
    try {
      const res = await apiFetch("/api/parking/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          requester_name: uName,
          category: $("parkingCategorySel")?.value || "강사",
          change_type: $("parkingTypeSel")?.value || "차량 교체",
          old_plate_last4: oldLast4,
          new_plate: newPlate,
          reason: $("parkingReason")?.value || "",
        }),
      });
      if ($("parkingOldLast4")) $("parkingOldLast4").value = "";
      if ($("parkingNewPlate")) $("parkingNewPlate").value = "";
      if ($("parkingReason")) $("parkingReason").value = "";
      if (msgEl) { msgEl.style.color = "#059669"; msgEl.textContent = `✅ ${res.message || "요청 접수 완료"}`; }
      showToast("🚗 차량 변경 요청이 Ops Hub로 전달되었습니다!", 3500);
      await openParkingReqModal(true);
    } catch (err) {
      if (msgEl) { msgEl.style.color = "#DC2626"; msgEl.textContent = `❌ ${err.message}`; }
    }
  }

  function renderAll() {
    renderAuditSection();
    renderFaultTiles();
    renderTicketsList();
    renderStockTab();
    renderAllQuickNameBars();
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

  let _autoReloadPending = false;
  let _lastVersionCheckAt = 0;

  function getClientBuildId() {
    const meta = document.querySelector('meta[name="rsdc-client-build"]');
    return (meta && meta.getAttribute("content") ? meta.getAttribute("content") : CLIENT_APP_VERSION).trim();
  }

  function isServerNewerBuild(serverVer, serverCommit) {
    const sv = String(serverVer || "").trim();
    if (!sv) return false;
    const sc = String(serverCommit || "").trim();
    const clientMeta = getClientBuildId();
    if (sv !== CLIENT_APP_VERSION) return true;
    if (clientMeta.includes("-") && sc && clientMeta !== `${sv}-${sc}`) return true;
    return false;
  }

  async function triggerAutoUpdateReload(targetBuild) {
    const tb = String(targetBuild || "latest").trim();
    if (_autoReloadPending) return;
    try {
      if (sessionStorage.getItem(AUTO_RELOAD_GUARD_KEY) === tb) return;
      sessionStorage.setItem(AUTO_RELOAD_GUARD_KEY, tb);
    } catch {
      // sessionStorage blocked fallback
    }
    _autoReloadPending = true;
    try {
      if ("caches" in window) {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      }
    } catch {
      // ignore cache purge failure
    }
    showToast(`🔄 최신 버전(${tb})으로 자동 새로고침합니다...`, 2000);
    setTimeout(() => {
      window.location.reload();
    }, 250);
  }

  async function checkHealthVersionAndReload(force = false) {
    const now = Date.now();
    if (!force && now - _lastVersionCheckAt < 60000) return;
    _lastVersionCheckAt = now;
    if (!navigator.onLine) return;
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      if (!res.ok) return;
      const h = await res.json();
      if (isServerNewerBuild(h.version, h.git_commit)) {
        const nextBuild = h.build_id || (h.git_commit ? `${h.version}-${h.git_commit}` : h.version);
        triggerAutoUpdateReload(nextBuild);
      }
    } catch {
      // ignore network check failure
    }
  }

  function setupPWA() {
    let swReg = null;
    if ("serviceWorker" in navigator) {
      const hadController = Boolean(navigator.serviceWorker.controller);
      navigator.serviceWorker
        .register("/sw.js", { updateViaCache: "none" })
        .then((reg) => {
          swReg = reg;
          reg.update().catch(() => null);
        })
        .catch(() => null);
      navigator.serviceWorker.addEventListener("controllerchange", () => {
        if (hadController) {
          checkHealthVersionAndReload(true);
        }
      });
      navigator.serviceWorker.addEventListener("message", (ev) => {
        if (ev && ev.data && ev.data.type === "RSDC_SW_ACTIVATED" && hadController) {
          checkHealthVersionAndReload(true);
        }
      });
    }
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        if (swReg) swReg.update().catch(() => null);
        checkHealthVersionAndReload(false);
      }
    });
    window.addEventListener("pageshow", (ev) => {
      if (ev && ev.persisted) {
        if (swReg) swReg.update().catch(() => null);
        checkHealthVersionAndReload(true);
      }
    });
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
    const earlyStored = loadStoredAuth();
    if (earlyStored && earlyStored.token && earlyStored.role === "visitor_parking") {
      redirectToIsolatedParkingPortal(
        earlyStored.role,
        earlyStored.token,
        earlyStored.userName || "",
        "1시간"
      );
      return;
    }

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

    if ($("btnSchedPrevDay")) $("btnSchedPrevDay").addEventListener("click", () => shiftScheduleDate(-1));
    if ($("btnSchedToday")) {
      $("btnSchedToday").addEventListener("click", () => {
        const todayKst = getTodayKstIso();
        state.today = todayKst;
        state.scheduleDate = todayKst;
        if ($("scheduleDateInput")) $("scheduleDateInput").value = todayKst;
        loadTodaySchedule(false);
      });
    }
    if ($("btnSchedNextDay")) $("btnSchedNextDay").addEventListener("click", () => shiftScheduleDate(1));
    if ($("btnSchedRefresh")) $("btnSchedRefresh").addEventListener("click", () => loadTodaySchedule(true));
    if ($("scheduleDateInput")) {
      $("scheduleDateInput").addEventListener("change", (e) => {
        state.scheduleDate = e.target.value;
        loadTodaySchedule(false);
      });
    }
    if ($("scheduleSearchInput")) $("scheduleSearchInput").addEventListener("input", renderScheduleTab);
    if ($("btnSetupModalClose")) $("btnSetupModalClose").addEventListener("click", () => $("classSetupModal")?.classList.add("hidden"));
    if ($("classSetupModal")) {
      $("classSetupModal").addEventListener("click", (e) => {
        if (e.target === $("classSetupModal")) $("classSetupModal").classList.add("hidden");
      });
    }
    if ($("btnSetupCheckAll")) {
      $("btnSetupCheckAll").addEventListener("click", () => {
        document.querySelectorAll("#setupChecklistBody input[type='checkbox']:not(:disabled)").forEach((chk) => {
          chk.checked = true;
        });
      });
    }
    if ($("btnSetupSaveDone")) $("btnSetupSaveDone").addEventListener("click", () => submitClassSetupModal(true, false));
    if ($("btnSetupSaveAndHvacOn")) $("btnSetupSaveAndHvacOn").addEventListener("click", () => submitClassSetupModal(true, true));
    if ($("btnSetupUndo")) $("btnSetupUndo").addEventListener("click", () => submitClassSetupModal(false, false));
    if ($("btnSetupQuickHvacOn")) {
      $("btnSetupQuickHvacOn").addEventListener("click", async () => {
        const cls = state.setupModalClass;
        if (!cls || !cls.hvac_info || !(cls.hvac_info.unit_ids || []).length) return;
        const room = cls.hvac_info.room || cls.강의실_표준 || "";
        if (!confirm(`[${room}] 강사님 세팅 특이사항에 따라 에어컨 예냉 ON을 실행할까요?`)) return;
        await submitHvacControl(cls.hvac_info.unit_ids, `${room} 수업세팅 에어컨 ON`, { power: "ON" });
      });
    }

    if ($("btnHvacRefresh")) $("btnHvacRefresh").addEventListener("click", () => loadHvacStatus(true));
    if ($("btnHvacOpenSchedule")) $("btnHvacOpenSchedule").addEventListener("click", () => openHvacScheduleModal());
    if ($("btnHvacSchedCancel")) $("btnHvacSchedCancel").addEventListener("click", () => $("hvacScheduleModal")?.classList.add("hidden"));
    if ($("hvacScheduleModal")) {
      $("hvacScheduleModal").addEventListener("click", (e) => {
        if (e.target === $("hvacScheduleModal")) $("hvacScheduleModal").classList.add("hidden");
      });
    }
    if ($("hvacSchedScopeSel")) $("hvacSchedScopeSel").addEventListener("change", syncHvacScheduleModalVisibility);
    document.querySelectorAll("#hvacSchedPowerGroup .hvac-seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.hvacSchedAction = btn.dataset.val || "ON";
        syncHvacScheduleModalVisibility();
      });
    });
    document.querySelectorAll("#hvacSchedRepeatGroup .hvac-seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.hvacSchedRepeat = btn.dataset.val || "매일";
        syncHvacScheduleModalVisibility();
      });
    });
    document.querySelectorAll(".hvac-preset-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        if ($("hvacSchedTimeInput") && btn.dataset.time) $("hvacSchedTimeInput").value = btn.dataset.time;
      });
    });
    if ($("btnHvacSchedSubmit")) $("btnHvacSchedSubmit").addEventListener("click", submitHvacScheduleModal);
    if ($("btnHvacSelectMode")) {
      $("btnHvacSelectMode").addEventListener("click", () => {
        state.hvacSelectMode = !state.hvacSelectMode;
        if (!state.hvacSelectMode) state.hvacSelectedIds = [];
        renderHvacTab();
      });
    }
    if ($("btnHvacMultiClear")) {
      $("btnHvacMultiClear").addEventListener("click", () => {
        state.hvacSelectedIds = [];
        renderHvacTab();
      });
    }
    if ($("btnHvacMultiOn")) {
      $("btnHvacMultiOn").addEventListener("click", async () => {
        const ids = [...(state.hvacSelectedIds || [])];
        if (!ids.length) return;
        if (!confirm(`선택한 ${ids.length}대 전원을 일괄 ON 할까요?`)) return;
        await submitHvacControl(ids, `선택 ${ids.length}대 일괄 ON`, { power: "ON" });
      });
    }
    if ($("btnHvacMultiOff")) {
      $("btnHvacMultiOff").addEventListener("click", async () => {
        const ids = [...(state.hvacSelectedIds || [])];
        if (!ids.length) return;
        if (!confirm(`선택한 ${ids.length}대 전원을 일괄 OFF 할까요?`)) return;
        await submitHvacControl(ids, `선택 ${ids.length}대 일괄 OFF`, { power: "OFF" });
      });
    }
    if ($("btnHvacMultiConfig")) $("btnHvacMultiConfig").addEventListener("click", openHvacBatchModal);
    if ($("btnHvacBatchCancel")) $("btnHvacBatchCancel").addEventListener("click", () => $("hvacBatchModal")?.classList.add("hidden"));
    if ($("hvacBatchModal")) {
      $("hvacBatchModal").addEventListener("click", (e) => {
        if (e.target === $("hvacBatchModal")) $("hvacBatchModal")?.classList.add("hidden");
      });
    }
    if ($("btnHvacBatchApply")) $("btnHvacBatchApply").addEventListener("click", submitHvacBatchModal);
    if ($("hvacSearchInput")) $("hvacSearchInput").addEventListener("input", renderHvacTab);
    if ($("btnHvacUnitCancel")) $("btnHvacUnitCancel").addEventListener("click", () => $("hvacUnitModal")?.classList.add("hidden"));
    if ($("hvacUnitModal")) {
      $("hvacUnitModal").addEventListener("click", (e) => {
        if (e.target === $("hvacUnitModal")) $("hvacUnitModal").classList.add("hidden");
      });
    }
    if ($("hvacUnitModeSel")) $("hvacUnitModeSel").addEventListener("change", updateHvacModalConflictWarning);
    if ($("hvacUnitPowerSel")) $("hvacUnitPowerSel").addEventListener("change", updateHvacModalConflictWarning);
    if ($("btnHvacUnitApply")) $("btnHvacUnitApply").addEventListener("click", submitHvacUnitModal);
    if ($("btnHvacIdleOff")) {
      $("btnHvacIdleOff").addEventListener("click", async () => {
        const d = state.hvacData || {};
        const idleIds = Array.isArray(d.idle_on_unit_ids) ? d.idle_on_unit_ids : [];
        const idleRooms = Array.isArray(d.idle_on_rooms) ? d.idle_on_rooms : [];
        if (!idleIds.length) {
          showToast("ℹ️ 현재 수업 외 공실에 가동중인 에어컨이 없습니다.");
          return;
        }
        const roomTxt = idleRooms.length ? idleRooms.join(", ") : `${idleIds.length}대`;
        if (!confirm(`🪑 현재 수업(또는 시작 40분 전 예냉)이 없는 공실 강의실 [${roomTxt}]의 가동 중 실내기 ${idleIds.length}대를 일괄 OFF 할까요?`)) return;
        await submitHvacControl(idleIds, `공실 강의실(${roomTxt}) 일괄 OFF`, { power: "OFF" });
      });
    }
    if ($("btnHvacAllOff")) {
      $("btnHvacAllOff").addEventListener("click", async () => {
        const curOn = Number((state.hvacData && state.hvacData.running) || 0);
        const msg = curOn > 0
          ? `⚠️ 학원 중앙제어기(2층·5·6·7층)에서 현재 가동중인 에어컨·환기기를 실시간 확인해 모두 OFF 할까요?\n(화면 표시 기준 가동중 ${curOn}대 · 미갱신 기기 자동 포함)`
          : `⚠️ 화면상 가동중이 0대로 표시되어 있어도, 학원 중앙제어기(2층·5·6·7층)에서 실시간 확인 후 가동중인 기기를 모두 OFF 할까요?`;
        if (!confirm(msg)) return;
        await submitHvacControl(["__ALL_ON__"], "전 층 실시간 일괄 OFF", { power: "OFF" });
      });
    }

    $("btnPhotoModalClose").addEventListener("click", () => $("photoModal").classList.add("hidden"));
    $("photoModal").addEventListener("click", (e) => {
      if (e.target === $("photoModal")) $("photoModal").classList.add("hidden");
    });

    if ($("btnMyHistory")) $("btnMyHistory").addEventListener("click", openMyHistoryModal);
    if ($("btnMyHistoryClose")) $("btnMyHistoryClose").addEventListener("click", () => $("myHistoryModal").classList.add("hidden"));
    if ($("btnParkingReq")) $("btnParkingReq").addEventListener("click", () => openParkingReqModal(false));
    if ($("btnParkingClose")) $("btnParkingClose").addEventListener("click", () => $("parkingReqModal").classList.add("hidden"));
    if ($("btnParkingSubmit")) $("btnParkingSubmit").addEventListener("click", submitParkingRequest);
    if ($("btnFlushOffline")) $("btnFlushOffline").addEventListener("click", () => flushOfflineQueue(true));
    window.addEventListener("online", () => flushOfflineQueue(false));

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
        if (ver.role === "visitor_parking") {
          redirectToIsolatedParkingPortal(ver.role, ver.auth_token, ver.user_name || state.userName || "", ver.allowed_ticket, ver.subject || "");
          return;
        }
        state.authToken = ver.auth_token;
        state.userName = isValidRealName(ver.user_name) ? ver.user_name : (isValidRealName(state.userName) ? state.userName : "");
        saveStoredAuth(ver.auth_token, state.userName, 30, ver.role || "staff");
      } catch {
        // invalid URL token ignored
      }
    }

    await loadBootstrap(urlToken);
    await refreshOfflineBanner();
    if (navigator.onLine) {
      flushOfflineQueue(false);
    }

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
