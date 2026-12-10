import math
from typing import List, Optional, Tuple, Dict, Any
from .models import IncidentState, VehicleState, DispatchDecision, QuadrantState
from .generator import get_quadrant

def calculate_distance(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.sqrt((x1 - x2) ** 2 + (y1 - y2) ** 2)

class BaseDispatcher:
    def assign(
        self,
        incident: IncidentState,
        vehicles: List[VehicleState],
        quadrants: Dict[int, QuadrantState],
        step: int,
        forced_vehicle_id: Optional[str] = None
    ) -> Optional[DispatchDecision]:
        raise NotImplementedError

class GreedyDispatcher(BaseDispatcher):
    def assign(
        self,
        incident: IncidentState,
        vehicles: List[VehicleState],
        quadrants: Dict[int, QuadrantState],
        step: int,
        forced_vehicle_id: Optional[str] = None
    ) -> Optional[DispatchDecision]:
        best_vehicle = None
        min_dist = float('inf')
        
        # Filter matching agency vehicles
        eligible_v = [v for v in vehicles if v.agency == incident.agency or incident.agency == "multi"]
        
        for v in eligible_v:
            if incident.priority == 3:
                if v.occupied_slots > 0 or len(v.patients) > 0:
                    continue
            else:
                if v.occupied_slots >= v.capacity:
                    continue
            
            dist = calculate_distance(v.x, v.y, incident.x, incident.y)
            if forced_vehicle_id and v.id == forced_vehicle_id:
                best_vehicle = v
                min_dist = dist
                break
            if dist < min_dist:
                min_dist = dist
                best_vehicle = v
                
        if not best_vehicle:
            return None
            
        explanation = (
            f"Greedy baseline assigned {best_vehicle.name} purely because it was the closest available vehicle "
            f"(distance: {min_dist:.2f} units), ignoring coverage risk and agency capacity rules."
        )
        
        return DispatchDecision(
            step=step,
            incident_id=incident.id,
            agency=incident.agency,
            priority=incident.priority,
            vehicle_id=best_vehicle.id,
            vehicle_name=best_vehicle.name,
            distance=round(min_dist, 2),
            score=round(min_dist, 2),
            explanation=explanation,
            score_breakdown={
                "distance": round(min_dist, 2),
                "priority_cost": 0.0,
                "coverage_penalty": 0.0,
                "capacity_bonus": 0.0
            },
            coverage_override=False
        )

class SATHIDispatcher(BaseDispatcher):
    """
    SATHI Multi-Domain Intelligence Engine v4.0:
    Handles Medical, Fire & Rescue, Police Tactical, and Multi-Agency Disaster Incidents.
    """
    def _is_vehicle_eligible(self, v: VehicleState, incident: IncidentState, eligible_vehicles: List[VehicleState], allow_non_swat: bool = False) -> bool:
        if incident.agency == "fire":
            return v.water_level >= 20.0 and v.occupied_slots < v.capacity
        if incident.agency == "police":
            if not allow_non_swat and incident.threat_level == 3 and v.unit_type != "swat":
                swat_avail = any(
                    alt.unit_type == "swat" and alt.status in ("idle", "rebalancing") and alt.occupied_slots == 0
                    for alt in eligible_vehicles
                )
                if swat_avail:
                    return False
            if incident.priority == 3:
                return v.occupied_slots == 0 and len(v.patients) == 0
            return v.occupied_slots < v.capacity and not any(p.priority == 3 for p in v.patients)
        # Medical
        if incident.priority == 3:
            return v.occupied_slots == 0 and len(v.patients) == 0
        return v.occupied_slots < v.capacity and not any(p.priority == 3 for p in v.patients)

    def _score_vehicle(self, v: VehicleState, incident: IncidentState, quad_idle_counts: Dict[int, int]) -> Tuple[float, float, Dict[str, float], bool]:
        v_quad = v.current_quadrant
        idle_in_quad = quad_idle_counts.get(v_quad, 0)
        dist = calculate_distance(v.x, v.y, incident.x, incident.y)
        dist_cost = dist * 1.0
        p_weight = incident.priority_weight
        priority_cost = (10.0 - p_weight) * 0.5

        coverage_penalty = 0.0
        cov_override = False
        if (v.status in ("idle", "rebalancing")) and (v.occupied_slots == 0):
            if idle_in_quad == 1:
                coverage_penalty = 1500.0
                if incident.priority == 3:
                    cov_override = True
            elif idle_in_quad == 2:
                coverage_penalty = 200.0

        capacity_bonus = 25.0 if (v.occupied_slots == 1 and incident.priority in (1, 2)) else 0.0
        score = dist_cost + priority_cost + coverage_penalty - capacity_bonus
        breakdown = {
            "distance_cost": round(dist_cost, 2),
            "priority_cost": round(priority_cost, 2),
            "coverage_penalty": round(coverage_penalty, 2),
            "capacity_bonus": round(capacity_bonus, 2),
            "total_score": round(score, 2)
        }
        return score, dist, breakdown, cov_override

    def assign(
        self,
        incident: IncidentState,
        vehicles: List[VehicleState],
        quadrants: Dict[int, QuadrantState],
        step: int,
        forced_vehicle_id: Optional[str] = None
    ) -> Optional[DispatchDecision]:
        
        eligible_vehicles = [
            v for v in vehicles 
            if (v.agency == incident.agency or incident.agency == "multi") and v.status != "refilling"
        ]
        
        if not eligible_vehicles:
            return None

        # Calculate quadrant idle counts for this agency
        quad_idle_counts = {1: 0, 2: 0, 3: 0, 4: 0}
        for v in eligible_vehicles:
            if (v.status in ("idle", "rebalancing")) and v.occupied_slots == 0:
                quad_idle_counts[v.current_quadrant] += 1

        if forced_vehicle_id:
            forced_v = next((v for v in eligible_vehicles if v.id == forced_vehicle_id), None)
            if forced_v and self._is_vehicle_eligible(forced_v, incident, eligible_vehicles, allow_non_swat=True):
                score, dist, breakdown, cov_override = self._score_vehicle(forced_v, incident, quad_idle_counts)
                is_last = (forced_v.status in ("idle", "rebalancing")) and (forced_v.occupied_slots == 0) and (quad_idle_counts.get(forced_v.current_quadrant, 0) == 1)
                return DispatchDecision(
                    step=step,
                    incident_id=incident.id,
                    agency=incident.agency,
                    priority=incident.priority,
                    vehicle_id=forced_v.id,
                    vehicle_name=forced_v.name,
                    distance=round(dist, 2),
                    score=round(score, 2),
                    explanation=(
                        f"What-If Override assigned {forced_v.name} to {incident.id} (P{incident.priority}):\n"
                        f"• Manual override distance: {dist:.1f} units"
                    ),
                    score_breakdown=breakdown,
                    coverage_override=cov_override or is_last
                )

        best_vehicle = None
        min_score = float('inf')
        best_breakdown = {}
        best_dist = 0.0
        coverage_override_triggered = False
        skipped_due_to_coverage = False

        for v in eligible_vehicles:
            if not self._is_vehicle_eligible(v, incident, eligible_vehicles):
                continue

            v_quad = v.current_quadrant
            idle_in_quad = quad_idle_counts.get(v_quad, 0)
            is_last_vehicle = (v.status in ("idle", "rebalancing")) and (v.occupied_slots == 0) and (idle_in_quad == 1)

            # Last Vehicle Protection Rule
            if is_last_vehicle and incident.priority < 3:
                has_alternative = any(
                    alt_v.id != v.id and (
                        alt_v.occupied_slots > 0 or 
                        quad_idle_counts.get(alt_v.current_quadrant, 0) > 1
                    )
                    for alt_v in eligible_vehicles
                )
                if has_alternative:
                    skipped_due_to_coverage = True
                    continue

            score, dist, breakdown, cov_override = self._score_vehicle(v, incident, quad_idle_counts)
            
            if score < min_score:
                min_score = score
                best_vehicle = v
                best_dist = dist
                best_breakdown = breakdown
                coverage_override_triggered = cov_override

        if not best_vehicle:
            return None

        reasons = []
        if incident.agency == "fire":
            reasons.append(f"Water tank capacity at {best_vehicle.water_level:.0f}%")
            if incident.fire_severity == 3:
                reasons.append("Matched heavy fire suppression unit")
        elif incident.agency == "police":
            if incident.threat_level == 3:
                reasons.append("🚨 SWAT Tactical Unit deployed for high-threat emergency")
        
        if coverage_override_triggered and incident.priority == 3:
            reasons.append("🚨 Coverage sacrificed for critical emergency (P3/F3/T3)")
        elif skipped_due_to_coverage:
            reasons.append(f"🔒 Preserved minimum coverage in Quadrant Q{best_vehicle.current_quadrant}")
        else:
            reasons.append(f"Response distance: {best_dist:.1f} units")

        explanation = (
            f"SATHI assigned {best_vehicle.name} to {incident.id} (P{incident.priority}):\n"
            + "\n".join(f"• {r}" for r in reasons)
        )

        return DispatchDecision(
            step=step,
            incident_id=incident.id,
            agency=incident.agency,
            priority=incident.priority,
            vehicle_id=best_vehicle.id,
            vehicle_name=best_vehicle.name,
            distance=round(best_dist, 2),
            score=round(min_score, 2),
            explanation=explanation,
            score_breakdown=best_breakdown,
            coverage_override=coverage_override_triggered
        )
