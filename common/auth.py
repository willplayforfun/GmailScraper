"""Google OAuth: sign in, save the token, and load it again."""
import logging
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def authorize(config_dir: str | Path, timeout_seconds: int | None = None,
              scopes: list[str] = SCOPES, token_name: str = "token.json") -> Credentials:
    """Sign in through the browser using credentials.json and save the token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    config_dir = Path(config_dir)
    flow = InstalledAppFlow.from_client_secrets_file(
        str(config_dir / "credentials.json"), scopes
    )
    # run_local_server opens the browser and handles the redirect automatically.
    creds = flow.run_local_server(port=0, timeout_seconds=timeout_seconds)
    _save_credentials(creds, config_dir / token_name)
    return creds


def has_usable_token(config_dir: str | Path) -> bool:
    """True if token.json parses and can be refreshed. Does not hit the network."""
    try:
        creds = Credentials.from_authorized_user_file(
            str(Path(config_dir) / "token.json"), SCOPES
        )
    except Exception:
        return False
    return bool(creds.refresh_token)


def load_credentials(config_dir: str | Path, scopes: list[str] = SCOPES,
                     token_name: str = "token.json") -> Credentials:
    """Load and (if needed) refresh credentials from a saved token."""
    token_path = Path(config_dir) / token_name
    if not token_path.exists():
        raise FileNotFoundError(
            f"{token_name} not found at {token_path}. "
            "Run python -m gmail_scraper.cmd.bootstrap_auth on the host first to generate it."
        )
    creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            logger.info("Refreshing expired access token")
            creds.refresh(Request())
            _save_credentials(creds, token_path)
        else:
            raise RuntimeError(
                "Credentials are invalid and cannot be refreshed. "
                "Re-run python -m gmail_scraper.cmd.bootstrap_auth on the host."
            )
    return creds


def _save_credentials(creds: Credentials, path: Path) -> None:
    path.write_text(creds.to_json(), encoding="utf-8")
    logger.info("Saved token", extra={"path": str(path)})


def verify_auth(config_dir: str | Path) -> None:
    """Validate token and print the authenticated email address."""
    from googleapiclient.discovery import build

    creds = load_credentials(config_dir)
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute()
    email = profile.get("emailAddress", "unknown")
    logger.info("Auth OK", extra={"email": email, "messages_total": profile.get("messagesTotal")})
    print(f"Authenticated as: {email}")
    print(f"Total messages reported by API: {profile.get('messagesTotal', 'unknown')}")
