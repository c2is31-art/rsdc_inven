"""
러셀대치 현장 모바일 웹앱 - Google Sheets / 로컬 JSON 동기화 · 재고매칭 · 두레이 · 사진 업로드 서비스
- 관리자 통합 DB(`러셀대치_통합DB`)와 100% 스키마 호환:
  * `소모품_마스터`, `소모품_입출고원장`, `소모품_일일마감실사`, `구매요청_관리대장`, `시설보수_통합티켓`, `config`
- 오프라인·테스트 환경에서는 `D:\\app\\academy_ops_hub\\data\\inventory` (또는 `./data`) JSON과 자동 양방향 동기화
"""

from __future__ import annotations

import base64
import concurrent.futures
import csv
import hashlib
import io
import json
import os
import re
import threading
import time
import tomllib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

import gspread
import pandas as pd
import requests
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

DEFAULT_PERSONAL_DRIVE_FOLDER_ID = "1ZqUEQ4oPyActYjlhlXV2jBXpctqQ-bRZ"
PERSONAL_DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]

KST = timezone(timedelta(hours=9))

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = BASE_DIR.parent
OPS_HUB_INVEN_DIR = WORKSPACE_ROOT / "academy_ops_hub" / "data" / "inventory"
DATA_DIR = OPS_HUB_INVEN_DIR if OPS_HUB_INVEN_DIR.is_dir() else (BASE_DIR / "data")
BACKUP_DIR = DATA_DIR / "backups"
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
OPS_PHOTO_DIR = OPS_HUB_INVEN_DIR / "ticket_photos"

SPREADSHEET_TITLE = "러셀대치_통합DB"
DEFAULT_STORAGE_LOCATION = "7층 교무기획파트 사무실"

SHEET_MASTER = "소모품_마스터"
SHEET_LEDGER = "소모품_입출고원장"
SHEET_AUDIT = "소모품_일일마감실사"
SHEET_PURCHASE_REQUESTS = "구매요청_관리대장"
SHEET_TICKETS = "시설보수_통합티켓"
SHEET_TICKET_PHOTOS = "시설보수_사진DB"
SHEET_FACILITY_LEGACY = "facility"
SHEET_CONFIG = "config"
SHEET_BIDET_MASTER = "렌탈_비데마스터"
SHEET_BIDET_HISTORY = "렌탈_비데점검수리이력"
SHEET_PARKING_MASTER = "정기주차_차량마스터"
SHEET_PARKING_REQUESTS = "정기주차_변경요청"
SHEET_VISITOR_PARKING_LOG = "방문주차_등록이력"
SHEET_SPEC_TEACHERS = "특강강사_차량마스터"
SHEET_SPEC_LOGS = "특강강사_자동주차이력"
SHEET_SIGNAGE_CONFIG = "사이니지_설정"
SHEET_SIGNAGE_PORTRAITS = "사이니지_강사사진"
SHEET_HVAC_SNAPSHOT = "에어컨_상태스냅샷"
SHEET_HVAC_QUEUE = "에어컨_원격명령큐"
SHEET_HVAC_SCHEDULES = "에어컨_예약목록"
SHEET_HVAC_CONTROLLER_SCHEDULES = "에어컨_중앙제어예약"
SHEET_TEACHER_SETUP_NOTES = "강사_수업세팅특이사항"
SHEET_CLASS_SETUP_LOGS = "수업세팅_완료이력"
SHEET_TEACHER_ATTENDANCE_EMAILS = "강사_출석부메일DB"
SHEET_TO_MATERIALS = "조교TO_자료종류"
TEACHER_SETUP_SOURCE_SHEET_ID = "1demjrwtCHpj29ByFeDcmrqY15UPtPKPh1P_wNrxjCAY"
TEACHER_ATTENDANCE_EMAIL_SHEET_ID = "1whLSorJuZFuk4OC7fdF_ESZxWGHqtP8JIfiLf6anALI"
TEACHER_TO_STATUS_SHEET_ID = "1oVgYTYq7nm1u2BZ8q_mp8GZYzr8PWbnD2d-lAav5P68"
TEACHER_SETUP_FALLBACK_FILE = BASE_DIR / "app" / "data" / "teacher_setup_notes.json"
TEACHER_ATTENDANCE_EMAIL_FALLBACK_FILE = BASE_DIR / "app" / "data" / "teacher_attendance_emails.json"
TO_MATERIALS_FALLBACK_FILE = BASE_DIR / "app" / "data" / "to_materials_snapshot.json"
TEACHER_ATTENDANCE_EMAIL_COLUMNS: List[str] = [
    "과목", "강사명", "이메일목록", "특이사항", "버전구분", "갱신일시",
]
TO_MATERIALS_COLUMNS: List[str] = [
    "대상일자", "탭명", "시간대", "층", "강의실_표준", "강사명", "자료종류", "조교", "갱신일시",
]
SIGNAGE_INSTRUCTORS_FALLBACK_FILE = BASE_DIR / "app" / "data" / "signage_instructors.json"
_SIGNAGE_TEACHER_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}
_SETUP_NOTES_LOCK = threading.Lock()
_SETUP_NOTES_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}
_ATTENDANCE_EMAIL_LOCK = threading.Lock()
_ATTENDANCE_EMAIL_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}
_TO_MATERIALS_LOCK = threading.Lock()
_TO_MATERIALS_CACHE: Dict[str, Dict[str, Any]] = {}
_EMAIL_EXTRACT_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

SIGNAGE_GAS_EXEC_URL: str = (
    os.getenv("SIGNAGE_GAS_EXEC_URL", "").strip()
    or "https://script.google.com/macros/s/AKfycbwx8u_y1YKrMBEGYlBSOkMW2imAJeV_3KoCHIKO0JgFPvY-3D0EvJVTXP9kvgogWJTdtQ/exec"
)
STANDARD_CLASSROOMS: List[str] = [
    "201호", "202호", "203호", "204호",
    "601호", "602호", "603호",
    "701호", "702호", "703호", "704호",
    "별관 601호", "별관 602호",
]
_SIGNAGE_SCHEDULE_CACHE: Dict[str, Any] = {"ts": 0.0, "rows": [], "source": "", "fetched_at": ""}

_CONFIG_CACHE_LOCK = threading.Lock()
_GSHEET_CONFIG_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_GSHEET_CONFIG_CACHE_TTL_SEC = 60.0

_VISITOR_PARKING_CACHE_LOCK = threading.Lock()
_VISITOR_PARKING_CACHE: Dict[str, Any] = {"ts": 0.0, "date": "", "local_mtime": 0.0, "rows": None}
_VISITOR_PARKING_CACHE_TTL_SEC = 45.0

PARKING_MASTER_COLUMNS: List[str] = [
    "슬롯번호", "구분", "차주명", "차량번호", "등록일_최근변경일", "비고", "삭제예정",
]
SPEC_TEACHER_COLUMNS: List[str] = [
    "강사명", "과목", "특강구분", "차량번호", "뒷4자리", "활성여부", "비고", "수정일시",
]
SPEC_LOG_COLUMNS: List[str] = [
    "이력ID", "처리일시", "대상일자", "강사명", "차량번호", "수업시간",
    "특강구분", "강의실", "적용권종", "처리결과", "상세메시지",
]
SIGNAGE_PORTRAITS_COLUMNS: List[str] = [
    "강사명", "is_group", "data_uri", "수정일시",
]
PARKING_REQUEST_COLUMNS: List[str] = [
    "요청ID", "요청일시", "구분", "요청자명", "변경유형",
    "기존차량번호", "신규차량번호", "사유_비고", "처리상태", "처리일시", "처리비고",
]
VISITOR_PARKING_LOG_COLUMNS: List[str] = [
    "등록ID", "등록일시", "등록일자", "계정구분", "사용자명",
    "조회번호_뒷4자리", "차량번호", "적용권종", "풍림연동상태", "비고",
]

ZONE_SELF_GUIDE_MAP: Dict[str, List[str]] = {
    "강의실": [
        "1) 빔프로젝터·전자교탁 화면 안 나올 때: 교탁 측면 멀티탭 전원 & HDMI 케이블 재연결 확인",
        "2) 무선 마이크 미작동 시: 수신기 전원 ON + AA 건전지 잔량 확인 (여분: 7층 교무기획파트 사무실)",
        "3) 냉난방기/전열교환기 이상 시: 벽면 리모컨 전원 리셋(3초 정지 후 재가동)",
    ],
    "화장실": [
        "1) 비데 작동 불량 시: 변기 우측 전원 플러그 및 누전차단 리셋 버튼 확인",
        "2) 소변기·세면대 센서 반응 없을 때: 10초 간격 재시도 후 이상 지속 시 바로 접수",
        "3) 핸드타월·휴지·요석제거제 부족은 구매요청 또는 아래 비고에 기입해 주세요",
    ],
    "바자관": [
        "1) 개인 스탠드 점등 불가 시: 책상 하단 개별 콘센트 스위치 ON 여부 확인",
        "2) 백색소음기·공기청정기 이상 시: 전원 재부팅 후 지속되면 좌석번호/호실 함께 신고",
    ],
    "주요설비": [
        "1) 고속복합기 용지걸림(Jam): 화면 안내 도어 번호 개방 후 용지 제거 (해결 안 될 시 즉시 신고)",
        "2) 5층 제빙기·4층 온수기: 급수 밸브 잠금 여부 확인 및 누수 시 즉시 P0(긴급) 접수",
    ],
}

AUDIT_FLOOR_COLUMNS: List[str] = ["2F", "5층 창고", "7F"]
FLOOR_COLUMNS: List[str] = list(AUDIT_FLOOR_COLUMNS)
STOCK_FLOOR_COLUMNS: List[str] = ["2F", "5층 창고", "6F", "7F", "바자관"]
FLOOR_LABEL_TO_COL: Dict[str, str] = {
    "2F": "2F_재고",
    "2층": "2F_재고",
    "5층 창고": "5층창고_재고",
    "5층창고": "5층창고_재고",
    "5F 창고": "5층창고_재고",
    "5F": "5층창고_재고",
    "5층": "5층창고_재고",
    "6F": "6F_재고",
    "6층": "6F_재고",
    "7F": "7F_재고",
    "7층": "7F_재고",
    "바자관": "바자관_재고",
}
_AUDIT_FLOOR_ALIAS: Dict[str, str] = {
    "2f": "2F",
    "2층": "2F",
    "5층창고": "5층 창고",
    "5f창고": "5층 창고",
    "5f": "5층 창고",
    "5층": "5층 창고",
    "7f": "7F",
    "7층": "7F",
}


def normalize_audit_floor(raw_val: Any) -> str:
    """실사 대상층 표기를 `2F` / `5층 창고` / `7F` 표준값으로 정규화합니다(6F·바자관 제외)."""
    compact = re.sub(r"\s+", "", str(raw_val or "").strip()).lower()
    return _AUDIT_FLOOR_ALIAS.get(compact, "")


def parse_audit_target_floors(raw_val: Any) -> List[str]:
    """실사_대상층 셀 문자열(`2F, 5층 창고, 7F` 등)을 공백 포함 토큰을 유지해 파싱합니다."""
    out: List[str] = []
    for tok in re.split(r"[,/|]+", str(raw_val or "")):
        norm = normalize_audit_floor(tok)
        if norm in AUDIT_FLOOR_COLUMNS and norm not in out:
            out.append(norm)
    return out


URGENCY_OPTIONS: List[str] = [
    "P0 (즉시·2시간 내)",
    "P1 (당일·24시간 내)",
    "P2 (3일 이내)",
    "P3 (7일 이내)",
]

MASTER_COLUMNS: List[str] = [
    "품목ID", "카테고리", "품목명", "단위", "보관장소", "세부보관위치", "선반_대표분류",
    "실사_입력단위", "박스_단위명", "낱개_단위명", "박스당_입수량",
    "현재고_박스", "현재고_잔여낱개", "현재고_총낱개환산", "현재고_합계",
    "2F_재고", "5층창고_재고", "6F_재고", "7F_재고", "바자관_재고",
    "안전재고_기준", "현장앱_노출", "조교_일일마감실사", "실사_대상층",
    "단위안내", "최근단가", "최근구매처", "수정일시",
]

LEDGER_COLUMNS: List[str] = [
    "원장ID", "거래일시", "구분", "품목ID", "품목명", "수량변동", "단위",
    "대상층", "보관장소", "단가", "총액", "구매처", "담당자", "비고", "증빙파일",
]

AUDIT_COLUMNS: List[str] = [
    "실사ID", "실사일자", "실사시각", "대상층", "품목ID", "품목명", "실사_입력단위",
    "전일마감_박스", "전일마감_낱개", "전일마감수량", "금일입고량",
    "금일마감_박스", "금일마감_낱개", "금일마감수량", "금일사용량",
    "안전재고_기준", "이상로스여부", "실사자", "비고",
]

PURCHASE_REQUEST_COLUMNS: List[str] = [
    "요청ID", "요청일시", "요청자", "필요층_위치", "품목ID", "품목명",
    "요청수량", "요청단위", "긴급도", "요청사유",
    "요청시점_보유재고", "요청시점_보관장소", "중복재고_예외확인여부", "상태", "처리메모",
]

TICKET_COLUMNS: List[str] = [
    "티켓ID", "접수일시", "구역유형", "층", "세부위치", "설비_기기연계",
    "보수분류", "상세내용", "긴급도", "SLA기한", "상태", "처리주체",
    "처리메모", "사진URL", "신고자", "완료일시", "예상_확정비용",
    "현장공개_메모", "완료사진_URL", "최종업데이트일시",
]
TICKET_PHOTO_COLUMNS: List[str] = [
    "파일명", "MIME", "크기", "등록일시", "청크1", "청크2", "청크3", "청크4", "청크5", "청크6",
]
_PHOTO_MEM_CACHE: Dict[str, Tuple[bytes, str]] = {}
_PHOTO_CHUNK_CHARS: int = 45000
_PHOTO_MAX_CHUNKS: int = 6
TEACHER_SETUP_COLUMNS: List[str] = ["과목", "강사명", "특이사항", "갱신일시"]
CLASS_SETUP_LOG_COLUMNS: List[str] = [
    "세팅ID", "수업일자", "시간대구분", "수업시간", "강의실", "강사명", "과목",
    "담당조교", "완료시각", "체크항목JSON", "세팅상태", "비고",
]

