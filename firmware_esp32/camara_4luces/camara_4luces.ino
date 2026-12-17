// Camara del arma para 4 LUCES - ESP32-S3 + OV5640. Basado en firmware_panel_fw (repo simulador-de-tiro).
// La placa NO detecta: envia la imagen (JPEG) a la PC y la PC busca las 4 luces rojas (prueba_4luces.py).
// Asi se ve la imagen real de la camara y la deteccion se puede mejorar sin volver a cargar el firmware.
//
// Paquete: A5 5A | tipo u8 | largo u32 LE | datos | CRC16 LE (CCITT, inicio FFFF, sobre tipo+largo+datos)
// Placa -> PC: 0x01 ESTADO, 0x02 GATILLO apretado (u32 disparos, u32 ms), 0x08 GATILLO suelto (u32 ms),
//              0x03 CUADRO (JPEG), 0x04 HOLA (texto), 0x06 REGISTRO leido (u16 dir, u8 valor)
// PC -> placa: 0x81 VIDEO (u8 1/0)          0x82 TAMANO (u8 0=160x120 1=320x240 2=640x480)
//              0x84 PING (contesta HOLA)    0x87 EXPOSICION (u8 modo 0=auto 1=manual, u16 exposicion, u8 ganancia 0-64)
//              0x88 REGISTRO (u16 dir, u8 valor; se reaplica al cambiar tamano)   0x89 LEER_REGISTRO (u16 dir)
//              0x8A BORRAR_REGISTROS        0x8B ZOOM (u8 1 o 2; solo en 640x480)
//              0x8C CALIDAD_JPEG (u8 4-40; menor = mejor imagen, mas datos)
//              0x8D RELOJ (u8 mult, sys_div, pre_div, root_div, pclk_div; mult 0 = el del controlador)
// Si la PC no envia nada durante 5 s, la camara se apaga sola (no se calienta sin uso).
// Arduino: ESP32S3 Dev Module, USB CDC On Boot = Enabled, PSRAM = OPI PSRAM, Flash 16MB.
#include "esp_camera.h"
#include "driver/ledc.h"

#define XCLK_GPIO_NUM  15
#define SIOD_GPIO_NUM   4
#define SIOC_GPIO_NUM   5
#define PIN_GATILLO    14
#define PIN_MOTOR      38          // motor vibrador: queda apagado en este firmware
const bool APRETADO_ES_ALTO = true;
const unsigned long ANTIRREBOTE_MS = 20, ENTRE_DISPAROS_MS = 80, ESTADO_MS = 200, SIN_PC_MS = 5000;

bool camOk = false, camOn = false, video = false;
esp_err_t camErr = ESP_OK;
uint16_t ancho = 320, alto = 240, fps10 = 0;
uint32_t cuadros = 0, framesVentana = 0, disparos = 0;
unsigned long tFps = 0, tEstado = 0, tUltimoPC = 0, tCambio = 0, tUltimoDisparo = 0;
bool gatillo = false, lectura = false;

uint16_t crc16(const uint8_t *d, size_t n, uint16_t c = 0xFFFF) {
  while (n--) { c ^= (uint16_t)(*d++) << 8; for (int i = 0; i < 8; i++) c = (c & 0x8000) ? (c << 1) ^ 0x1021 : (c << 1); }
  return c;
}
void enviar(uint8_t tipo, const uint8_t *p, uint32_t n) {
  uint8_t cab[7] = {0xA5, 0x5A, tipo, (uint8_t)n, (uint8_t)(n >> 8), (uint8_t)(n >> 16), (uint8_t)(n >> 24)};
  uint16_t c = crc16(cab + 2, 5); c = crc16(p, n, c);
  Serial.write(cab, 7); if (n) Serial.write(p, n);
  uint8_t t[2] = {(uint8_t)c, (uint8_t)(c >> 8)}; Serial.write(t, 2);
}

// ---------- camara
uint8_t expModo = 1, expGan = 0, calidad = 12, zoom = 1; uint16_t expValor = 300;
uint8_t pll[5] = {80, 1, 1, 1, 4};          // ~31 cuadros/s en 320x240 (el controlador deja ~6)
uint16_t regDir[12]; uint8_t regVal[12], nReg = 0;

