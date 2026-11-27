"""Server-side UAE VAT calculation using strict integer fils and half-even rounding."""

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

VALID_VAT_TREATMENTS = {"SR_5", "ZR", "EX", "OOS", "RCM"}
VALID_EMIRATES = {
    "ABU_DHABI",
    "DUBAI",
    "SHARJAH",
    "AJMAN",
    "UMM_AL_QUWAIN",
    "RAS_AL_KHAIMAH",
    "FUJAIRAH",
}


def calculate_line_vat_fils(net_amount_fils: int, vat_treatment: str) -> int:
    """Computes VAT in integer fils using banker's (half-even) rounding.

    For RCM, self-assessed VAT is 5% (tracked for GL self-assessment), while for ZR/EX/OOS it is 0.
    """
    if net_amount_fils < 0:
        raise ValueError("net_amount_fils must be non-negative.")
    treatment = vat_treatment.strip().upper()
    if treatment not in VALID_VAT_TREATMENTS:
        raise ValueError(f"Unsupported VAT treatment: {vat_treatment}")
    if treatment in ("SR_5", "RCM"):
        vat_dec = (Decimal(net_amount_fils) * Decimal("5") / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_EVEN
        )
        return int(vat_dec)
    return 0


def compute_document_lines_and_totals(
    lines: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, int, int, int]:
    """Computes per-line net, VAT, and document totals in integer fils.

    Returns: (computed_lines, subtotal_fils, payable_vat_fils, rcm_vat_fils, total_fils)
    Note: RCM VAT is self-assessed by the recipient, so it is NOT added to vendor payable total_fils.
    """
    if not lines:
        raise ValueError("Document must have at least one line item.")

    computed: list[dict[str, Any]] = []
    subtotal_fils = 0
    payable_vat_fils = 0
    rcm_vat_fils = 0

    for idx, line in enumerate(lines, start=1):
        qty_milli = int(line.get("quantity_milli", 1000))
        unit_price_fils = int(line.get("unit_price_fils", 0))
        if qty_milli <= 0 or unit_price_fils < 0:
            raise ValueError(f"Line {idx} has invalid quantity or unit price.")

        net_dec = (Decimal(qty_milli) * Decimal(unit_price_fils) / Decimal("1000")).quantize(
            Decimal("1"), rounding=ROUND_HALF_EVEN
        )
        net_fils = int(net_dec)

        treatment = str(line.get("vat_treatment", "SR_5")).strip().upper()
        emirate = str(line.get("emirate", "DUBAI")).strip().upper()
        if emirate not in VALID_EMIRATES:
            raise ValueError(f"Line {idx} has invalid emirate: {emirate}")

        vat_fils = calculate_line_vat_fils(net_fils, treatment)
        line_total_fils = net_fils if treatment == "RCM" else net_fils + vat_fils

        subtotal_fils += net_fils
        if treatment == "RCM":
            rcm_vat_fils += vat_fils
        else:
            payable_vat_fils += vat_fils

        computed.append(
            {
                "line_number": idx,
                "description_en": str(line.get("description_en") or "Line item"),
                "description_ar": line.get("description_ar"),
                "quantity_milli": qty_milli,
                "unit_price_fils": unit_price_fils,
                "net_amount_fils": net_fils,
                "vat_treatment": treatment,
                "vat_amount_fils": vat_fils,
                "total_fils": line_total_fils,
                "emirate": emirate,
                "account_code": str(line.get("account_code") or "4000"),
            }
        )

    total_fils = subtotal_fils + payable_vat_fils
    return computed, subtotal_fils, payable_vat_fils, rcm_vat_fils, total_fils
