"""
러셀대치 현장 모바일 웹앱 (rsdc_inven) FastAPI 백엔드 (app/main.py)
- 무깜빡임 모바일 SPA + PWA 서빙 (`/` + `/static/*` + `/manifest.json` + `/sw.js`)
- `/api/health`: 24시간 Always-On keep_alive 헬스체크
- `/api/bootstrap`: 초기 데이터 일괄 로드 (인증 시 마감실사 포함, 미인증 시 무로그인 재고·고장신고만)
- `/api/audit/submit`: 조교 일일마감실사 제출 및 두레이 전송
- `/api/parse-product` & `/api/stock/match`: 구매요청 AI 상품 파싱 및 보유재고/보관장소 경고
- `/api/purchase/submit`: 구매요청 등록 및 두레이 전송
- `/api/tickets` & `/api/tickets/submit`: 무로그인 QR/2단계 타일 고장신고 & 타임라인·완료사진 조회
"""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import sheets_service
from app.poonglim_adapter import (
    apply_parking_ticket_poonglim,
    extract_last4,
    lookup_vehicle_poonglim,
    normalize_plate as normalize_parking_plate,
)
from app.product_parser import parse_product_input
from app.sheets_service import (
    DEFAULT_STORAGE_LOCATION,
    FLOOR_COLUMNS,
    MASTER_COLUMNS,
    PURCHASE_REQUEST_COLUMNS,
    SHEET_FACILITY_LEGACY,
    SHEET_MASTER,
    SHEET_PURCHASE_REQUESTS,
    SHEET_TICKETS,
    TICKET_COLUMNS,
    _link_bidet_or_copier_if_matched,
    append_ws_row,
    build_bootstrap_payload,
    check_and_send_audit_reminder_cloud,
    check_visitor_parking_duplicate_today,
    create_hvac_user_schedule_mobile,
    delete_hvac_user_schedule_mobile,
    enqueue_hvac_remote_command,
    format_tickets_list,
    get_expected_auth_cfg,
    get_hvac_command_status,
    get_hvac_mobile_snapshot,
    get_kst_now,
    get_my_parking_status,
    get_my_submission_history,
    get_parking_portal_auth_cfg,
    get_daily_classroom_schedule,
    kst_now,
    load_hvac_controller_schedules_mobile,
    load_hvac_user_schedules_mobile,
    load_signage_portraits_bundle,
    normalize_battery_name,
    normalize_master_df,
    read_ws_df,
    record_visitor_parking_log,
    register_special_teacher_plate,
    save_class_setup_status,
    save_uploaded_photo,
    search_master_stock_matches,
    send_dooray_message,
    submit_daily_audit_payload,
    submit_parking_change_request,
    sync_visitor_parking_row_to_gsheet,
    toggle_hvac_user_schedule_mobile,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

_COMMIT_SHORT = os.getenv("RENDER_GIT_COMMIT", "").strip()[:7]
APP_VERSION = "v5.0.37"
APP_UPDATED_AT = "2027-01-02 16:00 KST"
PORTRAITS_JSON_PATH = BASE_DIR / "app" / "data" / "signage_portraits.json"
_NO_CACHE_HEADERS: Dict[str, str] = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _runtime_build_id() -> str:
    return f"{APP_VERSION}-{_COMMIT_SHORT}" if _COMMIT_SHORT else APP_VERSION

app = FastAPI(title="러셀대치 퀵체크 (rsdc_inven)", version="5.0.16")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

sheets_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class AuthVerifyRequest(BaseModel):
    pin: str = ""
    token: str = ""
    user_name: str = ""


class AuditEntryItem(BaseModel):
    floor: str
    품목ID: str = ""
    품목명: str
    실사_입력단위: str = "박스+낱개 병행"
    박스당_입수량: int = 1
    박스_단위명: str = "박스"
    낱개_단위명: str = "개"
    금일마감_박스: int = 0
    금일마감_낱개: int = 0
    전일마감수량: int = 0
    금일입고량: int = 0
    안전재고_기준: int = 5
    급감_사유: str = ""
    transfer_to_floor: str = ""
    transfer_qty: int = 0


class AuditSubmitRequest(BaseModel):
    auditor_name: str = "마감조교"
    target_floors: List[str] = Field(default_factory=list)
    entries: List[AuditEntryItem]


class PurchaseSubmitRequest(BaseModel):
    requester: str = "현장담당"
    floor: str = "7층"
    item_name: str
    spec: str = ""
    qty: int = 1
    est_price: int = 0
    urgency: str = "P1 (당일·24시간 내)"
    reason: str = ""
    product_url: str = ""
    override_confirmed: bool = False


class ParkingChangeRequest(BaseModel):
    requester_name: str
    category: str = "강사"
    change_type: str = "차량 교체"
    old_plate: str = ""
    old_plate_last4: str = ""
    new_plate: str
    reason: str = ""


class ParkingPortalAuthRequest(BaseModel):
    mode: str = "visitor"  # "visitor" | "instructor"
    pin: str = ""
    user_name: str = ""


class ParkingPortalUnlockRequest(BaseModel):
    pin: str = ""


class ParkingPortalLookupRequest(BaseModel):
    plate_last4: str = ""
    user_name: str = ""


class ParkingPortalRegisterRequest(BaseModel):
    plate: str = ""
    plate_last4: str = ""
    ticket_type: str = ""
    car_key: str = ""
    user_name: str = ""
    note: str = ""


class HvacControlRequest(BaseModel):
    actor: str = ""
    target_summary: str = ""
    unit_ids: List[str]
    power: Optional[str] = None
    mode: Optional[str] = None
    settemp: Optional[float] = None
    fanspeed: Optional[str] = None


class HvacScheduleCreateRequest(BaseModel):
    actor: str = ""
    title: str = ""
    repeat_type: str = "매일"
    target_date: str = ""
    exec_time: str
    action_power: str = "OFF"
    unit_ids: List[str]
    target_summary: str = ""
    mode: Optional[str] = None
    settemp: Optional[float] = None
    fanspeed: Optional[str] = None


class SpecialTeacherPlateRequest(BaseModel):
    teacher_name: str
    plate: str
    subject: str = ""
    special_tag: str = "특강"
    actor: str = ""


class ClassSetupCompleteRequest(BaseModel):
    target_date: str
    time_slot: str = ""
    class_time: str = ""
    room: str
    teacher_name: str
    subject: str = ""
    actor: str = ""
    completed: bool = True
    checked_items: List[str] = Field(default_factory=list)
    memo: str = ""


GENERIC_PLACEHOLDER_NAMES = {
    "마감조교", "현장조교", "현장신고", "현장담당", "조교", "직원", "qr현장신고", "관리자"
}


def _require_real_name(raw_name: str, field_label: str = "성함") -> str:
    cleaned = (raw_name or "").strip()
    if len(cleaned) < 2 or cleaned.lower() in GENERIC_PLACEHOLDER_NAMES:
        raise HTTPException(
            status_code=400,
            detail=f"{field_label}을 실명(2자 이상)으로 정확히 입력해 주세요.",
        )
    return cleaned


def _verify_auth_credentials(pin: str = "", token: str = "", header_token: str = "") -> bool:
    exp_pin, exp_tok = get_expected_auth_cfg()
    if pin and pin.strip() == exp_pin:
        return True
    if token and token.strip() == exp_tok:
        return True
    if header_token and header_token.strip() == exp_tok:
        return True
    return False


@app.get("/health")
@app.get("/api/health")
def health_check():
    return JSONResponse(
        {
            "status": "ok",
            "service": "rsdc_inven_mobile",
            "version": APP_VERSION,
            "git_commit": _COMMIT_SHORT,
            "build_id": _runtime_build_id(),
            "updated_at": APP_UPDATED_AT,
            "timestamp": get_kst_now(),
        },
        headers=_NO_CACHE_HEADERS,
    )


@app.api_route("/api/cron/audit-reminder", methods=["GET", "POST"])
def cron_audit_reminder(
    request: Request,
    force: bool = Query(default=False),
    token: str = Query(default=""),
):
    if force:
        hdr_tok = request.headers.get("X-RSDC-Auth", "")
        if not _verify_auth_credentials(token=token, header_token=hdr_tok):
            raise HTTPException(status_code=401, detail="강제 리마인더 실행은 직원 인증이 필요합니다.")
    return check_and_send_audit_reminder_cloud(force_check=force)


@app.get("/")
def serve_root():
    idx = STATIC_DIR / "index.html"
    if not idx.is_file():
        return JSONResponse({"error": "static/index.html not found"}, status_code=404)
    build_id = _runtime_build_id()
    asset_ver = build_id.lstrip("v")
    html_txt = idx.read_text(encoding="utf-8")
    html_txt = html_txt.replace('content="v5.0.27"', f'content="{build_id}"')
    if _COMMIT_SHORT:
        html_txt = html_txt.replace("?v=5.0.27", f"?v={asset_ver}")
    return HTMLResponse(content=html_txt, headers=_NO_CACHE_HEADERS)


@app.get("/privacy", response_class=HTMLResponse)
def serve_privacy_policy():
    """Google OAuth 동의 화면(브랜딩) 검증용 개인정보처리방침 안내 페이지."""
    html_body = """<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>러셀대치 Ops Hub · 퀵체크 개인정보처리방침</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 720px; margin: 32px auto; padding: 0 18px; color: #0f172a; line-height: 1.65; }
    h1 { font-size: 22px; margin-bottom: 6px; }
    h2 { font-size: 16px; margin-top: 22px; color: #1e3a8a; }
    .meta { font-size: 13px; color: #475569; margin-bottom: 20px; }
    .box { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; padding: 14px 16px; }
  </style>
</head>
<body>
  <h1>러셀대치 Ops Hub · 퀵체크 개인정보처리방침</h1>
  <div class="meta">시행일자: 2026-12-26 | 운영 주체: 메가스터디 러셀대치학원 교무기획·총무 운영지원팀</div>
  <div class="box">
    본 애플리케이션(<b>러셀대치 Ops Hub / 러셀대치 퀵체크</b>)은 학원 내부 시설·재고·수업 운영 지원을 위한 사내 전용 업무 도구입니다.
  </div>
  <h2>1. Google API 연동 범위 및 이용 목적</h2>
  <p>Google OAuth(<code>https://www.googleapis.com/auth/drive.file</code>) 권한은 학원 현장 시설보수 신고·조치완료 사진 및 자산 이미지를 운영자(<code>c2is31@gmail.com</code>)가 지정한 Google Drive 전용 폴더(<code>러셀대치_현장사진</code>)에 업로드·보관하기 위한 용도로만 사용됩니다.</p>
  <h2>2. 제3자 제공 및 외부 활용 금지</h2>
  <p>연동된 Google 계정 정보 및 업로드 파일은 학원 내부 운영 관리 목적 외에 어떠한 제3자에게도 제공, 판매, 공유되거나 광고·AI 학습 목적으로 사용되지 않습니다.</p>
  <h2>3. 보관 및 문의처</h2>
  <p>인증 토큰과 현장 사진은 운영 담당자 통제 하에 보관되며, 연동 해제 또는 삭제 요청은 Google 계정 보안 설정에서 즉시 철회하거나 아래 문의처로 연락하실 수 있습니다.<br/>문의 이메일: <b>c2is31@gmail.com</b></p>
</body>
</html>"""
    return HTMLResponse(content=html_body, status_code=200)


@app.get("/manifest.json")
def serve_manifest():
    mf = STATIC_DIR / "manifest.json"
    if not mf.is_file():
        raise HTTPException(status_code=404, detail="manifest.json not found")
    return FileResponse(str(mf), media_type="application/manifest+json", headers=_NO_CACHE_HEADERS)


@app.get("/sw.js")
def serve_sw():
    sw = STATIC_DIR / "sw.js"
    if not sw.is_file():
        raise HTTPException(status_code=404, detail="sw.js not found")
    build_id = _runtime_build_id()
    asset_ver = build_id.lstrip("v")
    sw_txt = sw.read_text(encoding="utf-8")
    sw_txt = sw_txt.replace("rsdc-inven-v5.0.27", f"rsdc-inven-{build_id}")
    if _COMMIT_SHORT:
        sw_txt = sw_txt.replace("?v=5.0.27", f"?v={asset_ver}")
    return Response(content=sw_txt, media_type="application/javascript", headers=_NO_CACHE_HEADERS)


@app.get("/api/uploads/{filename}")
def serve_uploaded_file(filename: str):
    safe_name = Path(filename).name
    target = sheets_service.UPLOAD_DIR / safe_name
    if target.is_file():
        return FileResponse(str(target), headers={"Cache-Control": "public, max-age=604800"})
    hydrated = sheets_service.load_photo_from_sheet_store(safe_name)
    if hydrated is not None:
        raw_bytes, mime_type = hydrated
        try:
            sheets_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
        except Exception:
            pass
        return Response(content=raw_bytes, media_type=mime_type, headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(status_code=404, detail="File not found")


@app.get("/api/ops-photos/{filename}")
def serve_ops_hub_photo(filename: str):
    safe_name = Path(filename).name
    target = sheets_service.OPS_PHOTO_DIR / safe_name
    if target.is_file():
        return FileResponse(str(target), headers={"Cache-Control": "public, max-age=604800"})
    hydrated = sheets_service.load_photo_from_sheet_store(safe_name)
    if hydrated is not None:
        raw_bytes, mime_type = hydrated
        try:
            sheets_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            (sheets_service.UPLOAD_DIR / safe_name).write_bytes(raw_bytes)
        except Exception:
            pass
        return Response(content=raw_bytes, media_type=mime_type, headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(status_code=404, detail="Ops Hub photo not found")


@app.post("/api/auth/verify")
def verify_auth(req: AuthVerifyRequest):
    exp_pin, exp_tok = get_expected_auth_cfg()
    if _verify_auth_credentials(pin=req.pin, token=req.token):
        uname = (req.user_name or "").strip()
        needs_name = len(uname) < 2 or uname.lower() in GENERIC_PLACEHOLDER_NAMES
        return {
            "ok": True,
            "role": "staff",
            "auth_token": exp_tok,
            "user_name": "" if needs_name else uname,
            "needs_name": needs_name,
            "ttl_days": 30,
        }

    pk_cfg = get_parking_portal_auth_cfg()
    in_pin = (req.pin or "").strip()
    in_tok = (req.token or "").strip()
    if (in_pin and in_pin == pk_cfg["visitor_pin"]) or (in_tok and in_tok == pk_cfg["visitor_token"]):
        return {
            "ok": True,
            "role": "visitor_parking",
            "allowed_ticket": "1시간",
            "auth_token": pk_cfg["visitor_token"],
            "user_name": "방문객 키오스크",
            "needs_name": False,
            "ttl_days": 30,
        }

    raise HTTPException(status_code=401, detail="PIN 번호 또는 현장 토큰이 일치하지 않습니다.")


@app.get("/api/bootstrap")
def get_bootstrap(request: Request, token: str = Query(default="")):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    authed = _verify_auth_credentials(token=token, header_token=hdr_tok)
    payload = build_bootstrap_payload(include_private=authed)
    payload["authenticated"] = authed
    payload["app_version"] = APP_VERSION
    payload["git_commit"] = _COMMIT_SHORT
    payload["app_updated_at"] = APP_UPDATED_AT
    return payload


@app.get("/api/my-history")
def get_my_history(
    request: Request,
    name: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=50),
    token: str = Query(default=""),
):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="개인 제출 이력 조회는 직원·조교 인증이 필요합니다.")
    real_u = _require_real_name(name, "실명")
    return get_my_submission_history(user_name=real_u, limit=limit)


@app.post("/api/audit/submit")
def submit_audit(req: AuditSubmitRequest, request: Request):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="마감실사는 조교 인증이 필요합니다.")
    auditor_name = _require_real_name(req.auditor_name, "실사자 실명")
    res = submit_daily_audit_payload(
        auditor_name=auditor_name,
        target_floors=req.target_floors,
        entries=[e.model_dump() for e in req.entries],
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message", "마감실사 저장 실패"))
    return res


@app.get("/api/inventory")
def get_inventory(request: Request, token: str = Query(default="")):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="재고조회는 직원·조교 인증이 필요합니다.")
    payload = build_bootstrap_payload(include_private=True)
    return {
        "today": payload["today"],
        "server_time": payload["server_time"],
        "stock_items": payload["stock_items"],
    }


