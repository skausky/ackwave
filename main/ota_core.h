// Updates from the hub, over the boards' own sealed link (no network joined). Pure logic,
// tested on the PC (test/test_core.c); the flash and radio parts are in main.c.
//
// Every board runs the same firmware, so the hub hands out the very image it runs.
//  1. Someone presses the board's BOOT button three times: for OTA_WINDOW_MS, and only
//     then, the board asks the hub what it has (OTA_ASK_V, offset OTA_INFO_OFF).
//  2. The hub answers with its image's 128-byte tag: size, number, SHA-256, signature.
//     The board checks the signature (ECDSA P-256; the private key stays on the owner's
//     PC, tools/sign_fw.py) and that the number is newer than its own, before it writes
//     anything. So neither the hub, nor the Pi, nor an old signed image can change a board.
//  3. The board asks for the image OTA_BURST chunks at a time and writes them to its other
//     slot. A lost chunk: it asks again from there. An answer names the ask it is for, so
//     a recording of an earlier update fits nowhere.
//  4. The whole image's SHA-256 must match. It then runs on trial: if the hub hasn't
//     answered its reports within OTA_TRIAL_MS, or it crashes, the old one comes back.
// Both frames are sealed like reports and orders (AES-CCM, the board's key; the same
// counters make the nonce, so none is used twice).
#pragma once
#include "csi_core.h"

#define OTA_CHUNK     1024
#define OTA_BURST     4                        // chunks an ask brings
#define OTA_BUF       (OTA_CHUNK * OTA_BURST)  // one flash sector
#define OTA_TAG_LEN   128                      // right after the image in flash
#define OTA_SIGNED    64                       // of it, what the signature covers
#define OTA_INFO_OFF  0xFFFFFFFFu
#define OTA_FRAME_MAX (53 + 6 + 8 + OTA_CHUNK + CCM_TAG)
#define OTA_WINDOW_MS 300000u
#define OTA_TRIAL_MS  300000u
#define OTA_PRESSES   3
#define OTA_PRESS_MS  3000u                    // all of them within this

static inline void ota_put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static inline uint32_t ota_get32(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

// The tag: "ACKWOTA1", size, number (both little-endian), SHA-256 of the image, version (16), then r, s
typedef struct { uint32_t size, num; uint8_t sha[32]; char ver[17]; uint8_t raw[OTA_TAG_LEN]; } ota_info_t;
static inline bool ota_parse_info(const uint8_t *raw, int len, uint32_t max_size, ota_info_t *o) {
    if (!raw || len != OTA_TAG_LEN || memcmp(raw, "ACKWOTA1", 8) != 0) return false;
    o->size = ota_get32(raw + 8);
    o->num = ota_get32(raw + 12);
    if (o->size < 1024 || max_size < OTA_TAG_LEN || o->size > max_size - OTA_TAG_LEN || !o->num) return false;
    memcpy(o->sha, raw + 16, 32);
    for (int i = 0; i < 16; i++) o->ver[i] = raw[48 + i] > 0x20 && raw[48 + i] < 0x7f && raw[48 + i] != ',' ? (char)raw[48 + i] : '\0';
    o->ver[16] = '\0';
    memcpy(o->raw, raw, OTA_TAG_LEN);
    return true;
}

// A sealed frame of kind v from `me` to `to`. boot, n: the sender's counters. Returns its length.
static inline int ota_seal(uint8_t out[OTA_FRAME_MAX], uint8_t v, const uint8_t me[6], const uint8_t to[6], int ch,
                           uint32_t boot, uint32_t n, uint32_t a, uint32_t b, const uint8_t *data, int len,
                           aes_block_fn enc, void *key) {
    if (len < 0 || len > OTA_CHUNK) return 0;
    memset(out, 0, 53);
    hello_head(out, to, me, NULL, ch);
    out[32] = v;
    memcpy(out + 40, me, 6);
    ota_put32(out + 46, boot);
    for (int i = 0; i < 3; i++) out[50 + i] = (uint8_t)(n >> (8 * i));
    uint8_t *m = out + 53;
    memcpy(m, to, 6);
    ota_put32(m + 6, a);
    ota_put32(m + 10, b);
    if (len) memcpy(m + 14, data, (size_t)len);
    uint8_t nn[CCM_NONCE], ad[HELLO_AAD_LEN];
    hello_nonce(out, nn);
    hello_aad(out, ad);
    ccm_seal(enc, key, nn, ad, HELLO_AAD_LEN, m, 14 + len, m);
    return 53 + 14 + len + CCM_TAG;
}

// The callback's quick look, no key: such a frame, to us
static inline bool ota_is(const uint8_t *f, int len, uint8_t v, const uint8_t me[6]) {
    return f && len >= 53 + 14 + CCM_TAG && len <= OTA_FRAME_MAX && f[0] == 0xD0 && f[32] == v &&
           memcmp(f + 24, HELLO_MAGIC, sizeof HELLO_MAGIC) == 0 && memcmp(f + 4, me, 6) == 0;
}

// Opened in place. False: another key, changed, or sealed for another board.
typedef struct { uint8_t from[6]; uint32_t boot, n, a, b; const uint8_t *data; int len; } ota_msg_t;
static inline bool ota_open(uint8_t *f, int len, uint8_t v, const uint8_t me[6], aes_block_fn enc, void *key, ota_msg_t *o) {
    if (!ota_is(f, len, v, me)) return false;
    uint8_t nn[CCM_NONCE], ad[HELLO_AAD_LEN], *m = f + 53;
    int mlen = len - 53 - CCM_TAG;
    hello_nonce(f, nn);
    hello_aad(f, ad);
    if (!ccm_open(enc, key, nn, ad, HELLO_AAD_LEN, m, mlen, m) || memcmp(m, me, 6) != 0) return false;
    memcpy(o->from, f + 40, 6);
    o->boot = ota_get32(f + 46);
    o->n = (uint32_t)f[50] | (uint32_t)f[51] << 8 | (uint32_t)f[52] << 16;
    o->a = ota_get32(m + 6);
    o->b = ota_get32(m + 10);
    o->data = m + 14;
    o->len = mlen - 14;
    return true;
}

// The receiving side: one burst at a time, in order
typedef struct { uint32_t size, got, ask; int have; uint8_t buf[OTA_BUF]; } ota_rx_t;
static inline int ota_burst_len(const ota_rx_t *r) {
    uint32_t left = r->size - r->got;
    return left < OTA_BUF ? (int)left : OTA_BUF;
}
// a = the ask it answers, b = its offset. True once the burst is whole.
static inline bool ota_take(ota_rx_t *r, const ota_msg_t *m) {
    int want = ota_burst_len(r) - r->have;
    if (want > OTA_CHUNK) want = OTA_CHUNK;
    if (m->a != r->ask || want <= 0 || m->b != r->got + (uint32_t)r->have || m->len != want) return false;
    memcpy(r->buf + r->have, m->data, (size_t)want);
    r->have += want;
    return r->have == ota_burst_len(r);
}

// The button: true at the third short press within OTA_PRESS_MS
typedef struct { uint32_t t[OTA_PRESSES]; int n; } ota_btn_t;
static inline bool ota_press(ota_btn_t *b, uint32_t now) {
    if (b->n && now - b->t[0] > OTA_PRESS_MS) {              // the first is too old: drop it
        for (int i = 1; i < b->n; i++) b->t[i - 1] = b->t[i];
        b->n--;
        return ota_press(b, now);
    }
    b->t[b->n++] = now;
    if (b->n < OTA_PRESSES) return false;
    b->n = 0;
    return true;
}
