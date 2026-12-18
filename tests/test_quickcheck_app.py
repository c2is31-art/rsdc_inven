"""
러셀대치 퀵체크(rsdc_inven_mobile) 핵심 엔드포인트 회귀 테스트 스위트.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd

QC_ROOT = Path(__file__).resolve().parent.parent
if str(QC_ROOT) not in sys.path:
    sys.path.insert(0, str(QC_ROOT))

from app import main as qc_main


class QuickCheckRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(qc_main.app)

    def test_health_and_api_health_both_return_200(self) -> None:
        r1 = self.client.get("/api/health")
        r2 = self.client.get("/health")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json().get("status"), "ok")
        self.assertEqual(r2.json().get("version"), qc_main.APP_VERSION)

    def test_visitor_kiosk_route_and_removed_instructor_parking(self) -> None:
        rv = self.client.get("/parking/visitor")
        self.assertEqual(rv.status_code, 200)
        ri = self.client.get("/parking/instructor")
        self.assertEqual(ri.status_code, 404)

    def test_parking_portal_auth_visitor_only_and_rejects_bad_pin(self) -> None:
        with patch.dict(os.environ, {"VISITOR_KIOSK_PIN": "1111"}):
            ok_resp = self.client.post("/api/parking-portal/auth", json={"pin": "1111"})
            self.assertEqual(ok_resp.status_code, 200)
            body = ok_resp.json()
            self.assertEqual(body.get("role"), "visitor_parking")
            self.assertEqual(body.get("allowed_ticket"), "1시간")

            bad_resp = self.client.post("/api/parking-portal/auth", json={"pin": "9999"})
            self.assertIn(bad_resp.status_code, (401, 403))

    def test_protected_endpoints_require_staff_auth(self) -> None:
        r_sched = self.client.get("/api/schedule/today")
        r_hvac = self.client.get("/api/hvac/status")
        r_port = self.client.get("/api/signage/portraits")
        self.assertEqual(r_sched.status_code, 401)
        self.assertEqual(r_hvac.status_code, 401)
        self.assertEqual(r_port.status_code, 401)

    def test_authenticated_portraits_and_schedule_endpoints(self) -> None:
        with patch.object(qc_main, "_verify_auth_credentials", return_value=True):
            r_port = self.client.get("/api/signage/portraits?token=test")
            self.assertEqual(r_port.status_code, 200)
            p_body = r_port.json()
            self.assertGreaterEqual(int(p_body.get("count", 0)), 80)

            sample_sched = {
                "ok": True,
                "target_date": "2027-01-02",
                "target_date_label": "1/2(토)",
                "today_count": 1,
                "live_count": 0,
                "slot_counts": {"오전": 1, "오후": 0, "저녁": 0},
                "floors": ["2층"],
                "classes": [],
                "empty_rooms_by_slot": {"오전": ["202호"], "오후": [], "저녁": []},
            }
            with patch.object(qc_main, "get_daily_classroom_schedule", return_value=sample_sched):
                r_sched = self.client.get("/api/schedule/today?target_date=2027-01-02&token=test")
                self.assertEqual(r_sched.status_code, 200)
                self.assertEqual(r_sched.json().get("target_date"), "2027-01-02")

    def test_hvac_snapshot_exposes_odu_fields(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-19 08:35:00",
                "주소_ID": "2F-6",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "201호",
                "기기명": "201-5",
                "기기유형": "실내기",
                "실외기": "odu[00]",
                "전원": "ON",
                "운전모드": "냉방",
                "현재온도(°C)": "24.0",
                "설정온도(°C)": "22.0",
                "풍량": "강",
                "잠금": "",
                "상태": "🟢 정상",
            }
        ])
        with patch.object(sheets_service, "read_ws_df", return_value=sample_rows):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)
        self.assertIn("odu[00]", snap.get("odus", []))
        self.assertEqual(snap["units"][0]["odu"], "odu[00]")
        self.assertEqual(snap["groups"][0]["odus"], ["odu[00]"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
