# -*- coding: utf-8 -*-
"""
Prueba de la camara del arma con 4 LUCES rojas (programa aparte: no usa ni cambia el simulador).

Firmware: firmware_esp32/camara_4luces (la placa envia la imagen JPEG; aqui se detectan las luces).
Muestra la imagen real de la camara, las luces encontradas, las 4 esquinas elegidas y la mira en una
pantalla chica. Los ajustes se guardan en prueba_4luces.json (en esta carpeta).

Uso: python\\pythonw.exe prueba_4luces\\prueba_4luces.py   (o Prueba-4-luces.bat)
"""
import binascii
import io
import itertools
import json
import math
import os
import struct
import threading
import time
import tkinter as tk
from tkinter import ttk

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageTk

AQUI = os.path.dirname(os.path.abspath(__file__))
import sys
import traceback
if sys.stderr is None or sys.stdout is None:          # pythonw: sin consola, los errores van a un archivo
    _log = open(os.path.join(AQUI, "prueba_4luces_errores.log"), "a", encoding="utf-8", buffering=1)
    sys.stderr = sys.stdout = _log
    print(time.strftime("\n%Y-%m-%d %H:%M:%S inicio") if "time" in globals() else "\ninicio")
CONFIG = os.path.join(AQUI, "prueba_4luces.json")
DEFECTO = {
    "tamano": 320, "zoom": 1, "calidad": 10, "pll": 80,
    "exposicion": 300, "ganancia": 8,
    "umbral": 90, "diferencia": 30, "contraste": 25, "juntar_px": 5, "area_min": 3, "tam_max": 0.12,
    "invertir_x": False, "invertir_y": True,
    "voltear_v": False, "voltear_h": False,   # girar la imagen al recibirla (se ve derecha; las cuentas se ajustan solas)
    # donde esta cada luz en la pantalla (u, v: 0..1 = imagen proyectada; fuera de la imagen = <0 o >1)
    # orden: arriba-izquierda, arriba-derecha, abajo-derecha, abajo-izquierda (de la PARED)
    "esquinas": [[-0.053, 0.003], [1.107, -0.06], [1.122, 0.96], [-0.062, 0.927]],
    "aspecto": 1.6,
    "canon": [0.0, 0.0],     # hacia donde apunta el canon en la imagen (fraccion del ancho/alto desde el centro)
    "fijas": [],             # luces fijas aprendidas (reflejos de la placa): [x, y, radio] en px de la imagen
    # zona de la imagen (x0, y0, x1, y1 en una imagen de 640 de ancho, ya volteada) donde una parte del fusil
    # refleja los LEDs de la pared: lo que aparece ahi no cuenta como LED. [] = sin zona.
    "zona_reflejos": [],     # probada [200, 60, 350, 145]: no mejora (tapa el LED real a veces); ver informe A2
    "grabar_al_abrir": True, # graba cada cuadro (JPEG) y lo detectado en grabaciones\fecha\ para revisarlo despues
}
GRABACIONES = os.path.join(AQUI, "grabaciones")
GRABAR_MAX_S = 600           # una grabacion dura como maximo 10 minutos


class Grabadora(object):
    """Cada cuadro de la camara (JPEG tal cual llega) + una linea en registro.csv con lo detectado y el gatillo."""
    def __init__(self):
        self.carpeta, self.f, self.n, self.t0 = None, None, 0, 0.0

    def empezar(self, c):
        self.carpeta = os.path.join(GRABACIONES, time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(self.carpeta, exist_ok=True)
        with open(os.path.join(self.carpeta, "ajustes.json"), "w", encoding="utf-8") as g:
            json.dump(c, g, indent=1)
        self.f = open(os.path.join(self.carpeta, "registro.csv"), "w", encoding="utf-8")
        self.f.write("n;t;evento;luces x,y,area,ancho,alto,descartada;esquinas x,y (AI,AD,BD,BI);visibles;mira u,v\n")
        self.n, self.t0 = 0, time.time()

    def activa(self):
        if self.f and time.time() - self.t0 > GRABAR_MAX_S:
            self.parar()
        return self.f is not None

    def cuadro(self, jpeg, luces, esq, vis, mira):
        if not self.activa():
            return
        self.n += 1
        with open(os.path.join(self.carpeta, "%06d.jpg" % self.n), "wb") as g:
            g.write(jpeg)
        self.f.write("%d;%.3f;cuadro;%s;%s;%s;%s\n" % (
            self.n, time.time() - self.t0,
            "|".join("%.1f,%.1f,%d,%d,%d,%d" % (l[0], l[1], l[2], l[3], l[4], int(l[5])) for l in luces),
            "|".join("%.1f,%.1f" % (q[0], q[1]) for q in esq) if esq else "",
            "".join("1" if v else "0" for v in vis) if vis else "",
            "%.4f,%.4f" % mira if mira else ""))
        if time.time() - getattr(self, "t_flush", 0) >= 1.0:
            # al disco cada segundo: si el programa se cierra de golpe no se pierde el final (supervisor A3)
            self.f.flush()
            self.t_flush = time.time()

    def evento(self, texto):
        if self.activa():
            self.f.write("%d;%.3f;%s;;;;\n" % (self.n, time.time() - self.t0, texto))
            self.f.flush()

    def parar(self):
        if self.f:
            self.f.close()
        self.f = None


def leer_config():
    c = dict(DEFECTO)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            c.update({k: v for k, v in json.load(f).items() if k in DEFECTO})
    except Exception:
        pass
    return c


def guardar_config(c):
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=1)


