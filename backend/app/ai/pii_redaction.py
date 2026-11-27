"""PII redaction before sending prompts or OCR text to external LLMs."""
import re

_EMIRATES_ID_RE = re.compile(r"\b784[- ]?\d{4}[- ]?\d{7}[- ]?\d\b")
_IBAN_AE_RE = re.compile(r"\bAE\d{21}\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UAE_PHONE_RE = re.compile(r"(?:\+971|00971|05\d)[- ]?\d{3}[- ]?\d{4,5}\b")


def redact_pii(text: str) -> str:
    """Masks UAE Emirates IDs, IBANs, emails, and phone numbers."""
    if not text:
        return text
    out = _EMIRATES_ID_RE.sub("[REDACTED_EMIRATES_ID]", text)
    out = _IBAN_AE_RE.sub("[REDACTED_IBAN]", out)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _UAE_PHONE_RE.sub("[REDACTED_PHONE]", out)
    return out