@app.get("/api/schedule/today")
def get_today_schedule(
    request: Request,
    response: Response,
    target_date: str = Query(default=""),
    refresh: bool = Query(default=False),
    token: str = Query(default=""),
):
    """직원·조교 전용: 강의실 배정표(사이니지)와 동기화된 당일 수업 및 강의실 현황 조회."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="당일 수업·강의실 조회는 직원·조교 인증이 필요합니다.")
    for hk, hv in _NO_CACHE_HEADERS.items():
        response.headers[hk] = hv
    return get_daily_classroom_schedule(target_date_str=target_date, force_refresh=bool(refresh))


@app.post("/api/schedule/setup-complete")
def post_schedule_setup_complete(req: ClassSetupCompleteRequest, request: Request):
    """직원·조교 전용: 강사별 수업세팅 체크리스트 완료/취소 상태를 Google Sheets에 저장합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="수업세팅 기록 저장은 직원·조교 인증이 필요합니다.")
    actor_nm = _require_real_name(req.actor or "현장조교", "작업자 실명")
    ok_s, msg_s, st_info = save_class_setup_status(
        target_date=req.target_date,
        time_slot=req.time_slot,
        class_time=req.class_time,
        room=req.room,
        teacher_name=req.teacher_name,
        subject=req.subject,
        actor=actor_nm,
        completed=bool(req.completed),
        checked_items=req.checked_items,
        memo=req.memo,
    )
    if not ok_s:
        raise HTTPException(status_code=400, detail=msg_s)
    act_lbl = "세팅 완료" if st_info.get("completed") else "세팅 완료 취소"
    return {"ok": True, "message": f"[{req.room} · {req.teacher_name}] {act_lbl} 저장됨 ({msg_s})", "setup_status": st_info}


