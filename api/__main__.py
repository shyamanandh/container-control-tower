"""python -m api  ->  start the API on http://127.0.0.1:8000 (this machine only).

Inside Docker the container sets CCT_API_HOST=0.0.0.0 so the port can be published; the compose
file then publishes it on the host's 127.0.0.1 only. Outside Docker leave it unset.
"""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("api.main:create_app", factory=True,
                host=os.environ.get("CCT_API_HOST", "127.0.0.1"), port=8000)
