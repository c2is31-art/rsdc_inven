"""
러셀대치학원 현장 모바일 웹앱 (rsdc_inven / main_app.py v3.1.0)
- Always-On 헬스체크(?health=1) 즉시 응답
- 무로그인 QR 구역 고장신고(?zone=... / ?qr=1) 및 비데·복합기(02_assets) 자동 연계
- 조교 1회 터치 URL(?token=...) + 4자리 PIN + 30일 쿠키/브라우저 저장 로그인
- 관리자 마스터 편집/삭제 기능 완전 배제: 4개 경량 현장 탭(일일 마감실사, 층별 재고 조회, 구매 요청·실시간 재고 알럿, 고장 신고·접수현황)만 제공
- 직각 엣지(border-radius: 2px) 공통 디자인 시스템 및 공유 Google Sheets DB(러셀대치_통합DB) 직접 연동
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gspread
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

try:
    import extra_streamlit_components as stx
except ImportError:
    stx = None

APP_VERSION = "v3.1.0"
LAST_UPDATED = "2026-12-09"
KST = timezone(timedelta(hours=9))
SPREADSHEET_TITLE = "러셀대치_통합DB"
DEFAULT_STORAGE_LOCATION = "7층 교무기획파트 사무실"

SHEET_MASTER = "소모품_마스터"
SHEET_LEDGER = "소모품_입출고원장"
SHEET_AUDIT = "소모품_일일마감실사"
SHEET_PURCHASE_REQUESTS = "구매요청_관리대장"
SHEET_TICKETS = "시설보수_통합티켓"
SHEET_FACILITY_LEGACY = "facility"
SHEET_CONFIG = "config"
SHEET_BIDET_MASTER = "렌탈_비데마스터"
SHEET_BIDET_HISTORY = "렌탈_비데점검수리이력"

FLOOR_COLUMNS = ["2F", "6F", "7F", "바자관"]
FLOOR_LABEL_TO_COL = {
    "2F": "2F_재고",
    "6F": "6F_재고",
    "7F": "7F_재고",
    "바자관": "바자관_재고",
}
URGENCY_OPTIONS = [
    "P0 (즉시·2시간 내)",
    "P1 (당일·24시간 내)",
    "P2 (3일 이내)",
    "P3 (7일 이내)",
]
QR_ZONE_CATALOG: Dict[str, Dict[str, str]] = {
    "7F_M_WC": {"구역유형": "화장실", "층": "7층", "세부위치": "7층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기 (막힘/자동센서/누수)"},
    "7F_F_WC": {"구역유형": "화장실", "층": "7층", "세부위치": "7층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기 (막힘/고장/부속)"},
    "6F_M_WC": {"구역유형": "화장실", "층": "6층", "세부위치": "6층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기 (막힘/자동센서/누수)"},
    "6F_F_WC": {"구역유형": "화장실", "층": "6층", "세부위치": "6층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기 (막힘/고장/부속)"},
    "5F_WC": {"구역유형": "화장실", "층": "5층", "세부위치": "5층 화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기 (막힘/고장/부속)"},
    "3F_WC": {"구역유형": "화장실", "층": "3층", "세부위치": "3층 화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기 (막힘/고장/부속)"},
    "2F_WC": {"구역유형": "화장실", "층": "2층", "세부위치": "2층 화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기 (막힘/고장/부속)"},
    "4F_BAJA_3": {"구역유형": "바자관", "층": "4층", "세부위치": "4-3관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/시디즈 의자"},
    "4F_BAJA_1": {"구역유형": "바자관", "층": "4층", "세부위치": "4-1관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/시디즈 의자"},
    "3F_BAJA_1": {"구역유형": "바자관", "층": "3층", "세부위치": "3-1관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/시디즈 의자"},
    "5F_BAJA_1": {"구역유형": "바자관", "층": "5층", "세부위치": "5-1관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/시디즈 의자"},
    "5F_ICE_MAKER": {"구역유형": "주요설비", "층": "5층", "세부위치": "5층 로비/탕비실", "설비_기기연계": "5층 제빙기(ICE CUBIC CIM-100Q)", "보수분류": "정수기/제빙기/온수기"},
    "4F_WATER_HEATER": {"구역유형": "주요설비", "층": "4층", "세부위치": "4층 바자관 공용부", "설비_기기연계": "4층 온수기", "보수분류": "정수기/제빙기/온수기"},
    "2F_COPIER": {"구역유형": "강의실", "층": "2층", "세부위치": "2층 교무지원실", "설비_기기연계": "고속복합기(13대)", "보수분류": "네트워크/프린터/OA"},
    "6F_COPIER": {"구역유형": "강의실", "층": "6층", "세부위치": "6층 교무실", "설비_기기연계": "고속복합기(13대)", "보수분류": "네트워크/프린터/OA"},
    "7F_COPIER": {"구역유형": "강의실", "층": "7층", "세부위치": "7층 교무실", "설비_기기연계": "고속복합기(13대)", "보수분류": "네트워크/프린터/OA"},
    "6F_LOBBY": {"구역유형": "로비 및 복도", "층": "6층", "세부위치": "6층 로비/복도", "설비_기기연계": "조명·출입문", "보수분류": "조명/전기"},
    "7F_LOBBY": {"구역유형": "로비 및 복도", "층": "7층", "세부위치": "7층 로비/복도", "설비_기기연계": "조명·출입문", "보수분류": "조명/전기"},
}

MASTER_COLUMNS = [
    "품목ID", "카테고리", "품목명", "단위", "보관장소", "실사_입력단위", "박스_단위명", "낱개_단위명",
    "박스당_입수량", "현재고_박스", "현재고_잔여낱개", "현재고_총낱개환산", "현재고_합계",
    "2F_재고", "6F_재고", "7F_재고", "바자관_재고", "안전재고_기준",
    "현장앱_노출", "조교_일일마감실사", "실사_대상층", "조교_입력안내문구", "비고", "수정일시",
]
AUDIT_COLUMNS = [
    "실사ID", "실사일자", "실사시각", "대상층", "품목ID", "품목명", "실사_입력단위",
    "전일마감_박스", "전일마감_낱개", "전일마감수량", "금일입고량",
    "금일마감_박스", "금일마감_낱개", "금일마감수량", "금일사용량",
    "안전재고_기준", "이상로스여부", "실사자", "비고",
]
PURCHASE_REQUEST_COLUMNS = [
    "요청ID", "요청일시", "요청자", "필요층_위치", "품목ID", "품목명", "요청수량", "요청단위",
    "긴급도", "요청사유", "요청시점_보유재고", "요청시점_보관장소", "중복재고_예외확인여부", "상태", "처리메모",
]
TICKET_COLUMNS = [
    "티켓ID", "접수일시", "구역유형", "층", "세부위치", "설비_기기연계",
    "보수분류", "상세내용", "긴급도", "SLA기한", "상태",
    "처리주체", "처리메모", "사진URL", "신고자", "완료일시", "예상_확정비용",
]


def kst_now() -> datetime:
    return datetime.now(KST)


def get_kst_now() -> str:
    return kst_now().strftime("%Y-%m-%d %H:%M")


def _get_qp(key: str, default: str = "") -> str:
    try:
        val = st.query_params.get(key, default)
        if isinstance(val, list):
            return str(val[0]) if val else default
        return str(val) if val is not None else default
    except Exception:
        return default


# =============================================================================
# 0. Always-On 헬스체크 (?health=1) — DB 호출 전 최우선 초경량 JSON 반환
# =============================================================================
st.set_page_config(
    page_title="러셀대치 현장 운영 앱",
    page_icon="🏢",
    layout="wide",
    initial_sidebar_state="collapsed",
)

if str(_get_qp("health", "")).strip() == "1":
    st.json({"status": "ok", "app": "rsdc_inven", "version": APP_VERSION, "kst": get_kst_now()})
    st.stop()


# =============================================================================
# 1. 직각 엣지(border-radius: 2px) 공통 모바일 CSS
# =============================================================================
st.markdown('<meta name="google" content="notranslate">', unsafe_allow_html=True)
st.markdown(
    """
    <style>
    @import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard/dist/web/static/pretendard.css');
    html, body, [class*="css"], .stApp {
        font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, system-ui, sans-serif !important;
        background-color: #F4F7FB !important;
        color: #0F172A !important;
        font-size: 15px;
    }
    .block-container {
        padding-top: 1.0rem !important;
        padding-bottom: 2.2rem !important;
        max-width: 960px !important;
    }
    .stApp [data-testid="stVerticalBlockBorderWrapper"],
    .stApp [data-testid="stAlert"],
    .stApp div.stButton > button,
    .stApp .stFormSubmitButton > button,
    .stApp [data-baseweb="input"],
    .stApp [data-baseweb="select"] > div,
    .stApp [data-baseweb="textarea"],
    .stApp .stDataFrame,
    .stApp [data-testid="stFileUploader"] section,
    .rsdc-mobile-card,
    .rsdc-mobile-badge,
    .rsdc-hero {
        border-radius: 2px !important;
    }
    .stApp button[data-baseweb="tab"] {
        border-radius: 2px 2px 0 0 !important;
        font-weight: 700 !important;
        padding: 0.45rem 0.7rem !important;
    }
    .stButton > button, .stFormSubmitButton > button {
        min-height: 44px !important;
        font-weight: 700 !important;
        border: 1px solid #CBD5E1 !important;
    }
    .rsdc-hero {
        background: #0F172A;
        color: #F8FAFC !important;
        padding: 0.9rem 1rem;
        border-left: 4px solid #2563EB;
        margin-bottom: 0.85rem;
    }
    .rsdc-mobile-card {
        background: #FFFFFF;
        border: 1px solid #CBD5E1;
        padding: 0.75rem 0.9rem;
        margin-bottom: 0.55rem;
    }
    .rsdc-mobile-badge {
        display: inline-block;
        padding: 2px 8px;
        font-size: 0.75rem;
        font-weight: 700;
        border: 1px solid #CBD5E1;
        background: #F8FAFC;
        color: #0F172A;
    }
    .rsdc-badge-ok { background: #ECFDF5; border-color: #6EE7B7; color: #065F46; }
    .rsdc-badge-low { background: #FEF2F2; border-color: #FCA5A5; color: #991B1B; }
    .rsdc-badge-warn { background: #FFFBEB; border-color: #FCD34D; color: #92400E; }
    </style>
    """,
    unsafe_allow_html=True,
)


# =============================================================================
# 2. 공통 유틸 · 표준화(AA/AAA 건전지) · 박스/낱개 단위 변환
# =============================================================================
def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return default
        return float(str(v).replace(",", "").strip())
    except Exception:
        return default


def _to_int(v: Any, default: int = 0) -> int:
    return int(round(_to_float(v, float(default))))


def _to_bool(v: Any, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v or "").strip().lower()
    if s in ("true", "1", "y", "yes", "예", "대상", "노출", "o"):
        return True
    if s in ("false", "0", "n", "no", "아니오", "제외", "비노출", "x"):
        return False
    return default


def normalize_battery_name(raw_name: Any) -> str:
    text = str(raw_name or "").strip()
    if not text:
        return ""
    compact = re.sub(r"\s+", "", text).upper()
    if any(ex in compact for ex in ("보조배터리", "UPS", "노트북배터리")):
        return text
    if not any(kw in compact for kw in ("건전지", "배터리", "알카라인", "AA", "AAA", "소변기", "센서")):
        return re.sub(r"\s+", " ", text).strip()
    if "AAA" in compact or "LR03" in compact or any(k in text for k in ("소변기", "센서", "리모콘")):
        return "AAA 건전지"
    if "AA" in compact or "LR6" in compact or "건전지" in compact:
        return "AA 건전지"
    return re.sub(r"\s+", " ", text).strip()


def _infer_unit_spec(name: str) -> Dict[str, Any]:
    n = str(name or "").replace(" ", "")
    if any(k in n for k in ("A4용지", "A3용지", "B4용지", "미색A4", "미색A3")):
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "권", "pack": 5, "guide": "미개봉 박스(1박스=5권)와 개봉 잔여 권 수를 정수로 입력"}
    if n in ("AA건전지", "AAA건전지"):
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "개", "pack": 24, "guide": "미개봉 박스(24개입)와 낱개 수량을 정수로 입력"}
    if any(k in n for k in ("보드마카", "분필")):
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "자루", "pack": 12, "guide": "미개봉 갑/박스와 낱개 자루 수를 정수로 입력"}
    if "점보롤" in n:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "롤", "pack": 16, "guide": "미개봉 박스(16롤)와 개봉 후 잔여 롤 수를 입력"}
    if "핸드타월" in n:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "팩", "pack": 20, "guide": "미개봉 박스(20팩)와 잔여 팩 수를 입력"}
    if any(k in n for k in ("물티슈", "각티슈", "생수", "종이컵", "세모금컵")):
        pu = "통" if "각티슈" in n else ("병" if "생수" in n else ("줄" if "컵" in n else "팩"))
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": pu, "pack": 20, "guide": f"미개봉 박스와 잔여 {pu} 수를 정수로 입력"}
    if any(k in n for k in ("요석", "비누", "마이크커버")):
        pu = "팩" if "마이크" in n else "통"
        return {"mode": "낱개 전용", "box_u": "박스", "piece_u": pu, "pack": 1, "guide": f"현재 남아 있는 {pu} 수를 정수로 입력"}
    return {"mode": "낱개 전용", "box_u": "박스", "piece_u": "개", "pack": 1, "guide": "현재 남아 있는 낱개 수량을 정수로 입력"}


def decompose_pieces(total_pieces: Any, pack_qty: Any) -> Tuple[int, int]:
    tot = max(0, _to_int(total_pieces, 0))
    pack = max(1, _to_int(pack_qty, 1))
    if pack <= 1:
        return 0, tot
    return tot // pack, tot % pack


def compose_total_pieces(boxes: Any, pieces: Any, pack_qty: Any, mode: str = "박스+낱개 병행") -> int:
    b = max(0, _to_int(boxes, 0))
    p = max(0, _to_int(pieces, 0))
    pack = max(1, _to_int(pack_qty, 1))
    if mode == "박스 전용":
        return b * pack
    if mode == "낱개 전용":
        return p
    return b * pack + p


def format_stock_text(total_pieces: Any, pack_qty: Any = 1, box_u: str = "박스", piece_u: str = "개", mode: str = "박스+낱개 병행") -> str:
    tot = max(0, _to_int(total_pieces, 0))
    pack = max(1, _to_int(pack_qty, 1))
    bu = str(box_u or "박스").strip()
    pu = str(piece_u or "개").strip()
    if mode == "낱개 전용" or pack <= 1:
        return f"{tot}{pu}"
    b, rem = decompose_pieces(tot, pack)
    if mode == "박스 전용":
        return f"{b}{bu} (총 {tot}{pu})"
    return f"{b}{bu} {rem}{pu} (총 {tot}{pu})"


def search_master_stock_matches(query_text: str, master_df: pd.DataFrame) -> List[Dict[str, Any]]:
    raw_q = str(query_text or "").strip()
    if not raw_q or master_df.empty:
        return []
    norm_q = normalize_battery_name(raw_q)
    cq = re.sub(r"\s+", "", raw_q).lower()
    cn = re.sub(r"\s+", "", norm_q).lower()
    out: List[Dict[str, Any]] = []
    for _, r in master_df.iterrows():
        nm = str(r.get("품목명", "") or "").strip()
        if not nm:
            continue
        cnm = re.sub(r"\s+", "", nm).lower()
        cat_s = str(r.get("카테고리", "") or "").lower()
        score = 0
        if nm == norm_q or nm == raw_q:
            score = 100
        elif cn and (cn in cnm or cnm in cn):
            score = 80
        elif cq and (cq in cnm or cnm in cq or cq in cat_s):
            score = 60
        elif "건전지" in cq and "건전지" in cnm:
            score = 55
        if score == 0:
            continue

        spec = _infer_unit_spec(nm)
        pack_q = max(1, _to_int(r.get("박스당_입수량", spec["pack"]), spec["pack"]))
        mode = str(r.get("실사_입력단위") or spec["mode"])
        box_u = str(r.get("박스_단위명") or "박스")
        piece_u = str(r.get("낱개_단위명") or r.get("단위") or spec["piece_u"])
        tot_raw = r.get("현재고_총낱개환산")
        if tot_raw is None or str(tot_raw).strip() == "":
            tot_raw = r.get("현재고_합계", 0)
        tot = max(0, _to_int(tot_raw, 0))
        if tot == 0:
            fl_sum = sum(max(0, _to_int(r.get(c, 0), 0)) for c in ("2F_재고", "6F_재고", "7F_재고", "바자관_재고"))
            tot = fl_sum
        loc = str(r.get("보관장소") or DEFAULT_STORAGE_LOCATION).strip() or DEFAULT_STORAGE_LOCATION
        f2 = max(0, _to_int(r.get("2F_재고", 0), 0))
        f6 = max(0, _to_int(r.get("6F_재고", 0), 0))
        f7 = max(0, _to_int(r.get("7F_재고", 0), 0))
        fb = max(0, _to_int(r.get("바자관_재고", 0), 0))

        out.append({
            "score": score,
            "품목ID": str(r.get("품목ID", "")),
            "품목명": nm,
            "보관장소": loc,
            "낱개_단위명": piece_u,
            "현재고_총낱개환산": tot,
            "보유재고있음": tot > 0,
            "포맷수량": format_stock_text(tot, pack_q, box_u, piece_u, mode),
            "층별요약": f"2F:{f2} · 6F:{f6} · 7F:{f7} · 바자관:{fb}",
        })
    out.sort(key=lambda x: (-x["score"], -x["현재고_총낱개환산"], x["품목명"]))
    return out


# =============================================================================
# 3. Google Sheets 연결 (429 재시도 · 오프라인 예외 방어)
# =============================================================================
def _call_retry(fn, max_retries: int = 3, base_delay: float = 1.0):
    last_err = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_err = exc
            s = str(exc)
            if any(t in s for t in ("429", "Quota", "500", "502", "503", "504", "timed out")) and attempt < max_retries:
                time.sleep(base_delay * (2 ** attempt))
                continue
            raise
    raise last_err


def _find_creds_dict() -> Optional[Dict[str, Any]]:
    try:
        if "gcp_service_account" in st.secrets:
            d = dict(st.secrets["gcp_service_account"])
            if "private_key" in d:
                d["private_key"] = str(d["private_key"]).replace("\\n", "\n")
            return d
    except Exception:
        pass
    here = Path(__file__).resolve().parent
    for cand_dir in (here, here / ".streamlit", here.parent / "academy_ops_hub", here.parent):
        for fname in ("service_account.json", "gcp_credentials.json", "google_credentials.json", "credentials.json"):
            fp = cand_dir / fname
            if fp.is_file():
                try:
                    d = json.loads(fp.read_text(encoding="utf-8"))
                    if "private_key" in d:
                        d["private_key"] = str(d["private_key"]).replace("\\n", "\n")
                    return d
                except Exception:
                    pass
    return None


@st.cache_resource(ttl=1800, show_spinner=False)
def get_google_bundle():
    creds_dict = _find_creds_dict()
    if not creds_dict:
        return None
    try:
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        credentials = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        gc = gspread.authorize(credentials)
        drive_service = build("drive", "v3", credentials=credentials)
        sh = _call_retry(lambda: gc.open(SPREADSHEET_TITLE))
        ws_map = {ws.title: ws for ws in _call_retry(lambda: sh.worksheets())}
        return {"gc": gc, "drive": drive_service, "sh": sh, "ws_map": ws_map}
    except Exception:
        return None


def _read_ws_df(title: str, columns: List[str]) -> pd.DataFrame:
    bundle = get_google_bundle()
    if not bundle:
        return pd.DataFrame(columns=columns)
    ws = bundle["ws_map"].get(title)
    if ws is None:
        return pd.DataFrame(columns=columns)
    try:
        vals = _call_retry(lambda: ws.get_all_values())
    except Exception:
        return pd.DataFrame(columns=columns)
    if not vals or len(vals) < 2:
        return pd.DataFrame(columns=columns)
    hdr = [str(c).strip() for c in vals[0]]
    rows = []
    for row in vals[1:]:
        if not any(str(x).strip() for x in row):
            continue
        padded = list(row) + [""] * (len(hdr) - len(row))
        rows.append(dict(zip(hdr, padded[: len(hdr)])))
    df = pd.DataFrame(rows)
    for col in columns:
        if col not in df.columns:
            df[col] = ""
    return df[columns]


def _overwrite_ws_df(title: str, df: pd.DataFrame, columns: List[str]) -> Tuple[bool, str]:
    bundle = get_google_bundle()
    if not bundle:
        return False, "Google Sheets 인증 정보가 없어 저장하지 못했습니다."
    sh = bundle["sh"]
    ws = bundle["ws_map"].get(title)
    if ws is None:
        ws = _call_retry(lambda: sh.add_worksheet(title=title, rows=max(300, len(df) + 80), cols=max(len(columns) + 2, 12)))
        bundle["ws_map"][title] = ws

    clean = df.copy()
    for c in columns:
        if c not in clean.columns:
            clean[c] = ""
    clean = clean[columns]
    if clean.empty:
        return False, "0행 덮어쓰기 차단됨"

    matrix = [columns] + [
        [("" if pd.isna(v) else (str(bool(v)).upper() if isinstance(v, bool) else str(v))) for v in row]
        for row in clean.itertuples(index=False, name=None)
    ]
    if ws.row_count < len(matrix) + 5:
        _call_retry(lambda: ws.resize(rows=len(matrix) + 40, cols=max(len(columns) + 2, ws.col_count)))
    _call_retry(lambda: ws.clear())
    _call_retry(lambda: ws.update(values=matrix, range_name="A1", value_input_option="USER_ENTERED"))
    return True, f"{title} {len(clean)}행 저장"


def _append_ws_row(title: str, row_dict: Dict[str, Any], columns: Optional[List[str]] = None) -> Tuple[bool, str]:
    bundle = get_google_bundle()
    if not bundle:
        return False, "Google Sheets 인증 정보 없음"
    sh = bundle["sh"]
    ws = bundle["ws_map"].get(title)
    if ws is None and columns:
        ws = _call_retry(lambda: sh.add_worksheet(title=title, rows=300, cols=max(len(columns) + 2, 12)))
        _call_retry(lambda: ws.update(values=[columns], range_name="A1"))
        bundle["ws_map"][title] = ws
    if ws is None:
        return False, f"시트 없음: {title}"
    hdr = columns or _call_retry(lambda: ws.row_values(1))
    row_vals = [str(row_dict.get(col, "") if row_dict.get(col, "") is not None else "") for col in hdr]
    _call_retry(lambda: ws.append_row(row_vals, value_input_option="USER_ENTERED"))
    return True, "등록 완료"


@st.cache_data(ttl=120, show_spinner=False)
def load_config_map() -> Dict[str, str]:
    cfg_df = _read_ws_df(SHEET_CONFIG, ["카테고리", "항목값"])
    out: Dict[str, str] = {}
    for _, r in cfg_df.iterrows():
        k = str(r.get("카테고리", "")).strip()
        v = str(r.get("항목값", "")).strip().strip('"').strip("'")
        if k and v:
            out[k] = v
    return out


def get_dooray_webhook_url() -> str:
    try:
        for k in ("DOORAY_FACILITY_WEBHOOK_URL", "dooray_facility_webhook_url", "DOORAY_WEBHOOK_URL", "dooray_webhook_url"):
            val = str(st.secrets.get(k, "")).strip()
            if val.startswith("http"):
                return val
    except Exception:
        pass
    cfg = load_config_map()
    for k in ("dooray_webhook_url", "두레이웹훅", "두레이_웹훅"):
        v = cfg.get(k, "")
        if v.startswith("http"):
            return v
    return ""


def send_dooray_message(title: str, body: str, color: str = "#2563EB") -> Tuple[bool, str]:
    url = get_dooray_webhook_url()
    if not url:
        return False, "두레이 웹훅 URL 미설정"
    try:
        payload = {
            "botName": "러셀대치 현장 앱",
            "text": f"📣 **{title}** ({get_kst_now()})",
            "attachments": [{"title": title, "text": body.strip(), "color": color}],
        }
        resp = requests.post(url, json=payload, headers={"Content-Type": "application/json; charset=utf-8"}, timeout=8)
        if 200 <= resp.status_code < 300:
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, str(exc)


def upload_photo_to_drive(uploaded_file) -> str:
    if uploaded_file is None:
        return ""
    if uploaded_file.size > 8 * 1024 * 1024:
        st.warning("사진 용량이 8MB를 초과하여 사진 첨부를 제외했습니다.")
        return ""
    bundle = get_google_bundle()
    if not bundle:
        return ""
    try:
        drive = bundle["drive"]
        img_bytes = uploaded_file.getvalue()
        mime_type = uploaded_file.type or "image/jpeg"
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(img_bytes))
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(buf, format="JPEG", quality=82, optimize=True)
            img_bytes = buf.getvalue()
            mime_type = "image/jpeg"
        except Exception:
            pass
        meta = {"name": f"field_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uploaded_file.name}"}
        media = MediaIoBaseUpload(io.BytesIO(img_bytes), mimetype=mime_type)
        f = drive.files().create(body=meta, media_body=media, fields="id, webViewLink").execute()
        drive.permissions().create(fileId=f.get("id"), body={"role": "reader", "type": "anyone"}).execute()
        return f.get("webViewLink", "")
    except Exception as exc:
        st.warning(f"사진 업로드 참고: {exc}")
        return ""


def _link_bidet_or_copier_if_matched(ticket_id: str, floor: str, loc: str, equip: str, desc: str, reporter: str) -> str:
    joined = f"{equip} {desc}"
    if any(k in joined for k in ("비데", "노즐", "변기")):
        try:
            bm = _read_ws_df(SHEET_BIDET_MASTER, ["기기번호", "설치구역", "층", "세부위치", "모델명", "사용상태", "비고"])
            cand = bm[bm["층"].astype(str).str.contains(floor.replace("층", ""), na=False)] if floor and not bm.empty else bm
            dev = str(cand.iloc[0]["기기번호"]) if not cand.empty else "비데-01"
            bh_cols = ["이력ID", "기기번호", "층", "위치", "점검일", "고장증상", "조치내용", "유무상구분", "예상_확정수리비", "수리완료여부", "비고", "등록일시"]
            _append_ws_row(
                SHEET_BIDET_HISTORY,
                {
                    "이력ID": f"BDH_{kst_now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}",
                    "기기번호": dev,
                    "층": floor or "화장실",
                    "위치": loc or "현장QR",
                    "점검일": kst_now().strftime("%Y-%m-%d"),
                    "고장증상": f"[현장QR:{ticket_id}] {desc[:60]}",
                    "조치내용": "",
                    "유무상구분": "유상",
                    "예상_확정수리비": 0,
                    "수리완료여부": "미완료",
                    "비고": f"신고자:{reporter}",
                    "등록일시": get_kst_now(),
                },
                columns=bh_cols,
            )
            return f"02_assets 비데({dev}) 자동 연계됨"
        except Exception:
            pass
    if any(k in joined for k in ("복합기", "프린터", "토너", "용지걸림")):
        return "02_assets 고속복합기(13대) 장애 태깅됨"
    return ""


# =============================================================================
# 4. 쿠키 / 1회 터치 토큰 / PIN 인증 (관리자 기능 완전 배제)
# =============================================================================
cookie_manager = stx.CookieManager(key="rsdc_field_cookie") if stx is not None else None


def _safe_get_cookie(name: str) -> Optional[str]:
    if cookie_manager is None:
        return None
    try:
        return cookie_manager.get(cookie=name)
    except Exception:
        return None


def _safe_set_cookie(name: str, val: str, days: int = 30) -> None:
    if cookie_manager is None:
        return
    try:
        cookie_manager.set(name, val, expires_at=datetime.now() + timedelta(days=days))
    except Exception:
        pass


def _expected_auth_cfg() -> Tuple[str, str]:
    cfg = load_config_map()
    pin = cfg.get("assistant_pin") or "2026"
    tok = cfg.get("assistant_token") or hashlib.sha256(b"rsdc_inven_2026").hexdigest()[:16]
    return pin, tok


# =============================================================================
# 5. 무로그인 QR 고장 신고 모드 (?zone=... 또는 ?qr=1)
# =============================================================================
zone_qp = str(_get_qp("zone", "")).strip()
qr_qp = str(_get_qp("qr", "")).strip()

if zone_qp or qr_qp == "1":
    zmeta = QR_ZONE_CATALOG.get(zone_qp, {
        "구역유형": "바자관",
        "층": "4층",
        "세부위치": zone_qp or "현장 QR 신고 구역",
        "설비_기기연계": "일반시설",
        "보수분류": "기타 시설보수",
    })
    st.markdown(
        f"""
        <div class="rsdc-hero">
            <div style="font-size:1.15rem; font-weight:800;">📱 러셀대치학원 QR 간편 고장 신고 (무로그인)</div>
            <div style="font-size:0.85rem; opacity:0.88; margin-top:3px;">
                [{html.escape(zmeta['구역유형'])}] <b>{html.escape(zmeta['세부위치'])}</b> · 연계 설비: {html.escape(zmeta['설비_기기연계'])}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    last_qr_ts = float(st.session_state.get("last_qr_submit_ts", 0.0))
    remain_cool = int(60 - (time.time() - last_qr_ts))
    if remain_cool > 0:
        st.info(f"✅ 방금 고장 신고가 접수되었습니다. ({remain_cool}초 후 추가 신고 가능)")

    with st.form("qr_fault_form", clear_on_submit=True):
        qr_urg = st.selectbox("긴급도", URGENCY_OPTIONS, index=0 if "화장실" in zmeta["구역유형"] or "제빙기" in zmeta["세부위치"] else 1)
        qr_cat = st.text_input("고장 분류", value=zmeta["보수분류"])
        qr_desc = st.text_area("증상·고장 내용 (간단히 적어주세요)", placeholder="예: 2번째 칸 비데 누수 / 좌석 스탠드 깜빡임 / 소변기 센서 불량", height=90)
        qr_photo = st.file_uploader("현장 사진 1장 첨부 (선택)", type=["jpg", "jpeg", "png", "webp"])
        qr_reporter = st.text_input("신고자 이름/성함 (선택)", placeholder="미입력 시 'QR현장신고'로 접수")
        submitted = st.form_submit_button("🚨 즉시 고장 신고 접수", type="primary", use_container_width=True)

    if submitted:
        if time.time() - float(st.session_state.get("last_qr_submit_ts", 0.0)) < 60:
            st.warning("연속 제출 방지를 위해 잠시 후 다시 시도해 주세요.")
        elif not qr_desc.strip():
            st.error("증상 또는 고장 내용을 입력해 주세요.")
        else:
            now_dt = kst_now()
            tid = f"TKT_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
            due_h = 2 if "P0" in qr_urg else (24 if "P1" in qr_urg else (72 if "P2" in qr_urg else 168))
            sla_s = (now_dt + timedelta(hours=due_h)).strftime("%Y-%m-%d %H:%M")
            rep_nm = qr_reporter.strip() or f"QR신고({zmeta['세부위치']})"
            photo_url = upload_photo_to_drive(qr_photo)
            t_row = {
                "티켓ID": tid,
                "접수일시": now_dt.strftime("%Y-%m-%d %H:%M"),
                "구역유형": zmeta["구역유형"],
                "층": zmeta["층"],
                "세부위치": zmeta["세부위치"],
                "설비_기기연계": zmeta["설비_기기연계"],
                "보수분류": qr_cat.strip() or zmeta["보수분류"],
                "상세내용": qr_desc.strip(),
                "긴급도": qr_urg,
                "SLA기한": sla_s,
                "상태": "접수완료",
                "처리주체": "자체 조치",
                "처리메모": "",
                "사진URL": photo_url,
                "신고자": rep_nm,
                "완료일시": "",
                "예상_확정비용": 0,
            }
            ok_t, msg_t = _append_ws_row(SHEET_TICKETS, t_row, columns=TICKET_COLUMNS)
            _append_ws_row(
                SHEET_FACILITY_LEGACY,
                {
                    "일시": t_row["접수일시"],
                    "공간구분": t_row["구역유형"],
                    "세부위치": t_row["세부위치"],
                    "분류": t_row["보수분류"],
                    "상세내용": t_row["상세내용"],
                    "상태": "접수완료",
                    "작성자": rep_nm,
                    "처리메모": "",
                    "현장사진": photo_url,
                    "요청ID": tid,
                },
            )
            asset_note = _link_bidet_or_copier_if_matched(tid, t_row["층"], t_row["세부위치"], t_row["설비_기기연계"], t_row["상세내용"], rep_nm)
            dooray_ok, _ = send_dooray_message(
                title=f"[현장 접수] {zmeta['세부위치']} · {qr_urg}",
                body=f"- 구역: `{zmeta['구역유형']} > {zmeta['세부위치']}`\n- 분류: `{qr_cat}`\n- 증상: {qr_desc.strip()}\n- 신고자: `{rep_nm}`"
                + (f"\n- 자산연계: `{asset_note}`" if asset_note else ""),
                color="#DC2626" if "P0" in qr_urg else "#F59E0B",
            )
            if ok_t:
                st.session_state["last_qr_submit_ts"] = time.time()
                st.success(f"✅ 접수 완료 ({tid})! 담당 팀에 {'즉시 알림이 전송' if dooray_ok else '전산 등록'}되었습니다.")
                if asset_note:
                    st.info(asset_note)
            else:
                st.error(f"접수 중 오류: {msg_t}")
    st.stop()


# =============================================================================
# 6. 조교 1-터치 URL(?token=...) + 4자리 PIN 인증 게이트
# =============================================================================
exp_pin, exp_token = _expected_auth_cfg()
url_token = str(_get_qp("token", "")).strip()
cookie_tok = _safe_get_cookie("rsdc_field_auth")

if url_token and url_token == exp_token:
    st.session_state["field_auth_ok"] = True
    _safe_set_cookie("rsdc_field_auth", exp_token, days=30)
    components.html(
        f"<script>try{{localStorage.setItem('rsdc_field_token', {json.dumps(exp_token)});}}catch(e){{}}</script>",
        height=0,
    )
elif cookie_tok == exp_token:
    st.session_state["field_auth_ok"] = True

if not st.session_state.get("field_auth_ok", False):
    st.markdown(
        f"""
        <div class="rsdc-hero">
            <div style="font-size:1.18rem; font-weight:800;">🏢 러셀대치 현장 모바일 웹앱 ({APP_VERSION})</div>
            <div style="font-size:0.84rem; opacity:0.88;">조교·담임팀·강사용 경량 현장 입력 포털 (관리자 마스터 수정은 Ops Hub에서 통제)</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.container(border=True):
        st.markdown("#### 🔑 현장 간편 로그인 (조교 4자리 PIN)")
        st.caption("교무기획파트가 배포한 **원터치 URL(`?token=...`)** 로 접속하면 PIN 없이 자동 로그인됩니다.")
        pin_in = st.text_input("간편 PIN (4자리)", type="password", max_chars=8, key="field_pin_input")
        name_in = st.text_input("작성자 이름 (조교/담임/강사)", value=str(_safe_get_cookie("rsdc_field_user") or ""), placeholder="예: 홍길동 조교", key="field_login_name")
        if st.button("✅ 접속하기 (30일 로그인 유지)", type="primary", use_container_width=True, key="field_pin_submit"):
            if pin_in.strip() == exp_pin:
                st.session_state["field_auth_ok"] = True
                if name_in.strip():
                    st.session_state["field_user_name"] = name_in.strip()
                    _safe_set_cookie("rsdc_field_user", name_in.strip(), days=30)
                _safe_set_cookie("rsdc_field_auth", exp_token, days=30)
                components.html(
                    f"<script>try{{localStorage.setItem('rsdc_field_token', {json.dumps(exp_token)});}}catch(e){{}}</script>",
                    height=0,
                )
                st.rerun()
            else:
                st.error("PIN 번호가 일치하지 않습니다.")
    st.stop()


# =============================================================================
# 7. 인증 후 상단 헤더 & 공유 데이터 로드
# =============================================================================
cur_user = str(st.session_state.get("field_user_name") or _safe_get_cookie("rsdc_field_user") or "현장담당자").strip()
h_c1, h_c2 = st.columns([2.6, 1.4])
with h_c1:
    st.markdown(
        f"""
        <div class="rsdc-hero" style="margin-bottom:0.4rem;">
            <div style="font-size:1.12rem; font-weight:800;">🏢 러셀대치 현장 앱 · {html.escape(cur_user)}</div>
            <div style="font-size:0.8rem; opacity:0.85;">정수 박스/낱개 마감실사 · 보관장소 재고 조회 · 실시간 중복발주 알럿 ({APP_VERSION})</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with h_c2:
    new_nm = st.text_input("실사자·작성자 성명", value=cur_user, key="field_top_user_name", label_visibility="collapsed")
    if new_nm.strip() and new_nm.strip() != cur_user:
        st.session_state["field_user_name"] = new_nm.strip()
        _safe_set_cookie("rsdc_field_user", new_nm.strip(), days=30)
    if st.button("🔄 최신 시트 불러오기", use_container_width=True, key="field_btn_refresh"):
        st.cache_data.clear()
        st.rerun()


@st.cache_data(ttl=45, show_spinner=False)
def load_field_bundle() -> Dict[str, pd.DataFrame]:
    m_df = _read_ws_df(SHEET_MASTER, MASTER_COLUMNS)
    if not m_df.empty:
        m_df["품목명"] = m_df["품목명"].apply(normalize_battery_name)
    a_df = _read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
    l_df = _read_ws_df(
        SHEET_LEDGER,
        ["원장ID", "일시", "구분", "품목ID", "품목명", "규격_단위", "보관장소", "대상층", "박스수", "낱개수", "총낱개환산", "변동수량", "변동후층재고", "단가", "금액", "구매처", "구매일", "작성자", "비고"],
    )
    t_df = _read_ws_df(SHEET_TICKETS, TICKET_COLUMNS)
    return {"master": m_df, "audit": a_df, "ledger": l_df, "tickets": t_df}


bundle_dfs = load_field_bundle()
master_df = bundle_dfs["master"]
audit_df = bundle_dfs["audit"]
ledger_df = bundle_dfs["ledger"]
tickets_df = bundle_dfs["tickets"]

if get_google_bundle() is None:
    st.info("⚠️ 현재 오프라인/테스트 모드이거나 Google Sheets 인증(`gcp_service_account`)이 연결되지 않았습니다.")


# =============================================================================
# 8. 현장 전용 4대 경량 모바일 탭 (관리자 마스터 수정 기능 완전 배제)
# =============================================================================
tab_audit, tab_view, tab_buy, tab_fault = st.tabs([
    "📋 일일 마감실사",
    "📦 층별 재고 조회",
    "🛒 소모품 구매 요청",
    "🔧 고장 신고 · 접수현황",
])


# -----------------------------------------------------------------------------
# 탭 1: 📋 일일 마감실사 (소수점 제로! 박스 전용 / 낱개 전용 / 박스+낱개 병행 정수 스텝퍼)
# -----------------------------------------------------------------------------
with tab_audit:
    st.markdown("#### 📋 조교 일일 마감실사 (단위 혼란 제로 정수 입력)")
    sel_floor = st.radio("실사 대상 층 선택", FLOOR_COLUMNS, horizontal=True, key="field_audit_floor")
    floor_col = FLOOR_LABEL_TO_COL[sel_floor]
    today_s = kst_now().strftime("%Y-%m-%d")

    if master_df.empty:
        audit_targets = pd.DataFrame(columns=MASTER_COLUMNS)
    else:
        mask_target = master_df["조교_일일마감실사"].apply(lambda v: _to_bool(v, False))
        audit_targets = master_df[mask_target].copy()
        if not audit_targets.empty and "실사_대상층" in audit_targets.columns:
            audit_targets = audit_targets[
                audit_targets["실사_대상층"].apply(lambda s: (not str(s or "").strip()) or ("전체" in str(s)) or (sel_floor in str(s)))
            ]

    today_submitted = False
    prefill_total: Dict[str, int] = {}
    prev_closing_total: Dict[str, int] = {}
    if not audit_targets.empty:
        for _, r in audit_targets.iterrows():
            nm = str(r["품목명"])
            fl_tot = max(0, _to_int(r.get(floor_col, 0), 0))
            prefill_total[nm] = fl_tot
            prev_closing_total[nm] = fl_tot

    if not audit_df.empty:
        sub_fl = audit_df[audit_df["대상층"].astype(str).str.strip() == sel_floor].copy()
        if not sub_fl.empty:
            today_sub = sub_fl[sub_fl["실사일자"].astype(str).str.strip() == today_s]
            if not today_sub.empty:
                today_submitted = True
                for _, r in today_sub.iterrows():
                    nm = normalize_battery_name(r.get("품목명", ""))
                    prefill_total[nm] = max(0, _to_int(r.get("금일마감수량", 0), 0))
                    prev_closing_total[nm] = max(0, _to_int(r.get("전일마감수량", prefill_total[nm]), prefill_total[nm]))
            else:
                sub_fl = sub_fl.sort_values(by=["실사일자", "실사시각"], kind="mergesort")
                ldt = str(sub_fl["실사일자"].iloc[-1])
                for _, r in sub_fl[sub_fl["실사일자"] == ldt].iterrows():
                    nm = normalize_battery_name(r.get("품목명", ""))
                    prefill_total[nm] = max(0, _to_int(r.get("금일마감수량", 0), 0))
                    prev_closing_total[nm] = prefill_total[nm]

    today_in_map: Dict[str, int] = {}
    if not ledger_df.empty:
        l_sub = ledger_df[
            ledger_df["구분"].astype(str).str.contains("입고", na=False)
            & ledger_df["일시"].astype(str).str.startswith(today_s)
            & (ledger_df["대상층"].astype(str).str.strip() == sel_floor)
        ]
        for _, lr in l_sub.iterrows():
            nm = normalize_battery_name(lr.get("품목명", ""))
            today_in_map[nm] = today_in_map.get(nm, 0) + max(0, _to_int(lr.get("변동수량", 0), 0))

    if today_submitted:
        st.success(f"🟢 **오늘({today_s}) {sel_floor} 마감실사 완료 — 수정 재제출 가능** (전일 마감 보존·금일 데이터만 업데이트)")
    else:
        st.info(f"📅 **오늘({today_s}) {sel_floor} 마감실사** — 전일 마감수량이 기본 채워져 있으므로 줄어든 수량만 `-` / `+` 버튼으로 조정하세요.")

    if audit_targets.empty:
        st.warning("마감실사 대상 품목이 없습니다. Ops Hub `⚙️ 마감품목 · 단위 · QR · 두레이 설정`에서 대상을 지정해 주세요.")
    else:
        collected_audit: List[Dict[str, Any]] = []
        for _, r in audit_targets.iterrows():
            item_id = str(r.get("품목ID", ""))
            item_nm = str(r.get("품목명", ""))
            spec = _infer_unit_spec(item_nm)
            mode = str(r.get("실사_입력단위") or spec["mode"]).strip()
            if mode not in ("박스 전용", "낱개 전용", "박스+낱개 병행"):
                mode = spec["mode"]
            box_u = str(r.get("박스_단위명") or spec["box_u"]).strip()
            piece_u = str(r.get("낱개_단위명") or r.get("단위") or spec["piece_u"]).strip()
            pack_qty = max(1, _to_int(r.get("박스당_입수량", spec["pack"]), spec["pack"]))
            guide = str(r.get("조교_입력안내문구") or spec["guide"]).strip()
            safe_std = max(0, _to_int(r.get("안전재고_기준", 5), 5))
            loc_str = str(r.get("보관장소") or DEFAULT_STORAGE_LOCATION).strip()

            init_tot = prefill_total.get(item_nm, 0)
            prev_tot = prev_closing_total.get(item_nm, init_tot)
            in_qty = today_in_map.get(item_nm, 0)
            init_b, init_p = decompose_pieces(init_tot, pack_qty)
            if mode == "낱개 전용":
                init_b, init_p = 0, init_tot

            kb = f"fld_box_{sel_floor}_{item_id}"
            kp = f"fld_pcs_{sel_floor}_{item_id}"
            if kb not in st.session_state:
                st.session_state[kb] = int(init_b)
            if kp not in st.session_state:
                st.session_state[kp] = int(init_p)

            with st.container(border=True):
                st.markdown(
                    f"**{html.escape(item_nm)}** &nbsp; <span class='rsdc-mobile-badge'>{html.escape(mode)}</span> "
                    f"<span class='rsdc-mobile-badge'>보관: {html.escape(loc_str)}</span>",
                    unsafe_allow_html=True,
                )
                if guide:
                    st.caption(f"💡 {guide}")

                if mode == "박스 전용":
                    bc1, bc2, bc3, bc4 = st.columns([1.1, 0.7, 1.3, 0.7])
                    with bc1:
                        st.markdown(f"**미개봉 {box_u}** (1{box_u}={pack_qty}{piece_u})")
                    with bc2:
                        if st.button("➖", key=f"dec_b_{kb}", use_container_width=True):
                            st.session_state[kb] = max(0, int(st.session_state[kb]) - 1)
                            st.rerun()
                    with bc3:
                        b_val = st.number_input(f"{item_nm} {box_u}", min_value=0, step=1, format="%d", key=kb, label_visibility="collapsed")
                    with bc4:
                        if st.button("➕", key=f"inc_b_{kb}", use_container_width=True):
                            st.session_state[kb] = int(st.session_state[kb]) + 1
                            st.rerun()
                    p_val = 0
                elif mode == "낱개 전용":
                    pc1, pc2, pc3, pc4 = st.columns([1.1, 0.7, 1.3, 0.7])
                    with pc1:
                        st.markdown(f"**남은 수량 ({piece_u})**")
                    with pc2:
                        if st.button("➖", key=f"dec_p_{kp}", use_container_width=True):
                            st.session_state[kp] = max(0, int(st.session_state[kp]) - 1)
                            st.rerun()
                    with pc3:
                        p_val = st.number_input(f"{item_nm} {piece_u}", min_value=0, step=1, format="%d", key=kp, label_visibility="collapsed")
                    with pc4:
                        if st.button("➕", key=f"inc_p_{kp}", use_container_width=True):
                            st.session_state[kp] = int(st.session_state[kp]) + 1
                            st.rerun()
                    b_val = 0
                else:
                    # 박스+낱개 병행: 좌우 분리 정수 입력
                    col_l, col_r = st.columns(2)
                    with col_l:
                        st.markdown(f"**미개봉 {box_u}** (1{box_u}={pack_qty}{piece_u})")
                        b1, b2, b3 = st.columns([0.65, 1.3, 0.65])
                        with b1:
                            if st.button("➖", key=f"dec_b_{kb}", use_container_width=True):
                                st.session_state[kb] = max(0, int(st.session_state[kb]) - 1)
                                st.rerun()
                        with b2:
                            b_val = st.number_input(f"{item_nm} {box_u}", min_value=0, step=1, format="%d", key=kb, label_visibility="collapsed")
                        with b3:
                            if st.button("➕", key=f"inc_b_{kb}", use_container_width=True):
                                st.session_state[kb] = int(st.session_state[kb]) + 1
                                st.rerun()
                    with col_r:
                        st.markdown(f"**개봉 잔여 {piece_u}**")
                        p1, p2, p3 = st.columns([0.65, 1.3, 0.65])
                        with p1:
                            if st.button("➖", key=f"dec_p_{kp}", use_container_width=True):
                                st.session_state[kp] = max(0, int(st.session_state[kp]) - 1)
                                st.rerun()
                        with p2:
                            p_val = st.number_input(f"{item_nm} {piece_u}", min_value=0, step=1, format="%d", key=kp, label_visibility="collapsed")
                        with p3:
                            if st.button("➕", key=f"inc_p_{kp}", use_container_width=True):
                                st.session_state[kp] = int(st.session_state[kp]) + 1
                                st.rerun()

                cur_tot = compose_total_pieces(b_val, p_val, pack_qty, mode=mode)
                est_used = (prev_tot + in_qty) - cur_tot
                cls_b = "rsdc-badge-low" if cur_tot < safe_std else "rsdc-badge-ok"
                st.markdown(
                    f"<span class='rsdc-mobile-badge {cls_b}'>총 {cur_tot}{piece_u} 환산</span> "
                    f"<span class='rsdc-mobile-badge'>전일 {prev_tot}{piece_u} · 금일입고 +{in_qty} → 금일사용 {est_used:+d}{piece_u}</span>",
                    unsafe_allow_html=True,
                )

                collected_audit.append({
                    "품목ID": item_id,
                    "품목명": item_nm,
                    "실사_입력단위": mode,
                    "금일마감_박스": int(b_val),
                    "금일마감_낱개": int(p_val),
                    "금일마감수량": int(cur_tot),
                    "전일마감수량": int(prev_tot),
                    "금일입고량": int(in_qty),
                    "안전재고_기준": int(safe_std),
                    "박스당_입수량": int(pack_qty),
                    "박스_단위명": box_u,
                    "낱개_단위명": piece_u,
                })

        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
        if st.button("✅ 금일 마감실사 제출 및 두레이 전송", type="primary", use_container_width=True, key="field_btn_submit_audit"):
            now_dt = kst_now()
            time_s = now_dt.strftime("%H:%M")
            auditor_nm = str(st.session_state.get("field_user_name") or cur_user or "마감조교").strip()

            cur_a = _read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
            cur_m = _read_ws_df(SHEET_MASTER, MASTER_COLUMNS)
            if not cur_a.empty:
                cur_a = cur_a[~((cur_a["대상층"].astype(str).str.strip() == sel_floor) & (cur_a["실사일자"].astype(str).str.strip() == today_s))].copy()

            new_rows: List[Dict[str, Any]] = []
            summary_used: List[str] = []
            abnormal_msgs: List[str] = []

            for entry in collected_audit:
                nm = entry["품목명"]
                prev_q = entry["전일마감수량"]
                in_q = entry["금일입고량"]
                close_q = entry["금일마감수량"]
                used_q = (prev_q + in_q) - close_q
                pack_q = entry["박스당_입수량"]
                p_box, p_pcs = decompose_pieces(prev_q, pack_q)

                is_abn = (used_q >= max(5, int(prev_q * 0.45)) and prev_q > 0)
                abn_txt = f"🚨 이상감소({used_q:+d}{entry['낱개_단위명']})" if is_abn else "정상"
                if is_abn:
                    abnormal_msgs.append(f"{nm} (사용 {used_q}{entry['낱개_단위명']})")
                if used_q != 0:
                    summary_used.append(
                        f"- {nm}: `{used_q:+d}{entry['낱개_단위명']}` (금일 {format_stock_text(close_q, pack_q, entry['박스_단위명'], entry['낱개_단위명'], entry['실사_입력단위'])})"
                    )

                m_hit = cur_m["품목명"].apply(normalize_battery_name) == nm
                if m_hit.any():
                    idx_m = cur_m[m_hit].index[0]
                    cur_m.at[idx_m, floor_col] = close_q
                    tot_q = sum(max(0, _to_int(cur_m.at[idx_m, FLOOR_LABEL_TO_COL[fl]], 0)) for fl in FLOOR_COLUMNS)
                    tb, tr = decompose_pieces(tot_q, pack_q)
                    cur_m.at[idx_m, "현재고_박스"] = tb
                    cur_m.at[idx_m, "현재고_잔여낱개"] = tr
                    cur_m.at[idx_m, "현재고_총낱개환산"] = tot_q
                    cur_m.at[idx_m, "현재고_합계"] = tot_q
                    cur_m.at[idx_m, "수정일시"] = f"{today_s} {time_s}"

                new_rows.append({
                    "실사ID": f"AUD_{now_dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:4].upper()}",
                    "실사일자": today_s,
                    "실사시각": time_s,
                    "대상층": sel_floor,
                    "품목ID": entry["품목ID"],
                    "품목명": nm,
                    "실사_입력단위": entry["실사_입력단위"],
                    "전일마감_박스": p_box,
                    "전일마감_낱개": p_pcs,
                    "전일마감수량": prev_q,
                    "금일입고량": in_q,
                    "금일마감_박스": entry["금일마감_박스"],
                    "금일마감_낱개": entry["금일마감_낱개"],
                    "금일마감수량": close_q,
                    "금일사용량": used_q,
                    "안전재고_기준": entry["안전재고_기준"],
                    "이상로스여부": abn_txt,
                    "실사자": auditor_nm,
                    "비고": "현장정수실사",
                })

            merged_a = pd.concat([cur_a, pd.DataFrame(new_rows)], ignore_index=True) if not cur_a.empty else pd.DataFrame(new_rows)
            ok_a, msg_a = _overwrite_ws_df(SHEET_AUDIT, merged_a, AUDIT_COLUMNS)
            ok_m, msg_m = _overwrite_ws_df(SHEET_MASTER, cur_m, MASTER_COLUMNS)

            low_m = cur_m[cur_m["현재고_합계"].apply(_to_int) < cur_m["안전재고_기준"].apply(_to_int)] if not cur_m.empty else pd.DataFrame()
            low_lines = [f"- **{lr['품목명']}**: 현재고 `{_to_int(lr['현재고_합계'])}` < 안전기준 `{_to_int(lr['안전재고_기준'])}` (보관: {lr.get('보관장소', DEFAULT_STORAGE_LOCATION)})" for _, lr in low_m.iterrows()] or ["- 안전재고 미만 품목 없음"]

            dooray_body = (
                f"- **실사자 / 대상층:** `{auditor_nm}` / `{sel_floor}` ({today_s} {time_s})\n"
                f"- **금일 주요 사용량:**\n" + ("\n".join(summary_used[:8]) or "- 전일 대비 변동 없음") + "\n"
                + (f"- **⚠️ 이상 급감:** {', '.join(abnormal_msgs)}\n" if abnormal_msgs else "")
                + "- **🚨 안전재고 미만 발주 필요 품목 목록:**\n" + "\n".join(low_lines[:8])
            )
            ok_d, msg_d = send_dooray_message(
                title=f"[일일 마감실사 완료] {sel_floor} ({auditor_nm})",
                body=dooray_body,
                color="#DC2626" if (not low_m.empty or abnormal_msgs) else "#10B981",
            )
            st.cache_data.clear()
            if ok_a and ok_m:
                st.success(f"✅ {sel_floor} 마감실사 {len(new_rows)}종 제출 완료! (두레이: {'전송됨' if ok_d else msg_d})")
            else:
                st.warning(f"저장 결과: {msg_a} / {msg_m}")


# -----------------------------------------------------------------------------
# 탭 2: 📦 층별 재고 조회 (완전 읽기 전용 · O박스 O개 & 보관장소 노출)
# -----------------------------------------------------------------------------
with tab_view:
    st.markdown("#### 📦 층별 소모품 재고 조회 (읽기 전용)")
    st.caption("Ops Hub에서 `현장앱 노출`로 지정된 품목의 현재고(`O박스 O개`)와 **보관장소(`7층 교무기획파트 사무실` 등)** 를 조회합니다.")
    if master_df.empty:
        st.info("표시할 소모품 마스터 데이터가 없습니다.")
    else:
        exp_df = master_df[master_df["현장앱_노출"].apply(lambda v: _to_bool(v, True))].copy()
        v1, v2 = st.columns([1.2, 1.8])
        with v1:
            view_fl = st.selectbox("조회 층", ["전체"] + FLOOR_COLUMNS, key="field_view_floor")
        with v2:
            view_kw = st.text_input("품목 검색", placeholder="예: 건전지, A4, 물티슈", key="field_view_kw")
        if view_kw.strip():
            exp_df = exp_df[exp_df["품목명"].astype(str).str.contains(view_kw.strip(), case=False, na=False)]

        if exp_df.empty:
            st.info("검색 조건에 해당하는 품목이 없습니다.")
        else:
            for _, vr in exp_df.iterrows():
                nm_v = str(vr.get("품목명", ""))
                spec = _infer_unit_spec(nm_v)
                pack_q = max(1, _to_int(vr.get("박스당_입수량", spec["pack"]), spec["pack"]))
                mode = str(vr.get("실사_입력단위") or spec["mode"])
                box_u = str(vr.get("박스_단위명") or "박스")
                piece_u = str(vr.get("낱개_단위명") or vr.get("단위") or spec["piece_u"])
                loc_v = str(vr.get("보관장소") or DEFAULT_STORAGE_LOCATION).strip() or DEFAULT_STORAGE_LOCATION
                tot = max(0, _to_int(vr.get("현재고_총낱개환산", vr.get("현재고_합계", 0)), 0))
                if tot == 0:
                    tot = sum(max(0, _to_int(vr.get(FLOOR_LABEL_TO_COL[fl], 0), 0)) for fl in FLOOR_COLUMNS)
                safe = max(0, _to_int(vr.get("안전재고_기준", 5), 5))
                fl_val = tot if view_fl == "전체" else max(0, _to_int(vr.get(FLOOR_LABEL_TO_COL[view_fl], 0), 0))
                fl_txt = format_stock_text(fl_val, pack_q, box_u, piece_u, mode)
                tot_txt = format_stock_text(tot, pack_q, box_u, piece_u, mode)
                status_txt = "부족" if tot < safe else "여유"
                cls = "rsdc-badge-low" if tot < safe else "rsdc-badge-ok"
                st.markdown(
                    f"""
                    <div class="rsdc-mobile-card" style="display:flex; justify-content:space-between; align-items:center;">
                        <div>
                            <b>{html.escape(nm_v)}</b>
                            <span class="rsdc-mobile-badge">보관: {html.escape(loc_v)}</span>
                            <div style="font-size:0.84rem; color:#334155; margin-top:4px;">
                                {view_fl} 현재고: <b>{html.escape(fl_txt)}</b> · 전체 {html.escape(tot_txt)} (안전기준 {safe}{html.escape(piece_u)})
                            </div>
                        </div>
                        <span class="rsdc-mobile-badge {cls}">{status_txt}</span>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )


# -----------------------------------------------------------------------------
# 탭 3: 🛒 소모품 구매 요청 (실시간 재고 대조 + 재고 보유 시 중복 구매 차단 알럿)
# -----------------------------------------------------------------------------
with tab_buy:
    st.markdown("#### 🛒 소모품 · 비품 구매 요청 (실시간 재고 대조 · 중복발주 방지)")
    st.caption("요청 품목 선택·입력 즉시 학원 보유 재고 및 보관장소를 조회하여, 재고가 남아 있으면 확인 알럿을 띄웁니다.")

    item_choices = sorted(set(master_df["품목명"].astype(str).tolist())) if not master_df.empty else ["AA 건전지", "AAA 건전지", "A4용지", "보드마카"]
    b_item = st.selectbox("요청 품목 선택", item_choices + ["기타 (직접 입력)"], key="field_buy_item_sel")
    b_custom = st.text_input(
        "품목 키워드 / 직접 입력",
        value="" if b_item != "기타 (직접 입력)" else "",
        placeholder="예: 소변기 건전지, A4, 물티슈 (직접 입력 시 키워드로도 재고를 대조합니다)",
        key="field_buy_item_custom",
    )

    lookup_query = b_custom.strip() if b_custom.strip() else ("" if b_item == "기타 (직접 입력)" else b_item)
    matches = search_master_stock_matches(lookup_query, master_df) if lookup_query else []
    in_stock_hits = [m for m in matches if m["보유재고있음"]]

    override_checked = True
    if in_stock_hits:
        top_hit = in_stock_hits[0]
        extra_hits = "\n".join(
            f"  - `{m['품목명']}`: **{m['포맷수량']}** | 보관장소: `{m['보관장소']}` (`{m['층별요약']}`)"
            for m in in_stock_hits[:3]
        )
        st.warning(
            f"⚠️ **현재 학원 내 보유 재고가 있는 품목입니다! (중복 구매 주의)**\n\n"
            f"**[{top_hit['품목명']}] 현재 재고: `{top_hit['포맷수량']}` | 보관장소: `{top_hit['보관장소']}`** (`{top_hit['층별요약']}`)\n"
            + (f"{extra_hits}\n\n" if len(in_stock_hits) > 1 else "\n")
            + "먼저 해당 보관장소에서 재고를 확인·불출해 주세요. "
            "행사 대량 소요 등으로 추가 발주가 반드시 필요한 경우에만 아래 확인란을 체크하고 요청해 주세요."
        )
        override_checked = st.checkbox(
            "✅ 위 보관장소의 기존 재고를 확인했으나 추가 구매가 필요합니다",
            value=False,
            key="field_buy_override_chk",
        )
    elif matches:
        st.info(f"ℹ️ 마스터 매칭 품목(`{matches[0]['품목명']}`) 현재 재고: `0` (보관위치: `{matches[0]['보관장소']}`) — 바로 구매요청 가능합니다.")

    bc1, bc2, bc3 = st.columns(3)
    with bc1:
        b_floor = st.selectbox("필요 층/위치", ["2층", "3층(바자관)", "4층(바자관)", "5층(바자관)", "6층", "7층"], key="field_buy_floor")
    with bc2:
        b_qty = st.number_input("필요 수량", min_value=1, value=5, step=1, key="field_buy_qty")
    with bc3:
        b_urg = st.selectbox("긴급도", URGENCY_OPTIONS, index=1, key="field_buy_urg")
    b_reason = st.text_area("요청 사유 / 행사·사용처 메모", height=70, placeholder="예: 윈터스쿨 개강 대량 출력용 A4용지 5박스 추가 필요", key="field_buy_reason")

    can_submit = bool(lookup_query) and (override_checked if in_stock_hits else True)
    if st.button("🛒 구매요청 등록", type="primary", use_container_width=True, disabled=not can_submit, key="field_btn_buy_submit"):
        final_item = normalize_battery_name(lookup_query)
        now_dt = kst_now()
        rid = f"REQ_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
        tid = f"TKT_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
        due_h = 2 if "P0" in b_urg else (24 if "P1" in b_urg else (72 if "P2" in b_urg else 168))

        top_m = in_stock_hits[0] if in_stock_hits else (matches[0] if matches else None)
        stock_txt = top_m["포맷수량"] if top_m else "0개"
        loc_txt = top_m["보관장소"] if top_m else DEFAULT_STORAGE_LOCATION
        unit_u = top_m["낱개_단위명"] if top_m else "개"
        warn_tag = f"[기존재고 보유 중 추가요청 - 현재고 {top_m['현재고_총낱개환산']}개 / 보관장소: {loc_txt}]" if in_stock_hits else ""

        req_row = {
            "요청ID": rid,
            "요청일시": now_dt.strftime("%Y-%m-%d %H:%M"),
            "요청자": cur_user,
            "필요층_위치": b_floor,
            "품목ID": top_m["품목ID"] if top_m else "",
            "품목명": final_item,
            "요청수량": int(b_qty),
            "요청단위": unit_u,
            "긴급도": b_urg,
            "요청사유": f"{warn_tag} {b_reason.strip()}".strip(),
            "요청시점_보유재고": stock_txt,
            "요청시점_보관장소": loc_txt,
            "중복재고_예외확인여부": "확인완료(예외요청)" if in_stock_hits else "해당없음(재고0)",
            "상태": "접수완료",
            "처리메모": "",
        }
        ok_r, msg_r = _append_ws_row(SHEET_PURCHASE_REQUESTS, req_row, columns=PURCHASE_REQUEST_COLUMNS)

        t_row = {
            "티켓ID": tid,
            "접수일시": now_dt.strftime("%Y-%m-%d %H:%M"),
            "구역유형": "바자관" if "바자" in b_floor else "강의실",
            "층": b_floor,
            "세부위치": f"{b_floor} 소모품 요청",
            "설비_기기연계": final_item,
            "보수분류": "소모품/비품 구매요청",
            "상세내용": f"[구매요청] {final_item} {int(b_qty)}{unit_u} — {req_row['요청사유']}",
            "긴급도": b_urg,
            "SLA기한": (now_dt + timedelta(hours=due_h)).strftime("%Y-%m-%d %H:%M"),
            "상태": "접수완료",
            "처리주체": "자체 조치",
            "처리메모": "",
            "사진URL": "",
            "신고자": cur_user,
            "완료일시": "",
            "예상_확정비용": 0,
        }
        _append_ws_row(SHEET_TICKETS, t_row, columns=TICKET_COLUMNS)
        _append_ws_row(
            SHEET_FACILITY_LEGACY,
            {
                "일시": t_row["접수일시"],
                "공간구분": t_row["구역유형"],
                "세부위치": t_row["세부위치"],
                "분류": "소모품/비품 구매요청",
                "상세내용": t_row["상세내용"],
                "상태": "접수완료",
                "작성자": cur_user,
                "처리메모": "",
                "현장사진": "",
                "요청ID": rid,
            },
        )
        dooray_extra = f"\n- ⚠️ **기존재고 보유 중 추가요청:** `현재고 {stock_txt}` · **보관장소:** `{loc_txt}`" if in_stock_hits else ""
        send_dooray_message(
            title=f"[구매요청 접수] {cur_user} / {final_item} ({int(b_qty)}{unit_u})",
            body=f"- 요청자: `{cur_user}` | 필요 위치: `{b_floor}`\n- 품목/수량: **{final_item} {int(b_qty)}{unit_u}**\n- 사유: {b_reason.strip() or '-'}{dooray_extra}",
            color="#F59E0B" if in_stock_hits else "#2563EB",
        )
        st.cache_data.clear()
        if ok_r:
            st.success(f"✅ 구매 요청 접수 완료 ({rid})")
        else:
            st.error(msg_r)


# -----------------------------------------------------------------------------
# 탭 4: 🔧 고장 신고 · 접수현황 (사진 1장 + 진행상태 확인)
# -----------------------------------------------------------------------------
with tab_fault:
    st.markdown("#### 🔧 시설 고장 신고 및 진행 현황")
    with st.form("field_fault_form", clear_on_submit=True):
        fc1, fc2 = st.columns(2)
        with fc1:
            f_zone = st.selectbox("구역 유형", ["바자관", "화장실", "강의실", "로비 및 복도", "주요설비"])
            f_floor = st.selectbox("층", ["2층", "3층", "4층", "5층", "6층", "7층"])
        with fc2:
            f_loc = st.text_input("세부 위치", placeholder="예: 7층 남자화장실, 4-3관, 5층 제빙기")
            f_urg = st.selectbox("긴급도", URGENCY_OPTIONS, index=1)
        f_desc = st.text_area("고장·이상 내용", height=80, placeholder="비데, 복합기, 제빙기, 스탠드, 냉난방 등 구체적인 증상을 입력해 주세요.")
        f_photo = st.file_uploader("현장 사진 1장 (선택)", type=["jpg", "jpeg", "png", "webp"])
        fault_sub = st.form_submit_button("🚨 고장 신고 등록", type="primary", use_container_width=True)

    if fault_sub:
        if not f_desc.strip():
            st.error("고장 내용을 입력해 주세요.")
        else:
            now_dt = kst_now()
            tid = f"TKT_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
            due_h = 2 if "P0" in f_urg else (24 if "P1" in f_urg else (72 if "P2" in f_urg else 168))
            photo_url = upload_photo_to_drive(f_photo)
            t_row = {
                "티켓ID": tid,
                "접수일시": now_dt.strftime("%Y-%m-%d %H:%M"),
                "구역유형": f_zone,
                "층": f_floor,
                "세부위치": f_loc.strip() or f_floor,
                "설비_기기연계": "비데(82대)" if "비데" in f_desc else ("고속복합기(13대)" if "복합기" in f_desc else "일반시설"),
                "보수분류": f"{f_zone} 시설보수",
                "상세내용": f_desc.strip(),
                "긴급도": f_urg,
                "SLA기한": (now_dt + timedelta(hours=due_h)).strftime("%Y-%m-%d %H:%M"),
                "상태": "접수완료",
                "처리주체": "자체 조치",
                "처리메모": "",
                "사진URL": photo_url,
                "신고자": cur_user,
                "완료일시": "",
                "예상_확정비용": 0,
            }
            ok_t, msg_t = _append_ws_row(SHEET_TICKETS, t_row, columns=TICKET_COLUMNS)
            _append_ws_row(
                SHEET_FACILITY_LEGACY,
                {
                    "일시": t_row["접수일시"],
                    "공간구분": f_zone,
                    "세부위치": t_row["세부위치"],
                    "분류": t_row["보수분류"],
                    "상세내용": t_row["상세내용"],
                    "상태": "접수완료",
                    "작성자": cur_user,
                    "처리메모": "",
                    "현장사진": photo_url,
                    "요청ID": tid,
                },
            )
            asset_note = _link_bidet_or_copier_if_matched(tid, f_floor, t_row["세부위치"], t_row["설비_기기연계"], f_desc.strip(), cur_user)
            if "P0" in f_urg or "P1" in f_urg:
                send_dooray_message(
                    title=f"[현장 접수] {f_zone} {f_loc.strip() or f_floor} · {f_urg}",
                    body=f"- 구역: `{f_zone} > {t_row['세부위치']}`\n- 내용: {f_desc.strip()}\n- 신고자: `{cur_user}`"
                    + (f"\n- 자산연계: `{asset_note}`" if asset_note else ""),
                    color="#DC2626" if "P0" in f_urg else "#F59E0B",
                )
            st.cache_data.clear()
            if ok_t:
                st.success(f"✅ 고장 신고 접수 완료 ({tid})")
            else:
                st.error(msg_t)

    st.divider()
    st.markdown("##### 📋 최근 접수 및 처리 현황 (`접수완료 → 처리중 → 완료`)")
    only_mine = st.checkbox(f"내가 접수한 건만 보기 ({cur_user})", value=False, key="field_only_my_tickets")
    if tickets_df.empty:
        st.info("접수된 티켓이 없습니다.")
    else:
        show_t = tickets_df.copy()
        if only_mine:
            show_t = show_t[show_t["신고자"].astype(str).str.contains(cur_user, case=False, na=False)]
        show_t = show_t.iloc[::-1].head(25)
        for _, tr in show_t.iterrows():
            st_val = str(tr.get("상태", "접수완료"))
            bcls = "rsdc-badge-ok" if st_val == "완료" else ("rsdc-badge-warn" if st_val == "처리중" else "rsdc-badge-low")
            st.markdown(
                f"""
                <div class="rsdc-mobile-card">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <b>[{html.escape(str(tr.get('구역유형', '')))}] {html.escape(str(tr.get('세부위치', '')))}</b>
                        <span class="rsdc-mobile-badge {bcls}">{html.escape(st_val)}</span>
                    </div>
                    <div style="font-size:0.86rem; color:#1E293B; margin-top:4px;">{html.escape(str(tr.get('상세내용', '')))}</div>
                    <div style="font-size:0.76rem; color:#64748B; margin-top:4px;">
                        {html.escape(str(tr.get('접수일시', '')))} · 신고: {html.escape(str(tr.get('신고자', '')))} · 처리: {html.escape(str(tr.get('처리주체', '')))}
                        {(' · 메모: ' + html.escape(str(tr.get('처리메모', '')))) if str(tr.get('처리메모', '')).strip() else ''}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
