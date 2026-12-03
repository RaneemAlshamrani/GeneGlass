
"""OAuth2 login, current-user, and password-change endpoints."""


from app.core.config import get_settings
from app.services.password_reset import (
    create_reset_token,
    get_reset_token_user_id,
    consume_reset_token,
    invalidate_reset_token,
    invalidate_reset_tokens_for_user,
)
from app.services.password_reset_email import (
    PasswordResetEmailError,
    send_password_reset_email,
)
import logging


from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User, UserRole
from app.schemas.auth import (
   ForgotPasswordRequest,
   ResetPasswordRequest,
    PasswordChange,
    TokenResponse,
    UserCreate,
    UserResponse,
)
from app.services.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.services.users import (
    authenticate_user,
    create_user,
    get_user_by_email,
)
from app.services.audit import AuditAction, add_audit_event
from app.services.login_rate_limit import (
    forgot_password_rate_limiter,
    login_rate_limiter,
    register_rate_limiter,
    reset_password_rate_limiter,
)

auth_router = APIRouter(prefix="/auth", tags=["authentication"])
_reset_logger = logging.getLogger(__name__)


@auth_router.post(
    "/login",
    response_model=TokenResponse,
    summary="Sign in with email and password",
)
def login(
    request: Request,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: Annotated[Session, Depends(get_db)],
) -> TokenResponse:

    # Get the client's IP address for login attempt tracking.
    client_ip = request.client.host if request.client else "unknown"

    # Check whether the login attempt is within the allowed limit.
    retry_after = login_rate_limiter.reserve(client_ip, form_data.username)

    # Reject the request if the login attempt limit has been exceeded.
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Verify the user's email and password.
    user = authenticate_user(
        session,
        form_data.username,
        form_data.password,
    )

    # Reject login if the credentials are incorrect.
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Record the successful login in the audit log.
    add_audit_event(
        session,
        actor_id=user.id,
        action=AuditAction.LOGIN_SUCCEEDED,
    )

    # Save the audit event to the database.
    session.commit()

    # Generate an access token for the authenticated user.
    token, expires_in = create_access_token(user.id, user.password_hash)

    # Return the access token, its expiration time, and user information.
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )



@auth_router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the signed-in user",
)
def read_current_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
 # Return the currently authenticated user's information.
    return current_user


@auth_router.post(
    "/change-password",
    summary="Change the signed-in user's password",
)

def change_password(
    password_data: PasswordChange,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    # Verify the user's current password.
    if (
        current_user.password_hash is None
        or not verify_password(
            password_data.current_password,
            current_user.password_hash,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )

    # Ensure the new password is different from the current password.
    if password_data.current_password == password_data.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password.",
        )

    # Hash the new password before saving it.
    current_user.password_hash = hash_password(password_data.new_password)

    # Record the password change in the audit log.
    add_audit_event(
        session,
        actor_id=current_user.id,
        action=AuditAction.PASSWORD_CHANGED,
    )

    # Invalidate any existing password reset tokens for this user.
    invalidate_reset_tokens_for_user(current_user.id)

    # Save the changes to the database.
    session.commit()

    return {"message": "Password changed successfully."}





@auth_router.post(
    "/forgot-password",
    summary="Email a password-reset link",
)

def forgot_password(
    request: ForgotPasswordRequest,
    http_request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    # Normalize the email address and get the client's IP address.
    email = str(request.email).strip().lower()
    client_ip = http_request.client.host if http_request.client else "unknown"

    # Check the rate limit for password reset requests.
    retry_after = forgot_password_rate_limiter.reserve(client_ip, email)
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Check whether the email service is configured.
    settings = get_settings()
    if not settings.smtp_email or not settings.smtp_app_password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset email is not configured.",
        )

    # Find the user and create a reset token for an active account.
    user = get_user_by_email(session, email)
    if user is not None and user.is_active:
        token = create_reset_token(user.id)
        if token is not None:
            try:
                # Send the password reset link to the user's email.
                send_password_reset_email(email, token)
            except PasswordResetEmailError as error:
                # Invalidate the token if email delivery fails.
                invalidate_reset_token(token)

                # Log the error without exposing sensitive information.
                _reset_logger.error("Reset email delivery failed (%s)", type(error).__name__)

    # Return a generic response to protect account privacy.
    return {"message": "If the account exists, a reset link has been sent."}


@auth_router.post(
    "/reset-password",
    summary="Reset password using an emailed one-time link",
)
def reset_password(
        request: ResetPasswordRequest,
        http_request: Request,
        session: Annotated[Session, Depends(get_db)],
    ) -> dict[str, str]:
    
    # Get the client's IP address for tracking reset attempts.
    client_ip = http_request.client.host if http_request.client else "unknown"

    # Check the rate limit for password reset attempts.
    retry_after = reset_password_rate_limiter.reserve(client_ip, request.token)

    # Reject the request if too many reset attempts have been made.
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many reset attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Get the user ID associated with the reset token.
    user_id = get_reset_token_user_id(request.token)

    # Reject the request if the reset token is invalid or expired.
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset link.",
        )

    # Retrieve the user account from the database.
    user = session.get(User, user_id)

    # Reject the request if the user does not exist or is inactive.
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset link.",
        )

    # Ensure the new password is different from the current password.
    if user.password_hash and verify_password(request.new_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password.",
        )

    # Validate and consume the reset token to prevent reuse.
    if consume_reset_token(request.token) != user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset link.",
        )

    # Hash the new password before storing it.
    user.password_hash = hash_password(request.new_password)

    # Record the password change in the audit log.
    add_audit_event(
        session,
        actor_id=user.id,
        action=AuditAction.PASSWORD_CHANGED,
    )

    # Save the password change to the database.
    session.commit()

    # Return a success message.
    return {"message": "Password reset successfully."}


    
@auth_router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new specialist account",
)
def register(
    request: Request,
    user_data: UserCreate,
    session: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    # Normalize the email address and get the client's IP address.
    email = str(user_data.email).strip().lower()
    client_ip = request.client.host if request.client else "unknown"

    # Check the rate limit for registration attempts.
    retry_after = register_rate_limiter.reserve(client_ip, email)

    # Reject the request if too many registration attempts have been made.
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many registration attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Check whether an account with this email already exists.
    if get_user_by_email(session, email):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    # Set the new account role to Specialist.
    specialist_data = user_data.model_copy(
        update={"role": UserRole.SPECIALIST}
    )

    try:
        # Create the new specialist account.
        user = create_user(session, specialist_data)
    except IntegrityError:
        # Roll back the failed database transaction.
        session.rollback()

        # Check again if the email was registered by another request.
        if get_user_by_email(session, email) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            ) from None

        # Re-raise the error if it is unrelated to a duplicate email.
        raise

    # Return the created user's information.
    return UserResponse.model_validate(user)
