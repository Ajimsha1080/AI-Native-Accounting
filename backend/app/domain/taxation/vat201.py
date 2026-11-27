"""UAE FTA VAT 201 14-Box Calculation Engine (Federal Decree-Law No. 8 of 2017)."""

from typing import Any, TypedDict

EMIRATES = ["ABU_DHABI", "DUBAI", "SHARJAH", "AJMAN", "UMM_AL_QUWAIN", "RAS_AL_KHAIMAH", "FUJAIRAH"]
EMIRATE_BOX_CODES = {
    "ABU_DHABI": "1a",
    "DUBAI": "1b",
    "SHARJAH": "1c",
    "AJMAN": "1d",
    "UMM_AL_QUWAIN": "1e",
    "RAS_AL_KHAIMAH": "1f",
    "FUJAIRAH": "1g",
}


class BoxData(TypedDict):
    amount_fils: int
    vat_fils: int
    adjustment_fils: int
    line_ids: list[str]
    drilldown_lines: list[dict[str, Any]]


def _empty_box() -> BoxData:
    return {
        "amount_fils": 0,
        "vat_fils": 0,
        "adjustment_fils": 0,
        "line_ids": [],
        "drilldown_lines": [],
    }


def _to_drilldown(line: dict[str, Any], amount: int, vat: int) -> dict[str, Any]:
    return {
        "lineId": str(line.get("id", "")),
        "voucherNumber": str(line.get("entry_number", "")),
        "date": str(line.get("entry_date", "")),
        "counterpartyTrn": line.get("trn") or "",
        "description": str(line.get("description", "")),
        "emirate": str(line.get("emirate", "DUBAI")),
        "netMinorUnits": str(amount),
        "vatMinorUnits": str(vat),
        "isAdjustment": bool(line.get("is_adjustment", False)),
    }


