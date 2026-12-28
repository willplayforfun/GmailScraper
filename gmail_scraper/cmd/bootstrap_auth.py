"""
One-time host-side OAuth bootstrap.

Run this ONCE on your host machine (not in Docker) to produce data/config/token.json.
After that, all Docker runs load the saved token automatically.

Prerequisites:
  pip install -e .

Usage:
  python -m gmail_scraper.cmd.bootstrap_auth [--config-dir data/config]
"""
import argparse
import os
from pathlib import Path

from common.auth import authorize
from common.settings import CommonSettings


def main():
    parser = argparse.ArgumentParser(description="Bootstrap Gmail OAuth token")
    parser.add_argument(
        "--config-dir",
        default=os.environ.get("CONFIG_DIR") or str(CommonSettings.load().config_dir()),
        help="Directory containing credentials.json; token.json will be written here",
    )
    args = parser.parse_args()

    config_dir = Path(args.config_dir)
    config_dir.mkdir(parents=True, exist_ok=True)

    creds_path = config_dir / "credentials.json"

    if not creds_path.exists():
        print(f"ERROR: {creds_path} not found.")
        print(
            "Download it from the Google Cloud Console:\n"
            "  APIs & Services → Credentials → your OAuth 2.0 Client ID → Download JSON\n"
            f"Save it as: {creds_path}"
        )
        raise SystemExit(1)

    authorize(config_dir)
    print(f"\ntoken.json written to: {config_dir / 'token.json'}")
    print("You can now run the scraper in Docker.")


if __name__ == "__main__":
    main()
