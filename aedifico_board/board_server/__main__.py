"""Entry point for running the board server."""
from aedifico_board.board_server import app

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8091)
