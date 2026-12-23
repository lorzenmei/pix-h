---
name: imagegen
description: Generate or edit raster bitmap images (`.png`) for UI mockups, icons, illustrations, textures, or transparent cutouts.
---

# ImageGen Skill (Generate & Edit Raster Images)

Use this portable skill when the user asks to generate or edit a raster bitmap image (`.png`, `.jpg`, `.webp`).

## Workflow

1. **Call the `image_gen` MCP Tool**:
   - Call `image_gen(prompt="...", output_path="...", size="1024x1024", background="opaque" | "transparent")`.
   - `image_gen` automatically uses the configured OpenAI-compatible `/v1/images/generations` endpoint when available and falls back to high-DPI local raster synthesis when offline.
2. **Visual Verification & Inline Display**:
   - Call `read` on the generated `output_path` to inspect the image, and include `![Description](C:/absolute/path/to/image.png)` in your response so the user sees it inline.
