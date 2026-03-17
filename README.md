# CivilView Scraper — Code Walkthrough

A guide to understanding what `scraper.py` does, how it works, and where to look when things break.

---

## What This Script Does

1. Hits the Hudson County sheriff sale page on CivilView
2. Reads the HTML table of sale listings
3. Cleans up the data (splits names, splits addresses, flags edge cases)
4. Writes a CSV file to `output/`

That's it. One script, one page, one CSV.

---

## How To Run It

```bash
cd civilview-scraper
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scraper.py
```

Output lands in `output/hudson_county_sales_YYYY-MM-DD.csv`.

A sample output is available in `sample_output/` for reference.

---

## The Data Flow

```
CivilView webpage
       |
       v
  fetch_search_page()    # HTTP GET with retry, returns raw HTML
       |
       v
  parse_table()          # finds the <table>, loops rows, extracts fields
       |
       |--- for each row:
       |       parse_defendant_name()   # "SMITH, JOHN ET AL." → ("JOHN", "SMITH", "Multiple defendants...")
       |       parse_address()          # "123 MAIN ST JERSEY CITY NJ 07304"
       |                                #   → street / city / state / zip
       v
  write_csv()            # sanitizes values, writes to .tmp, renames to .csv
```

---

## File Structure

```
civilview-scraper/
  scraper.py            # everything lives here
  requirements.txt      # pinned dependencies (httpx, beautifulsoup4, lxml)
  output/               # CSV files go here (gitignored)
  sample_output/        # example CSV for reference
  .venv/                # Python virtual environment
```

---

## Key Functions Explained

### `fetch_search_page(client, max_attempts=3)`

Makes the HTTP request to CivilView. If the server returns a 5xx error or the connection drops, it retries up to 3 times with exponential backoff (2s, 4s, 8s). A 4xx error (like 404) fails immediately — retrying won't help.

### `parse_table(html)`

This is the core parsing function. It:

1. Finds the `<table>` in the HTML (looks for `class="table"`, falls back to searching for any table with "Sheriff" or "Sale" in it)
2. Reads the header row to figure out which column is which — it doesn't hardcode "column 3 = address". Instead it reads the header text and maps it. This means if CivilView reorders columns, the scraper still works.
3. Loops through each `<tr>`, extracts the text from each `<td>`, and builds a record dict.
4. Preserves the raw defendant string in `defendants_raw` so the original data is always available.

Returns a tuple: `(list_of_records, warning_count)`.

### `parse_defendant_name(defendant)`

This is the most complex function. Defendant names from court records are messy. Here's what it handles, in order:

| Raw Input | Output | What Happened |
|-----------|--------|---------------|
| `SMITH, JOHN` | `("JOHN", "SMITH", "")` | Standard LAST, FIRST split |
| `JOHN SMITH` | `("JOHN", "SMITH", "")` | FIRST LAST — split on last space |
| `SMITH, JOHN ET ALS.` | `("JOHN", "SMITH", "...")` | Stripped "ET ALS." suffix |
| `JOHN SMITH A/K/A JOHNNY SMITH` | `("JOHN", "SMITH", "...")` | Stripped alias |
| `JOHN SMITH; JANE SMITH` | `("JOHN", "SMITH", "Multiple defendants...")` | Took first defendant, flagged it |
| `ABC HOLDINGS LLC` | `("", "ABC HOLDINGS LLC", "Corporate entity...")` | Detected corporate, flagged it |
| `BIANCA CABRERA, DECEASED` | `("BIANCA", "CABRERA", "...deceased...")` | Stripped "DECEASED", flagged it |
| `H&Y PASTRIES CORP` | `("", "H&Y PASTRIES CORP", "Corporate entity...")` | Kept `&` inside name intact |
| `ADOLFO G VELIZ, JR.` | `("ADOLFO G", "VELIZ JR", "...")` | Preserved suffix on last name |

The function returns three values: `(first_name, last_name, parse_note)`.

**The regex cascade matters.** The stripping happens in a specific order:
1. Legal suffixes (DECEASED, ET AL, INDIVIDUALLY, etc.) — run twice for nested patterns
2. Co-defendant patterns (AND MRS., AND [NAME])
3. Aliases (A/K/A, AKA)
4. Final cleanup pass for suffixes exposed by earlier stripping
5. Name suffixes (JR, SR, III)
6. Corporate check
7. Comma split or space split

After splitting, there's a **junk token filter** (the `JUNK_TOKENS` set near the top of the file). If "DECEASED" or "INDIVIDUALLY" somehow survives the regex and ends up as a first or last name, this catches it.

**The `parse_note` field** flags records that need human review:
- `"Multiple defendants — using first listed"` — other names are in `defendants_raw`
- `"Corporate entity — no individual name"` — no person to contact
- `"Defendant listed as deceased — may need heirs"` — primary defendant is dead

Notes can stack (e.g. "Multiple defendants — using first listed; Corporate entity — no individual name").

### `parse_address(raw_address)`

Splits `"123 MAIN ST JERSEY CITY NJ 07304"` into four fields.

