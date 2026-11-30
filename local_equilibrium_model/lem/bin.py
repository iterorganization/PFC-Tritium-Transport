"""One bin: its specification (BinSpec) and its model (BinModel: state, solvers, sub-steps).

State per cell (on one grid for every mode): mobile c and trapped C_k (both isotopes together) and their T parts
c_T and C_kT. 'eq' says whether c and C_k are in local equilibrium at the temperature Tc.

Solvers of one sub-step of length h (backward Euler, Newton on c with a tridiagonal Jacobian):
  equilibrium (plasma, 'le' waits, bake-outs):
      w_i (u(c_i) - U_i_old)/h = diffusion of c + w_i S_i,  u(c) = c + sum_k n_k c / (c + c_half_k)
      then C_k = n_k c / (c + c_half_k), and the linear T equation (_isotope).
  kinetic (McNabb-Foster, 'kinetic' waits):
      C_k = (C_k_old + h k_k c n_k) / (1 + h (k_k c + p_k))       (backward Euler of each trap, per cell)
      w_i (c_i - c_i_old + sum_k (C_ik - C_ik_old))/h = diffusion of c
      T: C_kT = (C_kT_old + h k_k c_T (n_k - C_k)) / (1 + h p_k), linear in c_T.
Boundaries: c = 0 at the surface (x = 0); at the rear (x = L) c = 0 (BinSpec.rear_bc = 'dirichlet') or no flux
('neumann'), in every mode. The rear only enters through the coupling of the last cell to the boundary (aR[-1]),
which is 0 for no flux."""
from dataclasses import dataclass, field
from typing import Dict, Union

import numpy as np
from scipy.linalg import solve_banded
from scipy.special import erf

from .implantation import FlatTop
from .material import KB, Material
from . import temperature as tmod


def geometric_edges(L, h0, growth):
    """Cell edges from 0 to L: first cell h0, each cell `growth` times wider, the last one cut at L."""
    e = [0.0]; h = h0
    while e[-1] + h < L:
        e.append(e[-1] + h); h *= growth
    e.append(L)
    return np.array(e)


@dataclass
class BinSpec:
    """One bin (or sub-bin).
    flat_top: FlatTop, or {plasma type: FlatTop} (e.g. {'FP': ..., 'GDC': ...}) when there are several.
    area: plasma-facing area (m^2), for the machine totals. location: a label only (e.g. 'FW', 'Div').
    rear_bc: 'dirichlet' (c = 0 at the rear: what reaches it leaves) or 'neumann' (no flux through the rear)."""
    name: str
    material: Material
    thickness: float
    flat_top: Union[FlatTop, Dict[str, FlatTop]]
    cu_thickness: float = 0.0
    area: float = 1.0
    location: str = ''
    rear_bc: str = 'dirichlet'
    info: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.rear_bc not in ('dirichlet', 'neumann'):
            raise ValueError(f"bin {self.name}: rear_bc must be 'dirichlet' (c = 0) or 'neumann' (no flux), "
                             f"not {self.rear_bc!r}")
        if not (np.isfinite(self.thickness) and self.thickness > 0):
            raise ValueError(f'bin {self.name}: thickness {self.thickness} is not a positive number')
        if not np.isfinite(self.cu_thickness):
            self.cu_thickness = 0.0
        if isinstance(self.flat_top, FlatTop):
            self.flat_top = {'FP': self.flat_top}


