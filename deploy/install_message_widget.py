#!/usr/bin/env python3
"""Install the Mesaj Pro helper widget into static DansMagazin pages."""

import argparse
from pathlib import Path
import re


WIDGET_TAG = '<script src="https://mesaj.pro/widget.js" data-account="d71553be-76fb-4375-948e-dc80cb86dc0b" async></script>'
WIDGET_STYLE = '''<style id="dm-live-help-style">
.cbw-bubble {
  width: auto !important;
  min-width: 158px !important;
  height: 56px !important;
  padding: 0 18px !important;
  border: 2px solid #ffd166 !important;
  border-radius: 28px !important;
  background: linear-gradient(135deg,#d90b42 0%,#ff5b35 100%) !important;
  color: #fff !important;
  box-shadow: 0 12px 28px rgba(73,4,23,.34),0 0 0 4px rgba(255,209,102,.16) !important;
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
  gap: 9px !important;
  font-size: 0 !important;
  font-family: Inter,system-ui,-apple-system,"Segoe UI",sans-serif !important;
  transition: transform .2s ease,box-shadow .2s ease !important;
}
.cbw-bubble::before {
  content: "🕺";
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: rgba(255,255,255,.96);
  display: grid;
  place-items: center;
  font-size: 23px;
  line-height: 1;
  box-shadow: 0 3px 10px rgba(67,5,22,.2);
  transform-origin: 50% 100%;
  animation: dm-help-dance 1.15s ease-in-out infinite;
}
.cbw-bubble::after { content: "Canlı Yardım"; font-size: 15px; font-weight: 800; line-height: 1; white-space: nowrap; }
.cbw-bubble:hover { transform: translateY(-2px) scale(1.02) !important; box-shadow: 0 16px 34px rgba(73,4,23,.42),0 0 0 5px rgba(255,209,102,.22) !important; }
.cbw-bubble:focus-visible { outline: 3px solid #ffd166 !important; outline-offset: 3px !important; }
@keyframes dm-help-dance {
  0%,100% { transform: translateY(1px) rotate(-8deg); }
  25% { transform: translateY(-5px) rotate(7deg); }
  50% { transform: translateY(0) rotate(-3deg) scale(1.06); }
  75% { transform: translateY(-4px) rotate(8deg); }
}
@media (prefers-reduced-motion:reduce) { .cbw-bubble::before { animation: none; } }
@media (max-width:600px) {
  .cbw-bubble { min-width: 144px !important; height: 52px !important; right: 14px !important; bottom: 14px !important; padding: 0 15px !important; }
  .cbw-bubble::after { font-size: 14px; }
}
</style>'''


def install(root: Path) -> tuple[int, int, list[str]]:
    changed = 0
    unchanged = 0
    missing_body = []
    for page in sorted(root.rglob("*.html")):
        if page.name.startswith("._"):
            continue
        try:
            text = page.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            missing_body.append(f"unreadable:{page.relative_to(root)}")
            continue
        updated = text
        if 'id="dm-live-help-style"' in updated:
            updated = re.sub(
                r'<style id="dm-live-help-style">.*?</style>',
                WIDGET_STYLE,
                updated,
                count=1,
                flags=re.DOTALL,
            )
        else:
            if "</head>" not in updated:
                missing_body.append(f"missing-head:{page.relative_to(root)}")
                continue
            updated = updated.replace("</head>", f"  {WIDGET_STYLE}\n</head>", 1)
        if WIDGET_TAG not in updated:
            if "</body>" not in updated:
                missing_body.append(str(page.relative_to(root)))
                continue
            updated = updated.replace("</body>", f"  {WIDGET_TAG}\n</body>", 1)
        if updated == text:
            unchanged += 1
            continue
        if "</body>" not in updated:
            missing_body.append(str(page.relative_to(root)))
            continue
        page.write_text(updated, encoding="utf-8")
        changed += 1
    return changed, unchanged, missing_body


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    if not args.root.is_dir():
        raise SystemExit(f"Site klasoru bulunamadi: {args.root}")
    changed, unchanged, missing_body = install(args.root)
    print(f"changed={changed} unchanged={unchanged} missing_body={len(missing_body)}")
    for relative_path in missing_body:
        print(f"missing-body: {relative_path}")


if __name__ == "__main__":
    main()
