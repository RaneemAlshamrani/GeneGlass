
"""Reusable FastAPI authentication dependencies."""

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.user import User
from app.services.security import decode_access_token, matches_session_stamp

# Configure OAuth2 to receive access tokens from the login endpoint.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_db)],
) -> User:
    # Prepare an unauthorized error for invalid authentication.
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    # Decode and validate the access token.
    token_data = decode_access_token(token)
    if token_data is None:
        raise credentials_error

    # Extract the user ID and session stamp from the token.
    user_id, token_stamp = token_data

    # Retrieve the user from the database.
    user = session.get(User, user_id)

    # Reject the request if the user does not exist or is inactive.
    if user is None or not user.is_active:
        raise credentials_error

    # Verify that the token matches the user's current session stamp.
    if not matches_session_stamp(user.id, user.password_hash, token_stamp):
        raise credentials_error

    # Return the authenticated user.
    return user
