"""A thin client for the documented HTTPS routes of NOCA's three controllers. It holds no policy."""

from __future__ import annotations

import ssl

import httpx


class NocaError(Exception):
    """A call that did not give a good answer. ``uncertain`` means that it may have had an effect."""

    def __init__(self, message: str, *, uncertain: bool, status: int | None = None):
        super().__init__(message)
        self.uncertain = uncertain
        self.status = status


class NocaClient:
    def __init__(self, target, token: str, transport: httpx.AsyncBaseTransport | None = None):
        trust = ssl.create_default_context(cafile=str(target.ca)) if transport is None else True
        self._http = {
            service: httpx.AsyncClient(
                base_url=f"https://{target.host}:{port}",
                headers={"Authorization": f"Bearer {token}"},
                verify=trust,
                transport=transport,
                trust_env=False,  # a system proxy must never see a controller token
                follow_redirects=False,
                timeout=httpx.Timeout(60, connect=10),
            )
            for service, port in target.ports.items()
        }

    async def close(self) -> None:
        for client in self._http.values():
            await client.aclose()

    async def call(
        self,
        service: str,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        params: dict | None = None,
        limit: float = 60,
    ) -> dict:
        try:
            response = await self._http[service].request(
                method, path, json=body, params=params, timeout=httpx.Timeout(limit, connect=10)
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise NocaError(f"The {service} controller cannot be reached", uncertain=False) from exc
        except httpx.HTTPError as exc:
            raise NocaError(
                f"The connection to the {service} controller broke before it answered", uncertain=True
            ) from exc
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if response.status_code >= 400:
            detail = answer.get("error") or answer.get("detail") or f"HTTP {response.status_code}"
            if isinstance(detail, dict):
                detail = f"{detail.get('code')}: {detail.get('message')}"
            # A 4xx answer means that the controller refused the request. After a 5xx nobody knows.
            raise NocaError(
                str(detail)[:600], uncertain=response.status_code >= 500, status=response.status_code
            )
        if not isinstance(answer, dict):
            raise NocaError(
                f"The {service} controller gave an answer that JARVIS cannot read", uncertain=True
            )
        return answer