@app.get("/api/signage/portraits")
def get_signage_portraits(request: Request, refresh: bool = Query(default=False), token: str = Query(default="")):
    """직원·조교 전용: 사이니지 강사진 얼굴 썸네일(로컬 JSON + Google Sheets `사이니지_강사사진` 병합)."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="강사진 사진 조회는 직원·조교 인증이 필요합니다.")
    data = load_signage_portraits_bundle(PORTRAITS_JSON_PATH, force_refresh=bool(refresh))
    return JSONResponse(
        {
            "count": data.get("count", 0),
            "portraits": data.get("portraits", {}),
            "aliases": data.get("aliases", {}),
            "group_names": data.get("group_names", []),
        },
        headers={"Cache-Control": "private, max-age=300"},
    )


@app.get("/api/hvac/status")
def get_hvac_status(
    request: Request,
    refresh: bool = Query(default=False),
    token: str = Query(default=""),
):
    """직원·조교 전용: 전 층 에어컨 상태 스냅샷 지연 조회(Ops Hub 시트 동기화 캐시 사용)."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 중앙제어는 직원·조교 인증이 필요합니다.")
    return get_hvac_mobile_snapshot(force_refresh=bool(refresh))


@app.post("/api/hvac/control")
def post_hvac_control(req: HvacControlRequest, request: Request):
    """직원·조교 전용: 에어컨 원격 제어 명령을 Ops Hub 명령큐에 등록합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 제어는 직원·조교 인증이 필요합니다.")
    actor_nm = _require_real_name(req.actor, "작업자 실명")
    res = enqueue_hvac_remote_command(
        actor=actor_nm,
        target_summary=req.target_summary,
        unit_ids=req.unit_ids,
        power=req.power,
        mode=req.mode,
        settemp=req.settemp,
        fanspeed=req.fanspeed,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message", "에어컨 명령 등록 실패"))
    return res


@app.get("/api/hvac/command/{command_id}")
def get_hvac_cmd_status(command_id: str, request: Request, token: str = Query(default="")):
    """직원·조교 전용: 원격 제어 명령 처리 상태(PENDING/DONE/ERROR) 조회."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="직원·조교 인증이 필요합니다.")
    return get_hvac_command_status(command_id)


