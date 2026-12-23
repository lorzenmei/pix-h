/** Unread red-dot indicator for the tray / taskbar icon, drawn with Electron nativeImage.
 *
 *  Layout per size `sz` (16, 24, 32, 48, 64, 128, 256):
 *    - keeps the base Pix icon at full size without shrinking or shifting
 *    - draws a crisp anti-aliased red dot (#ef4444) at the top-right corner
 *    - no digits, text, or extra overlay elements
 *  With 0 unread the original icon is returned unchanged.
 */
const DOT_COLOR_BGRA = [68, 68, 239] // #ef4444 in Electron BGRA bitmap order

function hasUnreadDot(unreadCount) {
  return Number.isInteger(unreadCount) && unreadCount > 0
}

function badgeGeometry(sz) {
  const d = Math.max(6, Math.round(sz * 0.34))
  const margin = Math.max(1, Math.round(sz * 0.04))
  const r = d / 2
  return { d, r, cx: sz - r - margin, cy: r + margin }
}

/** Draw a pure anti-aliased red dot onto a BGRA bitmap (Electron's toBitmap format) in place. */
function paintRedDot(bmp, sz) {
  const { r, cx, cy } = badgeGeometry(sz)
  const [bCol, gCol, rCol] = DOT_COLOR_BGRA
  for (let y = Math.max(0, Math.floor(cy - r) - 1); y <= Math.min(sz - 1, Math.ceil(cy + r) + 1); y++) {
    for (let x = Math.max(0, Math.floor(cx - r) - 1); x <= Math.min(sz - 1, Math.ceil(cx + r) + 1); x++) {
      let cover = 0
      for (let sy = 0; sy < 2; sy++) {
        for (let sx = 0; sx < 2; sx++) {
          const px = x + 0.25 + sx * 0.5
          const py = y + 0.25 + sy * 0.5
          if ((px - cx) ** 2 + (py - cy) ** 2 <= r * r) cover++
        }
      }
      if (!cover) continue
      const a = cover / 4
      const i = (y * sz + x) * 4
      const dstA = bmp[i + 3] / 255
      const outA = a + dstA * (1 - a)
      bmp[i] = Math.round((bCol * a + bmp[i] * dstA * (1 - a)) / (outA || 1))
      bmp[i + 1] = Math.round((gCol * a + bmp[i + 1] * dstA * (1 - a)) / (outA || 1))
      bmp[i + 2] = Math.round((rCol * a + bmp[i + 2] * dstA * (1 - a)) / (outA || 1))
      bmp[i + 3] = Math.round(outA * 255)
    }
  }
}

const BADGE_SIZES = [16, 24, 32, 48, 64, 128, 256]

/**
 * Build a red-dot badged icon from a base nativeImage. Returns the base image unchanged for 0.
 * `nativeImage` is passed in so this module stays requireable from plain node tests.
 */
function badgedNativeImage(nativeImage, baseImage, unreadCount) {
  if (!hasUnreadDot(unreadCount) || !baseImage || baseImage.isEmpty()) return baseImage
  const sizes = BADGE_SIZES.filter(sz => sz <= Math.max(baseImage.getSize().width, 128))
  const rendered = sizes.map(sz => {
    const scaled = baseImage.resize({ width: sz, height: sz, quality: 'best' })
    const bmp = scaled.toBitmap()
    paintRedDot(bmp, sz)
    return nativeImage.createFromBitmap(bmp, { width: sz, height: sz })
  })
  return { reps: rendered, bySize: Object.fromEntries(rendered.map(img => [img.getSize().width, img])) }
}

module.exports = { hasUnreadDot, badgeGeometry, paintRedDot, badgedNativeImage, BADGE_SIZES, DOT_COLOR_BGRA }
