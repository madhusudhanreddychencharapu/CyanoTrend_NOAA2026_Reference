"""Hand-computed cases for the NOAA TM NOS NCCOS 366 (2026) CI corrections and mask rules:
clear water and invalid-Kd (Section 3.1, Eq. 7, Appendix C2), turbidity screen (Appendix D),
adjacency (Appendix B2) and mixed pixels (Appendix B2, Section 4.4.6)."""
import importlib.util
import unittest

AVAILABLE = all(importlib.util.find_spec(x) is not None for x in ("numpy", "netCDF4"))


def bands(**values):
    import numpy as np
    return {int(k[1:]): np.array([v], dtype=np.float32) for k, v in values.items()}


CLEAR = dict(r443=0.030, r490=0.028, r560=0.020, r620=0.006, r665=0.005, r709=0.004,
             r865=0.002, r885=0.002)


@unittest.skipUnless(AVAILABLE, "numpy/netCDF4 not installed")
class ClearWater(unittest.TestCase):
    def mask(self, **values):
        from cyanotrend.core.science import clear_water_mask
        return bool(clear_water_mask(bands(**values))[0])

    def test_clear_lake_is_set_to_non_detect(self):
        # kd = 0.7*(0.0055-0.002)/(0.029-0.002) = 0.091 < 0.31; ss560 = 0.0059 < 0.01
        self.assertTrue(self.mask(**CLEAR))

    def test_turbid_or_bloom_water_is_kept(self):
        # kd = 0.7*(0.0275-0.010)/(0.0225-0.010) = 0.98 > 0.31
        self.assertFalse(self.mask(r443=0.020, r490=0.025, r560=0.050, r620=0.030,
                                   r665=0.025, r709=0.040, r865=0.010, r885=0.010))

    def test_green_peak_is_kept(self):
        # Clear water but ss560 = 0.0259 >= 0.01 (algae green peak)
        self.assertFalse(self.mask(**{**CLEAR, "r560": 0.040}))

    def test_bright_nir_is_kept(self):
        # rho865 above rho490, rho665 and rho709 (floating material). rho885 is bright so the
        # invalid-Kd rule (rho885 < 0.005) does not apply and only the NIR test decides.
        self.assertFalse(self.mask(**{**CLEAR, "r865": 0.0295, "r885": 0.02}))

    def test_invalid_kd_in_dark_water_is_non_detect(self):
        # blue half (0.001 - 0.002) < 0: Kd invalid; rho885 = 0.001 < 0.005 -> clear (Appendix C2 p. 69)
        dark = dict(r443=0.001, r490=0.001, r560=0.001, r620=0.003, r665=0.003, r709=0.001,
                    r865=0.002, r885=0.001)
        self.assertTrue(self.mask(**dark))

    def test_invalid_kd_with_bright_885_is_kept(self):
        dark = dict(r443=0.001, r490=0.001, r560=0.001, r620=0.003, r665=0.003, r709=0.001,
                    r865=0.002, r885=0.020)
        self.assertFalse(self.mask(**dark))

    def test_kd_formula_is_invalid_when_a_half_is_negative(self):
        import numpy as np
        from cyanotrend.core.science import kd_rhos
        blue_over = kd_rhos(np.array([0.001]), np.array([0.001]), np.array([0.003]),
                            np.array([0.003]), np.array([0.002]))
        self.assertTrue(np.isnan(blue_over[0]))

    def test_threshold_is_published_value(self):
        from cyanotrend.core import settings
        self.assertEqual(settings.CI_CLEAR_WATER_KD_MAX, 0.31)
        self.assertEqual(settings.CI_INVALID_KD_RHOS885_MAX, 0.005)
        self.assertAlmostEqual(settings.CI_DETECTION_LIMIT, 6.68e-5, places=7)


@unittest.skipUnless(AVAILABLE, "numpy/netCDF4 not installed")
class TurbidityScreen(unittest.TestCase):
    def screen(self, **values):
        from cyanotrend.core.science import turbidity_screen_mask
        return bool(turbidity_screen_mask(bands(**values))[0])

    def test_ss620_positive_is_screened(self):
        # ss620 = 0.06-0.05 + (0.05-0.02)*60/105 > 0
        self.assertTrue(self.screen(r560=0.050, r620=0.060, r665=0.020))

    def test_red_brighter_than_green_is_screened(self):
        # rho560 (0.020) < rho620 (0.030)
        self.assertTrue(self.screen(r560=0.020, r620=0.030, r665=0.020))

    def test_clear_water_is_not_screened(self):
        self.assertFalse(self.screen(**CLEAR))


@unittest.skipUnless(AVAILABLE, "numpy/netCDF4 not installed")
class MixedPixels(unittest.TestCase):
    BASE = dict(r443=0.20, r490=0.20, r560=0.20, r620=0.20, r665=0.20, r681=0.20,
                r709=0.20, r754=0.20, r865=0.20, r885=0.20)

    def masks(self, rhos_510=0.20, **values):
        import numpy as np
        from cyanotrend.core.science import mixed_pixel_masks
        spec = {**self.BASE, **values}
        r = bands(**spec)
        r510 = None if rhos_510 is None else np.array([rhos_510], dtype=np.float32)
        out = mixed_pixel_masks(r, r510)
        return {k: bool(v[0]) for k, v in out.items()}

    def test_land_water_mixed(self):
        # rho885 above rho620, rho709, rho754 and 0.01
        self.assertTrue(self.masks(r620=0.02, r709=0.02, r754=0.02, r885=0.05)["land_water"])

    def test_dry_lake_bed(self):
        # rho620 > rho560, rho560 > 0.15, rho885 > 0.15
        self.assertTrue(self.masks(r620=0.30, r560=0.20, r885=0.20)["dry_lake"])

    def test_snow_ice_needs_510_band(self):
        # TM 366 snow/ice test includes rho510 and defines no fallback: no silent skip.
        with self.assertRaises(ValueError):
            self.masks(rhos_510=None, r865=0.30, r885=0.20)

    def test_snow_ice_flagged_with_510_band(self):
        # mdsi = (0.30-0.20)/(0.30+0.20) = 0.2 > 0.01, rho885 > 0.15, visible bands flat (cv = 0)
        self.assertTrue(self.masks(rhos_510=0.20, r865=0.30, r885=0.20)["snow_ice"])

    def test_clear_water_is_not_mixed(self):
        out = self.masks(rhos_510=0.005, **{k: v for k, v in CLEAR.items()})
        self.assertFalse(out["land_water"])
        self.assertFalse(out["dry_lake"])
        self.assertFalse(out["snow_ice"])


@unittest.skipUnless(AVAILABLE, "numpy/netCDF4 not installed")
class Adjacency(unittest.TestCase):
    def test_positive_ci_with_negative_mci_is_flagged(self):
        import numpy as np
        from cyanotrend.core.science import ci_adjacency_mask, mci_index
        r665, r681, r709, r754 = 0.030, 0.020, 0.015, 0.010
        ss681 = np.array([r681 - r665 - (r709 - r665) * 16 / 44])   # CI = -ss681 = 0.0045
        mci = mci_index(np.array([r681]), np.array([r709]), np.array([r754]))  # -0.0012
        self.assertLess(mci[0], 0)
        self.assertTrue(ci_adjacency_mask(ss681, np.array([False]), mci)[0])
        # After the clear-water correction CI is 0, so no adjacency flag.
        self.assertFalse(ci_adjacency_mask(ss681, np.array([True]), mci)[0])


if __name__ == "__main__":
    unittest.main()
