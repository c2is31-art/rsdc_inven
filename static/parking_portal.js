/* 러셀대치 방문객 1시간 무료주차 키오스크 전용 포털 JS */
(() => {
  "use strict";

  const STORAGE_KEY = "rsdc_parking_portal_auth_v1";

  const state = {
    role: "",
    token: "",
    userName: "",
    allowedTicket: "",
    visitorDigits: "",
    visitorBusy: false,
    wakeLock: null,
    resetTimer: null,
    idleResetTimer: null,
    keepAliveTimer: null,
  };
  const VISITOR_IDLE_RESET_MS = 45000;

  function bumpVisitorIdleTimer() {
    if (state.idleResetTimer) {
      clearTimeout(state.idleResetTimer);
      state.idleResetTimer = null;
    }
    if (state.role !== "visitor_parking") return;
    const hasPending = Boolean(state.visitorDigits) || ($("visitorResultBox") && !$("visitorResultBox").classList.contains("hidden"));
    if (!hasPending) return;
    state.idleResetTimer = setTimeout(() => {
      if ($("visitorOverlay") && $("visitorOverlay").classList.contains("hidden")) {
        resetVisitorKiosk();
      }
    }, VISITOR_IDLE_RESET_MS);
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

  function loadAuth() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const obj = JSON.parse(raw);
      return obj && obj.token ? obj : null;
    } catch {
      return null;
    }
  }

  function saveAuth(authObj) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(authObj));
    } catch {
      // ignore storage quota
    }
  }

  function clearAuth() {
    try {
      localStorage.removeItem(STORAGE_KEY);
      const mainRaw = localStorage.getItem("rsdc_auth_v1");
      if (mainRaw) {
        const parsed = JSON.parse(mainRaw);
        if (parsed && (parsed.role === "instructor_parking" || parsed.role === "visitor_parking")) {
          localStorage.removeItem("rsdc_auth_v1");
        }
      }
    } catch {
      // ignore
    }
    state.role = "";
    state.token = "";
    state.userName = "";
    state.allowedTicket = "";
  }

  async function apiJson(url, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (state.token) {
      headers["X-RSDC-Parking-Auth"] = state.token;
    }
    const resp = await fetch(url, Object.assign({}, opts, { headers }));
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = {};
    }
    if (!resp.ok) {
      const err = new Error(data.detail || `요청 오류 (HTTP ${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  // ---------------------------------------------------------------------------
  // Screen Wake Lock (화면 안 꺼지게 유지) & Fullscreen API
  // ---------------------------------------------------------------------------
  async function requestWakeLock() {
    const pill = $("wakeStatusPill");
    if (!("wakeLock" in navigator)) {
      if (pill) pill.textContent = "ℹ️ 브라우저 WakeLock 미지원";
      return;
    }
    try {
      state.wakeLock = await navigator.wakeLock.request("screen");
      if (pill) pill.textContent = "🟢 화면 켜짐 유지 중";
      state.wakeLock.addEventListener("release", () => {
        if (pill) pill.textContent = "🟡 화면유지 재요청 대기";
      });
    } catch {
      if (pill) pill.textContent = "🟡 터치 시 화면유지 활성";
    }
  }

  function getFullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || document.msFullscreenElement || null;
  }

  function syncFullscreenButton() {
    const btn = $("btnFullscreen");
    if (!btn) return;
    btn.textContent = getFullscreenElement() ? "✕ 전체화면 종료" : "⛶ 전체화면";
  }

  async function toggleFullscreen() {
    const el = document.documentElement;
    const active = getFullscreenElement();
    try {
      if (!active) {
        if (el.requestFullscreen) {
          try {
            await el.requestFullscreen({ navigationUI: "hide" });
          } catch {
            await el.requestFullscreen();
          }
        } else if (el.webkitRequestFullscreen) {
          await el.webkitRequestFullscreen();
        } else if (el.msRequestFullscreen) {
          await el.msRequestFullscreen();
        } else {
          alert("이 브라우저에서는 전체화면 API를 직접 지원하지 않습니다.\n브라우저 메뉴의 [홈 화면에 추가]로 실행하면 전체화면 키오스크로 열립니다.");
        }
      } else {
        if (document.exitFullscreen) {
          await document.exitFullscreen();
        } else if (document.webkitExitFullscreen) {
          await document.webkitExitFullscreen();
        } else if (document.msExitFullscreen) {
          await document.msExitFullscreen();
        }
      }
    } catch {
      alert("전체화면 전환이 브라우저에서 차단되었습니다.\n화면 터치 후 다시 누르거나, 브라우저 메뉴 → [홈 화면에 추가]를 이용해 주세요.");
    } finally {
      syncFullscreenButton();
    }
  }

  // ---------------------------------------------------------------------------
  // 화면 전환 (역할별 완전 격리)
  // ---------------------------------------------------------------------------
  function renderScreen() {
    $("viewLogin").classList.add("hidden");
    $("viewVisitor").classList.add("hidden");
    $("btnAdminUnlock").classList.add("hidden");

    const titleEl = $("portalTitle");
    if (!state.token || state.role !== "visitor_parking") {
      document.title = "방문객 1시간 무료주차 키오스크";
      if (titleEl) titleEl.textContent = "방문객 1시간 무료주차 키오스크";
      $("viewLogin").classList.remove("hidden");
      return;
    }

    document.title = "방문객 1시간 무료주차 키오스크";
    if (titleEl) titleEl.textContent = "방문객 1시간 무료주차 키오스크";
    $("viewVisitor").classList.remove("hidden");
    $("btnAdminUnlock").classList.remove("hidden");
    requestWakeLock();
    updatePlateDisplay();
  }

  async function handleLogin() {
    $("loginError").textContent = "";
    const pin = ($("loginPinInput").value || "").trim();
    if (!pin) {
      $("loginError").textContent = "PIN 번호를 입력해 주세요.";
      return;
    }

    try {
      const res = await apiJson("/api/parking-portal/auth", {
        method: "POST",
        body: JSON.stringify({ mode: "visitor", pin, user_name: "방문객 키오스크" }),
      });
      state.role = res.role;
      state.token = res.auth_token;
      state.userName = res.user_name;
      state.allowedTicket = res.allowed_ticket;
      saveAuth({
        role: res.role,
        token: res.auth_token,
        userName: res.user_name,
        allowedTicket: res.allowed_ticket,
      });
      $("loginPinInput").value = "";
      renderScreen();
    } catch (err) {
      $("loginError").textContent = err.message || "로그인에 실패했습니다.";
    }
  }

  // ---------------------------------------------------------------------------
  // 방문객 키오스크 로직 (1시간 전용 · 5초 초기화)
  // ---------------------------------------------------------------------------
  function updatePlateDisplay() {
    const padded = state.visitorDigits.split("");
    while (padded.length < 4) padded.push("_");
    $("visitorPlateDisplay").textContent = padded.join(" ");
  }

  function handleKeypadPress(key) {
    if (state.visitorBusy) return;
    $("visitorError").textContent = "";
    if (key === "clear") {
      state.visitorDigits = "";
      $("visitorResultBox").classList.add("hidden");
    } else if (key === "back") {
      state.visitorDigits = state.visitorDigits.slice(0, -1);
    } else if (/^\d$/.test(key) && state.visitorDigits.length < 4) {
      state.visitorDigits += key;
    }
    updatePlateDisplay();
    bumpVisitorIdleTimer();
  }

  function showVisitorOverlay(title, desc, isWarn = false) {
    if (state.resetTimer) clearInterval(state.resetTimer);
    $("visitorOverlayBox").classList.toggle("warn", isWarn);
    $("visitorOverlayIcon").textContent = isWarn ? "🚫" : "✅";
    $("visitorOverlayTitle").textContent = title;
    $("visitorOverlayDesc").textContent = desc;
    $("visitorOverlay").classList.remove("hidden");

    let left = 5;
    $("resetCountdown").textContent = String(left);
    state.resetTimer = setInterval(() => {
      left -= 1;
      $("resetCountdown").textContent = String(Math.max(0, left));
      if (left <= 0) {
        resetVisitorKiosk();
      }
    }, 1000);
  }

  function resetVisitorKiosk() {
    if (state.resetTimer) {
      clearInterval(state.resetTimer);
      state.resetTimer = null;
    }
    $("visitorOverlay").classList.add("hidden");
    $("visitorResultBox").classList.add("hidden");
    $("visitorVehicleList").innerHTML = "";
    $("visitorError").textContent = "";
    state.visitorDigits = "";
    if (state.idleResetTimer) {
      clearTimeout(state.idleResetTimer);
      state.idleResetTimer = null;
    }
    updatePlateDisplay();
  }

  async function handleVisitorLookup() {
    if (state.visitorBusy) return;
    $("visitorError").textContent = "";
    if (state.visitorDigits.length !== 4) {
      $("visitorError").textContent = "차량번호 숫자 4자리를 모두 눌러 주세요.";
      return;
    }
    const lookupBtn = $("btnVisitorLookup");
    state.visitorBusy = true;
    if (lookupBtn) {
      lookupBtn.disabled = true;
      lookupBtn.textContent = "⏳ 차량 조회 중...";
    }
    try {
      const res = await apiJson("/api/parking-portal/lookup", {
        method: "POST",
        body: JSON.stringify({ plate_last4: state.visitorDigits }),
      });
      if (res.already_registered_today) {
        showVisitorOverlay(
          "금일 1시간 주차 이미 등록됨",
          `차량번호 [${state.visitorDigits}]는 오늘 이미 1시간 무료주차가 등록되어 있습니다.\n6층 데스크에 문의해주세요.`,
          true
        );
        return;
      }
      if (!res.ok) {
        showVisitorOverlay(
          "주차 처리 오류 안내",
          "주차 처리 중 오류가 발생했습니다.\n6층 데스크에 문의해주세요.",
          true
        );
        return;
      }
      const vehicles = res.vehicles || [];
      if (!vehicles.length) {
        $("visitorResultBox").classList.add("hidden");
        showVisitorOverlay(
          "차량 조회 불가",
          `차량번호 [${state.visitorDigits}] 조회 내역이 없거나 오류가 발생했습니다.\n6층 데스크에 문의해주세요.`,
          true
        );
        return;
      }
      $("visitorResultBox").classList.remove("hidden");
      bumpVisitorIdleTimer();
      $("visitorVehicleList").innerHTML = vehicles
        .map(
          (v, idx) => `
          <div class="vehicle-item">
            <div style="font-size:18px;font-weight:900;color:#0F172A;">🚗 ${esc(v.plate || v.plate_last4)}</div>
            <div style="font-size:12.5px;color:#475569;margin:4px 0 10px;">${esc(v.entry_time || "")}</div>
            <button type="button" class="btn-primary green btn-apply-1h" data-idx="${idx}">⏱️ 1시간 무료주차 등록</button>
          </div>`
        )
        .join("");

      $("visitorVehicleList").querySelectorAll(".btn-apply-1h").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const picked = vehicles[Number(btn.dataset.idx)] || vehicles[0];
          btn.disabled = true;
          btn.textContent = "등록 처리 중...";
          try {
            const regRes = await apiJson("/api/parking-portal/register", {
              method: "POST",
              body: JSON.stringify({
                plate: picked.plate || state.visitorDigits,
                plate_last4: picked.plate_last4 || state.visitorDigits,
                ticket_type: "1시간",
                car_key: picked.car_key || "",
              }),
            });
            showVisitorOverlay(
              "1시간 무료주차 등록 완료",
              `차량 [${regRes.plate}]에 1시간 무료주차가 등록되었습니다. 감사합니다.`,
              false
            );
          } catch (err) {
            if (err.status === 401) {
              clearAuth();
              renderScreen();
              return;
            }
            if (err.status === 409) {
              showVisitorOverlay("중복 등록 제한", err.message, true);
            } else {
              showVisitorOverlay(
                "주차 처리 오류 안내",
                "주차 처리 중 오류가 발생했습니다.\n6층 데스크에 문의해주세요.",
                true
              );
            }
          }
        });
      });
    } catch (err) {
      if (err.status === 401) {
        clearAuth();
        renderScreen();
        return;
      }
      showVisitorOverlay(
        "주차 처리 오류 안내",
        "주차 처리 중 오류가 발생했습니다.\n6층 데스크에 문의해주세요.",
        true
      );
    } finally {
      state.visitorBusy = false;
      if (lookupBtn) {
        lookupBtn.disabled = false;
        lookupBtn.textContent = "🔍 차량번호 조회";
      }
    }
  }

  // ---------------------------------------------------------------------------
  // 관리자 잠금 해제 모달
  // ---------------------------------------------------------------------------
  async function handleAdminUnlock() {
    $("adminUnlockErr").textContent = "";
    const pin = ($("adminUnlockPin").value || "").trim();
    if (!pin) {
      $("adminUnlockErr").textContent = "관리자 PIN을 입력하세요.";
      return;
    }
    try {
      await apiJson("/api/parking-portal/unlock", {
        method: "POST",
        body: JSON.stringify({ pin }),
      });
      $("adminUnlockPin").value = "";
      $("adminUnlockModal").classList.add("hidden");
      clearAuth();
      renderScreen();
    } catch (err) {
      $("adminUnlockErr").textContent = err.message || "PIN 확인 실패";
    }
  }

  // ---------------------------------------------------------------------------
  // 5분 주기 Keep-Alive 핑 (Render 슬립/콜드부트 방지)
  // ---------------------------------------------------------------------------
  function pingServerKeepAlive() {
    fetch("/api/health", { method: "GET", cache: "no-store" }).catch(() => null);
  }

  function startKeepAlivePing() {
    if (state.keepAliveTimer) {
      clearInterval(state.keepAliveTimer);
      state.keepAliveTimer = null;
    }
    pingServerKeepAlive();
    state.keepAliveTimer = setInterval(pingServerKeepAlive, 5 * 60 * 1000);
  }

  // ---------------------------------------------------------------------------
  // 초기화
  // ---------------------------------------------------------------------------
  function init() {
    const stored = loadAuth();
    if (stored && stored.role === "visitor_parking") {
      state.role = stored.role;
      state.token = stored.token;
      state.userName = stored.userName;
      state.allowedTicket = stored.allowedTicket;
    } else if (stored) {
      clearAuth();
    }

    $("btnPortalLogin").addEventListener("click", handleLogin);
    $("loginPinInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") handleLogin();
    });

    $("visitorKeypad").querySelectorAll(".key-btn").forEach((btn) => {
      btn.addEventListener("click", () => handleKeypadPress(btn.dataset.key));
    });
    $("btnVisitorLookup").addEventListener("click", handleVisitorLookup);
    $("btnOverlayReset").addEventListener("click", resetVisitorKiosk);

    $("btnFullscreen").addEventListener("click", toggleFullscreen);
    document.addEventListener("fullscreenchange", syncFullscreenButton);
    document.addEventListener("webkitfullscreenchange", syncFullscreenButton);
    syncFullscreenButton();
    $("btnAdminUnlock").addEventListener("click", () => {
      $("adminUnlockErr").textContent = "";
      $("adminUnlockModal").classList.remove("hidden");
    });
    $("btnCancelUnlock").addEventListener("click", () => $("adminUnlockModal").classList.add("hidden"));
    $("btnConfirmUnlock").addEventListener("click", handleAdminUnlock);

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        pingServerKeepAlive();
        if (state.role === "visitor_parking") {
          requestWakeLock();
        }
      }
    });
    document.addEventListener("contextmenu", (e) => {
      if (state.role === "visitor_parking") e.preventDefault();
    });
    ["touchstart", "click"].forEach((ev) => {
      document.addEventListener(ev, bumpVisitorIdleTimer, { passive: true });
    });

    startKeepAlivePing();
    renderScreen();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