# ------------------------------------------------------------------ placa
class Placa(object):
    def __init__(self):
        self.ser = None
        self.puerto = None
        self.cuadro = None          # ultimo JPEG (se descartan los viejos: sin atraso)
        self.n_cuadros = 0
        self.estado = {}
        self.hola = ""
        self.eventos = []           # ("apretado"/"suelto", t)
        self.error = ""
        self._parar = threading.Event()
        self._lock = threading.Lock()

    def conectar(self):
        import serial
        from serial.tools import list_ports
        ps = [p.device for p in list_ports.comports() if p.vid == 0x303A]
        if not ps:
            self.error = "No se encuentra la placa ESP32 (USB)"
            return False
        try:
            self.ser = serial.Serial(ps[0], 2000000, timeout=0.05)
        except Exception as e:
            self.error = "No se pudo abrir %s: %s (cierre el simulador si esta abierto)" % (ps[0], e)
            return False
        self.puerto = ps[0]
        self.error = ""
        threading.Thread(target=self._leer, daemon=True).start()
        return True

    def enviar(self, tipo, datos=b""):
        if not self.ser:
            return
        cuerpo = bytes([tipo]) + struct.pack("<I", len(datos)) + datos
        try:
            with self._lock:
                self.ser.write(b"\xA5\x5A" + cuerpo + struct.pack("<H", binascii.crc_hqx(cuerpo, 0xFFFF)))
        except Exception as e:
            self.error = "Error al enviar: %s" % e

    def _leer(self):
        buf = bytearray()
        while not self._parar.is_set():
            try:
                buf += self.ser.read(self.ser.in_waiting or 1)
            except Exception as e:
                self.error = "Se perdio la placa: %s" % e
                return
            while True:
                i = buf.find(b"\xA5\x5A")
                if i < 0:
                    del buf[:-1]
                    break
                del buf[:i]
                if len(buf) < 7:
                    break
                n = struct.unpack_from("<I", buf, 3)[0]
                if n > 400000:
                    del buf[:2]
                    continue
                if len(buf) < 9 + n:
                    break
                if binascii.crc_hqx(bytes(buf[2:7 + n]), 0xFFFF) != struct.unpack_from("<H", buf, 7 + n)[0]:
                    del buf[:2]
                    continue
                tipo, d = buf[2], bytes(buf[7:7 + n])
                del buf[:9 + n]
                if tipo == 0x03:
                    self.cuadro = d
                    self.n_cuadros += 1
                elif tipo == 0x01 and len(d) >= 20:
                    up, cu, dis, fps10, an, al = struct.unpack_from("<IIIHHH", d)
                    self.estado = {"fps": fps10 / 10.0, "ancho": an, "alto": al, "disparos": dis,
                                   "cam_ok": bool(d[18] & 1), "gatillo": bool(d[18] & 8), "temp": d[19]}
                elif tipo == 0x04:
                    self.hola = d.decode("ascii", "replace")
                elif tipo == 0x02:
                    self.eventos.append(("apretado", time.time()))
                elif tipo == 0x08:
                    self.eventos.append(("suelto", time.time()))

    def cerrar(self):
        self._parar.set()
        try:
            self.enviar(0x81, b"\x00")
            time.sleep(0.05)
            self.ser.close()
        except Exception:
            pass


