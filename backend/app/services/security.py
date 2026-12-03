
"""Password hashing and JWT token utilities."""

import hashlib
import hmac
from datetime import datetime, timedelta, timezone

import jwt
from jwt.exceptions import InvalidTokenError
from pwdlib import PasswordHash

from app.core.config import get_settings

# Initialize the recommended password hashing algorithm.
password_hash = PasswordHash.recommended()

# Create a dummy hash for authentication security purposes.
DUMMY_PASSWORD_HASH = password_hash.hash("not-a-real-user-password")


def hash_password(password: str) -> str:
    # Hash the password before storing it.
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    # Verify the entered password against the stored hash.
    return password_hash.verify(password, hashed_password)


def session_stamp(user_id: int, password_hash: str) -> str:
    """Bind JWT sessions to the current stored password hash without exposing it."""

    # Retrieve the secret key from the application settings.
    secret = get_settings().jwt_secret_key.encode("utf-8")

    # Combine the user ID and password hash into a message.
    message = f"geneglass-session-v1:{user_id}:{password_hash}".encode("utf-8")

    # Generate a secure session stamp using HMAC and SHA-256.
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def matches_session_stamp(user_id: int, password_hash: str | None, stamp: str) -> bool:
    """Invalidate previously issued JWTs when an account password changes."""

    # Reject the session if no password hash is available.
    if not password_hash:
        return False

    # Compare the current session stamp with the token's stamp securely.
    return hmac.compare_digest(session_stamp(user_id, password_hash), stamp)


def create_access_token(user_id: int, password_hash: str) -> tuple[str, int]:
    # Load the application settings.
    settings = get_settings()

    # Calculate the token expiration time.
    expires_delta = timedelta(minutes=settings.access_token_expire_minutes)
    expires_at = datetime.now(timezone.utc) + expires_delta

    # Prepare the information stored inside the JWT payload.
    payload = {
        "sub": str(user_id),
        "exp": expires_at,
        "iat": datetime.now(timezone.utc),
        "sv": session_stamp(user_id, password_hash),
    }

    # Encode the payload into a signed JWT access token.
    token = jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )

    # Return the token and its expiration duration in seconds.
    return token, int(expires_delta.total_seconds())


def decode_access_token(token: str) -> tuple[int, str] | None:
    # Load the application settings.
    settings = get_settings()

    try:
        # Decode and validate the JWT using the secret key and algorithm.
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )

        # Extract the user ID and session stamp from the payload.
        subject = payload.get("sub")
        stamp = payload.get("sv")

        # Validate the required token information.
        if subject is None or not isinstance(stamp, str) or len(stamp) != 64:
            return None

        # Return the user ID and session stamp.
        return int(subject), stamp

    # Return None if the token is invalid or contains incorrect data.
    except (InvalidTokenError, TypeError, ValueError):
        return None