QR_ZONE_CATALOG: Dict[str, Dict[str, str]] = {
    "7F_M_WC": {"구역유형": "화장실", "층": "7F", "세부위치": "7층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "7F_F_WC": {"구역유형": "화장실", "층": "7F", "세부위치": "7층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "6F_M_WC": {"구역유형": "화장실", "층": "6F", "세부위치": "6층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "6F_F_WC": {"구역유형": "화장실", "층": "6F", "세부위치": "6층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "5F_M_WC": {"구역유형": "화장실", "층": "5F", "세부위치": "5층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "5F_F_WC": {"구역유형": "화장실", "층": "5F", "세부위치": "5층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "4F_M_WC": {"구역유형": "화장실", "층": "4F", "세부위치": "4층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "4F_F_WC": {"구역유형": "화장실", "층": "4F", "세부위치": "4층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "3F_M_WC": {"구역유형": "화장실", "층": "3F", "세부위치": "3층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "3F_F_WC": {"구역유형": "화장실", "층": "3F", "세부위치": "3층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "2F_M_WC": {"구역유형": "화장실", "층": "2F", "세부위치": "2층 남자화장실", "설비_기기연계": "비데·소변기센서", "보수분류": "소변기/비데 보수"},
    "2F_F_WC": {"구역유형": "화장실", "층": "2F", "세부위치": "2층 여자화장실", "설비_기기연계": "비데(82대)", "보수분류": "대변기/비데 보수"},
    "4F_BAJA_3": {"구역유형": "바자관", "층": "4F", "세부위치": "4-3관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/의자/스탠드"},
    "4F_BAJA_1": {"구역유형": "바자관", "층": "4F", "세부위치": "4-1관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/의자/스탠드"},
    "3F_BAJA_1": {"구역유형": "바자관", "층": "3F", "세부위치": "3-1관", "설비_기기연계": "책상·스탠드·공조", "보수분류": "자습관 책상/의자/스탠드"},
    "5F_ICE": {"구역유형": "주요설비", "층": "5F", "세부위치": "5층 제빙기 (ICE CUBIC CIM-100Q)", "설비_기기연계": "제빙기", "보수분류": "제빙기 이상"},
    "4F_HOT": {"구역유형": "주요설비", "층": "4F", "세부위치": "4층 온수기", "설비_기기연계": "온수기", "보수분류": "온수기 이상"},
    "COPIER_6F": {"구역유형": "주요설비", "층": "6F", "세부위치": "6층 교무실 고속복합기", "설비_기기연계": "고속복합기(13대)", "보수분류": "복합기/토너 장애"},
    "COPIER_7F": {"구역유형": "주요설비", "층": "7F", "세부위치": "7층 교무실 고속복합기", "설비_기기연계": "고속복합기(13대)", "보수분류": "복합기/토너 장애"},
}

LOCAL_FILE_MAP: Dict[str, Path] = {
    SHEET_MASTER: DATA_DIR / "consumables_master.json",
    SHEET_LEDGER: DATA_DIR / "consumables_ledger.json",
    SHEET_AUDIT: DATA_DIR / "daily_audit.json",
    SHEET_PURCHASE_REQUESTS: DATA_DIR / "purchase_requests.json",
    SHEET_TICKETS: DATA_DIR / "facility_tickets.json",
    SHEET_PARKING_MASTER: (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets" / "parking_master.json") if (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets").is_dir() else (DATA_DIR / "parking_master.json"),
    SHEET_PARKING_REQUESTS: (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets" / "parking_requests.json") if (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets").is_dir() else (DATA_DIR / "parking_requests.json"),
    SHEET_VISITOR_PARKING_LOG: (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets" / "visitor_parking_logs.json") if (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets").is_dir() else (DATA_DIR / "visitor_parking_logs.json"),
    SHEET_SPEC_TEACHERS: (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets" / "special_lecture_teachers.json") if (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets").is_dir() else (DATA_DIR / "special_lecture_teachers.json"),
    SHEET_SPEC_LOGS: (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets" / "special_lecture_parking_logs.json") if (WORKSPACE_ROOT / "academy_ops_hub" / "data" / "assets").is_dir() else (DATA_DIR / "special_lecture_parking_logs.json"),
    SHEET_TEACHER_SETUP_NOTES: DATA_DIR / "teacher_setup_notes_sync.json",
    SHEET_CLASS_SETUP_LOGS: DATA_DIR / "class_setup_logs.json",
}

_GS_CACHE: Dict[str, Any] = {"bundle": None, "ts": 0.0}
_SECRETS_CACHE: Optional[Dict[str, Any]] = None


def kst_now() -> datetime:
    return datetime.now(KST)


def get_kst_now() -> str:
    return kst_now().strftime("%Y-%m-%d %H:%M:%S")


def to_float(v: Any, default: float = 0.0) -> float:
    try:
        s = str(v if v is not None else "").replace(",", "").strip()
        if not s:
            return default
        return float(s)
    except Exception:
        return default


def to_int(v: Any, default: int = 0) -> int:
    return int(round(to_float(v, float(default))))


def to_bool(v: Any, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v if v is not None else "").strip().lower()
    if s in {"true", "1", "y", "yes", "예", "대상", "노출", "on", "checked"}:
        return True
    if s in {"false", "0", "n", "no", "아니오", "제외", "숨김", "off"}:
        return False
    return default


def normalize_battery_name(raw_name: Any) -> str:
    """용도 구분 표현(소변기·센서 등)을 표준 'AA 건전지' / 'AAA 건전지' 2종으로 정규화합니다."""
    s = str(raw_name or "").strip()
    if not s:
        return ""
    low = re.sub(r"\s+", " ", s.lower())
    if any(tok in low for tok in ("건전지", "배터리", "battery", "알카라인", "에너자이저", "듀라셀", "벡셀")) or re.search(r"\b(aa|aaa)\b", low):
        if "aaa" in low or "트리플" in low or "3a" in low:
            return "AAA 건전지"
        if "aa" in low or "소변기" in low or "센서" in low or "더블" in low or "2a" in low:
            return "AA 건전지"
    return s


def infer_unit_spec(name: str) -> Dict[str, Any]:
    s = str(name or "").strip()
    if "a4" in s.lower() or "복사용지" in s:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "권", "pack_qty": 5}
    if s in ("AA 건전지", "AAA 건전지") or "건전지" in s:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "개", "pack_qty": 24}
    if "보드마카" in s or "마카" in s:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "자루", "pack_qty": 12}
    if "핸드타월" in s or "점보롤" in s or "휴지" in s or "각티슈" in s:
        return {"mode": "박스+낱개 병행", "box_u": "박스", "piece_u": "팩" if "핸드" in s else "개", "pack_qty": 20 if "핸드" in s else 12}
    if "요석" in s or "세제" in s or "물티슈" in s:
        return {"mode": "낱개 전용", "box_u": "박스", "piece_u": "통" if "요석" in s else "개", "pack_qty": 1}
    return {"mode": "낱개 전용", "box_u": "박스", "piece_u": "개", "pack_qty": 1}


def decompose_pieces(total_pieces: Any, pack_qty: Any) -> Tuple[int, int]:
    tot = max(0, to_int(total_pieces, 0))
    pq = max(1, to_int(pack_qty, 1))
    if pq <= 1:
        return 0, tot
    return tot // pq, tot % pq


def compose_total_pieces(boxes: Any, pieces: Any, pack_qty: Any, mode: str = "박스+낱개 병행") -> int:
    b = max(0, to_int(boxes, 0))
    p = max(0, to_int(pieces, 0))
    pq = max(1, to_int(pack_qty, 1))
    if mode == "박스 전용":
        return b * pq
    if mode == "낱개 전용":
        return p
    return b * pq + p


def format_stock_text(
    total_pieces: Any,
    pack_qty: Any = 1,
    box_u: str = "박스",
    piece_u: str = "개",
    mode: str = "박스+낱개 병행",
) -> str:
    tot = max(0, to_int(total_pieces, 0))
    pq = max(1, to_int(pack_qty, 1))
    if mode == "낱개 전용" or pq <= 1:
        return f"{tot}{piece_u}"
    b, r = decompose_pieces(tot, pq)
    if mode == "박스 전용":
        return f"{b}{box_u} ({tot}{piece_u})"
    if b > 0 and r > 0:
        return f"{b}{box_u} {r}{piece_u} (총 {tot}{piece_u})"
    if b > 0:
        return f"{b}{box_u} (총 {tot}{piece_u})"
    return f"{r}{piece_u}"


def _load_secrets_dict() -> Dict[str, Any]:
    global _SECRETS_CACHE
    if _SECRETS_CACHE is not None:
        return _SECRETS_CACHE
    merged: Dict[str, Any] = {}
    candidates = [
        BASE_DIR / ".streamlit" / "secrets.toml",
        WORKSPACE_ROOT / "academy_ops_hub" / ".streamlit" / "secrets.toml",
        Path.home() / ".streamlit" / "secrets.toml",
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                data = tomllib.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        merged.setdefault(k, v)
            except Exception:
                continue
    _SECRETS_CACHE = merged
    return merged


def get_gemini_api_key() -> str:
    for env_k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.getenv(env_k, "").strip()
        if val:
            return val
    sec = _load_secrets_dict()
    for sec_k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "gemini_api_key"):
        val = str(sec.get(sec_k, "") or "").strip()
        if val:
            return val
    return ""


def _parse_service_account_payload(raw_val: str) -> Optional[Dict[str, Any]]:
    raw = (raw_val or "").strip()
    if not raw:
        return None
    candidates = [raw]
    if not raw.startswith("{"):
        try:
            decoded = base64.b64decode(raw).decode("utf-8")
            candidates.insert(0, decoded)
        except Exception:
            pass
    for cand in candidates:
        try:
            d = json.loads(cand)
            if isinstance(d, dict) and d.get("client_email"):
                if isinstance(d.get("private_key"), str) and "\\n" in d["private_key"]:
                    d["private_key"] = d["private_key"].replace("\\n", "\n")
                return d
        except Exception:
            continue
    return None


def _find_creds_dict() -> Optional[Dict[str, Any]]:
    # 1순위 (클라우드 환경): GOOGLE_SERVICE_ACCOUNT_JSON (원문 JSON 또는 Base64) 및 GCP_CREDENTIALS
    for env_key in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GCP_CREDENTIALS"):
        parsed = _parse_service_account_payload(os.getenv(env_key, ""))
        if parsed:
            return parsed

    # 2순위 (로컬 개발 환경): credentials.json / service_account.json / secrets.toml
    for p in (
        BASE_DIR / "credentials.json",
        BASE_DIR / "service_account.json",
        WORKSPACE_ROOT / "academy_ops_hub" / "credentials.json",
        WORKSPACE_ROOT / "academy_ops_hub" / "service_account.json",
    ):
        if p.is_file():
            try:
                parsed = _parse_service_account_payload(p.read_text(encoding="utf-8"))
                if parsed:
                    return parsed
            except Exception:
                pass
    sec = _load_secrets_dict()
    if isinstance(sec.get("gcp_service_account"), dict) and sec["gcp_service_account"].get("client_email"):
        return dict(sec["gcp_service_account"])
    return None


def _call_retry(fn, max_retries: int = 3, base_delay: float = 0.8):
    last_exc = None
    for att in range(max_retries):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if att < max_retries - 1:
                time.sleep(base_delay * (2 ** att))
    raise last_exc


def get_google_bundle(force_refresh: bool = False) -> Optional[Dict[str, Any]]:
    now_ts = time.time()
    if not force_refresh and _GS_CACHE.get("bundle") and (now_ts - float(_GS_CACHE.get("ts", 0.0))) < 180.0:
        return _GS_CACHE["bundle"]
    creds_dict = _find_creds_dict()
    if not creds_dict:
        return None
    try:
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive.file",
            "https://www.googleapis.com/auth/drive.readonly",
        ]
        creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        gc = gspread.authorize(creds)
        sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
        sh = _call_retry(lambda: gc.open_by_key(sheet_id) if sheet_id else gc.open(SPREADSHEET_TITLE))
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        bundle = {"gc": gc, "sh": sh, "drive": drive}
        _GS_CACHE["bundle"] = bundle
        _GS_CACHE["ts"] = now_ts
        return bundle
    except Exception:
        return None


def _backup_csv(sheet_name: str, df: pd.DataFrame) -> None:
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9가-힣_-]", "_", sheet_name)
        ts = kst_now().strftime("%Y%m%d_%H%M%S")
        (BACKUP_DIR / f"{safe}_{ts}.csv").write_text(df.to_csv(index=False), encoding="utf-8-sig")
    except Exception:
        pass


def _read_local_df(sheet_title: str, columns: List[str]) -> pd.DataFrame:
    lp = LOCAL_FILE_MAP.get(sheet_title)
    if not lp or not lp.is_file():
        return pd.DataFrame(columns=columns)
    try:
        raw = json.loads(lp.read_text(encoding="utf-8"))
        df = pd.DataFrame(raw, dtype=object) if isinstance(raw, list) and raw else pd.DataFrame(columns=columns, dtype=object)
        for c in columns:
            if c not in df.columns:
                df[c] = ""
        return df[columns].copy()
    except Exception:
        return pd.DataFrame(columns=columns)


def _write_local_df(sheet_title: str, df: pd.DataFrame, columns: List[str]) -> None:
    lp = LOCAL_FILE_MAP.get(sheet_title)
    if not lp:
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        clean = df.copy()
        for c in columns:
            if c not in clean.columns:
                clean[c] = ""
        clean = clean[columns].copy()
        tmp = lp.with_suffix(".tmp")
        tmp.write_text(clean.to_json(orient="records", force_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(lp)
    except Exception:
        pass


_WS_OBJ_LOCK = threading.Lock()
_WS_OBJ_CACHE: Dict[str, Tuple[Any, Any]] = {}


def read_ws_df(title: str, columns: List[str]) -> pd.DataFrame:
    bundle = get_google_bundle()
    if bundle:
        sh = bundle["sh"]
        try:
            ws = None
            with _WS_OBJ_LOCK:
                cached_ws = _WS_OBJ_CACHE.get(title)
                if cached_ws is not None and cached_ws[0] is sh:
                    ws = cached_ws[1]
            if ws is None:
                ws = _call_retry(lambda: sh.worksheet(title))
                with _WS_OBJ_LOCK:
                    _WS_OBJ_CACHE[title] = (sh, ws)
            vals = _call_retry(lambda: ws.get_all_values())
            if vals and len(vals) >= 2:
                df = pd.DataFrame(vals[1:], columns=[str(h).strip() for h in vals[0]], dtype=object)
                for c in columns:
                    if c not in df.columns:
                        df[c] = ""
                df = df[columns].copy()
                _write_local_df(title, df, columns)
                return df
            if vals and len(vals) == 1:
                return pd.DataFrame(columns=columns)
        except Exception:
            with _WS_OBJ_LOCK:
                _WS_OBJ_CACHE.pop(title, None)
            try:
                ws = _call_retry(lambda: sh.add_worksheet(title=title, rows=500, cols=len(columns) + 2))
                _call_retry(lambda: ws.update([columns], value_input_option="USER_ENTERED"))
                with _WS_OBJ_LOCK:
                    _WS_OBJ_CACHE[title] = (sh, ws)
            except Exception:
                pass
    return _read_local_df(title, columns)


def overwrite_ws_df(title: str, df: pd.DataFrame, columns: List[str]) -> Tuple[bool, str]:
    clean = df.copy()
    for c in columns:
        if c not in clean.columns:
            clean[c] = ""
    clean = clean[columns].copy()
    _write_local_df(title, clean, columns)
    if clean.empty:
        return False, "0행 데이터 덮어쓰기 차단"

    bundle = get_google_bundle()
    if not bundle:
        return True, f"로컬({title}) 저장 완료"
    sh = bundle["sh"]
    try:
        try:
            ws = _call_retry(lambda: sh.worksheet(title))
            old_vals = _call_retry(lambda: ws.get_all_values())
            if old_vals and len(old_vals) >= 2:
                _backup_csv(title, pd.DataFrame(old_vals[1:], columns=old_vals[0]))
        except Exception:
            ws = _call_retry(lambda: sh.add_worksheet(title=title, rows=500, cols=len(columns) + 2))
        mat = [columns] + clean.fillna("").astype(str).values.tolist()
        _call_retry(lambda: ws.clear())
        _call_retry(lambda: ws.update(mat, value_input_option="USER_ENTERED"))
        return True, f"Google Sheets({title}) 저장"
    except Exception as exc:
        return True, f"로컬 저장 완료 (시트 오프라인: {exc})"


def append_ws_row(title: str, row_dict: Dict[str, Any], columns: Optional[List[str]] = None) -> Tuple[bool, str]:
    cols = columns or list(row_dict.keys())
    cur_local = _read_local_df(title, cols)
    new_row_df = pd.DataFrame([{c: row_dict.get(c, "") for c in cols}])
    merged_local = pd.concat([cur_local, new_row_df], ignore_index=True) if not cur_local.empty else new_row_df
    _write_local_df(title, merged_local, cols)

    bundle = get_google_bundle()
    if not bundle:
        return True, f"로컬({title}) 추가 완료"
    sh = bundle["sh"]
    try:
        try:
            ws = _call_retry(lambda: sh.worksheet(title))
            headers = _call_retry(lambda: ws.row_values(1))
        except Exception:
            ws = _call_retry(lambda: sh.add_worksheet(title=title, rows=500, cols=len(cols) + 2))
            _call_retry(lambda: ws.update([cols], value_input_option="USER_ENTERED"))
            headers = cols
        ordered_cols = headers if headers else cols
        row_vals = [str(row_dict.get(c, "")) for c in ordered_cols]
        _call_retry(lambda: ws.append_row(row_vals, value_input_option="USER_ENTERED"))
        return True, f"Google Sheets({title}) 추가 완료"
    except Exception as exc:
        return True, f"로컬 저장 완료 (시트 오프라인: {exc})"


def load_ops_field_settings() -> Dict[str, Any]:
    fp = DATA_DIR / "field_ops_settings.json"
    if fp.is_file():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def invalidate_config_cache() -> None:
    with _CONFIG_CACHE_LOCK:
        _GSHEET_CONFIG_CACHE["ts"] = 0.0
        _GSHEET_CONFIG_CACHE["data"] = None


def load_config_map(force_refresh: bool = False) -> Dict[str, str]:
    out: Dict[str, str] = {}
    bundle = get_google_bundle()
    if bundle:
        cached_remote: Optional[Dict[str, str]] = None
        if not force_refresh:
            with _CONFIG_CACHE_LOCK:
                c_data = _GSHEET_CONFIG_CACHE.get("data")
                c_ts = float(_GSHEET_CONFIG_CACHE.get("ts") or 0.0)
                if isinstance(c_data, dict) and (time.time() - c_ts < _GSHEET_CONFIG_CACHE_TTL_SEC):
                    cached_remote = dict(c_data)
        if cached_remote is not None:
            out = cached_remote
        else:
            remote_out: Dict[str, str] = {}
            cfg_df = read_ws_df(SHEET_CONFIG, ["카테고리", "항목값"])
            for _, r in cfg_df.iterrows():
                k = str(r.get("카테고리", "")).strip()
                v = str(r.get("항목값", "")).strip().strip('"').strip("'")
                if k and v:
                    remote_out[k] = v
            with _CONFIG_CACHE_LOCK:
                _GSHEET_CONFIG_CACHE["ts"] = time.time()
                _GSHEET_CONFIG_CACHE["data"] = dict(remote_out)
            out = dict(remote_out)
    ops_s = load_ops_field_settings()
    for k in (
        "assistant_pin",
        "assistant_token",
        "weekday_deadline",
        "weekend_deadline",
        "reminder_send_time",
        "auto_reminder_enabled",
        "last_reminder_target_date",
    ):
        if k in ops_s and ops_s[k] != "" and k not in out:
            val_s = "true" if ops_s[k] is True else ("false" if ops_s[k] is False else str(ops_s[k]).strip())
            if val_s:
                out[k] = val_s
    return out


def upsert_config_map_entries(updates: Dict[str, str]) -> Tuple[bool, str]:
    """Google Sheets `config` 탭의 특정 설정 키만 안전하게 갱신(타 행 보존)합니다."""
    if not updates:
        return True, "변경 없음"
    clean_upd = {str(k).strip(): str(v).strip() for k, v in updates.items() if str(k).strip()}
    try:
        cfg_df = read_ws_df(SHEET_CONFIG, ["카테고리", "항목값"])
        rows = [
            {"카테고리": str(r.get("카테고리", "")).strip(), "항목값": str(r.get("항목값", "")).strip()}
            for _, r in cfg_df.iterrows()
            if str(r.get("카테고리", "")).strip() and str(r.get("카테고리", "")).strip() not in clean_upd
        ]
        for k, v in clean_upd.items():
            rows.append({"카테고리": k, "항목값": v})
        merged_df = pd.DataFrame(rows, columns=["카테고리", "항목값"])
        ok, msg = overwrite_ws_df(SHEET_CONFIG, merged_df, ["카테고리", "항목값"])
        invalidate_config_cache()
        return ok, msg
    except Exception as exc:
        return False, f"config 시트 갱신 실패: {exc}"


def get_expected_auth_cfg() -> Tuple[str, str]:
    cfg = load_config_map()
    cfg_pin = str(cfg.get("assistant_pin") or "").strip()
    cfg_tok = str(cfg.get("assistant_token") or "").strip()
    env_pin = os.getenv("STAFF_PIN", "").strip() or os.getenv("RSDC_ASSISTANT_PIN", "").strip()
    env_tok = os.getenv("STAFF_TOKEN", "").strip() or os.getenv("RSDC_ASSISTANT_TOKEN", "").strip()
    pin = cfg_pin or env_pin or "2026"
    tok = cfg_tok or env_tok or hashlib.sha256(b"rsdc_inven_2026").hexdigest()[:16]
    return pin, tok


def get_dooray_webhook_url() -> str:
    for env_k in ("DOORAY_WEBHOOK_URL", "DOORAY_FACILITY_WEBHOOK_URL"):
        val = os.getenv(env_k, "").strip()
        if val.startswith("http"):
            return val
    sec = _load_secrets_dict()
    for k in ("DOORAY_FACILITY_WEBHOOK_URL", "dooray_facility_webhook_url", "DOORAY_WEBHOOK_URL", "dooray_webhook_url"):
        val = str(sec.get(k, "") or "").strip()
        if val.startswith("http"):
            return val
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
            "botName": "러셀대치 퀵체크",
            "text": f"📣 **{title}** ({get_kst_now()})",
            "attachments": [{"title": title, "text": body.strip(), "color": color}],
        }
        resp = requests.post(url, json=payload, headers={"Content-Type": "application/json; charset=utf-8"}, timeout=8)
        if 200 <= resp.status_code < 300:
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, str(exc)


def _compress_photo_for_sheet(file_bytes: bytes) -> Tuple[bytes, str]:
    """Google Sheets 셀 용량(6청크·약 200KB 이하)에 맞게 이미지를 안전하게 리사이즈·압축합니다."""
    if not file_bytes:
        return b"", "image/jpeg"
    max_raw = (_PHOTO_CHUNK_CHARS * _PHOTO_MAX_CHUNKS * 3) // 4 - 1024
    try:
        from PIL import Image, ImageOps

        orig = Image.open(io.BytesIO(file_bytes))
        orig = ImageOps.exif_transpose(orig)
        if orig.mode not in ("RGB", "L"):
            orig = orig.convert("RGB")
        best_bytes = file_bytes
        for dim, qual in ((1000, 74), (800, 66), (640, 56), (480, 48)):
            work = orig.copy()
            work.thumbnail((dim, dim))
            buf = io.BytesIO()
            work.save(buf, format="JPEG", quality=qual, optimize=True)
            cand = buf.getvalue()
            best_bytes = cand
            if len(cand) <= max_raw:
                return cand, "image/jpeg"
        return best_bytes, "image/jpeg"
    except Exception:
        return file_bytes, "image/jpeg"


def save_photo_to_sheet_store(filename: str, img_bytes: bytes, mime_type: str = "image/jpeg") -> bool:
    """시설보수 사진을 `시설보수_사진DB` 시트에 Base64 청크로 영구 저장합니다(Render 재배포 휘발 방지)."""
    safe_name = Path(str(filename or "")).name
    if not safe_name or not img_bytes:
        return False
    _PHOTO_MEM_CACHE[safe_name] = (img_bytes, mime_type)
    b64_str = base64.b64encode(img_bytes).decode("ascii")
    if len(b64_str) > _PHOTO_CHUNK_CHARS * _PHOTO_MAX_CHUNKS:
        return False
    chunks = [b64_str[i * _PHOTO_CHUNK_CHARS:(i + 1) * _PHOTO_CHUNK_CHARS] for i in range(_PHOTO_MAX_CHUNKS)]

    bundle = get_google_bundle()
    if not bundle:
        return False
    sh = bundle["sh"]
    try:
        try:
            ws = _call_retry(lambda: sh.worksheet(SHEET_TICKET_PHOTOS))
            vals = _call_retry(lambda: ws.get_all_values())
            if not vals:
                _call_retry(lambda: ws.update([TICKET_PHOTO_COLUMNS], value_input_option="USER_ENTERED"))
        except Exception:
            ws = _call_retry(lambda: sh.add_worksheet(title=SHEET_TICKET_PHOTOS, rows=500, cols=len(TICKET_PHOTO_COLUMNS) + 2))
            _call_retry(lambda: ws.update([TICKET_PHOTO_COLUMNS], value_input_option="USER_ENTERED"))
        row = [safe_name, mime_type, str(len(img_bytes)), kst_now().strftime("%Y-%m-%d %H:%M:%S"), *chunks]
        _call_retry(lambda: ws.append_row(row, value_input_option="RAW"))
        return True
    except Exception:
        return False


def load_photo_from_sheet_store(filename: str) -> Optional[Tuple[bytes, str]]:
    """`시설보수_사진DB` 시트에서 파일명으로 사진 바이트를 복구합니다."""
    safe_name = Path(str(filename or "")).name
    if not safe_name:
        return None
    if safe_name in _PHOTO_MEM_CACHE:
        return _PHOTO_MEM_CACHE[safe_name]
    bundle = get_google_bundle()
    if not bundle:
        return None
    sh = bundle["sh"]
    try:
        ws = _call_retry(lambda: sh.worksheet(SHEET_TICKET_PHOTOS))
        vals = _call_retry(lambda: ws.get_all_values())
        if not vals or len(vals) < 2:
            return None
        hdr = [str(c).strip() for c in vals[0]]
        fn_idx = hdr.index("파일명") if "파일명" in hdr else 0
        mime_idx = hdr.index("MIME") if "MIME" in hdr else 1
        chunk_indices = [hdr.index(f"청크{k}") for k in range(1, _PHOTO_MAX_CHUNKS + 1) if f"청크{k}" in hdr]
        if not chunk_indices:
            chunk_indices = list(range(4, min(len(hdr), 4 + _PHOTO_MAX_CHUNKS)))
        for row in reversed(vals[1:]):
            if len(row) <= fn_idx:
                continue
            if str(row[fn_idx]).strip() != safe_name:
                continue
            mime_v = str(row[mime_idx]).strip() if len(row) > mime_idx and str(row[mime_idx]).strip() else "image/jpeg"
            b64_joined = "".join(str(row[ci]).strip() for ci in chunk_indices if ci < len(row))
            if not b64_joined:
                return None
            raw_bytes = base64.b64decode(b64_joined)
            _PHOTO_MEM_CACHE[safe_name] = (raw_bytes, mime_v)
            return raw_bytes, mime_v
    except Exception:
        return None
    return None


def _build_personal_drive_service() -> Optional[Any]:
    """개인 Google 계정 OAuth 2.0(5TB) 기반 Drive v3 클라이언트를 반환합니다. 미설정 시 None."""
    info: Optional[Dict[str, Any]] = None
    raw_json = os.getenv("GOOGLE_DRIVE_OAUTH_TOKEN_JSON", "").strip()
    if raw_json.startswith("{"):
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and parsed.get("refresh_token") and parsed.get("client_id") and parsed.get("client_secret"):
                info = parsed
        except Exception:
            info = None

    if info is None:
        cid = os.getenv("GOOGLE_DRIVE_OAUTH_CLIENT_ID", "").strip()
        csec = os.getenv("GOOGLE_DRIVE_OAUTH_CLIENT_SECRET", "").strip()
        rtok = os.getenv("GOOGLE_DRIVE_OAUTH_REFRESH_TOKEN", "").strip()
        if cid and csec and rtok:
            info = {
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rtok,
                "token_uri": "https://oauth2.googleapis.com/token",
                "scopes": PERSONAL_DRIVE_SCOPES,
            }

    if info is None:
        candidates = [
            DATA_DIR / "gdrive_oauth_token.json",
            WORKSPACE_ROOT / "academy_ops_hub" / "data" / "gdrive_oauth_token.json",
            BASE_DIR / "gdrive_oauth_token.json",
        ]
        for cand in candidates:
            if cand.is_file():
                try:
                    parsed = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict) and parsed.get("refresh_token") and parsed.get("client_id") and parsed.get("client_secret"):
                        info = parsed
                        break
                except Exception:
                    continue

    if info is None:
        return None
    try:
        creds = OAuthCredentials.from_authorized_user_info(info, scopes=PERSONAL_DRIVE_SCOPES)
        if not creds.valid and creds.refresh_token:
            creds.refresh(GoogleAuthRequest())
        return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception:
        return None


def save_uploaded_photo(file_bytes: bytes, filename: str = "photo.jpg", prefix: str = "field") -> str:
    if not file_bytes:
        return ""
    img_bytes, mime_type = _compress_photo_for_sheet(file_bytes)

    ts = kst_now().strftime("%Y%m%d_%H%M%S")
    out_name = f"{prefix}_{ts}_{uuid.uuid4().hex[:5]}.jpg"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOAD_DIR / out_name).write_bytes(img_bytes)

    # Render 컨테이너 재배포/재기동 시에도 사라지지 않도록 Google Sheets 사진DB에 영구 저장
    save_photo_to_sheet_store(out_name, img_bytes, mime_type)

    folder_id = (
        os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
        or str(load_config_map().get("google_drive_folder_id") or "").strip()
        or DEFAULT_PERSONAL_DRIVE_FOLDER_ID
    )

    personal_drive = _build_personal_drive_service()
    bundle = get_google_bundle() if personal_drive is None else None
    drive_client = personal_drive or (bundle.get("drive") if bundle else None)

    if drive_client is not None:
        try:
            meta: Dict[str, Any] = {"name": out_name}
            if folder_id:
                meta["parents"] = [folder_id]
                media = MediaIoBaseUpload(io.BytesIO(img_bytes), mimetype=mime_type, resumable=False)
                created = drive_client.files().create(
                    body=meta, media_body=media, fields="id,webViewLink", supportsAllDrives=True
                ).execute()
                fid = str(created.get("id") or "").strip()
                if fid:
                    try:
                        drive_client.permissions().create(
                            fileId=fid, body={"role": "reader", "type": "anyone"}, supportsAllDrives=True
                        ).execute()
                    except Exception:
                        pass
                    return f"https://drive.google.com/thumbnail?id={fid}&sz=w1200"
        except Exception:
            pass

    return f"/api/uploads/{out_name}"


def normalize_master_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=MASTER_COLUMNS, dtype=object)
    out = df.copy().astype(object)
    for col in MASTER_COLUMNS:
        if col not in out.columns:
            out[col] = pd.Series([""] * len(out), index=out.index, dtype=object)
        else:
            out[col] = out[col].astype(object)
    for i, r in out.iterrows():
        nm = normalize_battery_name(r.get("품목명", ""))
        out.at[i, "품목명"] = nm
        spec = infer_unit_spec(nm)
        mode = str(r.get("실사_입력단위") or "").strip()
        if mode not in ("박스 전용", "낱개 전용", "박스+낱개 병행"):
            mode = spec["mode"]
        out.at[i, "실사_입력단위"] = mode
        out.at[i, "박스_단위명"] = str(r.get("박스_단위명") or "").strip() or spec["box_u"]
        out.at[i, "낱개_단위명"] = str(r.get("낱개_단위명") or "").strip() or spec["piece_u"] or str(r.get("단위") or "개")
        pq = max(1, to_int(r.get("박스당_입수량"), spec["pack_qty"]))
        out.at[i, "박스당_입수량"] = pq
        loc = str(r.get("보관장소") or "").strip() or DEFAULT_STORAGE_LOCATION
        out.at[i, "보관장소"] = loc
        out.at[i, "세부보관위치"] = str(r.get("세부보관위치") or "").strip()
        out.at[i, "선반_대표분류"] = str(r.get("선반_대표분류") or "").strip()
        tot = to_int(r.get("현재고_총낱개환산"), -1)
        if tot < 0:
            tot = to_int(r.get("현재고_합계"), 0)
        b_cnt, p_cnt = decompose_pieces(tot, pq)
        out.at[i, "현재고_박스"] = b_cnt
        out.at[i, "현재고_잔여낱개"] = p_cnt
        out.at[i, "현재고_총낱개환산"] = tot
        out.at[i, "현재고_합계"] = tot
        out.at[i, "현장앱_노출"] = True if str(r.get("현장앱_노출", "")).strip() == "" else to_bool(r.get("현장앱_노출"), True)
        out.at[i, "조교_일일마감실사"] = to_bool(r.get("조교_일일마감실사"), False)
        out.at[i, "실사_대상층"] = str(r.get("실사_대상층") or "").strip() or ", ".join(AUDIT_FLOOR_COLUMNS)
        out.at[i, "안전재고_기준"] = max(0, to_int(r.get("안전재고_기준"), 5))
    return out[MASTER_COLUMNS].copy()


def _format_storage_with_rack(base_loc: Any, detail_loc: Any) -> str:
    b = str(base_loc or "").strip() or DEFAULT_STORAGE_LOCATION
    d = str(detail_loc or "").strip()
    if not d or d == "미지정" or d in b:
        return b
    return f"{b} ({d})"


def search_master_stock_matches(query_text: str, master_df: pd.DataFrame) -> List[Dict[str, Any]]:
    raw = str(query_text or "").strip()
    if not raw or master_df.empty:
        return []
    norm_q = normalize_battery_name(raw)
    clean_words = [
        w for w in re.split(r"[\s/,_\-\(\)\[\]]+", norm_q.lower())
        if len(w) >= 2 and w not in {"구매", "요청", "추가", "박스", "세트", "대용량"}
    ]
    if "aa" in norm_q.lower() or "aaa" in norm_q.lower():
        clean_words.append("건전지")

    results: List[Dict[str, Any]] = []
    for _, r in master_df.iterrows():
        nm = normalize_battery_name(r.get("품목명", ""))
        cat = str(r.get("카테고리", "")).strip()
        nm_low = nm.lower()
        score = 0
        if nm_low == norm_q.lower():
            score += 100
        elif norm_q.lower() in nm_low or nm_low in norm_q.lower():
            score += 60
        for w in clean_words:
            if w in nm_low or w in cat.lower():
                score += 20
        if score <= 0:
            continue
        tot = to_int(r.get("현재고_총낱개환산", r.get("현재고_합계", 0)), 0)
        pq = max(1, to_int(r.get("박스당_입수량"), 1))
        mode = str(r.get("실사_입력단위") or "박스+낱개 병행")
        box_u = str(r.get("박스_단위명") or "박스")
        piece_u = str(r.get("낱개_단위명") or r.get("단위") or "개")
        b_cnt, p_rem = decompose_pieces(tot, pq)
        results.append({
            "score": score,
            "품목ID": str(r.get("품목ID", "")),
            "품목명": nm,
            "보관장소": _format_storage_with_rack(r.get("보관장소"), r.get("세부보관위치")),
            "실사_입력단위": mode,
            "박스_단위명": box_u,
            "낱개_단위명": piece_u,
            "박스당_입수량": pq,
            "현재고_박스": b_cnt,
            "현재고_잔여낱개": p_rem,
            "현재고_총낱개환산": tot,
            "포맷수량": format_stock_text(tot, pq, box_u, piece_u, mode),
            "2F_재고": to_int(r.get("2F_재고"), 0),
            "5층창고_재고": to_int(r.get("5층창고_재고"), 0),
            "6F_재고": to_int(r.get("6F_재고"), 0),
            "7F_재고": to_int(r.get("7F_재고"), 0),
            "바자관_재고": to_int(r.get("바자관_재고"), 0),
        })
    results.sort(key=lambda x: (-x["score"], -x["현재고_총낱개환산"]))
    return results


def _link_bidet_or_copier_if_matched(
    ticket_id: str,
    floor: str,
    loc: str,
    equip: str,
    desc: str,
    reporter: str,
    equip_unit: str = "",
) -> str:
    joined = f"{equip} {equip_unit} {desc}"
    unit_clean = (equip_unit or "").strip()
    if any(k in joined for k in ("비데", "노즐", "변기")):
        bundle = get_google_bundle()
        if bundle:
            try:
                bm = read_ws_df(SHEET_BIDET_MASTER, ["기기번호", "설치구역", "층", "세부위치", "모델명", "사용상태", "비고"])
                exact_cand = pd.DataFrame()
                if unit_clean and not bm.empty and "기기번호" in bm.columns:
                    col_s = bm["기기번호"].astype(str).str.strip()
                    exact_cand = bm[col_s.str.lower() == unit_clean.lower()]
                    if exact_cand.empty:
                        exact_cand = bm[col_s.str.contains(re.escape(unit_clean), case=False, na=False)]
                if not exact_cand.empty:
                    dev = str(exact_cand.iloc[0]["기기번호"])
                else:
                    cand = bm[bm["층"].astype(str).str.contains(floor.replace("F", "").replace("층", ""), na=False)] if floor and not bm.empty else bm
                    if unit_clean:
                        dev = unit_clean
                    else:
                        dev = str(cand.iloc[0]["기기번호"]) if not cand.empty else "비데-01"
                bh_cols = ["이력ID", "기기번호", "층", "위치", "점검일", "고장증상", "조치내용", "유무상구분", "예상_확정수리비", "수리완료여부", "비고", "등록일시"]
                append_ws_row(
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
                        "비고": f"신고자:{reporter}" + (f" | 세부기기:{unit_clean}" if unit_clean else ""),
                        "등록일시": get_kst_now(),
                    },
                    columns=bh_cols,
                )
                return f"02_assets 비데({dev}) 자동 연계됨"
            except Exception:
                pass
        return f"02_assets 비데({unit_clean or '82대'}) 점검이력 태깅됨"
    if any(k in joined for k in ("복합기", "프린터", "토너", "용지걸림")):
        return f"02_assets 고속복합기({unit_clean or '13대'}) 장애 태깅됨"
    return ""


