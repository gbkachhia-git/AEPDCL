"""Vectorised, electrically consistent grid physics.

Everything is computed bottom-up for a block of T time instants at once (T=1 for live ticks):

  meter demand (profile × connected load × noise × scenario) → DT secondary load (+ZIP voltage dependence, rooftop PV)
  → DT copper/iron losses → radial backward/forward sweep along the feeder (complex, R/X per segment)
  → feeder head S → PTR section load (+BESS, capacitor) → OLTC regulated 11 kV bus → substation totals.

Per-phase quantities follow P = √3·V_LL·I·pf, S = √(P²+Q²). Reported measurements add noise to V, P, Q only; S, pf and I are
DERIVED from the reported values so the relations hold exactly in the published data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..network.grid import Grid, Topology
from . import profiles as pf

SQRT3 = math.sqrt(3.0)
LT_NOM_KV = 0.415
CATS = pf.CATEGORIES


# ---------------------------------------------------------------------------------------------- modifiers
@dataclass
class Modifiers:
    """Scenario / incident effects. Every array has leading dim 1 (constant) or T (time varying)."""
    meter_mult: np.ndarray
    pf_override: np.ndarray
    q_sign: np.ndarray
    dt_floor_pct: np.ndarray
    feeder_floor_pct: np.ndarray
    dt_trip: np.ndarray
    ptr_trip: np.ndarray
    fdr_trip: np.ndarray
    grid_v_mult: np.ndarray
    oltc_blocked: np.ndarray
    cloud_mult: np.ndarray
    avail_mult: np.ndarray
    freq_offset: np.ndarray
    thermal_speedup: np.ndarray
    dt_temp_boost: np.ndarray
    ptr_temp_boost: np.ndarray
    dt_loss_mult: np.ndarray
    thd_boost: np.ndarray
    meter_comm_lost: np.ndarray | None = None

    @staticmethod
    def neutral(g: Grid) -> "Modifiers":
        return Modifiers(
            meter_mult=np.ones((1, g.M)), pf_override=np.full((1, g.M), np.nan), q_sign=np.ones((1, g.M)),
            dt_floor_pct=np.zeros((1, g.D)), feeder_floor_pct=np.zeros((1, g.F)),
            dt_trip=np.zeros((1, g.D), bool), ptr_trip=np.zeros((1, g.P), bool), fdr_trip=np.zeros((1, g.F), bool),
            grid_v_mult=np.ones((1, g.S)), oltc_blocked=np.zeros((1, g.P), bool),
            cloud_mult=np.ones((1, len(g.sol_ids))), avail_mult=np.ones((1, len(g.sol_ids))),
            freq_offset=np.zeros(1), thermal_speedup=np.ones((1, g.D)), dt_temp_boost=np.zeros((1, g.D)),
            ptr_temp_boost=np.zeros((1, g.P)), dt_loss_mult=np.ones((1, g.D)), thd_boost=np.zeros((1, g.D)),
        )

    def expand(self, T: int) -> "Modifiers":
        """Broadcast every field to leading dim T (used by history windows)."""
        out = {}
        for k, v in self.__dict__.items():
            if v is None:
                out[k] = None
            elif v.shape[0] == T:
                out[k] = v
            else:
                out[k] = np.repeat(v, T, axis=0).copy() if v.shape[0] == 1 else v
        return Modifiers(**out)


# ---------------------------------------------------------------------------------------------- state
REG_NAMES = ["m_kwh", "m_kvarh", "dt_in", "dt_kwh", "dt_exp", "dt_kvarh", "f_kwh", "f_exp", "f_kvarh", "s_kwh", "s_exp", "p_kwh",
             "y_kwh", "b_dis", "b_ch"]
DEM_NAMES = ["m", "dt", "f", "s", "p"]


@dataclass
class SimState:
    rng: np.random.Generator
    noise_c: np.ndarray
    noise_m: np.ndarray
    cloud_dev: float
    cloud_y: np.ndarray
    temp_dt: np.ndarray
    temp_ptr: np.ndarray
    tap: np.ndarray
    tap_timer: np.ndarray
    soc: np.ndarray
    bus_v: np.ndarray
    v33_dev: np.ndarray
    freq_dev: float
    reg: dict[str, np.ndarray]
    dem: dict[str, np.ndarray]
    initialised: bool = False

    def clone(self) -> "SimState":
        c = SimState(rng=self.rng, noise_c=self.noise_c.copy(), noise_m=self.noise_m.copy(), cloud_dev=self.cloud_dev,
                     cloud_y=self.cloud_y.copy(), temp_dt=self.temp_dt.copy(), temp_ptr=self.temp_ptr.copy(), tap=self.tap.copy(),
                     tap_timer=self.tap_timer.copy(), soc=self.soc.copy(), bus_v=self.bus_v.copy(), v33_dev=self.v33_dev.copy(),
                     freq_dev=self.freq_dev, reg={k: v.copy() for k, v in self.reg.items()},
                     dem={k: v.copy() for k, v in self.dem.items()}, initialised=self.initialised)
        return c

    def to_dict(self) -> dict:
        return {
            "temp_dt": self.temp_dt.tolist(), "temp_ptr": self.temp_ptr.tolist(), "tap": self.tap.tolist(), "soc": self.soc.tolist(),
            "bus_v": self.bus_v.tolist(), "reg": {k: v.tolist() for k, v in self.reg.items()},
            "noise_m": self.noise_m.tolist(), "initialised": self.initialised,
        }

    def load_dict(self, d: dict) -> None:
        def arr(x, like):
            a = np.asarray(x, dtype=float)
            return a if a.shape == like.shape else like
        self.temp_dt = arr(d.get("temp_dt", []), self.temp_dt)
        self.temp_ptr = arr(d.get("temp_ptr", []), self.temp_ptr)
        self.tap = arr(d.get("tap", []), self.tap.astype(float)).astype(int)
        self.soc = arr(d.get("soc", []), self.soc)
        self.bus_v = arr(d.get("bus_v", []), self.bus_v)
        for k, v in d.get("reg", {}).items():
            if k in self.reg and np.asarray(v).shape == self.reg[k].shape:
                self.reg[k] = np.asarray(v, dtype=float)
        self.initialised = bool(d.get("initialised", True))


@dataclass
class Result:
    t: np.ndarray
    blocks: dict[str, dict[str, np.ndarray]]
    meter_t_idx: np.ndarray
    topo: Topology
    dt_supplied: np.ndarray       # (T,D) bool
    freq: np.ndarray              # (T,)
    ambient: np.ndarray           # (T,)
    extra: dict[str, np.ndarray] = field(default_factory=dict)


def _ar1(x0: np.ndarray, rho: np.ndarray, eps: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    out = np.empty_like(eps)
    x = x0
    sq = np.sqrt(np.maximum(0.0, 1.0 - np.asarray(rho) ** 2))
    for i in range(eps.shape[0]):
        x = rho[i] * x + sq[i] * eps[i]
        out[i] = x
    return out, x


class PhysicsEngine:
    def __init__(self, grid: Grid, sim_cfg: dict, tz_offset_s: int = pf.IST_OFFSET_S):
        self.g = grid
        self.cfg = sim_cfg
        self.tz = tz_offset_s
        self.max_outer = 40          # power-flow passes (load model + one backward/forward sweep each): normal ≈ 6-8, severe scenarios ≈ 20; the cap bounds
                                     # tick time for states beyond voltage collapse (result stays bounded, `solver.converged` = False)
        self.tol = 2e-5              # max change of any DT secondary voltage (pu) between passes
        self.last_solver: dict = {}

    # ------------------------------------------------------------------ state
    def new_state(self, seed: int = 1, t0: float | None = None) -> SimState:
        g = self.g
        rng = np.random.default_rng(seed)
        B, Y = len(g.bess_ids), len(g.sol_ids)
        reg = {
            "m_kwh": rng.uniform(8e3, 1.8e5, g.M), "m_kvarh": rng.uniform(2e3, 6e4, g.M),
            "dt_kwh": rng.uniform(2e5, 2e6, g.D), "dt_in": rng.uniform(2e5, 2e6, g.D), "dt_exp": rng.uniform(0, 1e3, g.D), "dt_kvarh": rng.uniform(5e4, 5e5, g.D),
            "f_kwh": rng.uniform(1e6, 8e6, g.F), "f_exp": rng.uniform(0, 1e3, g.F), "f_kvarh": rng.uniform(3e5, 2e6, g.F),
            "s_kwh": rng.uniform(5e6, 4e7, g.S), "s_exp": rng.uniform(0, 1e3, g.S), "p_kwh": rng.uniform(2e6, 2e7, g.P),
            "y_kwh": rng.uniform(1e4, 1e6, Y), "b_dis": rng.uniform(1e4, 1e5, B), "b_ch": rng.uniform(1.1e4, 1.2e5, B),
        }
        return SimState(
            rng=rng, noise_c=np.zeros(4), noise_m=np.zeros(g.M), cloud_dev=0.0, cloud_y=np.zeros(Y),
            temp_dt=np.full(g.D, 45.0), temp_ptr=np.full(g.P, 50.0), tap=np.zeros(g.P, dtype=int), tap_timer=np.zeros(g.P),
            soc=g.bess_soc0.copy() if B else np.zeros(0), bus_v=np.full(g.P, 11.0), v33_dev=np.zeros(g.S), freq_dev=0.0,
            reg=reg, dem={k: np.zeros(n) for k, n in zip(DEM_NAMES, (g.M, g.D, g.F, g.S, g.P))},
        )

    # ------------------------------------------------------------------ sweep
    @staticmethod
    def _zip(v: np.ndarray, alpha: np.ndarray) -> np.ndarray:
        """Voltage dependence of load: P ∝ V^α above 0.8 pu; below it the load behaves as constant impedance (∝ V²), the standard
        treatment that also guarantees a power-flow solution exists for heavily stressed (e.g. back-fed) feeders."""
        vc = np.clip(v, 0.0, 2.0)
        return np.where(vc >= 0.8, vc ** alpha, (vc / 0.8) ** 2 * 0.8 ** alpha)

    @staticmethod
    def _sweep(topo: Topology, Sn: np.ndarray, Vhead: np.ndarray, F: int, iters: int = 3, V0: np.ndarray | None = None,
               omega: np.ndarray | None = None):
        """Backward/forward sweep. `omega` (T,) = optional under-relaxation of the voltage update; node voltages are clipped to a
        physically meaningful range (≥ 20 % and ≤ 130 % of the feeder-head voltage) as a numerical guard."""
        T, D = Sn.shape
        order, par, src = topo.order, topo.par, topo.src
        z = topo.seg_r + 1j * topo.seg_x
        vfloor = 0.2 * 11.0 / SQRT3
        if V0 is None:
            V = np.empty((T, D), dtype=complex)
            V[:] = Vhead[:, src]
        else:
            V = V0.copy()
        Sd = Sn.copy()
        Sh = np.zeros((T, F), dtype=complex)
        Sl = np.zeros((T, D), dtype=complex)
        rev = order[::-1]
        for _ in range(iters):
            Sd = Sn.copy()
            Sh = np.zeros((T, F), dtype=complex)
            for d in rev:
                Vd = V[:, d]
                Id = np.conj(Sd[:, d] / (3.0 * np.where(np.abs(Vd) < vfloor, vfloor, Vd)))
                sl = 3.0 * (Id.real ** 2 + Id.imag ** 2) * z[d] / 1000.0
                Sl[:, d] = sl
                p = par[d]
                if p >= 0:
                    Sd[:, p] += Sd[:, d] + sl
                else:
                    Sh[:, src[d]] += Sd[:, d] + sl
            for d in order:
                p = par[d]
                Vp = V[:, p] if p >= 0 else Vhead[:, src[d]]
                Vd = V[:, d]
                Id = np.conj(Sd[:, d] / (3.0 * np.where(np.abs(Vd) < vfloor, vfloor, Vd)))
                Vn = Vp - z[d] * Id / 1000.0
                mag = np.abs(Vn)
                vh = np.abs(Vhead[:, src[d]])
                Vn = np.where(mag > 1.3 * vh, Vn * (1.3 * vh / np.maximum(mag, 1e-9)), Vn)
                Vn = np.where(mag < vfloor, vfloor, Vn)
                if omega is not None:
                    Vn = Vd + omega * (Vn - Vd)
                    Vn = np.where(np.abs(Vn) < vfloor, vfloor, Vn)      # a relaxed blend must not cancel to ~0
                V[:, d] = Vn
        return V, Sd, Sh, Sl

    # ------------------------------------------------------------------ main
    def compute(self, t, state: SimState, topo: Topology, mods: Modifiers, dt_s, *, commit: bool = True,
                meter_t_idx: np.ndarray | None = None, warm: bool = False, sim_cfg: dict | None = None) -> Result:
        g = self.g
        cfg = sim_cfg or self.cfg
        if not commit:
            state = state.clone()
        t = np.atleast_1d(np.asarray(t, dtype=np.float64))
        T = len(t)
        dt_s = np.broadcast_to(np.asarray(dt_s, dtype=np.float64), (T,)).copy()
        dt_h = dt_s / 3600.0
        M, D, F, P, S = g.M, g.D, g.F, g.P, g.S
        Y, B = len(g.sol_ids), len(g.bess_ids)
        rng = state.rng
        nl = float(cfg.get("noise_level", 1.0))
        if meter_t_idx is None:
            meter_t_idx = np.arange(T)
        meter_t_idx = np.asarray(meter_t_idx, dtype=int)

        h, dow, doy, days = pf.local_time_fields(t, self.tz)
        wk = dow >= 5
        sidx = pf.season_index(doy)
        amb = 27.0 + 8.0 * sidx + 6.0 * np.sin(2 * np.pi * (h - 9.5) / 24.0)
        sp = np.ones(T)
        for dstr, mult in (cfg.get("special_days") or {}).items():
            try:
                sp[days == int(np.datetime64(dstr, "D").astype(np.int64))] = float(mult)
            except Exception:
                pass

        # ---------------- meter demand
        prof = np.empty((T, M))
        for c in range(4):
            idx = g.cat_members[c]
            if len(idx) == 0:
                continue
            hh = np.mod(h[:, None] + g.m_offset_h[idx][None, :], 24.0)
            prof[:, idx] = pf.category_profile(CATS[c], hh, wk[:, None], sidx[:, None], doy[:, None],
                                               shift_idx=g.m_shift[idx][None, :], group_idx=g.m_group[idx][None, :])
        rho_c = np.exp(-dt_s / 900.0)
        rho_m = np.exp(-dt_s / 300.0)
        nc, state.noise_c = _ar1(state.noise_c, rho_c, rng.standard_normal((T, 4)))
        nm, state.noise_m = _ar1(state.noise_m, rho_m, rng.standard_normal((T, M)))
        factor = np.clip(1.0 + nl * (0.035 * nc[:, g.m_cat] + 0.05 * nm), 0.5, 1.7)
        Pphys = g.m_kw[None, :] * g.m_cf[None, :] * prof * factor * sp[:, None] * mods.meter_mult
        pf_m = np.clip(g.m_pf[None, :] - 0.05 * (1.0 - np.clip(prof, 0, 1)), 0.6, 0.995)
        pf_m = np.where(np.isnan(mods.pf_override), pf_m, np.clip(mods.pf_override, 0.3, 1.0))
        Qphys = Pphys * np.sqrt(1.0 - pf_m ** 2) / pf_m * mods.q_sign

        def agg(X):
            out = np.add.reduceat(X, g.m_starts, axis=1)
            if (g.m_counts == 0).any():
                out[:, g.m_counts == 0] = 0.0
            return out

        P_dt0, Q_dt0 = agg(Pphys), agg(Qphys)
        # ---------------- scenario load floors (overload scenarios): scale meters proportionally
        S0 = np.hypot(P_dt0, Q_dt0)
        fac = np.ones((T, D))
        if np.any(mods.dt_floor_pct > 0):
            need = mods.dt_floor_pct / 100.0 * g.dt_rating[None, :]
            fac = np.maximum(fac, np.where((mods.dt_floor_pct > 0) & (S0 > 1.0), need / np.maximum(S0, 1.0), 1.0))
        if np.any(mods.feeder_floor_pct > 0):
            need_f = mods.feeder_floor_pct / 100.0 * g.fdr_rated_a[None, :] * SQRT3 * 11.0
            base_f = (S0 * fac * 1.03) @ g.H_dtf
            ff = np.where(mods.feeder_floor_pct > 0, np.maximum(1.0, need_f / np.maximum(base_f, 1.0)), 1.0)
            fac = fac * ff[:, g.dt_feeder]
        if np.any(fac != 1.0):
            fm = fac[:, g.m_dt]
            Pphys, Qphys = Pphys * fm, Qphys * fm
            P_dt0, Q_dt0 = P_dt0 * fac, Q_dt0 * fac

        # ---------------- supply mask (topology energisation ∧ not tripped)
        fdr_ok = ~(np.broadcast_to(mods.fdr_trip, (T, F)) | np.broadcast_to(mods.ptr_trip, (T, P))[:, g.fdr_ptr])
        dt_mask = topo.energized[None, :] & fdr_ok[:, topo.src] & ~np.broadcast_to(mods.dt_trip, (T, D))
        mk = dt_mask.astype(float)

        # ---------------- solar
        decl = np.radians(23.45) * np.sin(2 * np.pi * (284.0 + doy) / 365.0)
        if Y:
            phi = np.radians(g.sol_lat)[None, :]
            st = h[:, None] + (g.sol_lon[None, :] - 82.5) / 15.0
            om = np.radians(15.0 * (st - 12.0))
            sin_a = np.sin(phi) * np.sin(decl)[:, None] + np.cos(phi) * np.cos(decl)[:, None] * np.cos(om)
            g_clear = 1050.0 * np.maximum(sin_a, 0.0) ** 1.15
            monsoon = np.exp(-0.5 * ((doy - 215.0) / 35.0) ** 2)
            dev, state.cloud_dev = _ar1(np.float64(state.cloud_dev), np.exp(-dt_s / 1800.0), rng.standard_normal(T))
            devy, state.cloud_y = _ar1(state.cloud_y, np.exp(-dt_s / 600.0)[:, None] * np.ones((T, Y)), rng.standard_normal((T, Y)))
            kcl = np.clip(0.90 - 0.32 * monsoon[:, None] + 0.10 * dev[:, None] + 0.05 * devy, 0.05, 1.0) * mods.cloud_mult
            irr = g_clear * np.clip(kcl, 0.0, 1.0)
            avail = np.clip(mods.avail_mult, 0.0, 1.0) * np.ones((T, Y))
            tmod = amb[:, None] + 0.0275 * irr
            P_sol = np.maximum(g.sol_rated[None, :] * (irr / 1000.0) * (1.0 + g.sol_gamma[None, :] * (tmod - 25.0))
                               * g.sol_derate[None, :] * g.sol_eff[None, :] * avail, 0.0)
            P_sol = np.where(irr > 5.0, P_sol, 0.0)
            P_roof = P_sol[:, g.sol_roof] @ g.H_sd_roof[g.sol_roof] if g.sol_roof.any() else np.zeros((T, D))
            P_grnd = P_sol[:, ~g.sol_roof] @ g.H_sd_ground[~g.sol_roof] if (~g.sol_roof).any() else np.zeros((T, D))
        else:
            irr = tmod = avail = P_sol = np.zeros((T, 0))
            P_roof = P_grnd = np.zeros((T, D))

        # ---------------- BESS dispatch (sequential, SoC state)
        if B:
            P_bess = np.zeros((T, B))
            soc = state.soc.copy()
            soc_hist = np.zeros((T, B))
            eta = math.sqrt(0.9)
            for i in range(T):
                hh = h[i]
                tgt = -0.5 if 10.0 <= hh < 15.5 else (-0.3 if 1.0 <= hh < 5.0 else (0.8 if 18.5 <= hh < 22.5 else 0.0))
                p = np.full(B, tgt) * g.bess_rated
                p = np.where((p < 0) & (soc >= 0.95), 0.0, p)
                p = np.where((p > 0) & (soc <= 0.12), 0.0, p)
                P_bess[i] = p
                soc = soc + np.where(p < 0, -p * eta, -p / eta) * dt_h[i] / g.bess_cap
                soc = np.clip(soc, 0.0, 1.0)
                soc_hist[i] = soc
            state.soc = soc
        else:
            P_bess = np.zeros((T, 0))
            soc_hist = np.zeros((T, 0))

        # ---------------- iterate sweep / DT model / OLTC
        vd = np.ones((T, D))
        Vbus_ll_prev = np.broadcast_to(state.bus_v[None, :], (T, P)).copy() if not warm else np.full((T, P), 11.0)
        Vhead = (Vbus_ll_prev[:, g.fdr_ptr] / SQRT3).astype(complex)
        r_pu = g.dt_pcu / g.dt_rating
        x_pu = np.sqrt(np.maximum((g.dt_z / 100.0) ** 2 - r_pu ** 2, 1e-6))
        loss_mult = np.broadcast_to(mods.dt_loss_mult, (T, D))
        V_bus = Vbus_ll_prev
        tap_hist = np.zeros((T, P), dtype=int) + state.tap[None, :]
        v33 = np.ones((T, S))
        k_pt = np.zeros((T, P))
        P_net = Q_net = None
        # One backward/forward pass per iteration; the load model (ZIP + DT losses) is re-evaluated from the CURRENT voltages on every pass and the
        # voltage update is under-relaxed per time step whenever the iteration starts to grow (prevents the classic constant-power BFS blow-up).
        tapf = (1.0 + g.dt_tap / 100.0)[None, :]          # DT off-load tap (raises the LV side for tail-end DTs)
        V = np.empty((T, D), dtype=complex)
        V[:] = Vhead[:, topo.src]
        omega = np.ones(T)
        prev_dv = np.full(T, np.inf)
        solver_delta = 0.0
        for it in range(self.max_outer):
            fvp = self._zip(vd, g.dt_alpha_p[None, :])
            fvq = self._zip(vd, g.dt_alpha_q[None, :])
            P_lt = P_dt0 * fvp - P_roof
            Q_lt = Q_dt0 * fvq
            S_lt = np.hypot(P_lt, Q_lt)
            k = S_lt / g.dt_rating[None, :]
            vp = np.clip(vd, 0.0, 1.5)
            Pl = (g.dt_pcu[None, :] * k ** 2 + g.dt_pfe[None, :] * vp ** 2) * loss_mult
            Ql = g.dt_z[None, :] / 100.0 * g.dt_rating[None, :] * k ** 2 + g.dt_i0[None, :] / 100.0 * g.dt_rating[None, :] * vp ** 2
            P_pri = (P_lt + Pl - P_grnd) * mk
            Q_pri = (Q_lt + Ql) * mk
            Sn = P_pri + 1j * Q_pri
            V, Sd, Sh, Sl = self._sweep(topo, Sn, Vhead, F, iters=1, V0=V, omega=omega)
            Vp_ll = np.abs(V) * SQRT3
            dropf = r_pu[None, :] * (P_lt / g.dt_rating[None, :]) + x_pu[None, :] * (Q_lt / g.dt_rating[None, :])
            v_sec_ll = (Vp_ll / 11.0 - dropf) * 0.42 * tapf
            vd_new = np.where(dt_mask, v_sec_ll / LT_NOM_KV, 1.0)
            dv = np.max(np.abs(vd_new - vd), axis=1)                      # (T,) change of any DT voltage since the previous pass
            solver_delta = float((dv / omega).max())                       # undo the damping so the test is on the raw residual
            omega = np.where((dv > prev_dv) & (dv > 10 * self.tol), np.maximum(omega * 0.5, 0.1),
                             np.where(dv < 0.7 * prev_dv, np.minimum(omega * 1.25, 1.0), omega))   # shrink when growing, recover when contracting
            prev_dv = dv
            vd = vd_new
            if it == 1:               # regulate the OLTC once two passes have produced representative feeder flows
                V_bus, tap_hist, v33, k_pt, P_net, Q_net = self._oltc(state, Sh, mods, h, dt_s, P_bess, topo, T, cfg, warm)
                Vhead = (V_bus[:, g.fdr_ptr] / SQRT3).astype(complex)
            elif it > 1 and solver_delta < self.tol:
                break
        self.last_solver = {"outer_iterations": it + 1, "max_dv_pu": solver_delta, "converged": solver_delta < self.tol * 10}
        # final PTR section quantities with converged feeder heads
        S_sec = Sh @ g.H_fp
        Pbs = P_bess @ g.H_bp if B else np.zeros((T, P))
        cap_q = ((topo.cap_on * g.cap_kvar)[None, :] * (V_bus[:, g.cap_ptr] / 11.0) ** 2) @ g.H_cp if len(g.cap_ids) else np.zeros((T, P))
        pt_ok = ~np.broadcast_to(mods.ptr_trip, (T, P)) & topo.ptr_ok[None, :]
        P_net = (S_sec.real - Pbs) * pt_ok
        Q_net = (S_sec.imag - cap_q) * pt_ok
        S_net = np.hypot(P_net, Q_net)
        k_pt = S_net / g.ptr_rating[None, :]
        Ppt_l = (g.ptr_pcu[None, :] * k_pt ** 2 + g.ptr_pfe[None, :]) * pt_ok
        Qpt_l = (g.ptr_z[None, :] / 100.0 * g.ptr_rating[None, :] * k_pt ** 2 + g.ptr_i0[None, :] / 100.0 * g.ptr_rating[None, :]) * pt_ok
        P_hv, Q_hv = P_net + Ppt_l, Q_net + Qpt_l

        # ---------------- frequency
        Dexp = self._expected_demand(h, wk, sidx, doy) * sp
        Dact = Pphys.sum(axis=1)
        imb = (Dact - Dexp) / np.maximum(Dexp, 1.0)
        fdev, state.freq_dev = _ar1(np.float64(state.freq_dev), np.exp(-dt_s / 120.0), rng.standard_normal(T))
        gen_pu = (P_sol.sum(axis=1) if Y else 0.0) / np.maximum(Dexp, 1.0)
        freq = np.clip(50.0 - 0.8 * imb + 0.25 * gen_pu + 0.025 * fdev * nl + np.broadcast_to(mods.freq_offset, (T,)), 47.0, 52.0)

        # ---------------- thermal (sequential first-order top-oil model)
        k_dt = np.where(dt_mask, np.hypot(P_lt, Q_lt) / g.dt_rating[None, :], 0.0)
        speed_dt = np.broadcast_to(mods.thermal_speedup, (T, D))
        boost_dt = np.broadcast_to(mods.dt_temp_boost, (T, D))
        temp_dt = np.empty((T, D))
        th = state.temp_dt.copy()
        R_loss = 5.0
        for i in range(T):
            ss = amb[i] + 50.0 * ((1.0 + R_loss * k_dt[i] ** 2) / (1.0 + R_loss)) ** 0.8 + boost_dt[i]
            if warm and i == 0:
                th = ss.copy()
            a = 1.0 - np.exp(-dt_s[i] * speed_dt[i] / 10800.0)
            th = th + (ss - th) * a
            temp_dt[i] = th
        state.temp_dt = th
        temp_ptr = np.empty((T, P))
        wind_ptr = np.empty((T, P))
        tp = state.temp_ptr.copy()
        boost_p = np.broadcast_to(mods.ptr_temp_boost, (T, P))
        for i in range(T):
            ss = amb[i] + 45.0 * ((1.0 + 6.0 * k_pt[i] ** 2) / 7.0) ** 0.8 + boost_p[i]
            if warm and i == 0:
                tp = ss.copy()
            tp = tp + (ss - tp) * (1.0 - np.exp(-dt_s[i] / 14400.0))
            temp_ptr[i] = tp
            wind_ptr[i] = tp + 25.0 * k_pt[i] ** 1.6
        state.temp_ptr = tp

        # ---------------- registers & demand
        def regcum(name: str, X: np.ndarray, pos: bool = True) -> np.ndarray:
            inc = (np.maximum(X, 0.0) if pos else X) * dt_h[:, None]
            e = state.reg[name][None, :] + np.cumsum(inc, axis=0)
            state.reg[name] = e[-1].copy()
            return e

        def demand(key: str, X: np.ndarray) -> np.ndarray:
            out = np.empty_like(X)
            d = state.dem[key].copy()
            if warm or not np.any(d):
                d = X[0].copy()
            a = 1.0 - np.exp(-dt_s / 900.0)
            for i in range(X.shape[0]):
                d = d + (X[i] - d) * a[i]
                out[i] = d
            state.dem[key] = d
            return out

        noise_v = lambda shape, s: 1.0 + s * nl * rng.standard_normal(shape)  # noqa: E731

        blocks: dict[str, dict[str, np.ndarray]] = {}
        # ---------------- DT block
        s_lt = np.hypot(P_lt, Q_lt) * mk
        p_dt = P_lt * mk
        q_dt = Q_lt * mk
        v_sec_ll_kv = np.where(dt_mask, v_sec_ll, 0.0)
        Pm_dt, Qm_dt = p_dt * noise_v((T, D), 0.003), q_dt * noise_v((T, D), 0.004)
        Vll_dt = v_sec_ll_kv * noise_v((T, D), 0.0012) * 1000.0
        S_dt_rep = np.hypot(Pm_dt, Qm_dt)
        I_dt = np.where(Vll_dt > 1.0, S_dt_rep / (SQRT3 * np.maximum(Vll_dt, 1.0) / 1000.0), 0.0)
        ib = g.dt_ibias[None, :, :] * (1.0 + 0.1 * nl * rng.standard_normal((T, D, 1)))
        i_ph = I_dt[:, :, None] * (1.0 + ib)
        vb = g.dt_vbias[None, :, :]
        v_ph = (Vll_dt / SQRT3)[:, :, None] * (1.0 + vb)
        pf_dt = np.where(S_dt_rep > 1e-6, np.abs(Pm_dt) / np.maximum(S_dt_rep, 1e-6), 1.0)
        imb_pct = np.where(I_dt > 0, np.abs(i_ph - I_dt[:, :, None]).max(axis=2) / np.maximum(I_dt, 1e-9) * 100.0, 0.0)
        thd_i = np.clip(2.5 + 16.0 * g.dt_nonlin[None, :] * (1.0 - 0.5 * np.clip(k_dt, 0, 1.2)) + 0.5 * nl * rng.standard_normal((T, D)), 0.8, 40.0) + np.broadcast_to(mods.thd_boost, (T, D))
        thd_v = np.clip(1.0 + 3.2 * g.dt_nonlin[None, :] * np.clip(k_dt, 0, 1.3) + 0.15 * nl * rng.standard_normal((T, D)), 0.3, 12.0) + 0.3 * np.broadcast_to(mods.thd_boost, (T, D))
        e_dt = regcum("dt_kwh", Pm_dt)
        e_dtx = regcum("dt_exp", -Pm_dt)
        e_dtk = regcum("dt_kvarh", Qm_dt)
        # DT INPUT (HV/primary side) = LV output + iron loss (whenever energised) + copper loss ∝ I²: exactly the loss model used by the power flow (`Pl`)
        # HV-side power is DERIVED (measured LV power + modelled loss), not an independent instrument — so the balance closes to the loss model, not to meter noise
        Pin_m = Pm_dt + Pl * mk
        e_din = regcum("dt_in", Pin_m)
        blocks["distribution_transformer"] = dict(
            p_input_kw=Pin_m, energy_input_kwh=e_din, loss_kw=Pl * mk,
            v_hv_kv=np.where(dt_mask, Vp_ll, 0.0), v_r=v_ph[:, :, 0], v_y=v_ph[:, :, 1], v_b=v_ph[:, :, 2], v_ll_kv=Vll_dt / 1000.0,
            v_pu=Vll_dt / 1000.0 / LT_NOM_KV, i_r=i_ph[:, :, 0], i_y=i_ph[:, :, 1], i_b=i_ph[:, :, 2], i_avg_a=I_dt,
            i_unbalance_pct=imb_pct, p_kw=Pm_dt, q_kvar=Qm_dt, s_kva=S_dt_rep, pf=pf_dt,
            loading_pct=S_dt_rep / g.dt_rating[None, :] * 100.0, temp_c=temp_dt + 0.15 * nl * rng.standard_normal((T, D)),
            energy_kwh=e_dt, energy_export_kwh=e_dtx, energy_kvarh=e_dtk, demand_kw=demand("dt", Pm_dt), thd_i_pct=thd_i, thd_v_pct=thd_v,
            freq_hz=freq[:, None] + 0.002 * rng.standard_normal((T, D)),
        )

        # ---------------- meters (selected time indices only)
        mi = meter_t_idx
        Tm = len(mi)
        # a meter registers ONLY while its DT is supplied, and the same voltage-dependent load (ZIP) the DT sees: Σ meters(physical) == DT output
        sup_all = dt_mask[:, g.m_dt]
        Pm_all = Pphys * fvp[:, g.m_dt] * g.m_tamper[None, :] * sup_all
        e_m = regcum("m_kwh", Pm_all)
        Qm_all = Qphys * fvq[:, g.m_dt] * g.m_tamper[None, :] * sup_all
        e_mk = regcum("m_kvarh", Qm_all)
        if Tm:
            Pm = Pm_all[mi] * noise_v((Tm, M), 0.004)
            Qm = Qm_all[mi] * noise_v((Tm, M), 0.005)
            Sm = np.hypot(Pm, Qm)
            Sphys = np.hypot(Pphys[mi] * fvp[mi][:, g.m_dt], Qphys[mi] * fvq[mi][:, g.m_dt])
            sup = dt_mask[mi][:, g.m_dt]
            vsec = v_sec_ll_kv[mi][:, g.m_dt]
            lt_drop = g.m_lt_z[None, :] * Sphys / (g.m_kw / g.m_pf)[None, :]
            Vll_m = np.where(sup, vsec * (1.0 - lt_drop) * 1000.0 * noise_v((Tm, M), 0.0015), 0.0)
            Im = np.where(Vll_m > 1.0, Sm / (SQRT3 * np.maximum(Vll_m, 1.0) / 1000.0), 0.0) * sup
            ibm = g.dt_ibias[g.m_dt] * 0.6
            vbm = g.dt_vbias[g.m_dt]
            blocks["smart_meter"] = dict(
                v_r=Vll_m / SQRT3 * (1 + vbm[:, 0][None, :]), v_y=Vll_m / SQRT3 * (1 + vbm[:, 1][None, :]), v_b=Vll_m / SQRT3 * (1 + vbm[:, 2][None, :]),
                v_ll_kv=Vll_m / 1000.0, v_pu=Vll_m / 1000.0 / LT_NOM_KV,
                i_r=Im * (1 + ibm[:, 0][None, :]), i_y=Im * (1 + ibm[:, 1][None, :]), i_b=Im * (1 + ibm[:, 2][None, :]), i_avg_a=Im,
                p_kw=Pm * sup, q_kvar=Qm * sup, s_kva=Sm * sup, pf=np.where(Sm > 1e-9, np.abs(Pm) / np.maximum(Sm, 1e-9), 1.0),
                energy_kwh=e_m[mi], energy_kvarh=e_mk[mi], demand_kw=demand_sel(state, "m", Pm_all, mi, dt_s, warm),
                freq_hz=freq[mi][:, None] + 0.003 * rng.standard_normal((Tm, M)), supply_ok=sup,
            )
        else:
            blocks["smart_meter"] = {}

        # ---------------- feeder block
        # feeder-side measurements read zero when the head breaker/isolator is open (topology) or the feeder/section is tripped (modifiers)
        fdr_live = fdr_ok & topo.head_ok[None, :]
        Pf, Qf = Sh.real * fdr_live, Sh.imag * fdr_live
        Vh_ll = np.abs(Vhead) * SQRT3 * fdr_live
        Pf_m, Qf_m = Pf * noise_v((T, F), 0.002), Qf * noise_v((T, F), 0.003)
        Vh_m = Vh_ll * noise_v((T, F), 0.001)
        Sf_m = np.hypot(Pf_m, Qf_m)
        If = np.where(Vh_m > 0.1, Sf_m / (SQRT3 * np.maximum(Vh_m, 0.1)), 0.0)
        fi = g.f_ibias[None, :, :]
        vpu_dt = np.where(dt_mask, np.abs(V) * SQRT3 / 11.0, np.nan)
        vmin = np.zeros((T, F))
        vend = np.zeros((T, F))
        nlf = np.zeros((T, F))
        loss_l = np.zeros((T, F))
        loss_t = np.zeros((T, F))
        for f in range(F):
            idx = topo.groups[f]
            if len(idx) == 0:
                continue
            vmin[:, f] = np.nanmin(np.where(np.isnan(vpu_dt[:, idx]), 9.0, vpu_dt[:, idx]), axis=1)
            vend[:, f] = np.abs(V[:, topo.far_node[f]]) * SQRT3
            w = s_lt[:, idx]
            nlf[:, f] = (w * g.dt_nonlin[idx][None, :]).sum(axis=1) / np.maximum(w.sum(axis=1), 1e-6)
            loss_l[:, f] = Sl.real[:, idx].sum(axis=1)
            loss_t[:, f] = (Pl[:, idx] * mk[:, idx]).sum(axis=1)
        vmin = np.where(vmin > 5, 0.0, vmin)
        ef = regcum("f_kwh", Pf_m)
        efx = regcum("f_exp", -Pf_m)
        efk = regcum("f_kvarh", Qf_m)
        blocks["feeder"] = dict(
            v_r=Vh_m / SQRT3 * 1000.0 * (1 + g.f_ibias[:, 0][None, :] * 0.2),
            v_y=Vh_m / SQRT3 * 1000.0 * (1 + g.f_ibias[:, 1][None, :] * 0.2), v_b=Vh_m / SQRT3 * 1000.0 * (1 + g.f_ibias[:, 2][None, :] * 0.2),
            v_ll_kv=Vh_m, v_pu=Vh_m / 11.0, i_r=If * (1 + fi[:, :, 0]), i_y=If * (1 + fi[:, :, 1]), i_b=If * (1 + fi[:, :, 2]), i_avg_a=If,
            p_kw=Pf_m, q_kvar=Qf_m, s_kva=Sf_m, pf=np.where(Sf_m > 1e-9, np.abs(Pf_m) / np.maximum(Sf_m, 1e-9), 1.0),
            loading_pct=If / g.fdr_rated_a[None, :] * 100.0, energy_kwh=ef, energy_export_kwh=efx, energy_kvarh=efk, demand_kw=demand("f", Pf_m),
            thd_v_pct=np.where(fdr_live, np.clip(1.1 + 3.0 * nlf * np.clip(If / g.fdr_rated_a[None, :], 0, 1.3) + 0.1 * rng.standard_normal((T, F)), 0.3, 10.0), 0.0),
            thd_i_pct=np.where(fdr_live, np.clip(2.0 + 14.0 * nlf + 0.4 * rng.standard_normal((T, F)), 0.5, 35.0), 0.0),
            v_min_pu=vmin, v_end_kv=vend, freq_hz=freq[:, None] + 0.002 * rng.standard_normal((T, F)),
            loss_kw=loss_l + loss_t, loss_line_kw=loss_l, loss_dt_kw=loss_t,
        )

        # ---------------- power transformer block
        Vlv = np.where(pt_ok, V_bus, 0.0)
        Vlv_m = Vlv * noise_v((T, P), 0.001)
        Pn_m, Qn_m = P_net * noise_v((T, P), 0.002), Q_net * noise_v((T, P), 0.003)
        Sn_m = np.hypot(Pn_m, Qn_m)
        Ip = np.where(Vlv_m > 0.1, Sn_m / (SQRT3 * np.maximum(Vlv_m, 0.1)), 0.0)
        ep = regcum("p_kwh", Pn_m)
        blocks["power_transformer"] = dict(
            v_ll_kv=Vlv_m, v_hv_kv=v33_kv(v33, g, T) * pt_ok, v_pu=Vlv_m / 11.0,
            i_r=Ip * 1.004, i_y=Ip * 0.998, i_b=Ip * 0.998, i_avg_a=Ip, p_kw=Pn_m, q_kvar=Qn_m, s_kva=Sn_m,
            pf=np.where(Sn_m > 1e-9, np.abs(Pn_m) / np.maximum(Sn_m, 1e-9), 1.0), loading_pct=Sn_m / g.ptr_rating[None, :] * 100.0,
            temp_c=temp_ptr + 0.1 * nl * rng.standard_normal((T, P)), winding_temp_c=wind_ptr, tap_pos=tap_hist.astype(float),
            energy_kwh=ep, demand_kw=demand("p", Pn_m), freq_hz=freq[:, None] + 0.002 * rng.standard_normal((T, P)),
        )

        # ---------------- substation block
        P_sub, Q_sub = P_hv @ g.H_ps, Q_hv @ g.H_ps
        S_sub = np.hypot(P_sub, Q_sub)
        n_sec = np.maximum(g.H_ps.sum(axis=0), 1.0)
        v_sub = (Vlv @ g.H_ps) / n_sec[None, :]
        rating_in = (g.ptr_rating[None, :] * pt_ok) @ g.H_ps
        s_feeders = (np.hypot(Pf, Qf)) @ g.H_fp @ g.H_ps
        Psub_m, Qsub_m = P_sub * noise_v((T, S), 0.0015), Q_sub * noise_v((T, S), 0.002)
        Ssub_m = np.hypot(Psub_m, Qsub_m)
        es = regcum("s_kwh", Psub_m)
        esx = regcum("s_exp", -Psub_m)
        blocks["substation"] = dict(
            v_ll_kv=v_sub, v_pu=v_sub / 11.0, freq_hz=freq[:, None] + 0.001 * rng.standard_normal((T, S)), p_kw=Psub_m, q_kvar=Qsub_m, s_kva=Ssub_m,
            pf=np.where(Ssub_m > 1e-9, np.abs(Psub_m) / np.maximum(Ssub_m, 1e-9), 1.0),
            loading_pct=s_feeders / np.maximum(rating_in, 1.0) * 100.0, energy_kwh=es, energy_export_kwh=esx, demand_kw=demand("s", Psub_m),
        )
        blocks["substation"]["_v33_kv"] = v33_kv(v33, g, T, per_sub=True)
        blocks["substation"]["_vsec_kv"] = Vlv  # (T,P) section bus voltages

        # ---------------- DER blocks
        if Y:
            ey = regcum("y_kwh", P_sol)
            blocks["solar_pv"] = dict(
                p_kw=P_sol * noise_v((T, Y), 0.003), q_kvar=np.zeros((T, Y)), irradiance_wm2=irr, module_temp_c=tmod, ambient_temp_c=np.broadcast_to(amb[:, None], (T, Y)).copy(),
                availability_pct=avail * 100.0, energy_kwh=ey, v_ll_kv=np.broadcast_to(np.where(g.sol_roof, 0.415, 11.0)[None, :], (T, Y)).copy(),
            )
        if B:
            eb = regcum("b_dis", P_bess)
            ebc = regcum("b_ch", -P_bess)
            blocks["bess"] = dict(
                p_kw=P_bess, q_kvar=np.zeros((T, B)), soc_pct=soc_hist * 100.0, energy_kwh=eb, energy_charged_kwh=ebc,
                temp_c=amb[:, None] + 8.0 * (np.abs(P_bess) / g.bess_rated[None, :]) ** 2 + 4.0,
            )
        state.bus_v = V_bus[-1].copy()
        state.tap = tap_hist[-1].copy()
        state.initialised = True
        return Result(t=t, blocks=blocks, meter_t_idx=mi, topo=topo, dt_supplied=dt_mask, freq=freq, ambient=amb,
                      extra={"solver": dict(self.last_solver), "p_demand_kw": Pphys.sum(axis=1), "p_solar_kw": (P_sol.sum(axis=1) if Y else np.zeros(T)),
                             "p_bess_kw": (P_bess.sum(axis=1) if B else np.zeros(T))})

    def _expected_demand(self, h, wk, sidx, doy) -> np.ndarray:
        """Smooth forecast of aggregate demand (what a dispatcher would schedule): category-weighted mean profile, no noise/scenarios."""
        g = self.g
        if not hasattr(self, "_cat_w"):
            base = g.m_kw * g.m_cf
            self._cat_w = [float(base[g.cat_members[c]].sum()) for c in range(4)]
        w = self._cat_w
        z = np.zeros_like(h, dtype=int)
        ind = np.mean([pf.industrial(h, wk, sidx, z + k) for k in range(3)], axis=0)
        agr = np.mean([pf.agricultural(h, wk, doy, z + k) for k in range(3)], axis=0)
        return (w[0] * pf.residential(h, wk, sidx) + w[1] * pf.commercial(h, wk, sidx) + w[2] * ind + w[3] * agr)

    # ------------------------------------------------------------------ OLTC & PTR section
    def _oltc(self, state, Sh, mods, h, dt_s, P_bess, topo, T, cfg, warm):
        g = self.g
        P, S = g.P, g.S
        S_sec = Sh @ g.H_fp
        B = len(g.bess_ids)
        Pbs = P_bess @ g.H_bp if B else 0.0
        Vb_prev = np.broadcast_to(state.bus_v[None, :], (T, P)) if not warm else np.full((T, P), 11.0)
        cap_q = ((topo.cap_on * g.cap_kvar)[None, :] * (Vb_prev[:, g.cap_ptr] / 11.0) ** 2) @ g.H_cp if len(g.cap_ids) else 0.0
        pt_ok = ~np.broadcast_to(mods.ptr_trip, (T, P)) & topo.ptr_ok[None, :]
        P_net = (S_sec.real - Pbs) * pt_ok
        Q_net = (S_sec.imag - cap_q) * pt_ok
        S_net = np.hypot(P_net, Q_net)
        k_pt = S_net / g.ptr_rating[None, :]
        Pl = g.ptr_pcu[None, :] * k_pt ** 2 + g.ptr_pfe[None, :]
        Ql = g.ptr_z[None, :] / 100.0 * g.ptr_rating[None, :] * k_pt ** 2 + g.ptr_i0[None, :] / 100.0 * g.ptr_rating[None, :]
        P_hv, Q_hv = P_net + Pl, Q_net + Ql
        P_sub, Q_sub = P_hv @ g.H_ps, Q_hv @ g.H_ps
        # 33 kV bus: slow variation, diurnal sag, upstream short-circuit drop
        var = float(cfg.get("grid_voltage_variation_pu", 0.012))
        dev, state.v33_dev = _ar1(state.v33_dev, np.exp(-dt_s / 3600.0)[:, None] * np.ones((T, S)), state.rng.standard_normal((T, S)))
        dv = (0.1 * P_sub + 0.995 * Q_sub) / g.sub_ssc_kva[None, :]
        v33 = (1.0 + var * dev + 0.004 * np.sin(2 * np.pi * (h[:, None] - 3.0) / 24.0) - dv) * np.broadcast_to(mods.grid_v_mult, (T, S))
        v33_kv_ = v33 * 33.0
        r_pt = g.ptr_pcu / g.ptr_rating
        x_pt = np.sqrt(np.maximum((g.ptr_z / 100.0) ** 2 - r_pt ** 2, 1e-6))
        target = float(cfg.get("oltc_target_pu", 1.0))
        db = float(cfg.get("oltc_deadband_pu", 0.0125))
        ldc = float(cfg.get("oltc_ldc_pu", 0.01))
        delay = max(float(cfg.get("oltc_delay_s", 30.0)), 1.0)
        blocked = np.broadcast_to(mods.oltc_blocked, (T, P))
        tap = state.tap.copy()
        timer = state.tap_timer.copy()
        Vout = np.empty((T, P))
        taps = np.empty((T, P), dtype=int)
        for i in range(T):
            hv = v33_kv_[i][g.ptr_sub]
            drop = r_pt * (P_net[i] / g.ptr_rating) + x_pt * (Q_net[i] / g.ptr_rating)
            tgt = target + ldc * np.clip(k_pt[i], 0, 1.2)
            timer = np.minimum(timer + dt_s[i], delay * 4)
            budget = np.minimum((timer // delay).astype(int), 4)
            for _ in range(4):
                vlv = hv * (11.0 / 33.0) * (1.0 + tap * g.ptr_step / 100.0) * (1.0 - drop)
                err = vlv / 11.0 - tgt
                up = (err < -db) & ~blocked[i] & (budget > 0) & (tap < g.ptr_tapmax)
                dn = (err > db) & ~blocked[i] & (budget > 0) & (tap > g.ptr_tapmin)
                mv = up | dn
                if not mv.any():
                    break
                tap = tap + up.astype(int) - dn.astype(int)
                budget = budget - mv.astype(int)
                timer = np.where(mv, 0.0, timer)
            vlv = hv * (11.0 / 33.0) * (1.0 + tap * g.ptr_step / 100.0) * (1.0 - drop)
            Vout[i] = np.where(pt_ok[i], vlv, 0.0)
            taps[i] = tap
        state.tap_timer = timer
        return Vout, taps, v33, k_pt, P_net, Q_net


def v33_kv(v33: np.ndarray, g: Grid, T: int, per_sub: bool = False) -> np.ndarray:
    kv = v33 * 33.0
    return kv if per_sub else kv[:, g.ptr_sub]


def demand_sel(state: SimState, key: str, Pall: np.ndarray, mi: np.ndarray, dt_s: np.ndarray, warm: bool) -> np.ndarray:
    """15-min EMA demand for meters computed over ALL steps, returned at the selected indices."""
    out = np.empty_like(Pall)
    d = state.dem[key].copy()
    if warm or not np.any(d):
        d = Pall[0].copy()
    a = 1.0 - np.exp(-dt_s / 900.0)
    for i in range(Pall.shape[0]):
        d = d + (Pall[i] - d) * a[i]
        out[i] = d
    state.dem[key] = d
    return out[mi]
