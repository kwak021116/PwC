from __future__ import annotations

import uvicorn


def main() -> None:
    # Local development only. Do not expose the unauthenticated handoff API to a public network.
    uvicorn.run("changhoon_review.api:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