def calculate_vat_201_return(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Computes statutory 14-box UAE VAT 201 Return from posted journal lines.
    Supports:
    - 1a-1g per Emirate (with adjustments column, credit notes, and bad-debt relief)
    - Box 2: Tourist Refunds (reduces output tax)
    - Box 3: Reverse Charge Supplies (Output)
    - Box 4: Zero-Rated Supplies
    - Box 5: Exempt Supplies
    - Box 6: Goods Imported into the UAE
    - Box 7: Adjustments to Goods Imported
    - Box 8: Total Output Tax Due (sum of 1a-1g + Box 2 + Box 3 + Box 6 + Box 7 + adjustments)
    - Box 9: Standard-Rated Expenses (Input VAT)
    - Box 10: Reverse Charge Expenses (Input VAT)
    - Box 11: Total Recoverable Tax (Box 9 + Box 10)
    - Box 12: Total Due Tax (= Box 8)
    - Box 13: Total Recoverable Tax (= Box 11)
    - Box 14: Net VAT Payable / (Refundable) (= Box 12 - Box 13)
    """
    emirate_boxes: dict[str, BoxData] = {e: _empty_box() for e in EMIRATES}

    box2 = _empty_box()  # Tourist refunds (negative output tax / reduces output tax)
    box3 = _empty_box()  # RCM output
    box4 = _empty_box()  # Zero-rated
    box5 = _empty_box()  # Exempt
    box6 = _empty_box()  # Customs imports
    box7 = _empty_box()  # Customs import adjustments

    box9 = _empty_box()  # Standard input VAT
    box10 = _empty_box()  # RCM input VAT

    for line in lines:
        raw_amount = int(line.get("amount_fils", 0))
        raw_vat = int(line.get("vat_amount_fils", 0))
        rate = str(line.get("vat_rate") or "").upper()
        direction = str(line.get("direction") or "").upper()
        emirate = str(line.get("emirate") or "DUBAI").upper()
        line_id = str(line.get("id", ""))
        is_adj = bool(line.get("is_adjustment", False))
        is_bad_debt = bool(line.get("is_bad_debt_relief", False))
        is_tourist = bool(line.get("is_tourist_refund", False))

        if not rate:
            continue

        # Tourist refunds (Box 2) reduce output tax when debited on Output VAT / Sales adjustment
        if is_tourist or rate == "TOURIST_REFUND":
            sign = -1 if direction == "DEBIT" else 1
            amt = sign * raw_amount
            vat = sign * raw_vat
            box2["amount_fils"] += amt
            box2["vat_fils"] += vat
            box2["line_ids"].append(line_id)
            box2["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            continue

        # Imports (Box 6 & 7)
        if rate.startswith("IMPORT_ADJ") or (rate.startswith("IMPORT") and is_adj):
            sign = -1 if direction == "CREDIT" else 1
            amt = sign * raw_amount
            vat = sign * raw_vat
            box7["amount_fils"] += amt
            box7["vat_fils"] += vat
            box7["adjustment_fils"] += vat
            box7["line_ids"].append(line_id)
            box7["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            continue

        if rate.startswith("IMPORT"):
            amt = raw_amount
            vat = raw_vat
            box6["amount_fils"] += amt
            box6["vat_fils"] += vat
            box6["line_ids"].append(line_id)
            box6["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            continue

        # Sales / Output VAT (or Credit Notes / Bad Debt Relief reducing Output VAT when DEBIT on revenue/output)
        if direction == "CREDIT" or (direction == "DEBIT" and (is_adj or is_bad_debt) and rate.startswith("SR_5")):
            sign = -1 if (direction == "DEBIT" and (is_adj or is_bad_debt)) else 1
            amt = sign * raw_amount
            vat = sign * raw_vat

            if rate.startswith("SR_5"):
                target_em = (
                    "DUBAI"
                    if "DXB" in rate
                    else "ABU_DHABI"
                    if "AUH" in rate
                    else "SHARJAH"
                    if "SHJ" in rate
                    else (emirate if emirate in emirate_boxes else "DUBAI")
                )
                if is_adj or is_bad_debt:
                    emirate_boxes[target_em]["adjustment_fils"] += vat
                else:
                    emirate_boxes[target_em]["amount_fils"] += amt
                    emirate_boxes[target_em]["vat_fils"] += vat
                emirate_boxes[target_em]["line_ids"].append(line_id)
                emirate_boxes[target_em]["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            elif rate.startswith("RCM") and direction == "CREDIT":
                box3["amount_fils"] += amt
                box3["vat_fils"] += vat
                box3["line_ids"].append(line_id)
                box3["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            elif rate.startswith("ZR") and direction == "CREDIT":
                box4["amount_fils"] += amt
                box4["line_ids"].append(line_id)
                box4["drilldown_lines"].append(_to_drilldown(line, amt, 0))
            elif rate.startswith("EX") and direction == "CREDIT":
                box5["amount_fils"] += amt
                box5["line_ids"].append(line_id)
                box5["drilldown_lines"].append(_to_drilldown(line, amt, 0))

        # Purchases / Input Tax (or purchase credit notes reducing Input VAT when CREDIT + is_adj)
        elif direction == "DEBIT" or (direction == "CREDIT" and is_adj and rate.startswith(("SR_5", "INPUT_SR"))):
            sign = -1 if (direction == "CREDIT" and is_adj) else 1
            amt = sign * raw_amount
            vat = sign * raw_vat
            if rate.startswith(("SR_5", "INPUT_SR")):
                if is_adj:
                    box9["adjustment_fils"] += vat
                else:
                    box9["amount_fils"] += amt
                    box9["vat_fils"] += vat
                box9["line_ids"].append(line_id)
                box9["drilldown_lines"].append(_to_drilldown(line, amt, vat))
            elif rate.startswith("RCM") and direction == "DEBIT":
                box10["amount_fils"] += amt
                box10["vat_fils"] += vat
                box10["line_ids"].append(line_id)
                box10["drilldown_lines"].append(_to_drilldown(line, amt, vat))

    total_box1_amount = sum(b["amount_fils"] for b in emirate_boxes.values())
    total_box1_vat = sum(b["vat_fils"] + b["adjustment_fils"] for b in emirate_boxes.values())

    # Box 8: Total Output Tax Due
    box8_total_output_vat = (
        total_box1_vat + box2["vat_fils"] + box3["vat_fils"] + box6["vat_fils"] + box7["vat_fils"]
    )

    # Box 11: Total Recoverable Tax
    box11_total_input_vat = box9["vat_fils"] + box9["adjustment_fils"] + box10["vat_fils"]

    # Box 12, 13, 14
    box12_total_due = box8_total_output_vat
    box13_total_recoverable = box11_total_input_vat
    box14_net_tax = box12_total_due - box13_total_recoverable

    return {
        "box1_emirates": emirate_boxes,
        "box1_total_amount_fils": total_box1_amount,
        "box1_total_vat_fils": total_box1_vat,
        "box2_tourist_refund": box2,
        "box3_rcm_output": box3,
        "box4_zero_rated": box4,
        "box5_exempt": box5,
        "box6_customs_imports": box6,
        "box7_customs_adjustments": box7,
        "box8_total_output_tax_fils": box8_total_output_vat,
        "box9_standard_expenses": box9,
        "box10_rcm_expenses": box10,
        "box11_total_recoverable_tax_fils": box11_total_input_vat,
        "box12_total_due_tax_fils": box12_total_due,
        "box13_total_recoverable_tax_fils": box13_total_recoverable,
        "box14_net_tax_payable_fils": box14_net_tax,
        # Backward-compat alias for existing callers
        "box12_net_tax_payable_fils": box14_net_tax,
        "requires_advisor_verification": True,
        "verification_notice": "VERIFY WITH UAE TAX ADVISOR",
    }
