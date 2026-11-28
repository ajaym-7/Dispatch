import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.replay_demo import run_demo

ROOT = Path(__file__).resolve().parent.parent
RESULT_FILE = ROOT / "evals" / "results" / "baseline-v1.json"
PAGE_FILE = Path(__file__).parent / "static" / "public-demo.html"

app = FastAPI(
    title="Dispatch replay-only demo",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).parent / "static" / "public-demo"),
    name="static",
)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(PAGE_FILE)


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/replay")
def replay() -> dict[str, object]:
    return run_demo()


@app.post("/api/reset")
def reset() -> dict[str, object]:
    return {
        "status": "reset",
        "persistence": "replay business state not persisted",
        "message": (
            "No replay business state is persisted; a future host may retain "
            "access logs."
        ),
    }


@app.get("/api/metrics")
def metrics() -> dict[str, object]:
    result = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    keys = (
        "dataset",
        "baseline",
        "total",
        "intent_accuracy",
        "correct_action_rate",
        "wrong_action_count",
        "note",
    )
    return {key: result[key] for key in keys}
