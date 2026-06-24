"""
services/simulation_engine/carbon/carbon_engine.py  [PATCHED]

Changes:
  - CarbonReading gains forecast_confidence: float in [0.0, 1.0]
  - Confidence computed from base_forecast_confidence × horizon_decay × variability
  - High wind-variability grids receive lower confidence (IE-EIRGRID=0.60)
  - Stable nuclear grids receive high confidence (FR-RTE=0.95)
  - confidence_weighted_forecast property for deferred queue decisions
"""

from __future__ import annotations
import math
import random
from dataclasses import dataclass, field
from typing import Dict, Optional
import structlog

logger = structlog.get_logger(__name__)


@dataclass
class CarbonReading:
    node_id: str
    grid_region_code: str
    marginal_ci_gco2_kwh: float
    average_ci_gco2_kwh: float
    renewable_fraction: float
    forecast_ci_1h: float
    forecast_confidence: float    # NEW [0.0, 1.0]
    sim_hour: int
    sim_minute: int

    @property
    def confidence_weighted_forecast(self) -> float:
        """
        Blend forecast with current CI based on confidence.
        Low confidence → rely more on current marginal CI.
        Used by deferred queue: only defer if confident the window is really low-carbon.
        """
        return (
            self.forecast_confidence * self.forecast_ci_1h
            + (1.0 - self.forecast_confidence) * self.marginal_ci_gco2_kwh
        )


@dataclass
class GridProfile:
    region_code: str
    baseline_marginal: float
    baseline_average: float
    renewable_peak_hour: int
    renewable_peak_fraction: float
    morning_peak_factor: float
    noise_amplitude: float
    wind_variability: float
    baseline_renewable_fraction: float
    base_forecast_confidence: float = 0.80

    _wind_state: float = field(default=0.0, repr=False)
    _noise_state: float = field(default=0.0, repr=False)


