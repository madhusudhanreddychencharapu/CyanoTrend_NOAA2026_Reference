"""Hand-computed cases for the cloud mask v1.3 of NOAA TM NOS NCCOS 366 (2026), Appendix B2 pp. 61-62."""
import importlib.util
import unittest

AVAILABLE = all(importlib.util.find_spec(x) is not None for x in ("numpy", "netCDF4"))
WAVES = (443, 490, 560, 620, 665, 681, 709, 754, 865)


def spectrum(values, cloud_albedo):
    import numpy as np
    rhos = {w: np.array([v], dtype=np.float32) for w, v in zip(WAVES, values)}
    return rhos, np.array([cloud_albedo], dtype=np.float32)


@unittest.skipUnless(AVAILABLE, "numpy/netCDF4 not installed")
class HabsCloud(unittest.TestCase):
    def mask(self, values, cloud_albedo, **kw):
        from cyanotrend.core.science import habs_cloud_mask
        rhos, ca = spectrum(values, cloud_albedo)
        return bool(habs_cloud_mask(rhos, ca, **kw)[0])

    def test_bright_flat_cloud(self):
        self.assertTrue(self.mask([0.30] * 9, 0.30))

    def test_turbid_water_is_not_cloud(self):
        # rho865 = 0.035 would be CLDICE (> 0.027); the turbidity signal removes it (step 2).
        self.assertFalse(self.mask([0.03, 0.04, 0.06, 0.07, 0.07, 0.068, 0.06, 0.04, 0.035], 0.035))

    def test_scum_exception_step5(self):
        # Raw albedo 0.12 > 0.08, but (754+709 - 665-681)/corrected > 0.1 un-flags it (step 5).
        self.assertFalse(self.mask([0.04, 0.05, 0.09, 0.06, 0.06, 0.055, 0.12, 0.14, 0.12], 0.12))

    def test_high_glint(self):
        self.assertTrue(self.mask([0.02, 0.02, 0.02, 0.01, 0.01, 0.01, 0.01, 0.01, 0.30], 0.02))

    def test_negative_band_follows_tm366_without_exemption(self):
        # TM 366 has no "negative reflectance is never cloud" exemption: step 6 flags it.
        self.assertTrue(self.mask([-0.01] + [0.30] * 8, 0.30))

    def test_missing_cloud_albedo_uses_rhos865(self):
        self.assertTrue(self.mask([0.30] * 9, float("nan")))

    def test_negative_cloud_albedo_is_not_replaced_by_rhos865(self):
        # TM 366 switches to rhos_865 only where cloud_albedo is NaN. rho865 = 0.10 would
        # be cloud (> 0.08) if it were used, but the negative cldtmp = -0.05 stays water.
        self.assertFalse(self.mask([0.02] * 8 + [0.10], -0.05))


if __name__ == "__main__":
    unittest.main()