class BinModel:
    def __init__(self, spec: BinSpec, st):
        self.spec, self.st = spec, st
        self.mat = spec.material
        L = float(spec.thickness)
        self.L = L
        self.e = geometric_edges(L, st.h0, st.growth)
        self.x, self.w = 0.5 * (self.e[1:] + self.e[:-1]), np.diff(self.e)
        self.nk, self.k0, self.Ek, self.p0, self.Ep = self.mat.arrays()
        n, K = len(self.x), len(self.nk)
        self.c = np.zeros(n); self.Ck = np.zeros((n, K))
        self.cT = np.zeros(n); self.CkT = np.zeros((n, K))
        self.Tc = st.T_coolant; self.eq = True
        dl = np.empty(n); dl[0] = self.x[0]; dl[1:] = np.diff(self.x)
        dr = np.empty(n); dr[:-1] = np.diff(self.x); dr[-1] = L - self.x[-1]
        self._dl, self._dr = dl, dr
        self.rear_open = spec.rear_bc == 'dirichlet'         # False: no flux through the rear
        self._dt = st.dt0
        self._cost = None                                   # recent computing time per sub-step (s), for the time limit
        self.mode = None
        self.floor_kinetic = 1e-13 * self.nk.max()          # c below this is floating-point noise next to C_k
        self._plasma = {}
        for ptype, ft in spec.flat_top.items():
            imp = ft.implanted(where=f'bin {spec.name}, {ptype}: ')
            g_ion, g_atom = self._shape(imp['R_ion'], imp['s_ion']), self._shape(imp['R_atom'], imp['s_atom'])
            self._plasma[ptype] = dict(S=imp['G_ion'] * g_ion + imp['G_atom'] * g_atom,        # m^-3 s^-1
                                       G=imp['G_ion'] + imp['G_atom'], heat=float(ft.heat), **imp)

    # ------------------------------------------------------------ material functions
    def D(self, T):
        return self.mat.D0 * np.exp(-self.mat.E_D / (KB * T))

    def _kp(self, T):
        """k_k, p_k: shape (1, traps) for one temperature, (cells, traps) for one per cell."""
        T = np.asarray(T, float)
        TT = T if T.ndim == 0 else T[:, None]
        k = self.k0[None, :] * np.exp(-self.Ek[None, :] / (KB * TT))
        p = self.p0[None, :] * np.exp(-self.Ep[None, :] / (KB * TT))
        return k, p

    def c_half(self, T):
        """p_k / k_k: shape (1, traps) for one temperature, (cells, traps) for one per cell."""
        k, p = self._kp(T)
        return p / k

    def u_of_c(self, c, ch):
        return c + (self.nk[None, :] * c[:, None] / (c[:, None] + ch)).sum(1)

    def du_dc(self, c, ch):
        return 1.0 + (self.nk[None, :] * ch / (c[:, None] + ch) ** 2).sum(1)

    def _couplings(self, T):
        """Diffusive couplings D_face / distance to the left (surface) and right (rear) neighbours. The last aR couples
        the last cell to the rear boundary (c = 0 there): 0 for a rear without flux."""
        D = self.D(np.asarray(T, float))
        if np.ndim(D) == 0:
            aL, aR = D / self._dl, D / self._dr
        else:
            Df = 0.5 * (D[1:] + D[:-1])
            aL, aR = np.r_[D[0], Df] / self._dl, np.r_[Df, D[-1]] / self._dr
        if not self.rear_open:
            aR[-1] = 0.0
        return aL, aR

    def _tridiag(self, diag, aL, aR):
        ab = np.empty((3, len(diag)))
        ab[0, 0] = 0.0; ab[0, 1:] = -aR[:-1]
        ab[1] = diag
        ab[2, -1] = 0.0; ab[2, :-1] = -aL[1:]
        return ab

    def c_of_u(self, U, ch):
        """Mobile concentration in local equilibrium with a total U per cell: bisection on log c (u(c) increases
        with c; bisecting the exponent is equally precise from 1e-30 to 1e22)."""
        U = np.asarray(U, float)
        c = np.zeros_like(U)
        pos = U > 0
        if not pos.any():
            return c
        Up = U[pos]
        chp = ch if ch.shape[0] == 1 else ch[pos]
        lo = np.full_like(Up, np.log(max(ch.min(), 1e-30)) - 60.0)
        hi = np.log(Up) + 1.0
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            big = self.u_of_c(np.exp(mid), chp) > Up
            hi = np.where(big, mid, hi); lo = np.where(big, lo, mid)
        c[pos] = np.exp(0.5 * (lo + hi))
        return c

    # ------------------------------------------------------------ plasma and temperature
    def heat(self, hs, ptype):
        return hs * self._plasma[ptype]['heat']

    def temperature(self, q):
        """Temperature per cell for heat flux q (a number for a uniform temperature)."""
        model = self.mat.temperature_model
        if callable(model):
            return model(q, self.x, self.spec, self.st)
        return tmod.profile(model, q, self.x, self.L, float(self.spec.cu_thickness), self.st)

    def _shape(self, R, s):
        """Normalised implantation profile (per cell, 1/m): Gaussian at range R, width s, cut at the
        surface."""
        R = max(float(R), 1e-12); s = max(float(s), 1e-12)
        cdf = 0.5 * (1 + erf((self.e - R) / (s * np.sqrt(2))))
        g = np.diff(cdf) / self.w
        return g / max((g * self.w).sum(), 1e-300)

    def source(self, fs, ptype):
        """Implantation source per cell (m^-3 s^-1) at flux scaling fs."""
        return fs * self._plasma[ptype]['S']

    # ------------------------------------------------------------ state
    @property
    def U(self):
        return self.c + self.Ck.sum(1)

    @staticmethod
    def trap_T_update(Ck_old, CkT_old, Ck_new, omega):
        """T in each trap after a step, as A + B f_m with f_m the mobile T fraction at the end of the step.
        Of the atoms present at the start, those still trapped at the end (a share s = min(1, C_new/C_old)) were
        swapped with mobile H during the step with probability omega = 1 - exp(-p h) and then carry the mobile
        mix; the others keep the trap's old mix. Atoms released by a fall of the occupancy leave with the trap's
        mix; newly filled sites take the mobile mix. omega = 1: instant exchange."""
        s = np.divide(np.minimum(Ck_new, Ck_old), Ck_old, out=np.ones_like(Ck_old), where=Ck_old > 0)
        keep = (1.0 - omega) * s
        return keep * CkT_old, Ck_new - keep * Ck_old

    def set_equilibrium(self, c, T):
        """Put every cell in local equilibrium at T with mobile c, keeping the T of each cell: traps that empty
        release T with their own mix, traps that fill take the mobile mix (no exchange: the change is instant)."""
        Ck = self.nk[None, :] * c[:, None] / (c[:, None] + self.c_half(T))
        UT = self.cT + self.CkT.sum(1)
        A, Bk = self.trap_T_update(self.Ck, self.CkT, Ck, 0.0)
        den = c + Bk.sum(1)
        fm = np.clip(np.divide(UT - A.sum(1), den, out=np.zeros_like(c), where=den > 0), 0.0, 1.0)
        self.c, self.Ck, self.Tc, self.eq = c, Ck, np.copy(T), True
        self.cT = fm * c
        self.CkT = np.clip(A + Bk * fm[:, None], 0.0, Ck)

    def equilibrate(self, T):
        """Bring the state to local equilibrium at T keeping the total of every cell (after a kinetic wait, or when
        the temperature jumps)."""
        if self.eq and np.shape(T) == np.shape(self.Tc) and np.all(T == self.Tc):
            return
        self.set_equilibrium(self.c_of_u(self.U, self.c_half(T)), T)

    # ------------------------------------------------------------ one sub-step
    def _newton(self, T, src, h):
        """Equilibrium total: backward Euler from the current state. Returns (c, iterations, converged)."""
        ch = self.c_half(T)
        w = self.w
        aL, aR = self._couplings(T)
        floor = 1e-6 * ch.min()
        Un = self.U
        c = self.c.copy()
        for it in range(1, self.st.newton_max_iter + 1):
            cl = np.r_[0.0, c[:-1]]; cr = np.r_[c[1:], 0.0]
            G = w * (self.u_of_c(c, ch) - Un) / h - (aL * (cl - c) + aR * (cr - c)) - w * src
            dc = solve_banded((1, 1), self._tridiag(w * self.du_dc(c, ch) / h + aL + aR, aL, aR), -G)
            if not np.all(np.isfinite(dc)):
                return self.c, it, False
            dc = np.where(c + dc < 0, -0.9 * c, dc)            # keep c >= 0
            c = c + dc
            if np.all(np.abs(dc) <= self.st.newton_rtol * np.maximum(c, floor)):
                return c, it, True
        return c, self.st.newton_max_iter, False

    def _isotope(self, Ck_new, c, T, srcT, h):
        """T after an equilibrium sub-step, given the new c and C_k: each trap's T is A_k + B_k c_T/c
        (trap_T_update with omega_k = 1 - exp(-p_k h)), so the backward-Euler equation for c_T is linear."""
        w = self.w
        omega = (-np.expm1(-self._kp(T)[1] * h)) if self.st.isotope_exchange == 'kinetic' else 1.0
        A, Bk = self.trap_T_update(self.Ck, self.CkT, Ck_new, omega)
        UT_old = self.cT + self.CkT.sum(1)
        Rp = 1.0 + np.divide(Bk.sum(1), c, out=np.zeros_like(c), where=c > 0)
        aL, aR = self._couplings(T)
        cT = solve_banded((1, 1), self._tridiag(w * Rp / h + aL + aR, aL, aR), w * (UT_old - A.sum(1)) / h + w * srcT)
        cT = np.clip(cT, 0.0, c)
        fm = np.divide(cT, c, out=np.zeros_like(c), where=c > 0)
        return cT, np.clip(A + Bk * fm[:, None], 0.0, Ck_new)

    def substep_equilibrium(self, T, src, srcT, h):
        c, its, ok = self._newton(T, src, h)
        if not ok:
            return its, False
        Ck = self.nk[None, :] * c[:, None] / (c[:, None] + self.c_half(T))
        cT, CkT = self._isotope(Ck, c, T, srcT, h)
        self.c, self.Ck, self.cT, self.CkT, self.Tc, self.eq = c, Ck, cT, CkT, np.copy(T), True
        return its, True

    def substep_kinetic(self, T, h):
        """McNabb-Foster sub-step without source (both isotopes)."""
        w, n = self.w, self.nk[None, :]
        aL, aR = self._couplings(T)
        k, p = self._kp(T)
        c0, C0 = self.c, self.Ck
        x = c0.copy()
        ok = False
        # The change of each trap is computed directly, dC = h (k c (n - C_old) - p C_old) / (1 + h (k c + p)),
        # not as C_new - C_old: the traps hold up to ~1e28 m^-3 while c can be ~1e15, and the difference of two
        # trap values would leave round-off in the residual larger than the Newton tolerance on c.
        for it in range(1, self.st.newton_max_iter + 1):
            den = 1 + h * (k * x[:, None] + p)
            dC = h * (k * x[:, None] * (n - C0) - p * C0) / den
            dCdc = h * k * (n - C0 - dC) / den
            cl = np.r_[0.0, x[:-1]]; cr = np.r_[x[1:], 0.0]
            G = w * (x - c0 + dC.sum(1)) / h - (aL * (cl - x) + aR * (cr - x))
            d = solve_banded((1, 1), self._tridiag(w * (1 + dCdc.sum(1)) / h + aL + aR, aL, aR), -G)
            if not np.all(np.isfinite(d)):
                return it, False
            d = np.where(x + d < 0, -0.9 * x, d)
            x = x + d
            if np.all(np.abs(d) <= self.st.newton_rtol * np.maximum(x, self.floor_kinetic)):
                ok = True
                break
        if not ok:
            return it, False
        den = 1 + h * (k * x[:, None] + p)
        Cn = np.clip(C0 + h * (k * x[:, None] * (n - C0) - p * C0) / den, 0.0, n)
        if self.st.isotope_exchange == 'kinetic':
            A = self.CkT / (1 + h * p)                       # T in each trap: A + B c_T
            B = h * k * (n - Cn) / (1 + h * p)
            rhs = w * (self.cT / h + (self.CkT * p / (1 + h * p)).sum(1))     # = w (c_T + sum(C_kT - A)) / h
            cT = solve_banded((1, 1), self._tridiag(w * (1 + B.sum(1)) / h + aL + aR, aL, aR), rhs)
            cT = np.clip(cT, 0.0, x)
            CkT = np.clip(A + B * cT[:, None], 0.0, Cn)
        else:                                                 # 'instant': each cell keeps its T fraction
            U0 = self.U
            f = np.divide(self.cT + self.CkT.sum(1), U0, out=np.zeros_like(U0), where=U0 > 0)
            cT, CkT = f * x, f[:, None] * Cn
        self.c, self.Ck, self.cT, self.CkT, self.Tc, self.eq = x, Cn, cT, CkT, np.copy(T), False
        return it, True

    # ------------------------------------------------------------ outputs
    def boundary_fluxes(self):
        """Fluxes out through the surface and the rear (m^-2 s^-1, positive = out), total and T:
        (front, front_T, rear, rear_T). The rear ones are 0 for a rear without flux."""
        aL, aR = self._couplings(self.Tc)
        return (float(aL[0] * self.c[0]), float(aL[0] * self.cT[0]),
                float(aR[-1] * self.c[-1]), float(aR[-1] * self.cT[-1]))

    def inventory(self):
        """Per unit area (m^-2): trapped and mobile T and D, and trapped T and D per trap."""
        trT = (self.CkT * self.w[:, None]).sum(0); tr = (self.Ck * self.w[:, None]).sum(0)
        mT = float((self.cT * self.w).sum()); m = float((self.c * self.w).sum())
        return dict(trapped_T=float(trT.sum()), trapped_D=float(tr.sum() - trT.sum()), mobile_T=mT, mobile_D=m - mT,
                    trap_T=trT, trap_D=tr - trT)

    def front_depth(self, frac=0.5):
        """Deepest depth where the trapped H exceeds frac of its maximum (m)."""
        tot = self.Ck.sum(1)
        if tot.max() <= 0:
            return 0.0
        j = np.nonzero(tot >= frac * tot.max())[0]
        return float(self.e[j[-1] + 1])

    def snapshot(self, arrays=True):
        """Inventories (m^-2), trap shares, peak mobile concentration, front depth and the boundary fluxes; with
        arrays=True also the profiles per cell (m^-3)."""
        s = self.inventory()
        Jf, JfT, Jr, JrT = self.boundary_fluxes()
        tr = s['trap_T'] + s['trap_D']
        s.update(shares=tr / tr.sum() if tr.sum() > 0 else self.nk / self.nk.sum(), c_max=float(self.c.max()),
                 front=self.front_depth(), J_in_T=JfT, J_in_D=Jf - JfT, J_out_T=JrT, J_out_D=Jr - JrT)
        if arrays:
            CT = self.CkT.sum(1)
            s.update(CT=CT, CD=self.Ck.sum(1) - CT, mobile=self.c.copy(), mobT=self.cT.copy(),
                     traps=self.Ck.copy(), trapsT=self.CkT.copy())
        return s
