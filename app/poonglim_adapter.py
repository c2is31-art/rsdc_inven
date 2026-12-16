"""
풍림빌딩 주차등록웹(poonglim1.iptime.org) 직렬화 어댑터 (app/poonglim_adapter.py)

특징:
1. 단일 계정(`러셀`) 동시 로그인 충돌을 방지하기 위해 `_POONGLIM_LOCK` 직렬 큐를 적용합니다.
2. 서버측 권종 잠금: `visitor_parking`은 오직 `1시간`, `instructor_parking`은 오직 `무한`만 허용합니다.
3. 주간 풍림 웹 엔드포인트 매핑 전(`pending_mapping` 모드)에도 차량 조회·DB 기록·통계 집계가 100% 작동하며,
   주간 스캔 후 `poonglim_kiosk_adapter.json`에 `login_path`/`search_path`/`apply_path`만 채우면 즉시 실서버 HTTP 연동(`http_direct`)으로 전환됩니다.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, Optional

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = BASE_DIR.parent
_OPS_ASSETS_DIR = WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets"
ADAPTER_CONFIG_PATH: Path = (
    (_OPS_ASSETS_DIR / "poonglim_kiosk_adapter.json")
    if _OPS_ASSETS_DIR.is_dir()
    else (BASE_DIR / "data" / "poonglim_kiosk_adapter.json")
)

_POONGLIM_LOCK = threading.Lock()
_POONGLIM_SESSION: Optional[requests.Session] = None
_POONGLIM_SESSION_META: Dict[str, Any] = {"key": "", "logged_in_at": 0.0}
_POONGLIM_SESSION_TTL_SEC = 600.0


def _clear_poonglim_session_unlocked() -> None:
    global _POONGLIM_SESSION
    if _POONGLIM_SESSION is not None:
        try:
            _POONGLIM_SESSION.close()
        except Exception:
            pass
    _POONGLIM_SESSION = None
    _POONGLIM_SESSION_META["key"] = ""
    _POONGLIM_SESSION_META["logged_in_at"] = 0.0


def reset_poonglim_session() -> None:
    with _POONGLIM_LOCK:
        _clear_poonglim_session_unlocked()


def _looks_like_login_expired(resp: requests.Response) -> bool:
    if resp.status_code in (401, 403):
        return True
    txt_low = (resp.text or "").lower()
    url_low = str(getattr(resp, "url", "") or "").lower()
    has_pw_input = ('type="password"' in txt_low) or ("type='password'" in txt_low)
    return bool(has_pw_input and ("login" in url_low or "login" in txt_low))


def _get_authenticated_session(
    cfg: Dict[str, Any],
    creds: Dict[str, str],
    timeout_s: int,
    force_relogin: bool = False,
) -> requests.Session:
    """`_POONGLIM_LOCK`을 보유한 상태에서만 호출: 인증된 풍림 `requests.Session`을 재사용합니다."""
    global _POONGLIM_SESSION
    login_path = str(cfg.get("login_path") or "").strip()
    sess_key = f"{creds['url']}|{login_path}|{creds['login_id']}"
    now_ts = time.time()

    if (
        not force_relogin
        and _POONGLIM_SESSION is not None
        and _POONGLIM_SESSION_META.get("key") == sess_key
        and (now_ts - float(_POONGLIM_SESSION_META.get("logged_in_at") or 0.0) < _POONGLIM_SESSION_TTL_SEC)
    ):
        return _POONGLIM_SESSION

    _clear_poonglim_session_unlocked()
    sess = requests.Session()
    if login_path:
        login_url = _build_url(creds["url"], login_path)
        sess.post(
            login_url,
            data={
                "id": creds["login_id"],
                "pw": creds["password"],
                "user_id": creds["login_id"],
                "user_pw": creds["password"],
            },
            timeout=timeout_s,
        )
    _POONGLIM_SESSION = sess
    _POONGLIM_SESSION_META["key"] = sess_key
    _POONGLIM_SESSION_META["logged_in_at"] = time.time()
    return sess

DEFAULT_ADAPTER_CONFIG: Dict[str, Any] = {
    "mode": "pending_mapping",  # "pending_mapping" | "http_direct"
    "base_url": "http://poonglim1.iptime.org/",
    "login_path": "",
    "search_path": "",
    "apply_path": "",
    "plate_param": "car_no",
    "ticket_param": "ticket_type",
    "ticket_codes": {"1시간": "1H", "무한": "UNLIMITED"},
    "visitor_pin": "",
    "instructor_pin": "",
    "timeout_sec": 10,
}


def extract_last4(plate: Any) -> str:
    digits = re.findall(r"\d", str(plate or ""))
    if len(digits) >= 4:
        return "".join(digits[-4:])
    return "".join(digits)


def normalize_plate(plate: Any) -> str:
    return re.sub(r"\s+", "", str(plate or "").strip())


def load_adapter_config() -> Dict[str, Any]:
    cfg = deepcopy(DEFAULT_ADAPTER_CONFIG)
    if ADAPTER_CONFIG_PATH.is_file():
        try:
            raw = json.loads(ADAPTER_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in (
                    "mode",
                    "base_url",
                    "login_path",
                    "search_path",
                    "apply_path",
                    "plate_param",
                    "ticket_param",
                    "visitor_pin",
                    "instructor_pin",
                    "timeout_sec",
                ):
                    if k in raw:
                        cfg[k] = raw[k]
                if isinstance(raw.get("ticket_codes"), dict):
                    cfg["ticket_codes"].update(raw["ticket_codes"])
        except Exception:
            pass
    if str(cfg.get("mode")) not in ("pending_mapping", "http_direct"):
        cfg["mode"] = "pending_mapping"
    return cfg


def save_adapter_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    merged = load_adapter_config()
    if isinstance(cfg, dict):
        for k in (
            "mode",
            "base_url",
            "login_path",
            "search_path",
            "apply_path",
            "plate_param",
            "ticket_param",
            "visitor_pin",
            "instructor_pin",
            "timeout_sec",
        ):
            if k in cfg:
                merged[k] = cfg[k]
        if isinstance(cfg.get("ticket_codes"), dict):
            merged["ticket_codes"].update(cfg["ticket_codes"])
    ADAPTER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ADAPTER_CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ADAPTER_CONFIG_PATH)
    return merged


def _get_vault_poonglim_creds(cfg: Dict[str, Any]) -> Dict[str, str]:
    """Ops Vault(또는 환경변수)에서 풍림 로그인 ID/PW를 런타임에만 조회합니다."""
    env_id = os.getenv("POONGLIM_LOGIN_ID", "").strip()
    env_pw = os.getenv("POONGLIM_LOGIN_PW", "").strip()
    base_url = str(cfg.get("base_url") or "http://poonglim1.iptime.org/").strip()
    if env_id and env_pw:
        return {"url": base_url, "login_id": env_id, "password": env_pw}

    vault_path = WORKSPACE_ROOT / "academy_ops_hub" / "data" / "ops_vault.json"
    if vault_path.is_file():
        try:
            items = json.loads(vault_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if (
                        str(item.get("id") or "") == "vault_parking_poonglim"
                        or "풍림" in str(item.get("name") or "")
                        or "poonglim" in str(item.get("url") or "").lower()
                    ):
                        return {
                            "url": str(item.get("url") or base_url).strip() or base_url,
                            "login_id": str(item.get("login_id") or "").strip(),
                            "password": str(item.get("password") or ""),
                        }
        except Exception:
            pass
    return {"url": base_url, "login_id": "", "password": ""}


def _build_url(base_url: str, path: str) -> str:
    p = str(path or "").strip()
    if p.startswith("http://") or p.startswith("https://"):
        return p
    return f"{base_url.rstrip('/')}/{p.lstrip('/')}"


def lookup_vehicle_poonglim(plate_or_last4: str) -> Dict[str, Any]:
    """
    차량번호(뒷4자리 우선)로 풍림 주차웹(또는 대기 어댑터)에서 입차 차량을 조회합니다.
    """
    norm = normalize_plate(plate_or_last4)
    last4 = extract_last4(norm)
    if len(last4) != 4:
        return {
            "ok": False,
            "mode": "invalid",
            "vehicles": [],
            "message": "차량번호 숫자 4자리를 정확히 입력해 주세요.",
        }

    cfg = load_adapter_config()
    mode = str(cfg.get("mode") or "pending_mapping")
    search_path = str(cfg.get("search_path") or "").strip()

    if mode == "http_direct" and search_path:
        with _POONGLIM_LOCK:
            creds = _get_vault_poonglim_creds(cfg)
            if not creds.get("login_id") or not creds.get("password"):
                return {
                    "ok": False,
                    "mode": "http_direct",
                    "vehicles": [],
                    "message": "풍림빌딩 주차 계정 정보가 설정되지 않았습니다 (Ops Vault 확인 필요).",
                }
            timeout_s = max(3, int(cfg.get("timeout_sec") or 10))
            try:
                sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=False)
                search_url = _build_url(creds["url"], search_path)
                plate_param = str(cfg.get("plate_param") or "car_no")
                resp = sess.post(search_url, data={plate_param: last4}, timeout=timeout_s)
                if _looks_like_login_expired(resp) and cfg.get("login_path"):
                    sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=True)
                    resp = sess.post(search_url, data={plate_param: last4}, timeout=timeout_s)
                resp.encoding = resp.apparent_encoding or "utf-8"
                text = resp.text or ""
                plate_hits = re.findall(r"\d{2,3}[가-힣]\d{4}", text)
                uniq_hits = list(dict.fromkeys([normalize_plate(p) for p in plate_hits if extract_last4(p) == last4]))
                vehicles = [
                    {
                        "plate": p,
                        "plate_last4": last4,
                        "entry_time": "풍림 실서버 조회됨",
                        "car_key": p,
                    }
                    for p in uniq_hits
                ]
                if not vehicles and last4 in text:
                    vehicles = [
                        {
                            "plate": norm if len(norm) > 4 else f"차량({last4})",
                            "plate_last4": last4,
                            "entry_time": "풍림 실서버 조회됨",
                            "car_key": last4,
                        }
                    ]
                return {
                    "ok": True,
                    "mode": "http_direct",
                    "vehicles": vehicles,
                    "message": f"풍림 주차서버 조회 완료 ({len(vehicles)}건)" if vehicles else f"뒷자리 '{last4}' 입차 내역을 찾지 못했습니다.",
                }
            except Exception as exc:
                _clear_poonglim_session_unlocked()
                return {
                    "ok": False,
                    "mode": "http_direct",
                    "vehicles": [],
                    "message": f"풍림 주차서버 접속 지연/오류: {exc}",
                }

    # pending_mapping 모드 (야간·주간 엔드포인트 매핑 전)
    display_plate = norm if len(norm) >= 5 else last4
    return {
        "ok": True,
        "mode": "pending_mapping",
        "vehicles": [
            {
                "plate": display_plate,
                "plate_last4": last4,
                "entry_time": "풍림 웹 연동 대기중 (등록 기록 저장)",
                "car_key": display_plate,
            }
        ],
        "message": f"조회 번호 `{last4}` 확인됨 (주간 풍림 웹 매핑 전으로 Ops Hub 이력 저장 모드로 동작합니다).",
    }


def apply_parking_ticket_poonglim(
    plate: str,
    plate_last4: str,
    ticket_type: str,
    role: str,
    user_name: str = "",
    car_key: str = "",
) -> Dict[str, Any]:
    """
    서버 측 권종 잠금을 검증한 뒤 풍림 웹(또는 대기 어댑터)에 주차권을 적용합니다.
    """
    expected_ticket = "1시간" if role == "visitor_parking" else ("무한" if role == "instructor_parking" else "")
    if not expected_ticket or ticket_type != expected_ticket:
        return {
            "ok": False,
            "sync_status": "권한차단",
            "message": f"허용되지 않은 권종입니다. ({role} 계정은 '{expected_ticket}'만 가능합니다.)",
        }

    norm_p = normalize_plate(plate) or normalize_plate(plate_last4)
    last4 = extract_last4(plate_last4 or norm_p)
    cfg = load_adapter_config()
    mode = str(cfg.get("mode") or "pending_mapping")
    apply_path = str(cfg.get("apply_path") or "").strip()

    if mode == "http_direct" and apply_path:
        with _POONGLIM_LOCK:
            creds = _get_vault_poonglim_creds(cfg)
            if not creds.get("login_id") or not creds.get("password"):
                return {
                    "ok": False,
                    "sync_status": "연동실패",
                    "message": "풍림빌딩 주차 계정 정보가 설정되지 않았습니다.",
                }
            timeout_s = max(3, int(cfg.get("timeout_sec") or 10))
            try:
                sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=False)
                ticket_code = str((cfg.get("ticket_codes") or {}).get(ticket_type) or ticket_type)
                plate_param = str(cfg.get("plate_param") or "car_no")
                ticket_param = str(cfg.get("ticket_param") or "ticket_type")
                apply_url = _build_url(creds["url"], apply_path)
                apply_data = {plate_param: norm_p or last4, ticket_param: ticket_code, "car_key": car_key or norm_p or last4}
                resp = sess.post(apply_url, data=apply_data, timeout=timeout_s)
                if _looks_like_login_expired(resp) and cfg.get("login_path"):
                    sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=True)
                    resp = sess.post(apply_url, data=apply_data, timeout=timeout_s)
                if resp.status_code >= 400:
                    return {
                        "ok": False,
                        "sync_status": "연동실패",
                        "message": f"풍림 서버 응답 오류 (HTTP {resp.status_code})",
                    }
                return {
                    "ok": True,
                    "sync_status": "연동완료",
                    "message": f"[{ticket_type}] 풍림 주차등록 완료 ({norm_p or last4})",
                }
            except Exception as exc:
                _clear_poonglim_session_unlocked()
                return {
                    "ok": False,
                    "sync_status": "연동실패",
                    "message": f"풍림 서버 통신 실패: {exc}",
                }

    return {
        "ok": True,
        "sync_status": "연동대기_매핑전",
        "message": f"[{ticket_type}] 등록 기록 저장 완료 ({norm_p or last4}) — 주간 풍림 웹 매핑 완료 시 실서버 즉시 연동됩니다.",
    }
