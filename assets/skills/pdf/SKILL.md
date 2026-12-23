---
name: pdf
description: Read, create, inspect, fill AcroForms, and visually verify `.pdf` files using available reportlab, pypdf, pdfplumber, and optional local PyMuPDF (fitz).
---

# PDF Skill (Read • Create • Fill Forms • Render QA)

Use this portable skill whenever the user asks to read, create, edit, fill forms in, or visually inspect `.pdf` files.

## Portable Execution & Visual QA Workflow

Check the workspace dependencies first. Community builds do not bundle PyMuPDF. If it is unavailable, use pypdf or pdfplumber for text and report any unverified rendering instead of claiming visual QA.

1. **Read & Extract PDF Content**:
   - Use `artifact_run_python` with `pdfplumber`, `pypdf`, or `fitz` (PyMuPDF) to extract text, tables, metadata, and form fields (`reader.get_fields()`).
   - For layout-sensitive inspection, call `render_artifact_pages(path="...")` to render PDF pages to high-DPI PNGs and inspect them with `read`.
2. **Create PDFs**:
   - Use `artifact_run_python` with `reportlab` (`reportlab.platypus`, `SimpleDocTemplate`, `Paragraph`, `Table`, `TableStyle`) or `fitz` to generate clean, well-aligned PDF documents.
3. **Fill & Validate AcroForms**:
   - Use `pypdf` (`PdfReader`, `PdfWriter`, `update_page_form_field_values`) to fill interactive PDF forms, then re-open with `PdfReader` to verify field values and call `render_artifact_pages` + `read` to verify visual appearance.
