"""Format checks for medical codes.

These check shape only. Checking that a code actually exists (and is billable on the date of
service) needs the licensed code sets, which this project does not have; see the README.
"""

import re

from prior_auth.models import CodeSystem

# CPT: four digits, then a digit (Category I), F (Category II), T (Category III) or U (PLA).
_CPT = re.compile(r"\d{4}[0-9FTU]")
# HCPCS Level II: a letter A-V followed by four digits.
_HCPCS = re.compile(r"[A-V]\d{4}")
# ICD-10-CM: letter, digit, letter-or-digit, then optionally a dot (which may be left out)
# and one to four more characters. A trailing dot with nothing after it is not valid.
_ICD10 = re.compile(r"([A-Z]\d[0-9A-Z])(?:\.?([0-9A-Z]{1,4}))?")


def procedure_code_system(code: str) -> CodeSystem | None:
    """Which code system a procedure code belongs to, or None if it fits neither."""
    if _CPT.fullmatch(code):
        return CodeSystem.CPT
    if _HCPCS.fullmatch(code):
        return CodeSystem.HCPCS
    return None


def normalize_icd10(code: str) -> str | None:
    """Return the code in its dotted form ("M5416" -> "M54.16"), or None if malformed."""
    match = _ICD10.fullmatch(code)
    if match is None:
        return None
    category, subcategory = match.groups()
    return f"{category}.{subcategory}" if subcategory else category
