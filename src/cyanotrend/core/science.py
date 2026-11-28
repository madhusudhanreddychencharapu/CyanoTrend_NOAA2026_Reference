"""Science functions selected from the v2.6.8 reference implementation.

See docs/SCIENCE_PARITY.md for the source audit and operational adaptations.
"""

from __future__ import annotations
from typing import Any, Iterable
import warnings
import netCDF4
import numpy as np
from . import settings as _m_settings


def to_float(values: Any) -> np.ndarray:
    return np.ma.asarray(values).filled(np.nan).astype(np.float32, copy=False)


def product_wavelength(name: str) -> float:
    match = _m_settings.PRODUCT_PATTERN.match(name)
    if not match:
        raise ValueError(f"Cannot parse wavelength from product name: {name}")
    return float(match.group("wavelength"))


def nearest_product(
    variables: Iterable[str], prefix: str, target: float, tolerance_nm: float = 12.0
) -> str:
    candidates = []
    for name in variables:
        if not name.startswith(prefix + "_"):
            continue
        try:
            wavelength = product_wavelength(name)
        except ValueError:
            continue
        candidates.append((abs(wavelength - target), name))
    if not candidates or min(candidates)[0] > tolerance_nm:
        raise KeyError(f"No {prefix} product within {tolerance_nm} nm of {target}")
    return min(candidates)[1]


def decode_flag_metadata(variable: netCDF4.Variable) -> dict[str, np.uint32]:
    meanings = str(getattr(variable, "flag_meanings", "")).replace(",", " ").split()
    masks = np.asarray(getattr(variable, "flag_masks", []), dtype=np.uint32).ravel()
    if len(meanings) != len(masks):
        raise RuntimeError(
            "l2_flags flag_meanings and flag_masks metadata do not align"
        )
    return {meaning.upper(): np.uint32(mask) for meaning, mask in zip(meanings, masks)}


def flag_is_set(
    flags: np.ndarray, flag_map: dict[str, np.uint32], name: str
) -> np.ndarray:
    mask = flag_map.get(name.upper())
    if mask is None:
        return np.zeros(flags.shape, dtype=bool)
    return flags.astype(np.uint32, copy=False) & mask != 0


def locate_l2_flags(root: netCDF4.Dataset) -> netCDF4.Variable:
    for group_name in ("geophysical_data", "navigation_data"):
        group = root.groups.get(group_name)
        if group is not None and "l2_flags" in group.variables:
            return group.variables["l2_flags"]
    if "l2_flags" in root.variables:
        return root.variables["l2_flags"]
    raise KeyError("l2_flags is absent from the L2 file")


def ci_family(
    r620: np.ndarray,
    r665: np.ndarray,
    r681: np.ndarray,
    r709: np.ndarray,
    wavelengths: tuple[float, float, float, float] = (620.0, 665.0, 681.0, 709.0),
    detection_limit: float = _m_settings.CI_DETECTION_LIMIT,
    ss681_max: float = 0.0,
    ss665_min: float = 0.0,
) -> dict[str, np.ndarray]:
    """Two-stage CI family with explicit, tunable spectral gates."""
    r620, r665, r681, r709 = [
        np.asarray(array, dtype=np.float32) for array in (r620, r665, r681, r709)
    ]
    w620, w665, w681, w709 = map(float, wavelengths)
    finite = (
        np.isfinite(r620) & np.isfinite(r665) & np.isfinite(r681) & np.isfinite(r709)
    )
    ss681 = r681 - r665 - (r709 - r665) * ((w681 - w665) / (w709 - w665))
    ss665 = r665 - r620 - (r681 - r620) * ((w665 - w620) / (w681 - w620))
    ss681 = np.where(finite, ss681, np.nan).astype(np.float32)
    ss665 = np.where(finite, ss665, np.nan).astype(np.float32)
    candidate = finite & (ss681 < float(ss681_max))
    ci = np.where(candidate, -ss681, np.nan).astype(np.float32)
    detection = candidate & (ss665 > float(ss665_min)) & (ci > float(detection_limit))
    return {
        "SS_681": ss681,
        "SS_665": ss665,
        "CI": ci,
        "CI_cyano": np.where(detection, ci, np.nan).astype(np.float32),
        "finite": finite,
        "ci_candidate": candidate,
        "ci_detection": detection,
    }


