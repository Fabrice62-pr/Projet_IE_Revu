"""Météo et horloge : cycle jour/nuit réel (position du soleil à la latitude de la zone),
température et humidité diurnes, vent fluctuant avec rafales, pluie et neige, humidité des
combustibles morts et danger d'incendie.

Convention du vent : direction VERS laquelle il souffle, 0 = Est (+x), 90 = Sud (+z).
"""
from __future__ import annotations

import datetime as dt
import math
import random

DANGER = ["faible", "modéré", "élevé", "très élevé", "exceptionnel"]
PRECIP = {"bruine": 0.2, "pluie": 0.5, "averse": 0.8, "orage": 1.0}


def _clip01(v: float) -> float:
    return min(1.0, max(0.0, v))


class Weather:
    def __init__(self, cfg: dict, clock: dict, lat: float, lon: float, rng: random.Random):
        self.rng = rng
        self.lat, self.lon = lat, lon
        self.date = dt.date.fromisoformat(clock.get("date", "2026-07-15"))
        self.utc_offset = float(clock.get("utc_offset_h", 1))
        self.hour = float(clock.get("start_hour", 13.0))           # heure locale (0..24)
        self.day = 0

        self.t_min, self.t_max = float(cfg.get("temp_min", 15)), float(cfg.get("temp_max", 30))
        self.rh_min, self.rh_max = float(cfg.get("humidity_min", 20)), float(cfg.get("humidity_max", 60))
        self.base_speed = float(cfg.get("wind_speed", 5))
        self.base_dir = float(cfg.get("wind_dir_deg", 225)) % 360
        self.variability = float(cfg.get("wind_variability", 0.15))
        self.gust_factor = float(cfg.get("gust_factor", 1.4))
        self.days_since_rain = float(cfg.get("days_since_rain", 20))

        self._v = 0.0          # fluctuation relative de la vitesse (processus d'Ornstein-Uhlenbeck)
        self._d = 0.0          # fluctuation de direction (degrés)
        self.precip = None     # None | "bruine" | ... | "neige"
        self.precip_left = 0.0
        self.wetness = 0.0     # mouillage de surface 0..1 (pluie, neige)
        self.snow_cover = 0.0
        self.gust_now = 0.0
        self._update()

    # ------------------------------------------------------------- commandes
    def set_wind(self, speed: float, direction_deg: float) -> None:
        self.base_speed = max(0.0, float(speed))
        self.base_dir = float(direction_deg) % 360
        self._v = self._d = 0.0
        self._update()

    def start_precip(self, kind: str, duration_s: float) -> None:
        self.precip = kind
        self.precip_left = float(duration_s)

    def stop_precip(self) -> None:
        self.precip = None
        self.precip_left = 0.0

    def set_time(self, hour: float) -> None:
        self.hour = float(hour) % 24.0
        self._update()

    # ------------------------------------------------------------- évolution
    def step(self, dts: float) -> None:
        self.hour += dts / 3600.0
        while self.hour >= 24.0:
            self.hour -= 24.0
            self.day += 1
        # vent : fluctuations lentes (constante de temps ~2 min)
        k = min(1.0, dts / 120.0)
        self._v += -self._v * k + self.variability * math.sqrt(2 * k) * self.rng.gauss(0, 1)
        self._d += -self._d * k + 8.0 * math.sqrt(2 * k) * self.rng.gauss(0, 1)
        self._v = max(-0.6, min(0.8, self._v))
        # précipitations et séchage
        if self.precip:
            inten = PRECIP.get(self.precip, 0.5)
            self.wetness = _clip01(self.wetness + inten * dts / 600.0)
            if self.precip == "neige":
                self.snow_cover = _clip01(self.snow_cover + dts / 1800.0)
            self.days_since_rain = 0.0
            self.precip_left -= dts
            if self.precip_left <= 0:
                self.stop_precip()
        else:
            dry = (0.3 + max(0.0, self.temperature - 5) / 25.0) * (1.2 - self.humidity / 100.0) * (1 + self.wind_speed / 10)
            self.wetness = _clip01(self.wetness - dry * dts / 7200.0)
            if self.temperature > 2:
                self.snow_cover = _clip01(self.snow_cover - (self.temperature - 2) * dts / 36000.0)
            self.days_since_rain += dts / 86400.0
        self._update()

    def _update(self) -> None:
        h = self.hour
        if 6.0 <= h <= 15.0:
            f = (1 - math.cos(math.pi * (h - 6.0) / 9.0)) / 2
        else:
            t = (h - 15.0) % 24.0
            f = (1 + math.cos(math.pi * t / 15.0)) / 2
        t = self.t_min + (self.t_max - self.t_min) * f
        rh = self.rh_max - (self.rh_max - self.rh_min) * f
        if self.precip:
            t -= 4.0 if self.precip != "neige" else 10.0
            rh = max(rh, 92.0)
        rh = max(rh, 40.0 * self.wetness + rh * (1 - self.wetness))
        self.temperature = t
        self.humidity = min(100.0, rh)
        self.wind_speed = max(0.0, self.base_speed * (1 + self._v))
        self.wind_dir = (self.base_dir + self._d) % 360
        self.gust_now = self.wind_speed * self.gust_factor * (0.9 + 0.2 * self.rng.random())

    # ------------------------------------------------------------- grandeurs dérivées
    def sun_elevation(self) -> float:
        n = (self.date + dt.timedelta(days=self.day)).timetuple().tm_yday
        decl = math.radians(23.44) * math.sin(math.radians(360 / 365 * (284 + n)))
        solar_h = self.hour - self.utc_offset + self.lon / 15.0
        ha = math.radians(15 * (solar_h - 12))
        lat = math.radians(self.lat)
        s = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha)
        return math.degrees(math.asin(max(-1.0, min(1.0, s))))

    @property
    def is_night(self) -> bool:
        return self.sun_elevation() < -0.833

    def fuel_moisture(self) -> float:
        """Teneur en eau des combustibles morts fins (%), modèle simplifié."""
        fm = 2.0 + 0.22 * self.humidity - 0.04 * (self.temperature - 20.0)
        return max(2.0, min(40.0, fm + 30.0 * self.wetness))

    def danger(self) -> int:
        """Indice 0..4 (vent moyen, pas les fluctuations : comme les indices opérationnels)."""
        s = (0.35 * _clip01((self.temperature - 10) / 25) + 0.35 * _clip01((60 - self.humidity) / 50)
             + 0.2 * _clip01(self.base_speed / 12) + 0.1 * _clip01(self.days_since_rain / 30) - self.wetness)
        return max(0, min(4, int(_clip01(s) * 5)))

    def wind_vector(self) -> tuple[float, float]:
        a = math.radians(self.wind_dir)
        return math.cos(a) * self.wind_speed, math.sin(a) * self.wind_speed

    def clock(self) -> str:
        m = int(round(self.hour * 60)) % (24 * 60)
        return f"{m // 60:02d}:{m % 60:02d}"

    def state(self) -> dict:
        d = self.danger()
        return {
            "clock": self.clock(), "hour": round(self.hour, 3), "day": self.day,
            "date": (self.date + dt.timedelta(days=self.day)).isoformat(),
            "is_night": self.is_night, "sun_elevation": round(self.sun_elevation(), 1),
            "temperature": round(self.temperature, 1), "humidity": round(self.humidity),
            "wind_speed": round(self.wind_speed, 1), "wind_dir_deg": round(self.wind_dir),
            "wind_gust": round(self.gust_now, 1),
            "precipitation": self.precip or "aucune", "wetness": round(self.wetness, 2),
            "snow_cover": round(self.snow_cover, 2), "fuel_moisture": round(self.fuel_moisture(), 1),
            "fire_danger": d, "fire_danger_name": DANGER[d],
        }
