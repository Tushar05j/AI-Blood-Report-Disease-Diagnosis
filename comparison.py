"""Safe comparison utilities for normalized CBC measurements."""

import re
import math

CBC_PARAMETERS = ("WBC", "RBC", "HGB", "PLT", "NEUT", "LYMPH", "MONO", "EOS", "BASO")

# Canonical unit families. Equivalent spellings are normalized; incompatible
# measurement dimensions (e.g. % vs absolute count) remain distinct.
UNIT_ALIASES = {
    "10^3/ul": "10^3/ul",
    "10^3/mm3": "10^3/ul",       # 1 mm3 = 1 µL
    "10^3/mm^3": "10^3/ul",
    "10^3/µl": "10^3/ul",
    "10^3/microliter": "10^3/ul",
    "10^6/ul": "10^6/ul",
    "10^6/mm3": "10^6/ul",
    "10^6/mm^3": "10^6/ul",
    "10^6/µl": "10^6/ul",
    "million/ul": "10^6/ul",
    "million/µl": "10^6/ul",
    "miln/cumm": "10^6/ul",       # Medanta spelling: million per cubic mm
    "million/cumm": "10^6/ul",
    "miln/mm3": "10^6/ul",
    "million/mm3": "10^6/ul",
    "g/dl": "g/dl",
    "gm/dl": "g/dl",
    "gram/dl": "g/dl",
    "fl": "fl",
    "pg": "pg",
    "%": "%",
    "percent": "%",
    "percentage": "%",
    "/hpf": "/hpf",
}


def normalize_unit(unit):
    if unit is None:
        return None
    s = str(unit).strip().lower()
    s = s.replace("μ", "µ").replace("μ", "µ")
    s = s.replace("microlitre", "microliter").replace("microlitres", "microliter")
    s = re.sub(r"\b(?:normal|high|low|borderline|abnormal|critical)\b", "", s)
    s = s.replace("µl", "ul").replace("μl", "ul")
    s = s.replace("³", "^3").replace("⁶", "^6")
    s = s.replace("×", "x")
    s = re.sub(r"\s+", "", s)
    s = s.replace("10³", "10^3").replace("10⁶", "10^6")
    # Standardize common spelling and separator variants.
    s = s.replace("mm^3", "mm3").replace("cumm", "mm3")
    s = s.replace("10^3/uL".lower(), "10^3/ul")
    s = s.replace("10^6/uL".lower(), "10^6/ul")
    return UNIT_ALIASES.get(s, s)


def _valid_number(value):
    try:
        number = float(value)
        return math.isfinite(number)
    except (TypeError, ValueError):
        return False


def _unit_dimension(parameter, unit):
    normalized = normalize_unit(unit)
    if normalized is None:
        return None
    if normalized == "%":
        return "percentage"
    if parameter in {"WBC", "PLT", "NEUT", "LYMPH", "MONO", "EOS", "BASO"}:
        if normalized == "10^3/ul":
            return "absolute_count_10^3_ul"
    if parameter == "RBC" and normalized == "10^6/ul":
        return "red_cell_count_10^6_ul"
    if parameter == "HGB" and normalized == "g/dl":
        return "hemoglobin_g_dl"
    return normalized


def compare_reference_range(value, reference_range):
    if not reference_range:
        return "Not available"
    low = reference_range.get("low")
    high = reference_range.get("high")
    if not _valid_number(low) or not _valid_number(high):
        return "Not available"
    if value < float(low):
        return "Below range"
    if value > float(high):
        return "Above range"
    return "Within range"


def calculate_change(previous_value, latest_value):
    absolute = float(latest_value) - float(previous_value)
    percentage = None if float(previous_value) == 0 else absolute / abs(float(previous_value)) * 100
    direction = "Increased" if absolute > 0 else "Decreased" if absolute < 0 else "Unchanged"
    return {
        "absolute_change": round(absolute, 3),
        "percentage_change": round(percentage, 2) if percentage is not None else None,
        "direction": direction,
    }


def compare_reports(previous_report, latest_report):
    previous_values = previous_report.get("cbc_values", {})
    latest_values = latest_report.get("cbc_values", {})
    rows = []

    for parameter in CBC_PARAMETERS:
        previous = previous_values.get(parameter)
        latest = latest_values.get(parameter)

        if previous is None or latest is None:
            rows.append({
                "parameter": parameter,
                "status": "Missing",
                "message": "Parameter was not confidently extracted from both CBC sections.",
            })
            continue

        pv, lv = previous.get("value"), latest.get("value")
        if not _valid_number(pv) or not _valid_number(lv):
            rows.append({
                "parameter": parameter,
                "status": "Invalid",
                "message": "One or both extracted values are not valid finite numbers.",
            })
            continue

        pu, lu = previous.get("unit"), latest.get("unit")
        if not pu or not lu:
            rows.append({
                "parameter": parameter,
                "status": "Unit missing",
                "previous_unit": pu,
                "latest_unit": lu,
                "message": "Unit missing. Verify the source report before comparison.",
            })
            continue

        pnorm, lnorm = normalize_unit(pu), normalize_unit(lu)
        pdim, ldim = _unit_dimension(parameter, pu), _unit_dimension(parameter, lu)
        if pnorm != lnorm or pdim != ldim:
            rows.append({
                "parameter": parameter,
                "status": "Unit mismatch",
                "previous_unit": pu,
                "latest_unit": lu,
                "message": "Measurements are not in the same recognized unit. No numerical comparison was performed.",
            })
            continue

        change = calculate_change(pv, lv)
        rows.append({
            "parameter": parameter,
            "previous_value": float(pv),
            "latest_value": float(lv),
            "unit": pnorm,
            "previous_unit": pu,
            "latest_unit": lu,
            **change,
            "previous_reference_status": compare_reference_range(pv, previous.get("reference_range")),
            "latest_reference_status": compare_reference_range(lv, latest.get("reference_range")),
            "previous_reference_range": previous.get("reference_range"),
            "latest_reference_range": latest.get("reference_range"),
            "status": "Compared",
            "message": "Numerically comparable units. Interpret clinically with a qualified professional.",
        })

    return {
        "previous_report_date": previous_report.get("report_date"),
        "latest_report_date": latest_report.get("report_date"),
        "results": rows,
    }
