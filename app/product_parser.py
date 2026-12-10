"""
구매요청 상품 링크 / 캡처 이미지 AI 파서 (app/product_parser.py)
- URL OpenGraph/Meta 파싱 + Gemini Text/Vision 구조화 추출 + 휴리스틱 폴백
- 추출 즉시 `소모품_마스터` 실시간 재고·보관장소 매칭 결과 동시 반환
"""

from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import httpx

from app.sheets_service import (
    MASTER_COLUMNS,
    SHEET_MASTER,
    get_gemini_api_key,
    normalize_battery_name,
    normalize_master_df,
    read_ws_df,
    search_master_stock_matches,
    to_int,
)


def _extract_meta_from_html(raw_html: str) -> Dict[str, Any]:
    title = ""
    desc = ""
    price = 0

    for pat in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
        r"<title[^>]*>([^<]+)</title>",
    ):
        m = re.search(pat, raw_html, re.IGNORECASE)
        if m and m.group(1).strip():
            title = html_lib.unescape(m.group(1).strip())
            break

    for pat in (
        r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        m = re.search(pat, raw_html, re.IGNORECASE)
        if m and m.group(1).strip():
            desc = html_lib.unescape(m.group(1).strip())
            break

    for pat in (
        r'<meta[^>]+property=["\']product:price:amount["\'][^>]+content=["\']([\d,\.]+)["\']',
        r'"price"\s*:\s*"?([\d,]{3,9})"?',
        r'"salePrice"\s*:\s*([\d]{3,9})',
        r'([\d,]{3,9})\s*원',
    ):
        m = re.search(pat, raw_html, re.IGNORECASE)
        if m:
            val = to_int(m.group(1), 0)
            if 100 <= val <= 50_000_000:
                price = val
                break

    return {"title": title, "desc": desc, "price": price}


def _heuristic_extract_fields(text_blob: str) -> Dict[str, Any]:
    blob = re.sub(r"\s+", " ", str(text_blob or "")).strip()
    if not blob:
        return {"item_name": "", "spec": "", "est_price": 0, "est_qty": 1}

    price = 0
    pm = re.search(r"([\d,]{3,9})\s*원", blob)
    if pm:
        price = to_int(pm.group(1), 0)

    spec_parts = re.findall(r"(\d+\s*(?:입|매|권|개|자루|팩|롤|통|박스|box|ea|g|kg|ml|l))", blob, re.IGNORECASE)
    spec = " / ".join(dict.fromkeys([s.replace(" ", "") for s in spec_parts[:3]]))

    qty = 1
    qm = re.search(r"(\d+)\s*(?:박스|box|팩|통|개)", blob, re.IGNORECASE)
    if qm:
        q_cand = to_int(qm.group(1), 1)
        if 1 <= q_cand <= 100:
            qty = q_cand

    cleaned = re.sub(r"\[[^\]]+\]", " ", blob)
    cleaned = re.sub(r"([\d,]{3,9})\s*원.*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -|/:")
    if len(cleaned) > 48:
        cleaned = cleaned[:48].strip()

    item_name = normalize_battery_name(cleaned) if cleaned else ""
    return {"item_name": item_name, "spec": spec, "est_price": price, "est_qty": qty}


def _call_gemini_parse(prompt_text: str, image_bytes: Optional[bytes] = None) -> Optional[Dict[str, Any]]:
    api_key = get_gemini_api_key()
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        contents: List[Any] = []
        if image_bytes:
            contents.append(types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"))
        contents.append(prompt_text)

        for model_name in ("gemini-2.5-flash", "gemini-2.0-flash"):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        temperature=0.1,
                        response_mime_type="application/json",
                    ),
                )
                txt = (resp.text or "").strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.MULTILINE).strip()
                parsed = json.loads(txt)
                if isinstance(parsed, dict) and parsed.get("item_name"):
                    parsed["_model"] = model_name
                    return parsed
            except Exception:
                continue
    except Exception:
        return None
    return None


