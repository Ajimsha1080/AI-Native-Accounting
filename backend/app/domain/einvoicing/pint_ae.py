"""
UAE PINT-AE (Peppol BIS Billing 3.0) UBL 2.1 XML generator.
Formats integer fils into 2-decimal AED strings without floats.
"""
from xml.sax.saxutils import escape


def _fils_to_decimal_str(fils: int) -> str:
    sign = "-" if fils < 0 else ""
    abs_val = abs(int(fils))
    return f"{sign}{abs_val // 100}.{abs_val % 100:02d}"


def generate_pint_ae_ubl_xml(
    *,
    invoice_number: str,
    issue_date: str,
    supplier_name: str,
    supplier_trn: str,
    customer_name: str,
    customer_trn: str,
    subtotal_fils: int,
    vat_total_fils: int,
    total_fils: int,
    lines: list[dict],
) -> str:
    """Generates a deterministic UBL 2.1 PINT-AE Invoice XML document."""
    line_xml_parts: list[str] = []
    for idx, line in enumerate(lines, start=1):
        net_str = _fils_to_decimal_str(int(line.get("net_amount_fils", 0)))
        vat_str = _fils_to_decimal_str(int(line.get("vat_amount_fils", 0)))
        qty_milli = int(line.get("quantity_milli", 1000))
        qty_str = f"{qty_milli // 1000}.{qty_milli % 1000:03d}"
        unit_str = _fils_to_decimal_str(int(line.get("unit_price_fils", 0)))
        desc = escape(str(line.get("description_en", "Item")))
        vat_cat = "S" if line.get("vat_treatment", "SR_5") == "SR_5" else "Z"
        pct = "5.00" if vat_cat == "S" else "0.00"
        line_xml_parts.append(
            f"""  <cac:InvoiceLine>
    <cbc:ID>{idx}</cbc:ID>
    <cbc:InvoicedQuantity unitCode="EA">{qty_str}</cbc:InvoicedQuantity>
    <cbc:LineExtensionAmount currencyID="AED">{net_str}</cbc:LineExtensionAmount>
    <cac:Item>
      <cbc:Name>{desc}</cbc:Name>
      <cac:ClassifiedTaxCategory>
        <cbc:ID>{vat_cat}</cbc:ID>
        <cbc:Percent>{pct}</cbc:Percent>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:ClassifiedTaxCategory>
    </cac:Item>
    <cac:Price><cbc:PriceAmount currencyID="AED">{unit_str}</cbc:PriceAmount></cac:Price>
    <cac:TaxTotal><cbc:TaxAmount currencyID="AED">{vat_str}</cbc:TaxAmount></cac:TaxTotal>
  </cac:InvoiceLine>"""
        )

    lines_block = "\n".join(line_xml_parts)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:CustomizationID>urn:peppol:pint:billing-1@ae-1</cbc:CustomizationID>
  <cbc:ProfileID>urn:peppol:bis:billing</cbc:ProfileID>
  <cbc:ID>{escape(invoice_number)}</cbc:ID>
  <cbc:IssueDate>{escape(issue_date)}</cbc:IssueDate>
  <cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>
  <cbc:DocumentCurrencyCode>AED</cbc:DocumentCurrencyCode>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyName><cbc:Name>{escape(supplier_name)}</cbc:Name></cac:PartyName>
      <cac:PartyTaxScheme>
        <cbc:CompanyID>{escape(supplier_trn)}</cbc:CompanyID>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:PartyTaxScheme>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty>
    <cac:Party>
      <cac:PartyName><cbc:Name>{escape(customer_name)}</cbc:Name></cac:PartyName>
      <cac:PartyTaxScheme>
        <cbc:CompanyID>{escape(customer_trn)}</cbc:CompanyID>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:PartyTaxScheme>
    </cac:Party>
  </cac:AccountingCustomerParty>
  <cac:TaxTotal>
    <cbc:TaxAmount currencyID="AED">{_fils_to_decimal_str(vat_total_fils)}</cbc:TaxAmount>
  </cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="AED">{_fils_to_decimal_str(subtotal_fils)}</cbc:LineExtensionAmount>
    <cbc:TaxExclusiveAmount currencyID="AED">{_fils_to_decimal_str(subtotal_fils)}</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="AED">{_fils_to_decimal_str(total_fils)}</cbc:TaxInclusiveAmount>
    <cbc:PayableAmount currencyID="AED">{_fils_to_decimal_str(total_fils)}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
{lines_block}
</Invoice>
"""
