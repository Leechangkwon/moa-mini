"""100% synthetic test fixtures (dental, MSO, global JP/KR, PHI 500 records, IBCS HTML)."""

from __future__ import annotations

from typing import Any


def _make_valid_rrn(index: int) -> str:
    """Generate a synthetic Korean RRN with valid official checksum on fake 900101 prefix."""
    month = (index % 12) + 1
    day = (index % 28) + 1
    gender = "1" if index % 2 == 0 else "2"
    serial = f"{(index % 90000) + 10000:05d}"
    first12 = f"90{month:02d}{day:02d}{gender}{serial}"
    weights = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    total = sum(int(first12[i]) * weights[i] for i in range(12))
    check = (11 - (total % 11)) % 10
    return f"{first12[:6]}-{first12[6:]}{check}"


def _make_valid_luhn_card(index: int) -> str:
    """Generate a synthetic 16-digit Luhn-valid card number on non-real 400000 prefix."""
    body15 = f"400000{(index % 900000000) + 100000000:09d}"
    total = 0
    for idx, ch in enumerate(body15[::-1]):
        n = int(ch)
        if idx % 2 == 0:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    check = (10 - (total % 10)) % 10
    digits = body15 + str(check)
    return f"{digits[:4]}-{digits[4:8]}-{digits[8:12]}-{digits[12:]}"


def build_synthetic_phi_records(count: int = 500) -> list[dict[str, Any]]:
    """Build synthetic raw Bronze records containing direct PII + inline PHI in notes."""
    records: list[dict[str, Any]] = []
    for i in range(1, count + 1):
        rrn = _make_valid_rrn(i)
        card = _make_valid_luhn_card(i)
        phone = f"010-0000-{i % 10000:04d}"
        email = f"synth_{i:04d}@example.invalid"
        chart = f"CHT-{10000 + i}"
        name = f"합성환자_{i:04d}"
        records.append(
            {
                "entity_id": "KR_TU_GANGNAM" if i % 5 != 0 else "JP_TOKYO_01",
                "country_code": "KR" if i % 5 != 0 else "JP",
                "currency_code": "KRW" if i % 5 != 0 else "JPY",
                "fx_rate_date": "2026-04-30",
                "amount_local": 350000.0 + (i % 10) * 10000.0,
                "amount_reporting_usd": round((350000.0 + (i % 10) * 10000.0) / 1380.0, 2),
                "_lineage_sha256": "a" * 64,
                "paid_date": f"2026-04-{(i % 28) + 1:02d}",
                "receipt_no": f"RCPT-{i:05d}",
                "patient_id": chart,
                "patient_name": name,
                "rrn": rrn,
                "phone": phone,
                "email": email,
                "birth_date": "1990-01-01",
                "diagnosis_name": "SYNTH_CROWN_PREP",
                "provider_code": f"DR_{(i % 4) + 1:02d}",
                "covered_amount": 50000.0,
                "non_covered_amount": 300000.0 + (i % 10) * 10000.0,
                "total_amount": 350000.0 + (i % 10) * 10000.0,
                "refund_amount": 0.0,
                "memo": f"상담 메모 연락처 {phone} 카드 {card} 확인 {email} 차트 {chart}",
            }
        )
    return records


def build_synthetic_dental_silver_rows() -> list[dict[str, Any]]:
    return [
        {
            "entity_id": "KR_TU_GANGNAM",
            "country_code": "KR",
            "currency_code": "KRW",
            "fx_rate_date": "2026-04-30",
            "amount_local": 1500000.0,
            "amount_reporting_usd": 1086.96,
            "_lineage_sha256": "b" * 64,
            "paid_date": "2026-04-30",
            "receipt_no": "R-001",
            "patient_token": "pt_1111222233334444",
            "provider_code": "DR_01",
            "covered_amount": 300000.0,
            "non_covered_amount": 1200000.0,
            "total_amount": 1500000.0,
            "refund_amount": 0.0,
        },
        {
            "entity_id": "JP_TOKYO_01",
            "country_code": "JP",
            "currency_code": "JPY",
            "fx_rate_date": "2026-04-30",
            "amount_local": 220000.0,
            "amount_reporting_usd": 1419.35,
            "_lineage_sha256": "c" * 64,
            "paid_date": "2026-04-30",
            "receipt_no": "R-002",
            "patient_token": "pt_aaaabbbbccccdddd",
            "provider_code": "DR_JP_01",
            "covered_amount": 20000.0,
            "non_covered_amount": 200000.0,
            "total_amount": 220000.0,
            "refund_amount": 0.0,
        },
    ]


def build_synthetic_mso_rows() -> list[dict[str, Any]]:
    return [
        {
            "entity_id": "KR_MSO_HQ",
            "country_code": "KR",
            "currency_code": "KRW",
            "fx_rate_date": "2026-04-30",
            "amount_local": 450000000.0,
            "amount_reporting_usd": 326086.96,
            "_lineage_sha256": "d" * 64,
            "report_month": "2026-04",
            "revenue": 450000000.0,
            "direct_cost": 180000000.0,
            "opex": 150000000.0,
            "ebitda": 120000000.0,
            "cash_balance": 1729000000.0,
            "ar_overdue_30d": 62000000.0,
        }
    ]


SAMPLE_IBCS_HTML = """<!DOCTYPE html>
<html lang="ko">
<head><meta charset="utf-8"><title>Daily Flash</title></head>
<body>
  <section class="slide" data-ibcs-period="2026-04-30" data-ibcs-unit="KRW / USD" data-ibcs-variance="+8.4%">
    <h1>강남점 Daily Flash — 2026-04-30</h1>
    <p>순매출 1,500,000원 (전일비 +8.4%)</p>
  </section>
</body>
</html>
"""
