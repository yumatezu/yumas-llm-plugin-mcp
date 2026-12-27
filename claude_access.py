"""Verify the identity assertion Cloudflare Access adds to Claude cloud requests."""
import re

# Private listener for cloudflared. Compose does not publish this port.
PORT = 18766
SETTINGS = ("CLAUDE_ACCESS_TEAM_DOMAIN", "CLAUDE_ACCESS_AUD", "CLAUDE_ACCESS_EMAIL")


class KeysUnavailable(Exception):
    """Cloudflare's signing keys could not be fetched."""


def settings(env):
    """Return (team domain, audience, email), or None when Access is not configured."""
    values = tuple(env.get(name, "").strip() for name in SETTINGS)
    if not any(values):
        return None
    team, audience, email = values
    if not re.fullmatch(r"[a-z0-9-]+\.cloudflareaccess\.com", team):
        raise RuntimeError("CLAUDE_ACCESS_TEAM_DOMAIN must look like team.cloudflareaccess.com")
    if not re.fullmatch(r"[0-9a-f]{64}", audience):
        raise RuntimeError("CLAUDE_ACCESS_AUD must be the 64-character application AUD tag")
    if not re.fullmatch(r"[^@\s,]+@[^@\s,]+", email):
        raise RuntimeError("CLAUDE_ACCESS_EMAIL must be one email address")
    return values


class AccessVerifier:
    def __init__(self, team, audience, email, keys=None):
        import jwt
        self.jwt = jwt
        self.issuer = "https://" + team
        self.audience = audience
        self.email = email.casefold()
        self.keys = keys or jwt.PyJWKClient(
            self.issuer + "/cdn-cgi/access/certs", timeout=5,
            headers={"User-Agent": "yumas-llm-plugin-mcp"})

    def __call__(self, token):
        """True only for a current assertion issued to the configured operator.

        The email check is deliberate: an Access policy accidentally widened to
        other people must not grant them Python execution on this host.
        """
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            claims = self.jwt.decode(
                token, key.key, algorithms=["RS256"], audience=self.audience,
                issuer=self.issuer, leeway=30,
                options={"require": ["exp", "iat", "iss", "aud"]})
        except self.jwt.PyJWKClientConnectionError as error:
            raise KeysUnavailable from error
        except self.jwt.PyJWTError:
            return False
        email = claims.get("email")
        return isinstance(email, str) and email.casefold() == self.email
