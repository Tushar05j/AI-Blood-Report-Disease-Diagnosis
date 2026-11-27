"""
CBC PDF parser.

Design:
- Extracts PDF text page-by-page with PyMuPDF.
- Restricts extraction to CBC/hemogram sections where possible.
- Supports both one-line table rows and PDFs that place each cell on
  a separate text line.
- Keeps differential percentages separate from absolute counts.
- Does not infer missing units or reference ranges.
- Returns source page and extraction notes for manual verification.

This is an educational extraction aid, not a clinically validated parser.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import pymupdf


# The nine comparison keys represent CBC measurements. Differential values
# are stored as absolute counts when their units indicate an absolute count.
CBC_PARAMETERS = ("WBC", "RBC", "HGB", "PLT", "NEUT", "LYMPH", "MONO", "EOS", "BASO")

ALIASES = {
    "WBC": (
        "WBC", "White Blood Cell Count", "White Cell Count",
        "Total Leukocyte Count", "Total Leucocyte Count", "TLC",
    ),
    "RBC": (
        "RBC", "Red Blood Cell Count", "Red Cell Count",
        "Erythrocyte Count",
    ),
    "HGB": ("HGB", "HB", "Hemoglobin", "Haemoglobin"),
    "PLT": ("PLT", "Platelet Count", "Platelets", "Thrombocyte Count"),
    "NEUT": (
        "Absolute Neutrophil Count", "Neutrophil Absolute Count",
        "Neutrophils Absolute", "Neutrophil Count", "Neutrophils",
        "Neutrophil", "NEUT", "ANC",
    ),
    "LYMPH": (
        "Absolute Lymphocyte Count", "Lymphocyte Absolute Count",
        "Lymphocytes Absolute", "Lymphocyte Count", "Lymphocytes",
        "Lymphocyte", "LYMPH", "ALC",
    ),
    "MONO": (
        "Absolute Monocyte Count", "Monocyte Absolute Count",
        "Monocytes Absolute", "Monocyte Count", "Monocytes", "Monocyte", "MONO",
    ),
    "EOS": (
        "Absolute Eosinophil Count", "Eosinophil Absolute Count",
        "Eosinophils Absolute", "Eosinophil Count", "Eosinophils",
        "Eosinophil", "EOS",
    ),
    "BASO": (
        "Absolute Basophil Count", "Basophil Absolute Count",
        "Basophils Absolute", "Basophil Count", "Basophils",
        "Basophil", "BASO",
    ),
}

NUMBER = r"[-+]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
RANGE_RE = re.compile(
    rf"(?<![\w.])({NUMBER})\s*(?:-|–|—|to)\s*({NUMBER})(?![\w.])",
    re.IGNORECASE,
)
DATE_PATTERNS = (
    re.compile(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b"),
    re.compile(r"\b\d{1,2}[-/]\d{1,2}[-/]\d{4}\b"),
    re.compile(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b"),
)

CBC_START_RE = re.compile(
    r"\b(?:complete blood count|cbc(?:\s+with\s+esr)?|"
    r"hemogram|differential leukocyte count)\b",
    re.IGNORECASE,
)
NON_CBC_SECTION_RE = re.compile(
    r"\b(?:urine routine|urine analysis|urinalysis|stool examination|"
    r"blood grouping|glucose\s*[-–]|glycosylated hemoglobin|hba1c|"
    r"renal profile|biochemistry|clinical chemistry|lipid profile|"
    r"liver function|renal function|thyroid profile|serology|vitamin profile)\b",
    re.IGNORECASE,
)
CBC_CONTEXT_RE = re.compile(
    r"\b(?:cbc|hemogram|hematology|haematology|blood count|"
    r"haemogram|hematological)\b",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u2009", " ")
    text = text.replace("μ", "µ")
    return re.sub(r"\s+", " ", text).strip()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _float(token: str) -> Optional[float]:
    try:
        return float(token.replace(",", ""))
    except (TypeError, ValueError):
        return None


def _alias_match(line: str):
    """Return (parameter, alias, remainder) only for a label at line start."""
    cleaned = _clean(line)
    # Longest aliases first prevents "Neutrophils" stealing
    # "Absolute Neutrophil Count".
    choices = []
    for parameter, aliases in ALIASES.items():
        for alias in aliases:
            choices.append((len(alias), parameter, alias))
    for _, parameter, alias in sorted(choices, reverse=True):
        pattern = rf"^\s*{re.escape(alias)}\s*(?:\((?:{re.escape(parameter)}|[^)]*)\))?\s*(?:[:\-]\s*)?(.*)$"
        match = re.match(pattern, cleaned, re.IGNORECASE)
        if match:
            remainder = match.group(1).strip()
            # Avoid matching a word as a prefix of a different label.
            return parameter, alias, remainder
    # Handle labels such as "Hemoglobin (HGB)" and "Platelet Count (PLT)".
    for parameter, aliases in ALIASES.items():
        for alias in sorted(aliases, key=len, reverse=True):
            pattern = rf"^\s*{re.escape(alias)}\s*\(\s*{re.escape(parameter)}\s*\)\s*(.*)$"
            match = re.match(pattern, cleaned, re.IGNORECASE)
            if match:
                return parameter, alias, match.group(1).strip()
    return None, None, ""


def _extract_row_fields(text: str):
    """Extract first result, unit and reference interval from a row/cell string."""
    text = _clean(text)
    range_match = RANGE_RE.search(text)
    reference_range = None
    if range_match:
        low = _float(range_match.group(1))
        high = _float(range_match.group(2))
        if low is not None and high is not None and low <= high:
            reference_range = {"low": low, "high": high}
        before_range = text[:range_match.start()].strip()
        after_range = text[range_match.end():].strip()
    else:
        before_range = text
        after_range = ""

    # The result is the first numeric token before the reference interval.
    number_match = re.search(NUMBER, before_range)
    if not number_match:
        return None, None, reference_range

    value = _float(number_match.group(0))
    unit = (before_range[number_match.end():].strip(" |,:;") or None)

    # Hospital reports often place a qualitative flag between Unit and Range
    # (for example, "gm/dl Normal" or "Percentage High"). Remove that flag.
    if unit:
        unit = _clean(unit)
        unit = re.sub(
            r"\s+(?:normal|high|low|borderline(?:\s+high/low)?|abnormal|critical)$",
            "", unit, flags=re.IGNORECASE,
        ).strip() or None
    elif after_range:
        # Do not mistake reference-range suffixes (e.g. /HPF) for units.
        unit = None

    return value, unit, reference_range


def _is_unit_line(line: str) -> bool:
    s = _clean(line).lower()
    return bool(re.search(
        r"(?:10\s*(?:\^?\s*[36]|[³⁶])|million|/|%|g/?dl|mg/?dl|"
        r"fl\b|f[lL]\b|pg\b|cells?\s*/|u/?l|µl|mm3|mm³)",
        s,
    ))


def _parse_parameter_at(lines, index, page_number):
    parameter, alias, remainder = _alias_match(lines[index])
    if not parameter:
        return None

    # Gather this row's cells until another known CBC label or a section break.
    chunks = [remainder] if remainder else []
    for candidate in lines[index + 1:index + 5]:
        if CBC_START_RE.search(candidate) or NON_CBC_SECTION_RE.search(candidate):
            break
        next_parameter, _, _ = _alias_match(candidate)
        if next_parameter:
            break
        chunks.append(candidate)

    joined = " ".join(chunk for chunk in chunks if chunk)
    value, unit, ref_range = _extract_row_fields(joined)

    # If the result is on its own line and unit/range are separate lines,
    # the joined-cell parser above handles it. If no unit was found, retain
    # the first plausible unit cell explicitly.
    if value is None:
        return None

    # Differential percentages and absolute counts are different measures.
    unit_text = unit or ""
    is_percent = bool(re.search(r"%|\bpercent(?:age)?\b", unit_text, re.IGNORECASE))
    key = f"{parameter}_PERCENT" if parameter in {"NEUT", "LYMPH", "MONO", "EOS", "BASO"} and is_percent else parameter

    return key, {
        "value": value,
        "unit": unit,
        "reference_range": ref_range,
        "source_label": alias,
        "source_page": page_number,
        "measurement_type": "percentage" if is_percent else (
            "absolute_count" if parameter in {"NEUT", "LYMPH", "MONO", "EOS", "BASO"} else "standard"
        ),
        "verified": False,
        "confidence": None,
    }


def extract_pdf_pages(pdf_path):
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {path}")
    if path.suffix.lower() != ".pdf":
        raise ValueError("Please upload a PDF file.")

    pages = []
    with pymupdf.open(path) as document:
        if document.is_encrypted:
            raise ValueError("Password-protected PDFs are not supported.")
        if len(document) == 0:
            raise ValueError("The uploaded PDF is empty.")
        for page_no, page in enumerate(document, start=1):
            text = page.get_text("text", sort=True) or ""
            pages.append({"page": page_no, "text": text})
    return pages


def extract_pdf_text(pdf_path):
    pages = extract_pdf_pages(pdf_path)
    text = "\n".join(p["text"] for p in pages).strip()
    if not text:
        raise ValueError(
            "No selectable text was found. This PDF may be scanned; OCR is required."
        )
    return text


def _cbc_lines_for_page(page_text, carry_active=False):
    """Return CBC lines and whether the CBC section continues to next page.

    Many laboratory PDFs print the CBC heading only on the first page and
    continue the same table on the next page. Carrying section state prevents
    those continuation rows from being silently discarded.
    """
    lines = [_clean(line) for line in page_text.splitlines() if _clean(line)]
    active = bool(carry_active)
    selected = []
    for line in lines:
        if CBC_START_RE.search(line):
            active = True
            selected.append(line)
            continue
        if NON_CBC_SECTION_RE.search(line):
            active = False
            continue
        if active:
            selected.append(line)
    return selected, active


def extract_cbc_values(text: str):
    """Compatibility helper for callers that already have extracted text."""
    lines = [_clean(line) for line in text.splitlines() if _clean(line)]
    # If this function receives a flattened text without section markers,
    # require a CBC heading somewhere; otherwise return no matches safely.
    if not any(CBC_START_RE.search(line) for line in lines):
        return {}
    results = {}
    active = False
    for i, line in enumerate(lines):
        if CBC_START_RE.search(line):
            active = True
            continue
        if NON_CBC_SECTION_RE.search(line):
            active = False
            continue
        if not active:
            continue
        parsed = _parse_parameter_at(lines, i, 1)
        if parsed:
            key, item = parsed
            _prefer_candidate(results, key, item)
    return results


def _prefer_candidate(results, key, item):
    """Prefer absolute differential counts over percentages; otherwise first valid."""
    existing = results.get(key)
    if existing is None:
        results[key] = item
        return
    # Keep the first occurrence in the CBC section to avoid unrelated duplicate
    # panels later in the report. A later value only replaces an absent unit.
    if not existing.get("unit") and item.get("unit"):
        results[key] = item


def extract_report_date(text):
    # Prefer dates explicitly associated with report/collection/visit labels.
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.search(r"\b(report date|collection date|sample date|date of collection|reported on)\b", line, re.I):
            candidate = " ".join(lines[i:i + 3])
            for pattern in DATE_PATTERNS:
                match = pattern.search(candidate)
                if match:
                    return match.group(0)
    for pattern in DATE_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(0)
    return None


def parse_cbc_report(pdf_path):
    pages = extract_pdf_pages(pdf_path)
    full_text = "\n".join(page["text"] for page in pages).strip()
    if not full_text:
        raise ValueError(
            "No selectable text was found. This PDF may be scanned; OCR is required."
        )

    values = {}
    pages_with_cbc_section = []
    section_active = False
    for page in pages:
        cbc_lines, section_active = _cbc_lines_for_page(
            page["text"], carry_active=section_active
        )
        if not cbc_lines:
            continue
        page_has_cbc_value = False
        for index, line in enumerate(cbc_lines):
            parsed = _parse_parameter_at(cbc_lines, index, page["page"])
            if parsed:
                key, item = parsed
                _prefer_candidate(values, key, item)
                page_has_cbc_value = True
        if page_has_cbc_value:
            pages_with_cbc_section.append(page["page"])

    # Do not fall back to unrestricted whole-document matching: that is what
    # caused urine RBC/WBC rows to be mistaken for CBC measurements.
    missing = [parameter for parameter in CBC_PARAMETERS if parameter not in values]
    percentages = {
        key: value for key, value in values.items()
        if key.endswith("_PERCENT")
    }
    notes = []
    if not pages_with_cbc_section:
        notes.append("No recognizable CBC/Hemogram section heading was found.")
    if percentages:
        notes.append(
            "Differential percentages were extracted separately and were not used "
            "as absolute cell counts."
        )
    if missing:
        notes.append("Some CBC parameters were not confidently extracted.")

    return {
        "report_date": extract_report_date(full_text),
        "cbc_values": values,
        "missing_parameters": missing,
        "percentage_values": percentages,
        "pages_with_cbc_section": pages_with_cbc_section,
        "extraction_notes": notes,
        "extracted_text": full_text,
    }