@app.get("/api/hvac/schedules")
def get_hvac_schedules(request: Request, token: str = Query(default="")):
    """직원·조교 전용: 퀵체크/Ops Hub 예약 목록 및 중앙제어기 자체 활성 예약 목록 조회."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 예약 조회는 직원·조교 인증이 필요합니다.")
    return {
        "ok": True,
        "user_schedules": load_hvac_user_schedules_mobile(),
        "controller_schedules": load_hvac_controller_schedules_mobile(),
    }


@app.post("/api/hvac/schedules")
def post_hvac_schedule(req: HvacScheduleCreateRequest, request: Request):
    """직원·조교 전용: 냉난방기/전열교환기 ON/OFF 예약을 등록합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 예약 등록은 직원·조교 인증이 필요합니다.")
    actor_nm = _require_real_name(req.actor, "예약 등록자 실명")
    res = create_hvac_user_schedule_mobile(
        actor=actor_nm,
        title=req.title,
        repeat_type=req.repeat_type,
        target_date=req.target_date,
        exec_time=req.exec_time,
        action_power=req.action_power,
        unit_ids=req.unit_ids,
        target_summary=req.target_summary,
        mode=req.mode,
        settemp=req.settemp,
        fanspeed=req.fanspeed,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message", "에어컨 예약 등록 실패"))
    return res


@app.post("/api/hvac/schedules/{schedule_id}/toggle")
def post_toggle_hvac_schedule(schedule_id: str, request: Request):
    """직원·조교 전용: 등록된 ON/OFF 예약을 활성/중지 토글합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 예약 변경은 직원·조교 인증이 필요합니다.")
    res = toggle_hvac_user_schedule_mobile(schedule_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("message", "예약을 찾을 수 없습니다."))
    return res


@app.delete("/api/hvac/schedules/{schedule_id}")
def delete_hvac_schedule(schedule_id: str, request: Request):
    """직원·조교 전용: 등록된 ON/OFF 예약을 삭제합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="에어컨 예약 삭제는 직원·조교 인증이 필요합니다.")
    res = delete_hvac_user_schedule_mobile(schedule_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("message", "예약을 찾을 수 없습니다."))
    return res


