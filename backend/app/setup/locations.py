"""WMS location codes: format check and CSV import (step 3 of the setup screen).

CSV columns: location_code, rack, bay, level   (header row required, `rack` is the rack key
or name, e.g. R-A or "Rack A").
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

CODE_RE = re.compile(r"^[A-Z]-\d{2}-\d{2}$")
REQUIRED_COLUMNS = ("location_code", "rack", "bay", "level")
MAX_ROWS = 20_000


def valid_code(code: str) -> bool:
    return bool(CODE_RE.match(code))


@dataclass
class CsvRow:
    line: int
    code: str
    rack: str
    bay: int
    level: int


@dataclass
class ParseResult:
    rows: list[CsvRow] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)


def parse_locations_csv(text: str) -> ParseResult:
    """Parse and check every row. Rows with problems are reported and skipped; the caller
    decides whether to apply the good rows."""
    result = ParseResult()
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        result.errors.append({"line": 1, "error": f"missing column(s): {', '.join(missing)}"})
        return result
    reader.fieldnames = header
    seen: dict[str, int] = {}
    for i, raw in enumerate(reader, start=2):
        if i - 1 > MAX_ROWS:
            result.errors.append({"line": i, "error": f"more than {MAX_ROWS} rows"})
            break
        row = {k: (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue  # blank line
        code = row["location_code"].upper()
        if not valid_code(code):
            result.errors.append({"line": i, "error": f"bad code '{code[:20]}' (expected like A-03-02)"})
            continue
        try:
            bay, level = int(row["bay"]), int(row["level"])
        except ValueError:
            result.errors.append({"line": i, "error": "bay and level must be whole numbers"})
            continue
        if code in seen:
            result.errors.append({"line": i, "error": f"code {code} already used on line {seen[code]}"})
            continue
        seen[code] = i
        result.rows.append(CsvRow(line=i, code=code, rack=row["rack"], bay=bay, level=level))
    return result