class CarbonEngine:
    GRID_PROFILES: Dict[str, GridProfile] = {
        "EDGE-LOCAL-SOLAR": GridProfile(
            region_code="EDGE-LOCAL-SOLAR",
            baseline_marginal=180.0, baseline_average=150.0,
            renewable_peak_hour=13, renewable_peak_fraction=0.95,
            morning_peak_factor=1.4, noise_amplitude=25.0,
            wind_variability=0.0, baseline_renewable_fraction=0.10,
            base_forecast_confidence=0.70,
        ),
        "GB-NATIONAL": GridProfile(
            region_code="GB-NATIONAL",
            baseline_marginal=280.0, baseline_average=230.0,
            renewable_peak_hour=14, renewable_peak_fraction=0.55,
            morning_peak_factor=1.35, noise_amplitude=30.0,
            wind_variability=40.0, baseline_renewable_fraction=0.35,
            base_forecast_confidence=0.75,
        ),
        "DE-TENNET": GridProfile(
            region_code="DE-TENNET",
            baseline_marginal=420.0, baseline_average=380.0,
            renewable_peak_hour=12, renewable_peak_fraction=0.60,
            morning_peak_factor=1.5, noise_amplitude=35.0,
            wind_variability=55.0, baseline_renewable_fraction=0.40,
            base_forecast_confidence=0.72,
        ),
        "FR-RTE": GridProfile(
            region_code="FR-RTE",
            baseline_marginal=85.0, baseline_average=70.0,
            renewable_peak_hour=13, renewable_peak_fraction=0.85,
            morning_peak_factor=1.15, noise_amplitude=10.0,
            wind_variability=15.0, baseline_renewable_fraction=0.72,
            base_forecast_confidence=0.95,
        ),
        "NL-TENNET": GridProfile(
            region_code="NL-TENNET",
            baseline_marginal=320.0, baseline_average=280.0,
            renewable_peak_hour=13, renewable_peak_fraction=0.65,
            morning_peak_factor=1.3, noise_amplitude=28.0,
            wind_variability=60.0, baseline_renewable_fraction=0.45,
            base_forecast_confidence=0.68,
        ),
        "US-PJM": GridProfile(
            region_code="US-PJM",
            baseline_marginal=450.0, baseline_average=400.0,
            renewable_peak_hour=14, renewable_peak_fraction=0.30,
            morning_peak_factor=1.45, noise_amplitude=40.0,
            wind_variability=30.0, baseline_renewable_fraction=0.20,
            base_forecast_confidence=0.80,
        ),
        "IE-EIRGRID": GridProfile(
            region_code="IE-EIRGRID",
            baseline_marginal=220.0, baseline_average=200.0,
            renewable_peak_hour=13, renewable_peak_fraction=0.75,
            morning_peak_factor=1.25, noise_amplitude=50.0,
            wind_variability=80.0, baseline_renewable_fraction=0.55,
            base_forecast_confidence=0.60,
        ),
        "IN-GRID": GridProfile(
            region_code="IN-GRID",
            baseline_marginal=720.0, baseline_average=690.0,
            renewable_peak_hour=13, renewable_peak_fraction=0.20,
            morning_peak_factor=1.3, noise_amplitude=45.0,
            wind_variability=20.0, baseline_renewable_fraction=0.10,
            base_forecast_confidence=0.85,
        ),
    }

    def __init__(self) -> None:
        self._node_region_map: Dict[str, str] = {}
        self._latest_readings: Dict[str, CarbonReading] = {}

    def register_node(self, node_id: str, grid_region_code: str) -> None:
        if grid_region_code not in self.GRID_PROFILES:
            raise ValueError(
                f"Unknown grid region: '{grid_region_code}'. "
                f"Known: {list(self.GRID_PROFILES.keys())}"
            )
        self._node_region_map[node_id] = grid_region_code

    def get_reading(self, node_id: str, sim_hour: int, sim_minute: int = 0) -> CarbonReading:
        if node_id not in self._node_region_map:
            raise KeyError(f"Node '{node_id}' not registered")
        region_code = self._node_region_map[node_id]
        profile = self.GRID_PROFILES[region_code]
        t = sim_hour + sim_minute / 60.0

        morning_peak = self._gaussian_peak(t, 8.0, 1.5)
        evening_peak = self._gaussian_peak(t, 18.0, 1.5)
        demand_factor = 1.0 + (profile.morning_peak_factor - 1.0) * max(
            morning_peak, evening_peak * 0.8
        )
        solar_fraction = self._gaussian_peak(
            t, float(profile.renewable_peak_hour), 3.0
        ) * (profile.renewable_peak_fraction - profile.baseline_renewable_fraction)
        wind_delta = random.gauss(0.0, profile.wind_variability * 0.1)
        profile._wind_state = max(
            -profile.wind_variability,
            min(profile.wind_variability, profile._wind_state + wind_delta)
        )
        wind_fraction = (profile._wind_state / max(1.0, profile.wind_variability)) * 0.15
        renewable_fraction = min(0.98, max(0.0,
            profile.baseline_renewable_fraction + solar_fraction + wind_fraction
        ))
        renewable_displacement = self._renewable_displacement_factor(renewable_fraction)
        noise = random.gauss(0.0, profile.noise_amplitude * 0.3)
        marginal_ci = max(10.0, min(900.0,
            profile.baseline_marginal * demand_factor * renewable_displacement + noise
        ))
        average_ci = max(10.0, min(900.0,
            profile.baseline_average * (0.7 + 0.3 * demand_factor)
            * (0.6 + 0.4 * renewable_displacement)
        ))
        forecast_hour = (sim_hour + 1) % 24
        forecast_t = forecast_hour + sim_minute / 60.0
        forecast_demand = 1.0 + (profile.morning_peak_factor - 1.0) * max(
            self._gaussian_peak(forecast_t, 8.0, 1.5),
            self._gaussian_peak(forecast_t, 18.0, 1.5) * 0.8,
        )
        forecast_solar = self._gaussian_peak(
            forecast_t, float(profile.renewable_peak_hour), 3.0
        ) * (profile.renewable_peak_fraction - profile.baseline_renewable_fraction)
        forecast_renewable = min(0.98, max(0.0,
            profile.baseline_renewable_fraction + forecast_solar
        ))
        forecast_ci = max(10.0, min(900.0,
            profile.baseline_marginal * forecast_demand
            * self._renewable_displacement_factor(forecast_renewable)
        ))

        # Forecast confidence
        confidence = profile.base_forecast_confidence
        variability_penalty = min(0.30, profile.wind_variability / 270.0)
        confidence *= (1.0 - variability_penalty)
        confidence *= math.exp(-0.05 * 1.0)   # 1h horizon decay
        confidence = max(0.30, min(0.98, confidence))

        reading = CarbonReading(
            node_id=node_id,
            grid_region_code=region_code,
            marginal_ci_gco2_kwh=round(marginal_ci, 2),
            average_ci_gco2_kwh=round(average_ci, 2),
            renewable_fraction=round(renewable_fraction, 4),
            forecast_ci_1h=round(forecast_ci, 2),
            forecast_confidence=round(confidence, 4),
            sim_hour=sim_hour,
            sim_minute=sim_minute,
        )
        self._latest_readings[node_id] = reading
        return reading

    def get_all_readings(self, sim_hour: int, sim_minute: int) -> Dict[str, CarbonReading]:
        return {
            nid: self.get_reading(nid, sim_hour, sim_minute)
            for nid in self._node_region_map
        }

    def get_latest_reading(self, node_id: str) -> Optional[CarbonReading]:
        return self._latest_readings.get(node_id)

    def get_latest_all(self) -> Dict[str, CarbonReading]:
        return dict(self._latest_readings)

    def set_latest_reading(self, node_id: str, reading: CarbonReading) -> None:
        if node_id not in self._node_region_map:
            raise KeyError(f"Node '{node_id}' not registered")
        self._latest_readings[node_id] = reading

    @property
    def registered_node_ids(self) -> set:
        return set(self._node_region_map.keys())

    @property
    def node_region_map(self) -> Dict[str, str]:
        return dict(self._node_region_map)

    @staticmethod
    def _gaussian_peak(t: float, centre: float, width: float) -> float:
        return math.exp(-0.5 * ((t - centre) / width) ** 2)

    @staticmethod
    def _renewable_displacement_factor(renewable_fraction: float) -> float:
        return max(0.10, 1.0 - (renewable_fraction ** 1.4))
