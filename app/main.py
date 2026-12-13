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
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import sheets_service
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
    format_tickets_list,
    get_expected_auth_cfg,
    get_kst_now,
    get_my_parking_status,
    get_my_submission_history,
    kst_now,
    normalize_battery_name,
    normalize_master_df,
    read_ws_df,
    save_uploaded_photo,
    search_master_stock_matches,
    send_dooray_message,
    submit_daily_audit_payload,
    submit_parking_change_request,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

_COMMIT_SHORT = os.getenv("RENDER_GIT_COMMIT", "").strip()[:7]
APP_VERSION = "v4.5.3"
APP_UPDATED_AT = "2026-12-13 16:30 KST"

app = FastAPI(title="러셀대치 퀵체크 (rsdc_inven)", version="4.5.3")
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


@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "service": "rsdc_inven_mobile",
        "version": APP_VERSION,
        "git_commit": _COMMIT_SHORT,
        "updated_at": APP_UPDATED_AT,
        "timestamp": get_kst_now(),
    }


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
    return FileResponse(str(idx), media_type="text/html")


@app.get("/manifest.json")
def serve_manifest():
    mf = STATIC_DIR / "manifest.json"
    if not mf.is_file():
        raise HTTPException(status_code=404, detail="manifest.json not found")
    return FileResponse(str(mf), media_type="application/manifest+json")


@app.get("/sw.js")
def serve_sw():
    sw = STATIC_DIR / "sw.js"
    if not sw.is_file():
        raise HTTPException(status_code=404, detail="sw.js not found")
    return FileResponse(str(sw), media_type="application/javascript")


@app.get("/api/uploads/{filename}")
def serve_uploaded_file(filename: str):
    safe_name = Path(filename).name
    target = sheets_service.UPLOAD_DIR / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(str(target))


@app.get("/api/ops-photos/{filename}")
def serve_ops_hub_photo(filename: str):
    safe_name = Path(filename).name
    target = sheets_service.OPS_PHOTO_DIR / safe_name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Ops Hub photo not found")
    return FileResponse(str(target))


@app.post("/api/auth/verify")
def verify_auth(req: AuthVerifyRequest):
    exp_pin, exp_tok = get_expected_auth_cfg()
    if _verify_auth_credentials(pin=req.pin, token=req.token):
        uname = (req.user_name or "").strip()
        needs_name = len(uname) < 2 or uname.lower() in GENERIC_PLACEHOLDER_NAMES
        return {
            "ok": True,
            "auth_token": exp_tok,
            "user_name": "" if needs_name else uname,
            "needs_name": needs_name,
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
