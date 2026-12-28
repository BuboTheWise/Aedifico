"""Entry point for running the board server."""
import argparse
import os

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8091


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Run the Aedifico board live server.")
    parser.add_argument(
        "--host",
        default=os.environ.get("AEDIFICO_BOARD_HOST") or DEFAULT_HOST,
        help="Bind address (default: AEDIFICO_BOARD_HOST or 0.0.0.0 for LAN/tailnet access). Pass --host 127.0.0.1 to restrict to loopback.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Listen port (default: 8091).")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    import uvicorn
    from aedifico_board.board_server import app

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
