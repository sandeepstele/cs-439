/*
 * tag_packet.h - build a BLE ADV_NONCONN_IND and its backscatter switch pattern
 * on the tag itself, so the advertised name can change at run time.
 *
 * It reproduces, operation for operation where it matters, the Python path the
 * bench has validated:
 *   ble/ble_phy.py        named_pdu, crc24, whiten, build_packet
 *   ble/gfsk.py           phase(): BT 0.5 Gaussian, h 0.5, 80 samples per bit
 *   tag/tag_waveform.py   switch_pattern(): cos(2*pi*f_sub*n/f_ctrl - phase) >= 0
 * tag/check_c_generator.py compiles this file on the host and compares its
 * output with the Python generator; the firmware also compares it on the chip
 * against the compiled-in Python pattern at every boot.
 *
 * Speed: the ESP32-C6 has no floating-point unit. The Gaussian filter spans
 * +/-2 bits, so each tick's frequency depends only on 5 bits. tp_init() folds
 * the 321-tap kernel into a table indexed by those 5 bits and the tick within
 * the bit; a pattern then costs a table lookup, an add and a range test per
 * tick. The cosine sign is taken from the angle reduced modulo 2*pi.
 *
 * Ties: at some ticks the ideal waveform sits exactly on a zero crossing (a bit
 * boundary inside a run, where the angle lands on pi/2 to within 1e-12). Either
 * value is then equally right - the edge moves by half a 12.5 ns tick - and
 * rounding decides it differently here than in numpy. tp_build_pattern() can
 * report those ticks so the comparisons skip them and count everything else.
 *
 * Plain C99, no allocation. Bits go over the air least significant bit first;
 * the SPI pattern is packed most significant bit first, one tick per bit.
 */
#pragma once
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define TP_SPS 80                 /* 80 MHz control ticks per 1 Mbit/s bit */
#define TP_F_CTRL 80000000.0
#define TP_F_SUB 8000000.0
#define TP_MAX_NAME 26            /* 31 AD bytes - flags (3) - name header (2) */
#define TP_MAX_PACKET 47          /* preamble 1 + access address 4 + PDU 39 + CRC 3 */
#define TP_MAX_PATTERN_BYTES (TP_MAX_PACKET * TP_SPS)   /* 8 bits * 80 ticks / 8 = 3760 */
#define TP_KERNEL_HALF (2 * TP_SPS)

typedef struct {
  double inc[32][TP_SPS];   /* phase increment per tick, by 5-bit context */
} tp_tables;

static const uint8_t TP_ACCESS_ADDRESS[4] = {0xd6, 0xbe, 0x89, 0x8e};

/* ---- packet: ble_phy.py ------------------------------------------------ */

static inline uint8_t tp_bit(const uint8_t *data, size_t i) {
  return (data[i >> 3] >> (i & 7)) & 1;
}

/* crc24(): MSB-first register, input LSB first, output register bits 23..0. */
static void tp_crc24(const uint8_t *data, size_t len, uint8_t out[3]) {
  uint32_t state = 0x555555;
  for (size_t i = 0; i < len * 8; ++i) {
    uint32_t feedback = ((state >> 23) ^ tp_bit(data, i)) & 1;
    state = (state << 1) & 0xFFFFFF;
    if (feedback) state ^= 0x00065B;
  }
  memset(out, 0, 3);
  for (int k = 0; k < 24; ++k) {
    if ((state >> (23 - k)) & 1) out[k >> 3] |= (uint8_t)(1u << (k & 7));
  }
}

/* whiten(): x^7 + x^4 + 1, register seeded with the channel and bit 6 set. */
static void tp_whiten(uint8_t *data, size_t len, int channel) {
  uint32_t state = (uint32_t)channel | 0x40;
  for (size_t i = 0; i < len * 8; ++i) {
    uint32_t feedback = state & 1;
    if (feedback) data[i >> 3] ^= (uint8_t)(1u << (i & 7));
    state >>= 1;
    if (feedback) state ^= 0x44;
  }
}

/* Printable ASCII only: the name must read the same on every phone. */
static int tp_name_ok(const char *name) {
  size_t n = strlen(name);
  if (n < 1 || n > TP_MAX_NAME) return 0;
  for (size_t i = 0; i < n; ++i) {
    if (name[i] < 0x20 || name[i] > 0x7e) return 0;
  }
  return 1;
}

/* Service data for the Environmental Sensing service (UUID 0x181A) carrying a
 * temperature in hundredths of a degree C, signed, little endian - the unit of
 * the Bluetooth Temperature characteristic (0x2A6E). Six bytes of AD. */
#define TP_TEMP_AD_LEN 6
static void tp_temp_ad(int16_t centi_c, uint8_t out[TP_TEMP_AD_LEN]) {
  out[0] = 5; out[1] = 0x16; out[2] = 0x1a; out[3] = 0x18;
  out[4] = (uint8_t)((uint16_t)centi_c & 0xff); out[5] = (uint8_t)((uint16_t)centi_c >> 8);
}

/* named_pdu() + build_packet(), with optional extra AD structures after the
 * name (already formatted: length, type, value). addr is in on-air order (0x01
 * .. 0xc6 for C6:05:04:03:02:01). Returns the packet length in bytes, or 0. */
