"""
Hudson County CivilView Sheriff Sale Scraper
Scrapes sheriff sale listings from CivilView and outputs clean CSV.
"""

import csv
import logging
import re
import sys
import time
from datetime import date
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

BASE_URL = "https://salesweb.civilview.com"
SEARCH_URL = f"{BASE_URL}/Sales/SalesSearch?countyId=10"
OUTPUT_DIR = Path(__file__).parent / "output"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
}

CSV_FIELDS = [
    "sheriff_number",
    "sales_date",
    "first_name",
    "last_name",
    "street_address",
    "city",
    "state",
    "zip_code",
    "plaintiff",
    "defendants_raw",
    "parse_note",
    "detail_url",
]

JUNK_TOKENS = {
    "DECEASED", "INDIVIDUALLY", "ET AL", "ET AL.", "ET ALS", "ET ALS.",
    "HIS WIFE", "HER HUSBAND", "THEIR HEIRS",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("eaglekey")


def sanitize_csv_value(value: str) -> str:
    if value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def parse_defendant_name(defendant: str) -> tuple[str, str, str]:
    """Returns (first_name, last_name, parse_note)."""
    if not defendant or not defendant.strip():
        return ("", "", "")

    note_parts = []
    has_multiple = bool(re.search(r";|\s&\s|,\s*[A-Z].*,\s*[A-Z]", defendant))
    if has_multiple:
        note_parts.append("Multiple defendants — using first listed")

    # Take the first defendant if multiple (separated by ; or spaced &)
    # Don't split on & inside names like "H&Y PASTRIES"
    primary = re.split(r";|\s&\s", defendant)[0].strip()

    # Strip trailing legal suffixes (run twice to catch nested patterns)
    for _ in range(2):
        primary = re.sub(
            r",?\s*(ET\s+ALS?\.?|HIS\s+WIFE|HER\s+HUSBAND|THEIR\s+HEIRS|"
            r"INDIVIDUALLY|DECEASED|HIS\s+HEIRS.*|HER\s+HEIRS.*|"
            r"EXECUTOR\s+OF\s+THE\s+ESTATE\s+OF\s+.*|"
            r"THE\s+SPOUSE.*|DOMESTIC\s+PARTNER.*|CIVIL\s+UNION\s+PARTNER.*)\s*$",
            "", primary, flags=re.IGNORECASE,
        ).strip()
    primary = primary.rstrip("., ")

    # Strip "AND MRS. ..." / "AND MR. ..." / "MR. OR MRS." co-defendant suffixes
    primary = re.sub(
        r",?\s*(AND\s+)?(MRS?\.|MR\.)\s+(OR\s+MRS?\.\s+)?.*$", "", primary, flags=re.IGNORECASE,
    ).strip()

    # Strip "AND [CO-DEFENDANT]" for joint defendants
    primary = re.sub(
        r",?\s+AND\s+[A-Z].*$", "", primary, flags=re.IGNORECASE,
    ).strip()

    # Strip A/K/A or AKA aliases
    primary = re.sub(
        r"\s+(A/K/A|AKA)\s+.*$", "", primary, flags=re.IGNORECASE,
    ).strip()

    # Final pass — catch legal suffixes exposed by earlier stripping
    primary = re.sub(
        r",?\s*(ET\s+ALS?\.?|INDIVIDUALLY|DECEASED|HIS\s+WIFE|HER\s+HUSBAND)\s*$",
        "", primary, flags=re.IGNORECASE,
    ).strip().rstrip("., ")

    # Strip "ESQ."
    primary = re.sub(r",?\s*ESQ\.?,?\s*", " ", primary, flags=re.IGNORECASE).strip()

    # Extract name suffixes (JR/SR/III) before splitting
    suffix_match = re.search(r",?\s*(JR\.?|SR\.?|III|IV|II)\s*$", primary, flags=re.IGNORECASE)
    name_suffix = ""
    if suffix_match:
        name_suffix = " " + suffix_match.group(1).strip()
        primary = primary[:suffix_match.start()].strip()

    # Check for corporate indicators
    corp_indicators = ["LLC", "INC", "CORP", "BANK", "TRUST", "ASSOC", "L.P.", "L.L.C."]
    upper = primary.upper()
    if any(ind in upper for ind in corp_indicators):
        note_parts.append("Corporate entity — no individual name")
        return ("", primary.strip(), "; ".join(note_parts))

    if "DECEASED" in defendant.upper():
        note_parts.append("Defendant listed as deceased — may need heirs")

    if "," in primary:
        parts = primary.split(",", 1)
        last_name = parts[0].strip() + name_suffix
        first_name = parts[1].strip() if len(parts) > 1 else ""
    elif len(primary.split()) >= 2:
        words = primary.strip().split()
        first_name = " ".join(words[:-1])
        last_name = words[-1] + name_suffix
    else:
        first_name = ""
        last_name = primary.strip() + name_suffix

    # Post-split cleanup: reject known junk tokens from name fields
    if first_name.upper().strip() in JUNK_TOKENS:
        first_name = ""
    if last_name.upper().strip() in JUNK_TOKENS:
        last_name = ""

    return (first_name, last_name, "; ".join(note_parts))


HUDSON_CITIES = [
    "JERSEY CITY", "BAYONNE", "HOBOKEN", "UNION CITY",
    "NORTH BERGEN", "WEST NEW YORK", "KEARNY", "SECAUCUS",
    "HARRISON", "EAST NEWARK", "GUTTENBERG", "WEEHAWKEN",
]


def parse_address(raw_address: str) -> dict:
    """Split a raw address into street, city, state, zip."""
    result = {"street_address": "", "city": "", "state": "", "zip_code": ""}
    if not raw_address or not raw_address.strip():
        return result

    # Extract zip/state/city from the FULL string first (before stripping AKA),
    # because sometimes city/state/zip only appear in the AKA portion.
    full = raw_address.strip()

    # Extract zip code from full string
    zip_match = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", full)
    if zip_match:
        result["zip_code"] = zip_match.group(1)

    # Extract state from full string
    state_match = re.search(r"\b(NJ|NEW JERSEY)\s*(?:\d{5})?\s*$", full, flags=re.IGNORECASE)
    if state_match:
        result["state"] = "NJ"

    # Now get the primary address (before AKA) for street + city extraction
    addr = re.split(r"\s+(?:ALSO\s+KNOWN\s+AS|AKA)\s+", full, flags=re.IGNORECASE)[0].strip()

    # Strip zip/state from working address if present
    addr = re.sub(r"\b\d{5}(?:-\d{4})?\s*$", "", addr).strip()
    addr = re.sub(r"\b(NJ|NEW JERSEY)\s*$", "", addr, flags=re.IGNORECASE).strip()

    # Find city — match only when a plausible street address precedes it
    upper = addr.upper()
    matched_city = ""
    best_pos = -1
    for city in HUDSON_CITIES:
        pos = upper.rfind(city)
        if pos == -1:
            continue
        street_before = addr[:pos].strip().rstrip(",").strip()
        if re.search(r"\d+\s+\S+", street_before):
            if pos > best_pos:
                matched_city = city
                best_pos = pos

    if matched_city:
        result["city"] = matched_city.title()
        result["street_address"] = addr[:best_pos].strip().rstrip(",").strip()
    else:
        # City not in primary address — check the full string (AKA portion)
        full_upper = full.upper()
        for city in HUDSON_CITIES:
            if city in full_upper:
                result["city"] = city.title()
                break
        result["street_address"] = addr.strip().rstrip(",").strip()

    return result


def fetch_search_page(client: httpx.Client, max_attempts: int = 3) -> str:
    """Fetch the search results page with retry logic."""
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(SEARCH_URL)
            resp.raise_for_status()
            return resp.text
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                raise
            if attempt == max_attempts:
                raise
            wait = 2 ** attempt
            log.warning("HTTP %s on attempt %d/%d, retrying in %ds",
                        e.response.status_code, attempt, max_attempts, wait)
            time.sleep(wait)
        except httpx.RequestError as e:
            if attempt == max_attempts:
                raise
            wait = 2 ** attempt
            log.warning("Request error on attempt %d/%d: %s, retrying in %ds",
                        attempt, max_attempts, e, wait)
            time.sleep(wait)


def parse_table(html: str) -> tuple[list[dict], int]:
    """Parse the results table. Returns (records, parse_warning_count)."""
    soup = BeautifulSoup(html, "lxml")

    table = soup.find("table", class_="table")
    if not table:
        tables = soup.find_all("table")
        for t in tables:
            if t.find("th") and ("Sheriff" in t.get_text() or "Sale" in t.get_text()):
                table = t
                break

    if not table:
        log.warning("Could not find results table on page.")
        return [], 0

    rows = table.find_all("tr")
    if not rows:
        return [], 0

    # Detect header row and map column indices
    headers_raw = [th.get_text(strip=True).lower() for th in rows[0].find_all(["th", "td"])]
    col_map = {}
    for i, h in enumerate(headers_raw):
        if "sheriff" in h:
            col_map["sheriff_number"] = i
        elif "date" in h:
            col_map["sales_date"] = i
        elif "address" in h or "property" in h:
            col_map["address"] = i
        elif "plaintiff" in h:
            col_map["plaintiff"] = i
        elif "defendant" in h:
            col_map["defendant"] = i

    records = []
    warnings = 0

    for row in rows[1:]:
        cells = row.find_all("td")
        if not cells:
            continue

        try:
            def cell_text(key, _cells=cells, _col_map=col_map):
                idx = _col_map.get(key)
                if idx is not None and idx < len(_cells):
                    return _cells[idx].get_text(strip=True)
                return ""

            sheriff_number = cell_text("sheriff_number")
            sales_date = cell_text("sales_date")
            address = cell_text("address")
            plaintiff = cell_text("plaintiff")
            defendant = cell_text("defendant")

            # Extract detail URL — only accept same-domain links
            detail_url = ""
            link = row.find("a", href=True)
            if link:
                href = link["href"]
                if href.startswith("/"):
                    detail_url = BASE_URL + href
                elif href.startswith(BASE_URL):
                    detail_url = href

            first_name, last_name, parse_note = parse_defendant_name(defendant)
            addr_parts = parse_address(address)

            records.append({
                "sheriff_number": sheriff_number,
                "sales_date": sales_date,
                "first_name": first_name,
                "last_name": last_name,
                "street_address": addr_parts["street_address"],
                "city": addr_parts["city"],
                "state": addr_parts["state"],
                "zip_code": addr_parts["zip_code"],
                "plaintiff": plaintiff,
                "defendants_raw": defendant,
                "parse_note": parse_note,
                "detail_url": detail_url,
            })
        except Exception as e:
            warnings += 1
            log.warning("Could not parse row: %s", e)

    return records, warnings


def write_csv(records: list[dict], output_path: Path) -> None:
    """Write records to CSV with injection sanitization."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp")
    try:
        with open(tmp_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for record in records:
                writer.writerow({k: sanitize_csv_value(v) for k, v in record.items()})
        tmp_path.rename(output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def main():
    log.info("Hudson County Sheriff Sale Scraper")

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=30.0) as client:
        log.info("Fetching %s", SEARCH_URL)
        try:
            html = fetch_search_page(client)
        except httpx.HTTPStatusError as e:
            log.error("HTTP %s fetching search page.", e.response.status_code)
            sys.exit(1)
        except httpx.RequestError as e:
            log.error("Request failed: %s", e)
            sys.exit(1)

        log.info("Parsing results table...")
        records, parse_warnings = parse_table(html)

        if not records:
            log.error("No records found. The page structure may have changed.")
            sys.exit(1)

        output_file = OUTPUT_DIR / f"hudson_county_sales_{date.today().isoformat()}.csv"
        write_csv(records, output_file)

        log.info("Records scraped: %d", len(records))
        if parse_warnings:
            log.warning("Rows with parse errors: %d", parse_warnings)
        log.info("Output: %s", output_file)


if __name__ == "__main__":
    main()
