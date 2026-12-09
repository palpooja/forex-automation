"""Microsoft Entra ID sign-in (SSO). MFA is enforced by the tenant's Conditional
Access policy, not by this code. The token cache is encrypted (DPAPI on Windows).
The app holds no passwords or client secrets."""
from __future__ import annotations

import os
from pathlib import Path

import msal
from msal_extensions import PersistedTokenCache, build_encrypted_persistence


class AuthError(RuntimeError):
    pass


def _cache_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ForexAutomation"
    base.mkdir(parents=True, exist_ok=True)
    return base / "token_cache.bin"


class Authenticator:
    def __init__(self, tenant_id: str, client_id: str, api_scope: str):
        if not (tenant_id and client_id and api_scope):
            raise AuthError("auth.tenant_id, auth.client_id and auth.api_scope must be set in settings.toml")
        cache = PersistedTokenCache(build_encrypted_persistence(str(_cache_path())))
        self.app = msal.PublicClientApplication(
            client_id, authority=f"https://login.microsoftonline.com/{tenant_id}", token_cache=cache)
        self.scopes = [api_scope]

    def token(self, interactive: bool = True) -> str:
        result = None
        accounts = self.app.get_accounts()
        if accounts:
            result = self.app.acquire_token_silent(self.scopes, account=accounts[0])
        if not result and interactive:
            result = self.app.acquire_token_interactive(self.scopes, prompt="select_account")
        if not result or "access_token" not in result:
            raise AuthError((result or {}).get("error_description", "Not signed in. Run: forex-app login"))
        return result["access_token"]

    def username(self) -> str:
        accounts = self.app.get_accounts()
        return accounts[0]["username"] if accounts else "unknown"

    def logout(self) -> None:
        for account in self.app.get_accounts():
            self.app.remove_account(account)
