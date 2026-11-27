"""
UAE Corporate Tax (Federal Decree-Law No. 47 of 2022) calculator.
All monetary inputs and outputs are strictly integer fils.
"""
from dataclasses import dataclass

CT_THRESHOLD_FILS = 37_500_000  # AED 375,000
SBR_REVENUE_LIMIT_FILS = 300_000_000  # AED 3,000,000


@dataclass(frozen=True)
class CorporateTaxResult:
    revenue_fils: int
    accounting_profit_fils: int
    adjustments_fils: int
    adjusted_profit_fils: int
    small_business_relief_applied: bool
    loss_utilized_fils: int
    loss_carryforward_fils: int
    taxable_income_fils: int
    tax_payable_fils: int


def compute_uae_corporate_tax(
    *,
    revenue_fils: int,
    accounting_profit_fils: int,
    adjustments_fils: int = 0,
    prior_loss_carryforward_fils: int = 0,
    elect_small_business_relief: bool = False,
    is_qfzp_qualifying_income: bool = False,
) -> CorporateTaxResult:
    """Computes UAE Corporate Tax in integer fils with 0% <= 375k AED and 9% above."""
    adjusted = accounting_profit_fils + adjustments_fils

    # Small Business Relief (Art. 21): revenue <= AED 3M
    if elect_small_business_relief and revenue_fils <= SBR_REVENUE_LIMIT_FILS:
        return CorporateTaxResult(
            revenue_fils=revenue_fils,
            accounting_profit_fils=accounting_profit_fils,
            adjustments_fils=adjustments_fils,
            adjusted_profit_fils=adjusted,
            small_business_relief_applied=True,
            loss_utilized_fils=0,
            loss_carryforward_fils=prior_loss_carryforward_fils,
            taxable_income_fils=0,
            tax_payable_fils=0,
        )

    if adjusted <= 0:
        new_loss = prior_loss_carryforward_fils + abs(adjusted)
        return CorporateTaxResult(
            revenue_fils=revenue_fils,
            accounting_profit_fils=accounting_profit_fils,
            adjustments_fils=adjustments_fils,
            adjusted_profit_fils=adjusted,
            small_business_relief_applied=False,
            loss_utilized_fils=0,
            loss_carryforward_fils=new_loss,
            taxable_income_fils=0,
            tax_payable_fils=0,
        )

    # Tax loss relief capped at 75% of positive taxable income (Art. 37)
    max_loss_offset = (adjusted * 75) // 100
    loss_utilized = min(prior_loss_carryforward_fils, max_loss_offset)
    remaining_loss = prior_loss_carryforward_fils - loss_utilized
    taxable_income = adjusted - loss_utilized

    if is_qfzp_qualifying_income:
        tax_payable = 0
    elif taxable_income <= CT_THRESHOLD_FILS:
        tax_payable = 0
    else:
        excess = taxable_income - CT_THRESHOLD_FILS
        # 9% with half-even rounding in integer fils
        q, r = divmod(excess * 9, 100)
        if r > 50 or (r == 50 and q % 2 == 1):
            q += 1
        tax_payable = q

    return CorporateTaxResult(
        revenue_fils=revenue_fils,
        accounting_profit_fils=accounting_profit_fils,
        adjustments_fils=adjustments_fils,
        adjusted_profit_fils=adjusted,
        small_business_relief_applied=False,
        loss_utilized_fils=loss_utilized,
        loss_carryforward_fils=remaining_loss,
        taxable_income_fils=taxable_income,
        tax_payable_fils=tax_payable,
    )
