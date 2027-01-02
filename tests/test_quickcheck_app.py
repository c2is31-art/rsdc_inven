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
        self.assertEqual(snap["groups"][0]["indoor_total"], 1)
        self.assertEqual(snap["groups"][0]["indoor_on_count"], 1)
        self.assertEqual(snap["groups"][0]["indoor_unit_ids"], ["2F-6"])

    def test_enqueue_hvac_command_deduplicates_recent_pending(self) -> None:
        from app import sheets_service

        now_str = sheets_service.kst_now().strftime("%Y-%m-%d %H:%M:%S")
        existing_q = pd.DataFrame([
            {
                "명령ID": "CMD-EXISTING-1",
                "요청일시": now_str,
                "요청자": "송재륭",
                "출처": "QuickCheck",
                "대상요약": "2층 202호 OFF",
                "대상주소목록": "2F-0,2F-1",
                "제어내용JSON": '{"power": "OFF"}',
                "상태": "PENDING",
                "실행일시": "",
                "실행결과": "대기중",
            }
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=existing_q),
            patch.object(sheets_service, "append_ws_row", side_effect=AssertionError("중복 명령은 append하면 안 됩니다")),
        ):
            res = sheets_service.enqueue_hvac_remote_command(
                actor="송재륭",
                target_summary="2층 202호 OFF",
                unit_ids=["2F-0", "2F-1"],
                power="OFF",
            )
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("deduplicated"))
        self.assertEqual(res["command_id"], "CMD-EXISTING-1")

    def test_hvac_snapshot_natural_floor_order_and_mixed_device_counts(self) -> None:
        from app import sheets_service

        rows = pd.DataFrame([
            {"갱신일시": "2026-12-31 14:00:00", "주소_ID": "B-1", "컨트롤러": "별관", "층": "별관", "그룹명": "602교무실", "기기명": "별관 602 교무실 전열", "기기유형": "전열교환기", "실외기": "전열교환기", "전원": "OFF", "운전모드": "전열환기", "현재온도(°C)": "21.0", "설정온도(°C)": "22.0", "풍량": "중", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2026-12-31 14:00:00", "주소_ID": "5F-1", "컨트롤러": "5층", "층": "5층", "그룹명": "1관", "기기명": "5층 1관 1호", "기기유형": "실내기", "실외기": "odu[01]", "전원": "ON", "운전모드": "난방", "현재온도(°C)": "22.0", "설정온도(°C)": "24.0", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2026-12-31 14:00:00", "주소_ID": "2F-1", "컨트롤러": "2층", "층": "2층", "그룹명": "201호", "기기명": "2층 201호 1호", "기기유형": "실내기", "실외기": "odu[00]", "전원": "ON", "운전모드": "난방", "현재온도(°C)": "21.0", "설정온도(°C)": "25.0", "풍량": "강", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2026-12-31 14:00:00", "주소_ID": "2F-2", "컨트롤러": "2층", "층": "2층", "그룹명": "201호", "기기명": "2층 201호 전열", "기기유형": "전열교환기", "실외기": "전열교환기", "전원": "OFF", "운전모드": "전열환기", "현재온도(°C)": "21.0", "설정온도(°C)": "22.0", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2026-12-31 14:00:00", "주소_ID": "B-2", "컨트롤러": "별관", "층": "별관", "그룹명": "602교무실", "기기명": "별관 602 교무실 에어컨", "기기유형": "실내기", "실외기": "odu[02]", "전원": "ON", "운전모드": "난방", "현재온도(°C)": "22.0", "설정온도(°C)": "24.0", "풍량": "중", "잠금": "", "상태": "🟢 정상"},
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)
        self.assertEqual(snap["floors"], ["2층", "5층", "별관"])
        self.assertEqual([g["floor"] for g in snap["groups"]], ["2층", "5층", "별관"])
        g201 = next(g for g in snap["groups"] if g["floor"] == "2층")
        self.assertEqual(g201["indoor_total"], 1)
        self.assertEqual(g201["vent_total"], 1)

    def test_parking_my_status_exposes_pending_delete_flag(self) -> None:
        from app import sheets_service

        pk_df = pd.DataFrame([
            {
                "슬롯번호": "10",
                "구분": "강사",
                "차주명": "테스트강사",
                "차량번호": "12가3456",
                "등록일_최근변경일": "2026-12-01",
                "비고": "",
                "삭제예정": "Y",
            }
        ])
        req_df = pd.DataFrame(columns=sheets_service.PARKING_REQUEST_COLUMNS)

        def fake_read(title: str, cols: list) -> pd.DataFrame:
            return pk_df if title == sheets_service.SHEET_PARKING_MASTER else req_df

        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "read_ws_df", side_effect=fake_read),
        ):
            r = self.client.get("/api/parking/my-status?name=테스트강사&token=test")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body["registered"]), 1)
        self.assertEqual(body["registered"][0]["삭제예정"], "Y")

    def test_schedule_special_parking_status_and_plate_guards(self) -> None:
        from app import sheets_service

        sample_rows = [
            {
                "날짜": "1/2(토)",
                "시간대구분": "오전",
                "층": "2층",
                "강의실": "201호",
                "강의실_표준": "201호",
                "과목": "영어",
                "선생님": "정규보유T",
                "수업시간": "09:00-12:30",
                "비고": "",
            },
            {
                "날짜": "1/2(토)",
                "시간대구분": "오후",
                "층": "6층",
                "강의실": "601호",
                "강의실_표준": "601호",
                "과목": "영어",
                "선생님": "정규보유T",
                "수업시간": "13:30-17:00",
                "비고": "고2 특강",
            },
            {
                "날짜": "1/2(토)",
                "시간대구분": "오후",
                "층": "6층",
                "강의실": "602호",
                "강의실_표준": "602호",
                "과목": "국어",
                "선생님": "미등록정규T",
                "수업시간": "14:00-17:30",
                "비고": "",
            },
            {
                "날짜": "1/2(토)",
                "시간대구분": "저녁",
                "층": "7층",
                "강의실": "701호",
                "강의실_표준": "701호",
                "과목": "수학",
                "선생님": "순수특강T",
                "수업시간": "18:00-21:30",
                "비고": "고1 특강",
            },
        ]
        pk_df = pd.DataFrame([
            {"슬롯번호": "1", "구분": "강사", "차주명": "정규보유T", "차량번호": "11가1111", "등록일_최근변경일": "", "비고": "", "삭제예정": ""}
        ])
        sp_df = pd.DataFrame(columns=sheets_service.SPEC_TEACHER_COLUMNS)
        log_df = pd.DataFrame(columns=sheets_service.SPEC_LOG_COLUMNS)

        def fake_read(title: str, cols: list) -> pd.DataFrame:
            if title == sheets_service.SHEET_PARKING_MASTER:
                return pk_df
            if title == sheets_service.SHEET_SPEC_TEACHERS:
                return sp_df
            if title == sheets_service.SHEET_SPEC_LOGS:
                return log_df
            return pd.DataFrame(columns=cols)

        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "load_signage_schedule_rows", return_value=(sample_rows, "test", "2027-01-02")),
            patch.object(sheets_service, "read_ws_df", side_effect=fake_read),
            patch.object(sheets_service, "get_hvac_mobile_snapshot", return_value={"room_hvac_map": {}}),
        ):
            r_sched = self.client.get("/api/schedule/today?target_date=2027-01-02&token=test")
            self.assertEqual(r_sched.status_code, 200)
            sbody = r_sched.json()
            self.assertEqual(sbody["special_parking_summary"]["target_teachers"], 1)
            self.assertEqual(sbody["special_parking_summary"]["no_plate"], 1)
            classes = sbody["classes"]
            self.assertEqual(classes[1]["parking_info"]["eligibility"], "regular_parked")
            self.assertFalse(classes[1]["parking_info"]["can_register"])
            self.assertEqual(classes[2]["parking_info"]["eligibility"], "regular_unregistered")
            self.assertTrue(classes[2]["parking_info"]["can_register"])
            self.assertEqual(classes[3]["parking_info"]["eligibility"], "pure_special")
            self.assertEqual(classes[3]["parking_info"]["status"], "no_plate")

            r_block = self.client.post(
                "/api/parking/special-teacher/plate",
                headers={"X-RSDC-Auth": "tok"},
                json={"teacher_name": "정규보유T", "plate": "22나2222", "actor": "송재륭"},
            )
            self.assertEqual(r_block.status_code, 400)

            with patch.object(sheets_service, "overwrite_ws_df", return_value=(True, "ok")) as mock_ow:
                r_reg_fb = self.client.post(
                    "/api/parking/special-teacher/plate",
                    headers={"X-RSDC-Auth": "tok"},
                    json={"teacher_name": "미등록정규T", "plate": "44라4444", "subject": "국어", "actor": "송재륭"},
                )
                r_ok = self.client.post(
                    "/api/parking/special-teacher/plate",
                    headers={"X-RSDC-Auth": "tok"},
                    json={"teacher_name": "순수특강T", "plate": "33다3333", "subject": "수학", "actor": "송재륭"},
                )
            self.assertEqual(r_reg_fb.status_code, 200)
            self.assertEqual(r_reg_fb.json()["last4"], "4444")
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json()["last4"], "3333")
            self.assertEqual(mock_ow.call_count, 2)

    def test_signage_portraits_merges_gsheet_rows(self) -> None:
        from app import sheets_service

        mock_df = pd.DataFrame([
            {
                "강사명": "신규테스트강사",
                "is_group": "N",
                "data_uri": "data:image/webp;base64,UklGRh4AAABXRUJQ",
                "수정일시": "2026-12-20 20:00:00",
            }
        ])
        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "read_ws_df", return_value=mock_df),
        ):
            r = self.client.get("/api/signage/portraits?refresh=true&token=test")
        self.assertEqual(r.status_code, 200)
        p_body = r.json()
        self.assertIn("신규테스트강사", p_body.get("portraits", {}))

    def test_hvac_snapshot_idle_classroom_ids_and_error_guide(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-19 08:35:00",
                "주소_ID": "2F-1",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "201호",
                "기기명": "201-1",
                "기기유형": "실내기",
                "실외기": "odu[00]",
                "전원": "ON",
                "운전모드": "냉방",
                "현재온도(°C)": "24.0",
                "설정온도(°C)": "22.0",
                "풍량": "강",
                "잠금": "",
                "상태": "🟢 정상",
            },
            {
                "갱신일시": "2026-12-19 08:35:00",
                "주소_ID": "2F-2",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "202호",
                "기기명": "202-1",
                "기기유형": "실내기",
                "실외기": "odu[00]",
                "전원": "ON",
                "운전모드": "냉방",
                "현재온도(°C)": "25.0",
                "설정온도(°C)": "22.0",
                "풍량": "강",
                "잠금": "",
                "상태": "🚨 오류(CH05)",
            },
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=({"202호"}, True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)
        self.assertEqual(snap["idle_on_unit_ids"], ["2F-1"])
        self.assertEqual(snap["idle_on_rooms"], ["201호"])
        err_u = [u for u in snap["units"] if u["id"] == "2F-2"][0]
        self.assertEqual(err_u["error_guide"]["code"], "CH05")

    def test_teacher_setup_guide_aliases_subject_and_checklist_endpoint(self) -> None:
        from app import sheets_service
        import tempfile

        bundle = sheets_service._load_bundled_setup_notes()
        self.assertGreaterEqual(len(bundle.get("records", [])), 75)

        # 1) 과목 구분 검증: 최인호 국어 vs 논술
        g_kor = sheets_service.build_teacher_setup_guide("최인호", "국어", bundle)
        self.assertIn("마이크 볼륨", g_kor["raw_note"])
        g_essay = sheets_service.build_teacher_setup_guide("최인호", "인문논술", bundle)
        self.assertIn("빔/노트북 세팅", g_essay["raw_note"])

        # 2) 별칭 및 팀강의 병합 검증: 현돌(임수민) / 이현호 / 이기상·어준규
        g_hd = sheets_service.build_teacher_setup_guide("현돌(임수민)", "통합사회", bundle)
        self.assertTrue(g_hd["matched"])
        self.assertIn("지우개 5개", g_hd["raw_note"])
        g_ih = sheets_service.build_teacher_setup_guide("이현호", "국어", bundle)
        self.assertTrue(g_ih["matched"])
        self.assertFalse(g_ih["has_special"])  # '-' -> 기본 세팅만
        g_team = sheets_service.build_teacher_setup_guide("이기상·어준규", "통합사회", bundle)
        self.assertIn("[이기상]", g_team["raw_note"])
        self.assertIn("[어준규]", g_team["raw_note"])
        self.assertTrue(g_team["needs_hvac_ac"])

        # 3) 기본 품목 자동 제외/유지 규칙 검증: 김기현(빔·노트북X & 개인분필) vs 윤지영(개인노트북)
        g_kkh = sheets_service.build_teacher_setup_guide("김기현", "수학", bundle)
        excl_kkh = {x["id"] for x in g_kkh["base_items"] if x["excluded"]}
        self.assertEqual(excl_kkh, {"base_beam", "base_chalk"})
        g_yjy = sheets_service.build_teacher_setup_guide("윤지영", "국어", bundle)
        excl_yjy = {x["id"] for x in g_yjy["base_items"] if x["excluded"]}
        self.assertEqual(excl_yjy, {"base_chalk"})  # 개인노트북은 빔/리모컨 등 나머지 세팅 유지

        # 4) 세팅 완료 저장 API 및 일일 시간표 연동 검증 (임시 로컬 JSON 격리)
        with tempfile.TemporaryDirectory() as tmpd:
            tmp_logs = Path(tmpd) / "class_setup_logs.json"
            with (
                patch.dict(
                    sheets_service.LOCAL_FILE_MAP,
                    {sheets_service.SHEET_CLASS_SETUP_LOGS: tmp_logs},
                ),
                patch.object(sheets_service, "get_google_bundle", return_value=None),
                patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            ):
                resp = self.client.post(
                    "/api/schedule/setup-complete",
                    headers={"X-RSDC-Auth": "test"},
                    json={
                        "target_date": "2027-01-03",
                        "time_slot": "오전",
                        "class_time": "09:00-12:30",
                        "room": "601호",
                        "teacher_name": "현돌(임수민)",
                        "subject": "통합사회",
                        "actor": "홍길동",
                        "completed": True,
                        "checked_items": ["base_beam", "sp_0"],
                        "memo": "세팅 이상무",
                    },
                )
                self.assertEqual(resp.status_code, 200)
                st_out = resp.json().get("setup_status", {})
                self.assertTrue(st_out.get("completed"))
                self.assertEqual(st_out.get("actor"), "홍길동")

                s_map = sheets_service.load_class_setup_status_map("2027-01-03")
                sid = sheets_service._make_class_setup_id("2027-01-03", "601호", "09:00-12:30", "현돌(임수민)")
                self.assertIn(sid, s_map)
                self.assertTrue(s_map[sid]["completed"])

    def test_daily_audit_floors_exclude_baja_and_6f_include_5f_warehouse(self) -> None:
        from app import sheets_service

        self.assertEqual(sheets_service.AUDIT_FLOOR_COLUMNS, ["2F", "5층 창고", "7F"])
        self.assertEqual(
            sheets_service.parse_audit_target_floors("2F, 5층 창고, 6F, 7F, 바자관"),
            ["2F", "5층 창고", "7F"],
        )

        mock_master = pd.DataFrame([
            {
                "품목ID": "ITM-TEST-1",
                "카테고리": "화장실",
                "품목명": "핸드타월",
                "보관장소": "5층 창고",
                "실사_입력단위": "박스+낱개 병행",
                "박스_단위명": "박스",
                "낱개_단위명": "팩",
                "박스당_입수량": 20,
                "현재고_총낱개환산": 25,
                "현재고_합계": 25,
                "2F_재고": 5,
                "5층창고_재고": 10,
                "6F_재고": 3,
                "7F_재고": 7,
                "바자관_재고": 0,
                "안전재고_기준": 5,
                "현장앱_노출": "TRUE",
                "조교_일일마감실사": "TRUE",
                "실사_대상층": "2F, 5층 창고, 6F, 7F, 바자관",
            }
        ])
        mock_empty = pd.DataFrame()
        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "read_ws_df", side_effect=[mock_master, mock_empty, mock_empty, mock_empty]),
            patch.object(sheets_service, "load_config_map", return_value={}),
        ):
            r_boot = self.client.get("/api/bootstrap?token=test")
        self.assertEqual(r_boot.status_code, 200)
        body = r_boot.json()
        self.assertEqual(body["floors"], ["2F", "5층 창고", "7F"])
        self.assertEqual(body["audit_floors"], ["2F", "5층 창고", "7F"])
        audit_floors_seen = [it["floor"] for it in body["audit_items"]]
        self.assertEqual(audit_floors_seen, ["2F", "5층 창고", "7F"])
        self.assertNotIn("6F", audit_floors_seen)
        self.assertNotIn("바자관", audit_floors_seen)

        # 마감실사 제출 시 5층 창고 -> 5층창고_재고 반영 및 6F/바자관 무시 검증
        saved_sheets = {}
        def _fake_overwrite(sheet_name, df, cols):
            saved_sheets[sheet_name] = df.copy()
            return True, "ok"

        with (
            patch.object(sheets_service, "read_ws_df", side_effect=[mock_empty, mock_master]),
            patch.object(sheets_service, "overwrite_ws_df", side_effect=_fake_overwrite),
            patch.object(sheets_service, "load_config_map", return_value={}),
            patch.object(sheets_service, "send_dooray_message", return_value=(True, "ok")),
        ):
            sub_res = sheets_service.submit_daily_audit_payload(
                auditor_name="홍길동",
                target_floors=["5층 창고", "6F", "바자관"],
                entries=[
                    {
                        "floor": "5층 창고",
                        "품목ID": "ITM-TEST-1",
                        "품목명": "핸드타월",
                        "실사_입력단위": "박스+낱개 병행",
                        "박스당_입수량": 20,
                        "박스_단위명": "박스",
                        "낱개_단위명": "팩",
                        "금일마감_박스": 1,
                        "금일마감_낱개": 2,
                        "전일마감수량": 10,
                        "금일입고량": 0,
                        "안전재고_기준": 5,
                    },
                    {
                        "floor": "바자관",
                        "품목ID": "ITM-TEST-1",
                        "품목명": "핸드타월",
                        "실사_입력단위": "낱개 전용",
                        "금일마감_박스": 0,
                        "금일마감_낱개": 99,
                        "전일마감수량": 0,
                        "금일입고량": 0,
                    },
                ],
            )
        self.assertTrue(sub_res["ok"])
        self.assertEqual(sub_res["count"], 1)
        m_saved = saved_sheets[sheets_service.SHEET_MASTER]
        self.assertEqual(int(m_saved.iloc[0]["5층창고_재고"]), 22)
        self.assertEqual(int(m_saved.iloc[0]["바자관_재고"]), 0)

    def test_hvac_snapshot_supports_3f_4f_samsung_dms2_units(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-22 21:25:00",
                "주소_ID": "34F-11.00.00",
                "컨트롤러": "3·4층 삼성 DMS2",
                "층": "3층",
                "그룹명": "3층 로비·사무실",
                "기기명": "담임사무실1",
                "기기유형": "실내기",
                "실외기": "DMS-11.00",
                "전원": "OFF",
                "운전모드": "난방",
                "현재온도(°C)": "18.2",
                "설정온도(°C)": "24.0",
                "풍량": "자동",
                "잠금": "잠금없음",
                "상태": "🔴 오류(E163)",
            },
            {
                "갱신일시": "2026-12-22 21:25:00",
                "주소_ID": "34F-11.06.09",
                "컨트롤러": "3·4층 삼성 DMS2",
                "층": "4층",
                "그룹명": "4-3관",
                "기기명": "4-3관 BC열 앞",
                "기기유형": "실내기",
                "실외기": "DMS-11.06",
                "전원": "ON",
                "운전모드": "난방",
                "현재온도(°C)": "23.5",
                "설정온도(°C)": "24.0",
                "풍량": "약",
                "잠금": "잠금없음",
                "상태": "🟢 정상",
            },
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)

        self.assertEqual(snap["floors"], ["3층", "4층"])
        self.assertEqual(snap["total"], 2)
        err_u = [u for u in snap["units"] if u["id"] == "34F-11.00.00"][0]
        self.assertEqual(err_u["error_guide"]["code"], "E163")
        self.assertIn("EEPROM", err_u["error_guide"]["title"])

    def test_hvac_offline_units_preserved_without_false_error(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-22 22:00:00",
                "주소_ID": "67F-10",
                "컨트롤러": "5·6·7층 AC SMART",
                "층": "6층",
                "그룹명": "601호",
                "기기명": "601-1",
                "기기유형": "실내기",
                "실외기": "ODU[06]",
                "전원": "-",
                "운전모드": "-",
                "현재온도(°C)": "",
                "설정온도(°C)": "",
                "풍량": "-",
                "잠금": "잠금없음",
                "상태": "🔴 연결불가 (AC SMART 로그인 인증 실패)",
            }
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)

        self.assertEqual(snap["floors"], ["6층"])
        self.assertEqual(snap["total"], 1)
        u0 = snap["units"][0]
        self.assertTrue(u0["is_offline"])
        self.assertFalse(u0["is_error"])
        self.assertEqual(snap["groups"][0]["err_count"], 0)

    def test_hvac_snapshot_supports_567f_ac_ez_touch_erv_units(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-23 12:55:00",
                "주소_ID": "67FE-0",
                "컨트롤러": "5·6·7층 전열교환기 (AC Ez Touch)",
                "층": "5층",
                "그룹명": "5-1관",
                "기기명": "5층5-1관",
                "기기유형": "전열교환기",
                "실외기": "VENT",
                "전원": "ON",
                "운전모드": "난방",
                "현재온도(°C)": "19.5",
                "설정온도(°C)": "18.0",
                "풍량": "파워",
                "잠금": "잠금없음",
                "상태": "🟢 정상",
            },
            {
                "갱신일시": "2026-12-23 12:55:00",
                "주소_ID": "67FE-22",
                "컨트롤러": "5·6·7층 전열교환기 (AC Ez Touch)",
                "층": "7층",
                "그룹명": "702호",
                "기기명": "702호강의실",
                "기기유형": "전열교환기",
                "실외기": "VENT",
                "전원": "ON",
                "운전모드": "난방",
                "현재온도(°C)": "17.5",
                "설정온도(°C)": "18.0",
                "풍량": "약",
                "잠금": "잠금없음",
                "상태": "🔴 오류(10)",
            },
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)

        self.assertEqual(snap["floors"], ["5층", "7층"])
        self.assertEqual(snap["total"], 2)
        self.assertEqual(snap["groups"][0]["vent_total"], 1)
        self.assertEqual(snap["units"][1]["error_guide"]["code"], "CH10")

    def test_hvac_snapshot_annex_does_not_collide_with_main_rooms(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-23 13:55:00",
                "주소_ID": "ANNEX-I-0",
                "컨트롤러": "별관 (AC Ez Touch)",
                "층": "별관",
                "그룹명": "별관 601호",
                "기기명": "601-1",
                "기기유형": "실내기",
                "실외기": "ODU_00",
                "전원": "OFF",
                "운전모드": "난방",
                "현재온도(°C)": "20.5",
                "설정온도(°C)": "22.0",
                "풍량": "약",
                "잠금": "잠금없음",
                "상태": "🟢 정상",
            },
            {
                "갱신일시": "2026-12-23 13:55:00",
                "주소_ID": "ANNEX-V-204",
                "컨트롤러": "별관 (AC Ez Touch)",
                "층": "별관",
                "그룹명": "별관 환기 601호",
                "기기명": "환601-1",
                "기기유형": "전열교환기",
                "실외기": "VENT",
                "전원": "OFF",
                "운전모드": "난방",
                "현재온도(°C)": "19.5",
                "설정온도(°C)": "18.0",
                "풍량": "약",
                "잠금": "잠금없음",
                "상태": "🟢 정상",
            },
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)

        self.assertEqual(snap["floors"], ["별관"])
        self.assertEqual(snap["total"], 2)
        self.assertNotIn("601호", snap["room_hvac_map"])
        vent_u = [u for u in snap["units"] if u["id"] == "ANNEX-V-204"][0]
        self.assertEqual(vent_u["odu"], "전열교환기")

    def test_hvac_snapshot_separates_indoor_and_vent_ids_in_mixed_room(self) -> None:
        from app import sheets_service

        sample_rows = pd.DataFrame([
            {
                "갱신일시": "2026-12-23 18:20:00",
                "주소_ID": "2F-1",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "2층 201호",
                "기기명": "201-1",
                "기기유형": "실내기",
                "실외기": "odu[00]",
                "전원": "ON",
                "운전모드": "난방",
                "현재온도(°C)": "22.0",
                "설정온도(°C)": "24.0",
                "풍량": "중",
                "잠금": "",
                "상태": "🟢 정상",
            },
            {
                "갱신일시": "2026-12-23 18:20:00",
                "주소_ID": "2F-V1",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "2층 201호",
                "기기명": "201환기-1",
                "기기유형": "전열교환기",
                "실외기": "전열교환기",
                "전원": "OFF",
                "운전모드": "전열환기",
                "현재온도(°C)": "21.0",
                "설정온도(°C)": "22.0",
                "풍량": "약",
                "잠금": "",
                "상태": "🟢 정상",
            },
        ])
        with (
            patch.object(sheets_service, "read_ws_df", return_value=sample_rows),
            patch.object(sheets_service, "_get_occupied_classroom_rooms", return_value=(set(), True)),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)

        grp = snap["groups"][0]
        self.assertEqual(grp["indoor_total"], 1)
        self.assertEqual(grp["vent_total"], 1)
        self.assertEqual(grp["indoor_unit_ids"], ["2F-1"])
        self.assertEqual(grp["vent_unit_ids"], ["2F-V1"])

        app_js = (QC_ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("buildIndoorControls", app_js)
        self.assertIn("buildVentControls", app_js)
        self.assertIn("hvacVentModeSel_", app_js)
        self.assertIn("hvacVentFanSel_", app_js)

    def test_setup_modal_one_tap_hvac_live_check_and_uninit_audit_filter(self) -> None:
        from app import sheets_service

        app_js = (QC_ROOT / "static" / "app.js").read_text(encoding="utf-8")
        idx_html = (QC_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("btnSetupSaveAndHvacOn", idx_html)
        self.assertIn("btnSetupSaveAndHvacOn", app_js)
        self.assertIn("sp_live_stream", app_js)

        ss_src = (QC_ROOT / "app" / "sheets_service.py").read_text(encoding="utf-8")
        # transfer_adds 후 합산은 5개 층 전체(STOCK_FLOOR_COLUMNS)를 사용해야 함
        self.assertNotIn("for f in FLOOR_COLUMNS)", ss_src)

        sample_m = pd.DataFrame([
            {
                "품목ID": "ITM-001", "카테고리": "강의실", "품목명": "A4용지", "단위": "권",
                "보관장소": "7층", "실사_입력단위": "박스+낱개 병행", "박스_단위명": "박스",
                "낱개_단위명": "권", "박스당_입수량": 5, "2F_재고": 0, "5층창고_재고": 0,
                "6F_재고": 0, "7F_재고": 0, "바자관_재고": 0, "안전재고_기준": 5,
                "현장앱_노출": True, "조교_일일마감실사": True, "실사_대상층": "5층 창고, 7F",
            },
            {
                "품목ID": "ITM-022", "카테고리": "화장실", "품목명": "요석제거제", "단위": "통",
                "보관장소": "5층 창고", "실사_입력단위": "낱개 전용", "박스_단위명": "박스",
                "낱개_단위명": "통", "박스당_입수량": 1, "2F_재고": 0, "5층창고_재고": 0,
                "6F_재고": 0, "7F_재고": 0, "바자관_재고": 0, "안전재고_기준": 2,
                "현장앱_노출": True, "조교_일일마감실사": True, "실사_대상층": "5층 창고",
            },
        ])
        sent_payloads = []
        with (
            patch.object(sheets_service, "read_ws_df", side_effect=[pd.DataFrame(), sample_m, pd.DataFrame()]),
            patch.object(sheets_service, "overwrite_ws_df", return_value=(True, "ok")),
            patch.object(sheets_service, "load_config_map", return_value={"weekday_deadline": "22:30"}),
            patch.object(sheets_service, "get_hvac_mobile_snapshot", return_value={"units": []}),
            patch.object(sheets_service, "send_dooray_message", side_effect=lambda **kw: sent_payloads.append(kw) or (True, "ok")),
        ):
            res = sheets_service.submit_daily_audit_payload(
                "조교테스터",
                ["5층 창고"],
                [{"floor": "5층 창고", "품목명": "요석제거제", "실사_입력단위": "낱개 전용", "박스당_입수량": 1, "금일마감_박스": 0, "금일마감_낱개": 0, "전일마감수량": 0, "안전재고_기준": 2}],
            )
        self.assertTrue(res["ok"])
        self.assertTrue(sent_payloads)
        self.assertIn("초기 실재고 미입력 `2종`", sent_payloads[0]["body"])
        self.assertNotIn("A4용지**", sent_payloads[0]["body"])

    def test_ticket_photo_persists_to_sheet_store_and_hydrates_after_wipe(self) -> None:
        from PIL import Image
        import io as _io
        import tempfile
        from unittest.mock import MagicMock
        from app import sheets_service

        # 1) 테스트 JPEG 생성
        im = Image.new("RGB", (1200, 900), color=(40, 120, 210))
        buf = _io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
        raw_jpg = buf.getvalue()

        fake_rows: list[list[str]] = [list(sheets_service.TICKET_PHOTO_COLUMNS)]

        class _FakeWS:
            def get_all_values(self):
                return fake_rows

            def update(self, values, value_input_option=None):
                fake_rows.clear()
                fake_rows.extend(values)

            def append_row(self, row, value_input_option=None):
                fake_rows.append(row)

        fake_ws = _FakeWS()
        fake_sh = MagicMock()
        fake_sh.worksheet.return_value = fake_ws
        fake_drive = MagicMock()
        fake_drive.files.return_value.create.return_value.execute.side_effect = RuntimeError("storageQuotaExceeded")

        with tempfile.TemporaryDirectory() as tmpd:
            tmp_up = Path(tmpd) / "uploads"
            tmp_ops = Path(tmpd) / "ops_photos"
            sheets_service._PHOTO_MEM_CACHE.clear()
            with (
                patch.object(sheets_service, "UPLOAD_DIR", tmp_up),
                patch.object(sheets_service, "OPS_PHOTO_DIR", tmp_ops),
                patch.object(sheets_service, "get_google_bundle", return_value={"sh": fake_sh, "drive": fake_drive}),
                patch.object(sheets_service, "load_config_map", return_value={}),
            ):
                url = sheets_service.save_uploaded_photo(raw_jpg, "fault.jpg", prefix="fault")
                self.assertTrue(url.startswith("/api/uploads/fault_"))
                fname = url.rsplit("/", 1)[-1]
                self.assertTrue((tmp_up / fname).is_file())
                self.assertEqual(len(fake_rows), 2)

                # Render 재배포로 로컬 디스크 + 메모리 캐시가 모두 날아간 상황 시뮬레이션
                (tmp_up / fname).unlink()
                sheets_service._PHOTO_MEM_CACHE.clear()
                self.assertFalse((tmp_up / fname).is_file())

                r_up = self.client.get(url)
                self.assertEqual(r_up.status_code, 200)
                self.assertEqual(r_up.headers.get("content-type"), "image/jpeg")
                self.assertTrue((tmp_up / fname).is_file())

                # Ops Hub 완료사진(/api/ops-photos/...) 역시 동일 시트 DB에서 서빙 가능해야 함
                r_ops = self.client.get(f"/api/ops-photos/{fname}")
                self.assertEqual(r_ops.status_code, 200)

    def test_quickcheck_brand_logo_and_pwa_icons_served(self) -> None:
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("quickcheck-logo.png", r_html.text)
        for p in ("/static/icons/quickcheck-logo.png", "/static/icons/icon-192.png", "/static/icons/icon-512.png"):
            r_ic = self.client.get(p)
            self.assertEqual(r_ic.status_code, 200)
            self.assertGreater(len(r_ic.content), 5000)

    def test_personal_drive_oauth_uploads_to_personal_folder(self) -> None:
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from app import sheets_service

        class _FakeExec:
            def __init__(self, payload):
                self._payload = payload

            def execute(self):
                return self._payload

        class _FakeFiles:
            def __init__(self):
                self.calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                return _FakeExec({"id": "drv_oauth_file_999"})

        class _FakePerms:
            def create(self, **kwargs):
                return _FakeExec({"id": "anyoneWithLink"})

        class _FakeDrive:
            def __init__(self):
                self._files = _FakeFiles()
                self._perms = _FakePerms()

            def files(self):
                return self._files

            def permissions(self):
                return self._perms

        fake_drive = _FakeDrive()
        fake_creds = SimpleNamespace(valid=True, refresh_token="1//fake_rtok")
        with tempfile.TemporaryDirectory() as td:
            tmp_up = Path(td) / "uploads"
            with (
                patch.object(sheets_service, "UPLOAD_DIR", tmp_up),
                patch.object(sheets_service, "save_photo_to_sheet_store", return_value=True),
                patch.object(sheets_service, "load_config_map", return_value={}),
                patch.dict(
                    os.environ,
                    {
                        "GOOGLE_DRIVE_OAUTH_CLIENT_ID": "cid.apps.googleusercontent.com",
                        "GOOGLE_DRIVE_OAUTH_CLIENT_SECRET": "csec",
                        "GOOGLE_DRIVE_OAUTH_REFRESH_TOKEN": "1//fake_rtok",
                    },
                    clear=False,
                ),
                patch.object(sheets_service.OAuthCredentials, "from_authorized_user_info", return_value=fake_creds),
                patch.object(sheets_service, "build", return_value=fake_drive),
            ):
                url = sheets_service.save_uploaded_photo(b"\xff\xd8\xff\xe0" + b"\x00" * 64, "test.jpg", prefix="fault")
                self.assertEqual(url, "https://drive.google.com/thumbnail?id=drv_oauth_file_999&sz=w1200")
                self.assertEqual(len(fake_drive._files.calls), 1)
                self.assertEqual(
                    fake_drive._files.calls[0]["body"]["parents"],
                    [sheets_service.DEFAULT_PERSONAL_DRIVE_FOLDER_ID],
                )

    def test_schedule_today_attaches_attendance_emails_and_aliases(self) -> None:
        from app import sheets_service

        bundle = sheets_service.load_teacher_attendance_emails(force_refresh=True)
        recs = bundle.get("records") or []
        self.assertGreater(len(recs), 70)

        # 별칭(미친국어 -> 이현호), 동명이인 구분(박소현 리아 vs 셀리나), 다중메일+조교, 특이사항, 공란
        ae_ih = sheets_service.build_teacher_attendance_email_info("이현호(미친국어)", "국어", bundle)
        self.assertTrue(ae_ih["has_email"])
        self.assertIn("johntl6666@naver.com", ae_ih["emails"])

        ae_lia = sheets_service.build_teacher_attendance_email_info("박소현(리아)", "영어", bundle)
        ae_sel = sheets_service.build_teacher_attendance_email_info("박소현(셀리나)", "영어", bundle)
        self.assertEqual(ae_lia["emails"], ["sohyun0350@gmail.com"])
        self.assertEqual(ae_sel["emails"], ["selina1263@naver.com"])

        ae_ms = sheets_service.build_teacher_attendance_email_info("이민수", "국어", bundle)
        self.assertEqual(len(ae_ms["emails"]), 3)
        self.assertIn("(조교)", ae_ms["display_emails"])

        ae_js = sheets_service.build_teacher_attendance_email_info("조정식", "영어", bundle)
        self.assertIn("중출전", ae_js["note"])

        ae_team = sheets_service.build_teacher_attendance_email_info("이기상·어준규", "통합사회", bundle)
        self.assertIn("minwoo7854@naver.com", ae_team["emails"])

        ae_kmc = sheets_service.build_teacher_attendance_email_info("강민철", "국어", bundle)
        self.assertTrue(ae_kmc["matched"])
        self.assertFalse(ae_kmc["has_email"])

        fake_rows = [
            {
                "날짜": "1/3(토)",
                "시간대구분": "오전",
                "수업시간": "09:00-12:00",
                "과목": "국어",
                "선생님": "이민수",
                "강의실": "601",
                "강의실_표준": "601호",
                "층": "6층",
                "비고": "",
            },
            {
                "날짜": "1/3(토)",
                "시간대구분": "오전",
                "수업시간": "09:00-12:00",
                "과목": "국어",
                "선생님": "이현호(미친국어)",
                "강의실": "602",
                "강의실_표준": "602호",
                "층": "6층",
                "비고": "",
            },
        ]
        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "load_signage_schedule_rows", return_value=(fake_rows, "mock", "2026-12-26")),
            patch.object(sheets_service, "read_ws_df", side_effect=lambda title, cols: pd.DataFrame(columns=cols)),
            patch.object(sheets_service, "get_hvac_mobile_snapshot", return_value={"room_hvac_map": {}}),
        ):
            r = self.client.get("/api/schedule/today?target_date=2027-01-03&token=test")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["attendance_email_summary"]["linked"], 2)
        c0, c1 = body["classes"][0], body["classes"][1]
        self.assertEqual(len(c0["attendance_email_info"]["emails"]), 3)
        self.assertEqual(c1["attendance_email_info"]["emails"], ["johntl6666@naver.com"])

    def test_privacy_policy_route_returns_200(self) -> None:
        r = self.client.get("/privacy")
        self.assertEqual(r.status_code, 200)
        self.assertIn("c2is31@gmail.com", r.text)
        self.assertIn("개인정보처리방침", r.text)

    def test_frontend_get_today_kst_iso_before_0900_kst(self) -> None:
        # 2026-12-27 08:54 KST (= 2026-12-26 23:54 UTC) 시점에 getTimezoneOffset() 이중 보정 없이 2026-12-27이 나와야 함
        import re
        from pathlib import Path

        js_txt = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text(encoding="utf-8")
        m = re.search(r"function getTodayKstIso[\s\S]*?\n  \}", js_txt)
        self.assertIsNotNone(m)
        body = m.group(0)
        self.assertNotIn("getTimezoneOffset", body)
        self.assertIn("9 * 3600000", body)

    def test_hvac_schedules_routes_and_controller_exposure(self) -> None:
        from app import main as qc_main
        from app import sheets_service

        # 1) 미인증 요청은 401 차단
        self.assertEqual(self.client.get("/api/hvac/schedules").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/hvac/schedules",
                json={"actor": "홍길동", "exec_time": "08:00", "action_power": "ON", "unit_ids": ["67F-1"]},
            ).status_code,
            401,
        )

        # 2) 스냅샷의 예약("ON"/"OFF") + controller_schedules 노출 검증
        snap_df = pd.DataFrame([
            {
                "갱신일시": "2026-12-31 21:00:00",
                "주소_ID": "2F-6",
                "컨트롤러": "2층 AC Manager 5",
                "층": "2층",
                "그룹명": "201호",
                "기기명": "201-1",
                "기기유형": "실내기",
                "실외기": "ODU-01",
                "전원": "ON",
                "운전모드": "냉방",
                "현재온도(°C)": "24.0",
                "설정온도(°C)": "23.0",
                "풍량": "강",
                "잠금": "",
                "상태": "🟢 정상",
                "예약": "ON",
            },
            {
                "갱신일시": "2026-12-31 21:00:00",
                "주소_ID": "67F-20",
                "컨트롤러": "5·6·7층 AC SMART",
                "층": "6층",
                "그룹명": "601호",
                "기기명": "601-환기1",
                "기기유형": "전열교환기",
                "실외기": "전열교환기-1",
                "전원": "OFF",
                "운전모드": "전열환기",
                "현재온도(°C)": "",
                "설정온도(°C)": "",
                "풍량": "중",
                "잠금": "",
                "상태": "🟢 정상",
                "예약": "OFF",
            },
        ])
        ctrl_df = pd.DataFrame([
            {
                "갱신일시": "2026-12-31 21:00:00",
                "컨트롤러": "2층 AC Manager 5",
                "호스트": "10.12.0.11",
                "예약내용": "[OFF] 22:30 실내기 OFF (2025-12-19~2100-01-01)",
                "상태": "동작",
            },
            {
                "갱신일시": "2026-12-31 21:00:00",
                "컨트롤러": "3·4층 삼성 DMS2",
                "호스트": "10.12.0.5",
                "예약내용": "[3층 윈터 공조기 가동] 08:30 ON · 22:00 OFF (2026-01-02~2026-12-31)",
                "상태": "동작",
            },
        ])

        store: list = []

        def _fake_read(title: str, cols: list) -> pd.DataFrame:
            if title == sheets_service.SHEET_HVAC_SNAPSHOT:
                return snap_df
            if title == sheets_service.SHEET_HVAC_CONTROLLER_SCHEDULES:
                return ctrl_df
            if title == sheets_service.SHEET_HVAC_SCHEDULES:
                return pd.DataFrame(store, columns=sheets_service.HVAC_SCHEDULES_COLUMNS) if store else pd.DataFrame(columns=sheets_service.HVAC_SCHEDULES_COLUMNS)
            return pd.DataFrame(columns=cols)

        with patch.object(sheets_service, "read_ws_df", side_effect=_fake_read):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)
        self.assertTrue(snap["units"][0]["scheduled"])
        self.assertFalse(snap["units"][1]["scheduled"])
        self.assertEqual(len(snap["controller_schedules"]), 2)
        self.assertEqual(snap["controller_schedules"][1]["controller"], "3·4층 삼성 DMS2")

        # 3) 사용자 예약 등록 · 조회 · 토글 · 삭제 CRUD (로컬 임시저장 모의)
        def _fake_save_df(df: pd.DataFrame):
            store.clear()
            if df is not None and not df.empty:
                store.extend(df.fillna("").to_dict(orient="records"))
            return True, "mock_saved"

        with (
            patch.object(qc_main, "_verify_auth_credentials", return_value=True),
            patch.object(sheets_service, "_save_hvac_schedules_df", side_effect=_fake_save_df),
            patch.object(sheets_service, "read_ws_df", side_effect=_fake_read),
        ):
            r_post = self.client.post(
                "/api/hvac/schedules",
                headers={"X-RSDC-Auth": "test"},
                json={
                    "actor": "송재룡",
                    "title": "6층 전열교환기 아침 가동",
                    "repeat_type": "평일",
                    "exec_time": "07:50",
                    "action_power": "ON",
                    "unit_ids": ["67F-20"],
                    "target_summary": "6층 전열교환기 전체",
                    "mode": "전열환기",
                    "fanspeed": "강",
                },
            )
            self.assertEqual(r_post.status_code, 200)
            created = r_post.json()["schedule"]
            sid = created["예약ID"]
            self.assertEqual(created["운전모드"], "전열환기")
            self.assertEqual(created["풍량"], "강")
            self.assertEqual(created["희망온도"], "")

            r_get = self.client.get("/api/hvac/schedules", headers={"X-RSDC-Auth": "test"})
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(len(r_get.json()["user_schedules"]), 1)
            self.assertEqual(len(r_get.json()["controller_schedules"]), 2)

            r_tog = self.client.post(f"/api/hvac/schedules/{sid}/toggle", headers={"X-RSDC-Auth": "test"})
            self.assertEqual(r_tog.status_code, 200)
            self.assertFalse(r_tog.json()["active"])

            r_del = self.client.delete(f"/api/hvac/schedules/{sid}", headers={"X-RSDC-Auth": "test"})
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(len(store), 0)

    def test_hvac_schedule_ui_elements_present(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        idx_html = (root / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        for eid in ("btnHvacOpenSchedule", "hvacSchedulesBox", "hvacScheduleModal", "hvacSchedVentOpts"):
            self.assertIn(eid, idx_html)
            self.assertIn(eid, app_js)
        self.assertIn("/static/app.js?v=5.0.35", idx_html)

    def test_auto_refresh_no_cache_headers_and_sw_versioning(self) -> None:
        from pathlib import Path

        for path in ("/", "/sw.js", "/manifest.json", "/api/health", "/parking"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, msg=f"path={path}")
            cc = res.headers.get("cache-control", "")
            self.assertIn("no-cache", cc, msg=f"path={path} headers={res.headers}")
            self.assertIn("no-store", cc, msg=f"path={path} headers={res.headers}")

        sw_res = self.client.get("/sw.js")
        self.assertIn("rsdc-inven-v5.0.35", sw_res.text)
        self.assertIn("RSDC_SW_ACTIVATED", sw_res.text)

        app_js = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text(encoding="utf-8")
        for sym in (
            "isServerNewerBuild",
            "triggerAutoUpdateReload",
            "checkHealthVersionAndReload",
            "rsdc_auto_reload_build_v1",
            "RSDC_SW_ACTIVATED",
            "visibilitychange",
            "pageshow",
        ):
            self.assertIn(sym, app_js)

    def test_hvac_mobile_grouping_split_and_batch_select_ui(self) -> None:
        from pathlib import Path
        from app import sheets_service

        rows = pd.DataFrame([
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "67F-27", "컨트롤러": "5·6·7층 AC SMART", "층": "6층", "그룹명": "6층강의실", "기기명": "601-1", "기기유형": "실내기", "실외기": "실외기4", "전원": "OFF", "운전모드": "냉방", "현재온도(°C)": "22", "설정온도(°C)": "23", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "67F-29", "컨트롤러": "5·6·7층 AC SMART", "층": "6층", "그룹명": "6층강의실", "기기명": "602-1", "기기유형": "실내기", "실외기": "실외기4", "전원": "OFF", "운전모드": "냉방", "현재온도(°C)": "22", "설정온도(°C)": "23", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "67F-31", "컨트롤러": "5·6·7층 AC SMART", "층": "6층", "그룹명": "6층강의실", "기기명": "603-1", "기기유형": "실내기", "실외기": "실외기4", "전원": "OFF", "운전모드": "냉방", "현재온도(°C)": "22", "설정온도(°C)": "23", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "67F-47", "컨트롤러": "5·6·7층 AC SMART", "층": "7층", "그룹명": "7층강의실", "기기명": "705", "기기유형": "실내기", "실외기": "실외기5", "전원": "ON", "운전모드": "냉방", "현재온도(°C)": "23", "설정온도(°C)": "23", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "67F-49", "컨트롤러": "5·6·7층 AC SMART", "층": "7층", "그룹명": "7층교무실", "기기명": "교무팀1", "기기유형": "실내기", "실외기": "실외기4", "전원": "OFF", "운전모드": "냉방", "현재온도(°C)": "22", "설정온도(°C)": "23", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "34F-12.00.01", "컨트롤러": "3·4층 삼성 DMS2", "층": "3층", "그룹명": "3층 전열교환기", "기기명": "3-1관01", "기기유형": "전열교환기", "실외기": "전열교환기", "전원": "OFF", "운전모드": "전열환기", "현재온도(°C)": "22", "설정온도(°C)": "22", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
            {"갱신일시": "2027-01-01 17:40:00", "주소_ID": "34F-13.00.04", "컨트롤러": "3·4층 삼성 DMS2", "층": "4층", "그룹명": "4층 강의실·사무실 전열교환기", "기기명": "강의실402-1", "기기유형": "전열교환기", "실외기": "전열교환기", "전원": "OFF", "운전모드": "전열환기", "현재온도(°C)": "22", "설정온도(°C)": "22", "풍량": "약", "잠금": "", "상태": "🟢 정상"},
        ])
        def _fake_read(title: str, cols=None) -> pd.DataFrame:
            if title == sheets_service.SHEET_HVAC_SNAPSHOT:
                return rows
            return pd.DataFrame(columns=cols or [])

        with (
            patch.object(sheets_service, "read_ws_df", side_effect=_fake_read),
            patch.object(sheets_service, "get_daily_classroom_schedule", return_value={"classes": [], "today_date": "2027-01-01"}),
        ):
            snap = sheets_service.get_hvac_mobile_snapshot(force_refresh=True)
        by_id = {u["id"]: u for u in snap["units"]}
        self.assertEqual(by_id["67F-27"]["group"], "601호")
        self.assertEqual(by_id["67F-29"]["group"], "602호")
        self.assertEqual(by_id["67F-31"]["group"], "603호")
        self.assertEqual(by_id["67F-47"]["group"], "7층 복사실")
        self.assertEqual(by_id["67F-49"]["group"], "7층 교무팀")
        self.assertEqual(by_id["34F-12.00.01"]["group"], "3-1관")
        self.assertEqual(by_id["34F-13.00.04"]["group"], "4층 402호")
        # 복사실(705)은 강의실 공실 OFF 대상에서 제외
        self.assertNotIn("67F-47", snap.get("idle_on_unit_ids", []))

        root = Path(__file__).resolve().parents[1]
        idx_html = (root / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        for sym in ("btnHvacSelectMode", "hvacMultiBar", "hvacBatchModal", "btnHvacBatchApply"):
            self.assertIn(sym, idx_html)
            self.assertIn(sym, app_js)
        self.assertIn("isHvacClassroomGroup", app_js)
        self.assertIn('if (f === "4층") return false;', app_js)
        self.assertIn("🏫 강의실", app_js)

    def test_schedule_today_attaches_to_material_types_and_ui(self) -> None:
        from pathlib import Path
        from app import sheets_service

        sample_to_matrix = [
            ["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
            ["", "1/2(토)", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
            ["", "", "구분", "", "", "6층", "", "", "7층", "", "", "", "2층", "", "", "", "별관", ""],
            ["", "", "", "", "", "601", "602", "603", "701", "702", "703", "704", "201", "202", "203", "204", "601", "602"],
            ["", "", "오전\n09:00\n12:30", "강사", "", "박석준", "최적", "", "", "", "", "", "조정식", "", "", "", "조정식", ""],
            ["", "", "", "조교", "", "김조교", "", "", "", "", "", "", "이조교", "", "", "", "", ""],
            ["", "", "", "자료", "", "5종", "", "", "", "", "", "", "2종", "", "", "", "4종", ""],
        ]
        parsed = sheets_service._parse_to_material_matrix(sample_to_matrix, "2027-01-02", "0102")
        by_key = {(r["시간대"], r["강의실_표준"]): r for r in parsed}
        self.assertEqual(by_key[("오전", "601호")]["자료종류"], "5종")
        self.assertEqual(by_key[("오전", "601호")]["조교"], "김조교")
        self.assertEqual(by_key[("오전", "201호")]["자료종류"], "2종")
        self.assertEqual(by_key[("오전", "별관 601호")]["자료종류"], "4종")

        fake_rows = [
            {"날짜": "1/2(토)", "시간대구분": "오전", "층": "6층", "강의실": "601", "강의실_표준": "601호", "과목": "국어", "선생님": "박석준", "수업시간": "09:00-12:30", "비고": ""},
            {"날짜": "1/2(토)", "시간대구분": "오전", "층": "별관", "강의실": "601호", "강의실_표준": "별관 601호", "과목": "영어", "선생님": "조정식", "수업시간": "09:00-12:30", "비고": "라이브"},
        ]
        fake_mat_bundle = {"source": "source_gsheet_live", "tab_name": "0102", "synced_at": "2027-01-01 20:20:00", "records": parsed}
        with (
            patch.object(sheets_service, "load_signage_schedule_rows", return_value=(fake_rows, "signage_gas_live", "2027-01-01 20:20:00")),
            patch.object(sheets_service, "load_to_class_materials", return_value=fake_mat_bundle),
            patch.object(sheets_service, "_build_regular_parking_owner_map", return_value=({}, set())),
            patch.object(sheets_service, "load_teacher_setup_notes", return_value={"source": "bundled_json", "base_rule_lines": [], "records": []}),
            patch.object(sheets_service, "load_teacher_attendance_emails", return_value={"source": "bundled_json", "global_notice": "", "records": []}),
            patch.object(sheets_service, "load_class_setup_status_map", return_value={}),
            patch.object(sheets_service, "read_ws_df", return_value=pd.DataFrame()),
        ):
            sched = sheets_service.get_daily_classroom_schedule("2027-01-02", force_refresh=True)

        self.assertEqual(sched["material_summary"]["matched_count"], 2)
        self.assertEqual(sched["material_summary"]["assistant_matched_count"], 1)
        self.assertEqual(sched["classes"][0]["material_info"]["material_type"], "5종")
        self.assertEqual(sched["classes"][0]["assigned_assistant"], "김조교")
        self.assertEqual(sched["classes"][1]["material_info"]["material_type"], "4종")

        # 자료종류가 비어있고 조교만 기재된 행도 지정조교로 추출되는지 검증
        asst_only_matrix = [
            ["", "1/2(토)", "", "", "", "", "", ""],
            ["", "", "구분", "", "", "6층", "", ""],
            ["", "", "", "", "", "601", "602", "603"],
            ["", "", "오후\n13:00\n17:00", "강사", "", "박석준", "최적", ""],
            ["", "", "", "조교", "", "", "박조교", ""],
            ["", "", "", "자료", "", "", "", ""],
        ]
        parsed_only = sheets_service._parse_to_material_matrix(asst_only_matrix, "2027-01-02", "0102")
        self.assertEqual(len(parsed_only), 1)
        self.assertEqual(parsed_only[0]["조교"], "박조교")
        self.assertEqual(parsed_only[0]["자료종류"], "")

        # 서비스 계정 권한이 없는 외부 서버(Render) 환경에서 htmlview+CSV 실시간 폴백 검증
        from datetime import datetime
        from unittest.mock import MagicMock

        html_sample = 'items.push({name: "0102", pageUrl: "https:\\/\\/docs.google.com\\/spreadsheets\\/d\\/abc\\/htmlview?gid=150538204#gid=150538204"});'
        csv_sample = "\n".join([
            ",1/2(토),,,,,,",
            ",,구분,,,6층,,",
            ",,,,,601,602,603",
            ",,오후,강사,,박석준,최적,",
            ",,,조교,,,박조교,",
            ",,,자료,,,",
        ])

        def _fake_req_get(url, timeout=8):
            m = MagicMock(status_code=200)
            if "htmlview" in url:
                m.text = html_sample
                m.content = html_sample.encode("utf-8")
            else:
                m.text = csv_sample
                m.content = csv_sample.encode("utf-8")
            return m

        fake_gc = MagicMock()
        fake_gc.open_by_key.side_effect = PermissionError("SA not shared")
        with (
            patch.object(sheets_service, "get_google_bundle", return_value={"gc": fake_gc}),
            patch.object(sheets_service.requests, "get", side_effect=_fake_req_get),
            patch.object(sheets_service, "_mirror_to_materials_async"),
        ):
            csv_res = sheets_service.load_to_class_materials(datetime(2027, 1, 2), force_refresh=True)
        self.assertEqual(csv_res["source"], "source_csv_live")
        self.assertEqual(csv_res["tab_name"], "0102")
        self.assertEqual(csv_res["records"][0]["조교"], "박조교")

        root = Path(__file__).resolve().parents[1]
        idx_html = (root / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        ss_src = (root / "app" / "sheets_service.py").read_text(encoding="utf-8")
        for sym in ("ensureScheduleAutoRefreshTimer", "scheduleLastSig", 'cache: "no-store"'):
            self.assertIn(sym, app_js)
        self.assertIn(") < 15.0):", ss_src)
        self.assertIn(") < 30.0):", ss_src)
        self.assertIn("setupMaterialBox", idx_html)
        self.assertIn("setupMaterialBox", app_js)
        self.assertIn("sched-tag-material", app_js)
        self.assertIn("sched-asst-box", app_js)
        self.assertNotIn("scheduleParkingBanner", idx_html)
        self.assertNotIn("scheduleParkingBanner", app_js)
        self.assertNotIn("sched-plate-btn", app_js)

    def test_hvac_stage1_sync_ttl_pending_badge_and_auto_refresh(self) -> None:
        from pathlib import Path
        from app import sheets_service

        self.assertLessEqual(sheets_service._HVAC_SNAP_TTL_SEC, 10.0)
        root = Path(__file__).resolve().parents[1]
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        for sym in ("getPendingHvacActionLabel", "ensureHvacAutoRefreshTimer", "hvacFollowupTimer", "전송중", "연결불가 상태입니다"):
            self.assertIn(sym, app_js)

    def test_hvac_command_status_short_cache_and_ctrl_sched_cache(self) -> None:
        from app import sheets_service

        q_df = pd.DataFrame([
            {
                "명령ID": "CMD-CACHE-1",
                "요청일시": "2027-01-02 13:50:00",
                "요청자": "송재륭",
                "출처": "QuickCheck",
                "대상요약": "6-1관",
                "대상주소목록": "67FE-9",
                "제어내용JSON": '{"fanspeed":"강"}',
                "상태": "DONE",
                "실행일시": "2027-01-02 13:50:04",
                "실행결과": "완료",
            }
        ])
        with sheets_service._HVAC_CMD_SHORT_LOCK:
            sheets_service._HVAC_CMD_SHORT_CACHE["ts"] = 0.0
            sheets_service._HVAC_CMD_SHORT_CACHE["df"] = None
        with patch.object(sheets_service, "read_ws_df", return_value=q_df) as m_read:
            s1 = sheets_service.get_hvac_command_status("CMD-CACHE-1")
            s2 = sheets_service.get_hvac_command_status("CMD-CACHE-1")
        self.assertEqual(s1["status"], "DONE")
        self.assertEqual(s2["status"], "DONE")
        self.assertEqual(m_read.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
