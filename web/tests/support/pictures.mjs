// What stands behind a picture of foreman: nothing (docs/FRONTEND.md, "Where foreman stands").
export const NO_BOX = ["rgba(0, 0, 0, 0)", "none", "none", "0px", "none", "0px"];
export const box = (loc) => loc.evaluate((n) => {
  const s = getComputedStyle(n);
  return [s.backgroundColor, s.backgroundImage, s.boxShadow, s.borderTopWidth, s.outlineStyle, s.borderTopLeftRadius];
});

// Alpha of the four corners of an <img> or <canvas>, and of its middle: [0, 0, 0, 0, 255] for foreman on no background.
export const alphas = (loc) => loc.evaluate(async (n) => {
  const img = new Image();
  img.src = n.tagName === "CANVAS" ? n.toDataURL() : n.src;
  await img.decode();
  const c = document.createElement("canvas");
  const [w, h] = [c.width, c.height] = [img.width, img.height];
  const g = c.getContext("2d");
  g.drawImage(img, 0, 0);
  return [[0, 0], [w - 1, 0], [0, h - 1], [w - 1, h - 1], [w >> 1, h >> 1]].map(([x, y]) => g.getImageData(x, y, 1, 1).data[3]);
});
