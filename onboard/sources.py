"""Sources d'images thermiques du code embarqué.

MLX90640Source : capteur réel (Raspberry Pi, bus I2C, bibliothèque adafruit-circuitpython-mlx90640).
    Câblage : SDA -> GPIO2 (broche 3), SCL -> GPIO3 (broche 5), 3,3 V, GND ; I2C à 400 kHz minimum
    (dtparam=i2c_arm_baudrate=1000000 dans /boot/firmware/config.txt pour 4 images/s).
UdpSource : images envoyées par la simulation (python -m sim, section « compagnon » de la config) :
    datagramme = b"MLX0" + longueur de l'en-tête (4 octets, gros-boutiste) + en-tête JSON + 768 float16.
    Permet de faire tourner EXACTEMENT le code du drone sur des images simulées.
"""
from __future__ import annotations

import json
import socket
import struct

import numpy as np

W, H = 32, 24


class MLX90640Source:
    def __init__(self, refresh_hz: int = 4):
        import board                                # bibliothèques Adafruit (Raspberry Pi uniquement)
        import busio
        import adafruit_mlx90640
        i2c = busio.I2C(board.SCL, board.SDA, frequency=1_000_000)
        self.mlx = adafruit_mlx90640.MLX90640(i2c)
        rates = {1: adafruit_mlx90640.RefreshRate.REFRESH_1_HZ, 2: adafruit_mlx90640.RefreshRate.REFRESH_2_HZ,
                 4: adafruit_mlx90640.RefreshRate.REFRESH_4_HZ, 8: adafruit_mlx90640.RefreshRate.REFRESH_8_HZ}
        self.mlx.refresh_rate = rates.get(refresh_hz, rates[4])
        self.buf = [0.0] * (W * H)

    def read(self):
        """(image °C 24 × 32, en-tête) ; bloquant jusqu'à la prochaine image."""
        self.mlx.getFrame(self.buf)
        return np.array(self.buf, np.float32).reshape(H, W), {}


class UdpSource:
    def __init__(self, bind: str = "0.0.0.0:5600", timeout_s: float = 2.0):
        host, port = bind.rsplit(":", 1)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, int(port)))
        self.sock.settimeout(timeout_s)

    def read(self):
        """(image °C, en-tête) ou (None, None) si rien n'arrive."""
        try:
            data, _ = self.sock.recvfrom(65535)
        except socket.timeout:
            return None, None
        if data[:4] != b"MLX0":
            return None, None
        n = struct.unpack(">I", data[4:8])[0]
        head = json.loads(data[8:8 + n].decode("utf-8"))
        img = np.frombuffer(data[8 + n:], np.float16).astype(np.float32).reshape(head.get("h", H), head.get("w", W))
        return img, head


def encode_frame(img: np.ndarray, head: dict) -> bytes:
    """Datagramme UdpSource (utilisé par la simulation pour diffuser les images d'un drone)."""
    h = json.dumps(dict(head, w=img.shape[1], h=img.shape[0])).encode("utf-8")
    return b"MLX0" + struct.pack(">I", len(h)) + h + img.astype(np.float16).tobytes()
