---
name: visualize
description: Create interactive HTML visualizations, simulations, and high-DPI charts directly in conversation.
---

# Visualize Skill (Interactive HTML & Inline Charts)

Use this portable skill when an interactive HTML/SVG tool, simulation, or visual chart in the conversation helps the user explore or understand a concept or dataset.

## Workflow

1. **Interactive HTML Visualizations (`visualize_render`)**:
   - Build a clean, self-contained HTML/SVG/Canvas/JS fragment using theme CSS variables (`var(--background)`, `var(--foreground)`, `var(--card)`, `var(--border)`, `var(--primary)`, `var(--viz-series-1)`..`var(--viz-series-6)`).
   - Call the `visualize_render` MCP tool with `title` and `html_fragment` (or `fragment_path`).
   - Include the returned `visualize_directive` in your response so Pix renders a clickable interactive visualization pill in the chat.
2. **Static High-DPI Charts (`artifact_run_python` with `matplotlib` + `read`)**:
   - For scientific or data plots, generate a high-DPI PNG chart via `artifact_run_python` (`matplotlib`), inspect it with `read`, and embed it inline in your Markdown response using `![Chart Title](C:/absolute/path/to/chart.png)`.