@app.get("/api/stock/match")
def match_stock(request: Request, q: str = Query(default=""), token: str = Query(default="")):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="재고 매칭 조회는 직원·조교 인증이 필요합니다.")
    master_df = normalize_master_df(read_ws_df(SHEET_MASTER, MASTER_COLUMNS))
    matches = search_master_stock_matches(q, master_df)
    in_stock = [m for m in matches if m["현재고_총낱개환산"] > 0]
    return {
        "query": q,
        "normalized": normalize_battery_name(q),
        "matches": matches[:6],
        "in_stock_alert": in_stock[0] if in_stock else None,
    }


@app.post("/api/parse-product")
async def parse_product(
    request: Request,
    url: str = Form(default=""),
    hint_text: str = Form(default=""),
    image: Optional[UploadFile] = File(default=None),
):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="상품 분석 및 구매요청은 직원·조교 인증이 필요합니다.")
    img_bytes: Optional[bytes] = None
    img_name = ""
    if image is not None:
        img_bytes = await image.read()
        img_name = image.filename or "capture.jpg"
    return parse_product_input(url=url, image_bytes=img_bytes, image_filename=img_name, hint_text=hint_text)


@app.post("/api/purchase/submit")
def submit_purchase(req: PurchaseSubmitRequest, request: Request):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="구매요청은 조교·직원 인증이 필요합니다.")

    final_item = normalize_battery_name(req.item_name)
    if not final_item:
        raise HTTPException(status_code=400, detail="품목명을 입력해 주세요.")
    requester = _require_real_name(req.requester, "요청자 실명")

    master_df = normalize_master_df(read_ws_df(SHEET_MASTER, MASTER_COLUMNS))
    matches = search_master_stock_matches(final_item, master_df)
    in_stock_hits = [m for m in matches if m["현재고_총낱개환산"] > 0]
    if in_stock_hits and not req.override_confirmed:
        raise HTTPException(
            status_code=409,
            detail=f"현재 학원 내 보유 재고({in_stock_hits[0]['포맷수량']} / {in_stock_hits[0]['보관장소']})가 있습니다. 확인 체크 후 요청해 주세요.",
        )

    now_dt = kst_now()
    rid = f"REQ_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
    tid = f"TKT_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
    due_h = 2 if "P0" in req.urgency else (24 if "P1" in req.urgency else (72 if "P2" in req.urgency else 168))

    top_m = in_stock_hits[0] if in_stock_hits else (matches[0] if matches else None)
    stock_txt = top_m["포맷수량"] if top_m else "0개"
    loc_txt = top_m["보관장소"] if top_m else DEFAULT_STORAGE_LOCATION
    unit_u = top_m["낱개_단위명"] if top_m else "개"
    warn_tag = f"[기존재고 보유 중 추가요청 - 현재고 {top_m['현재고_총낱개환산']}개 / 보관장소: {loc_txt}]" if in_stock_hits else ""

    reason_full = " ".join(
        x for x in (
            warn_tag,
            f"[규격: {req.spec}]" if req.spec.strip() else "",
            f"[예상단가: {req.est_price:,}원]" if req.est_price > 0 else "",
            req.reason.strip(),
            f"(링크: {req.product_url.strip()})" if req.product_url.strip() else "",
        )
        if x
    ).strip()

    requester = _require_real_name(req.requester, "요청자 실명")
    req_row = {
        "요청ID": rid,
        "요청일시": now_dt.strftime("%Y-%m-%d %H:%M"),
        "요청자": requester,
        "필요층_위치": req.floor,
        "품목ID": top_m["품목ID"] if top_m else "",
        "품목명": final_item,
        "요청수량": max(1, int(req.qty)),
        "요청단위": unit_u,
        "긴급도": req.urgency,
        "요청사유": reason_full,
        "요청시점_보유재고": stock_txt,
        "요청시점_보관장소": loc_txt,
        "중복재고_예외확인여부": "확인완료(예외요청)" if in_stock_hits else "해당없음(재고0)",
        "상태": "접수완료",
        "처리메모": "",
    }
    ok_r, msg_r = append_ws_row(SHEET_PURCHASE_REQUESTS, req_row, columns=PURCHASE_REQUEST_COLUMNS)

    t_row = {
        "티켓ID": tid,
        "접수일시": now_dt.strftime("%Y-%m-%d %H:%M"),
        "구역유형": "바자관" if "바자" in req.floor else "강의실",
        "층": req.floor,
        "세부위치": f"{req.floor} 소모품 요청",
        "설비_기기연계": final_item,
        "보수분류": "소모품/비품 구매요청",
        "상세내용": f"[구매요청] {final_item} {max(1, int(req.qty))}{unit_u} — {reason_full}",
        "긴급도": req.urgency,
        "SLA기한": (now_dt + timedelta(hours=due_h)).strftime("%Y-%m-%d %H:%M"),
        "상태": "접수완료",
        "처리주체": "자체 조치",
        "처리메모": "",
        "사진URL": "",
        "신고자": requester,
        "완료일시": "",
        "예상_확정비용": int(req.est_price) * max(1, int(req.qty)) if req.est_price > 0 else 0,
        "현장공개_메모": "",
        "완료사진_URL": "",
        "최종업데이트일시": now_dt.strftime("%Y-%m-%d %H:%M"),
    }
    append_ws_row(SHEET_TICKETS, t_row, columns=TICKET_COLUMNS)

    dooray_extra = (
        f"\n- ⚠️ **기존재고 보유 중 추가요청:** `현재고 {stock_txt}` · **보관장소:** `{loc_txt}`"
        if in_stock_hits
        else ""
    )
    ok_d, msg_d = send_dooray_message(
        title=f"[구매요청 접수] {requester} / {final_item} ({req.qty}{unit_u})",
        body=(
            f"- 요청자: `{requester}` | 필요 위치: `{req.floor}`\n"
            f"- 품목/수량: **{final_item} {req.qty}{unit_u}**\n"
            f"- 사유: {reason_full or '-'}{dooray_extra}"
        ),
        color="#F59E0B" if in_stock_hits else "#2563EB",
    )
    return {
        "ok": ok_r,
        "request_id": rid,
        "ticket_id": tid,
        "in_stock_alert": bool(in_stock_hits),
        "dooray_sent": ok_d,
        "message": f"구매요청 등록 완료 ({rid} · {msg_r})",
    }


