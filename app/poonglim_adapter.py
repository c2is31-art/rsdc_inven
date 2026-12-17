"""
풍림빌딩(풍림프라자) 주차등록웹(poonglim1.iptime.org:8180 · ParkWin WEB할인) 직렬화 어댑터
(app/poonglim_adapter.py)

특징:
1. 단일 계정(`러셀`) 동시 로그인 충돌을 방지하기 위해 `_POONGLIM_LOCK` 직렬 큐 + 세션 쿠키 재사용을 적용합니다.
2. 서버측 권종 잠금: `visitor_parking`은 오직 `1시간(dcId=2, 1시간무료)`, `instructor_parking`은 오직 `무한(dcId=3, 완전무료)`만 허용합니다.
3. ParkWin WEB할인 공식 JSON 프로토콜:
   - 로그인: `POST /login.htm` (`loginId`, `loginPw`)
   - 할인권 목록: `POST /dcReg/getMyShopDcticList.json`
   - 차량 조회: `POST /dcReg/getInCarList.json` (`{"carNo": "2683"}`)
   - 할인 적용(2단계): `POST /dcReg/regDcticInfo` (`regMode: "valid"` 검증 → `regMode: "reg"` 확정)
4. Ops Vault(`data/ops_vault.json`) 또는 Render 환경변수(`POONGLIM_LOGIN_ID`, `POONGLIM_LOGIN_PW`)에서 자격 증명을 런타임 조회합니다.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional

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
_POONGLIM_SESSION_META: Dict[str, Any] = {
    "key": "",
    "logged_in_at": 0.0,
    "dc_catalog": None,
}
_POONGLIM_SESSION_TTL_SEC = 600.0

DEFAULT_PARKN_DISCOUNT_CATALOG: List[Dict[str, str]] = [
    {"dcId": "1", "dcNm": "3시간무료"},
    {"dcId": "2", "dcNm": "1시간무료"},
    {"dcId": "3", "dcNm": "완전무료"},
]

DEFAULT_ADAPTER_CONFIG: Dict[str, Any] = {
    "mode": "pending_mapping",  # "pending_mapping" | "http_direct"
    "base_url": "http://poonglim1.iptime.org:8180",
    "login_path": "/login.htm",
    "search_path": "/dcReg/getInCarList.json",
    "apply_path": "/dcReg/regDcticInfo",
    "plate_param": "carNo",
    "ticket_param": "dcId",
    "ticket_codes": {"1시간": "2", "무한": "3", "3시간": "1"},
    "visitor_pin": "",
    "instructor_pin": "",
    "timeout_sec": 10,
}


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
    _POONGLIM_SESSION_META["dc_catalog"] = None


def reset_poonglim_session() -> None:
    with _POONGLIM_LOCK:
        _clear_poonglim_session_unlocked()


def _looks_like_login_expired(resp: requests.Response) -> bool:
    if resp.status_code in (401, 403):
        return True
    headers = getattr(resp, "headers", None) or {}
    if str(headers.get("PARKN-PAGE-ID") or "").strip().upper() == "LOGIN":
        return True
    txt_low = (resp.text or "").lower()
    url_low = str(getattr(resp, "url", "") or "").lower()
    if "/login.htm" in url_low:
        return True
    has_pw_input = ('type="password"' in txt_low) or ("type='password'" in txt_low)
    return bool(has_pw_input and ("login" in url_low or "login" in txt_low))


def _post_with_auto_relogin(
    cfg: Dict[str, Any],
    creds: Dict[str, str],
    timeout_s: int,
    url: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    form_data: Optional[Dict[str, Any]] = None,
) -> requests.Response:
    """`_POONGLIM_LOCK`을 보유한 상태에서 호출: 세션 재사용 후 만료 시 1회 자동 재로그인."""
    sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=False)
    kwargs: Dict[str, Any] = {"timeout": timeout_s}
    if json_body is not None:
        kwargs["json"] = json_body
    else:
        kwargs["data"] = form_data or {}

    resp = sess.post(url, **kwargs)
    if _looks_like_login_expired(resp) and cfg.get("login_path"):
        sess = _get_authenticated_session(cfg, creds, timeout_s, force_relogin=True)
        resp = sess.post(url, **kwargs)
    return resp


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
        is_parkn = ".htm" in login_path.lower() or ":8180" in creds["url"] or ":9090" in creds["url"]
        if is_parkn:
            try:
                sess.get(login_url, timeout=timeout_s)
            except Exception:
                pass
            login_payload = {"loginId": creds["login_id"], "loginPw": creds["password"]}
        else:
            login_payload = {
                "id": creds["login_id"],
                "pw": creds["password"],
                "user_id": creds["login_id"],
                "user_pw": creds["password"],
            }
        l_resp = sess.post(login_url, data=login_payload, timeout=timeout_s)
        l_text = str(getattr(l_resp, "text", "") or "")
        m_err = re.search(r'id=["\']authExctionCode["\'][^>]*value=["\'](\d+)["\']', l_text)
        if m_err:
            code = m_err.group(1)
            raise RuntimeError(f"풍림 주차웹 로그인 인증 거부 (코드 {code})")

    _POONGLIM_SESSION = sess
    _POONGLIM_SESSION_META["key"] = sess_key
    _POONGLIM_SESSION_META["logged_in_at"] = time.time()
    _POONGLIM_SESSION_META["dc_catalog"] = None
    return sess


def extract_last4(plate: Any) -> str:
    digits = re.findall(r"\d", str(plate or ""))
    if len(digits) >= 4:
        return "".join(digits[-4:])
    return "".join(digits)


def normalize_plate(plate: Any) -> str:
    return re.sub(r"\s+", "", str(plate or "").strip())


def load_adapter_config() -> Dict[str, Any]:
    cfg = deepcopy(DEFAULT_ADAPTER_CONFIG)
    has_file = ADAPTER_CONFIG_PATH.is_file()
    if has_file:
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

    env_base = os.getenv("POONGLIM_BASE_URL", "").strip()
    if env_base:
        cfg["base_url"] = env_base
    env_mode = os.getenv("POONGLIM_ADAPTER_MODE", "").strip()
    if env_mode in ("pending_mapping", "http_direct"):
        cfg["mode"] = env_mode
    elif not has_file and os.getenv("POONGLIM_LOGIN_ID", "").strip() and os.getenv("POONGLIM_LOGIN_PW", "").strip():
        # Render 등 클라우드 환경변수에 풍림 계정이 설정된 경우 자동 http_direct 활성화
        cfg["mode"] = "http_direct"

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
    reset_poonglim_session()
    return merged


def _get_vault_poonglim_creds(cfg: Dict[str, Any]) -> Dict[str, str]:
    """Ops Vault(또는 환경변수)에서 풍림 로그인 ID/PW를 런타임에만 조회합니다."""
    env_id = os.getenv("POONGLIM_LOGIN_ID", "").strip()
    env_pw = os.getenv("POONGLIM_LOGIN_PW", "").strip()
    base_url = str(cfg.get("base_url") or "http://poonglim1.iptime.org:8180").strip()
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
                        item_url = str(item.get("url") or "").strip()
                        # 어댑터 설정의 명시적 포트가 있으면 우선 (구버전 80포트 방지)
                        eff_url = base_url if ":8180" in base_url else (item_url or base_url)
                        return {
                            "url": eff_url,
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


def _is_parkn_search_endpoint(search_path: str) -> bool:
    sp = str(search_path or "").strip().lower()
    return "getincarlist" in sp or sp.endswith(".json")


def _is_parkn_apply_endpoint(apply_path: str) -> bool:
    return "regdcticinfo" in str(apply_path or "").strip().lower()


def _format_parkn_minutes(mins_raw: Any) -> str:
    try:
        m_tot = int(float(mins_raw))
    except Exception:
        return ""
    if m_tot < 0:
        return ""
    h, m = divmod(m_tot, 60)
    if h > 0:
        return f"{h}시간 {m}분"
    return f"{m}분"


def _format_parkn_entry_time(item: Dict[str, Any]) -> str:
    raw_dt = re.sub(r"\D", "", str(item.get("inDtm") or ""))
    if len(raw_dt) >= 12:
        dt_lbl = f"입차 {raw_dt[4:6]}/{raw_dt[6:8]} {raw_dt[8:10]}:{raw_dt[10:12]}"
    else:
        dt_lbl = "입차 확인됨"
    after_pay = str(item.get("payAfterParkTime") or "").strip()
    if after_pay:
        dur_lbl = _format_parkn_minutes(after_pay)
        return f"{dt_lbl} · 사전정산 후 {dur_lbl}" if dur_lbl else dt_lbl
    dur_lbl = _format_parkn_minutes(item.get("totParkTime"))
    return f"{dt_lbl} · 주차 {dur_lbl}" if dur_lbl else dt_lbl


def _parkn_items_to_vehicles(
    rows: List[Dict[str, Any]],
    last4: str,
    norm_query: str,
    other_search: str = "0",
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen_io = set()
    for it in rows or []:
        if not isinstance(it, dict):
            continue
        io_id = str(it.get("ioId") or "").strip()
        if io_id and io_id in seen_io:
            continue
        if io_id:
            seen_io.add(io_id)

        car_no = normalize_plate(it.get("carNo") or "")
        car_no_no = normalize_plate(it.get("carNoNo") or extract_last4(car_no) or last4)
        if not car_no:
            continue
        meta_key = json.dumps(
            {
                "ioId": io_id,
                "carNo": car_no,
                "carNoNo": car_no_no,
                "inDtm": str(it.get("inDtm") or ""),
                "otherSearch": other_search,
            },
            ensure_ascii=False,
        )
        out.append(
            {
                "plate": car_no,
                "plate_last4": extract_last4(car_no_no or car_no) or last4,
                "entry_time": _format_parkn_entry_time(it),
                "car_key": meta_key,
            }
        )

    # 전체 차량번호를 입력한 경우 정확 일치 차량을 최상단/우선 필터링
    if len(norm_query) >= 5 and out:
        exact = [v for v in out if v["plate"] == norm_query]
        if exact:
            return exact
    return out


def _get_shop_discount_catalog(
    cfg: Dict[str, Any],
    creds: Dict[str, str],
    timeout_s: int,
) -> List[Dict[str, str]]:
    cached = _POONGLIM_SESSION_META.get("dc_catalog")
    if isinstance(cached, list) and cached:
        return cached
    try:
        catalog_url = _build_url(creds["url"], "/dcReg/getMyShopDcticList.json")
        resp = _post_with_auto_relogin(cfg, creds, timeout_s, catalog_url, json_body={})
        data = resp.json() if resp.status_code == 200 else {}
        rows = data.get("data") if isinstance(data, dict) else None
        if isinstance(rows, list) and rows:
            cleaned = [
                {
                    "dcId": str(r.get("dcId") or "").strip(),
                    "dcNm": str(r.get("dcNm") or "").strip(),
                }
                for r in rows
                if isinstance(r, dict) and str(r.get("dcId") or "").strip()
            ]
            if cleaned:
                _POONGLIM_SESSION_META["dc_catalog"] = cleaned
                return cleaned
    except Exception:
        pass
    return deepcopy(DEFAULT_PARKN_DISCOUNT_CATALOG)


def _parkn_error_message(result: Dict[str, Any]) -> str:
    code = str(result.get("data") or "").strip()
    limit = str(result.get("limit") or "").strip()
    dc_nm = str(result.get("dcNm") or "").strip()
    if code == "-2":
        return "이미 출차한 차량입니다."
    if code == "-1":
        return "풍림 주차장 로컬서버 통신에 실패했습니다."
    if code == "2":
        return "할인권 적용 정보가 없습니다. (코드 2)"
    if code in ("3", "5", "8", "10", "11"):
        return f"할인권 제한 매수를 초과했습니다. (코드 {code}" + (f", 제한 {limit}매)" if limit else ")")
    if code in ("4", "6"):
        return f"할인권 제한 시간을 초과했습니다. (코드 {code}" + (f", 제한 {limit}분)" if limit else ")")
    if code == "7":
        return f"할인권 잔여수량이 부족합니다. ({dc_nm or code})"
    if code == "9":
        return "다른 할인권과 이중으로 등록할 수 없습니다. (타 매장 등록 또는 중복 제한)"
    return f"풍림 주차권 적용 거절 (응답 코드: {code or '알수없음'})"


def _parse_parkn_car_key(car_key: str) -> Dict[str, Any]:
    s = str(car_key or "").strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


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
                    "message": "풍림빌딩 주차 계정 정보가 설정되지 않았습니다 (Ops Vault 또는 Render 환경변수 확인 필요).",
                }
            timeout_s = max(3, int(cfg.get("timeout_sec") or 10))
            try:
                search_url = _build_url(creds["url"], search_path)
                plate_param = str(cfg.get("plate_param") or "carNo")

                if _is_parkn_search_endpoint(search_path):
                    resp = _post_with_auto_relogin(
                        cfg, creds, timeout_s, search_url, json_body={plate_param: last4}
                    )
                    if resp.status_code >= 400:
                        return {
                            "ok": False,
                            "mode": "http_direct",
                            "vehicles": [],
                            "message": f"풍림 주차서버 조회 오류 (HTTP {resp.status_code})",
                        }
                    payload = resp.json() if resp.text else {}
                    rows = payload.get("data") if isinstance(payload, dict) else []
                    vehicles = _parkn_items_to_vehicles(rows or [], last4, norm, other_search="0")

                    if not vehicles and isinstance(payload, dict) and str(payload.get("otherLpr") or "") == "1":
                        other_url = _build_url(creds["url"], "/dcReg/getInCarOtherLprList.json")
                        resp_other = _post_with_auto_relogin(
                            cfg, creds, timeout_s, other_url, json_body={plate_param: last4}
                        )
                        if resp_other.status_code == 200 and resp_other.text:
                            other_payload = resp_other.json()
                            other_rows = other_payload.get("data") if isinstance(other_payload, dict) else []
                            vehicles = _parkn_items_to_vehicles(other_rows or [], last4, norm, other_search="1")

                    return {
                        "ok": True,
                        "mode": "http_direct",
                        "vehicles": vehicles,
                        "message": f"풍림 실서버 조회 완료 ({len(vehicles)}건)" if vehicles else f"뒷자리 '{last4}' 입차 차량을 찾지 못했습니다.",
                    }

                # 범용 HTML 폼 기반 엔드포인트 폴백
                resp = _post_with_auto_relogin(
                    cfg, creds, timeout_s, search_url, form_data={plate_param: last4}
                )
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
                apply_url = _build_url(creds["url"], apply_path)
                ticket_code = str((cfg.get("ticket_codes") or {}).get(ticket_type) or ticket_type)

                if _is_parkn_apply_endpoint(apply_path):
                    car_meta = _parse_parkn_car_key(car_key)
                    if not car_meta.get("ioId"):
                        # car_key에 ioId가 없으면 즉시 조회해서 최신 ioId/inDtm 확보
                        search_url = _build_url(creds["url"], str(cfg.get("search_path") or "/dcReg/getInCarList.json"))
                        s_resp = _post_with_auto_relogin(
                            cfg, creds, timeout_s, search_url, json_body={str(cfg.get("plate_param") or "carNo"): last4}
                        )
                        s_data = s_resp.json() if s_resp.status_code == 200 and s_resp.text else {}
                        rows = (s_data.get("data") if isinstance(s_data, dict) else []) or []
                        picked = None
                        for r in rows:
                            if normalize_plate(r.get("carNo")) == norm_p:
                                picked = r
                                break
                        if picked is None and rows:
                            picked = rows[0]
                        if picked:
                            car_meta = {
                                "ioId": str(picked.get("ioId") or ""),
                                "carNo": normalize_plate(picked.get("carNo") or norm_p),
                                "carNoNo": normalize_plate(picked.get("carNoNo") or last4),
                                "inDtm": str(picked.get("inDtm") or ""),
                                "otherSearch": "0",
                            }

                    if not car_meta.get("ioId"):
                        return {
                            "ok": False,
                            "sync_status": "차량미입차",
                            "message": f"입차 중인 차량({norm_p or last4})을 찾지 못했습니다.",
                        }

                    catalog = _get_shop_discount_catalog(cfg, creds, timeout_s)
                    target_name_hint = "1시간무료" if ticket_type == "1시간" else "완전무료"
                    target_dc_id = ticket_code
                    for item in catalog:
                        if item["dcId"] == ticket_code or target_name_hint in item["dcNm"]:
                            target_dc_id = item["dcId"]
                            break

                    dc_info = [
                        {
                            "dcId": str(item["dcId"]),
                            "dcNm": str(item["dcNm"]),
                            "cnt": "1" if str(item["dcId"]) == str(target_dc_id) else "0",
                        }
                        for item in catalog
                    ]
                    if not any(x["cnt"] == "1" for x in dc_info):
                        dc_info.append({"dcId": str(target_dc_id), "dcNm": target_name_hint, "cnt": "1"})

                    body_valid = {
                        "dcInfo": dc_info,
                        "ioId": str(car_meta["ioId"]),
                        "carNo": str(car_meta.get("carNo") or norm_p),
                        "carNoNo": str(car_meta.get("carNoNo") or last4),
                        "inDtm": str(car_meta.get("inDtm") or ""),
                        "otherSearch": str(car_meta.get("otherSearch") or "0"),
                        "coment": "",
                        "regMode": "valid",
                    }
                    r_valid = _post_with_auto_relogin(cfg, creds, timeout_s, apply_url, json_body=body_valid)
                    if r_valid.status_code >= 400:
                        return {
                            "ok": False,
                            "sync_status": "연동실패",
                            "message": f"풍림 할인 검증 오류 (HTTP {r_valid.status_code})",
                        }
                    res_v = r_valid.json() if r_valid.text else {}
                    if str((res_v or {}).get("data")) != "1":
                        return {
                            "ok": False,
                            "sync_status": "연동실패",
                            "message": _parkn_error_message(res_v if isinstance(res_v, dict) else {}),
                        }

                    body_reg = dict(body_valid, regMode="reg")
                    r_reg = _post_with_auto_relogin(cfg, creds, timeout_s, apply_url, json_body=body_reg)
                    if r_reg.status_code >= 400:
                        return {
                            "ok": False,
                            "sync_status": "연동실패",
                            "message": f"풍림 할인 적용 오류 (HTTP {r_reg.status_code})",
                        }
                    res_r = r_reg.json() if r_reg.text else {}
                    if str((res_r or {}).get("data")) != "1":
                        return {
                            "ok": False,
                            "sync_status": "연동실패",
                            "message": _parkn_error_message(res_r if isinstance(res_r, dict) else {}),
                        }

                    return {
                        "ok": True,
                        "sync_status": "연동완료",
                        "message": f"[{ticket_type}({target_name_hint})] 풍림 실서버 등록 완료 ({car_meta.get('carNo') or norm_p})",
                    }

                # 범용 HTML 폼 기반 엔드포인트 폴백
                plate_param = str(cfg.get("plate_param") or "car_no")
                ticket_param = str(cfg.get("ticket_param") or "ticket_type")
                apply_data = {plate_param: norm_p or last4, ticket_param: ticket_code, "car_key": car_key or norm_p or last4}
                resp = _post_with_auto_relogin(cfg, creds, timeout_s, apply_url, form_data=apply_data)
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
