"""Dependencies that hand each route the storage it needs."""

from typing import Annotated

from fastapi import Depends, Request

from backend.claims import ClaimRepository, EventRepository
from backend.database import Database
from backend.reference import (
    CompanyRepository,
    CustomerRepository,
    HandlerRepository,
    PolicyRepository,
    ReferenceStore,
)
from backend.workflow import ClaimWorkflow


def get_database(request: Request) -> Database:
    """Return the database of the running app."""
    return request.app.state.db


DatabaseDep = Annotated[Database, Depends(get_database)]


def get_events(db: DatabaseDep) -> EventRepository:
    """Return the event repository."""
    return EventRepository(db)


EventsDep = Annotated[EventRepository, Depends(get_events)]


def get_claims(db: DatabaseDep, events: EventsDep) -> ClaimRepository:
    """Return the claim repository."""
    return ClaimRepository(db, events)


ClaimsDep = Annotated[ClaimRepository, Depends(get_claims)]


def get_store(db: DatabaseDep) -> ReferenceStore:
    """Return the reference store."""
    return ReferenceStore(db)


StoreDep = Annotated[ReferenceStore, Depends(get_store)]


def get_policies(store: StoreDep) -> PolicyRepository:
    """Return the policy repository."""
    return PolicyRepository(store)


def get_customers(store: StoreDep) -> CustomerRepository:
    """Return the customer repository."""
    return CustomerRepository(store)


def get_handlers(store: StoreDep) -> HandlerRepository:
    """Return the handler repository."""
    return HandlerRepository(store)


def get_company(store: StoreDep) -> CompanyRepository:
    """Return the company repository."""
    return CompanyRepository(store)


PoliciesDep = Annotated[PolicyRepository, Depends(get_policies)]
CustomersDep = Annotated[CustomerRepository, Depends(get_customers)]
HandlersDep = Annotated[HandlerRepository, Depends(get_handlers)]
CompanyDep = Annotated[CompanyRepository, Depends(get_company)]


def get_workflow(
    db: DatabaseDep,
    claims: ClaimsDep,
    events: EventsDep,
    handlers: HandlersDep,
    company: CompanyDep,
) -> ClaimWorkflow:
    """Return the claim workflow."""
    return ClaimWorkflow(db, claims, events, handlers, company)


WorkflowDep = Annotated[ClaimWorkflow, Depends(get_workflow)]
