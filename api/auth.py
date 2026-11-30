"""Password hashing and signed session tokens for the web login (standard library only).

Passwords use scrypt with a random salt per user. A session token is
`base64url(json claims) + "." + base64url(HMAC-SHA256)`; the claims carry the username, the expiry and a
short fingerprint of the stored password hash, so a password change invalidates old tokens. The role is NOT
in the token: the API reads it from the database on every request.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re

# A session lasts SESSION_SECONDS from the last use (it is renewed while it is used) and never past MAX days from the
# sign-in. "Remember this device" (a phone with the app on its home screen) uses the long pair. All four are settable.
SESSION_SECONDS = 12 * 3600
SESSION_MAX_SECONDS = 7 * 86400
REMEMBER_SECONDS = 90 * 86400
REMEMBER_MAX_SECONDS = 180 * 86400
# Renew the cookie once this share of the idle window has gone by since it was issued (not on every request).
RENEW_AFTER_SHARE = 0.25
VALID_ROLES = ("admin", "viewer")
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 200

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_KEY_LENGTH = 32
SALT_BYTES = 16

USERNAME_PATTERN = re.compile(r"^[a-z0-9_.-]{1,32}$")


def normalize_username(value):
    """Return the lower-case username or raise ValueError when it is not 1-32 of [a-z0-9_.-]."""
    if not isinstance(value, str):
        raise ValueError("username must be text")
    name = value.strip().lower()
    if not USERNAME_PATTERN.match(name):
        raise ValueError("username must be 1-32 characters: letters, digits, dot, dash or underscore")
    return name


def check_password_strength(password):
    """Raise ValueError when the password is too short or too long."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError("password must have at least " + str(MIN_PASSWORD_LENGTH) + " characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError("password must have at most " + str(MAX_PASSWORD_LENGTH) + " characters")


def derive(password, salt, n, r, p):
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=SCRYPT_KEY_LENGTH, maxmem=128 * n * r * 2 + 1024 * 1024
    )


def hash_password(password):
    """Return `scrypt$n$r$p$salt_hex$hash_hex` with a fresh random salt."""
    salt = os.urandom(SALT_BYTES)
    digest = derive(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return "scrypt$%d$%d$%d$%s$%s" % (SCRYPT_N, SCRYPT_R, SCRYPT_P, salt.hex(), digest.hex())


def verify_password(password, stored):
    """Constant-time check of a password against a stored hash; any malformed hash is a plain False."""
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        # Refuse absurd parameters from a corrupted row instead of burning memory.
        if n < 2 or n > 2 ** 20 or r < 1 or r > 32 or p < 1 or p > 16:
            return False
        actual = derive(password, salt, n, r, p)
    except (ValueError, OverflowError):
        return False
    return hmac.compare_digest(actual, expected)


# Verified for unknown users so that "no such user" costs the same time as "wrong password".
DUMMY_HASH = hash_password("mini-noc-dummy-password")


def password_fingerprint(stored_hash, token_version=0):
    """Short public fingerprint of a stored hash, used to invalidate tokens when the password changes.

    A server-side logout raises the user's token_version, which changes the fingerprint too. Version 0 hashes the password
    alone, so sessions issued before that column existed stay valid.
    """
    material = stored_hash if not token_version else "%s:%d" % (stored_hash, token_version)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def b64_encode(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64_decode(text):
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def sign(secret, body):
    return hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()


def _env_seconds(name, unit_seconds, default):
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return int(value * unit_seconds) if value > 0 else default


def session_lifetimes(remember=False):
    """(idle seconds, absolute maximum seconds) of a session; the maximum is never below the idle window."""
    if remember:
        idle = _env_seconds("MININOC_SESSION_REMEMBER_DAYS", 86400, REMEMBER_SECONDS)
        longest = _env_seconds("MININOC_SESSION_REMEMBER_MAX_DAYS", 86400, REMEMBER_MAX_SECONDS)
    else:
        idle = _env_seconds("MININOC_SESSION_IDLE_HOURS", 3600, SESSION_SECONDS)
        longest = _env_seconds("MININOC_SESSION_MAX_DAYS", 86400, SESSION_MAX_SECONDS)
    return idle, max(idle, longest)


def make_token(secret, username, fingerprint, now_ts, lifetime_seconds, started=None, remember=False):
    """`started` is when the sign-in happened (kept across renewals); `iat` is when this copy was issued."""
    now_ts = int(now_ts)
    claims = {"u": username, "pv": fingerprint, "exp": now_ts + int(lifetime_seconds), "iat": now_ts,
              "ses": int(started if started is not None else now_ts)}
    if remember:
        claims["rm"] = 1
    body = b64_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    return body + "." + b64_encode(sign(secret, body))


def renewal_due(claims, now_ts):
    """The (token lifetime, new expiry) a renewed copy of these claims would get, or None when it is not due yet or the
    absolute maximum has been reached. Tokens issued before renewal existed (no iat/ses) simply run out."""
    issued, started = claims.get("iat"), claims.get("ses")
    if isinstance(issued, bool) or isinstance(started, bool) or not isinstance(issued, int) or not isinstance(started, int):
        return None
    idle, longest = session_lifetimes(claims.get("rm") == 1)
    if now_ts - issued < idle * RENEW_AFTER_SHARE:
        return None
    new_expiry = min(int(now_ts) + idle, started + longest)
    if new_expiry <= claims["exp"]:
        return None
    return new_expiry - int(now_ts), new_expiry


def renew_token(secret, claims, now_ts):
    """A fresh signed copy of valid claims with a later expiry (same sign-in time), or None when no renewal is due."""
    due = renewal_due(claims, now_ts)
    if due is None:
        return None
    lifetime, _expiry = due
    return make_token(secret, claims["u"], claims["pv"], now_ts, lifetime, started=claims["ses"], remember=claims.get("rm") == 1), lifetime


def parse_token(secret, token, now_ts):
    """Return the claims of a valid, unexpired token, or None for anything else."""
    if not isinstance(token, str) or token.count(".") != 1:
        return None
    body, signature = token.split(".")
    try:
        given = b64_decode(signature)
        if not hmac.compare_digest(given, sign(secret, body)):
            return None
        claims = json.loads(b64_decode(body).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeError):
        return None
    if not isinstance(claims, dict):
        return None
    expires = claims.get("exp")
    if isinstance(expires, bool) or not isinstance(expires, int) or now_ts >= expires:
        return None
    if not isinstance(claims.get("u"), str) or not isinstance(claims.get("pv"), str):
        return None
    return claims
