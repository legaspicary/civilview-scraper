# EagleKey Scraper — Code Walkthrough

A guide to understanding what `scraper.py` does, how it works, and where to look when things break.

---

## What This Script Does

1. Hits the Hudson County sheriff sale page on CivilView
2. Reads the HTML table of sale listings
3. Cleans up the data (splits names, splits addresses)
4. Writes a CSV file to `output/`

That's it. One script, one page, one CSV.

---

## How To Run It

```bash
cd eaglekey-scraper
source .venv/bin/activate
python scraper.py
```

Output lands in `output/hudson_county_sales_YYYY-MM-DD.csv`.

---

## The Data Flow

```
CivilView webpage
       |
       v
  fetch_search_page()    # HTTP GET, returns raw HTML
       |
       v
  parse_table()          # finds the <table>, loops rows, extracts fields
       |
       |--- for each row:
       |       parse_defendant_name()   # "SMITH, JOHN ET AL." → ("JOHN", "SMITH")
       |       parse_address()          # "123 MAIN ST JERSEY CITY NJ 07304"
       |                                #   → street / city / state / zip
       v
  write_csv()            # sanitizes values, writes to .tmp, renames to .csv
```

---

## File Structure

```
eaglekey-scraper/
  scraper.py          # everything lives here
  requirements.txt    # pinned dependencies (httpx, beautifulsoup4, lxml)
  output/             # CSV files go here (gitignored)
  .venv/              # Python virtual environment
```

---

## Key Functions Explained

### `fetch_search_page(client, max_attempts=3)`
**Lines ~170-190**

Makes the HTTP request to CivilView. If the server returns a 5xx error or the connection drops, it retries up to 3 times with exponential backoff (2s, 4s, 8s). A 4xx error (like 404) fails immediately — retrying won't help.

### `parse_table(html)`
**Lines ~195-260**

This is the core parsing function. It:

1. Finds the `<table>` in the HTML (looks for `class="table"`, falls back to searching for any table with "Sheriff" or "Sale" in it)
2. Reads the header row to figure out which column is which — it doesn't hardcode "column 3 = address". Instead it reads the header text and maps it. This means if CivilView reorders columns, the scraper still works.
3. Loops through each `<tr>`, extracts the text from each `<td>`, and builds a record dict.

Returns a tuple: `(list_of_records, warning_count)`.

### `parse_defendant_name(defendant)`
**Lines ~65-120**

This is the most complex function. Defendant names from court records are messy. Here's what it handles, in order:

| Raw Input | Output | What Happened |
|-----------|--------|---------------|
| `SMITH, JOHN` | `("JOHN", "SMITH")` | Standard LAST, FIRST split |
| `JOHN SMITH` | `("JOHN", "SMITH")` | FIRST LAST — split on last space |
| `SMITH, JOHN ET ALS.` | `("JOHN", "SMITH")` | Stripped "ET ALS." suffix |
| `JOHN SMITH A/K/A JOHNNY SMITH` | `("JOHN", "SMITH")` | Stripped alias |
| `JOHN SMITH AND JANE SMITH` | `("JOHN", "SMITH")` | Took first defendant only |
| `ABC HOLDINGS LLC` | `("", "ABC HOLDINGS LLC")` | Detected corporate entity, no split |
| `BIANCA CABRERA, DECEASED` | `("BIANCA", "CABRERA")` | Stripped "DECEASED" |
| `ADOLFO G VELIZ, JR.` | `("ADOLFO G", "VELIZ JR")` | Preserved suffix on last name |

**The regex cascade matters.** The stripping happens in a specific order:
1. Legal suffixes (DECEASED, ET AL, INDIVIDUALLY, etc.)
2. Co-defendant patterns (AND MRS., AND [NAME])
3. Aliases (A/K/A, AKA)
4. Name suffixes (JR, SR, III)
5. Corporate check
6. Comma split or space split

After splitting, there's a **junk token filter** (the `JUNK_TOKENS` set near the top of the file). If "DECEASED" or "INDIVIDUALLY" somehow survives the regex and ends up as a first or last name, this catches it.

### `parse_address(raw_address)`
**Lines ~130-170**

Splits `"123 MAIN ST JERSEY CITY NJ 07304"` into four fields. Works from right to left:

1. **Zip code** — regex grabs 5-digit zip at the end
2. **State** — looks for "NJ" or "NEW JERSEY" before the zip
3. **City** — matches against `HUDSON_CITIES` list, but only if there's a plausible street address before it (must have a number + at least one word). This prevents "HARRISON" in "122 HARRISON AVENUE" from being mistaken for the city of Harrison.
4. **Street** — whatever's left

Also strips "ALSO KNOWN AS" / "AKA" alternate addresses before parsing.

### `sanitize_csv_value(value)`
**Lines ~60-63**

Prevents CSV injection. If a cell starts with `=`, `+`, `-`, `@`, `\t`, or `\r`, Excel/Sheets would interpret it as a formula. This prefixes those with a single quote so they display as text.

### `write_csv(records, output_path)`
**Lines ~265-275**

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
| `detail_url` | `https://salesweb.civilview.com/Sales/SaleDetails?PropertyId=...` | Link to full record |

---

## Known Limitations

These are things the scraper handles gracefully but can't fully fix because the source data is messy:

1. **~15 out of 73 rows have empty `first_name`** — these are either corporate defendants (LLC, INC) or names that don't follow a standard format. The `last_name` field will have the full name string in these cases.

2. **3 out of 73 rows are missing city/state/zip** — addresses that don't match any known Hudson County city and don't have a standard NJ zip format.

3. **Row 4 has last_name = "H"** — this is genuinely truncated data on the CivilView site itself. Nothing we can do.

4. **Row 21 has multiple comma-separated defendants in last_name** — when defendants are separated by commas (not semicolons), the scraper can't reliably tell where the name ends and the next defendant begins. It keeps the full string rather than guessing wrong.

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

---

## Dependencies

| Package | Version | What It Does |
|---------|---------|-------------|
| `httpx` | 0.28.1 | HTTP client (makes web requests) |
| `beautifulsoup4` | 4.14.3 | HTML parser (reads the page structure) |
| `lxml` | 6.0.2 | Fast parser backend for BeautifulSoup |

Versions are pinned in `requirements.txt` so installs are reproducible.