def ndci_index(red: np.ndarray, red_edge: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    red = np.asarray(red, dtype=np.float32)
    red_edge = np.asarray(red_edge, dtype=np.float32)
    denominator = red_edge + red
    valid = np.isfinite(red) & np.isfinite(red_edge) & (np.abs(denominator) > 1e-08)
    result = np.full(red.shape, np.nan, dtype=np.float32)
    np.divide(red_edge - red, denominator, out=result, where=valid)
    return (result, valid)


def _spectral_line_height(center, left, right, wl_center, wl_left, wl_right):
    center = np.asarray(center, dtype=float)
    left = np.asarray(left, dtype=float)
    right = np.asarray(right, dtype=float)
    baseline = left + (right - left) * (
        (float(wl_center) - float(wl_left)) / (float(wl_right) - float(wl_left))
    )
    return center - baseline


def additional_olci_indices(
    rhos: dict[int, np.ndarray], wavelengths: dict[int, float] | None = None
):
    """Compute production OLCI bloom indices from Rayleigh-corrected rhos.

    MPH: maximum peak height among ~681/~709/~754 nm above a common 665--~885 nm baseline.
    FAI: OLCI-adapted floating-algae index (AFAI form), 754 nm above the 665--865 nm baseline.
         This is not the original Hu SWIR-based FAI because OLCI has no suitable SWIR band.
    """
    need = (665, 681, 709, 754, 865, 885)
    missing = [w for w in need if w not in rhos]
    if missing:
        raise KeyError(f"Missing rhos bands required for MPH/FAI: {missing}")
    wl = {w: float((wavelengths or {}).get(w, w)) for w in need}
    finite = {w: np.isfinite(rhos[w]) for w in need}
    fai = _spectral_line_height(
        rhos[754], rhos[665], rhos[865], wl[754], wl[665], wl[865]
    )
    fai_valid = finite[754] & finite[665] & finite[865]
    mph_candidates = []
    mph_valid_components = []
    for peak in (681, 709, 754):
        h = _spectral_line_height(
            rhos[peak], rhos[665], rhos[885], wl[peak], wl[665], wl[885]
        )
        v = finite[peak] & finite[665] & finite[885]
        mph_candidates.append(np.where(v, h, np.nan))
        mph_valid_components.append(v)
    stack = np.stack(mph_candidates, axis=0)
    with np.errstate(all="ignore"):
        mph = np.nanmax(stack, axis=0)
    mph_valid = np.logical_or.reduce(mph_valid_components) & np.isfinite(mph)
    peak_waves = np.asarray([wl[681], wl[709], wl[754]], dtype=np.float32)
    safe = np.where(np.isfinite(stack), stack, -np.inf)
    peak_idx = np.argmax(safe, axis=0)
    mph_peak_nm = peak_waves[peak_idx]
    mph_peak_nm[~mph_valid] = np.nan
    return {
        "MPH": mph,
        "MPH_valid": mph_valid,
        "MPH_peak_nm": mph_peak_nm,
        "FAI": fai,
        "FAI_valid": fai_valid,
    }


def habs_cloud_mask(
    rhos: dict[int, np.ndarray],
    cloud_albedo: np.ndarray | None = None,
    threshold: float = _m_settings.HABS_CLOUD_THRESHOLD,
) -> np.ndarray:
    """Cloud mask v1.3 of NOAA TM NOS NCCOS 366 (2026), Appendix B2 pp. 61-62.

    Steps, as printed in TM 366 (cldalb = cloud_albedo, cldtmp = working albedo):
      1. turbidity signal = (r620 + r665 + r681) - 3*r442
                            - (r754 - r442)/(754 - 442) * (620 + 665 + 681 - 3*442)
      2. cldtmp = cldalb, with rhos_865 where cldalb is NaN (only NaN is switched);
         cldtmp = cldalb - 3*signal where signal > 0; cloud if cldtmp > 0.08
      3. not cloud if (r754 + r709) > (r443 + r490) and cldalb < 0.1
      4. not cloud if (r754 + r709) - (r665 + r681) > 0.01 and cldtmp < 0.15
      5. not cloud if ((r754 + r709) - (r665 + r681)) / cldtmp > 0.1
      6. cloud if r665 > 0.1 and cldalb > 0.15
      7. cloud if r865 - cldalb > 0.25 (glint)

    rhos keys: 443, 490, 560, 620, 665, 681, 709, 754, 865 (Rayleigh-corrected).
    The 442 constants in steps 1 and 5 are TM 366's; the array is the same OLCI
    Oa3 band (442.5 nm) as rho443. A NaN cloud_albedo in steps 3, 6 and 7 stays NaN
    and is never cloud by those tests. Production code always supplies cloud_albedo
    (compact.py requires it); passing None is a direct-call convenience that behaves
    as all-NaN.
    """
    r = {w: np.asarray(rhos[w], dtype=np.float32) for w in
         (443, 490, 560, 620, 665, 681, 709, 754, 865)}
    shape = r[865].shape
    cldalb = (np.full(shape, np.nan, np.float32) if cloud_albedo is None
              else np.asarray(cloud_albedo, dtype=np.float32))
    with np.errstate(invalid="ignore", divide="ignore"):
        signal = (r[620] + r[665] + r[681]) - 3.0 * r[443] - (r[754] - r[443]) / (
            754.0 - 442.0
        ) * (620.0 + 665.0 + 681.0 - 3.0 * 442.0)
        cldtmp = np.where(np.isnan(cldalb), r[865], cldalb)
        cldtmp = np.where(signal > 0.0, cldalb - 3.0 * signal, cldtmp)
        cloud = cldtmp > float(threshold)
        edge = r[754] + r[709]
        excess = edge - (r[665] + r[681])
        cloud &= ~((edge > r[443] + r[490]) & (cldalb < 0.1))
        cloud &= ~((excess > 0.01) & (cldtmp < 0.15))
        cloud &= ~((excess / cldtmp) > 0.1)
        cloud |= (r[665] > 0.1) & (cldalb > 0.15)
        cloud |= (r[865] - cldalb) > 0.25
    return cloud


def physical_valid_range(variable: netCDF4.Variable) -> tuple[float, float]:
    """valid_min/valid_max of an L2 variable in physical units (unpacked)."""
    def unpack(value):
        scale = float(getattr(variable, "scale_factor", 1.0))
        offset = float(getattr(variable, "add_offset", 0.0))
        return float(np.asarray(value).ravel()[0]) * scale + offset
    vmin = unpack(variable.valid_min) if hasattr(variable, "valid_min") else -np.inf
    vmax = unpack(variable.valid_max) if hasattr(variable, "valid_max") else np.inf
    if hasattr(variable, "valid_range"):
        lo, hi = np.asarray(variable.valid_range).ravel()[:2]
        vmin, vmax = unpack(lo), unpack(hi)
    return (vmin, vmax)


def kd_rhos(r442, r490, r_red_a, r_red_b, r865):
    """MERIS/OLCI Kd proxy, NOAA TM NOS NCCOS 366 (2026) Eq. 7 with Appendix C2 p. 68.

    kd = 0.7 * ((red_a + red_b)/2 - r865) / ((r442 + r490)/2 - r865)
    Kd is invalid (NaN) when either half is negative ("over-corrected").
    """
    blue = (np.asarray(r442, dtype=float) + np.asarray(r490, dtype=float)) / 2.0
    red = (np.asarray(r_red_a, dtype=float) + np.asarray(r_red_b, dtype=float)) / 2.0
    r865 = np.asarray(r865, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        kd = 0.7 * ((red - r865) / (blue - r865))
        over_corrected = ((red - r865) < 0.0) | ((blue - r865) < 0.0)
        return np.where(over_corrected, np.nan, kd)


def clear_water_mask(
    rhos: dict[int, np.ndarray], kd_max: float = _m_settings.CI_CLEAR_WATER_KD_MAX
) -> np.ndarray:
    """Pixels whose CI must be set to non-detect because they are clear water.

    NOAA TM NOS NCCOS 366 (2026): Section 3.1 p. 17, Eq. 7 p. 22, Appendix C2 pp. 68-69.
      kd     = Eq. 7 Kd (invalid when a half is negative); kd_709 uses rho620 and
               rho709 for the red part and replaces kd where it is larger
      ss560  = r560 - r442 + (r442 - r620) * (560 - 442) / (620 - 442)
      clear  = kd < 0.31 & (r865 <= r490 | r865 <= r665 | r865 <= r709) & ss560 < 0.01
      invalid-Kd rule: kd invalid and rho885 < 0.005 -> clear water (Appendix C2 p. 69)
    rhos keys: 443 (OLCI Oa3, 442.5 nm), 490, 560, 620, 665, 709, 865, 885.
    """
    r = {w: np.asarray(rhos[w], dtype=float)
         for w in (443, 490, 560, 620, 665, 709, 865, 885)}
    kd = kd_rhos(r[443], r[490], r[620], r[665], r[865])
    kd_709 = kd_rhos(r[443], r[490], r[620], r[709], r[865])
    with np.errstate(invalid="ignore"):
        kd = np.where(kd_709 > kd, kd_709, kd)
        ss560 = r[560] - r[443] + (r[443] - r[620]) * (560.0 - 442.0) / (620.0 - 442.0)
        nir_not_brightest = (r[865] <= r[490]) | (r[865] <= r[665]) | (r[865] <= r[709])
        clear = (kd < float(kd_max)) & nir_not_brightest & (ss560 < 0.01)
        invalid_kd_dark = np.isnan(kd) & (r[885] < float(_m_settings.CI_INVALID_KD_RHOS885_MAX))
        return clear | invalid_kd_dark


def turbidity_screen_mask(rhos: dict[int, np.ndarray]) -> np.ndarray:
    """Highly turbid water screen, NOAA TM NOS NCCOS 366 (2026) Section 3.1 p. 17
    and Appendix D p. 69 (OLCI/MERIS turbidity correction).

    ss620 = r620 - r560 + (r560 - r665) * (620 - 560) / (665 - 560)
    CI is set to non-detect where ss620 > 0 or r560 < r620.
    """
    r560 = np.asarray(rhos[560], dtype=float)
    r620 = np.asarray(rhos[620], dtype=float)
    r665 = np.asarray(rhos[665], dtype=float)
    with np.errstate(invalid="ignore"):
        ss620 = r620 - r560 + (r560 - r665) * (620.0 - 560.0) / (665.0 - 560.0)
        return (ss620 > 0.0) | (r560 < r620)


def mixed_pixel_masks(
    rhos: dict[int, np.ndarray],
    rhos_510: np.ndarray,
    dry_lake_rhos560_min: float = _m_settings.MIXED_DRY_LAKE_RHOS560_MIN,
) -> dict[str, np.ndarray]:
    """Land/water-mixed, dry lake bed and snow/ice pixels, NOAA TM NOS NCCOS 366 (2026):
    Appendix B2 p. 62 (Mixed Pixel Mask v1.1, dry lake, snow/ice), Eq. 27 p. 38 (MDSI),
    Section 4.4.6 p. 41. Appendix B2 is the OLCI implementation the TM names for
    sensor-specific tests, so its dry-lake threshold (0.15) is used, not Eq. 20 (0.015).
      land_water = r885 > r620 & r885 > r709 & r885 > r754 & r885 > 0.01
      dry_lake   = r620 > r560 & r560 > dry_lake_rhos560_min & r885 > 0.15
      snow_ice   = mdsi > 0.01 & r885 > 0.15 & cv < 0.1
                   mdsi = (r865 - r885)/(r865 + r885)
                   cv   = nanstd/nanmean over r443, r490, r510, r560, r620, r665, r681
    rhos_510 is required: the TM snow/ice test includes it and the TM gives no fallback.
    rhos keys: 443, 490, 560, 620, 665, 681, 709, 754, 865, 885.
    """
    if rhos_510 is None:
        raise ValueError("rhos_510 is required for the TM 366 snow/ice mixed-pixel test")
    r = {w: np.asarray(rhos[w], dtype=float)
         for w in (443, 490, 560, 620, 665, 681, 709, 754, 865, 885)}
    with np.errstate(invalid="ignore", divide="ignore"):
        land_water = ((r[885] > r[620]) & (r[885] > r[709]) & (r[885] > r[754])
                      & (r[885] > 0.01))
        dry_lake = ((r[620] > r[560]) & (r[560] > float(dry_lake_rhos560_min))
                    & (r[885] > 0.15))
    visible = np.stack([r[443], r[490], np.asarray(rhos_510, dtype=float),
                        r[560], r[620], r[665], r[681]])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        with np.errstate(invalid="ignore", divide="ignore"):
            cv = np.nanstd(visible, axis=0) / np.nanmean(visible, axis=0)
            mdsi = (r[865] - r[885]) / (r[865] + r[885])
            snow_ice = (mdsi > 0.01) & (r[885] > 0.15) & (cv < 0.1)
    return {"land_water": land_water, "dry_lake": dry_lake, "snow_ice": snow_ice}


def mci_index(r681, r709, r754) -> np.ndarray:
    """Maximum Chlorophyll Index, NOAA TM NOS NCCOS 366 (2026) Section 3.2, Eq. 5
    (Gower et al. 1999): height of rho709 above the 681-754 nm baseline."""
    r681, r709, r754 = (np.asarray(a, dtype=float) for a in (r681, r709, r754))
    return r709 - r681 - (r754 - r681) * (709.0 - 681.0) / (754.0 - 681.0)


def ci_adjacency_mask(ss681: np.ndarray, clear_water: np.ndarray, mci: np.ndarray) -> np.ndarray:
    """NOAA TM NOS NCCOS 366 (2026) Section 3.2 / Appendix B2 adjacency flag:
    CI (after the clear-water correction) > 0 while MCI < 0."""
    with np.errstate(invalid="ignore"):
        ci = np.where(clear_water, 0.0, -np.asarray(ss681, dtype=float))
        return (ci > 0.0) & (np.asarray(mci) < 0.0)
