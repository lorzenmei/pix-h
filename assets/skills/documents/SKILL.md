---
name: documents
description: Create, edit, redline, and inspect `.docx` Word documents with a render-and-verify workflow.
---

# Documents Skill (.docx Read • Create • Edit • Render QA)

Use this portable skill whenever the user asks to create, read, edit, or format `.docx` Word documents.

## Portable Execution & Visual QA Workflow

1. **Create or Edit `.docx` Files (`artifact_run_python` or Python `docx`)**:
   - Use the `artifact_run_python` MCP tool (which has `python-docx`, `lxml`, `Pillow`, and `PyMuPDF` pre-bundled inside Pix on every PC, even if system Python is not installed) or run Python directly.
   - Use clean typography: Word `Title` style for document titles (no underline), `Heading 1`–`Heading 3` for sections, consistent table borders, and explicit cell padding.
2. **Mandatory Visual QA (`render_artifact_pages` + `read`)**:
   - After creating or modifying a `.docx` file, call the `render_artifact_pages` MCP tool with `path="<absolute-path-to-file.docx>"`.
   - Call the `read` tool on the returned page PNG paths to visually inspect layout, spacing, and table alignment before delivering the final `.docx`.