# ------------------------------------------------------------------ deteccion de las luces
def detectar(rgb, c, con_mascara=False):
    """Luces rojas: devuelve [(x, y, area, ancho, alto)] (y la mascara si se pide).
    1) rojez = R - max(G, B); cuenta si R >= umbral y rojez >= diferencia
    2) centro del LED quemado a blanco: cuenta si toca rojo
    3) contraste: tiene que ser mas rojo que su alrededor (lo rojo grande, pared o imagen, no cuenta)
    4) se juntan los pixeles cercanos (los 3 LEDs de cada punto = 1 luz) y se descarta lo muy grande o chico"""
    a = rgb.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    rojez = r - np.maximum(g, b)
    m = (r >= c["umbral"]) & (rojez >= c["diferencia"])
    sat = np.minimum(np.minimum(r, g), b) >= 235
    m8 = m.astype(np.uint8)
    m |= sat & cv2.dilate(m8, np.ones((5, 5), np.uint8)).astype(bool)
    h, w = m.shape
    if c["contraste"] > 0:
        k = max(9, w // 10) | 1
        fondo = cv2.blur(np.clip(rojez, 0, 255).astype(np.uint8), (k, k)).astype(np.int16)
        m &= ((rojez - fondo) >= c["contraste"]) | sat
    k = max(1, int(c["juntar_px"] * w / 320.0)) | 1
    junto = cv2.dilate(m.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(junto, connectivity=8)
    peso = np.clip(rojez, 1, 255).astype(np.float64)
    peso[sat] = 255.0
    luces = []
    amin = int(c["area_min"] * (w / 320.0) ** 2) or 1
    tmax = c["tam_max"] * w
    for i in range(1, n):
        x0, y0, an, al = st[i][:4]
        caja = (slice(y0, y0 + al), slice(x0, x0 + an))
        mm = (lab[caja] == i) & m[caja]
        ar = int(mm.sum())
        if ar < amin:
            continue
        ys, xs = np.nonzero(mm)
        bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
        descartada = max(bw, bh) > tmax
        pw = peso[caja][mm]
        luces.append((float(x0 + (xs * pw).sum() / pw.sum()), float(y0 + (ys * pw).sum() / pw.sum()), ar, int(bw), int(bh),
                      descartada))
    luces.sort(key=lambda t: -t[2])
    return (luces, m) if con_mascara else luces


# ------------------------------------------------------------------ las 4 esquinas
def roles(q, inv_x, inv_y):
    """4 puntos de la imagen -> [arriba-izq, arriba-der, abajo-der, abajo-izq] de la PARED."""
    q = sorted(q, key=lambda p: p[1])
    arriba, abajo = sorted(q[:2], key=lambda p: p[0]), sorted(q[2:], key=lambda p: p[0])
    if inv_y:
        arriba, abajo = abajo, arriba
    if inv_x:
        arriba, abajo = arriba[::-1], abajo[::-1]
    return [arriba[0], arriba[1], abajo[1], abajo[0]]


def convexo(r):
    s = 0
    for i in range(4):
        a, b, c = r[i], r[(i + 1) % 4], r[(i + 2) % 4]
        z = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(z) < 1e-6 or (s and (z > 0) != (s > 0)):
            return False
        s = z
    return True


def desvio_esquina(r, esq, i):
    """Distancia (px) entre la esquina i y donde la ubican las otras 3 segun la pared."""
    o = [k for k in range(4) if k != i]
    a = cv2.getAffineTransform(np.float32([r[k][:2] for k in o]), np.float32([esq[k] for k in o]))
    ai = cv2.invertAffineTransform(a)
    ex, ey = esq[i]
    return math.hypot(ai[0][0] * ex + ai[0][1] * ey + ai[0][2] - r[i][0], ai[1][0] * ex + ai[1][1] * ey + ai[1][2] - r[i][1])


def lado_max(r):
    return max(math.hypot(r[(i + 1) % 4][0] - r[i][0], r[(i + 1) % 4][1] - r[i][1]) for i in range(4))


class Esquinas(object):
    """Elige las 4 luces de las esquinas y las sigue cuadro a cuadro (cada una por separado)."""
    EDAD_MAX = 60            # cuadros (~4 s) que una esquina puede seguir estimada sin verse

    def __init__(self):
        self.prev, self.t_prev = None, 0.0
        self.edad = [0, 0, 0, 0]  # cuadros seguidos que cada esquina lleva sin verse

    def _buscar4(self, cand, c):
        esq, asp = c["esquinas"], float(c["aspecto"])
        e = esq
        r_esp = ((math.hypot(e[1][0] - e[0][0], (e[1][1] - e[0][1]) / asp) + math.hypot(e[2][0] - e[3][0], (e[2][1] - e[3][1]) / asp)) * asp /
                 (math.hypot((e[3][0] - e[0][0]) * asp, e[3][1] - e[0][1]) + math.hypot((e[2][0] - e[1][0]) * asp, e[2][1] - e[1][1])))
        mejor = None
        for comb in itertools.combinations(cand[:9], 4):
            r = roles(comb, c["invertir_x"], c["invertir_y"])
            if not convexo(r):
                continue
            l = [math.hypot(r[(i + 1) % 4][0] - r[i][0], r[(i + 1) % 4][1] - r[i][1]) for i in range(4)]
            if min(l) < 12:
                continue
            desv = abs(math.log((l[0] + l[2]) / (l[1] + l[3]) / r_esp))
            if desv > 0.45:
                continue
            if max(desvio_esquina(r, esq, i) for i in range(4)) > 0.12 * max(l):
                continue
            nota = abs(math.log(l[0] / l[2])) + abs(math.log(l[1] / l[3])) + desv
            if mejor is None or nota < mejor[0]:
                mejor = (nota, r)
        return mejor[1] if mejor and mejor[0] < 1.0 else None

    def actualizar(self, luces, c):
        """Devuelve (4 posiciones, visibles) o None."""
        ahora = time.time()
        cand = [l for l in luces if not l[5]]
        if self.prev is None or ahora - self.t_prev > 1.0:
            r = self._buscar4(cand, c) if len(cand) >= 4 else None
            if r is None:
                return None
            self.prev, self.t_prev, self.edad = r, ahora, [0, 0, 0, 0]
            return r, [True] * 4
        prev = self.prev
        lado = lado_max(prev)
        # movimiento comun del bloque
        dxs, dys = [], []
        for q in prev:
            p = min(cand, key=lambda p: math.hypot(p[0] - q[0], p[1] - q[1]), default=None)
            if p is not None and math.hypot(p[0] - q[0], p[1] - q[1]) <= 0.5 * lado:
                dxs.append(p[0] - q[0]); dys.append(p[1] - q[1])
        if not dxs:
            return None
        mx, my = sorted(dxs)[len(dxs) // 2], sorted(dys)[len(dys) // 2]
        radio = max(8.0, 0.15 * lado)
        pares = sorted((math.hypot(p[0] - q[0] - mx, p[1] - q[1] - my), i, j)
                       for i, q in enumerate(prev) for j, p in enumerate(cand))
        rol, usada, dist = [None] * 4, set(), [0.0] * 4
        for d, i, j in pares:
            if d > radio or rol[i] is not None or j in usada:
                continue
            rol[i], dist[i] = cand[j], d
            usada.add(j)
        vis = [x is not None for x in rol]
        if all(vis):
            desv = [desvio_esquina(rol, c["esquinas"], i) for i in range(4)]
            k = max(range(4), key=lambda i: desv[i])
            if desv[k] > 0.12 * lado:
                rol[k], vis[k] = None, False
        if not all(vis) and len(cand) >= 4:
            # falta una esquina pero hay luces de sobra: se vuelve a buscar el rectangulo completo (asi se
            # recupera el LED real si el seguimiento habia tomado otra luz)
            r = self._buscar4(cand, c)
            if r is not None:
                self.edad = [0, 0, 0, 0]
                return r, [True] * 4
        if sum(vis) == 3 and not self._forma_ok([rol[i] for i in range(4) if vis[i]],
                                                 [c["esquinas"][i] for i in range(4) if vis[i]], float(c["aspecto"])):
            return None
        if sum(vis) < 2 or (sum(vis) == 2 and max(dist) > 0.06 * lado):
            return None
        # La esquina tapada se estima con el MOVIMIENTO de las que se ven (desde el cuadro anterior: con 3 una afin,
        # con 2 desplazamiento+giro+escala). Asi se sigue usando la perspectiva completa con las 4.
        idx = [i for i in range(4) if vis[i]]
        mover = None
        if len(idx) == 3:
            a = cv2.getAffineTransform(np.float32([prev[i][:2] for i in idx]), np.float32([rol[i][:2] for i in idx]))
            mover = lambda q: (float(a[0][0] * q[0] + a[0][1] * q[1] + a[0][2]), float(a[1][0] * q[0] + a[1][1] * q[1] + a[1][2]))
        elif len(idx) == 2:
            p1, p2 = complex(*prev[idx[0]][:2]), complex(*prev[idx[1]][:2])
            n1, n2 = complex(*rol[idx[0]][:2]), complex(*rol[idx[1]][:2])
            if abs(p2 - p1) > 1e-6:
                k = (n2 - n1) / (p2 - p1)
                if 0.8 < abs(k) < 1.25:            # entre dos cuadros la escala casi no cambia
                    b0 = n1 - k * p1
                    mover = lambda q: ((k * complex(*q[:2]) + b0).real, (k * complex(*q[:2]) + b0).imag)
        if mover is None:
            mover = lambda q: (q[0] + mx, q[1] + my)
        for i in range(4):
            self.edad[i] = 0 if vis[i] else self.edad[i] + 1
        pos = [rol[i] if vis[i] else mover(prev[i]) for i in range(4)]
        return pos, vis

    @staticmethod
    def _forma_ok(img3, pant3, asp):
        """3 esquinas: la transformacion pared -> imagen tiene que ser casi una semejanza (la perspectiva estira
        poco). Si sale muy estirada o torcida, una de las 3 no es un LED (otra luz roja tomo su lugar)."""
        try:
            a = cv2.getAffineTransform(np.float32([(u * asp, v) for u, v in pant3]), np.float32([p[:2] for p in img3]))
            s = np.linalg.svd(np.array(a)[:, :2], compute_uv=False)
            return s[1] > 1e-6 and s[0] / s[1] < 1.6
        except Exception:
            return True

    def estimadas_recientes(self):
        """Las esquinas estimadas llevan poco tiempo sin verse (despues de ~4 s se deja de confiar en ellas)."""
        return max(self.edad) <= self.EDAD_MAX

    def confirmar(self, pos):
        self.prev, self.t_prev = [tuple(p[:2]) for p in pos], time.time()


def transformacion(img, pant, inv_x, inv_y, asp):
    """Camara -> pantalla con las esquinas visibles: 4 = perspectiva, 3 = afin, 2 = escala+giro (+espejo)."""
    n = len(img)
    if n >= 4:
        h = cv2.getPerspectiveTransform(np.float32([p[:2] for p in img[:4]]), np.float32(pant[:4]))
        hi = np.linalg.inv(h)

        def ap(m, x, y):
            d = m[2][0] * x + m[2][1] * y + m[2][2]
            return float((m[0][0] * x + m[0][1] * y + m[0][2]) / d), float((m[1][0] * x + m[1][1] * y + m[1][2]) / d)
        return (lambda x, y: ap(h, x, y)), (lambda u, v: ap(hi, u, v))
    if n == 3:
        a = cv2.getAffineTransform(np.float32([p[:2] for p in img]), np.float32(pant))
        ai = cv2.invertAffineTransform(a)
        return ((lambda x, y: (float(a[0][0] * x + a[0][1] * y + a[0][2]), float(a[1][0] * x + a[1][1] * y + a[1][2]))),
                (lambda u, v: (float(ai[0][0] * u + ai[0][1] * v + ai[0][2]), float(ai[1][0] * u + ai[1][1] * v + ai[1][2]))))
    if n == 2:
        s = -1.0 if bool(inv_x) != bool(inv_y) else 1.0
        w1, w2 = complex(img[0][0], s * img[0][1]), complex(img[1][0], s * img[1][1])
        z1, z2 = complex(pant[0][0] * asp, pant[0][1]), complex(pant[1][0] * asp, pant[1][1])
        if abs(w2 - w1) < 1e-6:
            return None
        k = (z2 - z1) / (w2 - w1)
        b0 = z1 - k * w1
        return ((lambda x, y: ((k * complex(x, s * y) + b0).real / asp, (k * complex(x, s * y) + b0).imag)),
                (lambda u, v: (((complex(u * asp, v) - b0) / k).real, s * ((complex(u * asp, v) - b0) / k).imag)))
    return None


class LucesFijas(object):
    """Aprende solas las luces que NO se mueven en la imagen cuando se mueve el fusil: son reflejos de los LEDs
    de la placa ESP32 (o algo pegado a la camara), no LEDs de la pared. Una luz pasa a ser "fija" si estuvo en
    el mismo lugar >= 2 s mientras el rectangulo de los LEDs se movio >= 15 px. Se guardan en la configuracion."""
    TIEMPO, MOVIDO, RADIO = 2.0, 15.0, 6.0

    def __init__(self, c):
        self.c = c
        self.zonas = [tuple(z) for z in c.get("fijas", [])]
        self.cand = []          # [x, y, t0, tultimo, centro_rect_inicial, movimiento_max]

    def es_fija(self, x, y):
        return any(math.hypot(x - zx, y - zy) <= zr for zx, zy, zr in self.zonas)

    def filtrar(self, luces, centro, t, esquinas=None):
        """Marca como descartadas las luces fijas y aprende nuevas. centro = centro del rectangulo, solo si esta
        bien seguido (3-4 esquinas vistas), o None. esquinas = donde van las 4 esquinas ahora: ahi nunca se
        aprende una luz fija, y una zona fija que caiga ahi se borra (era un LED real tomado por error)."""
        if esquinas:
            cerca = lambda x, y, r: any(math.hypot(x - q[0], y - q[1]) <= r for q in esquinas)
            antes = len(self.zonas)
            self.zonas = [z for z in self.zonas if not cerca(z[0], z[1], z[2] + 4)]
            if len(self.zonas) != antes:
                self.c["fijas"] = [list(z) for z in self.zonas]
                try:
                    guardar_config(self.c)
                except Exception:
                    pass
            self.cand = [cnd for cnd in self.cand if not cerca(cnd[0], cnd[1], 12)]
        for l in luces:
            if self.es_fija(l[0], l[1]) or (esquinas and any(math.hypot(l[0] - q[0], l[1] - q[1]) <= 12 for q in esquinas)):
                continue
            for cnd in self.cand:
                if math.hypot(l[0] - cnd[0], l[1] - cnd[1]) <= 3.0:
                    cnd[0], cnd[1], cnd[3] = (cnd[0] * 3 + l[0]) / 4, (cnd[1] * 3 + l[1]) / 4, t
                    if centro is not None:
                        if cnd[4] is None:
                            cnd[4] = centro
                        cnd[5] = max(cnd[5], math.hypot(centro[0] - cnd[4][0], centro[1] - cnd[4][1]))
                    break
            else:
                self.cand.append([l[0], l[1], t, t, centro, 0.0])
        self.cand = [cnd for cnd in self.cand if t - cnd[3] <= 0.5]
        nuevas = [cnd for cnd in self.cand if t - cnd[2] >= self.TIEMPO and cnd[5] >= self.MOVIDO]
        for cnd in nuevas:
            self.zonas.append((round(cnd[0], 1), round(cnd[1], 1), self.RADIO))
            self.cand.remove(cnd)
        if nuevas:
            self.c["fijas"] = [list(z) for z in self.zonas]
            try:
                guardar_config(self.c)
            except Exception:
                pass
        return [l[:5] + (True,) if self.es_fija(l[0], l[1]) else l for l in luces]


def quitar_zona_reflejos(luces, c, w):
    """Marca como descartadas las luces dentro de la zona de reflejos (una parte del fusil delante de la camara
    refleja los LEDs de la pared; comprobado apagando los LEDs: los reflejos desaparecen)."""
    z = c.get("zona_reflejos") or []
    if len(z) != 4:
        return luces
    k = w / 640.0
    x0, y0, x1, y1 = [v * k for v in z]
    return [l[:5] + (True,) if (x0 <= l[0] <= x1 and y0 <= l[1] <= y1) else l for l in luces]


def calcular_mira(luces, c, esq, w, h):
    """Luces del cuadro -> (4 esquinas en la imagen, visibles, mira (u, v), finv) o (None, None, None, None).
    Con las esquinas tapadas estimadas hace poco: perspectiva completa con las 4. Si llevan mucho sin verse:
    solo con las visibles (3 = afin, 2 = escala+giro)."""
    res = esq.actualizar(luces, c)
    if not res:
        return None, None, None, None
    pos, vis = res
    todas = all(vis) or esq.estimadas_recientes()
    idx = list(range(4)) if todas else [i for i in range(4) if vis[i]]
    tr = transformacion([pos[i] for i in idx], [c["esquinas"][i] for i in idx],
                        c["invertir_x"], c["invertir_y"], float(c["aspecto"]))
    if not tr:
        return None, None, None, None
    f, finv = tr
    if not todas:
        pos = [pos[i] if vis[i] else finv(*c["esquinas"][i]) for i in range(4)]
    z = 2.0 if c["zoom"] == 2 else 1.0
    cx, cy = w / 2.0 + c["canon"][0] * w * z, h / 2.0 + c["canon"][1] * h * z
    mira = f(cx, cy)
    # Salto imposible: con menos de 4 esquinas, si la mira se moveria mas de SALTO_MAX_MM en un cuadro, es que
    # se confundio una esquina con otra luz. Ese cuadro se descarta (la mira se queda donde estaba).
    ahora = time.time()
    ult = getattr(esq, "ult_mira", None)
    if ult and not all(vis) and ahora - ult[2] < 0.2:
        if math.hypot((mira[0] - ult[0]) * 375, (mira[1] - ult[1]) * 300) > SALTO_MAX_MM:
            return None, None, None, None
    esq.ult_mira = (mira[0], mira[1], ahora)
    esq.confirmar(pos)
    return pos, vis, mira, finv


SALTO_MAX_MM = 120           # en un cuadro (1/16 s) la mira no se mueve mas que esto (lo mas rapido medido: ~70)


# ------------------------------------------------------------------ ventana
class App(object):
    def __init__(self, root):
        self.root = root
        self.c = leer_config()
        self.placa = Placa()
        self.esq = Esquinas()
        self.fijas = LucesFijas(self.c)
        self.mira = None
        self.tiros = []
        self.calibrando = False
        self.ultimo_n = 0
        self.t_fps, self.n_fps, self.fps_prog = time.time(), 0, 0.0
        self.vista = tk.StringVar(value="Imagen")
        root.title("Prueba 4 luces - camara del arma ESP32")
        root.configure(bg="#111")
        izq = tk.Frame(root, bg="#111")
        izq.pack(side="left", padx=8, pady=8)
        self.img = tk.Label(izq, bg="#000")
        self.img.pack()
        self.info = tk.Label(izq, fg="#ddd", bg="#111", font=("Segoe UI", 10), justify="left", anchor="w")
        self.info.pack(fill="x", pady=(6, 0))
        der = tk.Frame(root, bg="#1a1a1a")
        der.pack(side="left", fill="y", padx=(0, 8), pady=8)
        self.pant = tk.Canvas(der, width=300, height=220, bg="#0b0b0b", highlightthickness=0)
        self.pant.pack(padx=6, pady=6)
        self.texto_mira = tk.Label(der, fg="#9fe39f", bg="#1a1a1a", font=("Consolas", 10))
        self.texto_mira.pack()
        bot = tk.Frame(der, bg="#1a1a1a")
        bot.pack(pady=4)
        tk.Button(bot, text="Calibrar (apunte al centro y dispare)", command=self.calibrar).pack(side="left", padx=2)
        tk.Button(bot, text="Borrar tiros", command=lambda: self.tiros.clear()).pack(side="left", padx=2)
        self.graba = Grabadora()
        self.b_grabar = tk.Button(bot, text="Grabar", command=self.grabar)
        self.b_grabar.pack(side="left", padx=2)
        if self.c.get("grabar_al_abrir"):
            self.grabar()
        vb = tk.Frame(der, bg="#1a1a1a")
        vb.pack()
        for t in ("Imagen", "Mascara"):
            tk.Radiobutton(vb, text=t, value=t, variable=self.vista, bg="#1a1a1a", fg="#ddd", selectcolor="#333").pack(side="left")
        self.vars = {}
        ctl = tk.Frame(der, bg="#1a1a1a")
        ctl.pack(fill="x", padx=6)
        for clave, txt, a, b, res in (("exposicion", "Exposicion", 1, 3000, 10), ("ganancia", "Ganancia", 0, 64, 1),
                                      ("umbral", "Rojo minimo", 0, 255, 1), ("diferencia", "Rojo sobre verde/azul", 0, 200, 1),
                                      ("contraste", "Contraste con el alrededor", 0, 150, 1),
                                      ("juntar_px", "Juntar luces cercanas (px)", 1, 60, 1), ("area_min", "Area minima (px)", 1, 60, 1)):
            v = tk.DoubleVar(value=self.c[clave])
            self.vars[clave] = v
            tk.Scale(ctl, label=txt, from_=a, to=b, resolution=res, orient="horizontal", variable=v, length=280,
                     bg="#1a1a1a", fg="#ddd", highlightthickness=0, troughcolor="#333",
                     command=lambda _=None, k=clave: self.cambio(k)).pack(anchor="w")
        ch = tk.Frame(der, bg="#1a1a1a")
        ch.pack(fill="x", padx=6)
        for clave, txt in (("voltear_v", "Voltear imagen arriba/abajo"), ("voltear_h", "Voltear izq/der")):
            v = tk.BooleanVar(value=self.c[clave])
            self.vars[clave] = v
            tk.Checkbutton(ch, text=txt, variable=v, bg="#1a1a1a", fg="#ddd", selectcolor="#333",
                           command=lambda k=clave: self.voltear(k)).pack(side="left")
        tm = tk.Frame(der, bg="#1a1a1a")
        tm.pack(fill="x", padx=6, pady=4)
        self.v_tam = tk.StringVar(value=str(self.c["tamano"]))
        ttk.Combobox(tm, values=["320", "640"], textvariable=self.v_tam, width=6, state="readonly").pack(side="left")
        self.v_tam.trace_add("write", lambda *_: self.cambio("tamano"))
        self.v_zoom = tk.BooleanVar(value=self.c["zoom"] == 2)
        tk.Checkbutton(tm, text="Zoom 2x (solo 640)", variable=self.v_zoom, bg="#1a1a1a", fg="#ddd", selectcolor="#333",
                       command=lambda: self.cambio("zoom")).pack(side="left", padx=6)
        self.estado = tk.Label(der, fg="#aaa", bg="#1a1a1a", font=("Segoe UI", 9), justify="left", anchor="w", wraplength=290)
        self.estado.pack(fill="x", padx=6, pady=6)
        root.protocol("WM_DELETE_WINDOW", self.cerrar)
        if self.placa.conectar():
            self.configurar_placa()
        self.t_ping = time.time()
        self.bucle()

    # -- placa
    def configurar_placa(self):
        c, p = self.c, self.placa
        p.enviar(0x84)
        p.enviar(0x82, bytes([2 if int(c["tamano"]) == 640 else 1]))
        p.enviar(0x8C, bytes([int(c["calidad"])]))
        p.enviar(0x8D, bytes([int(c["pll"]), 1, 1, 1, 4]))
        p.enviar(0x8B, bytes([2 if c["zoom"] == 2 else 1]))
        p.enviar(0x87, struct.pack("<BHB", 1, int(c["exposicion"]), int(c["ganancia"])))
        p.enviar(0x81, b"\x01")

    def cambio(self, clave):
        if clave == "tamano":
            self.c["tamano"] = int(self.v_tam.get())
        elif clave == "zoom":
            self.c["zoom"] = 2 if self.v_zoom.get() else 1
        else:
            v = self.vars[clave].get()
            self.c[clave] = bool(v) if clave.startswith("invertir") else (int(v) if float(v).is_integer() else v)
        if clave in ("exposicion", "ganancia"):
            self.placa.enviar(0x87, struct.pack("<BHB", 1, int(self.c["exposicion"]), int(self.c["ganancia"])))
        if clave in ("tamano", "zoom"):
            self.placa.enviar(0x82, bytes([2 if int(self.c["tamano"]) == 640 else 1]))
            self.placa.enviar(0x8B, bytes([2 if self.c["zoom"] == 2 else 1]))
            self.esq = Esquinas()
            self.c["fijas"] = []                    # otra imagen: las luces fijas se vuelven a aprender
            self.fijas = LucesFijas(self.c)
        if clave.startswith("invertir"):
            self.esq = Esquinas()
        guardar_config(self.c)

    def voltear(self, clave):
        """Voltear la imagen: lo de arriba pasa abajo (o izq/der). Las cuentas se ajustan solas: se invierte
        tambien el eje correspondiente y la calibracion del canon."""
        self.c[clave] = bool(self.vars[clave].get())
        eje = "invertir_y" if clave == "voltear_v" else "invertir_x"
        self.c[eje] = not self.c[eje]
        k = 1 if clave == "voltear_v" else 0
        self.c["canon"][k] = -self.c["canon"][k]
        self.esq = Esquinas()
        self.c["fijas"] = []
        self.fijas = LucesFijas(self.c)
        guardar_config(self.c)

    def grabar(self):
        if self.graba.activa():
            self.graba.parar()
            self.b_grabar.config(text="Grabar", bg="SystemButtonFace")
        else:
            self.graba.empezar(self.c)
            self.b_grabar.config(text="Detener grabacion", bg="#c03030")

    def calibrar(self):
        self.calibrando = True

    # -- bucle de la ventana
    def bucle(self):
        try:
            self._bucle()
        except Exception:
            traceback.print_exc()
        self.root.after(5, self.bucle)

    def _bucle(self):
        p = self.placa
        if not self.graba.activa() and self.b_grabar.cget("text") != "Grabar":
            self.b_grabar.config(text="Grabar", bg="SystemButtonFace")   # se corto sola a los 10 minutos
        if p.ser and time.time() - self.t_ping > 1.0:
            p.enviar(0x84)                      # la placa apaga la camara si la PC calla 5 s
            self.t_ping = time.time()
        for ev, t in p.eventos[:]:
            p.eventos.remove((ev, t))
            self.graba.evento("gatillo_" + ev)
            if ev == "apretado":
                self.disparo()
        if p.cuadro is not None and p.n_cuadros != self.ultimo_n:
            self.ultimo_n = p.n_cuadros
            try:
                self.procesar(p.cuadro)
            except Exception as e:
                traceback.print_exc()
                self.info.config(text="Error al procesar: %s" % e)
        est = p.estado
        self.estado.config(text="%s %s\n%s\ncamara %.0f cuadros/s, programa %.0f/s, gatillo %s, disparos %s, temp %s C\n%s" % (
            p.puerto or "-", "", p.hola, est.get("fps", 0), self.fps_prog, "APRETADO" if est.get("gatillo") else "suelto",
            est.get("disparos", "-"), est.get("temp", "-"), p.error))

    def procesar(self, jpeg):
        rgb = cv2.cvtColor(cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
        if self.c["voltear_v"] and self.c["voltear_h"]:
            rgb = cv2.rotate(rgb, cv2.ROTATE_180)
        elif self.c["voltear_v"]:
            rgb = cv2.flip(rgb, 0)
        elif self.c["voltear_h"]:
            rgb = cv2.flip(rgb, 1)
        h, w = rgb.shape[:2]
        luces, mascara = detectar(rgb, self.c, con_mascara=True)
        luces = quitar_zona_reflejos(luces, self.c, w)
        prev = self.esq.prev
        bien = prev and time.time() - self.esq.t_prev < 0.3 and sum(1 for e in self.esq.edad if e == 0) >= 3
        centro = (sum(q[0] for q in prev) / 4.0, sum(q[1] for q in prev) / 4.0) if bien else None
        luces = self.fijas.filtrar(luces, centro, time.time(), prev if bien else None)
        esq_img, vis, self.mira, finv = calcular_mira(luces, self.c, self.esq, w, h)
        if finv:
            self.f_inv, self.dim = finv, (w, h)
        self.graba.cuadro(jpeg, luces, esq_img, vis, self.mira)
        # dibujo
        base = Image.fromarray(np.where(mascara[..., None], [255, 60, 60], [20, 20, 20]).astype(np.uint8)) \
            if self.vista.get() == "Mascara" else Image.fromarray(rgb)
        e = 2 if w <= 320 else 1
        im = base.resize((w * e, h * e))
        d = ImageDraw.Draw(im)
        zr = self.c.get("zona_reflejos") or []
        if len(zr) == 4:                      # zona de reflejos del fusil (lo de adentro no cuenta como LED)
            kz = w / 640.0 * e
            d.rectangle([v * kz for v in zr], outline=(110, 110, 110), width=1)
        for (x, y, ar, bw, bh, desc) in luces:
            rr = max(6, (bw + bh) * e // 2)
            d.ellipse((x * e - rr, y * e - rr, x * e + rr, y * e + rr), outline=(120, 120, 120) if desc else (255, 80, 80), width=2)
        if esq_img:
            pts = [(q[0] * e, q[1] * e) for q in esq_img]
            d.line(pts + [pts[0]], fill=(60, 220, 90), width=2)
            for i, (x, y) in enumerate(pts):
                col = (60, 220, 90) if vis[i] else (255, 200, 0)
                d.ellipse((x - 12, y - 12, x + 12, y + 12), outline=col, width=3)
                d.text((x + 14, y - 14), ("AI", "AD", "BD", "BI")[i], fill=col)
        z = 2.0 if self.c["zoom"] == 2 else 1.0
        cx, cy = (w / 2.0 + self.c["canon"][0] * w * z) * e, (h / 2.0 + self.c["canon"][1] * h * z) * e
        d.line((cx - 14, cy, cx + 14, cy), fill=(0, 220, 255), width=2)
        d.line((cx, cy - 14, cx, cy + 14), fill=(0, 220, 255), width=2)
        t = ImageTk.PhotoImage(im)
        self.img.config(image=t)
        self.img.image = t
        n_ok = sum(vis) if vis else 0
        self.info.config(text="Luces: %d (%d posibles)   Esquinas vistas: %d de 4   %s" % (
            len(luces), sum(1 for l in luces if not l[5]), n_ok,
            "(amarillo = esquina estimada)" if vis and not all(vis) else ""))
        self.dibujar_pantalla()
        self.n_fps += 1
        if time.time() - self.t_fps >= 1.0:
            self.fps_prog = self.n_fps / (time.time() - self.t_fps)
            self.n_fps, self.t_fps = 0, time.time()

    def dibujar_pantalla(self):
        cv_ = self.pant
        cv_.delete("all")
        W, H = 300, 220
        # pantalla (0..1) dentro del dibujo, con margen para las luces de afuera
        x0, y0, s = 40, 30, (W - 80)

        def a_px(u, v):
            return x0 + u * s, y0 + v * s / float(self.c["aspecto"])
        a, b = a_px(0, 0), a_px(1, 1)
        cv_.create_rectangle(a[0], a[1], b[0], b[1], outline="#666")
        for u, v in self.c["esquinas"]:
            x, y = a_px(u, v)
            cv_.create_oval(x - 4, y - 4, x + 4, y + 4, fill="#ff3030", outline="")
        for u, v in self.tiros[-15:]:
            x, y = a_px(u, v)
            cv_.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#ffd040", outline="")
        if self.mira:
            u, v = self.mira
            x, y = a_px(u, v)
            cv_.create_oval(x - 8, y - 8, x + 8, y + 8, outline="#00dcff", width=2)
            cv_.create_line(x - 12, y, x + 12, y, fill="#00dcff")
            cv_.create_line(x, y - 12, x, y + 12, fill="#00dcff")
            self.texto_mira.config(text="Mira: x=%.3f  y=%.3f%s" % (u, v, "   CALIBRANDO: dispare al centro" if self.calibrando else ""))
        else:
            self.texto_mira.config(text="Mira: sin esquinas suficientes" + ("   CALIBRANDO" if self.calibrando else ""))

    def disparo(self):
        if self.calibrando and self.mira and getattr(self, "f_inv", None):
            w, h = self.dim
            z = 2.0 if self.c["zoom"] == 2 else 1.0
            qx, qy = self.f_inv(0.5, 0.5)          # punto de la imagen que corresponde al centro de la pantalla
            self.c["canon"] = [round((qx - w / 2.0) / (w * z), 4), round((qy - h / 2.0) / (h * z), 4)]
            guardar_config(self.c)
            self.calibrando = False
            self.tiros.clear()
            return
        if self.mira:
            self.tiros.append(self.mira)

    def cerrar(self):
        self.graba.parar()
        self.placa.cerrar()
        self.root.destroy()


if __name__ == "__main__":
    print(time.strftime("%Y-%m-%d %H:%M:%S abre el programa"))
    raiz = tk.Tk()
    raiz.report_callback_exception = lambda *a: traceback.print_exception(*a)
    try:
        App(raiz)
        raiz.mainloop()
    except Exception:
        traceback.print_exc()
    print(time.strftime("%Y-%m-%d %H:%M:%S se cierra el programa"))