static size_t tp_build_packet_ad(const char *name, const uint8_t *extra, size_t extra_len,
                                 const uint8_t addr[6], int channel, uint8_t out[TP_MAX_PACKET]) {
  if (!tp_name_ok(name) || channel < 37 || channel > 39) return 0;
  size_t n = strlen(name);
  if (3 + 2 + n + extra_len > 31) return 0;           /* legacy advertising data limit */
  uint8_t pdu[39];
  size_t p = 0;
  pdu[p++] = 0x42;                 /* ADV_NONCONN_IND, TxAdd = random */
  pdu[p++] = (uint8_t)(6 + 3 + 2 + n + extra_len);
  memcpy(pdu + p, addr, 6); p += 6;
  pdu[p++] = 0x02; pdu[p++] = 0x01; pdu[p++] = 0x04;     /* flags: no BR/EDR */
  pdu[p++] = (uint8_t)(n + 1); pdu[p++] = 0x09;          /* complete local name */
  memcpy(pdu + p, name, n); p += n;
  if (extra_len) { memcpy(pdu + p, extra, extra_len); p += extra_len; }

  size_t o = 0;
  out[o++] = 0xaa;                 /* the access address starts with a 0 bit */
  memcpy(out + o, TP_ACCESS_ADDRESS, 4); o += 4;
  memcpy(out + o, pdu, p);
  tp_crc24(pdu, p, out + o + p);
  tp_whiten(out + o, p + 3, channel);
  return o + p + 3;
}

static size_t tp_build_packet(const char *name, const uint8_t addr[6], int channel,
                              uint8_t out[TP_MAX_PACKET]) {
  return tp_build_packet_ad(name, NULL, 0, addr, channel, out);
}

/* ---- waveform: gfsk.py + tag_waveform.py ------------------------------- */

/* Fold gfsk.py's kernel into per-context increments. Arithmetic follows the
 * Python expressions in the same order. */
static void tp_init(tp_tables *t) {
  static double kernel[2 * TP_KERNEL_HALF + 1];
  double sum = 0.0;
  for (int i = 0; i <= 2 * TP_KERNEL_HALF; ++i) {
    double x = (double)(i - TP_KERNEL_HALF) / TP_SPS;
    double a = (M_PI * 0.5) * x;
    kernel[i] = exp(-2.0 * (a * a) / log(2.0));
    sum += kernel[i];
  }
  for (int i = 0; i <= 2 * TP_KERNEL_HALF; ++i) kernel[i] /= sum;

  /* weight of the bit m places away (m = -2..2) at tick j of the current bit */
  static double w[5][TP_SPS];
  memset(w, 0, sizeof w);
  for (int j = 0; j < TP_SPS; ++j) {
    for (int d = -TP_KERNEL_HALF; d <= TP_KERNEL_HALF; ++d) {
      int s = j + d;
      int m = (s >= 0) ? s / TP_SPS : -((-s + TP_SPS - 1) / TP_SPS);
      w[m + 2][j] += kernel[d + TP_KERNEL_HALF];
    }
  }
  const double k = 2.0 * M_PI * 250000.0;
  for (int ctx = 0; ctx < 32; ++ctx) {
    for (int j = 0; j < TP_SPS; ++j) {
      double shaped = 0.0;
      for (int m = 0; m < 5; ++m) shaped += ((ctx >> m) & 1) ? w[m][j] : -w[m][j];
      t->inc[ctx][j] = k * shaped / TP_F_CTRL;
    }
  }
}

#define TP_TIE 1e-9   /* |angle| this close to pi/2 (mod pi): a zero crossing */

/* switch_pattern() + pack(). Returns pattern bytes (len * 80), or 0. If ties is
 * not NULL it gets a bit set, in the same packing, for every tie tick. */
static size_t tp_build_pattern(const tp_tables *t, const uint8_t *packet, size_t len,
                               uint8_t *out, uint8_t *ties) {
  if (!len || len > TP_MAX_PACKET) return 0;
  const long nbits = (long)len * 8;
  const double step = 2.0 * M_PI * TP_F_SUB;
  const double two_pi = 2.0 * M_PI, half_pi = M_PI / 2.0;
  memset(out, 0, len * TP_SPS);
  if (ties) memset(ties, 0, len * TP_SPS);
  double phase = 0.0;
  long n = 0;
  for (long b = 0; b < nbits; ++b) {
    int ctx = 0;
    for (int m = -2; m <= 2; ++m) {
      long i = b + m;
      if (i < 0) i = 0;                 /* gfsk.py pads with the edge values */
      if (i >= nbits) i = nbits - 1;
      ctx |= tp_bit(packet, (size_t)i) << (m + 2);
    }
    const double *inc = t->inc[ctx];
    for (int j = 0; j < TP_SPS; ++j, ++n) {
      double angle = step * (double)n / TP_F_CTRL - phase;
      double r = fabs(remainder(angle, two_pi));
      if (r <= half_pi) out[n >> 3] |= (uint8_t)(0x80u >> (n & 7));
      if (ties && fabs(r - half_pi) < TP_TIE) ties[n >> 3] |= (uint8_t)(0x80u >> (n & 7));
      phase += inc[j];
    }
  }
  return (size_t)n / 8;
}

/* Compare a pattern with a reference, ignoring tie ticks. Returns the number of
 * ticks that differ elsewhere; *tied gets the number that differ at ties. */
static size_t tp_compare(const uint8_t *a, const uint8_t *ref, const uint8_t *ties,
                         size_t bytes, size_t *tied) {
  size_t other = 0, at_tie = 0;
  for (size_t i = 0; i < bytes; ++i) {
    uint8_t d = a[i] ^ ref[i];
    for (; d; d &= (uint8_t)(d - 1)) {
      uint8_t lowest = d & (uint8_t)-d;
      if (ties[i] & lowest) ++at_tie; else ++other;
    }
  }
  if (tied) *tied = at_tie;
  return other;
}
