"""
services/simulation_engine/carbon/api_client.py

CarbonAwareAPIClient — async HTTP client for real-time grid carbon intensity data.

Supports:
  - Electricity Maps API (https://electricitymaps.com/)
  - WattTime API (https://watttime.org/) [provider stub]
  - Zone mapping from internal region codes to API zone identifiers
  - In-memory caching with configurable TTL
  - Rate limiting to respect API quotas
  - Graceful degradation: returns empty dict on failure (caller falls back to synthetic)
"""

from __future__ import annotations
import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Dict, Optional
import structlog

import httpx

from services.simulation_engine.carbon.carbon_engine import CarbonReading

logger = structlog.get_logger(__name__)


class CarbonAwareAPIClient:
    """
    Async HTTP client for live carbon intensity data.

    Reads zone config from CarbonAPIConfig.zone_mapping which maps internal
    region codes (e.g. 'GB-NATIONAL') to API-specific zone codes (e.g. 'GB').

    Usage:
        config = settings.carbon_api
        client = CarbonAwareAPIClient(config)
        readings = await client.fetch_all_readings(node_region_map, sim_hour, sim_minute)
        await client.close()
    """

    def __init__(self, config: "CarbonAPIConfig") -> None:
        self._config = config
        self._client = httpx.AsyncClient(
            timeout=config.request_timeout_seconds,
            headers=self._build_headers(),
        )
        # node_id -> (CarbonReading, cache_timestamp)
        self._cache: Dict[str, tuple[CarbonReading, float]] = {}
        self._last_request_time: float = 0.0
        self._rate_limit_semaphore = asyncio.Semaphore(1)

        # Parse zone mapping: region_code -> API zone code
        self._zone_mapping: Dict[str, str] = {}
        if config.zone_mapping:
            if isinstance(config.zone_mapping, str):
                try:
                    self._zone_mapping = json.loads(config.zone_mapping)
                except json.JSONDecodeError:
                    logger.error("carbon_api.invalid_zone_mapping_json")
            elif isinstance(config.zone_mapping, dict):
                self._zone_mapping = config.zone_mapping

    def _build_headers(self) -> Dict[str, str]:
        headers = {"User-Agent": "CarbonAwareScheduler/0.1.0"}
        if self._config.provider == "electricitymaps" and self._config.api_key:
            headers["auth-token"] = self._config.api_key
        return headers

    def _get_api_zone(self, region_code: str) -> Optional[str]:
        """Map internal region code to API zone code."""
        zone = self._zone_mapping.get(region_code)
        if zone:
            return zone
        parts = region_code.split("-", 1)
        country = parts[0]
        known = {
            "GB": "GB", "DE": "DE", "FR": "FR", "NL": "NL",
            "US": "US", "IE": "IE", "IN": "IN",
        }
        return known.get(country)

    async def fetch_all_readings(
        self, node_region_map: Dict[str, str], sim_hour: int, sim_minute: int
    ) -> Dict[str, CarbonReading]:
        if not self._config.enabled:
            return {}

        readings: Dict[str, CarbonReading] = {}
        tasks = []
        node_ids = []
        for node_id, region_code in node_region_map.items():
            zone = self._get_api_zone(region_code)
            if not zone:
                logger.warning("carbon_api.no_zone_mapping", node_id=node_id, region_code=region_code)
                continue
            tasks.append(self._fetch_with_cache(node_id, region_code, zone))
            node_ids.append(node_id)

        if not tasks:
            return {}

        results = await asyncio.gather(*tasks, return_exceptions=True)
        for node_id, result in zip(node_ids, results):
            if isinstance(result, CarbonReading):
                readings[node_id] = result
            elif isinstance(result, Exception):
                logger.warning(
                    "carbon_api.fetch_failed_for_node",
                    node_id=node_id,
                    error=str(result),
                )

        if readings:
            logger.info(
                "carbon_api.fetch_complete",
                fetched=len(readings),
                total=len(node_region_map),
                sample={
                    n: round(r.marginal_ci_gco2_kwh, 1)
                    for n, r in list(readings.items())[:3]
                },
            )
        return readings

    async def _fetch_with_cache(
        self, node_id: str, region_code: str, zone: str
    ) -> Optional[CarbonReading]:
        now = time.monotonic()
        cached = self._cache.get(node_id)
        if cached:
            reading, ts = cached
            if now - ts < self._config.cache_ttl_seconds:
                return reading

        async with self._rate_limit_semaphore:
            elapsed = now - self._last_request_time
            min_interval = 1.0 / max(self._config.rate_limit_per_second, 0.1)
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)

            try:
                reading = await self._do_fetch(zone)
            except Exception as exc:
                logger.warning("carbon_api.fetch_failed", zone=zone, error=str(exc))
                return None
            finally:
                self._last_request_time = time.monotonic()

        if reading:
            self._cache[node_id] = (reading, time.monotonic())
        return reading

    async def _do_fetch(self, zone: str) -> Optional[CarbonReading]:
        if self._config.provider == "electricitymaps":
            return await self._fetch_electricitymaps(zone)
        logger.error("carbon_api.unsupported_provider", provider=self._config.provider)
        return None

    async def _fetch_electricitymaps(self, zone: str) -> Optional[CarbonReading]:
        url = f"{self._config.base_url.rstrip('/')}/carbon-intensity/latest"
        params = {"zone": zone}

        response = await self._client.get(url, params=params)
        response.raise_for_status()
        data = response.json()

        carbon_intensity = data.get("carbonIntensity")
        if carbon_intensity is None:
            logger.warning("carbon_api.missing_carbon_intensity", zone=zone)
            return None

        renewable_pct = data.get("renewablePercentage", 0.0) or 0.0
        now = datetime.now(timezone.utc)

        return CarbonReading(
            node_id=zone,
            grid_region_code=zone,
            marginal_ci_gco2_kwh=float(carbon_intensity),
            average_ci_gco2_kwh=float(carbon_intensity),
            renewable_fraction=min(1.0, renewable_pct / 100.0),
            forecast_ci_1h=float(carbon_intensity),
            forecast_confidence=0.70,
            sim_hour=now.hour,
            sim_minute=now.minute,
        )

    async def close(self) -> None:
        await self._client.aclose()