def parse_product_input(
    url: str = "",
    image_bytes: Optional[bytes] = None,
    image_filename: str = "",
    hint_text: str = "",
) -> Dict[str, Any]:
    clean_url = (url or "").strip()
    meta = {"title": "", "desc": "", "price": 0}
    fetch_note = ""

    if clean_url and clean_url.startswith(("http://", "https://")):
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                "Accept-Language": "ko-KR,ko;q=0.9",
            }
            with httpx.Client(timeout=6.0, follow_redirects=True, headers=headers) as client:
                r = client.get(clean_url)
                if r.status_code == 200 and r.text:
                    meta = _extract_meta_from_html(r.text)
                    fetch_note = "OpenGraph 메타 추출"
                else:
                    fetch_note = f"HTTP {r.status_code}"
        except Exception as exc:
            fetch_note = f"URL 접속 제한 ({type(exc).__name__})"

        if not meta["title"]:
            parsed_u = urlparse(clean_url)
            path_hint = unquote(parsed_u.path + " " + parsed_u.query)
            m_q = re.search(r"(?:q|query|keyword)=([^&]+)", unquote(parsed_u.query))
            if m_q:
                meta["title"] = m_q.group(1).replace("+", " ")
            elif path_hint:
                meta["title"] = re.sub(r"[/_\-?=&#]+", " ", path_hint).strip()[:60]

    text_sources = [x for x in (meta["title"], meta["desc"], hint_text) if x]
    if not text_sources and image_filename:
        stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", image_filename)
        if not re.match(r"^(?:img|image|photo|screenshot|capture| KakaoTalk|KakaoTalk_)\w*$", stem, re.IGNORECASE):
            text_sources.append(stem)
    combined_text = " | ".join(text_sources)
    prompt = (
        "학원 비품/소모품 구매요청을 위한 상품 정보 추출기입니다. "
        "다음 이미지 또는 상품 페이지 텍스트에서 JSON 한 개만 반환하세요:\n"
        '{"item_name": "핵심 품목명(예: A4용지, AA 건전지, AAA 건전지, 보드마카)", '
        '"spec": "규격/입수량 구성(예: 80g 2500매 1박스, 24입)", '
        '"est_price": 예상단가_정수_원, '
        '"est_qty": 권장구매수량_정수}\n'
        f"입력 텍스트: {combined_text}\n"
        "참고: 알카라인 건전지/소변기 건전지는 반드시 'AA 건전지' 또는 'AAA 건전지'로 정규화하세요."
    )

    ai_res = _call_gemini_parse(prompt, image_bytes=image_bytes) if (image_bytes or combined_text) else None
    heur = _heuristic_extract_fields(combined_text)

    if ai_res:
        item_name = normalize_battery_name(str(ai_res.get("item_name") or heur["item_name"]).strip())
        spec = str(ai_res.get("spec") or heur["spec"]).strip()
        est_price = to_int(ai_res.get("est_price"), meta["price"] or heur["est_price"])
        est_qty = max(1, to_int(ai_res.get("est_qty"), heur["est_qty"]))
        engine = f"Gemini ({ai_res.get('_model', 'flash')})"
    else:
        item_name = normalize_battery_name(heur["item_name"] or hint_text.strip())
        spec = heur["spec"]
        est_price = meta["price"] or heur["est_price"]
        est_qty = heur["est_qty"]
        engine = fetch_note or "휴리스틱 분석"

    master_df = normalize_master_df(read_ws_df(SHEET_MASTER, MASTER_COLUMNS))
    matches = search_master_stock_matches(f"{item_name} {spec} {meta['title']}".strip(), master_df)
    in_stock_hits = [m for m in matches if m["현재고_총낱개환산"] > 0]

    return {
        "ok": True,
        "item_name": item_name,
        "spec": spec,
        "est_price": est_price,
        "est_qty": est_qty,
        "product_url": clean_url,
        "raw_title": meta["title"],
        "engine": engine,
        "matches": matches[:5],
        "in_stock_alert": in_stock_hits[0] if in_stock_hits else None,
    }
