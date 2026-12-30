# -*- coding: utf-8 -*-
# -*- Python Version: 2.7 -*-

"""Function to parse input string from the user in numeric and 'unit' parts."""

try:
    from typing import Optional, Tuple, Union
except ImportError:
    pass  # IronPython 2.7

import re


def parse_input(_input_string):
    # type: (Union[str, int, float]) -> Tuple[str, Optional[str]]
    """Parse an input string into the 'value part' and the 'units part'.

    examples:
        '0.5 in' returns -> ('0.5', 'IN')
        '0.5" '  returns -> ('0.5', 'IN')
        '0.5'    returns -> ('0.5', None)
        0.5      returns -> ('0.5', None)
        '0.5Btu/hr-Ft2-F' returns -> ('0.5', 'BTU/HR-FT2-F')
        '1.2e-3m' returns -> ('1.2E-3', 'M')
        '45,567 ft2' returns -> ('45567', 'FT2')
    """

    input_string_cleaned = str(_input_string).strip().upper()
    input_string_cleaned = input_string_cleaned.replace("'", "FT").replace('"', "IN")
    input_string_cleaned = re.sub(r"(?<=\d),(?=\d)", "", input_string_cleaned)

    # Match the numeric prefix, including E only when it starts a complete
    # exponent. Digits in the unit (e.g. FT2) belong to the suffix.
    match = re.match(
        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:E[+-]?\d+)?", input_string_cleaned
    )
    end = match.end() if match else 0
    return input_string_cleaned[:end], input_string_cleaned[end:].strip() or None
