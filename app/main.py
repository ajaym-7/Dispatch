import json
import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Literal, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.actions import (
    ActionError,
    approve_proposal,
    edit_refund_proposal,
    reject_proposal,
)
from app.agent import (
    MAX_AGENT_COST_MICROUSD,
    MAX_AGENT_DURATION_SECONDS,
    MAX_AGENT_STEPS,
    MAX_AGENT_TOKENS,
    ToolContext,
    ToolRegistry,
    run_agent_loop,
)
from app.db import make_engine, make_session_factory
from app.email_integrations import (
    MIN_INBOUND_WEBHOOK_SECRET_LENGTH,
    verify_inbound_signature,
)
from app.email_processing import InboundEmail
from app.llm import FakeProvider, LLMProvider, ProviderError
from app.models import (
    ActionAuditEvent,
    ActionExecution,
    ActionProposal,
    AgentTrace,
    AgentTraceEvent,
    Base,
    Customer,
    InboundMessage,
    Order,
    SandboxOutboundEmail,
)
from app.pipeline import (
    InvalidModelOutput,
    UnsupportedAttachments,
    process_email,
)
from app.policy import PolicyConfig
from app.sandbox_email import (
    SandboxEmailError,
    capture_sandbox_email,
    send_to_mailpit,
)

ApprovalMode = Literal["disabled", "shadow", "manual"]
_APPROVAL_MODES = {"disabled", "shadow", "manual"}


class InboundResponse(BaseModel):
    id: str
    trace_id: str | None
    intent: str
    urgency: str
    sentiment: str
    identity_verified: bool
    order_id: str | None
    status: str
    duplicate: bool
    agent_status: str | None = None
    draft_reply: str | None = None
    proposal_count: int = 0


class ApprovalResponse(BaseModel):
    proposal_id: str
    proposal_status: str
    execution_id: str
    execution_status: str
    attempt_count: int
    result: dict[str, object]
    replayed: bool


class RejectionResponse(BaseModel):
    proposal_id: str
    proposal_status: str


class ProposalEditRequest(BaseModel):
    amount_cents: StrictInt = Field(gt=0)