void aplicarExposicion() {
  if (!camOn) return;
  sensor_t *s = esp_camera_sensor_get();
  bool autom = expModo == 0;
  s->set_exposure_ctrl(s, autom); s->set_gain_ctrl(s, autom);
  if (!autom) { s->set_aec_value(s, expValor); s->set_agc_gain(s, expGan); }
}
void aplicarRegistros() {
  if (!camOn) return;
  sensor_t *s = esp_camera_sensor_get();
  for (int i = 0; i < nReg; i++) s->set_reg(s, regDir[i], 0xff, regVal[i]);
}
void aplicarPll() {
  if (!camOn || !pll[0]) return;
  sensor_t *s = esp_camera_sensor_get();
  s->set_pll(s, false, pll[0], pll[1], pll[2], false, pll[3], true, pll[4]);
}
void aplicarZoom() {
  if (!camOn || zoom != 2 || ancho != 640) return;
  sensor_t *s = esp_camera_sensor_get();
  // ventana central 1344x992 de 2624x1952 con binning 2x2 = 640x480 con el doble de detalle (como panel_fw)
  s->set_res_raw(s, 640, 480, 1983, 1471, 16, 8, 2060, 984, 640, 480, true, true);
}
void aplicarTodo() {                         // cambiar el tamano reinicia registros del sensor
  if (!camOn) return;
  sensor_t *s = esp_camera_sensor_get();
  framesize_t f = ancho == 160 ? FRAMESIZE_QQVGA : ancho == 640 ? FRAMESIZE_VGA : FRAMESIZE_QVGA;
  s->set_framesize(s, f);
  s->set_vflip(s, 1); s->set_hmirror(s, 1);
  s->set_quality(s, calidad);
  aplicarZoom(); aplicarPll(); aplicarExposicion(); aplicarRegistros();
}
void encenderCamara() {
  if (camOn) return;
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = 11; c.pin_d1 = 9; c.pin_d2 = 8; c.pin_d3 = 10; c.pin_d4 = 12; c.pin_d5 = 18; c.pin_d6 = 17; c.pin_d7 = 16;
  c.pin_xclk = XCLK_GPIO_NUM; c.pin_pclk = 13; c.pin_vsync = 6; c.pin_href = 7;
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM; c.pin_pwdn = -1; c.pin_reset = -1;
  c.xclk_freq_hz = 16000000; c.pixel_format = PIXFORMAT_JPEG; c.frame_size = FRAMESIZE_VGA;  // buffers del tamano mayor
  c.jpeg_quality = calidad; c.fb_count = 2; c.fb_location = CAMERA_FB_IN_PSRAM; c.grab_mode = CAMERA_GRAB_LATEST;
  camErr = esp_camera_init(&c);
  camOn = camErr == ESP_OK;
  if (camOn) { camOk = true; aplicarTodo(); }
  fps10 = 0; framesVentana = 0; tFps = millis();
}
void apagarCamara() {
  if (!camOn) return;
  sensor_t *s = esp_camera_sensor_get();
  s->set_reg(s, 0x3008, 0xff, 0x42);         // OV5640 en reposo
  esp_camera_deinit(); camOn = false; fps10 = 0;
  pinMode(XCLK_GPIO_NUM, OUTPUT); digitalWrite(XCLK_GPIO_NUM, LOW);
}

// ---------- comandos
void comando(uint8_t t, const uint8_t *p, uint32_t n) {
  tUltimoPC = millis();
  if (t == 0x81 && n >= 1) { video = p[0]; if (video) encenderCamara(); else apagarCamara(); }
  else if (t == 0x82 && n >= 1) {
    ancho = p[0] == 0 ? 160 : p[0] == 2 ? 640 : 320; alto = p[0] == 0 ? 120 : p[0] == 2 ? 480 : 240;
    aplicarTodo();
  }
  else if (t == 0x84) {
    char h[64]; int m = snprintf(h, sizeof(h), "CAMARA_4LUCES v1 cam=0x%x %ux%u", (unsigned)camErr, ancho, alto);
    enviar(0x04, (const uint8_t *)h, m);
  }
  else if (t == 0x87 && n >= 4) { expModo = p[0]; expValor = p[1] | p[2] << 8; expGan = p[3]; aplicarExposicion(); }
  else if (t == 0x88 && n >= 3) {
    uint16_t d = p[0] | p[1] << 8; int i = 0;
    while (i < nReg && regDir[i] != d) i++;
    if (i < 12) { regDir[i] = d; regVal[i] = p[2]; if (i == nReg) nReg++; }
    aplicarRegistros();
  }
  else if (t == 0x89 && n >= 2 && camOn) {
    uint16_t d = p[0] | p[1] << 8; sensor_t *s = esp_camera_sensor_get();
    uint8_t r[3] = {p[0], p[1], (uint8_t)s->get_reg(s, d, 0xff)}; enviar(0x06, r, 3);
  }
  else if (t == 0x8A) { nReg = 0; aplicarTodo(); }
  else if (t == 0x8B && n >= 1) { zoom = p[0] == 2 ? 2 : 1; aplicarTodo(); }
  else if (t == 0x8C && n >= 1) { calidad = p[0] < 4 ? 4 : (p[0] > 40 ? 40 : p[0]); if (camOn) esp_camera_sensor_get()->set_quality(esp_camera_sensor_get(), calidad); }
  else if (t == 0x8D && n >= 5) { memcpy(pll, p, 5); aplicarPll(); aplicarExposicion(); }
}
void leerComandos() {
  static uint8_t buf[16], cab[4], est = 0, tipo = 0; static uint32_t n = 0, i = 0;
  while (Serial.available()) {
    uint8_t b = Serial.read();
    switch (est) {
      case 0: if (b == 0xA5) est = 1; break;
      case 1: est = (b == 0x5A) ? 2 : 0; break;
      case 2: tipo = b; i = 0; est = 3; break;
      case 3: cab[i++] = b; if (i == 4) { n = cab[0] | cab[1] << 8; i = 0; est = (n > sizeof(buf)) ? 0 : (n ? 4 : 5); } break;
      case 4: buf[i++] = b; if (i == n) { i = 0; est = 5; } break;
      case 5: i++; if (i == 2) { comando(tipo, buf, n); est = 0; } break;   // CRC: la PC lo envia, aqui no se exige
    }
  }
}

