"""AgentOps HTTP API.

Reads are public (recorded runs are browsable). Every mutation requires an access code;
the authenticated identity is what gets recorded (created_by / decided_by).

Run:  python -m agentops.api          (single worker, binds 127.0.0.1:8000 by default)
"""
import logging
import math
import uuid
from functools import partial

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .. import db, orchestrator
from ..gateway import Gateway
from . import events, presenter, runs, schemas, simulation
from .auth import Identity, authenticate
from .executor import Busy, Executor
from .ratelimit import RateLimiter
from .settings import Limit, Settings

log = logging.getLogger("agentops.api")


class ApiError(Exception):
    def __init__(self, status: int, detail: str, headers: dict | None = None):
        self.status, self.detail, self.headers = status, detail, headers or {}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    limiter = RateLimiter()
    executor = Executor(settings.max_concurrent_executions, inline=settings.execute_inline)
    app = FastAPI(title="AgentOps API", version="0.1.0",
                  description="Multi-agent execution and governance platform. Reads are public; "
                              "mutations require an access code (Bearer).")
    app.state.settings, app.state.limiter, app.state.executor = settings, limiter, executor

    # ------------------------------------------------------------------ plumbing
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        # Report what was wrong without echoing submitted values back.
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled API error")
        return JSONResponse({"detail": "internal error"}, status_code=500)

    def client_ip(request: Request) -> str:
        if settings.trust_proxy:
            forwarded = request.headers.get("x-forwarded-for")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def throttle(bucket: str, limit: Limit, request: Request) -> None:
        wait = limiter.check(bucket, client_ip(request), limit)
        if wait is not None:
            raise ApiError(429, f"rate limit exceeded ({bucket})", {"Retry-After": str(math.ceil(wait))})

    def reads(request: Request) -> None:
        throttle("read", settings.read_limit, request)

    def identity(request: Request) -> Identity:
        throttle("mutation", settings.mutation_limit, request)
        if not settings.access_codes:
            raise ApiError(503, "mutations are disabled: no access codes configured")
        ip = client_ip(request)
        wait = limiter.blocked("auth_failure", ip, settings.auth_failure_limit)
        if wait is not None:
            raise ApiError(429, "too many failed authentication attempts", {"Retry-After": str(math.ceil(wait))})
        presented = request.headers.get("authorization")
        who = authenticate(presented, settings.access_codes)
        if who is None:
            if presented:  # only presented credentials count as guesses; anonymous clicks don't lock an IP out
                limiter.check("auth_failure", ip, settings.auth_failure_limit)
            raise ApiError(401, "a valid access code is required", {"WWW-Authenticate": "Bearer"})
        return who

    def load(run_id: uuid.UUID) -> dict:
        run = presenter.get_run_or_none(str(run_id))
        if run is None:
            raise ApiError(404, "run not found")
        return run

    def api_owned(run: dict) -> str:
        if run.get("execution_mode") is None:
            raise ApiError(409, "this run was not created through the API and can't be changed here")
        return run["execution_mode"]

    def gateway_factory(run_id: str, mode: str):
        if mode == "simulated":
            scenario = runs.scenario_of(run_id) or "approve"
            return partial(simulation.gateway, scenario, settings.simulation_step_delay_s)
        if not settings.live_enabled:
            raise ApiError(403, "live execution is disabled on this server")
        return settings.live_gateway_factory or Gateway

    # ------------------------------------------------------------------ public reads
    @app.get("/api/health", dependencies=[Depends(reads)])
    def health() -> dict:
        db.q1("SELECT 1 AS ok")
        return {"status": "ok"}

    @app.get("/api/config", response_model=schemas.PublicConfig, dependencies=[Depends(reads)])
    def public_config():
        return schemas.PublicConfig(
            live_enabled=settings.live_enabled, auth_configured=bool(settings.access_codes),
            run_budget_usd=float(settings.run_budget_usd), daily_live_cap_usd=float(settings.daily_live_cap_usd),
            daily_live_allocated_usd=float(runs.live_allocated_today()),
            demo_goal=simulation.DEMO_GOAL, scenarios=simulation.SCENARIOS)

    @app.get("/api/runs", response_model=list[schemas.RunSummary], dependencies=[Depends(reads)])
    def list_runs():
        return presenter.run_summaries()

    @app.get("/api/runs/{run_id}", response_model=schemas.RunDetail, dependencies=[Depends(reads)])
    def get_run(run_id: uuid.UUID):
        return presenter.run_detail(load(run_id))

    @app.get("/api/runs/{run_id}/timeline", response_model=schemas.Timeline, dependencies=[Depends(reads)])
    def get_timeline(run_id: uuid.UUID):
        return presenter.timeline(load(run_id))

    @app.get("/api/runs/{run_id}/costs", response_model=schemas.Costs, dependencies=[Depends(reads)])
    def get_costs(run_id: uuid.UUID):
        return presenter.costs(load(run_id))

    # ------------------------------------------------------------------ authenticated
    @app.get("/api/whoami", response_model=schemas.WhoAmI)
    def whoami(who: Identity = Depends(identity)):
        return schemas.WhoAmI(principal=who.principal)

    @app.post("/api/runs", response_model=schemas.CreatedRun, status_code=202)
    def create_run(body: schemas.CreateRunRequest, request: Request, who: Identity = Depends(identity)):
        throttle("run_creation", settings.run_creation_limit, request)
        if body.mode == "live" and not settings.live_enabled:
            raise ApiError(403, "live execution is disabled on this server")
        try:
            executor.acquire()
        except Busy as e:
            raise ApiError(503, str(e), {"Retry-After": "10"})
        try:
            if body.mode == "live":
                run_id = runs.create(body.goal, "live", who.principal, settings.run_budget_usd,
                                     cap=settings.daily_live_cap_usd)
            else:
                run_id = runs.create(simulation.DEMO_GOAL, "simulated", who.principal, settings.run_budget_usd,
                                     scenario=body.scenario or "approve")
            factory = gateway_factory(run_id, body.mode)
        except runs.DailyCapExceeded as e:
            executor.release()
            raise ApiError(429, str(e))
        except BaseException:
            executor.release()
            raise
        executor.start(run_id, factory)
        return schemas.CreatedRun(run_id=run_id, execution_mode=body.mode,
                                  status=orchestrator.get_run(run_id)["status"])

    @app.post("/api/runs/{run_id}/resume", response_model=schemas.CreatedRun, status_code=202)
    def resume(run_id: uuid.UUID, request: Request, who: Identity = Depends(identity)):
        throttle("run_creation", settings.run_creation_limit, request)
        run = load(run_id)
        mode = api_owned(run)
        if run["status"] not in orchestrator.EXECUTABLE:
            raise ApiError(409, f"run is {run['status']}; only queued/running/failed runs can be resumed")
        if presenter.run_detail(run).executing:
            raise ApiError(409, "run is currently being executed")
        factory = gateway_factory(str(run_id), mode)
        try:
            executor.acquire()
        except Busy as e:
            raise ApiError(503, str(e), {"Retry-After": "10"})
        events.record(str(run_id), "api", "api", "resume", f"resume requested by {who.principal}")
        executor.start(str(run_id), factory)
        return schemas.CreatedRun(run_id=str(run_id), execution_mode=mode,
                                  status=orchestrator.get_run(str(run_id))["status"])

    def _decide(run_id: uuid.UUID, approved: bool, note: str | None, expected_hash: str | None, who: Identity):
        run = load(run_id)
        api_owned(run)
        try:
            orchestrator.decide(str(run_id), approved, by=who.principal, note=note, expected_hash=expected_hash)
        except orchestrator.WorkflowError as e:
            raise ApiError(409, str(e))
        events.record(str(run_id), "api", "human", "decision",
                      f"{'approved' if approved else 'rejected'} by {who.principal}")
        return presenter.run_detail(load(run_id))

    @app.post("/api/runs/{run_id}/approve", response_model=schemas.RunDetail)
    def approve(run_id: uuid.UUID, body: schemas.ApproveRequest, who: Identity = Depends(identity)):
        # Applies only to the content the reviewer saw (expected_content_hash), checked under the run lock.
        return _decide(run_id, True, body.note, body.expected_content_hash, who)

    @app.post("/api/runs/{run_id}/reject", response_model=schemas.RunDetail)
    def reject(run_id: uuid.UUID, body: schemas.RejectRequest, who: Identity = Depends(identity)):
        return _decide(run_id, False, body.reason, None, who)

    @app.post("/api/runs/{run_id}/activate", response_model=schemas.RunDetail)
    def activate(run_id: uuid.UUID, who: Identity = Depends(identity)):
        # The activator is the authenticated principal (recorded on the sync and in activation_attempts).
        run = load(run_id)
        api_owned(run)
        try:
            orchestrator.activate(str(run_id), events.emitter(str(run_id)), by=who.principal)
        except orchestrator.WorkflowError as e:
            events.record(str(run_id), "api", "api", "activation", f"activation by {who.principal} refused: {e}")
            raise ApiError(409, str(e))
        except Exception as e:
            log.exception("activation of %s failed", run_id)
            events.record(str(run_id), "api", "api", "activation",
                          f"activation by {who.principal} failed ({type(e).__name__}); rolled back")
            raise ApiError(503, "Activation failed and was rolled back: nothing was synced. It is safe to retry.")
        events.record(str(run_id), "api", "api", "activation", f"activated by {who.principal}")
        return presenter.run_detail(load(run_id))

    return app
