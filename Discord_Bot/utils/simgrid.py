"""Read-only client for the GridOS API.

The caller owns the HTTP session and token lifecycle. No account requests are
made until a method is called; responses and credentials are never logged here.
"""

import asyncio
from collections import deque
from time import monotonic


BASE_URL = "https://www.thesimgrid.com/api/v1"


class SimGridError(Exception):
    """An API request failed without exposing its response or credentials."""

    def __init__(self, message, *, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class SimGridClient:
    """Client for event discovery, race details and entrant data.

    Use one client per token within the process so calls share the rate budget.
    """

    def __init__(self, session, token):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A SimGrid token is required")
        self._session = session
        self._token = token.strip()
        self._lock = asyncio.Lock()
        self._requests = deque()

    async def _reserve_request(self):
        # GridOS allows 20 requests per minute and 500 per hour per token.
        # Rolling windows are conservative relative to its UTC-aligned windows.
        while True:
            async with self._lock:
                now = monotonic()
                while self._requests and now - self._requests[0] >= 3600:
                    self._requests.popleft()
                recent = [t for t in self._requests if now - t < 60]
                waits = []
                if len(recent) >= 20:
                    waits.append(60 - (now - recent[-20]))
                if len(self._requests) >= 500:
                    waits.append(3600 - (now - self._requests[-500]))
                if not waits:
                    self._requests.append(now)
                    return
                delay = max(waits)
            await asyncio.sleep(max(delay, 0.01))

    async def _get(self, path, *, params=None):
        await self._reserve_request()
        try:
            async with self._session.get(
                BASE_URL + path,
                params=params,
                headers={"Authorization": "Bearer " + self._token},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise SimGridError(
                        "SimGrid request failed",
                        status=response.status,
                        retry_after=response.headers.get("Retry-After"),
                    )
                return await response.json()
        except SimGridError:
            raise
        except Exception:
            # Third-party exceptions can include URLs, headers, or response data.
            raise SimGridError("SimGrid request could not be completed") from None

    async def _collection(self, path, *, params=None):
        options = dict(params or {})
        options.update(limit=100, offset=0)
        items = []
        while True:
            payload = await self._get(path, params=options)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise SimGridError("Unexpected SimGrid collection response")
            page = payload["data"]
            items.extend(page)
            pagination = payload.get("pagination")
            if pagination is None:
                return items
            if not isinstance(pagination, dict):
                raise SimGridError("Unexpected SimGrid pagination response")
            offset = pagination.get("offset")
            limit = pagination.get("limit")
            total = pagination.get("total_count")
            if not all(isinstance(x, int) and not isinstance(x, bool) for x in (offset, limit, total)):
                raise SimGridError("Unexpected SimGrid pagination response")
            if offset != options["offset"] or offset < 0 or limit <= 0 or total < 0:
                raise SimGridError("Unexpected SimGrid pagination response")
            if offset + len(page) >= total:
                return items
            if not page:
                raise SimGridError("SimGrid returned an incomplete collection")
            options["offset"] = offset + len(page)

    async def list_championships(self, *, search=None, series=None, community_id=None):
        params = {}
        if series is not None:
            params["series"] = str(series).lower()
        if community_id is not None:
            params["communities[]"] = int(community_id)
        if search:
            params["search"] = search
        return await self._collection("/championships", params=params)

    async def list_communities(self):
        return await self._collection("/communities")

    async def get_championship(self, championship_id):
        return await self._get(f"/championships/{int(championship_id)}")

    async def list_races(self, championship_id):
        return await self._collection("/races", params={"championship_id": int(championship_id)})

    async def list_participants(self, championship_id):
        return await self._collection(f"/championships/{int(championship_id)}/participating_users")

    async def list_event_classes(self, championship_id):
        return await self._collection(f"/championships/{int(championship_id)}/championship_car_classes")

    async def list_cars(self, game_id):
        return await self._collection("/cars", params={"game_id": int(game_id), "car_classes": "true"})

    async def list_registrations(self, championship_id):
        return await self._collection(
            "/registrations",
            params={"registerable_type": "Championship", "registerable_id": int(championship_id)},
        )

    async def get_car(self, car_id):
        return await self._get(f"/cars/{int(car_id)}")
