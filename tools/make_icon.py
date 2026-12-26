"""產生程式圖示 assets/app.ico（藍色圓角方塊＋白色心電圖折線，與網頁 favicon 相同）。"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "app.ico"

S = 1024  # 先以高解析度繪製再縮小，邊緣較平滑
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 7 / 32), fill=(15, 108, 189, 255))
pts = [(4, 20), (10, 20), (13, 10), (18, 25), (21, 15), (28, 15)]
pts = [(x * S / 32, y * S / 32) for x, y in pts]
w = int(S * 2.8 / 32)
d.line(pts, fill=(255, 255, 255, 255), width=w, joint="curve")
r = w / 2
for x, y in (pts[0], pts[-1]):
    d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 255))

OUT.parent.mkdir(parents=True, exist_ok=True)
img.resize((256, 256), Image.LANCZOS).save(
    OUT, sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)])
print("已產生", OUT.relative_to(ROOT))