@app.get("/api/tickets")
def list_tickets(limit: int = Query(default=50, ge=1, le=200)):
    df = read_ws_df(SHEET_TICKETS, TICKET_COLUMNS)
    return {"tickets": format_tickets_list(df, limit=limit)}


@app.get("/api/parking/my-status")
def get_parking_my_status(
    request: Request,
    name: str = Query(default=""),
    token: str = Query(default=""),
):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(token=token, header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="직원 인증이 필요합니다.")
    real_nm = _require_real_name(name, "조회할 차주 실명")
    return get_my_parking_status(real_nm)


@app.post("/api/parking/request")
def post_parking_request(req: ParkingChangeRequest, request: Request):
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="직원 인증이 필요합니다.")
    real_nm = _require_real_name(req.requester_name, "요청자 실명")
    ok_r, rid, msg_r = submit_parking_change_request(
        requester_name=real_nm,
        category=req.category,
        change_type=req.change_type,
        old_plate=req.old_plate,
        old_plate_last4=req.old_plate_last4,
        new_plate=req.new_plate,
        reason=req.reason,
    )
    if not ok_r:
        raise HTTPException(status_code=400, detail=msg_r)
    return {"ok": True, "request_id": rid, "message": f"차량 변경 요청 등록 완료 ({rid})"}


@app.post("/api/parking/special-teacher/plate")
def post_special_teacher_plate(req: SpecialTeacherPlateRequest, request: Request):
    """직원·조교 전용: 순수 특강 강사의 자동무한주차용 차량번호를 등록·갱신합니다."""
    hdr_tok = request.headers.get("X-RSDC-Auth", "")
    if not _verify_auth_credentials(header_token=hdr_tok):
        raise HTTPException(status_code=401, detail="직원 인증이 필요합니다.")
    actor_nm = _require_real_name(req.actor or "현장직원", "작업자 실명")
    ok_s, msg_s, info = register_special_teacher_plate(
        teacher_name=req.teacher_name,
        plate=req.plate,
        subject=req.subject,
        special_tag=req.special_tag,
        actor_name=actor_nm,
    )
    if not ok_s:
        raise HTTPException(status_code=400, detail=msg_s)
    return {"ok": True, "message": msg_s, **info}


