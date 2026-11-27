from pathlib import Path

import fitz

from report_parser import parse_cbc_report
from comparison import compare_reports, normalize_unit


def make_pdf(path: Path, text: str):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((45, 45), text, fontsize=9)
    doc.save(path)
    doc.close()


def test_urine_rbc_is_not_used_as_cbc_rbc(tmp_path):
    pdf = tmp_path / "mixed_report.pdf"
    make_pdf(pdf, """URINE ROUTINE AND MICROSCOPY
RBC
0.4
/HPF
0-2/HPF
CBC with ESR
RBC Count
4.37
Million/ul
3.8 - 4.8
Hemoglobin
12.7
g/dl
11.0 - 15.0
""")
    report = parse_cbc_report(pdf)
    assert report["cbc_values"]["RBC"]["value"] == 4.37
    assert report["cbc_values"]["RBC"]["unit"] == "Million/ul"
    assert report["cbc_values"]["HGB"]["unit"] == "g/dl"


def test_differential_percent_and_absolute_are_separate(tmp_path):
    pdf = tmp_path / "diff_report.pdf"
    make_pdf(pdf, """Complete Blood Count
Neutrophils
60.5
%
40 - 80
Neutrophil
4.81
10^3/mm3
2.0 - 7.0
""")
    report = parse_cbc_report(pdf)
    assert report["cbc_values"]["NEUT"]["value"] == 4.81
    assert report["percentage_values"]["NEUT_PERCENT"]["value"] == 60.5


def test_equivalent_units_normalize():
    assert normalize_unit("10^3/mm3") == normalize_unit("10³/µL")
    assert normalize_unit("10^6/uL") == normalize_unit("Million/ul")
    assert normalize_unit("gm/dl") == normalize_unit("g/dL")


def test_comparison_does_not_compare_percent_to_absolute():
    previous = {
        "cbc_values": {
            "NEUT": {"value": 4.8, "unit": "10^3/uL", "reference_range": None}
        }
    }
    latest = {
        "cbc_values": {
            "NEUT": {"value": 60.5, "unit": "%", "reference_range": None}
        }
    }
    result = compare_reports(previous, latest)
    neut = next(row for row in result["results"] if row["parameter"] == "NEUT")
    assert neut["status"] == "Unit mismatch"


def test_cbc_continuation_page_and_medanta_units(tmp_path):
    pdf = tmp_path / "two_page_cbc.pdf"
    doc = fitz.open()
    first = doc.new_page()
    first.insert_text((45, 45), "CBC with ESR\nHemoglobin 12.7 g/dl 11.0 - 15.0\nWBC Count 7.95 10³/mm³ 4.0 - 10.0", fontsize=9)
    second = doc.new_page()
    second.insert_text((45, 45), "Platelet Count 206 10³/mm³ 150 - 410\nNeutrophil 4.81 10³/mm³ 2.0 - 7.0", fontsize=9)
    doc.save(pdf)
    doc.close()

    report = parse_cbc_report(pdf)
    assert report["cbc_values"]["PLT"]["value"] == 206
    assert report["cbc_values"]["NEUT"]["value"] == 4.81
    assert report["cbc_values"]["PLT"]["source_page"] == 2


def test_medanta_status_words_and_rbc_unit_normalize():
    assert normalize_unit("gm/dl Normal") == normalize_unit("g/dl")
    assert normalize_unit("Miln/Cumm Normal") == normalize_unit("Million/ul")
    assert normalize_unit("10^3/uL Normal") == normalize_unit("10³/mm³")
    assert normalize_unit("Percentage High") == "%"
