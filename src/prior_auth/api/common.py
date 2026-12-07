"""Pieces shared by every audience's router."""

from typing import Annotated

from fastapi import Depends, Query
from pydantic import BaseModel, Field


class ProblemItem(BaseModel):
    field: str = Field(examples=["procedures[0].units"])
    code: str = Field(examples=["units_need_confirmation"])
    message: str


class ProblemOut(BaseModel):
    """The body of every error response (``application/problem+json``)."""

    type: str = "about:blank"
    status: int = Field(examples=[422])
    code: str = Field(
        description="Stable, machine-readable error code.", examples=["submission_rejected"]
    )
    title: str
    detail: str | None = None
    correlation_id: str = Field(description="Quote this to support. Also in X-Request-ID.")
    errors: list[ProblemItem] = Field(
        default_factory=list, description="Each specific thing to fix."
    )


def problem_responses(*statuses: int) -> dict[int | str, dict]:
    """OpenAPI documentation for the error responses a route can return."""
    return {
        status: {"model": ProblemOut, "content": {"application/problem+json": {}}}
        for status in statuses
    }


class Pagination(BaseModel):
    limit: int
    offset: int


def pagination(
    limit: Annotated[int, Query(ge=1, le=100, description="Page size.")] = 50,
    offset: Annotated[int, Query(ge=0, description="Items to skip.")] = 0,
) -> Pagination:
    return Pagination(limit=limit, offset=offset)


PageParams = Annotated[Pagination, Depends(pagination)]


class Page[ItemT](BaseModel):
    items: list[ItemT]
    limit: int
    offset: int
