---
name: spreadsheets
description: Create, modify, analyze, and visualize spreadsheet files (`.xlsx`, `.csv`, `.tsv`) with formulas, formatting, tables, and visual sheet previews.
---

# Spreadsheets Skill (.xlsx / .csv Create • Edit • Formulas • Visual QA)

Use this portable skill whenever the user asks to create, edit, analyze, or format `.xlsx`, `.csv`, or `.tsv` spreadsheets.

## Portable Execution & Workflow

1. **Create & Edit Workbooks (`artifact_run_python` with `openpyxl` / `xlsxwriter`)**:
   - Use `artifact_run_python` (which bundles `openpyxl`, `xlsxwriter`, `Pillow`, and `matplotlib` on every PC).
   - Structure workbooks clearly: separate raw inputs/assumptions from calculated build rows and summary outputs.
   - Always use dynamic Excel formulas (`=SUM(...)`, `=INDEX(..., MATCH(...))`, `=IF(...)`) rather than hardcoded calculated numbers, and set explicit column widths (`ws.column_dimensions[col].width`) and number formats (`#,##0`, `0.0%`, `$#,##0.00`).
2. **Visual Verification (`render_artifact_pages` + `read`)**:
   - Call `render_artifact_pages(path="<workbook.xlsx>")` to render each worksheet into a PNG preview image, and inspect it with `read` to verify column widths, headers, and formatting.