@app.post("/api/tickets/submit")
async def submit_ticket(
    floor: str = Form(...),
    space: str = Form(...),
    zone_group: str = Form(default=""),
    detail_loc: str = Form(default=""),
    equip_unit: str = Form(default=""),
    urgency: str = Form(default="P1 (당일·24시간 내)"),
    description: str = Form(...),
    reporter: str = Form(default="현장신고"),
    photos: List[UploadFile] = File(default=[]),
):
    if not description.strip():
        raise HTTPException(status_code=400, detail="고장 내용을 입력해 주세요.")
    rep_name = _require_real_name(reporter, "신고자 실명")

    inferred_group = zone_group.strip()
    if not inferred_group:
        if "화장실" in space:
            inferred_group = "화장실"
        elif "바자" in space:
            inferred_group = "바자관"
        elif "강의" in space:
            inferred_group = "강의실"
        elif any(k in space for k in ("제빙기", "복합기", "비데", "온수기")):
            inferred_group = "주요설비"
        else:
            inferred_group = "로비 및 복도"

    unit_s = equip_unit.strip()
    joined = f"{space} {detail_loc} {unit_s} {description}"
    if any(k in joined for k in ("비데", "노즐", "변기")):
        equip_link = f"비데({unit_s})" if unit_s else "비데(82대)"
    elif any(k in joined for k in ("복합기", "프린터", "토너", "용지걸림")):
        equip_link = f"고속복합기({unit_s})" if unit_s else "고속복합기(13대)"
    elif "제빙기" in joined:
        equip_link = unit_s or "5층 제빙기"
    elif "온수기" in joined:
        equip_link = unit_s or "4층 온수기"
    else:
        equip_link = unit_s or "일반시설"

    uploaded_urls: List[str] = []
    for pf in (photos or [])[:3]:
        raw = await pf.read()
        if raw:
            u = save_uploaded_photo(raw, filename=pf.filename or "fault.jpg", prefix="fault")
            if u:
                uploaded_urls.append(u)

    now_dt = kst_now()
    tid = f"TKT_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
    due_h = 2 if "P0" in urgency else (24 if "P1" in urgency else (72 if "P2" in urgency else 168))
    loc_label = detail_loc.strip() or f"{floor} {space}".strip()
    if unit_s and unit_s not in loc_label:
        loc_label = f"{loc_label} ({unit_s})"

    t_row = {
        "티켓ID": tid,
        "접수일시": now_dt.strftime("%Y-%m-%d %H:%M"),
        "구역유형": inferred_group,
        "층": floor,
        "세부위치": loc_label,
        "설비_기기연계": equip_link,
        "보수분류": f"{inferred_group} · {space}",
        "상세내용": description.strip(),
        "긴급도": urgency,
        "SLA기한": (now_dt + timedelta(hours=due_h)).strftime("%Y-%m-%d %H:%M"),
        "상태": "접수완료",
        "처리주체": "자체 조치",
        "처리메모": "",
        "사진URL": "\n".join(uploaded_urls),
        "신고자": rep_name,
        "완료일시": "",
        "예상_확정비용": 0,
        "현장공개_메모": "",
        "완료사진_URL": "",
        "최종업데이트일시": now_dt.strftime("%Y-%m-%d %H:%M"),
    }
    ok_t, msg_t = append_ws_row(SHEET_TICKETS, t_row, columns=TICKET_COLUMNS)
    asset_note = _link_bidet_or_copier_if_matched(tid, floor, loc_label, equip_link, description.strip(), rep_name, equip_unit=unit_s)

    if "P0" in urgency or "P1" in urgency:
        send_dooray_message(
            title=f"[현장 접수] {inferred_group} {loc_label} · {urgency}",
            body=(
                f"- 구역: `{inferred_group} > {loc_label}`\n"
                f"- 내용: {description.strip()}\n"
                f"- 신고자: `{rep_name}`"
                + (f"\n- 첨부사진: {len(uploaded_urls)}장" if uploaded_urls else "")
                + (f"\n- 자산연계: `{asset_note}`" if asset_note else "")
            ),
            color="#DC2626" if "P0" in urgency else "#F59E0B",
        )

    return {
        "ok": ok_t,
        "ticket_id": tid,
        "photos": uploaded_urls,
        "asset_note": asset_note,
        "message": f"고장 신고 접수 완료 ({tid} · {msg_t})",
    }


# -----------------------------------------------------------------------------
# 전용 주차등록 포털 (방문객 1시간 키오스크 전용 · 타 메뉴 완전 격리)
# -----------------------------------------------------------------------------
def _resolve_parking_portal_role(request: Request, token_q: str = "") -> Tuple[str, str]:
    raw_tok = (request.headers.get("X-RSDC-Parking-Auth") or token_q or "").strip()
    if not raw_tok:
        raise HTTPException(status_code=401, detail="주차등록 전용 계정 인증이 필요합니다.")
    cfg = get_parking_portal_auth_cfg()
    if raw_tok == cfg["visitor_token"]:
        return "visitor_parking", "1시간"
    raise HTTPException(status_code=401, detail="유효하지 않거나 만료된 주차등록 인증 토큰입니다.")


@app.get("/parking")
@app.get("/parking/visitor")
def serve_parking_portal():
    portal_html = STATIC_DIR / "parking_portal.html"
    if not portal_html.is_file():
        return JSONResponse({"error": "static/parking_portal.html not found"}, status_code=404)
    return FileResponse(str(portal_html), media_type="text/html", headers=_NO_CACHE_HEADERS)


@app.post("/api/parking-portal/auth")
def parking_portal_auth(req: ParkingPortalAuthRequest):
    mode = (req.mode or "").strip().lower()
    pin = (req.pin or "").strip()
    cfg = get_parking_portal_auth_cfg()

    if mode == "visitor":
        if pin != cfg["visitor_pin"]:
            raise HTTPException(status_code=401, detail="방문객 주차 키오스크 PIN 번호가 일치하지 않습니다.")
        return {
            "ok": True,
            "role": "visitor_parking",
            "allowed_ticket": "1시간",
            "auth_token": cfg["visitor_token"],
            "user_name": "방문객 키오스크",
        }

    raise HTTPException(
        status_code=400,
        detail="방문객 1시간 무료주차 키오스크(visitor)만 지원합니다. 강사 수동 주차등록 기능은 폐지되었습니다.",
    )


