"""Layer 2: typed HTTP client for ToldYou-Brain /v1/* endpoints (docs/contracts.md)."""

import os
from datetime import date
from typing import Any

import httpx
from pydantic import ValidationError

from toldyou_broker.config import BrainSection
from toldyou_broker.contracts import AccountSnapshot, DecisionResponse, HealthResponse
from toldyou_broker.core import BrokerError


class BrainClientError(BrokerError):
    """Base error for ToldYou-Brain HTTP communication failures."""


class BrainAuthError(BrainClientError):
    """Bearer API key missing or rejected with HTTP 401."""


class BrainConflictError(BrainClientError):
    """Reconciliation or idempotency conflict (HTTP 409) — fail closed."""


class BrainValidationError(BrainClientError):
    """Stale snapshot, turnover cap, or wire schema error (HTTP 422) — fail closed."""


class BrainUnavailableError(BrainClientError):
    """Brain server unreachable, timed out, or returned 5xx."""


class BrainNotFoundError(BrainClientError):
    """Requested run_id does not exist on ToldYou-Brain (HTTP 404)."""


class BrainClient:
    """Pull-only synchronous HTTP client for ToldYou-Brain Contract v0.2."""

    def __init__(
        self,
        brain_cfg: BrainSection,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
        max_recovery_attempts: int = 2,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get(brain_cfg.api_key_env)
        if not resolved_key:
            raise BrainAuthError(
                f"Bearer API key env var {brain_cfg.api_key_env!r} is unset or empty"
            )
        self._cfg = brain_cfg
        self._api_key = resolved_key
        self._transport = transport
        self._max_recovery_attempts = max(0, max_recovery_attempts)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"}
        if extra:
            base.update(extra)
        return base

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._cfg.base_url.rstrip("/"),
            timeout=float(self._cfg.request_timeout_seconds),
            transport=self._transport,
        )

    @staticmethod
    def _raise_for_status(resp: httpx.Response) -> None:
        code = resp.status_code
        if 200 <= code < 300:
            return
        detail = resp.text
        try:
            body = resp.json()
            if isinstance(body, dict) and "detail" in body:
                detail = str(body["detail"])
        except Exception:
            pass

        if code == 401:
            raise BrainAuthError(f"HTTP 401 from ToldYou-Brain: {detail}")
        if code == 404:
            raise BrainNotFoundError(f"HTTP 404 from ToldYou-Brain: {detail}")
        if code == 409:
            raise BrainConflictError(f"HTTP 409 conflict from ToldYou-Brain: {detail}")
        if code == 422:
            raise BrainValidationError(f"HTTP 422 validation/staleness refusal: {detail}")
        raise BrainUnavailableError(f"HTTP {code} from ToldYou-Brain: {detail}")

    def health(self) -> HealthResponse:
        """Call ``GET /v1/health`` and validate ``HealthResponse``."""
        try:
            with self._client() as client:
                resp = client.get("/v1/health", headers=self._headers())
        except httpx.HTTPError as exc:
            raise BrainUnavailableError(f"GET /v1/health transport error: {exc}") from exc

        self._raise_for_status(resp)
        try:
            return HealthResponse.model_validate_json(resp.text)
        except ValidationError as exc:
            raise BrainValidationError(f"invalid HealthResponse wire payload: {exc}") from exc

    def ingest(
        self,
        end_session: date | None = None,
        sessions: int | None = None,
        alias: str | None = None,
    ) -> HealthResponse:
        """Call ``POST /v1/ingest`` to refresh EOD data and freeze a snapshot."""
        payload: dict[str, Any] = {}
        if end_session is not None:
            payload["end_session"] = end_session.isoformat()
        if sessions is not None:
            payload["sessions"] = sessions
        if alias is not None:
            payload["alias"] = alias

        try:
            with self._client() as client:
                resp = client.post("/v1/ingest", json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise BrainUnavailableError(f"POST /v1/ingest transport error: {exc}") from exc

        self._raise_for_status(resp)
        try:
            return HealthResponse.model_validate_json(resp.text)
        except ValidationError as exc:
            raise BrainValidationError(f"invalid HealthResponse wire payload: {exc}") from exc

    def get_decision(self, run_id: str) -> DecisionResponse:
        """Fetch an already-computed ``DecisionResponse`` via ``GET /v1/decisions/{run_id}``."""
        try:
            with self._client() as client:
                resp = client.get(f"/v1/decisions/{run_id}", headers=self._headers())
        except httpx.HTTPError as exc:
            raise BrainUnavailableError(
                f"GET /v1/decisions/{run_id} transport error: {exc}"
            ) from exc

        self._raise_for_status(resp)
        try:
            return DecisionResponse.model_validate_json(resp.text)
        except ValidationError as exc:
            raise BrainValidationError(f"invalid DecisionResponse wire payload: {exc}") from exc

    def request_decision(
        self,
        account: AccountSnapshot,
        idempotency_epoch: int = 0,
        expected_run_id: str | None = None,
    ) -> DecisionResponse:
        """Submit ``AccountSnapshot`` to ``POST /v1/decisions`` with timeout lookup recovery."""
        suffix = f"-e{idempotency_epoch}" if idempotency_epoch > 0 else ""
        fallback_run_id = (
            expected_run_id
            or f"live-{self._cfg.expected_profile}-{account.as_of.isoformat()}{suffix}"
        )
        headers = self._headers(
            {
                "Content-Type": "application/json",
                "X-Idempotency-Epoch": str(idempotency_epoch),
            }
        )
        raw_json = account.model_dump_json()

        transient_err: Exception | None = None
        try:
            with self._client() as client:
                resp = client.post(
                    "/v1/decisions", content=raw_json.encode("utf-8"), headers=headers
                )
            if resp.status_code >= 500:
                transient_err = BrainUnavailableError(
                    f"HTTP {resp.status_code} from POST /v1/decisions: {resp.text}"
                )
            else:
                self._raise_for_status(resp)
                return DecisionResponse.model_validate_json(resp.text)
        except httpx.HTTPError as exc:
            transient_err = exc
        except ValidationError as exc:
            raise BrainValidationError(f"invalid DecisionResponse wire payload: {exc}") from exc

        # Transient network timeout or 5xx mid-response: poll idempotent GET /v1/decisions/{run_id}.
        for _ in range(self._max_recovery_attempts):
            try:
                return self.get_decision(fallback_run_id)
            except (BrainNotFoundError, BrainUnavailableError):
                continue

        raise BrainUnavailableError(
            f"POST /v1/decisions failed ({transient_err}) and recovery lookup for "
            f"{fallback_run_id!r} did not find a persisted decision"
        ) from transient_err


__all__ = [
    "BrainAuthError",
    "BrainClient",
    "BrainClientError",
    "BrainConflictError",
    "BrainNotFoundError",
    "BrainUnavailableError",
    "BrainValidationError",
]
