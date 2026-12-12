"""Constants from /docs/physics (v18.4). Units noted per constant."""
import math

SIM_HOURS_PER_TICK = 8.64
SEC_PER_TICK = 31_104.0
AU_KM = 149_597_870.7
LIGHT_SPEED_KMS = 299_792.458
G0 = 9.80665
EARTH_ROT_DEG_PER_TICK = 129.6
EARTH_ROT_SURFACE_MS = 465.1  # * cos(lat)

MU_KM3 = {  # km^3/s^2
    "sun": 1.32712440018e11,
    "earth": 398_600.4418,
    "moon": 4_904.8695,
    "mars": 42_828.37,
    "jupiter": 126_686_534.0,
}

# Planetary table: g0 m/s2, R km, rot_vel m/s (earth: 465.1 cos(lat)), temp0 K, rho0, H m, atm_top km,
# k_SG, parking_alt km, min_safe_peri km, v_circ m/s
BODIES = {
    "earth":            dict(g0=9.80665, R_km=6371.0, rot=None,  temp0=288, rho0=1.225, H=8400,  atm_top_km=110, k_sg=1.7415e-4, park_km=220, min_peri_km=145.0, v_circ=7772.5, gamma_R=401.8, jet=(11500, 4200, 26.0)),
    "moon":             dict(g0=1.625,   R_km=1737.4, rot=4.62,  temp0=210, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=100, min_peri_km=45.0,  v_circ=1634.0),
    "mars":             dict(g0=3.721,   R_km=3389.5, rot=241.2, temp0=215, rho0=0.020, H=11100, atm_top_km=115, k_sg=1.90e-4,   park_km=250, min_peri_km=150.0, v_circ=3430.0, gamma_R=250.0, jet=(9000, 4500, 14.0)),
    "venus":            dict(g0=8.870,   R_km=6051.8, rot=1.81,  temp0=310, rho0=1.100, H=14500, atm_top_km=180, k_sg=1.90e-4,   park_km=300, min_peri_km=215.0, v_circ=7152.0, gamma_R=250.0, jet=(18000, 6000, 38.0)),
    "mercury":          dict(g0=3.700,   R_km=2439.7, rot=3.03,  temp0=340, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=150, min_peri_km=67.5,  v_circ=2917.0),
    "belt_ceres":       dict(g0=0.284,   R_km=469.7,  rot=92.6,  temp0=130, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=50,  min_peri_km=22.5,  v_circ=347.0),
    "belt_psyche":      dict(g0=0.124,   R_km=111.0,  rot=46.2,  temp0=130, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=25,  min_peri_km=11.25, v_circ=106.0),
    "jupiter_io":       dict(g0=1.796,   R_km=1821.6, rot=75.3,  temp0=110, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=100, min_peri_km=45.0,  v_circ=1761.0),
    "jupiter_europa":   dict(g0=1.315,   R_km=1560.8, rot=32.0,  temp0=102, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=100, min_peri_km=45.0,  v_circ=1389.0),
    "jupiter_ganymede": dict(g0=1.428,   R_km=2634.1, rot=26.8,  temp0=110, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=120, min_peri_km=54.0,  v_circ=1895.0),
    "jupiter_callisto": dict(g0=1.235,   R_km=2410.3, rot=10.5,  temp0=108, rho0=0.0,   H=0,     atm_top_km=0,   k_sg=0.0,       park_km=120, min_peri_km=54.0,  v_circ=1684.0),
}


def body_mu_m3(body: str) -> float:
    """mu in m^3/s^2. Falls back to g0*R^2 for bodies without a tabulated mu."""
    if body in MU_KM3:
        return MU_KM3[body] * 1e9
    b = BODIES[body]
    return b["g0"] * (b["R_km"] * 1000.0) ** 2


PROPELLANTS = {
    #            Isp_vac, tank_mass_frac, lox_frac, fuel commodity, vacuum_only
    "kerolox":    (342.0, 0.042, 0.720, "rp1", False),
    "methalox":   (378.0, 0.048, 0.780, "lch4", False),
    "hydrolox":   (455.0, 0.075, 0.857, "lh2", False),
    "lh2_ntp":    (880.0, 0.115, 0.000, "lh2", True),
    "xenon_hall": (2900.0, 0.110, 0.000, "xenon", True),
}

EARTH_SHELLS = {  # node: (alt_km, a_km, inc_deg)
    "leo_equatorial": (400, 6778, 2.5),
    "leo_return": (400, 6778, 51.64),
    "leo_freeflyer": (560, 6938, 28.5),
    "sso_polar": (620, 6998, 97.6),
    "meo_ring": (20200, 26578, 55.0),
    "geo_ring": (35786, 42164, 0.2),
}

DEG = math.pi / 180.0
