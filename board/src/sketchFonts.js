// Wait until Excalidraw has registered and loaded the sketch webfont before
// measuring text. Excalidraw registers its @font-face rules only after mount,
// so an early canvas measure falls back to a narrower system font and clips
// rendered labels.
export const SKETCH_FONT = "Excalifont";
export const SKETCH_FONT_PROBE = "A lever trades distance for force";

export async function waitForSketchFonts(
  doc = globalThis.document,
  {
    font = SKETCH_FONT,
    probeText = SKETCH_FONT_PROBE,
    timeoutMs = 3000,
    intervalMs = 50,
  } = {}
) {
  const fonts = doc && doc.fonts;
  if (!fonts || typeof fonts.load !== "function") return false;
  const probe = `20px ${font}`;
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      const faces = await fonts.load(probe, probeText);
      const loaded =
        Array.isArray(faces)
          ? faces.length > 0
          : Boolean(faces && typeof faces.length === "number" && faces.length > 0);
      if (loaded && (typeof fonts.check !== "function" || fonts.check(probe, probeText))) {
        return true;
      }
    } catch (e) {
      // Font faces are not registered yet; retry until the deadline.
    }
    if (Date.now() >= deadline) return false;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}
