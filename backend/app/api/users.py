
"""Profile endpoints for the authenticated user."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.analysis import Analysis, AnalysisStatus, QCStatus
from app.models.user import User
from app.schemas.profile import (
    ProfileResponse,
    ProfileStatisticsResponse,
    ProfileUpdate,
)
from app.services.audit import AuditAction, add_audit_event

users_router = APIRouter(prefix="/users", tags=["users"])


@users_router.patch("/me", response_model=ProfileResponse)
def update_my_profile(
    profile_data: ProfileUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> User:
    """Update the signed-in user's profile."""

    # Normalize the email by removing spaces and converting it to lowercase.
    email = str(profile_data.email).strip().lower()

    # Check if another user is already using this email.
    existing_user = session.scalar(
        select(User).where(
            User.email == email,
            User.id != current_user.id,
        )
    )

    # Prevent updating the profile with an email already in use.
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This email is already in use.",
        )

    # Remove extra spaces from the user's full name.
    normalized_name = profile_data.full_name.strip()

    # Normalize the department or set it to None if it is empty.
    normalized_department = (
        profile_data.department.strip()
        if profile_data.department
        and profile_data.department.strip()
        else None
    )

    # Identify which profile fields have changed.
    changed_fields = [
        field
        for field, old_value, new_value in (
            ("full_name", current_user.full_name, normalized_name),
            ("email", current_user.email, email),
            ("department", current_user.department, normalized_department),
        )
        if old_value != new_value
    ]

    # Update the current user's profile information.
    current_user.full_name = normalized_name
    current_user.email = email
    current_user.department = normalized_department

    try:
        # Record the profile update in the audit trail.
        add_audit_event(
            session,
            actor_id=current_user.id,
            action=AuditAction.PROFILE_UPDATED,
            details={"changed_fields": changed_fields},
        )

        # Save the changes to the database.
        session.commit()

        # Refresh the user object with the latest database values.
        session.refresh(current_user)

    except IntegrityError:
        # Roll back changes if a database integrity error occurs.
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not update profile because the email is already in use.",
        )

    # Return the updated user information.
    return current_user


@users_router.get(
    "/me/statistics",
    response_model=ProfileStatisticsResponse,
)
def read_my_profile_statistics(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> ProfileStatisticsResponse:
    """Return analysis statistics belonging to the signed-in user."""

    # Count all analyses belonging to the current user.
    total_analyses = session.scalar(
        select(func.count(Analysis.id)).where(
            Analysis.user_id == current_user.id
        )
    ) or 0

    # Count completed analyses belonging to the current user.
    completed_analyses = session.scalar(
        select(func.count(Analysis.id)).where(
            Analysis.user_id == current_user.id,
            Analysis.status == AnalysisStatus.COMPLETED,
        )
    ) or 0

    # Count analyses that need quality control review.
    needs_review = session.scalar(
        select(func.count(Analysis.id)).where(
            Analysis.user_id == current_user.id,
            Analysis.qc_status == QCStatus.NEEDS_REVIEW,
        )
    ) or 0

    # Return the analysis statistics.
    return ProfileStatisticsResponse(
        total_analyses=total_analyses,
        completed_analyses=completed_analyses,
        needs_review=needs_review,
    )