void setup() {
  pinMode(PIN_MOTOR, OUTPUT); digitalWrite(PIN_MOTOR, LOW);   // antes que nada: motor apagado
  // LEDs de la placa apagados (la camara veia su reflejo): el LED de colores puede estar en GPIO48
  // (DevKitC v1.0 y clones) o en GPIO38 (v1.1); se apagan los dos. El LED de encendido (PWR) y el de
  // carga no se manejan por programa: van directo a la alimentacion.
  rgbLedWrite(48, 0, 0, 0);
  rgbLedWrite(PIN_MOTOR, 0, 0, 0);                            // un instante de datos: el motor no alcanza a moverse
  pinMode(PIN_MOTOR, OUTPUT); digitalWrite(PIN_MOTOR, LOW);
  Serial.begin(2000000); Serial.setTxTimeoutMs(20);
  pinMode(PIN_GATILLO, INPUT);
  encenderCamara(); apagarCamara();            // se prueba al arrancar (cam_ok) y queda apagada
  tFps = millis();
}

void loop() {
  leerComandos();
  unsigned long ahora = millis();
  if (camOn && ahora - tUltimoPC > SIN_PC_MS) { video = false; apagarCamara(); }
  // gatillo con antirrebote (un paso por la ranura = un disparo)
  bool apretado = (digitalRead(PIN_GATILLO) == HIGH) == APRETADO_ES_ALTO;
  if (apretado != lectura) { lectura = apretado; tCambio = ahora; }
  if (ahora - tCambio >= ANTIRREBOTE_MS && apretado != gatillo &&
      !(apretado && tUltimoDisparo && ahora - tUltimoDisparo < ENTRE_DISPAROS_MS)) {
    gatillo = apretado;
    if (gatillo) { disparos++; tUltimoDisparo = ahora; uint32_t e[2] = {disparos, (uint32_t)ahora}; enviar(0x02, (uint8_t *)e, 8); }
    else { uint32_t e = ahora; enviar(0x08, (uint8_t *)&e, 4); }
  }
  // video: cada cuadro nuevo que entrega la camara
  if (video && camOn) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) { enviar(0x03, fb->buf, fb->len); esp_camera_fb_return(fb); cuadros++; framesVentana++; }
    if (ahora - tFps >= 1000) { fps10 = framesVentana * 10000UL / (ahora - tFps); framesVentana = 0; tFps = ahora; }
  }
  if (ahora - tEstado >= ESTADO_MS) {
    tEstado = ahora;
    uint8_t e[20];
    uint32_t up = ahora; memcpy(e, &up, 4); memcpy(e + 4, &cuadros, 4); memcpy(e + 8, &disparos, 4);
    memcpy(e + 12, &fps10, 2); memcpy(e + 14, &ancho, 2); memcpy(e + 16, &alto, 2);
    e[18] = (camOk ? 1 : 0) | (camOn ? 2 : 0) | (video ? 4 : 0) | (gatillo ? 8 : 0);
    e[19] = (uint8_t)temperatureRead();
    enviar(0x01, e, 20);
  }
}
