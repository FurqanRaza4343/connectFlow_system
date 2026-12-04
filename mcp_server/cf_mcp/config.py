"""Settings of the mcp service, all from the environment (compose passes them in)."""
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Config:
    public_url: str            # https://host : the issuer of the access tokens and the address people use
    api_url: str               # http://api:8000 : the dashboard API on the private network
    assertion_secret: str      # shared with the api: signs the short note sent with every call made for a user
    jwks_url: str
    extra_hosts: tuple[str, ...] = ()

    @property
    def resource_url(self) -> str:
        return self.public_url + "/mcp"

    @property
    def host(self) -> str:
        return urlsplit(self.public_url).netloc


def load() -> Config:
    public = os.environ["PUBLIC_BASE_URL"].rstrip("/")
    api = os.environ.get("API_INTERNAL_URL", "http://api:8000").rstrip("/")
    secret = os.environ["AGENT_ASSERTION_SECRET"]
    if len(secret) < 32:
        raise RuntimeError("AGENT_ASSERTION_SECRET must be at least 32 characters")
    return Config(public_url=public, api_url=api, assertion_secret=secret, jwks_url=os.environ.get("JWKS_URL", api + "/oauth/jwks.json"),
                  extra_hosts=tuple(h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()))
