# -*- coding: utf-8 -*-

"""An engine that makes the finite-difference Hessian itself (<FD_HESSIAN,
seamm_mdi 2026.12.21; the tblite engine first): one command instead of two or
three per point over MDI, whose round trips cost more than a cheap engine's
gradient (GFN2-xTB, 63 atoms; Design 2026-12-21). Its points are checked as
those over MDI are, and a point that did not converge refuses the Hessian."""

import numpy as np
import pytest

from seamm_exec.hessian import HessianRefused, _RestartingEngine

from .test_fd_reference_guess import X0, session_of
from .test_hessian import BOHR, K, HarmonicEngine


class EngineFD(HarmonicEngine):
    """A harmonic engine with <FD_HESSIAN and, optionally, <FD_ENERGIES, a point
    in a lower state, or a point that did not converge."""

    def __init__(self, energies=True, lower=None, nan=None):
        super().__init__(analytic=False)
        self._energies = energies
        self.lower = lower  # (j, sign): that point's energy far too low
        self.nan = nan  # (j, sign): that point did not converge
        self.fd_calls = []
        self.forces_calls = 0
        self.last = None

    def supports(self, command):
        return command == "<FD_HESSIAN" or (
            command == "<FD_ENERGIES" and self._energies
        )

    def forces(self, units="hartree/bohr"):
        self.forces_calls += 1
        return super().forces(units)

    def fd_hessian(self, delta=None):
        self.fd_calls.append((self.x.copy(), delta))
        n = self.x.size
        H = K.copy()
        e0 = 0.5 * self.x @ K @ self.x
        energies = []
        for j in range(n):
            for sign in (1, -1):
                x = self.x.copy()
                x[j] += sign * delta
                energies.append(0.5 * x @ K @ x)
        energies = np.array(energies)
        if self.lower is not None:
            j, sign = self.lower
            energies[2 * j + (0 if sign > 0 else 1)] = e0 - 0.01
        if self.nan is not None:
            j, sign = self.nan
            energies[2 * j + (0 if sign > 0 else 1)] = np.nan
            H[:, j] = np.nan
        self.last = energies
        return H

    def fd_energies(self):
        return self.last if self._energies else None


def test_the_engine_makes_it_in_one_command():
    engine = EngineFD()
    session = session_of(engine, X0)
    assert session.engine_fd is True
    H, how = session.hessian(delta_bohr=0.005)
    # the label is unchanged: callers compare it
    assert how == "finite differences over MDI"
    assert np.allclose(H, K)
    # one command, at the reference structure, with the displacement
    assert len(engine.fd_calls) == 1
    x, delta = engine.fd_calls[0]
    assert np.allclose(x, X0.reshape(-1) / BOHR) and delta == 0.005
    # only the reference gradient went over MDI, not 2 per coordinate
    assert engine.forces_calls == 1
    info = session.fd_info
    assert info["in the engine"] is True and info["points"] == 30
    assert info["problems"] == []
    # the engine is back at the reference
    assert np.allclose(engine.x, X0.reshape(-1) / BOHR)


def test_without_its_energies_it_is_still_used():
    session = session_of(EngineFD(energies=False), X0)
    H, _ = session.hessian()
    assert np.allclose(H, K) and session.fd_info["in the engine"] is True


def test_a_point_in_a_lower_state_refuses_it():
    session = session_of(EngineFD(lower=(4, 1)), X0)
    with pytest.raises(HessianRefused, match="coordinate 4 \\+0.01 bohr"):
        session.hessian()


def test_a_point_that_did_not_converge_refuses_it():
    session = session_of(EngineFD(nan=(2, -1)), X0)
    with pytest.raises(HessianRefused, match="1 displaced point.*did not converge"):
        session.hessian()


def test_an_engine_without_it_differences_over_mdi():
    engine = HarmonicEngine(analytic=False)
    session = session_of(engine, X0)
    assert session.engine_fd is False
    H, how = session.hessian()
    assert how == "finite differences over MDI" and np.allclose(H, K, atol=1e-8)
    assert session.fd_info["in the engine"] is False


def test_nan_forces_over_mdi_refuse_it():
    """A point whose SCF did not converge gives NaN forces over MDI (the tblite
    engine); that refuses the Hessian instead of returning NaN."""

    class NaNEngine(HarmonicEngine):
        def forces(self, units="hartree/bohr"):
            f = super().forces(units)
            if abs(self.x[3] - (0.1 / BOHR + 0.01)) < 1e-9:
                return np.full_like(f, np.nan)
            return f

    session = session_of(NaNEngine(analytic=False), X0)
    with pytest.raises(HessianRefused, match="did not converge"):
        session.hessian()


def test_a_restarted_engine_repeats_it():
    """fd_hessian is a calculation: a dead engine is started again and asked
    again."""
    made = []

    class Dying(EngineFD):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def fd_hessian(self, delta=None):
            if len(made) == 1:
                raise RuntimeError("MDI_Recv failed")
            return super().fd_hessian(delta)

    def make():
        made.append(Dying())
        return made[-1]

    engine = _RestartingEngine(make, restarts=1)
    session = session_of(engine, X0)
    H, _ = session.hessian()
    assert np.allclose(H, K) and len(made) == 2
