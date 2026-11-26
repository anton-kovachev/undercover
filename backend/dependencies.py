"""Dependencies that hand each route the storage it needs."""

from typing import Annotated

from fastapi import Depends, Request

from backend.auth import AuthenticatedHandler, get_current_handler
from backend.breaker import BreakerRepository
from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.configuration import ConfigurationRepository
from backend.database import Database
from backend.evaluations import EvaluationRepository
from backend.harness import HarnessRepository
from backend.improvement import ImprovementRepository
from backend.reference import (
    CompanyRepository,
    CustomerRepository,
    HandlerRepository,
    PolicyRepository,
    ReferenceStore,
)
from backend.usage import UsageRepository
from backend.workflow import ClaimWorkflow


def get_database(request: Request) -> Database:
    """Return the database of the running app."""
    return request.app.state.db


DatabaseDep = Annotated[Database, Depends(get_database)]


def get_events(db: DatabaseDep) -> EventRepository:
    """Return the event repository."""
    return EventRepository(db)


EventsDep = Annotated[EventRepository, Depends(get_events)]


def get_sources(db: DatabaseDep) -> SourceRepository:
    """Return the claim-source repository."""
    return SourceRepository(db)


SourcesDep = Annotated[SourceRepository, Depends(get_sources)]


def get_claims(
    db: DatabaseDep, events: EventsDep, sources: SourcesDep
) -> ClaimRepository:
    """Return the claim repository."""
    return ClaimRepository(db, events, sources)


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


def get_authenticated_handler(
    request: Request,
    handlers: HandlersDep,
) -> AuthenticatedHandler | None:
    """Resolve the current handler from the dashboard access token."""
    return get_current_handler(request, handlers)


CurrentHandlerDep = Annotated[
    AuthenticatedHandler | None, Depends(get_authenticated_handler)
]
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


def get_harness(db: DatabaseDep, claims: ClaimsDep) -> HarnessRepository:
    """Return the harness repository."""
    return HarnessRepository(db, claims)


HarnessDep = Annotated[HarnessRepository, Depends(get_harness)]


def get_breakers(db: DatabaseDep) -> BreakerRepository:
    """Return the circuit breaker repository."""
    return BreakerRepository(db)


BreakerDep = Annotated[BreakerRepository, Depends(get_breakers)]


def get_usage(db: DatabaseDep) -> UsageRepository:
    """Return the usage repository."""
    return UsageRepository(db)


UsageDep = Annotated[UsageRepository, Depends(get_usage)]


def get_evaluations(db: DatabaseDep) -> EvaluationRepository:
    """Return the evaluation repository."""
    return EvaluationRepository(db)


EvaluationsDep = Annotated[EvaluationRepository, Depends(get_evaluations)]


def get_configuration(db: DatabaseDep) -> ConfigurationRepository:
    """Return configuration and settings storage."""
    return ConfigurationRepository(db)


ConfigurationDep = Annotated[ConfigurationRepository, Depends(get_configuration)]


def get_improvement(
    db: DatabaseDep, configuration: ConfigurationDep
) -> ImprovementRepository:
    """Return durable improvement-round storage."""
    return ImprovementRepository(db, configuration)


ImprovementDep = Annotated[ImprovementRepository, Depends(get_improvement)]
