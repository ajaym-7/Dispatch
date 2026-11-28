import argparse
from dataclasses import asdict
from json import dumps

from app.db import make_engine, make_session_factory
from app.models import Base
from app.world import seed_world


def main() -> int:
    parser = argparse.ArgumentParser(description="Create the deterministic demo world.")
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    engine = make_engine()
    Base.metadata.create_all(engine)
    session_factory = make_session_factory(engine)
    try:
        with session_factory() as session:
            counts = seed_world(session, seed=args.seed)
    finally:
        engine.dispose()
    print(dumps(asdict(counts), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