@app.post("/api/parking-portal/unlock")
def parking_portal_unlock(req: ParkingPortalUnlockRequest):
    exp_pin, _ = get_expected_auth_cfg()
    if (req.pin or "").strip() != exp_pin:
        raise HTTPException(status_code=401, detail="관리자(조교·직원) PIN이 일치하지 않습니다.")
    return {"ok": True, "message": "키오스크 잠금이 해제되었습니다."}


@app.post("/api/parking-portal/lookup")
def parking_portal_lookup(req: ParkingPortalLookupRequest, request: Request, background_tasks: BackgroundTasks):
    role, allowed_ticket = _resolve_parking_portal_role(request)
    last4 = extract_last4(req.plate_last4)
    if len(last4) != 4:
        raise HTTPException(status_code=400, detail="차량번호 뒷자리 숫자 4자리를 입력해 주세요.")

    try:
        lookup_res = lookup_vehicle_poonglim(req.plate_last4)
    except Exception as exc:
        lookup_res = {
            "ok": False,
            "mode": "error",
            "vehicles": [],
            "message": f"차량 조회 중 예외 발생: {exc}",
        }

    dup_info = None
    already_today = False
    if role == "visitor_parking":
        already_today, dup_info = check_visitor_parking_duplicate_today(
            req.plate_last4, account_type="방문객"
        )

    out_msg = str(lookup_res.get("message") or "")
    if role == "visitor_parking" and not lookup_res.get("ok"):
        out_msg = "차량 조회 중 오류가 발생했습니다. 6층 데스크에 문의해주세요."

    return {
        "ok": bool(lookup_res.get("ok")),
        "role": role,
        "allowed_ticket": allowed_ticket,
        "mode": lookup_res.get("mode"),
        "vehicles": lookup_res.get("vehicles") or [],
        "already_registered_today": already_today,
        "duplicate_info": dup_info,
        "message": out_msg,
    }


@app.post("/api/parking-portal/register")
def parking_portal_register(req: ParkingPortalRegisterRequest, request: Request, background_tasks: BackgroundTasks):
    role, allowed_ticket = _resolve_parking_portal_role(request)
    req_ticket = (req.ticket_type or "").strip()
    if req_ticket != allowed_ticket:
        raise HTTPException(
            status_code=403,
            detail=f"권한 오류: 현재 계정은 '{allowed_ticket}' 권종만 등록할 수 있습니다.",
        )

    raw_plate = normalize_parking_plate(req.plate)
    last4 = extract_last4(req.plate_last4 or raw_plate)
    if len(last4) != 4:
        raise HTTPException(status_code=400, detail="차량번호 숫자 4자리를 정확히 입력해 주세요.")

    if role != "visitor_parking":
        raise HTTPException(status_code=403, detail="방문객 1시간 무료주차 키오스크 전용 기능입니다.")

    is_dup, dup_row = check_visitor_parking_duplicate_today(raw_plate or last4, account_type="방문객")
    if is_dup:
        prev_time = (dup_row or {}).get("등록일시", "")
        raise HTTPException(
            status_code=409,
            detail=f"금일 이미 1시간 무료주차가 등록된 차량입니다. ({prev_time}) 추가 주차는 6층 데스크에 문의해주세요.",
        )
    account_label = "방문객"
    actor_name = (req.user_name or "").strip() or "방문객(키오스크)"

    try:
        apply_res = apply_parking_ticket_poonglim(
            plate=raw_plate or last4,
            plate_last4=last4,
            ticket_type=allowed_ticket,
            role=role,
            user_name=actor_name,
            car_key=req.car_key,
        )
    except Exception as exc:
        apply_res = {
            "ok": False,
            "sync_status": "연동실패",
            "message": f"주차등록 처리 예외: {exc}",
        }

    if not apply_res.get("ok"):
        err_reason = str(apply_res.get("message") or "풍림 주차등록 연동 실패")
        _, _, fail_row = record_visitor_parking_log(
            account_type=account_label,
            user_name=actor_name,
            plate_last4=last4,
            plate=raw_plate or last4,
            ticket_type=allowed_ticket,
            sync_status=str(apply_res.get("sync_status") or "연동실패"),
            note=err_reason,
            sync_gsheet=False,
        )
        background_tasks.add_task(sync_visitor_parking_row_to_gsheet, fail_row)
        return JSONResponse(
            status_code=502,
            content={"detail": "주차 처리 중 오류가 발생했습니다. 6층 데스크에 문의해주세요."},
            background=background_tasks,
        )

    sync_status = str(apply_res.get("sync_status") or "연동완료")
    ok_log, msg_log, saved_row = record_visitor_parking_log(
        account_type=account_label,
        user_name=actor_name,
        plate_last4=last4,
        plate=raw_plate or last4,
        ticket_type=allowed_ticket,
        sync_status=sync_status,
        note=(req.note or "").strip(),
        sync_gsheet=False,
    )
    background_tasks.add_task(sync_visitor_parking_row_to_gsheet, saved_row)
    return {
        "ok": bool(ok_log),
        "log_id": saved_row.get("등록ID"),
        "role": role,
        "account_type": account_label,
        "user_name": actor_name,
        "plate": saved_row.get("차량번호"),
        "plate_last4": last4,
        "ticket_type": allowed_ticket,
        "sync_status": sync_status,
        "registered_at": saved_row.get("등록일시"),
        "message": f"[{allowed_ticket}] 주차 등록이 완료되었습니다. ({saved_row.get('차량번호')} · {msg_log})",
    }
