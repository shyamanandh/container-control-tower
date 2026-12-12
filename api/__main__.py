"""python -m api  ->  start the API on http://127.0.0.1:8000 (this machine only)."""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("api.main:create_app", factory=True, host="127.0.0.1", port=8000)
