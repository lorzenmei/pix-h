---
name: presentations
description: Read, create, edit, and visually verify PowerPoint (`.pptx`) slide decks.
---

# Presentations Skill (.pptx Read • Create • Edit • Slide QA)

Use this portable skill whenever the user asks to create, read, or edit PowerPoint (`.pptx`) presentations or slide decks.

## Portable Execution & Visual QA Workflow

1. **Create & Edit `.pptx` Decks (`artifact_run_python` with `python-pptx`)**:
   - Use `artifact_run_python` (which bundles `python-pptx` and `Pillow` on every PC).
   - Set 16:9 widescreen dimensions (`prs.slide_width = Inches(13.333)`, `prs.slide_height = Inches(7.5)`).
   - Write direct, concise slide headlines and bullet points (avoid AI clichés or verbose paragraphs on slides). Use consistent margins, font sizes, and high-contrast colors.
2. **Mandatory Visual Slide QA (`render_artifact_pages` + `read`)**:
   - After generating or editing a `.pptx` file, call `render_artifact_pages(path="<deck.pptx>")` to render all slides to 16:9 PNG images.
   - Inspect the rendered slide PNGs with `read` to check for text overflow or overlapping shapes before delivering.
