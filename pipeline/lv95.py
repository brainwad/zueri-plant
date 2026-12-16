"""Swiss LV95 (EPSG:2056) <-> WGS84 conversion (rigorous oblique Mercator + datum shift)."""
import math

import numpy as np

A_BES = 6377397.155
E2_BES = 0.006674372230614
E_BES = math.sqrt(E2_BES)
PHI0 = math.radians(46 + 57 / 60 + 8.66 / 3600)
LAM0 = math.radians(7 + 26 / 60 + 22.50 / 3600)
R = A_BES * math.sqrt(1 - E2_BES) / (1 - E2_BES * math.sin(PHI0) ** 2)
ALPHA = math.sqrt(1 + E2_BES / (1 - E2_BES) * math.cos(PHI0) ** 4)
B0 = math.asin(math.sin(PHI0) / ALPHA)
K = (math.log(math.tan(math.pi / 4 + B0 / 2)) - ALPHA * math.log(math.tan(math.pi / 4 + PHI0 / 2)) +
     ALPHA * E_BES / 2 * math.log((1 + E_BES * math.sin(PHI0)) / (1 - E_BES * math.sin(PHI0))))
DX, DY, DZ = 674.374, 15.056, 405.346
A_WGS = 6378137.0
F_WGS = 1 / 298.257223563
E2_WGS = F_WGS * (2 - F_WGS)


def lv95_to_wgs84(e, n, h=0.0):
  """Vectorised; e, n arrays (metres). Returns (lon, lat) in degrees."""
  e = np.asarray(e, dtype=np.float64)
  n = np.asarray(n, dtype=np.float64)
  y = e - 2600000.0
  x = n - 1200000.0
  lb = y / R
  bb = 2 * (np.arctan(np.exp(x / R)) - math.pi / 4)
  b = np.arcsin(math.cos(B0) * np.sin(bb) + math.sin(B0) * np.cos(bb) * np.cos(lb))
  l = np.arctan(np.sin(lb) / (math.cos(B0) * np.cos(lb) - math.sin(B0) * np.tan(bb)))
  lam = LAM0 + l / ALPHA
  phi = b.copy()
  for _ in range(8):
    s = ((np.log(np.tan(math.pi / 4 + b / 2)) - K) / ALPHA +
         E_BES * np.log(np.tan(math.pi / 4 + np.arcsin(E_BES * np.sin(phi)) / 2)))
    phi = 2 * np.arctan(np.exp(s)) - math.pi / 2
  # Bessel geographic -> geocentric, shift, -> WGS84 geographic
  nu = A_BES / np.sqrt(1 - E2_BES * np.sin(phi) ** 2)
  gx = (nu + h) * np.cos(phi) * np.cos(lam) + DX
  gy = (nu + h) * np.cos(phi) * np.sin(lam) + DY
  gz = (nu * (1 - E2_BES) + h) * np.sin(phi) + DZ
  lon = np.arctan2(gy, gx)
  p = np.hypot(gx, gy)
  lat = np.arctan2(gz, p * (1 - E2_WGS))
  for _ in range(5):
    nu2 = A_WGS / np.sqrt(1 - E2_WGS * np.sin(lat) ** 2)
    hh = p / np.cos(lat) - nu2
    lat = np.arctan2(gz, p * (1 - E2_WGS * nu2 / (nu2 + hh)))
  return np.degrees(lon), np.degrees(lat)
