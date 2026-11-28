from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import make_engine, make_session_factory
from app.models import Order


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    customer_id: str
    status: str
    total_cents: int
    currency: str


def create_app(
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    if session_factory is None:
        engine = make_engine()
        session_factory = make_session_factory(engine)

    app = FastAPI(title="Dispatch mock shop API", version="0.1.0")

    def get_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/orders/{order_id}", response_model=OrderResponse)
    def get_order(
        order_id: str,
        session: Annotated[Session, Depends(get_session)],
        fault_mode: Annotated[str | None, Header(alias="X-Fault-Mode")] = None,
    ) -> OrderResponse:
        if fault_mode == "rate_limit":
            raise HTTPException(
                status_code=429,
                detail="Injected rate-limit fault",
                headers={"Retry-After": "1"},
            )
        if fault_mode == "timeout":
            raise HTTPException(status_code=504, detail="Injected timeout fault")
        if fault_mode == "partial_failure":
            raise HTTPException(
                status_code=503,
                detail="Injected partial failure after shop response started",
            )
        if fault_mode not in (None, "stale_read"):
            raise HTTPException(status_code=400, detail="Unsupported fault mode")

        order = session.scalar(select(Order).where(Order.id == order_id))
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        response = OrderResponse.model_validate(order)
        if fault_mode == "stale_read":
            return response.model_copy(update={"status": "processing"})
        return response

    return app


app = create_app()