1. **Zip code + State** — extracted from the full address string first, before any AKA stripping. This matters because some addresses only have city/state/zip in the AKA portion (e.g. `330 MADISON STREET, APT 5 ALSO KNOWN AS 330 MADISON STREET, #5 HOBOKEN NJ 07030`).
2. **AKA stripping** — removes "ALSO KNOWN AS" alternate addresses, keeps the primary.
3. **City** — matches against `HUDSON_CITIES` list, but only if there's a plausible street address before it (must have a number + at least one word). This prevents "HARRISON" in "122 HARRISON AVENUE" from being mistaken for the city of Harrison. If not found in the primary address, falls back to checking the full string.
4. **Street** — whatever's left.

### `sanitize_csv_value(value)`

Prevents CSV injection. If a cell starts with `=`, `+`, `-`, `@`, `\t`, or `\r`, Excel/Sheets would interpret it as a formula. This prefixes those with a single quote so they display as text.

### `write_csv(records, output_path)`

Uses **atomic writes**: writes to a `.tmp` file first, then renames it to the final filename. If the script crashes mid-write, you never end up with a half-written CSV that looks valid.

---

## CSV Output Columns

| Column | Example | Notes |
|--------|---------|-------|
| `sheriff_number` | `20045690` | Unique ID from the court |
| `sales_date` | `3/19/2026` | As formatted on the site |
| `first_name` | `JOHN` | Parsed from defendant. Empty for corporate entities. |
| `last_name` | `SMITH` | Full corporate name goes here if no person name |
| `street_address` | `122 HARRISON AVENUE` | Street only, no city/state/zip |
| `city` | `Jersey City` | Title case |
| `state` | `NJ` | Always NJ for Hudson County |
| `zip_code` | `07304` | 5-digit |
| `plaintiff` | `U.S. BANK NATIONAL ASSOCIATION...` | Raw from site, often very long |
| `defendants_raw` | `JOHN SMITH; JANE SMITH; BANK OF AMERICA` | Full unmodified defendant string from the site |
| `parse_note` | `Multiple defendants — using first listed` | Flags for human review (empty if clean parse) |
| `detail_url` | `https://salesweb.civilview.com/Sales/SaleDetails?PropertyId=...` | Link to full record on CivilView |

---

## Known Limitations

These are things the scraper handles gracefully but can't fully fix because the source data is messy:

1. **~15 out of 73 rows have empty `first_name`** — these are either corporate defendants (LLC, INC) or names that don't follow a standard format. The `last_name` field will have the full name string in these cases. Check `parse_note` for the reason.

2. **Multiple comma-separated defendants** — when defendants are separated by commas (not semicolons), the scraper can't reliably tell where one name ends and the next begins. It keeps the full string in `last_name` and flags it. The original is always in `defendants_raw`.

3. **Hudson County only** — the city list and county ID are currently hardcoded. Adding new counties requires updating the city list and passing a different `countyId`.

---

## When Things Break

**"No records found. The page structure may have changed."**
CivilView changed their HTML. Open the URL in a browser, view source, and look for what the table looks like now. The fix will be in `parse_table()` — specifically how it finds the `<table>` element and how it maps column headers.

**Records scraped but numbers look wrong (way too few)**
Check if CivilView added pagination. Currently the script only fetches one page. Look at the HTML for pagination links or a "next" button.

**Names are suddenly all wrong**
CivilView changed how they format defendant names. Look at the raw HTML for a few rows and compare to what `parse_defendant_name()` expects. The regex patterns near the top of that function are what you'll need to adjust.

**Addresses not splitting correctly**
Either a new city appeared that isn't in `HUDSON_CITIES`, or the address format changed. Add the city to the list, or adjust the regex in `parse_address()`.

**City/state/zip missing for some rows**
The address might only contain location info in an "ALSO KNOWN AS" portion. The parser already handles this, but if a city name isn't in the `HUDSON_CITIES` list, it won't be detected. Add it to the list.

---

## Dependencies

| Package | Version | What It Does |
|---------|---------|-------------|
| `httpx` | 0.28.1 | HTTP client (makes web requests) |
| `beautifulsoup4` | 4.14.3 | HTML parser (reads the page structure) |
| `lxml` | 6.0.2 | Fast parser backend for BeautifulSoup |

Versions are pinned in `requirements.txt` so installs are reproducible.

---

## County ID Reference

CivilView assigns internal IDs to each NJ county. These come from the links on the CivilView homepage.

| County | ID | | County | ID |
|--------|----|---|--------|----|
| Camden | 1 | | Hudson | 10 |
| Essex | 2 | | Union | 15 |
| Burlington | 3 | | Passaic | 17 |
| Cumberland | 6 | | Gloucester | 19 |
| Bergen | 7 | | Salem | 20 |
| Monmouth | 8 | | Atlantic | 25 |
| Morris | 9 | | Hunterdon | 32 |
| Cape May | 52 | | Middlesex | 73 |
| Ocean | 85 | | | |

IDs are not sequential or alphabetical — they're internal database IDs.
