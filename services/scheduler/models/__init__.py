"""
Model registry — import all ORM models to populate Base.metadata.

Import order: Node first (FK target), then all dependent tables.
"""

from services.scheduler.models.node import Node, NodeType, PowerState
from services.scheduler.models.task import Task, LatencyClass, TaskStatus
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.energy_metric import EnergyMetric
from services.scheduler.models.scheduling_decision import SchedulingDecision, SchedulerMode
from services.scheduler.models.sla_violation import SLAViolation, ViolationType, ViolationSeverity
from services.scheduler.models.congestion_event import CongestionEvent, CongestionEventType
from services.scheduler.models.optimization_output import OptimizationOutput

__all__ = [
    "Node", "NodeType", "PowerState",
    "Task", "LatencyClass", "TaskStatus",
    "CarbonMetric",
    "EnergyMetric",
    "SchedulingDecision", "SchedulerMode",
    "SLAViolation", "ViolationType", "ViolationSeverity",
    "CongestionEvent", "CongestionEventType",
    "OptimizationOutput",
]
