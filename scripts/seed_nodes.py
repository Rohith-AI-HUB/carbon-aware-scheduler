"""
scripts/seed_nodes.py

Seeds the database with all 8 heterogeneous nodes used in the simulation:
  - 5 Edge nodes (varying CPU, power, latency, renewable fraction)
  - 3 Cloud nodes (high CPU, high power, geo-distributed carbon profiles)

Run once before starting the simulation:
  python -m scripts.seed_nodes

Node hardware profiles are based on realistic reference data:
  - Edge nodes: Raspberry Pi 4 class → Intel NUC class → ARM server class
  - Cloud nodes: Simulated AWS c5.4xlarge, Google Cloud n2-standard-16, Azure D16s_v3
"""

import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.scheduler.db.session import AsyncSessionLocal, init_db
from services.scheduler.models.node import Node, NodeType, PowerState


# ---------------------------------------------------------------------------
# Node definitions
# ---------------------------------------------------------------------------

EDGE_NODES = [
    Node(
        id="edge-node-01",
        display_name="Edge Node 01 — IoT Gateway (RPi4-class)",
        node_type=NodeType.EDGE,
        region="edge-site-london",
        # PATCH: Float CPU (millicores support)
        cpu_capacity=4.0,
        memory_capacity_gb=4.0,
        max_queue_depth=30,
        # Low-power ARM: idle ~5W, max ~15W
        p_idle_watts=5.0,
        p_max_watts=15.0,
        wake_up_energy_joules=100.0,
        # Directly at edge site: very low latency
        base_latency_ms=3.0,
        latency_jitter_ms=1.0,
        bandwidth_gbps=0.1,
        # Solar-assisted edge site
        renewable_fraction_baseline=0.60,
        grid_region_code="EDGE-LOCAL-SOLAR",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=15,
    ),
    Node(
        id="edge-node-02",
        display_name="Edge Node 02 — Regional Edge (Intel NUC-class)",
        node_type=NodeType.EDGE,
        region="edge-site-manchester",
        cpu_capacity=8.0,
        memory_capacity_gb=16.0,
        max_queue_depth=50,
        # x86 NUC: idle ~20W, max ~65W
        p_idle_watts=20.0,
        p_max_watts=65.0,
        wake_up_energy_joules=250.0,
        base_latency_ms=8.0,
        latency_jitter_ms=2.0,
        bandwidth_gbps=1.0,
        renewable_fraction_baseline=0.40,
        grid_region_code="GB-NATIONAL",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=12,
    ),
    Node(
        id="edge-node-03",
        display_name="Edge Node 03 — Telecom Edge (ARM Server)",
        node_type=NodeType.EDGE,
        region="edge-site-berlin",
        cpu_capacity=16.0,
        memory_capacity_gb=32.0,
        max_queue_depth=80,
        # ARM server: idle ~35W, max ~120W
        p_idle_watts=35.0,
        p_max_watts=120.0,
        wake_up_energy_joules=400.0,
        base_latency_ms=12.0,
        latency_jitter_ms=3.0,
        bandwidth_gbps=1.0,
        # Germany grid: high wind at night, gas-heavy in morning
        renewable_fraction_baseline=0.45,
        grid_region_code="DE-TENNET",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=10,
    ),
    Node(
        id="edge-node-04",
        display_name="Edge Node 04 — Campus Edge (x86 Workstation)",
        node_type=NodeType.EDGE,
        region="edge-site-paris",
        cpu_capacity=12.0,
        memory_capacity_gb=24.0,
        max_queue_depth=60,
        # Workstation class: idle ~45W, max ~150W
        p_idle_watts=45.0,
        p_max_watts=150.0,
        wake_up_energy_joules=350.0,
        base_latency_ms=15.0,
        latency_jitter_ms=4.0,
        bandwidth_gbps=1.0,
        # France grid: very high nuclear fraction (low carbon)
        renewable_fraction_baseline=0.75,
        grid_region_code="FR-RTE",
        power_state=PowerState.SLEEPING,   # Starts sleeping; wakes on demand
        idle_sleep_threshold_ticks=10,
    ),
    Node(
        id="edge-node-05",
        display_name="Edge Node 05 — Factory Edge (Ruggedised x86)",
        node_type=NodeType.EDGE,
        region="edge-site-amsterdam",
        cpu_capacity=8.0,
        memory_capacity_gb=16.0,
        max_queue_depth=40,
        # Industrial PC: idle ~30W, max ~90W
        p_idle_watts=30.0,
        p_max_watts=90.0,
        wake_up_energy_joules=200.0,
        base_latency_ms=10.0,
        latency_jitter_ms=2.0,
        bandwidth_gbps=0.5,
        # Netherlands: high wind fraction
        renewable_fraction_baseline=0.55,
        grid_region_code="NL-TENNET",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=12,
    ),
]

