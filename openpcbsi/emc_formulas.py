"""Closed-form EMC formulas used to cross-check openpcbsi's EMC ranking (emc.py).

Taken unchanged from kicad-happy (github.com/aklofas/kicad-happy, commit 6b9767e19979,
skills/emc/scripts/emc_formulas.py), with their source comments (Ott, Paul, Pozar): the plane-cavity modes,
the common mode from pair skew, microstrip delay and loop radiation. emc.py reports them beside its own
rule-of-thumb scores; neither is a verdict.

kicad-happy is under the MIT License:

    Copyright (c) 2025 Andrew Klofas

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
    associated documentation files (the "Software"), to deal in the Software without restriction, including
    without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
    following conditions:

    The above copyright notice and this permission notice shall be included in all copies or substantial
    portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
    LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
    EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
    IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
    USE OR OTHER DEALINGS IN THE SOFTWARE.
"""
import math
from typing import Dict, List

KICAD_HAPPY_COMMIT = "6b9767e19979cdef91631573753b1547efdbeab9"

C_0 = 2.998e8          # Speed of light in vacuum (m/s)


def dm_radiation_v_m(freq_hz: float, area_m2: float, current_a: float,
                     distance_m: float, ground_plane: bool = True) -> float:
    """Maximum far-field E from an electrically small current loop.

    E = K × f² × A × I / r

    where K = 1.316e-14 (free space) or 2.632e-14 (with ground plane image).

    Args:
        freq_hz: Frequency in Hz.
        area_m2: Loop area in m².
        current_a: Peak current in Amps.
        distance_m: Measurement distance in meters.
        ground_plane: If True, include ×2 ground plane image factor.

    Returns:
        Electric field in V/m.
    """
    if freq_hz <= 0 or distance_m <= 0:
        return 0.0
    # EQ-001: E = K × f² × A × I / r (differential-mode loop radiation)
    # Source: Ott "EMC Engineering" (Wiley, 2009) Eq. 6.4
    # Source: Paul "Introduction to EMC" (Wiley, 2006) Eq. 10.12
    # Verified: MSU EMC Lab Module 9 p.9-16 derives K=1.317e-14 (matches to 4 sig figs)
    # URL: https://www.egr.msu.edu/emrg/sites/default/files/content/module9_radiated_emissions.pdf
    k = 2.632e-14 if ground_plane else 1.316e-14
    return k * freq_hz**2 * area_m2 * current_a / distance_m




def cavity_resonance_hz(length_m: float, width_m: float,
                        epsilon_r: float, m: int, n: int) -> float:
    """Resonant frequency of a PCB parallel-plate cavity.

    f_mn = (c / (2√εr)) × √((m/L)² + (n/W)²)

    Args:
        length_m: Board length in meters.
        width_m: Board width in meters.
        epsilon_r: Relative permittivity of dielectric.
        m, n: Mode indices (integers, not both zero).

    Returns:
        Resonant frequency in Hz.
    """
    if m == 0 and n == 0:
        return 0.0
    v = C_0 / math.sqrt(epsilon_r)
    # EQ-006: f_mn = (c/2√εr) × √((m/L)² + (n/W)²) (PCB cavity resonance)
    # Source: Pozar "Microwave Engineering" (Wiley, 2011) Ch. 6
    # URL: https://learnemc.com/ext/calculators/cavity_resonance/pcb-res.html
    return (v / 2) * math.sqrt((m / length_m)**2 + (n / width_m)**2)


def board_cavity_resonances(length_m: float, width_m: float,
                            epsilon_r: float = 4.4,
                            max_freq_hz: float = 3e9,
                            max_modes: int = 10) -> List[Dict]:
    """Calculate all cavity resonance modes below max_freq_hz.

    Returns:
        List of dicts with keys: mode (m,n), freq_hz, freq_mhz.
        Sorted by frequency.
    """
    results = []
    for m in range(0, max_modes + 1):
        for n in range(0, max_modes + 1):
            if m == 0 and n == 0:
                continue
            f = cavity_resonance_hz(length_m, width_m, epsilon_r, m, n)
            if f <= max_freq_hz:
                results.append({
                    'mode': (m, n),
                    'freq_hz': f,
                    'freq_mhz': f / 1e6,
                })
    results.sort(key=lambda x: x['freq_hz'])
    return results


# ---------------------------------------------------------------------------
# Signal bandwidth and wavelength
# ---------------------------------------------------------------------------


def propagation_delay_ps_per_mm(epsilon_r: float = 4.4) -> float:
    """Propagation delay for microstrip in ps/mm.

    Uses effective dielectric constant for microstrip: εeff ≈ (εr + 1) / 2.
    Delay = 1 / v_phase = √εeff / c.

    For FR4 (εr=4.4): εeff ≈ 2.7, delay ≈ 5.48 ps/mm.
    For stripline (fully embedded): εeff = εr, delay ≈ 6.99 ps/mm.
    """
    # EQ-032: delay = √((εr+1)/2)/c (microstrip propagation delay)
    eps_eff = (epsilon_r + 1) / 2  # microstrip approximation
    v_phase = C_0 / math.sqrt(eps_eff)  # m/s
    return 1e12 / (v_phase * 1e3)  # ps/mm


def diff_pair_skew_ps(length_diff_mm: float, epsilon_r: float = 4.4) -> float:
    """Time skew from differential pair length mismatch.

    Args:
        length_diff_mm: Absolute length difference in mm.
        epsilon_r: Board dielectric constant.

    Returns:
        Time skew in picoseconds.
    """
    return abs(length_diff_mm) * propagation_delay_ps_per_mm(epsilon_r)


def diff_pair_cm_voltage(v_diff: float, skew_ps: float,
                         rise_time_ps: float) -> float:
    """Common-mode voltage generated by differential pair skew.

    V_CM = V_diff × Δt / (2 × T_rise)

    Ref: Ott, "EMC Engineering" Ch. 19; Johnson, "High-Speed Signal
    Propagation" Ch. 11.

    Args:
        v_diff: Differential signal amplitude in Volts.
        skew_ps: Intra-pair time skew in picoseconds.
        rise_time_ps: Signal rise time (10-90%) in picoseconds.

    Returns:
        Common-mode voltage in Volts.
    """
    if rise_time_ps <= 0:
        return 0.0
    return v_diff * skew_ps / (2 * rise_time_ps)


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------
