"""命令行自动填表（默认只填不提交，截图到 data/formfill/）。
用法： python scripts/formfill.py --url "https://..." [--submit] [--headed]
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml

from app.formfill import DEFAULT_PROFILE, fill_form


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--profile", default=str(ROOT / "profile.yaml"))
    ap.add_argument("--browser-profile", default=str(DEFAULT_PROFILE))
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--submit", action="store_true", help="确认内容无误后才使用")
    args = ap.parse_args()
    profile = yaml.safe_load(Path(args.profile).read_text(encoding="utf-8")) or {}
    res = fill_form(args.url, profile, profile_dir=args.browser_profile, headless=not args.headed, submit=args.submit)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
