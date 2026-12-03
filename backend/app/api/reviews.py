
"""Append-only specialist review workflow for saved analyses."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.api.analysis_access import get_owned_analysis
from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.review import Review
from app.models.user import User
from app.schemas.review import (
    ReviewCreate,
    ReviewHistoryResponse,
    ReviewResponse,
)
from app.services.audit import AuditAction, add_audit_event

reviews_router = APIRouter(prefix="/analyses", tags=["reviews"])


def _to_response(review: Review) -> ReviewResponse:
    # Convert review database data into a response for the frontend.
    return ReviewResponse(
        id=review.id,
        analysis_id=review.analysis_id,
        decision=review.decision,
        comment=review.comment or "",
        reviewer_id=review.reviewer_id,
        reviewer_name=review.reviewer.full_name,
        reviewer_role=review.reviewer.role,
        created_at=review.created_at,
    )


@reviews_router.get(
    "/{analysis_id}/reviews",
    response_model=ReviewHistoryResponse,
)
def get_review_history(
    analysis_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> ReviewHistoryResponse:
    """Return the complete review history for an owned analysis."""

    # Verify that the analysis belongs to the current user.
    get_owned_analysis(session, analysis_id, current_user.id)

    # Retrieve all reviews related to this analysis.
    reviews = session.scalars(
        select(Review)
        .options(joinedload(Review.reviewer))
        .where(Review.analysis_id == analysis_id)
        .order_by(Review.created_at.desc(), Review.id.desc())
    ).all()

    # Convert each review into the response format.
    serialized = [_to_response(review) for review in reviews]

    # Return the review history and summary information.
    return ReviewHistoryResponse(
        analysis_id=analysis_id,
        latest_decision=(serialized[0].decision if serialized else None),
        review_count=len(serialized),
        reviews=serialized,
    )


@reviews_router.post(
    "/{analysis_id}/reviews",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_review(
    analysis_id: int,
    payload: ReviewCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> ReviewResponse:
    """Append a specialist decision without changing mutation classification."""

    # Verify that the analysis belongs to the current user.
    get_owned_analysis(session, analysis_id, current_user.id)

    # Create a new review using the submitted decision and comment.
    review = Review(
        analysis_id=analysis_id,
        reviewer_id=current_user.id,
        decision=payload.decision,
        comment=payload.comment,
    )

    try:
        # Add the review to the database session.
        session.add(review)

        # Flush to generate the review ID.
        session.flush()

        # Record the review creation in the audit trail.
        add_audit_event(
            session,
            actor_id=current_user.id,
            analysis_id=analysis_id,
            action=AuditAction.REVIEW_CREATED,
            details={
                "review_id": review.id,
                "decision": review.decision.value,
            },
        )

        # Commit the review and audit event.
        session.commit()

        # Reload the review with the reviewer information.
        review = session.scalar(
            select(Review)
            .options(joinedload(Review.reviewer))
            .where(Review.id == review.id)
        )

    except SQLAlchemyError as exc:
        # Roll back changes if a database error occurs.
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The specialist review could not be saved",
        ) from exc

    # Check that the saved review was successfully loaded.
    if review is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The saved specialist review could not be loaded",
        )

    # Convert the saved review into a response for the frontend.
    return _to_response(review)
