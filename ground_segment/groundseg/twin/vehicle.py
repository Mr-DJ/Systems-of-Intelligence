"""Vehicle model for the local twin, built from StageSpec-shaped dicts (design_parametric_vehicle) or a
blueprint as returned by /v1/company/telemetry (parsed defensively; unknown shapes raise clearly)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ..astro.constants import G0, PROPELLANTS


@dataclass
class Stage:
    name: str
    propellant: str
    propellant_mass_t: float
    engine_count: int
    thrust_per_engine_kn: float
    nozzle_expansion_ratio: float = 22.0
    reusable: bool = False
    dry_mass_t: float = 0.0          # 0 -> physical dry-mass floor
    vacuum_built: bool = False

    @property
    def isp_base(self) -> float:
        return PROPELLANTS[self.propellant][0]

    @property
    def vacuum_only(self) -> bool:
        return PROPELLANTS[self.propellant][4]

    @property
    def isp_vac(self) -> float:
        eps_norm = min(1.0, max(0.0, math.log(self.nozzle_expansion_ratio / 8.0) / math.log(15.0)))
        return self.isp_base * (0.91 + 0.13 * eps_norm)

    @property
    def total_thrust_kn(self) -> float:
        return self.engine_count * self.thrust_per_engine_kn

    def dry_floor_t(self) -> float:
        tmf = PROPELLANTS[self.propellant][1]
        F = self.total_thrust_kn
        if self.propellant == "lh2_ntp":
            m_eng = 3.2 + F / 95.0
        elif self.propellant == "xenon_hall":
            m_eng = 0.8 + 0.45 * F
        else:
            m_eng = max(F / 1150.0, 0.08 * self.engine_count)
        m_reuse = min(4.5, 0.6 + 0.012 * self.propellant_mass_t) if self.reusable else 0.0
        return max(0.6, self.propellant_mass_t * tmf * (0.82 if self.vacuum_built else 1.0) + m_eng
                   + 0.004 * (self.nozzle_expansion_ratio - 8) + m_reuse + 0.45)

    @property
    def dry_t(self) -> float:
        return self.dry_mass_t if self.dry_mass_t and self.dry_mass_t > 0 else self.dry_floor_t()

    def eta_p(self, p_amb: float) -> float:
        loss = min(0.72, max(0.0, (p_amb / 101325.0) * (0.045 + 0.0072 * self.nozzle_expansion_ratio)))
        return max(0.20, 1.0 - loss)


@dataclass
class Fairing:
    diameter_m: float = 4.0
    length_m: float = 8.0
    mass_t: float = 1.5
    max_q_pa: float = 52000.0


@dataclass
class Heatshield:
    diameter_m: float = 0.0
    ablator_mass_t: float = 0.0
    lift_to_drag: float = 0.0
    has_chutes: bool = False


@dataclass
class Vehicle:
    name: str
    stages: list[Stage]
    fairing: Fairing | None = None
    heatshield: Heatshield | None = None
    extra_dry_t: float = 0.0   # frame/modules mass carried on the top stage
    meta: dict = field(default_factory=dict)

    def dv_budget_ms(self, payload_t: float = 0.0) -> list[float]:
        """IDEAL vacuum dv per stage (rocket equation): an upper bound with no gravity/drag/steering losses.
        Not a go/no-go for orbit; use the RK4 twin or the flight stand for that."""
        out = []
        for i, s in enumerate(self.stages):
            above = sum(x.dry_t + x.propellant_mass_t for x in self.stages[i + 1:]) + self.extra_dry_t + payload_t
            if self.fairing:
                above += self.fairing.mass_t
            m0 = s.dry_t + s.propellant_mass_t + above
            mf = s.dry_t + above
            out.append(s.isp_vac * G0 * math.log(m0 / mf))
        return out

    @staticmethod
    def from_specs(name: str, stages: list[dict], fairing: dict | None = None, heatshield: dict | None = None,
                   extra_dry_t: float = 0.0) -> "Vehicle":
        st = [Stage(name=s.get("name", f"S{i+1}"), propellant=s["propellant"],
                    propellant_mass_t=float(s["propellant_mass_t"]), engine_count=int(s["engine_count"]),
                    thrust_per_engine_kn=float(s["thrust_per_engine_kn"]),
                    nozzle_expansion_ratio=float(s.get("nozzle_expansion_ratio", 22.0)),
                    reusable=bool(s.get("reusable", False)), dry_mass_t=float(s.get("dry_mass_t") or 0.0))
              for i, s in enumerate(stages)]
        fr = Fairing(**{k: v for k, v in (fairing or {}).items() if k in Fairing.__dataclass_fields__}) if fairing else None
        hs = Heatshield(**{k: v for k, v in (heatshield or {}).items() if k in Heatshield.__dataclass_fields__}) if heatshield else None
        return Vehicle(name, st, fr, hs, extra_dry_t)

    @staticmethod
    def from_blueprint(bp: dict[str, Any]) -> "Vehicle":
        """Parse a blueprint record from /v1/company/telemetry. Field names are matched loosely because the
        compact snapshot schema is not documented in the ICD; anything unparseable raises ValueError."""
        stages = bp.get("stages") or bp.get("stage_specs") or (bp.get("design") or {}).get("stages")
        if not stages:
            raise ValueError(f"blueprint {bp.get('id') or bp.get('name')} has no stage list; keys={sorted(bp)}")
        norm_stages = []
        for i, s in enumerate(stages):
            norm_stages.append({
                "name": s.get("name", f"S{i+1}"),
                "propellant": s.get("propellant") or s.get("propellant_type"),
                "propellant_mass_t": s.get("propellant_mass_t") or s.get("propellant_capacity_t") or s.get("fuel_t"),
                "engine_count": s.get("engine_count") or s.get("engines") or 1,
                "thrust_per_engine_kn": s.get("thrust_per_engine_kn") or s.get("thrust_kn"),
                "nozzle_expansion_ratio": s.get("nozzle_expansion_ratio") or s.get("nozzle_eps") or 22.0,
                "reusable": s.get("reusable", False),
                "dry_mass_t": s.get("dry_mass_t") or 0.0,
            })
        for s in norm_stages:
            if not s["propellant"] or s["propellant_mass_t"] is None or s["thrust_per_engine_kn"] is None:
                raise ValueError(f"blueprint stage {s['name']} lacks propellant, propellant mass or thrust: {s}")
        return Vehicle.from_specs(bp.get("name") or bp.get("id") or "blueprint", norm_stages,
                                  bp.get("fairing"), bp.get("heatshield"),
                                  float(bp.get("extra_dry_t") or bp.get("payload_dry_t") or 0.0))


# Our Starter Lifter Mk-I (bp_starter_lifter_mk1, from the live catalog): methalox S1, hydrolox S2, no RP-1.
# Fairing mass is not in the catalog; 1.7 t is an estimate.
REFERENCE_LIFTER = Vehicle.from_specs(
    "starter-lifter-mk1",
    [
        {"name": "S1", "propellant": "methalox", "propellant_mass_t": 410.0, "engine_count": 9,
         "thrust_per_engine_kn": 890.0, "nozzle_expansion_ratio": 16.0},
        {"name": "S2", "propellant": "hydrolox", "propellant_mass_t": 110.0, "engine_count": 2,
         "thrust_per_engine_kn": 580.0, "nozzle_expansion_ratio": 78.0},
    ],
    fairing={"diameter_m": 4.8, "length_m": 12.5, "mass_t": 1.7},
)
