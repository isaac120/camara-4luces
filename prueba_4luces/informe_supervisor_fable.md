# Informe del supervisor (Fable 5.2) — sistema de 4 luces (ESP32-S3 + OV5640)

Fecha: 2026-12-17. Revisión independiente del firmware `firmware_esp32/camara_4luces` y del programa
`prueba_4luces/prueba_4luces.py`, reprocesando las grabaciones de `prueba_4luces/grabaciones`.
Scripts y evidencia del supervisor: `C:\Users\jorda\AppData\Local\Temp\claude\s\388816736179\scratchpad\supervisor\`
(rep.py, rep2.py, an.py, loo.py, imp.py, ver.py, crop.py, crop.jpg).

Estado de cada punto (se va actualizando a medida que se verifica e integra):
- [ ] sin verificar  - [v] verificado  - [i] integrado y probado con las grabaciones  - [x] descartado

**Veredicto del supervisor: todavía no está listo para integrarse al simulador.** El seguimiento funciona bien
con el fusil quieto, pero hay un error de detección que desvía la mira 20-30 mm en parte de los cuadros en
movimiento sin que ningún control lo note. Nunca se midió puntería real (cañón sin calibrar) ni latencia.

## Cifras reprocesadas con el código de ese momento

| Grabación | Cuadros | Con mira | Con 4 esquinas |
|---|---|---|---|
| 161126 | 1257 | 100 % | 97,8 % |
| 161945 | 3068 | 98,2 % | 91,7 % |
| 162352 (primeros 5217) | 5217 | 92,4 % | 86,9 % |
| 154748 (mano tapando) | 2264 | 100 % | 93,6 % |

- Fusil quieto, 4 esquinas: temblor 0,4-0,7 mm de media (p95 1,3-1,5 mm).
- Mano tapando (154748): 3 esquinas 1,97 mm (p95 7,4); 2 esquinas 0,97 mm.
- Tramos sin mira en 162352 (cuadros 747-796, 813-1017, 1373-1466): legítimos, el fusil apunta al piso (0 luces).
- Saltos > 120 mm: 0 en 161126 y 161945; 5 en 162352 (cuadros 744-746, 811-812), movimiento real rápido.
- No reprocesadas por el supervisor: 155511, 160747 y las pruebas con imágenes movidas (4,3 y 8,7 mm).

## (a) Errores confirmados por el supervisor

- [i] **A1. La detección funde el LED de arriba-izquierda con un reflejo cercano (esquina corrida 17-32 px).**
  `juntar_px` = 16 se escala a un núcleo de 33 px en 640: una luz a menos de ~32 px se une al LED y el centro
  cae entre los dos. Evidencia: crop.jpg (161126 cuadro 795; 162352 cuadros 484 y 563).
  Cuadros con 4 esquinas y una corrida > 15 px: 161126 111/1229 (9 %), 161945 187/2814 (6,6 %),
  162352 127/4533 (2,8 %); error de mira mediana ~20-25 mm, p90 ~30 mm, máx 60 mm. Con `juntar_px` = 5:
  0, 15 y 57 cuadros. Ningún control lo detecta (tolerancias de forma ~24 px, radio de seguimiento 30 px,
  control de salto solo con < 4 esquinas).
- [v] **A2. Los "reflejos" no son fijos: se mueven con la puntería** (correlación 0,82-0,98 con el centro del
  rectángulo). Están sobre el borde del bulto oscuro de arriba-izquierda (parte del fusil, fuera de foco).
  `LucesFijas` (zonas de 6 px) solo cubre la pose de reposo y aprende/borra zonas una y otra vez.
  Hipótesis no demostrada: reflejos de los LEDs de la pared sobre el fusil/lente. Prueba: apagar los 4 LEDs de
  la pared y ver si esas luces siguen.
- [i] **A3. La grabadora pierde el final del registro** si el proceso se cierra sin `cerrar()` (sin `flush`;
  en 161945 faltan 313 líneas, ~17 s). A los 600 s se corta sola y el botón sigue diciendo "Detener".
- [ ] **A4. No hay reconexión ni recuperación del video.** Si el hilo lector falla, termina. El ping sale del
  bucle de Tk: si la ventana se congela > 5 s el firmware apaga la cámara y el programa no reenvía 0x81.
- [ ] **A5. El gatillo se muestrea una vez por cuadro (~64 ms)**: `esp_camera_fb_get()` bloquea el `loop()`.
  Un pulso corto puede perderse y el aviso sale 64-128 ms tarde. La PC ignora los ms de la placa y la mira del
  disparo es la del último cuadro procesado.
- [ ] **A6. Los "mm" no son milímetros reales** (375 x 300, proporción 1,25, con aspecto 1,6).
- [ ] **A7. La cámara entrega ~15,6 cuadros/s en 320 y en 640** (la teoría da 31,6). Causa no determinada.

## (b) Riesgos plausibles, no demostrados

1. Orden de parámetros de `set_pll` posiblemente mal (`camara_4luces.ino`): VCO fuera de rango con mult 120/160,
   lo que explicaría la imagen negra.
2. `LucesFijas` podría aprender un LED real (sigue con suavizado, no comprueba desplazamiento acumulado).
3. Zonas fijas descartan un LED real que pase por ellas; `guardar_config` escribe a disco desde el bucle de video.
4. Calibración del cañón: un solo disparo y un solo cuadro; zoom real ~1,93x (no 2x): recalibrar al cambiar zoom.
5. `esquinas` medidas de una foto de teléfono: la cámara ve el lado derecho 26 % más alto que el izquierdo y la
   configuración dice 10 %. Un error ahí pasa directo a la mira.
6. Posibles dobles disparos (re-aprietes a ~127 ms; en 162352 grupos de 3 a ~0,45 s): confirmar con el usuario.
7. `roles()` falla con el fusil inclinado más de ~27° (solo en la búsqueda inicial).
8. El firmware no verifica el CRC de los comandos; cuadros truncados no se cuentan.
9. `p.eventos` se modifica desde dos hilos; `time.time()` en vez de reloj monotónico.
10. Imagen lavada con velo morado: revisar película o suciedad del lente, poner parasol.

## (c) Mejoras recomendadas, por prioridad

1. Unión de luces a ~5-6 px (sin escalar con el ancho) y exigir centro saturado para ser candidata a esquina.
2. Enmascarar la silueta del fusil (región, aprox. x 120-380, y 20-140 en 640) en vez de zonas puntuales;
   parasol o cinta mate. Zonas fijas como respaldo, con control de desplazamiento y sin escribir a disco.
3. Control de forma estricto: aprender la forma del cuadrilátero de la propia cámara con el fusil quieto y
   tolerar ~5-6 px; si una esquina no encaja, tratarla como tapada (también con 4 visibles).
4. Gatillo por interrupción o tarea aparte con marca de ms; ms en cada cuadro; mira interpolada al instante del
   disparo.
5. Cuadros por segundo: leer registros 0x3035-0x3037, 0x3108, 0x380C-0x380F; corregir `set_pll`; probar sin
   GRAB_LATEST.
6. Robustez: `flush` periódico en la grabadora; reconexión automática; reenviar configuración y 0x81 si la
   cámara se apaga; ping desde el hilo lector.
7. Calibración: promedio de 3-5 disparos y varios cuadros; guardar distancia y zoom; medir `esquinas` con cinta
   métrica o proyectando un patrón.

## (d) Pruebas que faltan

1. Puntería real: calibrar, fusil en apoyo fijo, apuntar con el alza a 5-9 puntos proyectados conocidos.
2. Latencia de disparo (pantalla que destella; barrido a velocidad conocida).
3. Gatillo: 20 disparos contados por el usuario, lentos y rápidos; pulsos cortos.
4. Apagar los LEDs de la pared para identificar el origen de los reflejos.
5. Con la imagen del juego proyectada (escenas rojas o brillantes).
6. Otras posiciones y distancias del tirador, fusil inclinado, luz ambiente distinta.
7. Repetir el movimiento tras corregir A1 y medir con `supervisor\imp.py`.
8. Desconectar/reconectar el USB y congelar la ventana > 5 s.
9. Sesión de 30 minutos (temperatura, pérdidas de cuadros, contador de CRC fallidos).

## Observaciones del supervisor sobre la metodología anterior

- "Error de 0,5 mm" es temblor en reposo, no exactitud.
- La prueba de mano tapando fue con el fusil quieto (caso fácil).
- Los % de cuadros con 4 esquinas contaban como buenos los cuadros de A1 (esquina mal puesta).
- El % "con mira" mezcla los tramos en que el fusil no apunta a la pantalla.
- "Lo más rápido medido ~70 mm/cuadro" está superado: hay 201 mm/cuadro reales.
- La explicación de que los reflejos son los LEDs de la placa y están fijos no coincide con los datos (A2).

## Seguimiento (verificación e integración)

- **A1 — verificado e integrado (17/12).** Reprocesando 161126 y 161945 con unión 16 px vs 5 px, la esquina AI
  queda en otro lugar en 120/1229 (9,8 %) y 182/2813 (6,5 %) cuadros con 4 esquinas; la mira cambia mediana
  ~16 mm, p90 ~28 mm, máx ~31 mm. Siempre la esquina AI. En las imágenes (scratchpad\a1_comparacion.jpg) la
  posición con 5 px cae sobre el LED real y la de 16 px queda corrida hacia la mancha roja de arriba. Con 5 px
  los 3 LEDs de cada grupo se siguen juntando (luces por cuadro 6,0 → 6,1; tamaño típico igual). Integrado:
  `juntar_px` = 5 (por defecto y en prueba_4luces.json). Con mira / 4 esquinas: 161126 100 % / 97,8 %;
  161945 98,4 % / 92,5 %; 162352 94,4 % / 89,5 %.
- **A3 — verificado e integrado (17/12).** 161945: 3381 imágenes y 3068 líneas (faltan 313; se cerró el programa
  de golpe). Corrección: el registro se escribe al disco cada segundo; el botón vuelve a "Grabar" si la grabación
  se corta a los 10 minutos. Prueba: 40 cuadros grabados, 38 ya en el disco sin cerrar el archivo.
- **Riesgo 6 (dobles disparos) — descartado (17/12).** Grabación 164904: 7 disparos en 2 ráfagas (3 entre 74,1 y
  74,9 s; 4 entre 108,9 y 110,3 s, separados 130-250 ms). El usuario confirmó que apretó varias veces: los eventos
  son reales, no rebotes.
- **Nuevo (no lo marcó el supervisor), grabación 164904:** desde los 110 s, personas delante de la pantalla tapaban
  2 de los 4 grupos de LEDs. Tras perder el seguimiento más de 1 s, el programa exige ver las 4 esquinas para
  volver a empezar, y nunca las juntó aunque 2 LEDs reales se veían. Pendiente: recuperar el seguimiento con 3
  esquinas que encajen con la pared.
- **A2 — verificado (17/12), grabación 165602.** Con los 4 LEDs de la pared apagados (20-45 s y 70-85 s) la cámara
  sigue apuntando a la pantalla y no aparece ninguna luz roja, tampoco las de arriba-izquierda (0,00 por cuadro
  contra 2,00 con los LEDs encendidos). Las luces de más son reflejos de los LEDs de la PARED sobre una parte del
  fusil delante de la cámara, no LEDs de la placa (corrige lo que se le había dicho al usuario). La imagen proyectada
  no generó falsos LEDs con los LEDs apagados. Los reflejos se concentran en (230,120) y (280,100) y se reparten en
  la zona x 200-350, y 60-145 (640, volteada); una esquina real cae en esa zona en el 0,3-3,9 % de los cuadros con 4
  esquinas.
  **Recomendación (c)2 probada y DESCARTADA como software:** con `zona_reflejos` = [200, 60, 350, 145] reprocesando
  161126/161945/162352/165602: cuadros con mira 1257/3053/7039/1090 (sin zona 1257/3020/7044/1090), con 4 esquinas
  1226/2727/6658/971 (sin zona 1229/2838/6674/988); la mira cambia > 10 mm en 0/57/34/2 cuadros porque el LED real
  AI entra en la zona al apuntar abajo y se reemplaza por una estimación ~10 px corrida (scratchpad\a2_comparacion.jpg).
  Los reflejos ya los resuelven A1 (unión 5 px) y LucesFijas. Queda desactivada (`zona_reflejos` = [], opcional).
  Solución recomendada: física (negro mate en la parte del fusil que se ve arriba, o visera en la cámara).