def build_bootstrap_payload(include_private: bool = False) -> Dict[str, Any]:
    master_raw = read_ws_df(SHEET_MASTER, MASTER_COLUMNS)
    master_df = normalize_master_df(master_raw)
    tickets_df = read_ws_df(SHEET_TICKETS, TICKET_COLUMNS)
    today_s = kst_now().strftime("%Y-%m-%d")

    audit_items: List[Dict[str, Any]] = []
    stock_items: List[Dict[str, Any]] = []
    submitted_floors: Dict[str, Dict[str, Any]] = {}

    if include_private:
        audit_df = read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
        ledger_df = read_ws_df(SHEET_LEDGER, LEDGER_COLUMNS)
        today_audits = audit_df[audit_df["실사일자"].astype(str).str.strip() == today_s] if not audit_df.empty else pd.DataFrame()

        in_today_map: Dict[Tuple[str, str], int] = {}
        if not ledger_df.empty:
            for _, lr in ledger_df.iterrows():
                if str(lr.get("구분", "")).strip() == "입고" and str(lr.get("거래일시", "")).startswith(today_s):
                    nm = normalize_battery_name(lr.get("품목명", ""))
                    fl = str(lr.get("대상층", "")).strip() or "전층"
                    in_today_map[(fl, nm)] = in_today_map.get((fl, nm), 0) + max(0, to_int(lr.get("수량변동"), 0))

        prev_audit_map: Dict[Tuple[str, str], int] = {}
        if not audit_df.empty:
            hist = audit_df[audit_df["실사일자"].astype(str).str.strip() < today_s]
            for _, ar in hist.iterrows():
                fl = str(ar.get("대상층", "")).strip()
                nm = normalize_battery_name(ar.get("품목명", ""))
                prev_audit_map[(fl, nm)] = to_int(ar.get("금일마감수량"), 0)

        for fl in AUDIT_FLOOR_COLUMNS:
            fl_aud = today_audits[today_audits["대상층"].astype(str).str.strip() == fl] if not today_audits.empty else pd.DataFrame()
            if not fl_aud.empty:
                last_r = fl_aud.iloc[-1]
                submitted_floors[fl] = {
                    "submitted": True,
                    "time": str(last_r.get("실사시각", "")),
                    "auditor": str(last_r.get("실사자", "")),
                    "count": int(len(fl_aud)),
                }

        for _, mr in master_df.iterrows():
            if not bool(mr.get("조교_일일마감실사")):
                continue
            item_nm = str(mr.get("품목명", "")).strip()
            item_id = str(mr.get("품목ID", "")).strip()
            mode = str(mr.get("실사_입력단위", "박스+낱개 병행"))
            pack_qty = max(1, to_int(mr.get("박스당_입수량"), 1))
            box_u = str(mr.get("박스_단위명") or "박스")
            piece_u = str(mr.get("낱개_단위명") or "개")
            safe_std = to_int(mr.get("안전재고_기준"), 5)
            loc_str = _format_storage_with_rack(mr.get("보관장소"), mr.get("세부보관위치"))
            guide = str(mr.get("단위안내") or "").strip()
            raw_cell = str(mr.get("실사_대상층") or "").strip()
            raw_targets = parse_audit_target_floors(raw_cell)
            target_floors = raw_targets if raw_cell else list(AUDIT_FLOOR_COLUMNS)

            for fl in target_floors:
                fl_col = FLOOR_LABEL_TO_COL[fl]
                cur_fl_qty = to_int(mr.get(fl_col), 0)
                prev_qty = prev_audit_map.get((fl, item_nm), cur_fl_qty)
                in_qty = in_today_map.get((fl, item_nm), 0)

                today_hit = (
                    today_audits[(today_audits["대상층"].astype(str).str.strip() == fl) & (today_audits["품목명"].apply(normalize_battery_name) == item_nm)]
                    if not today_audits.empty
                    else pd.DataFrame()
                )
                if not today_hit.empty:
                    tr = today_hit.iloc[-1]
                    b_init = to_int(tr.get("금일마감_박스"), 0)
                    p_init = to_int(tr.get("금일마감_낱개"), 0)
                    prev_qty = to_int(tr.get("전일마감수량"), prev_qty)
                    reason_init = str(tr.get("비고") or "")
                    already_confirmed = True
                else:
                    b_init, p_init = decompose_pieces(prev_qty, pack_qty)
                    if mode == "낱개 전용":
                        b_init, p_init = 0, prev_qty
                    elif mode == "박스 전용":
                        b_init, p_init = (prev_qty // pack_qty), 0
                    reason_init = ""
                    already_confirmed = False

                audit_items.append({
                    "key": f"{fl}::{item_id or item_nm}",
                    "floor": fl,
                    "품목ID": item_id,
                    "품목명": item_nm,
                    "카테고리": str(mr.get("카테고리", "")),
                    "보관장소": loc_str,
                    "실사_입력단위": mode,
                    "박스_단위명": box_u,
                    "낱개_단위명": piece_u,
                    "박스당_입수량": pack_qty,
                    "안전재고_기준": safe_std,
                    "단위안내": guide,
                    "전일마감수량": prev_qty,
                    "금일입고량": in_qty,
                    "초기_박스": b_init,
                    "초기_낱개": p_init,
                    "기제출사유": reason_init,
                    "기제출여부": already_confirmed,
                })

    for _, mr in master_df.iterrows():
        if not bool(mr.get("현장앱_노출")):
            continue
        tot = to_int(mr.get("현재고_총낱개환산", mr.get("현재고_합계", 0)), 0)
        pq = max(1, to_int(mr.get("박스당_입수량"), 1))
        mode = str(mr.get("실사_입력단위", "박스+낱개 병행"))
        box_u = str(mr.get("박스_단위명") or "박스")
        piece_u = str(mr.get("낱개_단위명") or "개")
        safe_std = to_int(mr.get("안전재고_기준"), 5)
        if include_private:
            stock_items.append({
                "품목ID": str(mr.get("품목ID", "")),
                "카테고리": str(mr.get("카테고리", "")),
                "품목명": str(mr.get("품목명", "")),
                "보관장소": _format_storage_with_rack(mr.get("보관장소"), mr.get("세부보관위치")),
                "실사_입력단위": mode,
                "박스_단위명": box_u,
                "낱개_단위명": piece_u,
                "박스당_입수량": pq,
                "현재고_총낱개환산": tot,
                "포맷수량": format_stock_text(tot, pq, box_u, piece_u, mode),
                "안전재고_기준": safe_std,
                "부족여부": tot < safe_std,
                "2F_재고": to_int(mr.get("2F_재고"), 0),
                "5층창고_재고": to_int(mr.get("5층창고_재고"), 0),
                "6F_재고": to_int(mr.get("6F_재고"), 0),
                "7F_재고": to_int(mr.get("7F_재고"), 0),
                "바자관_재고": to_int(mr.get("바자관_재고"), 0),
            })

    staff_names: List[str] = []
    if include_private:
        cfg_map = load_config_map()
        raw_staff = str(cfg_map.get("quick_staff_names") or "").strip()
        seen_names = set()
        for nm_tok in re.split(r"[,;\n|/]+", raw_staff):
            clean_nm = nm_tok.strip()
            if len(clean_nm) >= 2 and clean_nm not in seen_names:
                seen_names.add(clean_nm)
                staff_names.append(clean_nm)

    tickets_out = format_tickets_list(tickets_df)
    return {
        "today": today_s,
        "server_time": get_kst_now(),
        "floors": list(AUDIT_FLOOR_COLUMNS),
        "audit_floors": list(AUDIT_FLOOR_COLUMNS),
        "stock_floors": list(STOCK_FLOOR_COLUMNS),
        "urgency_options": URGENCY_OPTIONS,
        "qr_zones": QR_ZONE_CATALOG,
        "self_guides": ZONE_SELF_GUIDE_MAP,
        "audit_items": audit_items,
        "submitted_floors": submitted_floors,
        "stock_items": stock_items,
        "tickets": tickets_out,
        "staff_names": staff_names,
    }


def format_tickets_list(tickets_df: pd.DataFrame, limit: int = 50) -> List[Dict[str, Any]]:
    if tickets_df is None or tickets_df.empty:
        return []
    records = tickets_df.fillna("").to_dict(orient="records")
    # 최신 접수가 위로 오도록 정렬 (접수일시 기준 내림차순)
    records.sort(key=lambda r: str(r.get("접수일시", "")), reverse=True)
    out: List[Dict[str, Any]] = []
    for r in records[:limit]:
        raw_rep = str(r.get("사진URL", "") or "")
        rep_photos = [u.strip() for u in re.split(r"[\n,]+", raw_rep) if u.strip()]
        raw_done = str(r.get("완료사진_URL", "") or "")
        done_photos = [u.strip() for u in re.split(r"[\n,]+", raw_done) if u.strip()]
        out.append({
            "티켓ID": str(r.get("티켓ID", "")),
            "접수일시": str(r.get("접수일시", "")),
            "구역유형": str(r.get("구역유형", "")),
            "층": str(r.get("층", "")),
            "세부위치": str(r.get("세부위치", "")),
            "설비_기기연계": str(r.get("설비_기기연계", "")),
            "보수분류": str(r.get("보수분류", "")),
            "상세내용": str(r.get("상세내용", "")),
            "긴급도": str(r.get("긴급도", "")),
            "SLA기한": str(r.get("SLA기한", "")),
            "상태": str(r.get("상태", "접수완료")) or "접수완료",
            "처리주체": str(r.get("처리주체", "자체 조치")),
            "신고자": str(r.get("신고자", "")),
            "완료일시": str(r.get("완료일시", "")),
            "현장공개_메모": str(r.get("현장공개_메모", "")),
            "최종업데이트일시": str(r.get("최종업데이트일시", "")),
            "report_photos": rep_photos,
            "completion_photos": done_photos,
        })
    return out


def submit_daily_audit_payload(
    auditor_name: str,
    target_floors: List[str],
    entries: List[Dict[str, Any]],
) -> Dict[str, Any]:
    now_dt = kst_now()
    today_s = now_dt.strftime("%Y-%m-%d")
    time_s = now_dt.strftime("%H:%M")
    auditor = (auditor_name or "").strip() or "마감조교"

    cur_a = read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
    cur_m = normalize_master_df(read_ws_df(SHEET_MASTER, MASTER_COLUMNS)).astype(object)

    clean_floors: List[str] = []
    for raw_f in (target_floors or []):
        nf = normalize_audit_floor(raw_f)
        if nf in AUDIT_FLOOR_COLUMNS and nf not in clean_floors:
            clean_floors.append(nf)
    if not clean_floors:
        for e in entries:
            nf = normalize_audit_floor(e.get("floor"))
            if nf in AUDIT_FLOOR_COLUMNS and nf not in clean_floors:
                clean_floors.append(nf)

    if not cur_a.empty and clean_floors:
        keep_mask = ~((cur_a["실사일자"].astype(str).str.strip() == today_s) & (cur_a["대상층"].astype(str).str.strip().isin(clean_floors)))
        cur_a = cur_a[keep_mask].copy()

    master_lookup: Dict[str, int] = {}
    for idx_m, mr in cur_m.iterrows():
        master_lookup[normalize_battery_name(mr.get("품목명", ""))] = idx_m

    new_rows: List[Dict[str, Any]] = []
    summary_used: List[str] = []
    abnormal_msgs: List[str] = []
    transfer_msgs: List[str] = []
    transfer_ledger_rows: List[Dict[str, Any]] = []
    transfer_adds: Dict[Tuple[str, str], int] = {}
    modified_pairs = set()

    for e in entries:
        fl = normalize_audit_floor(e.get("floor"))
        if fl not in AUDIT_FLOOR_COLUMNS:
            continue
        nm = normalize_battery_name(e.get("품목명", ""))
        mode = str(e.get("실사_입력단위", "박스+낱개 병행"))
        pack_q = max(1, to_int(e.get("박스당_입수량"), 1))
        box_u = str(e.get("박스_단위명") or "박스")
        piece_u = str(e.get("낱개_단위명") or "개")
        b_val = max(0, to_int(e.get("금일마감_박스"), 0))
        p_val = max(0, to_int(e.get("금일마감_낱개"), 0))
        prev_q = max(0, to_int(e.get("전일마감수량"), 0))
        in_q = max(0, to_int(e.get("금일입고량"), 0))
        safe_std = max(0, to_int(e.get("안전재고_기준"), 5))
        reason_tag = str(e.get("급감_사유") or "").strip()
        dst_fl = normalize_audit_floor(e.get("transfer_to_floor"))
        tr_qty = max(0, to_int(e.get("transfer_qty"), 0))

        close_q = compose_total_pieces(b_val, p_val, pack_q, mode=mode)
        used_q = (prev_q + in_q) - close_q
        if close_q != prev_q or in_q != 0:
            modified_pairs.add((fl, nm))
        p_box, p_pcs = decompose_pieces(prev_q, pack_q)

        valid_transfer = dst_fl in AUDIT_FLOOR_COLUMNS and dst_fl != fl and tr_qty > 0
        net_drop = used_q - (tr_qty if valid_transfer else 0)
        is_abn = net_drop >= max(5, int(prev_q * 0.45)) and prev_q > 0
        if valid_transfer and not is_abn:
            abn_txt = f"층간이동({fl}→{dst_fl} {tr_qty}{piece_u})"
        else:
            abn_txt = f"🚨 이상감소({used_q:+d}{piece_u})" if is_abn else "정상"
        if is_abn:
            suffix = f" [{reason_tag}]" if reason_tag else ""
            abnormal_msgs.append(f"{fl} {nm} (사용 {used_q}{piece_u}){suffix}")
        if used_q != 0 or valid_transfer:
            tr_note = f" [타층이동: {fl}→{dst_fl} {tr_qty}{piece_u}]" if valid_transfer else ""
            summary_used.append(
                f"- [{fl}] {nm}: `{used_q:+d}{piece_u}` (금일 {format_stock_text(close_q, pack_q, box_u, piece_u, mode)}){tr_note}"
            )

        if valid_transfer:
            transfer_adds[(dst_fl, nm)] = transfer_adds.get((dst_fl, nm), 0) + tr_qty
            transfer_msgs.append(f"{nm}: {fl} → {dst_fl} ({tr_qty}{piece_u})")
            item_id_val = str(e.get("품목ID") or (cur_m.at[master_lookup[nm], "품목ID"] if nm in master_lookup else ""))
            tr_ts = f"{today_s} {time_s}"
            transfer_ledger_rows.extend([
                {
                    "원장ID": f"TR_OUT_{now_dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:4].upper()}",
                    "거래일시": tr_ts,
                    "구분": "층간출고",
                    "품목ID": item_id_val,
                    "품목명": nm,
                    "수량변동": -tr_qty,
                    "단위": piece_u,
                    "대상층": fl,
                    "보관장소": f"{fl} → {dst_fl}",
                    "단가": 0,
                    "총액": 0,
                    "구매처": "원내 층간이동",
                    "담당자": auditor,
                    "비고": f"마감실사 타층이동 ({fl}→{dst_fl})",
                    "증빙파일": "",
                },
                {
                    "원장ID": f"TR_IN_{now_dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:4].upper()}",
                    "거래일시": tr_ts,
                    "구분": "층간입고",
                    "품목ID": item_id_val,
                    "품목명": nm,
                    "수량변동": tr_qty,
                    "단위": piece_u,
                    "대상층": dst_fl,
                    "보관장소": f"{fl} → {dst_fl}",
                    "단가": 0,
                    "총액": 0,
                    "구매처": "원내 층간이동",
                    "담당자": auditor,
                    "비고": f"마감실사 타층이동 수령 ({fl}→{dst_fl})",
                    "증빙파일": "",
                },
            ])

        if nm in master_lookup:
            idx_m = master_lookup[nm]
            cur_m.at[idx_m, FLOOR_LABEL_TO_COL[fl]] = close_q
            tot_q = sum(max(0, to_int(cur_m.at[idx_m, FLOOR_LABEL_TO_COL[f]], 0)) for f in STOCK_FLOOR_COLUMNS)
            tb, tr = decompose_pieces(tot_q, pack_q)
            cur_m.at[idx_m, "현재고_박스"] = tb
            cur_m.at[idx_m, "현재고_잔여낱개"] = tr
            cur_m.at[idx_m, "현재고_총낱개환산"] = tot_q
            cur_m.at[idx_m, "현재고_합계"] = tot_q
            cur_m.at[idx_m, "수정일시"] = f"{today_s} {time_s}"

        note_parts = ["현장정수실사"]
        if reason_tag:
            note_parts.append(f"급감사유:{reason_tag}")
        if valid_transfer:
            note_parts.append(f"타층이동:{fl}→{dst_fl}({tr_qty}{piece_u})")
        new_rows.append({
            "실사ID": f"AUD_{now_dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:4].upper()}",
            "실사일자": today_s,
            "실사시각": time_s,
            "대상층": fl,
            "품목ID": str(e.get("품목ID", "")),
            "품목명": nm,
            "실사_입력단위": mode,
            "전일마감_박스": p_box,
            "전일마감_낱개": p_pcs,
            "전일마감수량": prev_q,
            "금일입고량": in_q,
            "금일마감_박스": b_val,
            "금일마감_낱개": p_val,
            "금일마감수량": close_q,
            "금일사용량": used_q,
            "안전재고_기준": safe_std,
            "이상로스여부": abn_txt,
            "실사자": auditor,
            "비고": " | ".join(note_parts),
        })

    if not new_rows:
        return {"ok": False, "message": "제출할 실사 품목이 없습니다.", "count": 0}

    for (dst_fl, nm), add_q in transfer_adds.items():
        if (dst_fl, nm) in modified_pairs or nm not in master_lookup:
            continue
        idx_m = master_lookup[nm]
        dst_col = FLOOR_LABEL_TO_COL[dst_fl]
        cur_m.at[idx_m, dst_col] = max(0, to_int(cur_m.at[idx_m, dst_col], 0)) + add_q
        pack_q = max(1, to_int(cur_m.at[idx_m, "박스당_입수량"], 1))
        tot_q = sum(max(0, to_int(cur_m.at[idx_m, FLOOR_LABEL_TO_COL[f]], 0)) for f in STOCK_FLOOR_COLUMNS)
        tb, tr = decompose_pieces(tot_q, pack_q)
        cur_m.at[idx_m, "현재고_박스"] = tb
        cur_m.at[idx_m, "현재고_잔여낱개"] = tr
        cur_m.at[idx_m, "현재고_총낱개환산"] = tot_q
        cur_m.at[idx_m, "현재고_합계"] = tot_q
        cur_m.at[idx_m, "수정일시"] = f"{today_s} {time_s}"

    if transfer_ledger_rows:
        cur_l = read_ws_df(SHEET_LEDGER, LEDGER_COLUMNS)
        merged_l = pd.concat([cur_l, pd.DataFrame(transfer_ledger_rows)], ignore_index=True) if not cur_l.empty else pd.DataFrame(transfer_ledger_rows)
        overwrite_ws_df(SHEET_LEDGER, merged_l, LEDGER_COLUMNS)

    merged_a = pd.concat([cur_a, pd.DataFrame(new_rows)], ignore_index=True) if not cur_a.empty else pd.DataFrame(new_rows)
    ok_a, msg_a = overwrite_ws_df(SHEET_AUDIT, merged_a, AUDIT_COLUMNS)
    ok_m, msg_m = overwrite_ws_df(SHEET_MASTER, cur_m, MASTER_COLUMNS)

    initialized_names = set()
    if not cur_m.empty:
        for _, lr in cur_m.iterrows():
            if to_int(lr.get("현재고_합계"), 0) > 0:
                initialized_names.add(normalize_battery_name(lr.get("품목명", "")))
    if not merged_a.empty and "품목명" in merged_a.columns:
        for _, ar in merged_a.iterrows():
            if to_int(ar.get("금일마감수량"), 0) > 0 or to_int(ar.get("전일마감수량"), 0) > 0 or to_int(ar.get("금일입고량"), 0) > 0:
                initialized_names.add(normalize_battery_name(ar.get("품목명", "")))
    try:
        chk_l = read_ws_df(SHEET_LEDGER, LEDGER_COLUMNS)
        if chk_l is not None and not chk_l.empty and "품목명" in chk_l.columns:
            for nm_l in chk_l["품목명"].astype(str).tolist():
                bn = normalize_battery_name(nm_l)
                if bn:
                    initialized_names.add(bn)
    except Exception:
        pass

    below_all = cur_m[cur_m["현재고_합계"].apply(to_int) < cur_m["안전재고_기준"].apply(to_int)] if not cur_m.empty else pd.DataFrame()
    low_m = below_all[below_all["품목명"].astype(str).map(normalize_battery_name).isin(initialized_names)] if not below_all.empty else pd.DataFrame()
    uninit_zero_cnt = max(0, len(below_all) - len(low_m))
    low_lines = [
        f"- **{lr['품목명']}**: 현재고 `{to_int(lr['현재고_합계'])}` < 안전기준 `{to_int(lr['안전재고_기준'])}` (보관: {lr.get('보관장소', DEFAULT_STORAGE_LOCATION)})"
        for _, lr in low_m.iterrows()
    ]
    if uninit_zero_cnt > 0:
        low_lines.append(f"- 📦 초기 실재고 미입력 `{uninit_zero_cnt}종` (기초재고 세팅 시 부족 감시 시작)")
    if not low_lines:
        low_lines = ["- 안전재고 미만 품목 없음"]

    floors_label = ", ".join(clean_floors)
    cfg_dl = load_config_map()
    dl_str = str(cfg_dl.get("weekend_deadline" if now_dt.weekday() >= 5 else "weekday_deadline") or "22:30").strip()
    try:
        dl_h, dl_m = [int(x) for x in dl_str.split(":")[:2]]
    except Exception:
        dl_h, dl_m = 22, 30
    on_time = (now_dt.hour, now_dt.minute) <= (dl_h, dl_m)
    dl_badge = f"✅ 마감기한({dl_str}) 내 정상 제출" if on_time else f"⏰ 마감기한({dl_str}) 경과 후 제출"

    hvac_on_note = ""
    try:
        h_snap = get_hvac_mobile_snapshot(force_refresh=False)
        h_on_indoor = [
            f"{u.get('floor', '')} {u.get('name', '')}"
            for u in (h_snap.get("units") or [])
            if str(u.get("power") or "").upper() == "ON" and str(u.get("unit_type") or "") != "전열교환기"
        ]
        h_on_vent_cnt = sum(
            1 for u in (h_snap.get("units") or [])
            if str(u.get("power") or "").upper() == "ON" and str(u.get("unit_type") or "") == "전열교환기"
        )
        if h_on_indoor:
            hvac_on_note = f"\n- **❄️ 가동중 실내기 ({len(h_on_indoor)}대):** {', '.join(h_on_indoor[:8])}" + (f" 외 {len(h_on_indoor)-8}대" if len(h_on_indoor) > 8 else "")
        if h_on_vent_cnt > 0:
            hvac_on_note += f"\n- **🌬️ 가동중 전열교환기:** `{h_on_vent_cnt}대`"
    except Exception:
        hvac_on_note = ""

    dooray_body = (
        f"- **실사자 / 대상층:** `{auditor}` / `{floors_label}` ({today_s} {time_s} · {dl_badge})\n"
        f"- **금일 주요 사용량:**\n" + ("\n".join(summary_used[:10]) or "- 전일 대비 변동 없음") + "\n"
        + (f"- **🔄 층간 이동 내역:** {', '.join(transfer_msgs)}\n" if transfer_msgs else "")
        + (f"- **⚠️ 이상 급감:** {', '.join(abnormal_msgs)}\n" if abnormal_msgs else "")
        + "- **🚨 안전재고 미만 발주 필요 품목 목록:**\n" + "\n".join(low_lines[:8])
        + hvac_on_note
    )
    ok_d, msg_d = send_dooray_message(
        title=f"[일일 마감실사 완료] {floors_label} ({auditor})",
        body=dooray_body,
        color="#DC2626" if (not low_m.empty or abnormal_msgs) else "#10B981",
    )
    return {
        "ok": ok_a and ok_m,
        "count": len(new_rows),
        "floors": clean_floors,
        "transfers": transfer_msgs,
        "dooray_sent": ok_d,
        "dooray_msg": msg_d,
        "message": f"{floors_label} 마감실사 {len(new_rows)}건 제출 완료 ({msg_a})" + (f" · 층간이동 {len(transfer_msgs)}건 반영" if transfer_msgs else ""),
    }


def get_my_submission_history(user_name: str, limit: int = 20) -> Dict[str, Any]:
    clean_u = re.sub(r"\s+", "", (user_name or "").strip()).lower()
    if len(clean_u) < 2:
        return {"ok": False, "user_name": user_name, "audits": [], "purchases": []}

    audit_df = read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
    req_df = read_ws_df(SHEET_PURCHASE_REQUESTS, PURCHASE_REQUEST_COLUMNS)

    audits_out: List[Dict[str, Any]] = []
    if not audit_df.empty:
        aud_matched = audit_df[
            audit_df["실사자"].astype(str).apply(lambda s: clean_u in re.sub(r"\s+", "", s).lower())
        ].copy()
        if not aud_matched.empty:
            aud_matched["_sort_ts"] = aud_matched["실사일자"].astype(str) + " " + aud_matched["실사시각"].astype(str)
            aud_matched = aud_matched.sort_values("_sort_ts", ascending=False)
            for _, ar in aud_matched.head(limit).iterrows():
                audits_out.append({
                    "실사ID": str(ar.get("실사ID", "")),
                    "실사일자": str(ar.get("실사일자", "")),
                    "실사시각": str(ar.get("실사시각", "")),
                    "대상층": str(ar.get("대상층", "")),
                    "품목명": str(ar.get("품목명", "")),
                    "금일마감수량": to_int(ar.get("금일마감수량"), 0),
                    "금일사용량": to_int(ar.get("금일사용량"), 0),
                    "이상로스여부": str(ar.get("이상로스여부", "")),
                    "비고": str(ar.get("비고", "")),
                })

    purchases_out: List[Dict[str, Any]] = []
    if not req_df.empty:
        req_matched = req_df[
            req_df["요청자"].astype(str).apply(lambda s: clean_u in re.sub(r"\s+", "", s).lower())
        ].copy()
        if not req_matched.empty:
            req_matched = req_matched.sort_values("요청일시", ascending=False)
            for _, pr in req_matched.head(limit).iterrows():
                purchases_out.append({
                    "요청ID": str(pr.get("요청ID", "")),
                    "요청일시": str(pr.get("요청일시", "")),
                    "필요층_위치": str(pr.get("필요층_위치", "")),
                    "품목명": str(pr.get("품목명", "")),
                    "요청수량": to_int(pr.get("요청수량"), 0),
                    "요청단위": str(pr.get("요청단위", "")),
                    "긴급도": str(pr.get("긴급도", "")),
                    "상태": str(pr.get("상태", "접수완료")),
                    "요청사유": str(pr.get("요청사유", "")),
                })

    return {
        "ok": True,
        "user_name": user_name.strip(),
        "audits": audits_out,
        "purchases": purchases_out,
    }


def _norm_plate(raw_plate: Any) -> str:
    return re.sub(r"\s+", "", str(raw_plate or "").strip())


def mask_plate_number(raw_plate: Any) -> str:
    """차량번호 개인정보 보호: 앞번호와 뒷 4자리 중 앞 2자리를 마스킹합니다 (예: 169허2683 -> ***허**83)."""
    p = _norm_plate(raw_plate)
    if not p:
        return ""
    m = re.match(r"^(\d{2,3})([가-힣])(\d{4})$", p)
    if m:
        head, kor, tail = m.groups()
        return f"{'*' * len(head)}{kor}**{tail[-2:]}"
    if len(p) <= 2:
        return "*" * len(p)
    return "*" * (len(p) - 2) + p[-2:]


def get_my_parking_status(user_name: str) -> Dict[str, Any]:
    clean_u = re.sub(r"\s+", "", (user_name or "").strip()).lower()
    if len(clean_u) < 2:
        return {"ok": False, "registered": [], "requests": []}

    pk_df = read_ws_df(SHEET_PARKING_MASTER, PARKING_MASTER_COLUMNS)
    req_df = read_ws_df(SHEET_PARKING_REQUESTS, PARKING_REQUEST_COLUMNS)

    reg_list: List[Dict[str, Any]] = []
    if not pk_df.empty:
        m = pk_df[pk_df["차주명"].astype(str).apply(lambda s: clean_u == re.sub(r"\s+", "", s).lower())]
        for _, r in m.iterrows():
            del_flag = str(r.get("삭제예정", "")).strip().upper()
            reg_list.append({
                "슬롯번호": str(r.get("슬롯번호", "")),
                "구분": str(r.get("구분", "")),
                "차주명": str(r.get("차주명", "")),
                "차량번호": mask_plate_number(r.get("차량번호", "")),
                "등록일_최근변경일": str(r.get("등록일_최근변경일", "")),
                "비고": str(r.get("비고", "")),
                "삭제예정": "Y" if del_flag in ("Y", "YES", "1", "TRUE", "예", "삭제예정") else "",
            })

    req_list: List[Dict[str, Any]] = []
    if not req_df.empty:
        rm = req_df[req_df["요청자명"].astype(str).apply(lambda s: clean_u == re.sub(r"\s+", "", s).lower())]
        if not rm.empty:
            rm = rm.sort_values("요청일시", ascending=False)
            for _, rr in rm.head(10).iterrows():
                row_out = {k: str(rr.get(k, "")) for k in PARKING_REQUEST_COLUMNS}
                row_out["기존차량번호"] = mask_plate_number(row_out.get("기존차량번호", ""))
                row_out["신규차량번호"] = mask_plate_number(row_out.get("신규차량번호", ""))
                req_list.append(row_out)

    return {"ok": True, "registered": reg_list, "requests": req_list}


def submit_parking_change_request(
    requester_name: str,
    category: str = "강사",
    change_type: str = "차량 교체",
    old_plate: str = "",
    old_plate_last4: str = "",
    new_plate: str = "",
    reason: str = "",
) -> Tuple[bool, str, str]:
    clean_name = (requester_name or "").strip()
    plate_new = _norm_plate(new_plate)
    plate_old = _norm_plate(old_plate)
    last4_in = re.sub(r"\D", "", str(old_plate_last4 or old_plate or ""))
    if len(clean_name) < 2:
        return False, "", "요청자 실명을 2자 이상 입력하세요."
    if not plate_new:
        return False, "", "변경·등록할 차량번호를 입력하세요."

    # 기존 마스터에서 등록 차량 조회 및 본인 확인(기존 차량번호 뒷 4자리 일치 검증)
    pk_df = read_ws_df(SHEET_PARKING_MASTER, PARKING_MASTER_COLUMNS)
    clean_u = re.sub(r"\s+", "", clean_name).lower()
    matched_plates: List[str] = []
    if not pk_df.empty:
        hit = pk_df[pk_df["차주명"].astype(str).apply(lambda s: clean_u == re.sub(r"\s+", "", s).lower())]
        for _, hr in hit.iterrows():
            hp = _norm_plate(hr.get("차량번호", ""))
            if hp:
                matched_plates.append(hp)

    if matched_plates:
        if len(last4_in) != 4:
            return False, "", "본인 확인을 위해 기존 등록 차량번호 뒷 4자리 숫자를 정확히 입력하세요."
        verified_plate = next((mp for mp in matched_plates if re.sub(r"\D", "", mp)[-4:] == last4_in), "")
        if not verified_plate:
            return False, "", "본인 확인 실패: 등록된 기존 차량번호 뒷 4자리가 일치하지 않습니다."
        plate_old = verified_plate
    else:
        if change_type.strip() != "신규 등록 신청":
            return False, "", "기존 등록 차량이 조회되지 않습니다. 신규 등록인 경우 변경 유형을 '신규 등록 신청'으로 선택하세요."

    now_s = get_kst_now()
    rid = f"PKR_{kst_now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
    row = {
        "요청ID": rid,
        "요청일시": now_s,
        "구분": category if category in ("강사", "직원", "기타") else "강사",
        "요청자명": clean_name,
        "변경유형": change_type.strip() or "차량 교체",
        "기존차량번호": plate_old,
        "신규차량번호": plate_new,
        "사유_비고": reason.strip(),
        "처리상태": "접수대기",
        "처리일시": "",
        "처리비고": "",
    }
    ok_w, msg_w = append_ws_row(SHEET_PARKING_REQUESTS, row, PARKING_REQUEST_COLUMNS)
    msg_txt = (
        f"[🚗 러셀대치 퀵체크 차량변경 요청]\n"
        f"- 요청자: {clean_name} ({row['구분']})\n"
        f"- 변경유형: {row['변경유형']}\n"
        f"- 차량번호: {plate_old or '(기존 미등록)'} → {plate_new}\n"
        f"- 사유: {reason.strip() or '-'}\n"
        f"→ Ops Hub [02_assets · 정기주차] 탭에서 승인 시 소장님 카톡 문구가 자동 생성됩니다."
    )
    send_dooray_message("🚗 정기주차 차량변경 요청 (퀵체크)", msg_txt, color="#0F766E")
    return ok_w, rid, msg_w


def _parse_hhmm_tuple(raw: str, fallback: Tuple[int, int]) -> Tuple[int, int]:
    try:
        ps = str(raw or "").strip().split(":")
        return int(ps[0]), int(ps[1])
    except Exception:
        return fallback


def check_and_send_audit_reminder_cloud(
    force_check: bool = False,
    now_override: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    클라우드 엔드포인트(`/api/cron/audit-reminder`)용 익일 오전(08:00 KST) 미제출 리마인더 검사기.
    전일 22:30까지 마감실사 미제출 시 두레이로 발송하고 `config.last_reminder_target_date`로 중복을 방지합니다.
    """
    now_dt = now_override or kst_now()
    today_s = now_dt.strftime("%Y-%m-%d")
    yesterday_dt = now_dt.date() - timedelta(days=1)
    yesterday_s = yesterday_dt.strftime("%Y-%m-%d")

    cfg = load_config_map()
    auto_raw = str(cfg.get("auto_reminder_enabled") or "true").strip().lower()
    if not force_check and auto_raw not in ("true", "1", "y", "yes"):
        return {"ok": False, "sent": False, "reason": "자동 리마인더 비활성화"}

    send_time_str = str(cfg.get("reminder_send_time") or "08:00").strip()
    rs_hm = _parse_hhmm_tuple(send_time_str, (8, 0))
    if not force_check and (now_dt.hour, now_dt.minute) < rs_hm:
        return {"ok": False, "sent": False, "reason": f"익일 오전 리마인드 시각({send_time_str}) 이전"}

    last_target = str(cfg.get("last_reminder_target_date") or "").strip()
    if not force_check and last_target == yesterday_s:
        return {"ok": False, "sent": False, "reason": f"전일({yesterday_s}) 리마인더 기발송 완료"}

    deadline_str = str(
        (cfg.get("weekend_deadline") if yesterday_dt.weekday() >= 5 else cfg.get("weekday_deadline")) or "22:30"
    ).strip()
    dl_hm = _parse_hhmm_tuple(deadline_str, (22, 30))

    master_df = normalize_master_df(read_ws_df(SHEET_MASTER, MASTER_COLUMNS))
    req_floors: List[str] = []
    if not master_df.empty:
        seen_f = set()
        for _, mr in master_df.iterrows():
            if not bool(mr.get("조교_일일마감실사")):
                continue
            for fl_c in parse_audit_target_floors(mr.get("실사_대상층")):
                if fl_c in AUDIT_FLOOR_COLUMNS and fl_c not in seen_f:
                    seen_f.add(fl_c)
                    req_floors.append(fl_c)
    if not req_floors:
        req_floors = list(AUDIT_FLOOR_COLUMNS)

    audit_df = read_ws_df(SHEET_AUDIT, AUDIT_COLUMNS)
    y_rows = (
        audit_df[audit_df["실사일자"].astype(str).str.strip() == yesterday_s]
        if (not audit_df.empty and "실사일자" in audit_df.columns)
        else pd.DataFrame()
    )

    on_time_floors: List[str] = []
    late_floors: List[str] = []
    if not y_rows.empty:
        for fl in req_floors:
            fl_sub = y_rows[y_rows["대상층"].astype(str).str.strip() == fl]
            if fl_sub.empty:
                continue
            if any(_parse_hhmm_tuple(str(t), (23, 59)) <= dl_hm for t in fl_sub["실사시각"].tolist()):
                on_time_floors.append(fl)
            else:
                late_floors.append(fl)

    missing_floors = [fl for fl in req_floors if fl not in on_time_floors]
    if not missing_floors:
        return {"ok": True, "sent": False, "reason": f"전일({yesterday_s}) {deadline_str}까지 전 층 제출 완료"}

    missing_label = f"전 층 ({', '.join(missing_floors)})" if (not on_time_floors and not late_floors) else ", ".join(missing_floors)
    late_note = f"\n- {deadline_str} 이후 지연 제출 층: `{', '.join(late_floors)}`" if late_floors else ""
    ontime_note = f"\n- 기한 내 정상 제출 층: `{', '.join(on_time_floors)}`" if on_time_floors else ""

    ok_d, msg_d = send_dooray_message(
        title=f"[미제출 리마인드] {yesterday_s} ({deadline_str} 마감) 일일 마감실사 미입력",
        body=(
            f"전일(`{yesterday_s}`) 마감 기준시각 `{deadline_str}`까지 일일 마감실사가 입력되지 않아 오전 자동 리마인드를 발송합니다.\n"
            f"- **미입력 층 ({deadline_str} 기준):** `{missing_label}`"
            f"{ontime_note}"
            f"{late_note}\n"
            f"- 확인 발송시각: `{now_dt.strftime('%Y-%m-%d %H:%M')} KST`\n"
            "- 조교 및 담당자분께서는 현장 앱(`러셀대치 퀵체크` › 📋 마감실사) 확인 및 누락분 입력을 진행해 주세요."
        ),
        color="#F59E0B",
    )
    if ok_d:
        upsert_config_map_entries({"last_reminder_target_date": yesterday_s, "last_reminder_date": today_s})
    return {"ok": ok_d, "sent": ok_d, "target_date": yesterday_s, "missing_floors": missing_floors, "reason": msg_d}


# -----------------------------------------------------------------------------
# 방문객(1시간 전용) · 강사(무한 전용) 주차 등록 인증 · 중복 차단 · 이력 기록
# -----------------------------------------------------------------------------
def get_parking_portal_auth_cfg() -> Dict[str, str]:
    """
    방문객 키오스크 PIN과 강사 공용 PIN(및 대응 토큰)을 반환합니다.
    우선순위: 어댑터 JSON 설정 > config 시트 > 환경변수 > 기본값(1111 / 7777)
    """
    from app.poonglim_adapter import load_adapter_config

    adapter_cfg = load_adapter_config()
    cfg_map = load_config_map()

    v_pin = (
        str(adapter_cfg.get("visitor_pin") or "").strip()
        or str(cfg_map.get("visitor_parking_pin") or "").strip()
        or os.getenv("VISITOR_PARKING_PIN", "").strip()
        or "1111"
    )
    i_pin = (
        str(adapter_cfg.get("instructor_pin") or "").strip()
        or str(cfg_map.get("instructor_parking_pin") or "").strip()
        or os.getenv("INSTRUCTOR_PARKING_PIN", "").strip()
        or "7777"
    )
    v_tok = hashlib.sha256(f"rsdc_visitor_pk_{v_pin}".encode("utf-8")).hexdigest()[:20]
    i_tok = hashlib.sha256(f"rsdc_instructor_pk_{i_pin}".encode("utf-8")).hexdigest()[:20]
    return {
        "visitor_pin": v_pin,
        "instructor_pin": i_pin,
        "visitor_token": v_tok,
        "instructor_token": i_tok,
    }


def _get_visitor_parking_local_mtime() -> float:
    lp = LOCAL_FILE_MAP.get(SHEET_VISITOR_PARKING_LOG)
    if not lp or not lp.is_file():
        return 0.0
    try:
        return float(lp.stat().st_mtime)
    except Exception:
        return 0.0


def invalidate_visitor_parking_cache() -> None:
    with _VISITOR_PARKING_CACHE_LOCK:
        _VISITOR_PARKING_CACHE["ts"] = 0.0
        _VISITOR_PARKING_CACHE["date"] = ""
        _VISITOR_PARKING_CACHE["local_mtime"] = 0.0
        _VISITOR_PARKING_CACHE["rows"] = None


def _get_visitor_parking_rows_cached(force_refresh: bool = False) -> List[Dict[str, str]]:
    today_s = kst_now().strftime("%Y-%m-%d")
    cur_mtime = _get_visitor_parking_local_mtime()
    if not force_refresh:
        with _VISITOR_PARKING_CACHE_LOCK:
            c_rows = _VISITOR_PARKING_CACHE.get("rows")
            c_ts = float(_VISITOR_PARKING_CACHE.get("ts") or 0.0)
            c_date = str(_VISITOR_PARKING_CACHE.get("date") or "")
            c_mtime = float(_VISITOR_PARKING_CACHE.get("local_mtime") or 0.0)
            if (
                isinstance(c_rows, list)
                and c_date == today_s
                and c_mtime == cur_mtime
                and (time.time() - c_ts < _VISITOR_PARKING_CACHE_TTL_SEC)
            ):
                return [dict(r) for r in c_rows]

    df = read_ws_df(SHEET_VISITOR_PARKING_LOG, VISITOR_PARKING_LOG_COLUMNS)
    loaded_rows: List[Dict[str, str]] = []
    if df is not None and not df.empty:
        for _, r in df.iterrows():
            loaded_rows.append({c: str(r.get(c) or "") for c in VISITOR_PARKING_LOG_COLUMNS})

    new_mtime = _get_visitor_parking_local_mtime()
    with _VISITOR_PARKING_CACHE_LOCK:
        _VISITOR_PARKING_CACHE["ts"] = time.time()
        _VISITOR_PARKING_CACHE["date"] = today_s
        _VISITOR_PARKING_CACHE["local_mtime"] = new_mtime
        _VISITOR_PARKING_CACHE["rows"] = [dict(r) for r in loaded_rows]
    return [dict(r) for r in loaded_rows]


def check_visitor_parking_duplicate_today(
    plate_or_last4: str,
    account_type: str = "방문객",
    target_date: Optional[str] = None,
) -> Tuple[bool, Optional[Dict[str, str]]]:
    """
    당일(KST) 동일 차량번호(전체번호 또는 뒷4자리)에 대해 방문객 1시간 주차가
    이미 정상/대기 등록되었는지 확인합니다 (1일 1회 제한 가드).
    """
    today_s = target_date or kst_now().strftime("%Y-%m-%d")
    norm_in = re.sub(r"\s+", "", str(plate_or_last4 or "").strip())
    digits_in = "".join(re.findall(r"\d", norm_in))
    last4_in = digits_in[-4:] if len(digits_in) >= 4 else digits_in
    if not norm_in and not last4_in:
        return False, None

    rows = _get_visitor_parking_rows_cached()
    if not rows:
        return False, None

    for row in rows:
        r_date = str(row.get("등록일자") or str(row.get("등록일시") or "")[:10]).strip()
        if r_date != today_s:
            continue
        if account_type and str(row.get("계정구분") or "").strip() != account_type:
            continue
        if str(row.get("풍림연동상태") or "").strip() in ("연동실패", "권한차단"):
            continue

        r_plate = re.sub(r"\s+", "", str(row.get("차량번호") or "").strip())
        r_last4 = "".join(re.findall(r"\d", str(row.get("조회번호_뒷4자리") or "")))[-4:]
        if not r_last4 and r_plate:
            r_digits = "".join(re.findall(r"\d", r_plate))
            r_last4 = r_digits[-4:] if len(r_digits) >= 4 else r_digits

        is_full_match = bool(len(norm_in) >= 5 and len(r_plate) >= 5 and norm_in == r_plate)
        is_last4_match = bool(len(last4_in) == 4 and len(r_last4) == 4 and last4_in == r_last4)
        if is_full_match or is_last4_match:
            return True, {col: str(row.get(col) or "") for col in VISITOR_PARKING_LOG_COLUMNS}

    return False, None


def sync_visitor_parking_row_to_gsheet(row_dict: Dict[str, Any]) -> Tuple[bool, str]:
    """방문·강사 주차 등록 1행을 Google Sheets(`방문주차_등록이력`)에만 안전하게 비동기 추가합니다."""
    try:
        bundle = get_google_bundle()
        if not bundle:
            return True, "오프라인(로컬 저장만 수행)"
        sh = bundle["sh"]
        cols = VISITOR_PARKING_LOG_COLUMNS
        try:
            ws = _call_retry(lambda: sh.worksheet(SHEET_VISITOR_PARKING_LOG))
            headers = _call_retry(lambda: ws.row_values(1))
        except Exception:
            ws = _call_retry(lambda: sh.add_worksheet(title=SHEET_VISITOR_PARKING_LOG, rows=500, cols=len(cols) + 2))
            _call_retry(lambda: ws.update([cols], value_input_option="USER_ENTERED"))
            headers = cols
        ordered_cols = headers if headers else cols
        row_vals = [str(row_dict.get(c, "")) for c in ordered_cols]
        _call_retry(lambda: ws.append_row(row_vals, value_input_option="USER_ENTERED"))
        return True, f"Google Sheets({SHEET_VISITOR_PARKING_LOG}) 백그라운드 추가 완료"
    except Exception as exc:
        return False, f"Google Sheets 백그라운드 기록 실패 (로컬 보존됨): {exc}"


def record_visitor_parking_log(
    account_type: str,
    user_name: str,
    plate_last4: str,
    plate: str,
    ticket_type: str,
    sync_status: str,
    note: str = "",
    sync_gsheet: bool = True,
) -> Tuple[bool, str, Dict[str, str]]:
    now_dt = kst_now()
    now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    date_s = now_dt.strftime("%Y-%m-%d")
    lid = f"VPK_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4].upper()}"
    row = {
        "등록ID": lid,
        "등록일시": now_s,
        "등록일자": date_s,
        "계정구분": str(account_type or "").strip(),
        "사용자명": str(user_name or "").strip(),
        "조회번호_뒷4자리": str(plate_last4 or "").strip(),
        "차량번호": re.sub(r"\s+", "", str(plate or "").strip()) or str(plate_last4 or "").strip(),
        "적용권종": str(ticket_type or "").strip(),
        "풍림연동상태": str(sync_status or "").strip(),
        "비고": str(note or "").strip(),
    }
    cols = VISITOR_PARKING_LOG_COLUMNS
    with _VISITOR_PARKING_CACHE_LOCK:
        cur_local = _read_local_df(SHEET_VISITOR_PARKING_LOG, cols)
        new_row_df = pd.DataFrame([{c: row.get(c, "") for c in cols}])
        merged_local = pd.concat([cur_local, new_row_df], ignore_index=True) if not cur_local.empty else new_row_df
        _write_local_df(SHEET_VISITOR_PARKING_LOG, merged_local, cols)
        if isinstance(_VISITOR_PARKING_CACHE.get("rows"), list):
            _VISITOR_PARKING_CACHE["rows"].append(dict(row))
            _VISITOR_PARKING_CACHE["ts"] = time.time()
            _VISITOR_PARKING_CACHE["date"] = date_s
            _VISITOR_PARKING_CACHE["local_mtime"] = _get_visitor_parking_local_mtime()

    if sync_gsheet:
        ok_w, msg_w = sync_visitor_parking_row_to_gsheet(row)
        return ok_w, msg_w, row
    return True, "메모리·로컬 즉시 반영 (Google Sheets 백그라운드 동기화)", row


def get_instructor_parking_logs(user_name: str, limit: int = 10) -> List[Dict[str, str]]:
    clean_u = str(user_name or "").strip()
    if not clean_u:
        return []
    rows = _get_visitor_parking_rows_cached()
    if not rows:
        return []
    sub_rows = [
        r for r in rows
        if str(r.get("계정구분") or "").strip() == "강사" and str(r.get("사용자명") or "").strip() == clean_u
    ]
    if not sub_rows:
        return []
    sub_rows.sort(key=lambda r: str(r.get("등록일시") or ""), reverse=True)
    return [{c: str(r.get(c) or "") for c in VISITOR_PARKING_LOG_COLUMNS} for r in sub_rows[:max(1, int(limit))]]


# -----------------------------------------------------------------------------
# 사이니지 과목별 강사 명단 동기화 (teacher_subject_map_json 단일 원본 공유)
# -----------------------------------------------------------------------------
def _extract_signage_map_from_local_hub() -> Optional[Dict[str, str]]:
    hub_cfg = WORKSPACE_ROOT / "academy_ops_hub" / "data" / "signage_config.json"
    if not hub_cfg.is_file():
        return None
    try:
        raw = json.loads(hub_cfg.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            tm_raw = raw.get("teacher_subject_map_json")
            tm = json.loads(tm_raw) if isinstance(tm_raw, str) else tm_raw
            if isinstance(tm, dict) and tm:
                return {str(k).strip(): str(v).strip() for k, v in tm.items() if str(k).strip()}
    except Exception:
        pass
    return None


def _extract_signage_map_from_gsheet() -> Optional[Dict[str, str]]:
    try:
        bundle = get_google_bundle()
        if not bundle:
            return None
        sh = bundle["sh"]
        ws = _call_retry(lambda: sh.worksheet(SHEET_SIGNAGE_CONFIG))
        vals = _call_retry(lambda: ws.get_all_values())
        if not vals or len(vals) < 2:
            return None
        hdr = [str(h).strip() for h in vals[0]]
        k_idx = hdr.index("설정키") if "설정키" in hdr else 0
        v_idx = hdr.index("설정값") if "설정값" in hdr else 1
        for row in vals[1:]:
            if len(row) > max(k_idx, v_idx) and str(row[k_idx]).strip() == "teacher_subject_map_json":
                tm = json.loads(str(row[v_idx]))
                if isinstance(tm, dict) and tm:
                    return {str(k).strip(): str(v).strip() for k, v in tm.items() if str(k).strip()}
    except Exception:
        pass
    return None


def _extract_signage_map_from_bundled_json() -> Dict[str, str]:
    if not SIGNAGE_INSTRUCTORS_FALLBACK_FILE.is_file():
        return {}
    try:
        raw = json.loads(SIGNAGE_INSTRUCTORS_FALLBACK_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}
    except Exception:
        pass
    return {}


def get_synced_signage_instructors(force_refresh: bool = False) -> Dict[str, Any]:
    """
    사이니지 설정(`사이니지_설정` 시트 / `signage_config.json` / 번들 스냅샷)에서
    과목별 강사 리스트를 동기화해 반환합니다. (5분 캐시)
    """
    now_ts = time.time()
    cached = _SIGNAGE_TEACHER_CACHE.get("payload")
    if not force_refresh and cached is not None and (now_ts - float(_SIGNAGE_TEACHER_CACHE.get("ts") or 0.0) < 300.0):
        return cached

    source = "ops_hub_local"
    teacher_map = _extract_signage_map_from_local_hub()
    if not teacher_map:
        source = "google_sheets"
        teacher_map = _extract_signage_map_from_gsheet()
    if not teacher_map:
        source = "bundled_snapshot"
        teacher_map = _extract_signage_map_from_bundled_json()

    subject_order = ["국어", "수학", "영어", "통합사회", "통합과학", "인문논술", "수리논술", "논술"]
    by_subject: Dict[str, List[str]] = {}
    for t_name, subj in sorted(teacher_map.items(), key=lambda kv: (kv[1], kv[0])):
        s_clean = str(subj or "기타").strip() or "기타"
        by_subject.setdefault(s_clean, []).append(t_name)

    subjects = [s for s in subject_order if s in by_subject] + [
        s for s in sorted(by_subject.keys()) if s not in subject_order
    ]
    ordered_instructors: List[Dict[str, str]] = []
    for subj in subjects:
        for t_name in sorted(by_subject[subj]):
            ordered_instructors.append({"name": t_name, "subject": subj})

    payload = {
        "ok": True,
        "source": source,
        "count": len(teacher_map),
        "teacher_map": teacher_map,
        "subjects": subjects,
        "by_subject": {s: sorted(by_subject[s]) for s in subjects},
        "instructors": ordered_instructors,
    }
    _SIGNAGE_TEACHER_CACHE["ts"] = now_ts
    _SIGNAGE_TEACHER_CACHE["payload"] = payload
    return payload


def _strip_instructor_honorific(name: str) -> str:
    s = re.sub(r"\s+", "", str(name or "").strip())
    s = re.sub(r"(선생님|강사님|강사|T|t)$", "", s)
    return s


def match_signage_instructor_name(raw_name: str) -> Tuple[bool, str, str]:
    """
    입력된 강사명을 사이니지 과목별 강사 리스트와 매칭합니다.
    - '배기은/최우택' 슬래시 표기, '미친국어(이현호)' 괄호 실명, 끝 'T'/'선생님' 변형 모두 지원합니다.
    Returns: (matched, canonical_name, subject)
    """
    clean_in = _strip_instructor_honorific(raw_name)
    if len(clean_in) < 2:
        return False, "", ""

    data = get_synced_signage_instructors()
    t_map: Dict[str, str] = data.get("teacher_map") or {}
    if not t_map:
        return False, "", ""

    # 1. 정확 일치 (공백 제거/호칭 제거 비교)
    for k, subj in t_map.items():
        if _strip_instructor_honorific(k) == clean_in or k.strip() == str(raw_name or "").strip():
            return True, k, subj

    # 2. '/' 병기 또는 '()' 내부 실명 별칭 일치 (예: '배기은/최우택' -> '배기은', '미친국어(이현호)' -> '이현호')
    for k, subj in t_map.items():
        aliases = set()
        m_par = re.match(r"^([^()]+)\(([^()]+)\)$", k.strip())
        if m_par:
            aliases.add(_strip_instructor_honorific(m_par.group(1)))
            aliases.add(_strip_instructor_honorific(m_par.group(2)))
        for part in re.split(r"[/&·,]", k):
            c_part = _strip_instructor_honorific(part)
            if len(c_part) >= 2:
                aliases.add(c_part)
        if clean_in in aliases:
            return True, k, subj

    return False, "", ""


# -----------------------------------------------------------------------------
# 강의실 배정표(사이니지 디스플레이_공개) 당일 수업 · 강의실 조회 동기화
# -----------------------------------------------------------------------------
def _match_schedule_date(raw_date: str, target_dt: datetime) -> bool:
    """
    Code.gs::isSheetDateMatchingTarget_와 동일한 규칙으로 날짜 문자열을 매칭합니다.
    지원 형식: '12/17(목)', '12/17', '2026-12-17', '12/15~12/20' 범위.
    """
    raw = str(raw_date or "").strip()
    if not raw:
        return False
    m_tgt = target_dt.month
    d_tgt = target_dt.day

    range_parts = re.split(r"~|\s+-\s+", raw)
    if len(range_parts) == 2:
        ma = re.search(r"(?:\d{4}[/-])?(\d{1,2})[/-](\d{1,2})", range_parts[0])
        mb = re.search(r"(?:\d{4}[/-])?(\d{1,2})[/-](\d{1,2})", range_parts[1])
        if ma and mb:
            target_key = m_tgt * 100 + d_tgt
            start_key = int(ma.group(1)) * 100 + int(ma.group(2))
            end_key = int(mb.group(1)) * 100 + int(mb.group(2))
            if start_key <= end_key:
                return start_key <= target_key <= end_key
            return target_key >= start_key or target_key <= end_key

    m1 = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})\s*(?:\([월화수목금토일]\))?\s*$", raw)
    if m1:
        return int(m1.group(1)) == m_tgt and int(m1.group(2)) == d_tgt

    m2 = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", raw)
    if m2:
        return int(m2.group(2)) == m_tgt and int(m2.group(3)) == d_tgt

    m3 = re.search(r"(\d{1,2})[/-](\d{1,2})", raw)
    if m3:
        return int(m3.group(1)) == m_tgt and int(m3.group(2)) == d_tgt

    return False


def _infer_floor_from_room(floor: str, room: str) -> str:
    fl = str(floor or "").strip()
    rm = str(room or "").strip()
    if fl:
        return fl
    if "별관" in rm:
        return "별관"
    m = re.search(r"(\d{3})", rm)
    if m:
        return f"{m.group(1)[0]}층"
    return ""


def _normalize_room_label(floor: str, room: str) -> str:
    rm = re.sub(r"\s+", " ", str(room or "").strip())
    fl = _infer_floor_from_room(floor, rm)
    if not rm:
        return fl
    if "별관" in fl or "별관" in rm:
        num = re.search(r"(\d{3})", rm)
        return f"별관 {num.group(1)}호" if num else (rm if "호" in rm else f"별관 {rm}")
    m_num = re.fullmatch(r"(\d{3})\s*호?", rm)
    if m_num:
        return f"{m_num.group(1)}호"
    return rm


def _parse_lesson_minutes(lesson_time: str) -> Tuple[Optional[int], Optional[int]]:
    txt = str(lesson_time or "").strip()
    if not txt:
        return None, None
    m_rng = re.search(r"(\d{1,2}):(\d{2})\s*[-~]\s*(\d{1,2}):(\d{2})", txt)
    if m_rng:
        st_m = int(m_rng.group(1)) * 60 + int(m_rng.group(2))
        en_m = int(m_rng.group(3)) * 60 + int(m_rng.group(4))
        return st_m, en_m
    m_one = re.search(r"(\d{1,2}):(\d{2})", txt)
    if m_one:
        st_m = int(m_one.group(1)) * 60 + int(m_one.group(2))
        return st_m, None
    return None, None


def _compute_class_status(lesson_time: str, target_date_str: str, now_dt: datetime) -> str:
    today_str = now_dt.strftime("%Y-%m-%d")
    if target_date_str != today_str:
        return "scheduled"
    st_m, en_m = _parse_lesson_minutes(lesson_time)
    if st_m is None:
        return "scheduled"
    cur_m = now_dt.hour * 60 + now_dt.minute
    eff_en = en_m if en_m is not None else (st_m + 180)
    if st_m <= cur_m <= eff_en:
        return "live"
    if cur_m < st_m:
        return "upcoming"
    return "ended"


def _normalize_schedule_row(raw: Dict[str, Any]) -> Dict[str, str]:
    raw_date = str(raw.get("날짜") or "").strip()
    slot = str(raw.get("시간대구분") or raw.get("시간대") or "").strip()
    room_raw = str(raw.get("강의실") or "").strip()
    floor = _infer_floor_from_room(str(raw.get("층") or "").strip(), room_raw)
    room_std = _normalize_room_label(floor, room_raw)
    subj = str(raw.get("과목") or raw.get("강좌명") or "").strip()
    teacher = str(raw.get("선생님") or raw.get("강사명") or "").strip()
    lesson_time = str(raw.get("수업시간") or raw.get("시간") or "").strip()
    note = str(raw.get("비고") or "").strip()
    if not slot and lesson_time:
        st_m, _ = _parse_lesson_minutes(lesson_time)
        if st_m is not None:
            slot = "저녁" if st_m >= 1020 else ("오후" if st_m >= 660 else "오전")
    return {
        "날짜": raw_date,
        "시간대구분": slot,
        "층": floor,
        "강의실": room_raw,
        "강의실_표준": room_std,
        "과목": subj,
        "선생님": teacher,
        "수업시간": lesson_time,
        "비고": note,
    }


def load_signage_schedule_rows(force_refresh: bool = False, max_cache_age_sec: Optional[float] = None) -> Tuple[List[Dict[str, str]], str, str]:
    """
    1순위: 사이니지 GAS 웹앱(`?mode=bundle`) 실시간 전체 rows 조회
    2순위: 로컬 `academy_ops_hub/data/signage/signage_state.json` 폴백
    """
    now_ts = time.time()
    cached_rows = _SIGNAGE_SCHEDULE_CACHE.get("rows")
    if not force_refresh and cached_rows:
        age_sec = now_ts - float(_SIGNAGE_SCHEDULE_CACHE.get("ts") or 0.0)
        if max_cache_age_sec is not None:
            if age_sec < float(max_cache_age_sec):
                return list(cached_rows), str(_SIGNAGE_SCHEDULE_CACHE.get("source") or ""), str(_SIGNAGE_SCHEDULE_CACHE.get("fetched_at") or "")
        elif (now_ts - float(_SIGNAGE_SCHEDULE_CACHE.get("ts") or 0.0) < 30.0):
            return list(cached_rows), str(_SIGNAGE_SCHEDULE_CACHE.get("source") or ""), str(_SIGNAGE_SCHEDULE_CACHE.get("fetched_at") or "")

    rows_norm: List[Dict[str, str]] = []
    source = ""

    if SIGNAGE_GAS_EXEC_URL:
        try:
            resp = requests.get(SIGNAGE_GAS_EXEC_URL, params={"mode": "bundle"}, timeout=12)
            if resp.status_code == 200:
                payload = resp.json()
                raw_list = (payload or {}).get("rows") or []
                if isinstance(raw_list, list) and raw_list:
                    rows_norm = [_normalize_schedule_row(r) for r in raw_list if isinstance(r, dict)]
                    source = "signage_gas_live"
        except Exception:
            rows_norm = []

    if not rows_norm:
        local_sig = WORKSPACE_ROOT / "academy_ops_hub" / "data" / "signage" / "signage_state.json"
        if local_sig.is_file():
            try:
                raw_json = json.loads(local_sig.read_text(encoding="utf-8"))
                disp = (raw_json or {}).get("display_rows") or []
                if isinstance(disp, list):
                    rows_norm = [_normalize_schedule_row(r) for r in disp if isinstance(r, dict)]
                    source = "ops_hub_local_signage"
            except Exception:
                pass

    fetched_at = get_kst_now()
    if rows_norm:
        _SIGNAGE_SCHEDULE_CACHE["ts"] = now_ts
        _SIGNAGE_SCHEDULE_CACHE["rows"] = rows_norm
        _SIGNAGE_SCHEDULE_CACHE["source"] = source
        _SIGNAGE_SCHEDULE_CACHE["fetched_at"] = fetched_at

    return rows_norm, (source or "unavailable"), fetched_at


_PORTRAITS_SHEET_LOCK = threading.Lock()
_PORTRAITS_SHEET_CACHE: Dict[str, Any] = {"ts": 0.0, "mtime": None, "payload": None}


def _norm_teacher_key_parking(name: Any) -> str:
    s = re.sub(r"\s+", "", str(name or "").strip())
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"(선생님|강사님|강사|T|t)$", "", s)
    return s.lower()


def _is_valid_instructor_schedule_row(row: Dict[str, Any]) -> bool:
    teacher = str(row.get("선생님") or row.get("강사명") or "").strip()
    note = str(row.get("비고") or "").strip()
    badge = str(row.get("배지") or "").strip()
    subject = str(row.get("과목") or row.get("강좌명") or "").strip()
    if not teacher:
        return False
    if "휴강" in badge or "휴강" in teacher or "휴강" in note or "노출제외" in badge:
        return False
    if "설명회" in teacher or "설명회" in note or "설명회" in subject:
        return False
    if "고사장" in note or "고사장" in teacher:
        return False
    if "대기" in note and "강의실" in teacher:
        return False
    return True


def _build_regular_parking_owner_map() -> Tuple[Dict[str, Dict[str, str]], set]:
    """정기주차 69대 마스터(강사/공란 구분)와 전체 배정표 정규단과 강사 키셋을 반환합니다."""
    pk_map: Dict[str, Dict[str, str]] = {}
    try:
        pk_df = read_ws_df(SHEET_PARKING_MASTER, PARKING_MASTER_COLUMNS)
        if pk_df is not None and not pk_df.empty:
            for _, r in pk_df.iterrows():
                cat = str(r.get("구분") or "").strip()
                if cat and cat != "강사":
                    continue
                owner = str(r.get("차주명") or "").strip()
                k = _norm_teacher_key_parking(owner)
                if k:
                    pk_map.setdefault(k, {
                        "슬롯번호": str(r.get("슬롯번호") or "").strip(),
                        "차주명": owner,
                        "차량번호": _norm_plate(r.get("차량번호")),
                    })
    except Exception:
        pass

    reg_teachers: set = set()
    try:
        all_rows, _, _ = load_signage_schedule_rows(force_refresh=False)
        for r in all_rows:
            if not _is_valid_instructor_schedule_row(r):
                continue
            if "특강" in str(r.get("비고") or "").strip():
                continue
            raw_t = str(r.get("선생님") or "").strip()
            tk = _norm_teacher_key_parking(raw_t)
            if tk:
                reg_teachers.add(tk)
            for tok in re.split(r"[,·/+&\s]+", raw_t):
                sub_k = _norm_teacher_key_parking(tok)
                if sub_k and len(sub_k) >= 2:
                    reg_teachers.add(sub_k)
    except Exception:
        pass
    return pk_map, reg_teachers


def _match_teacher_in_map(teacher_name: str, lookup: Dict[str, Any]) -> Optional[Any]:
    if not lookup:
        return None
    tk = _norm_teacher_key_parking(teacher_name)
    if tk and tk in lookup:
        return lookup[tk]
    for tok in re.split(r"[,·/+&\s]+", str(teacher_name or "")):
        sk = _norm_teacher_key_parking(tok)
        if sk and len(sk) >= 2 and sk in lookup:
            return lookup[sk]
    return None


def _teacher_has_regular_class(teacher_name: str, reg_teachers: set) -> bool:
    if not reg_teachers:
        return False
    tk = _norm_teacher_key_parking(teacher_name)
    if tk and tk in reg_teachers:
        return True
    for tok in re.split(r"[,·/+&\s]+", str(teacher_name or "")):
        sk = _norm_teacher_key_parking(tok)
        if sk and len(sk) >= 2 and sk in reg_teachers:
            return True
    return False


def register_special_teacher_plate(
    teacher_name: str,
    plate: str,
    subject: str = "",
    special_tag: str = "특강",
    actor_name: str = "QuickCheck",
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    순수 특강 강사 또는 정기주차 슬롯 부족으로 대기 중인 미등록 정규강사의 차량번호를
    `특강강사_차량마스터`에 등록·갱신합니다.
    이미 정기주차(69대)에 등록된 강사는 중복 발급 방지를 위해 차단합니다.
    """
    clean_t = re.sub(r"\s+", " ", str(teacher_name or "").strip())
    norm_p = _norm_plate(plate)
    digits = re.findall(r"\d", norm_p)
    last4 = "".join(digits[-4:]) if len(digits) >= 4 else "".join(digits)
    if len(_norm_teacher_key_parking(clean_t)) < 2:
        return False, "강사명을 2자 이상 정확히 입력하세요.", {}
    if len(last4) < 4:
        return False, "차량번호(숫자 4자리 이상 포함, 예: 12가3456)를 정확히 입력하세요.", {}

    pk_map, reg_teachers = _build_regular_parking_owner_map()
    reg_hit = _match_teacher_in_map(clean_t, pk_map)
    if reg_hit:
        return (
            False,
            f"'{clean_t}' 강사는 정기주차(슬롯 {reg_hit.get('슬롯번호', '-')}) 등록 강사이므로 자동 무한할인권 대상이 아닙니다.",
            {},
        )
    has_reg_cls = _teacher_has_regular_class(clean_t, reg_teachers)
    inferred_tag = (
        ("정규+특강(슬롯대기)" if "특강" in str(special_tag or "") else "정규(슬롯대기)")
        if has_reg_cls
        else (special_tag.strip() or "특강")
    )
    note_tag = (
        f"QuickCheck 입력({actor_name}) · 슬롯부족 대체무한"
        if has_reg_cls
        else f"QuickCheck 입력({actor_name})"
    )

    sp_df = read_ws_df(SHEET_SPEC_TEACHERS, SPEC_TEACHER_COLUMNS)
    rows = sp_df.fillna("").to_dict(orient="records") if (sp_df is not None and not sp_df.empty) else []
    target_key = _norm_teacher_key_parking(clean_t)
    now_s = get_kst_now()
    updated = False
    for row in rows:
        if _norm_teacher_key_parking(row.get("강사명")) == target_key:
            row["차량번호"] = norm_p
            row["뒷4자리"] = last4
            row["활성여부"] = "Y"
            if subject and not str(row.get("과목") or "").strip():
                row["과목"] = subject.strip()
            if not str(row.get("특강구분") or "").strip() or has_reg_cls:
                row["특강구분"] = inferred_tag
            row["비고"] = note_tag
            row["수정일시"] = now_s
            updated = True
            break
    if not updated:
        rows.append({
            "강사명": clean_t,
            "과목": subject.strip(),
            "특강구분": inferred_tag,
            "차량번호": norm_p,
            "뒷4자리": last4,
            "활성여부": "Y",
            "비고": note_tag,
            "수정일시": now_s,
        })

    new_df = pd.DataFrame(rows, columns=SPEC_TEACHER_COLUMNS)
    ok_w, msg_w = overwrite_ws_df(SHEET_SPEC_TEACHERS, new_df, SPEC_TEACHER_COLUMNS)
    if not ok_w:
        return False, f"특강강사 차량마스터 저장 실패: {msg_w}", {}
    return True, f"{clean_t} 강사 차량번호 등록 완료 ({mask_plate_number(norm_p)})", {
        "teacher": clean_t,
        "masked_plate": mask_plate_number(norm_p),
        "last4": last4,
        "sync_msg": msg_w,
    }


def load_signage_portraits_bundle(portraits_json_path: Path, force_refresh: bool = False) -> Dict[str, Any]:
    """
    로컬 `signage_portraits.json`을 베이스로 읽고, Google Sheets `사이니지_강사사진`
    신규/갱신 썸네일을 병합해 Render 재배포 없이도 최신 강사 사진이 노출되게 합니다.
    """
    base_mtime = portraits_json_path.stat().st_mtime if portraits_json_path.is_file() else None
    now_mono = time.time()
    with _PORTRAITS_SHEET_LOCK:
        cached = _PORTRAITS_SHEET_CACHE.get("payload")
        if (
            not force_refresh
            and cached is not None
            and _PORTRAITS_SHEET_CACHE.get("mtime") == base_mtime
            and (now_mono - float(_PORTRAITS_SHEET_CACHE.get("ts") or 0.0) < 300.0)
        ):
            return dict(cached)

    portraits: Dict[str, str] = {}
    aliases: Dict[str, str] = {}
    group_names: List[str] = []
    if portraits_json_path.is_file():
        try:
            raw = json.loads(portraits_json_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                portraits = dict(raw.get("portraits") or {})
                aliases = dict(raw.get("aliases") or {})
                group_names = list(raw.get("group_names") or [])
        except Exception:
            pass

    group_set = set(group_names)
    try:
        df_s = read_ws_df(SHEET_SIGNAGE_PORTRAITS, SIGNAGE_PORTRAITS_COLUMNS)
        if df_s is not None and not df_s.empty:
            for _, row in df_s.iterrows():
                nm = str(row.get("강사명") or "").strip()
                uri = str(row.get("data_uri") or "").strip()
                is_grp = str(row.get("is_group") or "").strip().upper() in ("Y", "TRUE", "1")
                if nm and uri.startswith("data:image/"):
                    portraits[nm] = uri
                    if is_grp:
                        group_set.add(nm)
    except Exception:
        pass

    payload = {
        "count": len(portraits),
        "portraits": portraits,
        "aliases": aliases,
        "group_names": sorted(group_set),
    }
    with _PORTRAITS_SHEET_LOCK:
        _PORTRAITS_SHEET_CACHE["ts"] = now_mono
        _PORTRAITS_SHEET_CACHE["mtime"] = base_mtime
        _PORTRAITS_SHEET_CACHE["payload"] = payload
    return dict(payload)


DEFAULT_SETUP_RULE_LINES: List[str] = [
    "*기본 세팅값 : 빔/노트북 (리모컨+포인터+충전기는 세트입니다), 생수 2병, 지우개, 분필 3세트(흰5/빨3/노3/파3)",
    "*기본 세팅값에서 강사별 개인적으로 들고오시는건 제외하고 세팅 / 단, 개인 노트북의 경우 노트북을 제외한 나머지는 전부 세팅필요",
]

_SETUP_TEACHER_ALIASES: Dict[str, str] = {
    "미친국어": "이현호",
    "미친국어(이현호)": "이현호",
    "이현호(미친국어)": "이현호",
    "현자의돌": "현돌(임수민)",
    "현자의돌(임수민)": "현돌(임수민)",
    "현돌": "현돌(임수민)",
    "임수민": "현돌(임수민)",
    "또선생": "또선생",
    "또선생(송지현)": "또선생",
    "송지현": "또선생",
    "이진리": "이지원",
    "이진리(이지원)": "이지원",
    "이지원": "이지원",
    "nextus": "nextus",
}


def _norm_setup_teacher_key(name: Any) -> str:
    s = re.sub(r"\s+", "", str(name or "").strip()).lower()
    s = re.sub(r"(선생님|강사님|강사|t)$", "", s)
    if s in _SETUP_TEACHER_ALIASES:
        return _SETUP_TEACHER_ALIASES[s]
    s_no_paren = re.sub(r"\([^)]*\)", "", s)
    return _SETUP_TEACHER_ALIASES.get(s, _SETUP_TEACHER_ALIASES.get(s_no_paren, s))


def _parse_teacher_setup_sheet_matrix(values: List[List[Any]]) -> Dict[str, Any]:
    base_rules: List[str] = []
    if len(values) >= 3 and values[2] and str(values[2][0] or "").strip():
        base_rules = [ln.strip() for ln in str(values[2][0]).splitlines() if ln.strip()]
    if not base_rules:
        base_rules = list(DEFAULT_SETUP_RULE_LINES)

    now_s = get_kst_now()
    records: List[Dict[str, str]] = []
    for c_subj, c_name, c_note in ((0, 1, 2), (4, 5, 6)):
        parent_subj = ""
        cur_subj = ""
        for r_idx, row in enumerate(values):
            if r_idx < 3:
                continue
            s_raw = str(row[c_subj] if len(row) > c_subj else "").strip()
            name = str(row[c_name] if len(row) > c_name else "").strip()
            note = str(row[c_note] if len(row) > c_note else "").strip()
            if s_raw:
                if "고1" in s_raw or "고2" in s_raw:
                    cur_subj = f"{parent_subj}({s_raw})" if parent_subj else s_raw
                else:
                    parent_subj = s_raw
                    cur_subj = s_raw
            if not name:
                continue
            records.append(
                {
                    "과목": cur_subj or parent_subj or "기타",
                    "강사명": name,
                    "특이사항": note,
                    "갱신일시": now_s,
                }
            )
    return {
        "source_sheet_id": TEACHER_SETUP_SOURCE_SHEET_ID,
        "base_rule_lines": base_rules,
        "synced_at": now_s,
        "records": records,
    }


def _load_bundled_setup_notes() -> Dict[str, Any]:
    if TEACHER_SETUP_FALLBACK_FILE.is_file():
        try:
            raw = json.loads(TEACHER_SETUP_FALLBACK_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("records"), list):
                return raw
        except Exception:
            pass
    return {
        "source_sheet_id": TEACHER_SETUP_SOURCE_SHEET_ID,
        "base_rule_lines": list(DEFAULT_SETUP_RULE_LINES),
        "synced_at": "",
        "records": [],
    }


def load_teacher_setup_notes(force_refresh: bool = False) -> Dict[str, Any]:
    """
    강사별 세팅 특이사항을 로드합니다.
    1) 원본 구글 시트(1demjrwtCHpj29ByFeDcmrqY15UPtPKPh1P_wNrxjCAY) 실시간 조회 (공유 허용 시)
    2) 러셀대치_통합DB › 강사_수업세팅특이사항 시트/로컬 캐시
    3) 번들 JSON 폴백(app/data/teacher_setup_notes.json)
    """
    now_ts = time.time()
    with _SETUP_NOTES_LOCK:
        cached = _SETUP_NOTES_CACHE.get("payload")
        if not force_refresh and cached and (now_ts - float(_SETUP_NOTES_CACHE.get("ts") or 0.0) < 180.0):
            return dict(cached)

    bundled = _load_bundled_setup_notes()
    base_rules = list(bundled.get("base_rule_lines") or DEFAULT_SETUP_RULE_LINES)
    records: List[Dict[str, str]] = []
    source = "bundled_json"
    synced_at = str(bundled.get("synced_at") or "")

    # 1) 원본 시트 직접 조회 시도 (서비스 계정 뷰어 공유 시 실시간 반영)
    bundle = get_google_bundle()
    if bundle and bundle.get("gc") is not None and TEACHER_SETUP_SOURCE_SHEET_ID:
        try:
            src_sh = bundle["gc"].open_by_key(TEACHER_SETUP_SOURCE_SHEET_ID)
            src_ws = src_sh.get_worksheet(0)
            vals = src_ws.get_all_values()
            parsed = _parse_teacher_setup_sheet_matrix(vals)
            if parsed.get("records"):
                records = parsed["records"]
                base_rules = parsed["base_rule_lines"]
                synced_at = parsed["synced_at"]
                source = "source_gsheet_live"
                try:
                    overwrite_ws_df(
                        SHEET_TEACHER_SETUP_NOTES,
                        pd.DataFrame(records),
                        TEACHER_SETUP_COLUMNS,
                    )
                except Exception:
                    pass
        except Exception:
            records = []

    # 2) 러셀대치_통합DB › 강사_수업세팅특이사항 시트/로컬 조회
    if not records:
        try:
            df_s = read_ws_df(SHEET_TEACHER_SETUP_NOTES, TEACHER_SETUP_COLUMNS)
            if df_s is not None and not df_s.empty:
                recs_s: List[Dict[str, str]] = []
                for _, r in df_s.iterrows():
                    nm = str(r.get("강사명") or "").strip()
                    if not nm:
                        continue
                    recs_s.append(
                        {
                            "과목": str(r.get("과목") or "").strip(),
                            "강사명": nm,
                            "특이사항": str(r.get("특이사항") or "").strip(),
                            "갱신일시": str(r.get("갱신일시") or "").strip(),
                        }
                    )
                if recs_s:
                    records = recs_s
                    synced_at = str(recs_s[0].get("갱신일시") or synced_at)
                    source = "ops_db_sheet"
        except Exception:
            records = []

    # 3) 번들 JSON 폴백
    if not records:
        records = [dict(r) for r in (bundled.get("records") or []) if isinstance(r, dict)]
        source = "bundled_json"

    payload = {
        "source": source,
        "source_sheet_id": TEACHER_SETUP_SOURCE_SHEET_ID,
        "base_rule_lines": base_rules,
        "synced_at": synced_at,
        "records": records,
    }
    with _SETUP_NOTES_LOCK:
        _SETUP_NOTES_CACHE["ts"] = now_ts
        _SETUP_NOTES_CACHE["payload"] = payload
    return dict(payload)


def _split_setup_items(raw_note: str) -> List[str]:
    """특이사항 문자열을 괄호 내부 쉼표는 보존하며 조교용 체크리스트 항목 단위로 분리합니다."""
    text = str(raw_note or "").strip()
    if not text or text == "-":
        return []
    items: List[str] = []
    for line in text.splitlines():
        ln = re.sub(r"^[●•\-\*]\s*", "", line.strip()).strip()
        if not ln or ln == "-":
            continue
        buf: List[str] = []
        depth = 0
        for ch in ln:
            if ch in "(（[":
                depth += 1
            elif ch in ")）]" and depth > 0:
                depth -= 1
            if ch == "," and depth == 0:
                seg = "".join(buf).strip()
                if seg:
                    items.append(seg)
                buf = []
            else:
                buf.append(ch)
        tail = "".join(buf).strip()
        if tail:
            items.append(tail)
    return items


def _resolve_teacher_setup_entries(
    teacher_name: str,
    subject: str,
    records: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    t_clean = str(teacher_name or "").strip()
    if not t_clean or not records:
        return []
    subj_clean = re.sub(r"\s+", "", str(subject or "").strip())

    def _find_by_token(tok: str) -> List[Dict[str, str]]:
        tk = _norm_setup_teacher_key(tok)
        tk_noparen = re.sub(r"\([^)]*\)", "", tk)
        exact_hits = [r for r in records if _norm_setup_teacher_key(r.get("강사명")) == tk]
        if not exact_hits and tk_noparen and tk_noparen != tk:
            exact_hits = [r for r in records if _norm_setup_teacher_key(r.get("강사명")) == tk_noparen]
        if len(exact_hits) <= 1 or not subj_clean:
            return exact_hits
        subj_filtered = [
            r for r in exact_hits
            if (
                ("논술" in subj_clean and "논술" in str(r.get("과목") or ""))
                or ("국어" in subj_clean and "국어" in str(r.get("과목") or ""))
                or ("수학" in subj_clean and "수학" in str(r.get("과목") or ""))
                or ("영어" in subj_clean and "영어" in str(r.get("과목") or ""))
            )
        ]
        return subj_filtered or exact_hits[:1]

    parts = [p.strip() for p in re.split(r"[·,/&]", t_clean) if p.strip()]
    if len(parts) > 1:
        team_hits = _find_by_token(t_clean)
        if not team_hits:
            slash_joined = "/".join(parts)
            dot_joined = "·".join(parts)
            team_hits = _find_by_token(slash_joined) or _find_by_token(dot_joined)
        if team_hits:
            return team_hits
        merged: List[Dict[str, str]] = []
        seen_names: set = set()
        for p in parts:
            for h in _find_by_token(p):
                if h.get("강사명") not in seen_names:
                    seen_names.add(h.get("강사명"))
                    merged.append(h)
        return merged
    return _find_by_token(t_clean)


def build_teacher_setup_guide(
    teacher_name: str,
    subject: str,
    setup_bundle: Dict[str, Any],
) -> Dict[str, Any]:
    records = list((setup_bundle or {}).get("records") or [])
    matched_entries = _resolve_teacher_setup_entries(teacher_name, subject, records)

    if len(matched_entries) > 1:
        raw_note = "\n".join(
            f"[{e.get('강사명')}] {str(e.get('특이사항') or '-').strip()}" for e in matched_entries
        )
    elif len(matched_entries) == 1:
        raw_note = str(matched_entries[0].get("특이사항") or "").strip()
    else:
        raw_note = ""

    is_registered_in_sheet = bool(matched_entries)
    has_special = bool(raw_note and raw_note != "-")
    note_compact = re.sub(r"\s+", "", raw_note)

    # 1) 기본 세팅 4종 자동 제외/변형 규칙 적용
    no_beam_laptop = ("빔/노트북세팅x" in note_compact.lower()) or ("빔세팅x" in note_compact.lower())
    own_laptop = ("개인노트북" in note_compact)
    custom_laptop = any(k in note_compact for k in ("레노버", "한글되는", "와이파이되는", "빔/노트북세팅", "빔세팅"))

    if no_beam_laptop:
        beam_item = {
            "id": "base_beam",
            "label": "빔 · 노트북 세트 (리모컨+포인터+충전기)",
            "excluded": True,
            "status_note": "기본 세팅 제외 (요청 시에만 세팅)",
        }
    elif own_laptop:
        beam_item = {
            "id": "base_beam",
            "label": "빔 · 리모컨 · 포인터 · 충전기 세팅 (개인 노트북 제외)",
            "excluded": False,
            "status_note": "개인 노트북 지참 → 노트북 제외 나머지 세트 전부 세팅 필수",
        }
    elif custom_laptop:
        beam_item = {
            "id": "base_beam",
            "label": "빔 · 지정 노트북 세트 (레노버/한글/Wi-Fi 확인)",
            "excluded": False,
            "status_note": "특수/전용 노트북 조건 특이사항 확인",
        }
    else:
        beam_item = {
            "id": "base_beam",
            "label": "빔 · 노트북 (리모컨+포인터+충전기 세트)",
            "excluded": False,
            "status_note": "기본 세팅",
        }

    # 생수
    if "생수5병" in note_compact:
        water_lbl, water_note = "생수 5병", "기본 2병 → 5병으로 증량"
    elif "물3병" in note_compact:
        water_lbl, water_note = "생수 3병", "기본 2병 → 3병으로 증량"
    elif "미지근한물" in note_compact:
        water_lbl, water_note = "미지근한 생수 2병", "냉장 물 대신 미지근한 물 세팅"
    else:
        water_lbl, water_note = "생수 2병", "기본 세팅"

    # 분필
    if "개인분필" in note_compact:
        chalk_item = {
            "id": "base_chalk",
            "label": "분필 3세트 (흰5/빨3/노3/파3)",
            "excluded": True,
            "status_note": "세팅 제외 (개인 분필 지참)",
        }
    elif "흰색분필만" in note_compact:
        chalk_item = {
            "id": "base_chalk",
            "label": "흰색 분필만 세팅",
            "excluded": False,
            "status_note": "빨강·노랑·파랑 제외, 흰색만 세팅",
        }
    elif "빨간분필세팅x" in note_compact.lower():
        chalk_item = {
            "id": "base_chalk",
            "label": "분필 세팅 (빨간색 제외, 나머지 각 5개)",
            "excluded": False,
            "status_note": "빨간 분필 X · 흰/노/파 5개씩",
        }
    elif "흰/노분필한세트만" in note_compact:
        chalk_item = {
            "id": "base_chalk",
            "label": "흰색 · 노랑 분필 1세트만 세팅",
            "excluded": False,
            "status_note": "흰/노 한 세트만",
        }
    else:
        chalk_item = {
            "id": "base_chalk",
            "label": "분필 3세트 (흰5/빨3/노3/파3)",
            "excluded": False,
            "status_note": "기본 세팅",
        }

    # 지우개
    if "물지x" in note_compact.lower():
        eraser_lbl, eraser_note = "일반 지우개 세팅 (물지 제외)", "물지우개 X"
    elif any(k in note_compact for k in ("지우개", "패드", "뚱지", "물지")):
        eraser_lbl, eraser_note = "칠판 지우개 · 패드 (수량 특이사항 확인)", "여분/뚱지·물지 조건 반영"
    else:
        eraser_lbl, eraser_note = "칠판 지우개 (기본)", "기본 세팅"

    base_items = [
        beam_item,
        {"id": "base_water", "label": water_lbl, "excluded": False, "status_note": water_note},
        {"id": "base_eraser", "label": eraser_lbl, "excluded": False, "status_note": eraser_note},
        chalk_item,
    ]

    # 2) 특이사항 개별 항목 분리
    special_items: List[Dict[str, str]] = []
    if len(matched_entries) > 1:
        for e in matched_entries:
            prefix = str(e.get("강사명") or "").strip()
            for idx, it_txt in enumerate(_split_setup_items(e.get("특이사항", ""))):
                special_items.append({"id": f"sp_{prefix}_{idx}", "label": f"[{prefix}] {it_txt}"})
    else:
        for idx, it_txt in enumerate(_split_setup_items(raw_note)):
            special_items.append({"id": f"sp_{idx}", "label": it_txt})

    # 3) 요약 배지 추출 (모바일 카드 스캔용)
    badges: List[Dict[str, str]] = []
    if no_beam_laptop:
        badges.append({"tone": "slate", "text": "🚫 빔·노트북X"})
    elif own_laptop:
        badges.append({"tone": "blue", "text": "💻 개인노트북(나머지세팅)"})
    elif "레노버1번" in note_compact:
        badges.append({"tone": "violet", "text": "🖥️ 전용 레노버1번"})
    elif "레노버2번" in note_compact:
        badges.append({"tone": "violet", "text": "🖥️ 전용 레노버2번"})
    elif "한글되는" in note_compact or "와이파이되는" in note_compact:
        badges.append({"tone": "violet", "text": "🖥️ 노트북조건(한글/Wi-Fi)"})

    if "개인분필" in note_compact:
        badges.append({"tone": "slate", "text": "🖊️ 개인분필(분필제외)"})
    elif "흰색분필만" in note_compact or "빨간분필" in note_compact or "흰/노분필" in note_compact:
        badges.append({"tone": "amber", "text": "🖍️ 분필조건"})

    if any(k in note_compact for k in ("개인마이크", "무선마이크", "마이크볼륨", "마이크헤드", "오디오선")):
        badges.append({"tone": "teal", "text": "🎤 마이크·오디오"})
    if "멀티탭" in note_compact:
        badges.append({"tone": "amber", "text": "🔌 멀티탭"})
    if "삼각대" in note_compact:
        badges.append({"tone": "amber", "text": "🔭 삼각대"})
    if "젠더" in note_compact or "hdmi" in note_compact.lower():
        badges.append({"tone": "amber", "text": "🔗 HDMI/C타입젠더"})
    needs_hvac_ac = ("에어컨" in note_compact) or ("21도" in note_compact)
    if needs_hvac_ac:
        badges.append({"tone": "sky", "text": "❄️ 에어컨 가동/온도확인"})
    if "디밍" in note_compact:
        badges.append({"tone": "violet", "text": "💡 디밍OFF"})
    if any(k in note_compact for k in ("출석부", "연구실", "교무실", "패킹", "대봉투", "비치")):
        badges.append({"tone": "orange", "text": "📋 출석부·자료전달"})
    if any(k in note_compact for k in ("쉬시", "쉬는시간", "칠판")):
        badges.append({"tone": "orange", "text": "🧽 쉬는시간 판서지우기확인"})

    if not has_special:
        display_note = "기본 세팅값 진행 (빔/노트북 세트 · 생수2 · 지우개 · 분필3세트)"
        if not is_registered_in_sheet:
            badges.append({"tone": "slate", "text": "기본 세팅(시트 미등록)"})
        else:
            badges.append({"tone": "green", "text": "기본 세팅만"})
    else:
        display_note = raw_note

    return {
        "matched": is_registered_in_sheet,
        "has_special": has_special,
        "raw_note": raw_note,
        "display_note": display_note,
        "summary_badges": badges[:6],
        "base_items": base_items,
        "special_items": special_items,
        "needs_hvac_ac": needs_hvac_ac,
    }


def _make_class_setup_id(target_date_iso: str, room: str, class_time: str, teacher_name: str) -> str:
    d_tok = re.sub(r"[^0-9]", "", str(target_date_iso or ""))[:8]
    r_tok = re.sub(r"\s+", "", str(room or ""))
    t_tok = re.sub(r"\s+", "", str(class_time or ""))
    n_tok = _norm_setup_teacher_key(teacher_name)
    raw = f"{d_tok}|{r_tok}|{t_tok}|{n_tok}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10].upper()
    return f"SET_{d_tok}_{digest}"


def _extract_emails_from_text(text: Any) -> List[str]:
    emails: List[str] = []
    for m in _EMAIL_EXTRACT_RE.findall(str(text or "")):
        ml = m.lower()
        if ml not in [e.lower() for e in emails]:
            emails.append(m)
    return emails


def _parse_attendance_email_matrix(values: List[List[Any]], version_tag: str = "2027") -> Dict[str, Any]:
    """`중출이후 출석부 명단 전달` 시트 탭(`2027 버전(수정중)` / `이메일 주소모음`)을 파싱합니다."""
    now_s = get_kst_now()
    global_notice = ""
    hdr_idx = -1
    col_subj, col_name, col_email, col_note = 2, 3, 4, 5
    for i, r in enumerate(values or []):
        row_s = [str(c).strip() for c in r]
        joined = " ".join(x for x in row_s if x)
        if not global_notice and "중간 출석" in joined and "다시 보내기" in joined:
            global_notice = joined.rstrip("!").strip()
        for j, cell in enumerate(row_s):
            if cell in ("선생님", "강사명"):
                hdr_idx = i
                col_name = j
                col_subj = max(0, j - 1)
                col_email = j + 1
                col_note = j + 2
                for k in range(j + 1, len(row_s)):
                    if "메일" in row_s[k] or "mail" in row_s[k].lower():
                        col_email = k
                    elif "특이" in row_s[k] or "비고" in row_s[k]:
                        col_note = k
                if col_note <= col_email:
                    col_note = col_email + 1
                break
        if hdr_idx >= 0:
            break

    if hdr_idx < 0:
        return {"global_notice": global_notice, "synced_at": now_s, "records": []}

    raw_recs: List[Dict[str, Any]] = []
    parent_subj, cur_subj = "", ""
    cur_rec: Optional[Dict[str, Any]] = None
    for row in values[hdr_idx + 1 :]:
        s_raw = str(row[col_subj] if len(row) > col_subj else "").strip()
        name = str(row[col_name] if len(row) > col_name else "").strip()
        em_raw = str(row[col_email] if len(row) > col_email else "").strip()
        note_raw = str(row[col_note] if len(row) > col_note else "").strip()
        if s_raw:
            if "고1" in s_raw or "고2" in s_raw:
                cur_subj = f"{parent_subj}({s_raw})" if parent_subj else s_raw
            else:
                parent_subj = s_raw
                cur_subj = s_raw
        if name:
            cur_rec = {
                "과목": cur_subj or parent_subj or "기타",
                "강사명": name,
                "raw_email_lines": [em_raw] if em_raw else [],
                "raw_note_lines": [note_raw] if note_raw else [],
            }
            raw_recs.append(cur_rec)
        elif cur_rec is not None and (em_raw or note_raw):
            if em_raw:
                cur_rec["raw_email_lines"].append(em_raw)
            if note_raw and note_raw not in cur_rec["raw_note_lines"]:
                cur_rec["raw_note_lines"].append(note_raw)

    records: List[Dict[str, Any]] = []
    for rec in raw_recs:
        raw_em_txt = "\n".join(rec["raw_email_lines"]).strip()
        emails = _extract_emails_from_text(raw_em_txt)
        note_lines: List[str] = []
        for nblk in rec["raw_note_lines"]:
            for ln in str(nblk).splitlines():
                ls = ln.strip()
                if ls and ls not in note_lines:
                    note_lines.append(ls)
        display_email_lines: List[str] = []
        for ln in raw_em_txt.splitlines():
            ls = ln.strip()
            if not ls:
                continue
            if _EMAIL_EXTRACT_RE.search(ls):
                display_email_lines.append(ls)
            elif ls not in note_lines:
                note_lines.append(ls)
        records.append(
            {
                "과목": rec["과목"],
                "강사명": rec["강사명"],
                "이메일목록": " / ".join(display_email_lines) if display_email_lines else ", ".join(emails),
                "이메일리스트": emails,
                "특이사항": "\n".join(note_lines),
                "버전구분": version_tag,
                "갱신일시": now_s,
            }
        )
    return {
        "global_notice": global_notice,
        "synced_at": now_s,
        "records": records,
    }


def _merge_attendance_email_records(
    primary_records: List[Dict[str, Any]],
    fallback_records: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    merged = [dict(r) for r in primary_records if str(r.get("강사명") or "").strip()]
    seen_with_email = {
        _norm_setup_teacher_key(r.get("강사명"))
        for r in merged
        if _extract_emails_from_text(r.get("이메일목록")) or r.get("이메일리스트")
    }
    for r in fallback_records:
        nm = str(r.get("강사명") or "").strip()
        if not nm:
            continue
        k = _norm_setup_teacher_key(nm)
        emails = r.get("이메일리스트") or _extract_emails_from_text(r.get("이메일목록"))
        if k not in seen_with_email and emails:
            item = dict(r)
            if not item.get("이메일리스트"):
                item["이메일리스트"] = list(emails)
            merged.append(item)
            seen_with_email.add(k)
    return merged


def _load_bundled_attendance_emails() -> Dict[str, Any]:
    if TEACHER_ATTENDANCE_EMAIL_FALLBACK_FILE.is_file():
        try:
            raw = json.loads(TEACHER_ATTENDANCE_EMAIL_FALLBACK_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("records"), list):
                return raw
        except Exception:
            pass
    return {
        "source_sheet_id": TEACHER_ATTENDANCE_EMAIL_SHEET_ID,
        "global_notice": "중간 출석 때 체크한 학생 있으면 출석 반영된 출석부로 메일 다시 보내기",
        "synced_at": "",
        "records": [],
    }


def load_teacher_attendance_emails(force_refresh: bool = False) -> Dict[str, Any]:
    """
    강사별 출석부 전송 메일 주소를 로드합니다.
    1) 원본 구글 시트(1whLSorJuZFuk4OC7fdF_ESZxWGHqtP8JIfiLf6anALI) 실시간 조회 (공유 허용 시)
    2) 러셀대치_통합DB › 강사_출석부메일DB 시트/로컬 캐시
    3) 번들 JSON 폴백(app/data/teacher_attendance_emails.json)
    """
    now_ts = time.time()
    with _ATTENDANCE_EMAIL_LOCK:
        cached = _ATTENDANCE_EMAIL_CACHE.get("payload")
        if not force_refresh and cached and (now_ts - float(_ATTENDANCE_EMAIL_CACHE.get("ts") or 0.0) < 180.0):
            return dict(cached)

    bundled = _load_bundled_attendance_emails()
    global_notice = str(
        bundled.get("global_notice") or "중간 출석 때 체크한 학생 있으면 출석 반영된 출석부로 메일 다시 보내기"
    )
    synced_at = str(bundled.get("synced_at") or "")
    records: List[Dict[str, Any]] = []
    source = "bundled_json"

    # 1) 원본 시트 직접 조회 시도 (서비스 계정 뷰어 공유 시 2027 버전(수정중) + 이메일 주소모음 실시간 동기화)
    bundle = get_google_bundle()
    if bundle and bundle.get("gc") is not None and TEACHER_ATTENDANCE_EMAIL_SHEET_ID:
        try:
            src_sh = bundle["gc"].open_by_key(TEACHER_ATTENDANCE_EMAIL_SHEET_ID)
            ws_2027 = None
            ws_legacy = None
            for w in src_sh.worksheets():
                wt = str(getattr(w, "title", "") or "")
                if "2027" in wt:
                    ws_2027 = w
                elif "주소모음" in wt or "이메일" in wt:
                    ws_legacy = w
            p_2027 = _parse_attendance_email_matrix(ws_2027.get_all_values(), "2027") if ws_2027 else {"records": []}
            p_leg = _parse_attendance_email_matrix(ws_legacy.get_all_values(), "주소모음_보완") if ws_legacy else {"records": []}
            merged_live = _merge_attendance_email_records(p_2027.get("records") or [], p_leg.get("records") or [])
            if merged_live:
                records = merged_live
                global_notice = p_2027.get("global_notice") or p_leg.get("global_notice") or global_notice
                synced_at = p_2027.get("synced_at") or p_leg.get("synced_at") or get_kst_now()
                source = "source_gsheet_live"
                try:
                    df_rows = [{c: str(r.get(c) or "") for c in TEACHER_ATTENDANCE_EMAIL_COLUMNS} for r in records]
                    overwrite_ws_df(
                        SHEET_TEACHER_ATTENDANCE_EMAILS,
                        pd.DataFrame(df_rows),
                        TEACHER_ATTENDANCE_EMAIL_COLUMNS,
                    )
                except Exception:
                    pass
        except Exception:
            records = []

    # 2) 러셀대치_통합DB › 강사_출석부메일DB 시트/로컬 조회
    if not records:
        try:
            df_e = read_ws_df(SHEET_TEACHER_ATTENDANCE_EMAILS, TEACHER_ATTENDANCE_EMAIL_COLUMNS)
            if df_e is not None and not df_e.empty:
                recs_e: List[Dict[str, Any]] = []
                for _, r in df_e.iterrows():
                    nm = str(r.get("강사명") or "").strip()
                    if not nm:
                        continue
                    em_txt = str(r.get("이메일목록") or "").strip()
                    recs_e.append(
                        {
                            "과목": str(r.get("과목") or "").strip(),
                            "강사명": nm,
                            "이메일목록": em_txt,
                            "이메일리스트": _extract_emails_from_text(em_txt),
                            "특이사항": str(r.get("특이사항") or "").strip(),
                            "버전구분": str(r.get("버전구분") or "2027").strip(),
                            "갱신일시": str(r.get("갱신일시") or "").strip(),
                        }
                    )
                if recs_e:
                    records = recs_e
                    synced_at = str(recs_e[0].get("갱신일시") or synced_at)
                    source = "ops_db_sheet"
        except Exception:
            records = []

    # 3) 번들 JSON 폴백
    if not records:
        for r in bundled.get("records") or []:
            if not isinstance(r, dict) or not str(r.get("강사명") or "").strip():
                continue
            item = dict(r)
            if not isinstance(item.get("이메일리스트"), list):
                item["이메일리스트"] = _extract_emails_from_text(item.get("이메일목록"))
            records.append(item)
        source = "bundled_json"

    payload = {
        "source": source,
        "source_sheet_id": TEACHER_ATTENDANCE_EMAIL_SHEET_ID,
        "global_notice": global_notice,
        "synced_at": synced_at,
        "records": records,
    }
    with _ATTENDANCE_EMAIL_LOCK:
        _ATTENDANCE_EMAIL_CACHE["ts"] = now_ts
        _ATTENDANCE_EMAIL_CACHE["payload"] = payload
    return dict(payload)


def _parse_to_material_matrix(
    values: List[List[Any]],
    target_date_iso: str,
    tab_name: str = "",
) -> List[Dict[str, str]]:
    """
    `2026 교무 조교 TO현황` 일자별 탭(예: `0102`, `0101`, `1227`)에서
    시간대(오전/오후/저녁) × 강의실별 강사명 · 자료종류(`5종`, `4종` 등) · 담당조교를 추출합니다.
    """
    if not values:
        return []

    floor_row_idx = -1
    room_row_idx = -1
    for r_idx, row in enumerate(values[:10]):
        cells = [str(x or "").strip() for x in row]
        if floor_row_idx == -1 and (
            "구분" in cells[:6] or any(re.match(r"^(?:\d층|별관|신관)$", c) for c in cells)
        ):
            floor_row_idx = r_idx
        if room_row_idx == -1 and sum(1 for c in cells[4:] if re.match(r"^\d{3}(?:호)?$", c)) >= 3:
            room_row_idx = r_idx

    if room_row_idx == -1:
        return []

    col_floor_map: Dict[int, str] = {}
    if floor_row_idx != -1:
        cur_fl = ""
        f_row = values[floor_row_idx]
        for c_idx in range(len(f_row)):
            cell_f = str(f_row[c_idx] or "").strip()
            if "출석부" in cell_f:
                break
            if cell_f in ("구분", ""):
                pass
            elif re.match(r"^(?:(?:본관|별관|신관)\s*)?\d+층$|^별관$|^신관$", cell_f):
                cur_fl = cell_f
            if cur_fl:
                col_floor_map[c_idx] = cur_fl

    col_room_map: Dict[int, str] = {}
    r_row = values[room_row_idx]
    for c_idx in range(len(r_row)):
        rm_raw = str(r_row[c_idx] or "").strip()
        m_rm = re.match(r"^(\d{3})(?:호)?$", rm_raw)
        if not m_rm:
            continue
        digits = m_rm.group(1)
        fl = col_floor_map.get(c_idx) or f"{digits[0]}층"
        rm_std = f"별관 {digits}호" if "별관" in fl else f"{digits}호"
        col_room_map[c_idx] = rm_std
        col_floor_map[c_idx] = fl

    if not col_room_map:
        return []

    now_s = get_kst_now()
    records: List[Dict[str, str]] = []
    cur_slot = ""
    cur_teachers: Dict[int, str] = {}
    cur_assistants: Dict[int, str] = {}
    cur_emitted_cols: set = set()

    def _flush_unemitted_assistants() -> None:
        if not cur_assistants:
            return
        slot_val = cur_slot or "기타"
        for c_idx, rm_std in col_room_map.items():
            if c_idx in cur_emitted_cols:
                continue
            asst_val = str(cur_assistants.get(c_idx) or "").strip()
            if not asst_val:
                continue
            records.append({
                "대상일자": target_date_iso,
                "탭명": tab_name,
                "시간대": slot_val,
                "층": col_floor_map.get(c_idx, ""),
                "강의실_표준": rm_std,
                "강사명": cur_teachers.get(c_idx, ""),
                "자료종류": "",
                "조교": asst_val,
                "갱신일시": now_s,
            })
            cur_emitted_cols.add(c_idx)

    for r_idx in range(room_row_idx + 1, len(values)):
        row = values[r_idx]
        first_blob = " ".join(str(row[i] or "").strip() for i in range(min(5, len(row))))
        if "**교재관련**" in first_blob:
            break

        for c_idx in range(min(5, len(row))):
            txt = str(row[c_idx] or "").strip()
            new_slot = ""
            if "오전" in txt:
                new_slot = "오전"
            elif "오후" in txt:
                new_slot = "오후"
            elif "저녁" in txt:
                new_slot = "저녁"
            if new_slot:
                if cur_slot and cur_slot != new_slot:
                    _flush_unemitted_assistants()
                    cur_teachers = {}
                    cur_assistants = {}
                    cur_emitted_cols = set()
                cur_slot = new_slot
                break

        lbl = str(row[3] if len(row) > 3 else "").strip()
        if not lbl:
            lbl = next((str(row[i] or "").strip() for i in (1, 2, 4) if i < len(row) and str(row[i] or "").strip()), "")

        if lbl == "강사":
            _flush_unemitted_assistants()
            cur_teachers = {}
            cur_assistants = {}
            cur_emitted_cols = set()
            for c_idx in col_room_map:
                if c_idx < len(row):
                    t_raw = str(row[c_idx] or "").strip()
                    t_line = t_raw.splitlines()[0].strip() if t_raw else ""
                    cur_teachers[c_idx] = re.sub(r"\[[Nn]\]", "", t_line).strip()
        elif lbl == "조교":
            for c_idx in col_room_map:
                if c_idx < len(row):
                    cur_assistants[c_idx] = str(row[c_idx] or "").strip()
        elif lbl in ("자료", "자료종류") or (lbl.startswith("자료") and len(lbl) <= 6):
            slot_val = cur_slot or "기타"
            for c_idx, rm_std in col_room_map.items():
                mat_val = str(row[c_idx] or "").strip() if c_idx < len(row) else ""
                asst_val = str(cur_assistants.get(c_idx) or "").strip()
                if not mat_val and not asst_val:
                    continue
                records.append({
                    "대상일자": target_date_iso,
                    "탭명": tab_name,
                    "시간대": slot_val,
                    "층": col_floor_map.get(c_idx, ""),
                    "강의실_표준": rm_std,
                    "강사명": cur_teachers.get(c_idx, ""),
                    "자료종류": mat_val,
                    "조교": asst_val,
                    "갱신일시": now_s,
                })
                cur_emitted_cols.add(c_idx)

    _flush_unemitted_assistants()
    return records


def _load_bundled_to_materials() -> Dict[str, Any]:
    if TO_MATERIALS_FALLBACK_FILE.is_file():
        try:
            raw = json.loads(TO_MATERIALS_FALLBACK_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            pass
    return {"source_sheet_id": TEACHER_TO_STATUS_SHEET_ID, "by_date": {}}


def _find_to_worksheet_for_date(sh: Any, target_dt: datetime) -> Tuple[Optional[Any], str]:
    mmdd = f"{target_dt.month:02d}{target_dt.day:02d}"
    md_slash = f"{target_dt.month}/{target_dt.day}"
    worksheets = list(sh.worksheets())
    for w in worksheets:
        wt = str(getattr(w, "title", "") or "").strip()
        if wt == mmdd:
            return w, wt
    for w in worksheets:
        wt = str(getattr(w, "title", "") or "").strip()
        if wt.replace("-", "").replace("/", "") == mmdd or md_slash in wt:
            return w, wt
    return None, mmdd


def _load_to_sheet_via_public_csv(target_dt: datetime) -> Tuple[List[List[str]], str]:
    """서비스 계정 공유 권한이 없는 외부 배포(Render 등)에서도 링크 공유된 TO 시트 최신 탭 CSV를 직접 조회합니다."""
    if not TEACHER_TO_STATUS_SHEET_ID:
        return [], ""
    mmdd = f"{target_dt.month:02d}{target_dt.day:02d}"
    md_slash = f"{target_dt.month}/{target_dt.day}"
    html_url = f"https://docs.google.com/spreadsheets/d/{TEACHER_TO_STATUS_SHEET_ID}/htmlview"
    resp = requests.get(html_url, timeout=6)
    if resp.status_code != 200 or not resp.text:
        return [], ""

    pairs = re.findall(
        r'items\.push\(\{name:\s*"([^"]+)",\s*pageUrl:\s*"[^"]*gid=(\d+)"',
        resp.text,
    )
    if not pairs:
        return [], ""

    matched_name = ""
    matched_gid = ""
    for raw_nm, gid_v in pairs:
        wt = str(raw_nm or "").strip()
        if wt == mmdd:
            matched_name, matched_gid = wt, gid_v
            break
    if not matched_gid:
        for raw_nm, gid_v in pairs:
            wt = str(raw_nm or "").strip()
            if wt.replace("-", "").replace("/", "") == mmdd or md_slash in wt:
                matched_name, matched_gid = wt, gid_v
                break
    if not matched_gid:
        return [], ""

    csv_url = f"https://docs.google.com/spreadsheets/d/{TEACHER_TO_STATUS_SHEET_ID}/export?format=csv&gid={matched_gid}"
    csv_resp = requests.get(csv_url, timeout=8)
    if csv_resp.status_code != 200 or not csv_resp.content:
        return [], ""
    text = csv_resp.content.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    return rows, matched_name


def _mirror_to_materials_async(target_dt: datetime, t_date_iso: str, records: List[Dict[str, str]]) -> None:
    """통합DB › 조교TO_자료종류 백업 시트 동기화를 백그라운드로 실행해 API 응답 지연을 막습니다."""
    def _worker() -> None:
        try:
            existing = read_ws_df(SHEET_TO_MATERIALS, TO_MATERIALS_COLUMNS)
            keep_rows: List[Dict[str, str]] = []
            if existing is not None and not existing.empty:
                cutoff_iso = (target_dt - timedelta(days=21)).strftime("%Y-%m-%d")
                for _, er in existing.iterrows():
                    d_val = str(er.get("대상일자") or "").strip()
                    if d_val and d_val != t_date_iso and d_val >= cutoff_iso:
                        keep_rows.append({c: str(er.get(c) or "") for c in TO_MATERIALS_COLUMNS})
            all_rows = keep_rows + [{c: str(r.get(c) or "") for c in TO_MATERIALS_COLUMNS} for r in records]
            if all_rows:
                overwrite_ws_df(SHEET_TO_MATERIALS, pd.DataFrame(all_rows), TO_MATERIALS_COLUMNS)
        except Exception:
            pass

    threading.Thread(target=_worker, name="to_mat_mirror", daemon=True).start()


def load_to_class_materials(target_dt: datetime, force_refresh: bool = False) -> Dict[str, Any]:
    """
    `2026 교무 조교 TO현황` 시트에서 지정 날짜 탭(MMDD)의 수업별 `자료종류`·`지정조교`를 로드합니다.
    1) 원본 구글 시트(1oVgYTYq7nm1u2BZ8q_mp8GZYzr8PWbnD2d-lAav5P68) 실시간 조회 (gspread -> 링크 CSV 폴백)
    2) 러셀대치_통합DB › 조교TO_자료종류 시트/로컬 캐시
    3) 번들 JSON 스냅샷(app/data/to_materials_snapshot.json)
    """
    t_date_iso = target_dt.strftime("%Y-%m-%d")
    mmdd_default = f"{target_dt.month:02d}{target_dt.day:02d}"
    now_ts = time.time()
    with _TO_MATERIALS_LOCK:
        cached = _TO_MATERIALS_CACHE.get(t_date_iso)
        if not force_refresh and cached and (now_ts - float(cached.get("ts") or 0.0) < 15.0):
            return dict(cached["payload"])

    records: List[Dict[str, str]] = []
    tab_name = mmdd_default
    source = "unavailable"
    synced_at = ""

    # 1) 원본 시트 실시간 조회 (Service Account)
    bundle = get_google_bundle()
    if bundle and bundle.get("gc") is not None and TEACHER_TO_STATUS_SHEET_ID:
        try:
            sh = bundle["gc"].open_by_key(TEACHER_TO_STATUS_SHEET_ID)
            ws, found_tab = _find_to_worksheet_for_date(sh, target_dt)
            if ws is not None:
                tab_name = found_tab
                vals = ws.get_all_values()
                records = _parse_to_material_matrix(vals, t_date_iso, tab_name)
                source = "source_gsheet_live"
                synced_at = get_kst_now()
        except Exception:
            records = []

    # 1-b) Render 등 SA 공유 권한이 없을 때 링크 공유 CSV 실시간 조회
    if source == "unavailable" and TEACHER_TO_STATUS_SHEET_ID:
        try:
            csv_vals, csv_tab = _load_to_sheet_via_public_csv(target_dt)
            if csv_vals:
                tab_name = csv_tab or mmdd_default
                records = _parse_to_material_matrix(csv_vals, t_date_iso, tab_name)
                source = "source_csv_live"
                synced_at = get_kst_now()
        except Exception:
            records = []

    if source in ("source_gsheet_live", "source_csv_live") and records:
        _mirror_to_materials_async(target_dt, t_date_iso, records)

    # 2) 러셀대치_통합DB › 조교TO_자료종류 폴백
    if source == "unavailable":
        try:
            df_m = read_ws_df(SHEET_TO_MATERIALS, TO_MATERIALS_COLUMNS)
            if df_m is not None and not df_m.empty:
                sub = df_m[df_m["대상일자"].astype(str).str.strip() == t_date_iso]
                if not sub.empty:
                    records = [{c: str(r.get(c) or "").strip() for c in TO_MATERIALS_COLUMNS} for _, r in sub.iterrows()]
                    raw_tn = str(records[0].get("탭명") or mmdd_default).strip()
                    tab_name = raw_tn.zfill(4) if (raw_tn.isdigit() and len(raw_tn) == 3) else raw_tn
                    synced_at = str(records[0].get("갱신일시") or "")
                    source = "ops_db_sheet"
        except Exception:
            pass

    # 3) 번들 JSON 폴백
    if source == "unavailable":
        bundled = _load_bundled_to_materials()
        by_date = bundled.get("by_date") or {}
        if isinstance(by_date.get(t_date_iso), list):
            records = [dict(r) for r in by_date[t_date_iso] if isinstance(r, dict)]
            tab_name = str((records[0].get("탭명") if records else mmdd_default) or mmdd_default)
            synced_at = str(bundled.get("synced_at") or "")
            source = "bundled_json"

    payload = {
        "source": source,
        "source_sheet_id": TEACHER_TO_STATUS_SHEET_ID,
        "target_date": t_date_iso,
        "tab_name": tab_name,
        "synced_at": synced_at,
        "records": records,
    }
    with _TO_MATERIALS_LOCK:
        _TO_MATERIALS_CACHE[t_date_iso] = {"ts": now_ts, "payload": payload}
    return dict(payload)


def build_teacher_attendance_email_info(
    teacher_name: str,
    subject: str,
    email_bundle: Dict[str, Any],
) -> Dict[str, Any]:
    records = list((email_bundle or {}).get("records") or [])
    matched_entries = _resolve_teacher_setup_entries(teacher_name, subject, records)
    if not matched_entries:
        return {
            "matched": False,
            "has_email": False,
            "emails": [],
            "display_emails": "",
            "note": "",
            "version": "",
        }

    # 2027 버전 우선, 공동강의 등 복수 매칭 시 전체 병합
    emails: List[str] = []
    display_parts: List[str] = []
    note_parts: List[str] = []
    versions: List[str] = []
    for e in matched_entries:
        em_txt = str(e.get("이메일목록") or "").strip()
        em_list = e.get("이메일리스트") or _extract_emails_from_text(em_txt)
        for em in em_list:
            if em.lower() not in [x.lower() for x in emails]:
                emails.append(em)
        if em_txt:
            lbl = str(e.get("강사명") or "").strip()
            display_parts.append(f"[{lbl}] {em_txt}" if len(matched_entries) > 1 else em_txt)
        nt = str(e.get("특이사항") or "").strip()
        if nt and nt not in note_parts:
            note_parts.append(nt)
        ver = str(e.get("버전구분") or "").strip()
        if ver and ver not in versions:
            versions.append(ver)

    return {
        "matched": True,
        "has_email": bool(emails),
        "emails": emails,
        "display_emails": " / ".join(display_parts),
        "note": "\n".join(note_parts),
        "version": ", ".join(versions),
    }


def load_class_setup_status_map(target_date_iso: str) -> Dict[str, Dict[str, Any]]:
    df = read_ws_df(SHEET_CLASS_SETUP_LOGS, CLASS_SETUP_LOG_COLUMNS)
    out: Dict[str, Dict[str, Any]] = {}
    if df is None or df.empty:
        return out
    t_iso = str(target_date_iso or "").strip()[:10]
    for _, row in df.iterrows():
        if str(row.get("수업일자") or "").strip()[:10] != t_iso:
            continue
        sid = str(row.get("세팅ID") or "").strip()
        if not sid:
            sid = _make_class_setup_id(
                t_iso,
                str(row.get("강의실") or ""),
                str(row.get("수업시간") or ""),
                str(row.get("강사명") or ""),
            )
        checked_raw = str(row.get("체크항목JSON") or "").strip()
        checked_items: List[str] = []
        if checked_raw:
            try:
                parsed = json.loads(checked_raw)
                if isinstance(parsed, list):
                    checked_items = [str(x) for x in parsed if str(x).strip()]
            except Exception:
                checked_items = []
        status_s = str(row.get("세팅상태") or "").strip()
        out[sid] = {
            "setup_id": sid,
            "completed": status_s == "완료",
            "status": status_s or "미완료",
            "actor": str(row.get("담당조교") or "").strip(),
            "completed_at": str(row.get("완료시각") or "").strip(),
            "checked_items": checked_items,
            "memo": str(row.get("비고") or "").strip(),
        }
    return out


def save_class_setup_status(
    *,
    target_date: str,
    time_slot: str,
    class_time: str,
    room: str,
    teacher_name: str,
    subject: str,
    actor: str,
    completed: bool = True,
    checked_items: Optional[List[str]] = None,
    memo: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    t_iso = str(target_date or "").strip()[:10]
    if not t_iso:
        t_iso = kst_now().strftime("%Y-%m-%d")
    sid = _make_class_setup_id(t_iso, room, class_time, teacher_name)
    now_s = get_kst_now()
    status_s = "완료" if completed else "미완료"
    checked_clean = [str(x) for x in (checked_items or []) if str(x).strip()]
    rec = {
        "세팅ID": sid,
        "수업일자": t_iso,
        "시간대구분": str(time_slot or "").strip(),
        "수업시간": str(class_time or "").strip(),
        "강의실": str(room or "").strip(),
        "강사명": str(teacher_name or "").strip(),
        "과목": str(subject or "").strip(),
        "담당조교": str(actor or "").strip(),
        "완료시각": now_s if completed else "",
        "체크항목JSON": json.dumps(checked_clean, ensure_ascii=False),
        "세팅상태": status_s,
        "비고": str(memo or "").strip(),
    }

    df = read_ws_df(SHEET_CLASS_SETUP_LOGS, CLASS_SETUP_LOG_COLUMNS)
    rows_list = df.to_dict("records") if (df is not None and not df.empty) else []
    replaced = False
    for idx, existing in enumerate(rows_list):
        if str(existing.get("세팅ID") or "").strip() == sid:
            rows_list[idx] = rec
            replaced = True
            break
    if not replaced:
        rows_list.append(rec)

    # 최근 90일치 또는 1000건만 유지해 시트 비대화 방지
    if len(rows_list) > 1000:
        rows_list = rows_list[-1000:]

    ok, msg = overwrite_ws_df(
        SHEET_CLASS_SETUP_LOGS,
        pd.DataFrame(rows_list),
        CLASS_SETUP_LOG_COLUMNS,
    )
    return ok, msg, {
        "setup_id": sid,
        "completed": bool(completed),
        "status": status_s,
        "actor": rec["담당조교"],
        "completed_at": rec["완료시각"],
        "checked_items": checked_clean,
        "memo": rec["비고"],
    }


def get_daily_classroom_schedule(target_date_str: str = "", force_refresh: bool = False) -> Dict[str, Any]:
    """
    지정 날짜(기본 KST 오늘)의 수업 및 강의실 배정 현황과 시간대별 빈 강의실을 반환합니다.
    """
    now_dt = kst_now()
    clean_d = str(target_date_str or "").strip()
    if clean_d:
        try:
            target_dt = datetime.strptime(clean_d[:10], "%Y-%m-%d").replace(tzinfo=KST)
        except Exception:
            target_dt = now_dt
    else:
        target_dt = now_dt

    t_date_iso = target_dt.strftime("%Y-%m-%d")
    weekday_ko = ("월", "화", "수", "목", "금", "토", "일")[target_dt.weekday()]
    t_date_label = f"{target_dt.month}/{target_dt.day}({weekday_ko})"

    all_rows, source, fetched_at = load_signage_schedule_rows(force_refresh=force_refresh)
    matched: List[Dict[str, Any]] = []
    for r in all_rows:
        if not _match_schedule_date(r.get("날짜", ""), target_dt):
            continue
        item = dict(r)
        item["status"] = _compute_class_status(item.get("수업시간", ""), t_date_iso, now_dt)
        matched.append(item)

    slot_rank = {"오전": 0, "오후": 1, "저녁": 2}
    floor_rank = {"2층": 0, "6층": 1, "7층": 2, "별관": 3}

    def _sort_key(it: Dict[str, Any]) -> Tuple[int, int, int, str]:
        st_m, _ = _parse_lesson_minutes(it.get("수업시간", ""))
        return (
            slot_rank.get(it.get("시간대구분", ""), 9),
            st_m if st_m is not None else 9999,
            floor_rank.get(it.get("층", ""), 9),
            str(it.get("강의실_표준") or it.get("강의실") or ""),
        )

    matched.sort(key=_sort_key)

    slot_counts = {"오전": 0, "오후": 0, "저녁": 0, "기타": 0}
    used_rooms_by_slot: Dict[str, set] = {"오전": set(), "오후": set(), "저녁": set()}
    floors_seen = set()
    live_cnt = 0

    for it in matched:
        sl = it.get("시간대구분", "")
        if sl in ("오전", "오후", "저녁"):
            slot_counts[sl] += 1
            if it.get("강의실_표준"):
                used_rooms_by_slot[sl].add(it["강의실_표준"])
        else:
            slot_counts["기타"] += 1
        if it.get("층"):
            floors_seen.add(it["층"])
        if it.get("status") == "live":
            live_cnt += 1

    empty_rooms_by_slot = {
        sl: [rm for rm in STANDARD_CLASSROOMS if rm not in used_rooms_by_slot[sl]]
        for sl in ("오전", "오후", "저녁")
    }
    floor_order = [f for f in ("2층", "6층", "7층", "별관") if f in floors_seen] + sorted(
        [f for f in floors_seen if f not in ("2층", "6층", "7층", "별관")]
    )

    try:
        r_hmap = get_hvac_mobile_snapshot(force_refresh=False).get("room_hvac_map") or {}
    except Exception:
        r_hmap = {}
    for it in matched:
        rk_raw = str(it.get("강의실_표준") or it.get("강의실") or "").strip()
        m_rm = re.search(r"(?<!\d)(20[1-4]|40[1-2]|60[1-3]|70[1-4])(?!\d)", rk_raw)
        if m_rm and "별관" not in rk_raw:
            rm_key = f"{m_rm.group(1)}호"
            if rm_key in r_hmap:
                it["hvac_info"] = r_hmap[rm_key]

    # 특강 강사 자동무한주차 상태 매핑 (정기주차 69대·정규겸임 vs 순수 특강 분리)
    pk_map, reg_teachers = _build_regular_parking_owner_map()
    sp_lookup: Dict[str, Dict[str, str]] = {}
    try:
        sp_df = read_ws_df(SHEET_SPEC_TEACHERS, SPEC_TEACHER_COLUMNS)
        if sp_df is not None and not sp_df.empty:
            for _, r in sp_df.iterrows():
                if str(r.get("활성여부") or "Y").strip().upper() in ("N", "NO", "0", "FALSE"):
                    continue
                tnm = str(r.get("강사명") or "").strip()
                k = _norm_teacher_key_parking(tnm)
                if k:
                    sp_lookup[k] = {
                        "강사명": tnm,
                        "차량번호": _norm_plate(r.get("차량번호")),
                    }
    except Exception:
        pass

    done_today_keys: set = set()
    try:
        log_df = read_ws_df(SHEET_SPEC_LOGS, SPEC_LOG_COLUMNS)
        if log_df is not None and not log_df.empty:
            for _, r in log_df.iterrows():
                if str(r.get("대상일자") or "").strip() != t_date_iso:
                    continue
                res_s = str(r.get("처리결과") or "").strip()
                if "완료" in res_s or "성공" in res_s:
                    lk = _norm_teacher_key_parking(r.get("강사명"))
                    if lk:
                        done_today_keys.add(lk)
    except Exception:
        pass

    sp_seen_teachers: Dict[str, str] = {}
    for it in matched:
        if not _is_valid_instructor_schedule_row(it):
            continue
        is_spec_cls = "특강" in str(it.get("비고") or "").strip()
        t_name = str(it.get("선생님") or "").strip()
        tk = _norm_teacher_key_parking(t_name)
        reg_hit = _match_teacher_in_map(t_name, pk_map)
        if reg_hit:
            if is_spec_cls:
                it["parking_info"] = {
                    "eligibility": "regular_parked",
                    "status": "regular",
                    "label": f"정기주차 보유 (슬롯 {reg_hit.get('슬롯번호', '-')})",
                    "can_register": False,
                }
            continue

        is_reg_cls = _teacher_has_regular_class(t_name, reg_teachers)
        elig_type = "regular_unregistered" if is_reg_cls else "pure_special"
        prefix_lbl = "정규(슬롯대기) · " if is_reg_cls else ""
        sp_rec = _match_teacher_in_map(t_name, sp_lookup)
        plate_val = str((sp_rec or {}).get("차량번호") or "").strip()
        if plate_val:
            masked_p = mask_plate_number(plate_val)
            if tk and tk in done_today_keys:
                it["parking_info"] = {
                    "eligibility": elig_type,
                    "status": "registered",
                    "label": f"{prefix_lbl}무한주차 등록완료 ({masked_p})",
                    "masked_plate": masked_p,
                    "can_register": True,
                }
                sp_seen_teachers[tk or t_name] = "registered"
            else:
                it["parking_info"] = {
                    "eligibility": elig_type,
                    "status": "waiting",
                    "label": f"{prefix_lbl}입차대기 · 자동무한 대상 ({masked_p})",
                    "masked_plate": masked_p,
                    "can_register": True,
                }
                sp_seen_teachers.setdefault(tk or t_name, "waiting")
        elif is_reg_cls:
            it["parking_info"] = {
                "eligibility": "regular_unregistered",
                "status": "regular_unregistered",
                "label": "정규(슬롯대기) · 무한할인 미입력",
                "masked_plate": "",
                "can_register": True,
            }
        else:
            it["parking_info"] = {
                "eligibility": "pure_special",
                "status": "no_plate",
                "label": "차량번호 미입력 (자동무한 대기)",
                "masked_plate": "",
                "can_register": True,
            }
            sp_seen_teachers.setdefault(tk or t_name, "no_plate")

    special_parking_summary = {
        "target_teachers": len(sp_seen_teachers),
        "registered": sum(1 for v in sp_seen_teachers.values() if v == "registered"),
        "waiting": sum(1 for v in sp_seen_teachers.values() if v == "waiting"),
        "no_plate": sum(1 for v in sp_seen_teachers.values() if v == "no_plate"),
    }

    # 강사별 수업세팅 특이사항 + 당일 조교 세팅 완료 현황 매핑
    try:
        setup_bundle = load_teacher_setup_notes(force_refresh=force_refresh)
    except Exception:
        setup_bundle = {"source": "unavailable", "base_rule_lines": list(DEFAULT_SETUP_RULE_LINES), "records": []}
    try:
        setup_status_map = load_class_setup_status_map(t_date_iso)
    except Exception:
        setup_status_map = {}

    try:
        att_email_bundle = load_teacher_attendance_emails(force_refresh=force_refresh)
    except Exception:
        att_email_bundle = {"source": "unavailable", "global_notice": "", "records": []}

    try:
        to_mat_bundle = load_to_class_materials(target_dt, force_refresh=force_refresh)
    except Exception:
        to_mat_bundle = {"source": "unavailable", "tab_name": "", "records": []}

    mat_by_slot_room: Dict[Tuple[str, str], Dict[str, str]] = {}
    mat_by_slot_teacher: Dict[Tuple[str, str], Dict[str, str]] = {}
    for mr in to_mat_bundle.get("records") or []:
        mslot = str(mr.get("시간대") or "").strip()
        mroom = str(mr.get("강의실_표준") or "").strip()
        mtchr = _norm_teacher_key_parking(mr.get("강사명"))
        if mslot and mroom and (mslot, mroom) not in mat_by_slot_room:
            mat_by_slot_room[(mslot, mroom)] = mr
        if mslot and mtchr and (mslot, mtchr) not in mat_by_slot_teacher:
            mat_by_slot_teacher[(mslot, mtchr)] = mr

    setup_target_cnt = 0
    setup_done_cnt = 0
    setup_special_cnt = 0
    email_linked_cnt = 0
    email_missing_cnt = 0
    mat_matched_cnt = 0
    asst_matched_cnt = 0
    for it in matched:
        t_name = str(it.get("선생님") or "").strip()
        subj = str(it.get("과목") or "").strip()
        room_lbl = str(it.get("강의실_표준") or it.get("강의실") or "").strip()
        slot_lbl = str(it.get("시간대구분") or "").strip()
        cls_tm = str(it.get("수업시간") or "").strip()
        is_valid_cls = _is_valid_instructor_schedule_row(it)
        is_canceled = "휴강" in str(it.get("비고") or "")

        mat_hit = mat_by_slot_room.get((slot_lbl, room_lbl))
        if mat_hit is None and t_name:
            mat_hit = mat_by_slot_teacher.get((slot_lbl, _norm_teacher_key_parking(t_name)))
        mat_type_val = str((mat_hit or {}).get("자료종류") or "").strip()
        to_asst_val = str((mat_hit or {}).get("조교") or "").strip()
        if mat_hit and (mat_type_val or to_asst_val):
            it["material_info"] = {
                "material_type": mat_type_val,
                "to_assistant": to_asst_val,
                "tab_name": str(mat_hit.get("탭명") or to_mat_bundle.get("tab_name") or "").strip(),
                "matched": True,
            }
            if to_asst_val:
                it["assigned_assistant"] = to_asst_val
            if not is_canceled:
                if mat_type_val:
                    mat_matched_cnt += 1
                if to_asst_val:
                    asst_matched_cnt += 1

        if is_valid_cls and t_name:
            guide = build_teacher_setup_guide(t_name, subj, setup_bundle)
            sid = _make_class_setup_id(t_date_iso, room_lbl, cls_tm, t_name)
            st_info = setup_status_map.get(sid) or {
                "setup_id": sid,
                "completed": False,
                "status": "미완료",
                "actor": "",
                "completed_at": "",
                "checked_items": [],
                "memo": "",
            }
            email_info = build_teacher_attendance_email_info(t_name, subj, att_email_bundle)
            it["setup_id"] = sid
            it["setup_guide"] = guide
            it["setup_status"] = st_info
            it["attendance_email_info"] = email_info
            if not is_canceled:
                setup_target_cnt += 1
                if guide.get("has_special"):
                    setup_special_cnt += 1
                if st_info.get("completed"):
                    setup_done_cnt += 1
                if email_info.get("has_email"):
                    email_linked_cnt += 1
                else:
                    email_missing_cnt += 1

    setup_summary = {
        "total": setup_target_cnt,
        "completed": setup_done_cnt,
        "pending": max(0, setup_target_cnt - setup_done_cnt),
        "special_count": setup_special_cnt,
        "source": setup_bundle.get("source", "bundled_json"),
        "synced_at": setup_bundle.get("synced_at", ""),
        "base_rule_lines": setup_bundle.get("base_rule_lines") or list(DEFAULT_SETUP_RULE_LINES),
    }
    attendance_email_summary = {
        "linked": email_linked_cnt,
        "missing": email_missing_cnt,
        "source": att_email_bundle.get("source", "bundled_json"),
        "synced_at": att_email_bundle.get("synced_at", ""),
        "global_notice": att_email_bundle.get("global_notice", ""),
        "source_sheet_id": TEACHER_ATTENDANCE_EMAIL_SHEET_ID,
    }
    material_summary = {
        "matched_count": mat_matched_cnt,
        "assistant_matched_count": asst_matched_cnt,
        "tab_name": to_mat_bundle.get("tab_name", ""),
        "source": to_mat_bundle.get("source", "unavailable"),
        "synced_at": to_mat_bundle.get("synced_at", ""),
        "source_sheet_id": TEACHER_TO_STATUS_SHEET_ID,
    }

    return {
        "ok": True,
        "target_date": t_date_iso,
        "target_date_label": t_date_label,
        "weekday_ko": weekday_ko,
        "server_time_kst": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "fetched_at": fetched_at,
        "total_all_rows": len(all_rows),
        "today_count": len(matched),
        "live_count": live_cnt,
        "slot_counts": slot_counts,
        "floors": floor_order,
        "classes": matched,
        "empty_rooms_by_slot": empty_rooms_by_slot,
        "special_parking_summary": special_parking_summary,
        "setup_summary": setup_summary,
        "attendance_email_summary": attendance_email_summary,
        "material_summary": material_summary,
    }


# -----------------------------------------------------------------------------
# 직원·조교 전용 에어컨 중앙제어 원격 브릿지 (Lazy Load · 방식 B)
# -----------------------------------------------------------------------------
HVAC_SNAPSHOT_COLUMNS: List[str] = [
    "갱신일시", "주소_ID", "컨트롤러", "층", "그룹명", "기기명", "기기유형", "실외기",
    "전원", "운전모드", "현재온도(°C)", "설정온도(°C)", "풍량", "잠금", "상태", "예약",
]
HVAC_CONTROLLER_SCHEDULES_COLUMNS: List[str] = [
    "갱신일시", "컨트롤러", "호스트", "예약내용", "상태",
]
HVAC_QUEUE_COLUMNS: List[str] = [
    "명령ID", "요청일시", "요청자", "출처", "대상요약",
    "대상주소목록", "제어내용JSON", "상태", "실행일시", "실행결과",
]
HVAC_SCHEDULES_COLUMNS: List[str] = [
    "예약ID", "예약명", "등록자", "출처", "반복구분", "예약일자",
    "실행시각", "동작", "운전모드", "희망온도", "풍량",
    "대상요약", "대상주소목록", "활성여부", "최근실행일시", "최근결과",
]
EXCLUDED_HVAC_UNIT_IDS = frozenset({"67F-80"})
EXCLUDED_HVAC_UNIT_NAMES = frozenset({"사업부1_50", "사업부1"})
HVAC_ALL_ON_MARKER = "__ALL_ON__"
HVAC_ALL_FORCE_MARKER = "__ALL_FORCE_OFF__"


def _is_excluded_hvac_unit(uid: str, name: str = "") -> bool:
    return str(uid or "").strip() in EXCLUDED_HVAC_UNIT_IDS or str(name or "").strip() in EXCLUDED_HVAC_UNIT_NAMES


_HVAC_SNAP_LOCK = threading.Lock()
_HVAC_SNAP_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}
_HVAC_SNAP_TTL_SEC = 10.0


LG_HVAC_ERROR_GUIDE: Dict[str, Dict[str, str]] = {
    "CH01": {"title": "실내기 흡입 공기 온도 센서 이상", "cause": "실내기 공기 온도 센서 단선·단락 또는 커넥터 접촉 불량", "first_check": "전용 차단기 5분 전원 리셋 후 재발 확인", "triage": "재발 시 LG A/S 접수 (센서 교체)", "urgency": "P1 (당일·24시간 내)"},
    "CH02": {"title": "실내기 입구 배관 온도 센서 이상", "cause": "입구 배관 온도 센서 단선·단락 또는 접촉 불량", "first_check": "차단기 5분 리셋 후 동일 코드 재발 여부 점검", "triage": "재발 시 LG A/S 접수 (배관 센서 교체)", "urgency": "P1 (당일·24시간 내)"},
    "CH03": {"title": "유선 리모컨 ↔ 실내기 통신 불량", "cause": "벽면 유선 리모컨과 실내기 메인 기판 통신선 이상", "first_check": "전원 리셋 후 리모컨 깜빡임·먹통 여부 확인", "triage": "재발 시 LG A/S 접수 (리모컨 배선/기판)", "urgency": "P1 (당일·24시간 내)"},
    "CH04": {"title": "실내기 배수펌프 이상 · 만수(물고임) 감지", "cause": "배수펌프 고장·배수관 막힘으로 천장 누수 방지 정지", "first_check": "즉시 전원 OFF 유지, 천장 젖음/누수 여부 확인", "triage": "즉시 전원 OFF 후 LG A/S·설비 긴급 접수", "urgency": "P0 (즉시·2시간 내)"},
    "CH05": {"title": "실내기 ↔ 실외기 통신 불량", "cause": "실내·외기 간 통신 신호 두절 또는 실외기 차단 상태", "first_check": "동일 실외기(ODU) 그룹 동시 발생 확인 및 5분 리셋", "triage": "리셋 후 재발 시 LG A/S 접수 (통신선/기판)", "urgency": "P1 (당일·24시간 내)"},
    "CH06": {"title": "실내기 출구 배관 온도 센서 이상", "cause": "출구(가스관) 온도 센서 단선·단락 또는 저항 이상", "first_check": "전용 차단기 5분 리셋 후 재발 확인", "triage": "재발 시 LG A/S 접수 (출구 센서 교체)", "urgency": "P1 (당일·24시간 내)"},
    "CH09": {"title": "실내기 EEPROM 메모리 오류", "cause": "메인 PCB 설정 메모리 손상 또는 순간 정전 영향", "first_check": "전용 차단기 5분 이상 완전 차단 후 재투입", "triage": "재발 시 LG A/S 접수 (기판 점검)", "urgency": "P1 (당일·24시간 내)"},
    "CH10": {"title": "실내기 팬 모터(BLDC) 구속/이상", "cause": "송풍 팬 회전 미감지, 날개 이물질 걸림 또는 모터 고장", "first_check": "흡입 그릴·필터 이물질 확인 후 전원 5분 리셋", "triage": "재발 시 LG A/S 접수 (팬 모터/기판)", "urgency": "P1 (당일·24시간 내)"},
    "CH12": {"title": "실내기 중간 배관 온도 센서 이상", "cause": "열교환기 중간 배관 온도 센서 단선·단락", "first_check": "전용 차단기 5분 리셋 후 재발 확인", "triage": "재발 시 LG A/S 접수 (센서 점검)", "urgency": "P1 (당일·24시간 내)"},
    "CH21": {"title": "인버터 압축기 DC Peak(과전류) 보호", "cause": "압축기 과부하·과전류 또는 실외기 환기 불량", "first_check": "실외기실 루버/환기창 개방 및 차단기 5분 리셋", "triage": "재발 시 LG A/S 접수 (인버터/압축기)", "urgency": "P1 (당일·24시간 내)"},
    "CH22": {"title": "실외기 입력 CT 과전류 이상", "cause": "실외기 소비전류 기준 초과(고압·전압 불안정 등)", "first_check": "실외기 주변 적재물 제거 및 차단기 5분 리셋", "triage": "재발 시 전기실·LG A/S 합동 점검", "urgency": "P1 (당일·24시간 내)"},
    "CH26": {"title": "인버터 압축기 초기 구동 실패", "cause": "압축기 기동 회전 감지 실패 또는 고착·인버터 이상", "first_check": "전용 차단기 5분 리셋 후 재기동 확인", "triage": "재발 시 LG A/S 접수 필수 (압축기/인버터)", "urgency": "P1 (당일·24시간 내)"},
    "CH32": {"title": "인버터 압축기 토출 온도 과다 상승", "cause": "냉매 부족·누설, 팽창밸브(EEV) 막힘 또는 열교환기 오염", "first_check": "동일 실외기 묶음 기기 전체 영향·통풍 상태 확인", "triage": "LG A/S 접수 필수 (냉매량·EEV 점검)", "urgency": "P1 (당일·24시간 내)"},
    "CH34": {"title": "고압 과다 상승 보호 정지", "cause": "실외기 열방출 불량(환기창 닫힘·먼지) 또는 고압 스위치 작동", "first_check": "실외기실 환기창 개방·장애물 제거 후 5분 리셋", "triage": "환기 확보 후 재발 시 LG A/S 접수", "urgency": "P1 (당일·24시간 내)"},
    "CH35": {"title": "저압 과다 하강 보호 정지", "cause": "냉매 누설/부족 또는 실내기 필터 극심한 막힘", "first_check": "실내기 흡입 필터 먼지 확인 및 5분 리셋", "triage": "청소·리셋 후 재발 시 LG A/S 접수", "urgency": "P1 (당일·24시간 내)"},
    "CH38": {"title": "냉매 부족(누설) 감지", "cause": "시스템 배관·열교환기 냉매 누설로 압력 미형성", "first_check": "반복 가동 금지(압축기 보호), 토출 온도 확인", "triage": "LG A/S 접수 필수 (누설 탐지·냉매 보충)", "urgency": "P1 (당일·24시간 내)"},
    "CH41": {"title": "실외기 압축기 토출 온도 센서 이상", "cause": "실외기 압축기 상단 토출 센서 단선·단락", "first_check": "전원 리셋 후 동일 코드 재발 확인", "triage": "LG A/S 접수 (실외기 토출 센서 교체)", "urgency": "P1 (당일·24시간 내)"},
    "CH44": {"title": "실외 외기 온도 센서 이상", "cause": "실외기 외부 공기 온도 센서 단선·단락·오염", "first_check": "전용 차단기 5분 리셋 후 재발 확인", "triage": "재발 시 LG A/S 접수 (실외 온도 센서)", "urgency": "P2 (3일 이내)"},
    "CH45": {"title": "실외기 응축기 온도 센서 이상", "cause": "실외기 열교환기 배관 온도 센서 단선·단락", "first_check": "전용 차단기 5분 리셋 후 재발 확인", "triage": "재발 시 LG A/S 접수 (배관 센서 교체)", "urgency": "P1 (당일·24시간 내)"},
    "CH51": {"title": "실내기 접속 용량(조합비) 초과 오류", "cause": "실외기-실내기 조합 용량 초과 또는 주소 설정 충돌", "first_check": "최근 증설·리셋 여부 확인 및 중앙제어·실외기 5분 리셋", "triage": "재발 시 LG A/S 접수 (주소·조합 설정)", "urgency": "P1 (당일·24시간 내)"},
    "CH53": {"title": "실외기 ↔ 실내기 통신 불량", "cause": "RS-485 통신선 단선·접촉 불량 또는 전원 차단", "first_check": "동일 ODU 전체 전원·차단기 확인 후 5분 리셋", "triage": "재발 시 LG A/S 접수 (통신선/기판)", "urgency": "P1 (당일·24시간 내)"},
    "CH60": {"title": "실외기 PCB EEPROM 체크섬 오류", "cause": "실외기 메인 제어기판 메모리 오류", "first_check": "실외기 전원 차단기 5분 차단 후 재투입", "triage": "재발 시 LG A/S 접수 (실외기 PCB)", "urgency": "P1 (당일·24시간 내)"},
    "CH61": {"title": "실외기 응축기 온도 과잉 상승", "cause": "실외기 통풍 불량·먼지 적재 또는 실외 팬 이상", "first_check": "실외기실 환기창·장애물 제거 후 5분 리셋", "triage": "환기 조치 후 재발 시 LG A/S 접수", "urgency": "P1 (당일·24시간 내)"},
    "CH62": {"title": "실외기 인버터 방열판 과열", "cause": "실외기 주변 통풍 불량·방열판 오염·팬 구속", "first_check": "환기 확보·장애물 제거 후 10분 냉각 재가동", "triage": "재발 시 LG A/S 접수 (실외 팬/방열판)", "urgency": "P1 (당일·24시간 내)"},
    "CH67": {"title": "실외기 BLDC 팬 모터 구속 오류", "cause": "실외기 팬 이물질(비닐·적설·결빙) 끼임 또는 모터 고장", "first_check": "팬 주변 이물질/결빙 제거 후 전원 5분 리셋", "triage": "재발 시 LG A/S 접수 (실외 팬 모터)", "urgency": "P1 (당일·24시간 내)"},
    "CH73": {"title": "입력 순간 과전류 · 전원 노이즈", "cause": "실외기 입력전원 서지/과전류 유입", "first_check": "건물 메인 분전반 전압 확인 및 5분 리셋", "triage": "반복 시 전기실·LG A/S 합동 점검", "urgency": "P1 (당일·24시간 내)"},
    "CH91": {"title": "중앙제어기 통신·연동 오류", "cause": "중앙제어기(ACP/AC Manager) 통신 단선·주소 충돌", "first_check": "중앙제어기 통신선/전원 재기동 및 현장 단독 운전 점검", "triage": "지속 시 LG A/S·네트워크 점검", "urgency": "P2 (3일 이내)"},
}

SAMSUNG_DMS_ERROR_GUIDE: Dict[str, Dict[str, str]] = {
    "E101": {"title": "삼성 실내기 ↔ 실외기 통신 불량", "cause": "실내기·실외기 통신선 단선·접촉 불량 또는 실외기 차단 상태", "first_check": "동일 ODU 동시 발생 여부 확인 및 실외기 차단기 5분 리셋", "triage": "재발 시 삼성 A/S(1588-3366) 접수", "urgency": "P1 (당일·24시간 내)"},
    "E102": {"title": "삼성 실내기 ↔ 실외기 통신 시간초과", "cause": "실내외기 간 응답 지연·통신 노이즈", "first_check": "전용 차단기 5분 리셋 후 재인식 확인", "triage": "재발 시 삼성 A/S(1588-3366) 접수", "urgency": "P1 (당일·24시간 내)"},
    "E153": {"title": "삼성 실내기 드레인 플로트(만수) 감지", "cause": "드레인 펌프 이상 또는 배수관 막힘으로 만수 감지 정지", "first_check": "즉시 전원 OFF 유지 및 천장 누수 여부 확인", "triage": "즉시 전원 OFF 후 삼성 A/S·설비 긴급 접수", "urgency": "P0 (즉시·2시간 내)"},
    "E154": {"title": "삼성 실내기 팬 모터 회전/구속 이상", "cause": "송풍 팬 구속·이물질 걸림 또는 팬 모터/기판 이상", "first_check": "흡입 그릴·필터 확인 후 전용 차단기 5분 리셋", "triage": "재발 시 삼성 A/S(1588-3366) 접수", "urgency": "P1 (당일·24시간 내)"},
    "E163": {"title": "삼성 실내기 EEPROM 옵션 설정 오류", "cause": "실내기 PCB 옵션코드 미설정·손상 또는 순간 정전 영향", "first_check": "전용 차단기 5분 차단 후 재투입 확인", "triage": "지속 시 삼성 A/S(1588-3366) 접수 (옵션코드 재입력)", "urgency": "P1 (당일·24시간 내)"},
}


def get_hvac_error_guide(error_code: str, unit_type: str = "실내기") -> Optional[Dict[str, str]]:
    raw = str(error_code or "").strip()
    if not raw:
        return None
    s = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    if s.isdigit():
        norm = f"E{s}" if len(s) >= 3 else f"CH{int(s):02d}"
    else:
        norm = s
    m_ec = re.match(r"^(?:CH|E)(\d+)$", norm)
    if m_ec:
        num = m_ec.group(1)
        if len(num) >= 3 and norm.startswith("E"):
            norm = f"E{num}"
        else:
            norm = f"CH{int(num):02d}" if len(num) <= 2 else f"CH{num}"
    if norm in LG_HVAC_ERROR_GUIDE:
        return {"code": norm, **LG_HVAC_ERROR_GUIDE[norm]}
    if norm in SAMSUNG_DMS_ERROR_GUIDE:
        return {"code": norm, **SAMSUNG_DMS_ERROR_GUIDE[norm]}
    num_m = re.search(r"(\d+)", norm)
    n_val = int(num_m.group(1)) if num_m else -1
    if str(unit_type) == "전열교환기":
        return {"code": norm or raw, "title": f"전열교환기 이상 ({norm or raw})", "cause": "급·배기 팬 구속, 필터/소자 막힘 또는 통신 오류", "first_check": "전용 차단기 5분 리셋 후 송풍 전환 점검", "triage": "재발 시 LG A/S 접수 (전열교환기)", "urgency": "P2 (3일 이내)"}
    if 1 <= n_val <= 19:
        return {"code": norm, "title": f"실내기 센서·드레인·통신 계열 이상 ({norm})", "cause": "실내기 센서·리모컨 통신·드레인 계통 이상", "first_check": "차단기 5분 리셋 및 천장 누수 여부 우선 확인", "triage": "재발 시 LG A/S 접수", "urgency": "P1 (당일·24시간 내)"}
    if 20 <= n_val <= 39:
        return {"code": norm, "title": f"실외기 압축기·과전류·냉매 압력 보호 ({norm})", "cause": "Multi V 실외기 인버터 과전류 또는 고·저압 보호 정지", "first_check": "실외기실 루버·환기창 개방 확인 후 5분 리셋", "triage": "재발 시 LG A/S 접수 (압축기/냉매)", "urgency": "P1 (당일·24시간 내)"}
    if "DMS" in str(raw).upper() or norm.startswith("E"):
        return {
            "code": norm or raw,
            "title": f"삼성 DMS2 기기·통신 이상 ({norm or raw})",
            "cause": "3·4층 삼성 DMS2(DVM) 실내기 통신 두절, 전원 차단 또는 기기 이상 상태가 감지되었습니다.",
            "first_check": "해당 구역 리모컨 표시 확인 및 전용 차단기 5분 리셋 후 재인식 점검",
            "triage": "재발 시 삼성 A/S(1588-3366) 점검 접수",
            "urgency": "P1 (당일·24시간 내)",
        }
    return {"code": norm or raw, "title": f"시스템 공조 에러 ({norm or raw})", "cause": "중앙제어기에서 이상 상태 코드가 감지되었습니다.", "first_check": "동일 구역 다른 기기 정상 여부 확인 후 5분 리셋", "triage": "지속 시 고장신고 접수 및 A/S 의뢰", "urgency": "P1 (당일·24시간 내)"}


def _get_occupied_classroom_rooms(preheat_margin_min: int = 40) -> Tuple[set, bool]:
    """오늘 수업·예냉(시작 40분 전~종료)에 해당하는 강의실 호실 집합과 배정표 로딩 성공 여부를 반환합니다."""
    now_dt = kst_now()
    cur_m = now_dt.hour * 60 + now_dt.minute
    occupied: set = set()
    try:
        rows, _, _ = load_signage_schedule_rows(force_refresh=False, max_cache_age_sec=120.0)
    except Exception:
        return occupied, False
    if not rows:
        return occupied, False
    for r in rows:
        if not _match_schedule_date(r.get("날짜", ""), now_dt):
            continue
        if "휴강" in str(r.get("비고") or "") or "휴강" in str(r.get("배지") or ""):
            continue
        rk_raw = str(r.get("강의실_표준") or r.get("강의실") or "").strip()
        if "별관" in rk_raw:
            continue
        m_rm = re.search(r"(?<!\d)(20[1-4]|40[1-2]|60[1-3]|70[1-4])(?!\d)", rk_raw)
        if not m_rm:
            continue
        st_m, en_m = _parse_lesson_minutes(r.get("수업시간", ""))
        if st_m is None:
            continue
        eff_en = en_m if en_m is not None else (st_m + 180)
        if (st_m - preheat_margin_min) <= cur_m <= eff_en:
            occupied.add(f"{m_rm.group(1)}호")
    return occupied, True


def _read_local_hvac_fallback() -> Tuple[str, List[Dict[str, Any]]]:
    fp = DATA_DIR.parent / "assets" / "hvac_status_cache.json"
    if fp.is_file():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            return str(raw.get("fetched_at") or ""), list(raw.get("units") or [])
        except Exception:
            pass
    return "", []


_HVAC_CTRL_SCHED_LOCK = threading.Lock()
_HVAC_CTRL_SCHED_CACHE: Dict[str, Any] = {"ts": 0.0, "rows": None}
_HVAC_CTRL_SCHED_TTL_SEC = 120.0


def load_hvac_controller_schedules_mobile(force_refresh: bool = False) -> List[Dict[str, str]]:
    """중앙제어기(2F AC Manager 5 · 3·4F DMS2 · 5·6·7F AC SMART) 자체 활성 예약 목록을 읽습니다(120초 TTL 캐시)."""
    now_mono = time.monotonic()
    with _HVAC_CTRL_SCHED_LOCK:
        cached = _HVAC_CTRL_SCHED_CACHE.get("rows")
        if not force_refresh and cached is not None and (now_mono - float(_HVAC_CTRL_SCHED_CACHE.get("ts") or 0.0)) < _HVAC_CTRL_SCHED_TTL_SEC:
            return [dict(x) for x in cached]

    out: List[Dict[str, str]] = []
    df = read_ws_df(SHEET_HVAC_CONTROLLER_SCHEDULES, HVAC_CONTROLLER_SCHEDULES_COLUMNS)
    if df is not None and not df.empty and "예약내용" in df.columns:
        for r in df.fillna("").to_dict(orient="records"):
            summary = str(r.get("예약내용") or "").strip()
            status = str(r.get("상태") or "").strip()
            if not summary or status == "없음" or "활성 예약 없음" in summary:
                continue
            out.append({
                "updated_at": str(r.get("갱신일시") or "").strip(),
                "controller": str(r.get("컨트롤러") or "").strip(),
                "host": str(r.get("호스트") or "").strip(),
                "summary": summary,
                "status": status or "동작",
            })
        if out:
            with _HVAC_CTRL_SCHED_LOCK:
                _HVAC_CTRL_SCHED_CACHE["ts"] = time.monotonic()
                _HVAC_CTRL_SCHED_CACHE["rows"] = [dict(x) for x in out]
            return out

    fp = DATA_DIR.parent / "assets" / "hvac_status_cache.json"
    if fp.is_file():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            fetched_at = str(raw.get("fetched_at") or "")
            for c in raw.get("controllers") or []:
                c_name = str(c.get("name") or "").strip()
                c_host = str(c.get("host") or "").strip()
                for sc in c.get("schedules") or []:
                    sc_txt = str(sc or "").strip()
                    if sc_txt:
                        out.append({
                            "updated_at": fetched_at,
                            "controller": c_name,
                            "host": c_host,
                            "summary": sc_txt,
                            "status": "동작",
                        })
        except Exception:
            pass
    return out


def _refine_hvac_mobile_floor_and_group(
    uid: str,
    floor_val: str,
    group_val: str,
    unit_name: str,
    odu_val: str = "",
) -> Tuple[str, str]:
    """
    모바일 퀵체크용 층·그룹명 실시간 보정(관·호실·복사실·교무팀 단위 분리):
    - 3·4층 전열교환기 -> `3-1관`..`3-5관`, `4-1관`..`4-5관`, `4층 402호`, `4층 로비·사무실`
    - 6층 강의실 -> `601호`, `602호`, `603호`
    - 7층 강의실/사무실/705 -> `701호`..`704호`, `7층 복사실`, `7층 교무팀`
    """
    fl = str(floor_val or "기타").strip() or "기타"
    grp = str(group_val or "기타").strip() or "기타"
    nm = str(unit_name or "").strip()
    u_id = str(uid or "").strip()
    oa = re.sub(r"\D+", "", str(odu_val or ""))

    if "별관" in fl or u_id.startswith("ANNEX-"):
        return fl, grp

    # 3·4층 전열교환기(및 구 스냅샷 보정)
    if u_id.startswith(("34F-12.", "34F-13.", "34F-14.")) or grp in ("3층 전열교환기", "4층 바자관 전열교환기", "4층 강의실·사무실 전열교환기"):
        m_v3 = re.search(r"3-(\d)관", nm)
        if m_v3:
            return "3층", f"3-{m_v3.group(1)}관"
        m_v4r = re.search(r"(?<!\d)(40[1-9])(?!\d)", nm)
        if m_v4r:
            return "4층", f"4층 {m_v4r.group(1)}호"
        m_v4g = re.search(r"4-(\d)관", nm)
        if m_v4g:
            return "4층", f"4-{m_v4g.group(1)}관"
        if "사무" in nm or "교무" in nm or "담임" in nm:
            return "4층", "4층 로비·사무실"

    if fl in ("5~7층 기타", "기타") and u_id.startswith("67F-"):
        if oa in ("1", "2"):
            fl = "5층"
        elif oa in ("3", "4"):
            fl = "6층"
        elif oa in ("5", "6", "7") or "복사실" in nm or "교무팀" in nm or re.search(r"(?<!\d)70[1-5](?!\d)", nm):
            fl = "7층"

    if fl == "7층" or ("7층" in grp and "화장실" not in nm):
        if "복사실" in nm or re.search(r"(?<!\d)705(?!\d)", nm):
            return "7층", "7층 복사실"
        if not any(x in nm for x in ("강사교무실", "조교연구실", "담임", "사업부", "복도", "화장실")):
            if "교무팀" in nm or "7층 사무실" in nm or "7층 교무실" in nm or nm in ("사무실", "교무실", "7층교무실"):
                return "7층", "7층 교무팀"
        if not any(x in nm for x in ("복도", "교무", "사무", "화장실", "바자관", "복사실")):
            m_r7 = re.search(r"(?<!\d)(70[1-4])(?!\d)", nm)
            if m_r7:
                return "7층", f"{m_r7.group(1)}호"

    if fl == "6층" and not any(x in nm for x in ("복도", "로비", "교무", "사무", "화장실", "바자관", "부스")):
        m_r6 = re.search(r"(?<!\d)(60[1-3])(?!\d)", nm)
        if m_r6 and (grp in ("6층 강의실", "미지정 구역") or re.match(r"^(?:6층)?60[1-3]", nm)):
            return "6층", f"{m_r6.group(1)}호"

    return fl, grp


def get_hvac_mobile_snapshot(force_refresh: bool = False) -> Dict[str, Any]:
    """`에어컨_상태스냅샷` 시트(또는 로컬 캐시)와 최근 `에어컨_원격명령큐`를 빠르게 읽어 반환합니다."""
    now_mono = time.monotonic()
    with _HVAC_SNAP_LOCK:
        if not force_refresh and _HVAC_SNAP_CACHE.get("payload") is not None and (now_mono - float(_HVAC_SNAP_CACHE.get("ts") or 0.0)) < _HVAC_SNAP_TTL_SEC:
            return dict(_HVAC_SNAP_CACHE["payload"])

    occ_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    occ_future = occ_executor.submit(_get_occupied_classroom_rooms, 40)
    try:
        df = read_ws_df(SHEET_HVAC_SNAPSHOT, HVAC_SNAPSHOT_COLUMNS)
        if df is None or df.empty:
            time.sleep(0.6)
            df = read_ws_df(SHEET_HVAC_SNAPSHOT, HVAC_SNAPSHOT_COLUMNS)
        q_df = None
        if not force_refresh:
            with _HVAC_CMD_SHORT_LOCK:
                c_qdf = _HVAC_CMD_SHORT_CACHE.get("df")
                if c_qdf is not None and (time.monotonic() - float(_HVAC_CMD_SHORT_CACHE.get("ts") or 0.0)) < 2.5:
                    q_df = c_qdf
        if q_df is None:
            q_df = read_ws_df(SHEET_HVAC_QUEUE, HVAC_QUEUE_COLUMNS)
            with _HVAC_CMD_SHORT_LOCK:
                _HVAC_CMD_SHORT_CACHE["ts"] = time.monotonic()
                _HVAC_CMD_SHORT_CACHE["df"] = q_df
        ctrl_scheds = load_hvac_controller_schedules_mobile(force_refresh=False)
        try:
            occupied_rooms, sched_ok = occ_future.result(timeout=4.0)
        except Exception:
            occupied_rooms, sched_ok = set(), False
    finally:
        occ_executor.shutdown(wait=False)
    source = "gsheet"
    fetched_at = ""
    units: List[Dict[str, Any]] = []

    if df is not None and not df.empty:
        records = df.fillna("").to_dict(orient="records")
        for r in records:
            uid = str(r.get("주소_ID") or "").strip()
            uname = str(r.get("기기명") or uid).strip()
            if not uid or _is_excluded_hvac_unit(uid, uname):
                continue
            if not fetched_at:
                fetched_at = str(r.get("갱신일시") or "").strip()
            try:
                rt = float(r["현재온도(°C)"]) if str(r.get("현재온도(°C)", "")).strip() != "" else None
            except Exception:
                rt = None
            try:
                st_val = float(r["설정온도(°C)"]) if str(r.get("설정온도(°C)", "")).strip() != "" else None
            except Exception:
                st_val = None
            st_txt = str(r.get("상태") or "🟢 정상")
            is_offline = "연결불가" in st_txt
            m_err = re.search(r"오류\(([^)]+)\)", st_txt) if not is_offline else None
            err_code = m_err.group(1).strip() if m_err else ("오류" if (not is_offline and "오류" in st_txt) else "")
            u_type = str(r.get("기기유형") or "실내기")
            odu_norm = re.sub(r"^VENT\b", "전열교환기", str(r.get("실외기") or "-").strip() or "-", flags=re.IGNORECASE)
            fl_norm, grp_norm = _refine_hvac_mobile_floor_and_group(
                uid,
                str(r.get("층") or "기타"),
                str(r.get("그룹명") or "기타"),
                uname,
                odu_norm,
            )
            u_item = {
                "id": uid,
                "controller": str(r.get("컨트롤러") or ""),
                "floor": fl_norm,
                "group": grp_norm,
                "name": uname,
                "unit_type": u_type,
                "odu": odu_norm,
                "power": str(r.get("전원") or "OFF"),
                "mode": str(r.get("운전모드") or "-"),
                "room_temp": rt,
                "set_temp": st_val,
                "fan": str(r.get("풍량") or "-"),
                "lock": str(r.get("잠금") or ""),
                "scheduled": str(r.get("예약") or "").strip().upper() == "ON",
                "status": st_txt,
                "is_offline": is_offline,
                "is_error": bool(err_code) and (not is_offline),
                "error_code": err_code,
            }
            if err_code:
                u_item["error_guide"] = get_hvac_error_guide(err_code, u_type)
            units.append(u_item)
    else:
        source = "local_cache"
        fetched_at, local_units = _read_local_hvac_fallback()
        for u in local_units:
            uid = str(u.get("주소_ID") or "").strip()
            uname = str(u.get("기기명") or uid).strip()
            if not uid or _is_excluded_hvac_unit(uid, uname):
                continue
            st_txt = str(u.get("상태") or "🟢 정상")
            is_offline = "연결불가" in st_txt
            m_err = re.search(r"오류\(([^)]+)\)", st_txt) if not is_offline else None
            err_code = m_err.group(1).strip() if m_err else ("오류" if (not is_offline and "오류" in st_txt) else "")
            u_type = str(u.get("기기유형") or "실내기")
            odu_norm = re.sub(r"^VENT\b", "전열교환기", str(u.get("실외기") or "-").strip() or "-", flags=re.IGNORECASE)
            fl_norm, grp_norm = _refine_hvac_mobile_floor_and_group(
                uid,
                str(u.get("층") or "기타"),
                str(u.get("그룹명") or "기타"),
                uname,
                odu_norm,
            )
            u_item = {
                "id": uid,
                "controller": str(u.get("컨트롤러") or ""),
                "floor": fl_norm,
                "group": grp_norm,
                "name": uname,
                "unit_type": u_type,
                "odu": odu_norm,
                "power": str(u.get("전원") or "OFF"),
                "mode": str(u.get("운전모드") or "-"),
                "room_temp": u.get("현재온도(°C)"),
                "set_temp": u.get("설정온도(°C)"),
                "fan": str(u.get("풍량") or "-"),
                "lock": str(u.get("잠금") or ""),
                "scheduled": str(u.get("예약") or "").strip().upper() == "ON",
                "status": st_txt,
                "is_offline": is_offline,
                "is_error": bool(err_code) and (not is_offline),
                "error_code": err_code,
            }
            if err_code:
                u_item["error_guide"] = get_hvac_error_guide(err_code, u_type)
            units.append(u_item)

    # 그룹 집계
    grp_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for u in units:
        k = (u["floor"], u["group"])
        g = grp_map.setdefault(k, {
            "floor": u["floor"],
            "group": u["group"],
            "unit_ids": [],
            "indoor_unit_ids": [],
            "vent_unit_ids": [],
            "odus": [],
            "on_count": 0,
            "off_count": 0,
            "indoor_total": 0,
            "indoor_on_count": 0,
            "vent_total": 0,
            "vent_on_count": 0,
            "err_count": 0,
            "err_codes": [],
            "r_temps": [],
            "s_temps": [],
            "modes": [],
        })
        g["unit_ids"].append(u["id"])
        is_vent_unit = str(u.get("unit_type") or "") == "전열교환기"
        if is_vent_unit:
            g["vent_total"] += 1
            g["vent_unit_ids"].append(u["id"])
            if u["power"] == "ON":
                g["vent_on_count"] += 1
        else:
            g["indoor_total"] += 1
            g["indoor_unit_ids"].append(u["id"])
            if u["power"] == "ON":
                g["indoor_on_count"] += 1
        odu_val = str(u.get("odu") or "").strip()
        if odu_val and odu_val != "-" and odu_val not in g["odus"]:
            g["odus"].append(odu_val)
        if u["power"] == "ON":
            g["on_count"] += 1
        else:
            g["off_count"] += 1
        if u.get("is_error") or "오류" in u["status"]:
            g["err_count"] += 1
            ec = str(u.get("error_code") or "").strip()
            if ec and ec not in g["err_codes"]:
                g["err_codes"].append(ec)
        if isinstance(u["room_temp"], (int, float)):
            g["r_temps"].append(float(u["room_temp"]))
        if isinstance(u["set_temp"], (int, float)):
            g["s_temps"].append(float(u["set_temp"]))
        if u["mode"] and u["mode"] != "-":
            g["modes"].append(u["mode"])

    _FLOOR_ORDER = {"2층": 0, "3층": 1, "4층": 2, "5층": 3, "6층": 4, "7층": 5, "별관": 6}

    def _fl_sort_key(fl_name: str) -> Tuple[int, str]:
        s = str(fl_name or "")
        return (_FLOOR_ORDER.get(s, 99), s)

    def _grp_sort_key(grp_name: str) -> Tuple[int, str]:
        g_s = str(grp_name or "")
        if re.search(r"(?:20[1-9]|40[1-9]|60[1-9]|70[1-4])호", g_s) and "교무" not in g_s:
            return (0, g_s)
        if re.search(r"\d-\d관", g_s) or "바자관" in g_s or "1관" in g_s or "2관" in g_s or "3관" in g_s or "7관" in g_s:
            return (1, g_s)
        if "교무" in g_s or "사무" in g_s or "복사실" in g_s:
            return (2, g_s)
        return (3, g_s)

    groups: List[Dict[str, Any]] = []
    for (_, _), g in sorted(grp_map.items(), key=lambda kv: (_fl_sort_key(kv[0][0]), _grp_sort_key(kv[0][1]))):
        rts = g.pop("r_temps")
        sts = g.pop("s_temps")
        mds = g.pop("modes")
        g["total"] = len(g["unit_ids"])
        g["avg_room_temp"] = round(sum(rts) / len(rts), 1) if rts else None
        g["avg_set_temp"] = round(sum(sts) / len(sts), 1) if sts else None
        g["top_mode"] = max(set(mds), key=mds.count) if mds else "-"
        groups.append(g)

    recent_cmds: List[Dict[str, Any]] = []
    if q_df is not None and not q_df.empty:
        for r in q_df.tail(8).iloc[::-1].fillna("").to_dict(orient="records"):
            recent_cmds.append({
                "command_id": str(r.get("명령ID") or ""),
                "requested_at": str(r.get("요청일시") or ""),
                "actor": str(r.get("요청자") or ""),
                "target_summary": str(r.get("대상요약") or ""),
                "status": str(r.get("상태") or ""),
                "executed_at": str(r.get("실행일시") or ""),
                "result": str(r.get("실행결과") or ""),
            })

    temps = [float(u["room_temp"]) for u in units if isinstance(u["room_temp"], (int, float))]
    on_cnt = sum(1 for u in units if u["power"] == "ON")

    snapshot_age_sec: Optional[int] = None
    if fetched_at and fetched_at != "-":
        try:
            f_dt = datetime.strptime(fetched_at[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
            snapshot_age_sec = max(0, int((kst_now() - f_dt).total_seconds()))
        except Exception:
            snapshot_age_sec = None
    stale_warning = bool(snapshot_age_sec is None or snapshot_age_sec > 300)

    # 강의실별 공조 요약 매핑 (`수업·강의실` 카드 통합용)
    room_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for u in units:
        if u["unit_type"] != "실내기":
            continue
        if "별관" in str(u.get("floor") or "") or "별관" in str(u.get("group") or "") or str(u.get("id") or "").startswith("ANNEX-"):
            continue
        nm = str(u.get("name") or "")
        if any(ex in nm for ex in ("복도", "교무", "사무", "화장실", "복사실")):
            continue
        m_rm = re.search(r"(?<!\d)(20[1-4]|40[1-2]|60[1-3]|70[1-4])(?!\d)", nm)
        if m_rm:
            room_buckets.setdefault(f"{m_rm.group(1)}호", []).append(u)

    room_hvac_map: Dict[str, Dict[str, Any]] = {}
    for rk, rlist in room_buckets.items():
        r_temps = [float(x["room_temp"]) for x in rlist if isinstance(x["room_temp"], (int, float))]
        room_hvac_map[rk] = {
            "room": rk,
            "total": len(rlist),
            "on_count": sum(1 for x in rlist if x["power"] == "ON"),
            "avg_temp": round(sum(r_temps) / len(r_temps), 1) if r_temps else None,
            "unit_ids": [x["id"] for x in rlist if x.get("id")],
        }

    idle_on_unit_ids: List[str] = []
    idle_on_rooms: List[str] = []
    if sched_ok:
        for rk in sorted(room_buckets.keys()):
            if rk in occupied_rooms:
                continue
            on_in_room = [x["id"] for x in room_buckets[rk] if x.get("power") == "ON" and not x.get("is_error") and x.get("id")]
            if on_in_room:
                idle_on_rooms.append(rk)
                idle_on_unit_ids.extend(on_in_room)

    payload = {
        "ok": True,
        "source": source,
        "fetched_at": fetched_at or "-",
        "snapshot_age_sec": snapshot_age_sec,
        "stale_warning": stale_warning,
        "total": len(units),
        "running": on_cnt,
        "stopped": len(units) - on_cnt,
        "error_count": sum(1 for u in units if u.get("is_error") or "오류" in str(u.get("status") or "")),
        "avg_temp": round(sum(temps) / len(temps), 1) if temps else None,
        "floors": sorted({u["floor"] for u in units}, key=_fl_sort_key),
        "odus": sorted({u["odu"] for u in units if u.get("odu") and u["odu"] != "-"}),
        "groups": groups,
        "units": units,
        "room_hvac_map": room_hvac_map,
        "idle_on_unit_ids": idle_on_unit_ids,
        "idle_on_rooms": idle_on_rooms,
        "idle_on_count": len(idle_on_unit_ids),
        "recent_commands": recent_cmds,
        "controller_schedules": ctrl_scheds,
    }
    if not units:
        with _HVAC_SNAP_LOCK:
            prev_pl = _HVAC_SNAP_CACHE.get("payload")
            if prev_pl and (prev_pl.get("total") or 0) > 0:
                fallback_pl = dict(prev_pl)
                fallback_pl["recent_commands"] = recent_cmds
                fallback_pl["stale_warning"] = True
                return fallback_pl
    else:
        with _HVAC_SNAP_LOCK:
            _HVAC_SNAP_CACHE["ts"] = now_mono
            _HVAC_SNAP_CACHE["payload"] = payload
    return payload


def enqueue_hvac_remote_command(
    actor: str,
    target_summary: str,
    unit_ids: List[str],
    power: Optional[str] = None,
    mode: Optional[str] = None,
    settemp: Optional[float] = None,
    fanspeed: Optional[str] = None,
) -> Dict[str, Any]:
    """직원 요청 에어컨 제어 명령을 `에어컨_원격명령큐` 시트에 PENDING으로 등록합니다."""
    raw_ids = [str(x).strip() for x in (unit_ids or []) if str(x).strip() and not _is_excluded_hvac_unit(str(x).strip())]
    if HVAC_ALL_FORCE_MARKER in raw_ids:
        clean_ids = [HVAC_ALL_FORCE_MARKER]
    elif HVAC_ALL_ON_MARKER in raw_ids:
        clean_ids = [HVAC_ALL_ON_MARKER]
    else:
        clean_ids = raw_ids
    if not clean_ids:
        return {"ok": False, "message": "제어할 에어컨 대상을 선택해 주세요."}

    ctrl_payload: Dict[str, Any] = {}
    if power and str(power).strip().upper() in ("ON", "OFF"):
        ctrl_payload["power"] = str(power).strip().upper()
    if mode and str(mode).strip() and str(mode).strip() != "변경안함":
        ctrl_payload["mode"] = str(mode).strip()
    if settemp is not None:
        t_val = max(18.0, min(30.0, round(float(settemp) * 2.0) / 2.0))
        ctrl_payload["settemp"] = t_val
    if fanspeed and str(fanspeed).strip() and str(fanspeed).strip() != "변경안함":
        ctrl_payload["fanspeed"] = str(fanspeed).strip()

    if not ctrl_payload:
        return {"ok": False, "message": "전원·온도·모드·풍량 중 최소 1개 설정이 필요합니다."}

    now_dt = kst_now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    target_addr_str = ",".join(clean_ids)
    ctrl_json_str = json.dumps(ctrl_payload, ensure_ascii=False)

    # 최근 15초 내 동일 대상·동일 제어의 PENDING 중복 요청 방지
    try:
        q_df = read_ws_df(SHEET_HVAC_QUEUE, HVAC_QUEUE_COLUMNS)
        if q_df is not None and not q_df.empty:
            for prev in q_df.tail(10).iloc[::-1].fillna("").to_dict(orient="records"):
                if str(prev.get("상태") or "").strip().upper() != "PENDING":
                    continue
                if str(prev.get("대상주소목록") or "").strip() != target_addr_str:
                    continue
                if str(prev.get("제어내용JSON") or "").strip() != ctrl_json_str:
                    continue
                req_raw = str(prev.get("요청일시") or "").strip()
                try:
                    req_dt = datetime.strptime(req_raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    if (now_dt - req_dt).total_seconds() <= 15:
                        prev_id = str(prev.get("명령ID") or "").strip()
                        return {
                            "ok": True,
                            "command_id": prev_id,
                            "status": "PENDING",
                            "target_count": len(clean_ids),
                            "deduplicated": True,
                            "message": f"동일 제어 명령이 이미 대기중입니다 ({prev_id})",
                        }
                except Exception:
                    pass
    except Exception:
        pass

    cmd_id = f"CMD-{now_dt.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:5].upper()}"
    row = {
        "명령ID": cmd_id,
        "요청일시": now_str,
        "요청자": (actor or "현장직원").strip(),
        "출처": "QuickCheck",
        "대상요약": (target_summary or f"{len(clean_ids)}대").strip()[:80],
        "대상주소목록": target_addr_str,
        "제어내용JSON": ctrl_json_str,
        "상태": "PENDING",
        "실행일시": "",
        "실행결과": "학원 PC(Ops Hub) 전달 대기중",
    }
    ok_a, msg_a = append_ws_row(SHEET_HVAC_QUEUE, row, columns=HVAC_QUEUE_COLUMNS)
    with _HVAC_SNAP_LOCK:
        _HVAC_SNAP_CACHE["ts"] = 0.0
    with _HVAC_CMD_SHORT_LOCK:
        _HVAC_CMD_SHORT_CACHE["ts"] = 0.0
        _HVAC_CMD_SHORT_CACHE["df"] = None
    return {
        "ok": bool(ok_a),
        "command_id": cmd_id,
        "status": "PENDING",
        "target_count": len(clean_ids),
        "message": f"원격 제어 명령 등록 완료 ({cmd_id} · {msg_a})",
    }


_HVAC_CMD_SHORT_LOCK = threading.Lock()
_HVAC_CMD_SHORT_CACHE: Dict[str, Any] = {"ts": 0.0, "df": None}
_HVAC_CMD_SHORT_TTL_SEC = 1.4


def get_hvac_command_status(command_id: str) -> Dict[str, Any]:
    cid = str(command_id or "").strip()
    now_mono = time.monotonic()
    with _HVAC_CMD_SHORT_LOCK:
        cached_df = _HVAC_CMD_SHORT_CACHE.get("df")
        if cached_df is not None and (now_mono - float(_HVAC_CMD_SHORT_CACHE.get("ts") or 0.0)) < _HVAC_CMD_SHORT_TTL_SEC:
            df = cached_df
        else:
            df = None
    if df is None:
        df = read_ws_df(SHEET_HVAC_QUEUE, HVAC_QUEUE_COLUMNS)
        with _HVAC_CMD_SHORT_LOCK:
            _HVAC_CMD_SHORT_CACHE["ts"] = time.monotonic()
            _HVAC_CMD_SHORT_CACHE["df"] = df
    if df is None or df.empty:
        return {"ok": False, "command_id": cid, "status": "UNKNOWN", "result": ""}
    sub = df[df["명령ID"].astype(str).str.strip() == cid]
    if sub.empty:
        return {"ok": False, "command_id": cid, "status": "NOT_FOUND", "result": ""}
    r = sub.iloc[-1].fillna("").to_dict()
    return {
        "ok": True,
        "command_id": cid,
        "status": str(r.get("상태") or "PENDING"),
        "executed_at": str(r.get("실행일시") or ""),
        "result": str(r.get("실행결과") or ""),
    }


def _save_hvac_schedules_df(df: pd.DataFrame) -> Tuple[bool, str]:
    clean = df.copy()
    for c in HVAC_SCHEDULES_COLUMNS:
        if c not in clean.columns:
            clean[c] = ""
    clean = clean[HVAC_SCHEDULES_COLUMNS].copy()
    if not clean.empty:
        return overwrite_ws_df(SHEET_HVAC_SCHEDULES, clean, HVAC_SCHEDULES_COLUMNS)
    _write_local_df(SHEET_HVAC_SCHEDULES, clean, HVAC_SCHEDULES_COLUMNS)
    bundle = get_google_bundle()
    if not bundle:
        return True, "로컬 예약목록 비우기 완료"
    sh = bundle["sh"]
    try:
        ws = _call_retry(lambda: sh.worksheet(SHEET_HVAC_SCHEDULES))
        old_vals = _call_retry(lambda: ws.get_all_values())
        if old_vals and len(old_vals) >= 2:
            _backup_csv(SHEET_HVAC_SCHEDULES, pd.DataFrame(old_vals[1:], columns=old_vals[0]))
        _call_retry(lambda: ws.clear())
        _call_retry(lambda: ws.update([HVAC_SCHEDULES_COLUMNS], value_input_option="USER_ENTERED"))
        return True, "예약목록 시트 초기화 완료"
    except Exception as exc:
        return True, f"로컬 저장 완료 ({exc})"


def load_hvac_user_schedules_mobile() -> List[Dict[str, Any]]:
    df = read_ws_df(SHEET_HVAC_SCHEDULES, HVAC_SCHEDULES_COLUMNS)
    if df is None or df.empty:
        return []
    rows = df.fillna("").to_dict(orient="records")
    return [r for r in rows if str(r.get("예약ID") or "").strip()]


def create_hvac_user_schedule_mobile(
    actor: str,
    title: str,
    repeat_type: str,
    target_date: str,
    exec_time: str,
    action_power: str,
    unit_ids: List[str],
    target_summary: str,
    mode: Optional[str] = None,
    settemp: Optional[float] = None,
    fanspeed: Optional[str] = None,
) -> Dict[str, Any]:
    clean_ids = [str(x).strip() for x in (unit_ids or []) if str(x).strip() and not _is_excluded_hvac_unit(str(x).strip())]
    if not clean_ids:
        return {"ok": False, "message": "예약 대상 에어컨을 선택해 주세요."}
    pwr = str(action_power or "OFF").strip().upper()
    if pwr not in ("ON", "OFF"):
        return {"ok": False, "message": f"동작은 ON 또는 OFF만 가능합니다: {action_power}"}
    m_t = re.match(r"^(\d{1,2}):(\d{2})$", str(exec_time or "").strip())
    if not m_t:
        return {"ok": False, "message": "실행 시각(HH:MM)을 확인해 주세요."}
    hh, mm = int(m_t.group(1)), int(m_t.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return {"ok": False, "message": "유효한 시각(00:00~23:59)을 입력해 주세요."}
    hhmm = f"{hh:02d}:{mm:02d}"
    rep = str(repeat_type or "매일").strip()
    if rep not in ("1회", "매일", "평일", "주말"):
        rep = "매일"
    d_str = (target_date or "").strip()[:10] if rep == "1회" else ""
    if rep == "1회" and not d_str:
        d_str = kst_now().strftime("%Y-%m-%d")
    temp_str = ""
    if settemp is not None:
        temp_str = f"{max(18.0, min(30.0, round(float(settemp) * 2.0) / 2.0)):.1f}"

    sid = f"SCH-{kst_now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    new_row = {
        "예약ID": sid,
        "예약명": (title or f"{target_summary} {hhmm} {pwr}").strip()[:60],
        "등록자": (actor or "현장직원").strip(),
        "출처": "QuickCheck",
        "반복구분": rep,
        "예약일자": d_str,
        "실행시각": hhmm,
        "동작": pwr,
        "운전모드": "" if not mode or str(mode).strip() in ("모드유지", "환기모드유지") else str(mode).strip(),
        "희망온도": temp_str,
        "풍량": "" if not fanspeed or str(fanspeed).strip() == "풍량유지" else str(fanspeed).strip(),
        "대상요약": (target_summary or f"{len(clean_ids)}대").strip()[:60],
        "대상주소목록": ",".join(clean_ids),
        "활성여부": "Y",
        "최근실행일시": "",
        "최근결과": "예약 대기",
    }
    cur_rows = load_hvac_user_schedules_mobile()
    cur_rows.insert(0, new_row)
    ok_s, msg_s = _save_hvac_schedules_df(pd.DataFrame(cur_rows))
    with _HVAC_SNAP_LOCK:
        _HVAC_SNAP_CACHE["ts"] = 0.0
    return {"ok": bool(ok_s), "schedule_id": sid, "schedule": new_row, "message": f"예약 등록 완료 ({sid} · {msg_s})"}


def toggle_hvac_user_schedule_mobile(schedule_id: str) -> Dict[str, Any]:
    sid = str(schedule_id or "").strip()
    cur_rows = load_hvac_user_schedules_mobile()
    found = False
    nxt_val = "Y"
    for r in cur_rows:
        if str(r.get("예약ID") or "").strip() == sid:
            cur_on = str(r.get("활성여부") or "Y").strip().upper() == "Y"
            nxt_val = "N" if cur_on else "Y"
            r["활성여부"] = nxt_val
            found = True
            break
    if not found:
        return {"ok": False, "message": f"예약({sid})을 찾을 수 없습니다."}
    ok_s, msg_s = _save_hvac_schedules_df(pd.DataFrame(cur_rows))
    with _HVAC_SNAP_LOCK:
        _HVAC_SNAP_CACHE["ts"] = 0.0
    return {"ok": bool(ok_s), "schedule_id": sid, "active": nxt_val == "Y", "message": f"{sid} → {'활성' if nxt_val == 'Y' else '중지'} ({msg_s})"}


def delete_hvac_user_schedule_mobile(schedule_id: str) -> Dict[str, Any]:
    sid = str(schedule_id or "").strip()
    cur_rows = load_hvac_user_schedules_mobile()
    nxt_rows = [r for r in cur_rows if str(r.get("예약ID") or "").strip() != sid]
    if len(nxt_rows) == len(cur_rows):
        return {"ok": False, "message": f"예약({sid})을 찾을 수 없습니다."}
    ok_s, msg_s = _save_hvac_schedules_df(pd.DataFrame(nxt_rows))
    with _HVAC_SNAP_LOCK:
        _HVAC_SNAP_CACHE["ts"] = 0.0
    return {"ok": bool(ok_s), "schedule_id": sid, "message": f"{sid} 삭제 완료 ({msg_s})"}
