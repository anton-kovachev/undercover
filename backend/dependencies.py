"""Dependencies that hand each route the storage it needs."""

import secrets
from threading import Lock
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from backend.auth import AuthenticatedHandler, get_current_handler
from backend.breaker import BreakerRepository
from backend.claim_coordination import ClaimCoordinator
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

_database_lock = Lock()


def get_database(request: Request) -> Database:
    """Return the database of the running app, opening it when no lifespan did."""
    state = request.app.state
    with _database_lock:
        if not hasattr(state, "db"):
            state.db = state.open_database()
        if getattr(state, "work_coordination_db", None) is not state.db:
            ClaimCoordinator(state.db).initialize()
            state.work_coordination_db = state.db
    return state.db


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


def api_key_matches(request: Request) -> bool:
    """Return whether the request carries the configured agent key."""
    configured = request.app.state.settings.api_key
    supplied = request.headers.get("X-API-Key", "")
    return bool(configured and supplied) and secrets.compare_digest(
        supplied, configured
    )


def require_agent_key(request: Request) -> None:
    """Require the configured agent key."""
    if not api_key_matches(request):
        raise HTTPException(401, "A valid agent API key is required")


AgentKeyDep = Annotated[None, Depends(require_agent_key)]


def shared_access(
    request: Request, handlers: HandlersDep
) -> AuthenticatedHandler | None:
    """Allow the agent key or a signed-in handler to read shared data."""
    if api_key_matches(request):
        return None
    if not request.app.state.settings.auth_enabled:
        return None
    current = get_current_handler(request, handlers)
    if current is None:
        raise HTTPException(401, "An agent API key or signed-in handler is required")
    return current


SharedAccessDep = Annotated[AuthenticatedHandler | None, Depends(shared_access)]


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
