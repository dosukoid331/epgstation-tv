import argparse

import uvicorn


def main() -> None:
    from .app import SHIFT_MS, app, config

    parser = argparse.ArgumentParser(description="Mock of the EPGStation API")
    parser.add_argument("--port", type=int, default=config["port"])
    args = parser.parse_args()
    print(f"time shift {SHIFT_MS // 86400_000} days")
    uvicorn.run(app, host=config["host"], port=args.port)