def create_app(
    *,
    session_factory: sessionmaker[Session] | None = None,
    provider: LLMProvider | None = None,
    run_agent: bool = True,
    approval_token: str | None = None,
    approval_mode: ApprovalMode | None = None,
    kill_switch_enabled: bool | None = None,
    inbound_webhook_secret: str | None = None,
    sandbox_sender: Callable[[SandboxOutboundEmail], None] | None = None,
) -> FastAPI:
    if session_factory is None:
        engine = make_engine()
        Base.metadata.create_all(engine)
        session_factory = make_session_factory(engine)
    if approval_token is None:
        approval_token = os.environ.get("DISPATCH_APPROVAL_TOKEN")
    if approval_token is not None and not approval_token.strip():
        raise ValueError("DISPATCH_APPROVAL_TOKEN must not be empty")
    mode_value = (
        approval_mode
        if approval_mode is not None
        else os.environ.get("DISPATCH_APPROVAL_MODE", "disabled")
    )
    if mode_value not in _APPROVAL_MODES:
        raise ValueError("DISPATCH_APPROVAL_MODE must be disabled, shadow, or manual")
    selected_approval_mode = cast(ApprovalMode, mode_value)
    if selected_approval_mode == "manual" and approval_token is None:
        raise ValueError("Manual approval mode requires DISPATCH_APPROVAL_TOKEN")
    if inbound_webhook_secret is None:
        inbound_webhook_secret = (
            os.environ.get("DISPATCH_INBOUND_WEBHOOK_SECRET") or None
        )
    if inbound_webhook_secret is not None and (
        len(inbound_webhook_secret) < MIN_INBOUND_WEBHOOK_SECRET_LENGTH
        or inbound_webhook_secret != inbound_webhook_secret.strip()
    ):
        raise ValueError(
            "DISPATCH_INBOUND_WEBHOOK_SECRET must be at least 32 characters "
            "with no surrounding whitespace"
        )
    if kill_switch_enabled is None:
        kill_switch_value = os.environ.get(
            "DISPATCH_KILL_SWITCH_ENABLED", "true"
        ).casefold()
        if kill_switch_value not in {"true", "false"}:
            raise ValueError("DISPATCH_KILL_SWITCH_ENABLED must be true or false")
        selected_kill_switch_enabled = kill_switch_value == "true"
    else:
        selected_kill_switch_enabled = kill_switch_enabled
    selected_provider = provider or FakeProvider()
    app = FastAPI(title="Dispatch inbound pipeline", version="0.1.0")
    app.state.approval_mode = selected_approval_mode
    app.state.kill_switch_enabled = selected_kill_switch_enabled
    bearer_scheme = HTTPBearer(auto_error=False)

    def get_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def require_approval_auth(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
        ],
    ) -> None:
        if approval_token is None:
            raise HTTPException(
                status_code=503, detail="Approval authentication is not configured"
            )
        if credentials is None or not secrets.compare_digest(
            credentials.credentials, approval_token
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid approval credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def action_http_error(error: ActionError) -> HTTPException:
        return HTTPException(status_code=error.status_code, detail=error.code)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    def handle_inbound_email(email: InboundEmail, session: Session) -> InboundResponse:
        try:
            result = process_email(session, email, selected_provider)
        except UnsupportedAttachments as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
        except InvalidModelOutput as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        except ProviderError as error:
            raise HTTPException(
                status_code=502, detail="Classification provider failed"
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        record = result.record
        agent_status: str | None = None
        draft_reply: str | None = None
        proposal_count = 0
        if run_agent and result.trace_id is not None and not result.duplicate:
            agent_result = run_agent_loop(
                session,
                record,
                result.trace_id,
                selected_provider,
            )
            agent_status = agent_result.status
            draft_reply = agent_result.draft_reply
            proposal_count = agent_result.proposal_count
        return InboundResponse(
            id=record.id,
            trace_id=result.trace_id,
            intent=record.intent,
            urgency=record.urgency,
            sentiment=record.sentiment,
            identity_verified=record.identity_verified,
            order_id=record.order_id,
            status=record.status,
            duplicate=result.duplicate,
            agent_status=agent_status,
            draft_reply=draft_reply,
            proposal_count=proposal_count,
        )

    @app.post(
        "/webhooks/email",
        response_model=InboundResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def receive_email(
        email: InboundEmail,
        session: Annotated[Session, Depends(get_session)],
    ) -> InboundResponse:
        return handle_inbound_email(email, session)

    @app.post(
        "/integrations/email/inbound",
        response_model=InboundResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def receive_signed_email(
        request: Request,
        session: Annotated[Session, Depends(get_session)],
    ) -> InboundResponse:
        if inbound_webhook_secret is None:
            raise HTTPException(
                status_code=503,
                detail="Signed inbound email integration is not configured",
            )

        body_chunks: list[bytes] = []
        body_size = 0
        async for chunk in request.stream():
            body_size += len(chunk)
            if body_size > 512_000:
                raise HTTPException(
                    status_code=413, detail="Email payload is too large"
                )
            body_chunks.append(chunk)
        body = b"".join(body_chunks)
        if not verify_inbound_signature(
            inbound_webhook_secret,
            request.headers.get("X-Dispatch-Timestamp"),
            request.headers.get("X-Dispatch-Signature"),
            body,
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired inbound email signature",
                headers={"WWW-Authenticate": "Dispatch-HMAC"},
            )
        try:
            email = InboundEmail.model_validate_json(body)
        except ValidationError as error:
            raise HTTPException(status_code=422, detail=error.errors()) from error
        return handle_inbound_email(email, session)

    @app.post("/integrations/email/outbound/sandbox/{message_id}")
    def capture_sandbox_reply(
        message_id: str,
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> dict[str, object]:
        try:
            result = capture_sandbox_email(
                session,
                message_id,
                idempotency_key,
                sender=sandbox_sender or send_to_mailpit,
            )
        except SandboxEmailError as error:
            raise HTTPException(
                status_code=error.status_code, detail=error.code
            ) from error
        email = result.email
        return {
            "message_id": message_id,
            "delivery": "sandbox",
            "status": email.status,
            "recipient_email": email.recipient_email,
            "captured_at": email.captured_at,
            "replayed": result.replayed,
        }

    @app.post("/approvals/{proposal_id}/approve", response_model=ApprovalResponse)
    def approve_action(
        proposal_id: str,
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> ApprovalResponse:
        if app.state.approval_mode == "disabled":
            raise HTTPException(status_code=503, detail="Action approvals are disabled")
        execution_enabled = (
            app.state.approval_mode == "manual" and not app.state.kill_switch_enabled
        )
        block_reason = (
            "shadow_mode"
            if app.state.approval_mode == "shadow"
            else "kill_switch_engaged"
        )
        try:
            result = approve_proposal(
                session,
                proposal_id,
                idempotency_key,
                execution_enabled=execution_enabled,
                block_reason=block_reason,
            )
        except ActionError as error:
            raise action_http_error(error) from error
        return ApprovalResponse(
            proposal_id=result.proposal_id,
            proposal_status=result.proposal_status,
            execution_id=result.execution_id,
            execution_status=result.execution_status,
            attempt_count=result.attempt_count,
            result=result.result,
            replayed=result.replayed,
        )

    @app.post("/approvals/{proposal_id}/reject", response_model=RejectionResponse)
    def reject_action(
        proposal_id: str,
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> RejectionResponse:
        try:
            proposal_status = reject_proposal(session, proposal_id, idempotency_key)
        except ActionError as error:
            raise action_http_error(error) from error
        return RejectionResponse(
            proposal_id=proposal_id,
            proposal_status=proposal_status,
        )

    @app.get("/dashboard/api/inbox")
    def dashboard_inbox(
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        messages = session.scalars(
            select(InboundMessage)
            .order_by(InboundMessage.received_at.desc())
            .limit(limit)
        ).all()
        if not messages:
            return []

        message_ids = [message.id for message in messages]
        traces = session.scalars(
            select(AgentTrace)
            .where(AgentTrace.inbound_message_id.in_(message_ids))
            .order_by(AgentTrace.started_at.desc())
        ).all()
        trace_by_message: dict[str, AgentTrace] = {}
        for trace in traces:
            if trace.inbound_message_id is not None:
                trace_by_message.setdefault(trace.inbound_message_id, trace)
        proposal_counts = {
            message_id: count
            for message_id, count in session.execute(
                select(ActionProposal.inbound_message_id, func.count())
                .where(ActionProposal.inbound_message_id.in_(message_ids))
                .group_by(ActionProposal.inbound_message_id)
            )
        }

        return [
            {
                "id": message.id,
                "message_id": message.message_id,
                "subject": message.subject,
                "sender_email": message.sender_email,
                "intent": message.intent,
                "urgency": message.urgency,
                "status": message.status,
                "identity_verified": message.identity_verified,
                "order_id": message.order_id,
                "received_at": message.received_at,
                "trace_id": (
                    trace_by_message[message.id].id
                    if message.id in trace_by_message
                    else None
                ),
                "trace_status": (
                    trace_by_message[message.id].status
                    if message.id in trace_by_message
                    else None
                ),
                "proposal_count": proposal_counts.get(message.id, 0),
            }
            for message in messages
        ]

    @app.get("/dashboard/api/tickets/{message_id}")
    def dashboard_ticket(
        message_id: str,
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
    ) -> dict[str, object]:
        message = session.get(InboundMessage, message_id)
        if message is None:
            raise HTTPException(status_code=404, detail="Ticket not found")
        trace = session.scalar(
            select(AgentTrace)
            .where(AgentTrace.inbound_message_id == message.id)
            .order_by(AgentTrace.started_at.desc())
            .limit(1)
        )
        trace_payload: dict[str, object] | None = None
        if trace is not None:
            events = session.scalars(
                select(AgentTraceEvent)
                .where(AgentTraceEvent.trace_id == trace.id)
                .order_by(AgentTraceEvent.sequence)
            ).all()
            trace_payload = {
                "id": trace.id,
                "status": trace.status,
                "steps": trace.steps,
                "input_tokens": trace.input_tokens,
                "output_tokens": trace.output_tokens,
                "duration_ms": trace.duration_ms,
                "events": [
                    {
                        "sequence": event.sequence,
                        "event_type": event.event_type,
                        "tool_name": event.tool_name,
                        "details": event.details,
                        "created_at": event.created_at,
                    }
                    for event in events
                ],
            }

        proposals = session.scalars(
            select(ActionProposal)
            .where(ActionProposal.inbound_message_id == message.id)
            .order_by(ActionProposal.created_at)
        ).all()
        sandbox_email = session.scalar(
            select(SandboxOutboundEmail).where(
                SandboxOutboundEmail.inbound_message_id == message.id
            )
        )
        proposal_payloads: list[dict[str, object]] = []
        for proposal in proposals:
            audit_events = session.scalars(
                select(ActionAuditEvent)
                .where(ActionAuditEvent.proposal_id == proposal.id)
                .order_by(ActionAuditEvent.id)
            ).all()
            execution = session.scalar(
                select(ActionExecution).where(
                    ActionExecution.proposal_id == proposal.id
                )
            )
            proposal_payloads.append(
                {
                    "id": proposal.id,
                    "action_type": proposal.action_type,
                    "parameters": proposal.parameters,
                    "rationale": proposal.rationale,
                    "policy_ids": proposal.policy_ids,
                    "status": proposal.status,
                    "created_at": proposal.created_at,
                    "execution_status": execution.status if execution else None,
                    "audit_events": [
                        {
                            "event_type": event.event_type,
                            "actor": event.actor,
                            "details": event.details,
                            "created_at": event.created_at,
                        }
                        for event in audit_events
                    ],
                }
            )
        return {
            "id": message.id,
            "message_id": message.message_id,
            "sender_email": message.sender_email,
            "subject": message.subject,
            "normalized_body": message.normalized_body,
            "intent": message.intent,
            "urgency": message.urgency,
            "sentiment": message.sentiment,
            "status": message.status,
            "identity_verified": message.identity_verified,
            "order_id": message.order_id,
            "received_at": message.received_at,
            "trace": trace_payload,
            "proposals": proposal_payloads,
            "outbound_email": (
                {
                    "recipient_email": sandbox_email.recipient_email,
                    "subject": sandbox_email.subject,
                    "body": sandbox_email.body,
                    "status": sandbox_email.status,
                    "created_at": sandbox_email.created_at,
                    "captured_at": sandbox_email.captured_at,
                }
                if sandbox_email is not None
                else None
            ),
        }

    @app.get("/dashboard/api/metrics")
    def dashboard_metrics(
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
    ) -> dict[str, object]:
        message_count = (
            session.scalar(select(func.count()).select_from(InboundMessage)) or 0
        )
        pending_count = (
            session.scalar(
                select(func.count())
                .select_from(ActionProposal)
                .where(ActionProposal.status == "pending")
            )
            or 0
        )
        completed_count = (
            session.scalar(
                select(func.count())
                .select_from(ActionProposal)
                .where(ActionProposal.status == "completed")
            )
            or 0
        )
        review_count = (
            session.scalar(
                select(func.count())
                .select_from(InboundMessage)
                .where(InboundMessage.status == "human_review")
            )
            or 0
        )
        statuses = dict(
            session.execute(
                select(InboundMessage.status, func.count()).group_by(
                    InboundMessage.status
                )
            ).all()
        )
        return {
            "message_count": message_count,
            "pending_proposals": pending_count,
            "completed_actions": completed_count,
            "human_review_messages": review_count,
            "message_statuses": statuses,
        }

    @app.get("/dashboard/api/config")
    def dashboard_config(
        _: Annotated[None, Depends(require_approval_auth)],
    ) -> dict[str, object]:
        policy = PolicyConfig.load()
        return {
            "approval_mode": app.state.approval_mode,
            "approval_token_configured": approval_token is not None,
            "kill_switch_enabled": app.state.kill_switch_enabled,
            "agent_limits": {
                "max_steps": MAX_AGENT_STEPS,
                "max_tokens": MAX_AGENT_TOKENS,
                "max_cost_microusd": MAX_AGENT_COST_MICROUSD,
                "max_duration_seconds": MAX_AGENT_DURATION_SECONDS,
            },
            "policy": policy.model_dump(mode="json"),
        }

    @app.get("/dashboard/api/evaluation")
    def dashboard_evaluation(
        _: Annotated[None, Depends(require_approval_auth)],
    ) -> dict[str, object]:
        baseline_path = (
            Path(__file__).resolve().parent.parent
            / "evals"
            / "results"
            / "baseline-v1.json"
        )
        if not baseline_path.is_file():
            raise HTTPException(status_code=404, detail="Evaluation report not found")
        payload: object = json.loads(baseline_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise HTTPException(status_code=500, detail="Evaluation report is invalid")
        report: dict[str, object] = {}
        for key, value in payload.items():
            if not isinstance(key, str):
                raise HTTPException(
                    status_code=500, detail="Evaluation report is invalid"
                )
            report[key] = value
        return report

    @app.get("/dashboard/api/demo-scenario")
    def dashboard_demo_scenario(
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
    ) -> dict[str, str]:
        orders = session.scalars(
            select(Order)
            .join(Customer, Customer.id == Order.customer_id)
            .where(
                Order.status == "delivered",
                Order.delivered_at.is_not(None),
                Customer.email.like("%@example.test"),
            )
            .order_by(Order.delivered_at.desc(), Order.id)
            .limit(500)
        ).all()
        for order in orders:
            customer = session.get(Customer, order.customer_id)
            if customer is None:
                continue
            message = InboundMessage(
                id="dashboard-synthetic-scenario",
                message_id="dashboard-synthetic-scenario",
                sender_email=customer.email,
                subject="Synthetic refund request",
                normalized_body=f"Please refund order {order.id}.",
                intent="refund",
                urgency="normal",
                sentiment="neutral",
                customer_id=customer.id,
                order_id=order.id,
                identity_verified=True,
                status="ready",
            )
            result = ToolRegistry(
                ToolContext(
                    session=session,
                    trace_id="dashboard-synthetic-scenario",
                    message=message,
                    verified_customer_id=customer.id,
                )
            ).execute(
                "check_eligibility",
                {
                    "action": "refund",
                    "order_id": order.id,
                    "requested_cents": order.total_cents,
                },
            )
            if result.get("eligible") is True:
                return {
                    "sender_email": customer.email,
                    "subject": message.subject,
                    "body": message.normalized_body,
                    "order_id": order.id,
                }
        raise HTTPException(
            status_code=404,
            detail="No eligible synthetic refund scenario is available",
        )

    @app.post("/dashboard/api/proposals/{proposal_id}/edit")
    def edit_action(
        proposal_id: str,
        request: ProposalEditRequest,
        _: Annotated[None, Depends(require_approval_auth)],
        session: Annotated[Session, Depends(get_session)],
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> dict[str, object]:
        try:
            proposal = edit_refund_proposal(
                session,
                proposal_id,
                request.amount_cents,
                idempotency_key,
            )
        except ActionError as error:
            raise action_http_error(error) from error
        return {
            "proposal_id": proposal.id,
            "status": proposal.status,
            "parameters": proposal.parameters,
            "policy_ids": proposal.policy_ids,
        }

    app.mount(
        "/dashboard",
        StaticFiles(directory=Path(__file__).parent / "static", html=True),
        name="dashboard",
    )
    return app


app = create_app()