CLOUD_NODES = [
    Node(
        id="cloud-node-us-east",
        display_name="Cloud Node — US East (AWS c5.4xlarge equivalent)",
        node_type=NodeType.CLOUD,
        region="us-east-1",
        cpu_capacity=16.0,
        memory_capacity_gb=32.0,
        max_queue_depth=200,
        # Datacenter server: idle ~100W, max ~350W
        p_idle_watts=100.0,
        p_max_watts=350.0,
        wake_up_energy_joules=2000.0,
        # Cloud nodes have higher latency than edge
        base_latency_ms=45.0,
        latency_jitter_ms=8.0,
        bandwidth_gbps=10.0,
        # US East grid: mix of gas, nuclear, some wind
        renewable_fraction_baseline=0.25,
        grid_region_code="US-PJM",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=20,
    ),
    Node(
        id="cloud-node-eu-west",
        display_name="Cloud Node — EU West (GCP n2-standard-16 equivalent)",
        node_type=NodeType.CLOUD,
        region="eu-west-1",
        cpu_capacity=16.0,
        memory_capacity_gb=64.0,
        max_queue_depth=200,
        p_idle_watts=95.0,
        p_max_watts=320.0,
        wake_up_energy_joules=1800.0,
        base_latency_ms=35.0,
        latency_jitter_ms=6.0,
        bandwidth_gbps=10.0,
        # Ireland grid: very high wind fraction
        renewable_fraction_baseline=0.65,
        grid_region_code="IE-EIRGRID",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=20,
    ),
    Node(
        id="cloud-node-ap-south",
        display_name="Cloud Node — AP South (Azure D16s_v3 equivalent)",
        node_type=NodeType.CLOUD,
        region="ap-south-1",
        cpu_capacity=16.0,
        memory_capacity_gb=64.0,
        max_queue_depth=200,
        p_idle_watts=110.0,
        p_max_watts=380.0,
        wake_up_energy_joules=2200.0,
        # Highest latency — geographically distant
        base_latency_ms=78.0,
        latency_jitter_ms=12.0,
        bandwidth_gbps=10.0,
        # India grid: coal-heavy, low renewables during day
        renewable_fraction_baseline=0.15,
        grid_region_code="IN-GRID",
        power_state=PowerState.ACTIVE,
        idle_sleep_threshold_ticks=20,
    ),
]


async def seed_nodes() -> None:
    """
    Inserts all node definitions into the database.
    Safe to call repeatedly: uses merge() to upsert (insert or update).
    """
    # Ensure tables exist
    await init_db()

    async with AsyncSessionLocal() as session:
        async with session.begin():
            all_nodes = EDGE_NODES + CLOUD_NODES
            for node in all_nodes:
                # merge() = INSERT if not exists, UPDATE if exists
                # This allows re-seeding without duplicate key errors
                await session.merge(node)

        await session.commit()
        print(f"Seeded {len(EDGE_NODES)} edge nodes and {len(CLOUD_NODES)} cloud nodes.")
        print("Node IDs:")
        for node in EDGE_NODES + CLOUD_NODES:
            print(f"  [{node.node_type.value:5}] {node.id:30} | "
                  f"CPU: {node.cpu_capacity:5.1f} | "
                  f"P_idle: {node.p_idle_watts:6.1f}W | "
                  f"P_max: {node.p_max_watts:6.1f}W | "
                  f"Latency: {node.base_latency_ms:5.1f}ms | "
                  f"Renewable: {node.renewable_fraction_baseline:.0%}")


if __name__ == "__main__":
    asyncio.run(seed_nodes())
