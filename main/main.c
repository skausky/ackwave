#include <stdio.h>
#include <string.h>
#include <inttypes.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "driver/rmt_tx.h"
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "mbedtls/aes.h"
#include "esp_app_desc.h"
#include "mbedtls/sha256.h"
#include "freertos/semphr.h"
#define CSI_PKT_BUF 128          // = CSI_OUT_LEN: the queue holds only what is sent
#include "csi_core.h"
#include "ota_core.h"
#include "esp_ota_ops.h"
#include "esp_image_format.h"
#include "mbedtls/ecdsa.h"

// The network to watch is chosen at run time (`./csi network`: SCAN, then
// USE,<name>) and saved on the board. main/my_network.h (git-ignored) may set
// MY_SSID as the default for a board that has none saved yet, plus local
// hardware settings. The board never joins the network: no password is needed.
#if __has_include("my_network.h")
#include "my_network.h"
#endif
#if __has_include("update_key.h")
#include "update_key.h"            // whose updates this board takes (tools/sign_fw.py); none: USB only
#endif
#ifndef MY_SSID
#define MY_SSID ""                // none: wait for USE,<name> from the PC
#endif

// ---------------- EDIT THESE ----------------
#ifndef MAX_CH
#define MAX_CH         13        // use 11 in the US
#endif
#ifndef POKE_HZ
#define POKE_HZ        100       // Null frames/s sent to the AP for ACK CSI; 0 = off
#endif
#ifndef SAT_DEV_HZ
#define SAT_DEV_HZ     200       // a satellite's device pokes/s (DEVHZ changes it; the hub: POKE_HZ)
#endif
#ifndef CSI_PROBE
#define CSI_PROBE      0         // 1 = log every CSI/ACK callback (hardware bring-up)
#endif
#ifndef BOARD_HT_POKE
#define BOARD_HT_POKE  0         // experiment: pokes to another board go at HT MCS0, so that board
#endif                           // can measure HT CSI from the poke itself (see probe_report.py)
#ifndef BUZZER_GPIO
#define BUZZER_GPIO    -1        // piezo pin, -1 = no buzzer
#endif
#ifndef BUZZER_ACTIVE
#define BUZZER_ACTIVE  0         // 0 = passive piezo (PWM tone), 1 = active buzzer
#endif
#ifndef CAL_BUTTON_GPIO
#define CAL_BUTTON_GPIO 0        // press to recalibrate (BOOT button); -1 = none
#endif
#ifndef CAL_DELAY_S
#define CAL_DELAY_S    5         // after a button press: time to step away
#endif
#ifndef LED_GPIO
#define LED_GPIO       48        // on-board RGB LED (WS2812): 48 on most S3 boards,
#endif                           // 38 on DevKitC-1 v1.1; -1 = no LED
#ifndef OUT_GPIO
#define OUT_GPIO       5         // light module IN (MOSFET or relay module); -1 = none
#endif
#ifndef OUT_ACTIVE_HIGH
#define OUT_ACTIVE_HIGH 1        // 1 = the module switches on with the pin high, 0 = low
#endif
#ifndef OUT_MODE
#define OUT_MODE       OUT_MODE_MOTION  // off / motion / on (OUT_MODE_* in csi_core.h)
#endif
#ifndef OUT_OFF_S
#define OUT_OFF_S      60        // "motion": off after this many seconds of stillness
#endif
#ifndef LED_BRIGHT
#define LED_BRIGHT     40        // motion colour brightness, 1-255
#endif
// Detector thresholds, multiples of the measured quiet level. Lower = more
// sensitive. Defaults (md_cfg_default in csi_core.h): short 2.8/2.0, long 1.4/1.2
// #define MD_ON_SHORT 2.8f
// #define MD_ON_LONG  1.5f
// --------------------------------------------

#if CAL_BUTTON_GPIO >= 0 && CAL_BUTTON_GPIO == BUZZER_GPIO
#error "CAL_BUTTON_GPIO and BUZZER_GPIO must differ"
#endif
#if OUT_GPIO >= 0 && (OUT_GPIO == BUZZER_GPIO || OUT_GPIO == CAL_BUTTON_GPIO || OUT_GPIO == LED_GPIO)
#error "OUT_GPIO must differ from BUZZER_GPIO, CAL_BUTTON_GPIO and LED_GPIO"
#endif
#if LED_GPIO >= 0 && (LED_GPIO == BUZZER_GPIO || LED_GPIO == CAL_BUTTON_GPIO)
#error "LED_GPIO must differ from BUZZER_GPIO and CAL_BUTTON_GPIO"
#endif

#define LOST_MS        2000      // rescan after 2 s without beacons/CSI
#define DWELL_MS       150       // > one beacon interval (~102 ms)
#define POLL_MS        50
#define ACK_WIN_US     10000     // sanity bound only: ACKs are matched by dmac
#define CSI_OUT_LEN    128       // bytes sent per packet: LLTF only (all we use)
_Static_assert(CSI_OUT_LEN <= CSI_PKT_BUF, "the CSI queue must hold what is sent");
#define STATS_MS       5000
#define CALIB_EVERY_US 5000000   // CALIB line period (also sent on every change)
#ifndef BUZZER_HZ
#define BUZZER_HZ      2700      // tone for a passive piezo (try a sweep: BEEP,700,<hz>)
#endif
#define BEEP_MS        150
#ifndef BUZZER_VOL
#define BUZZER_VOL     1         // loudness, % PWM duty (1 = quietest, shown as 2 %; 50 = full)
#endif
#ifndef MOTION_ALARM
#define MOTION_ALARM   0         // 1 = loop a two-tone siren while motion lasts (instead of one chime)
#endif
#ifndef BEEP_GAP_MS
#define BEEP_GAP_MS    30000     // at most one motion beep per this long
#endif
#ifndef LINK_MIN_ACKS
#define LINK_MIN_ACKS  50        // router ACKs/s below this = weak link: no motion beeps
#endif
#ifndef LINK_MIN_RSSI
#define LINK_MIN_RSSI  (-85)     // ...or a signal below this (dBm)
#endif
#ifndef BUZZER_SOFT_HZ
#define BUZZER_SOFT_HZ 2000      // pitch of the quieter status sounds
#endif
#ifndef BEEP_AFTER_MS
#define BEEP_AFTER_MS  2000      // beep once motion has lasted this long; 0 = at once
#endif
#define WIFI_CORE      0         // default Wi-Fi task core

static node_table_t nodes;
static int node_ch[MAX_NODES];   // channel each node was last heard on
static poke_gate_t gate;          // which APs / devices are worth poking
static seen_list_t seen;          // devices heard on our network
static peer_list_t peers;         // other ackwave boards heard (under seen_mux too)
static sat_report_t my_rep;       // what our hellos say (under seen_mux; print_task fills it)
typedef struct { uint8_t f[REPORT_MAX_LEN]; int16_t len; int8_t rssi; } sat_rx_t;
static rep_extra_t my_links;      // our links' scores (print_task fills, under seen_mux)
static rep_extra_t my_breath;     // our breathing reading (print_task fills, under seen_mux)
static rep_extra_t my_ml;         // the learned model's last second (print_task fills, under seen_mux)
// The learned model: two copies, print_task uses ml_models[ml_cur]; MLW (control
// task) fills the other and then switches. Saved as "mlw" (else the built-in).
static ml_model_t ml_models[2], ml_load;
static volatile int ml_cur;
static bool ml_from_pc;            // weights loaded by MLW (else the built-in ones)
static int ml_load_n = -1;         // params received for the model being loaded (-1: none)
static QueueHandle_t sat_q;       // other boards' sealed hellos: opened and printed by the control task

// Keys (from the PC over USB, saved): our own seals our reports; the hub
// also holds its boards' keys (PEERKEY) to open theirs. key_lock guards them;
// AES runs only in tasks (poke and control), never in the Wi-Fi callback.
static mbedtls_aes_context key_ctx, peer_ctx[MAX_PEERS];
static bool have_key;
static uint8_t key_fp[4];          // fingerprint the PC compares with its own
static peer_keys_t pkeys;          // under key_lock
static SemaphoreHandle_t key_lock;
static uint32_t boot_id;           // boot counter (saved, +1 per start): with seq, the nonce
static uint8_t hub_mac[6];         // where our reports go (HUB from the PC, saved)
static volatile bool have_hub;
static hub_link_t hubl;            // the hub's channel as last found (poke task)
static uint8_t rep_ta[6];          // our reports' made-up sender: the hub's ACK comes to it
static volatile uint32_t rep_acked; // set by the Wi-Fi callback when that ACK arrives
static uint32_t n_rep, n_rep_ack;  // reports sent / answered (poke task)
// Orders (csi_core.h). As a board: the hub's orders to us wait in ord_q for
// the control task; the newest one carried out is saved ("ordmk") and told in
// every report. As a hub: one order waiting per board, sent after each of its
// reports until a report says it was carried out.
typedef struct { uint8_t f[ORDER_MAX_LEN]; int16_t len; } ord_rx_t;
static QueueHandle_t ord_q;
static bool have_ord;              // ord_mk holds an order we carried out
static uint32_t ord_mk[2];         // its hub boot, its number
static volatile uint32_t ord_listen_ms; // after an order: wait for the next one on every report until then
#define ORDER_GIVE_UP_MS 120000    // a board that never confirms (older firmware): stop and say so
#define ORDER_EVERY_MS   200       // at most one copy per board this often
typedef struct {
    bool used;
    uint8_t mac[6], ta[6];         // the board, its reports' made-up sender
    uint32_t n, since_ms, sent_ms;
    int16_t len;
    uint8_t f[ORDER_MAX_LEN];
} ord_wait_t;
static ord_wait_t ord_wait[MAX_PEERS];        // under ord_mux
static portMUX_TYPE ord_mux = portMUX_INITIALIZER_UNLOCKED;
static uint32_t ord_count;         // orders and update chunks made this boot (with boot_id: the nonce; control task)
static QueueHandle_t ord_tx_q;     // which ord_wait entry to send now (the Wi-Fi callback asks)
static void nvs_put(const char *key, const void *v, size_t n);
static bool nvs_take(const char *key, void *v, size_t n);
// Updates (ota_core.h). As the hub: boards' asks wait in ota_ask_q for the control task.
// As a board: the answers wait in ota_data_q, made when the window first opens.
#define OTA_ASK_LEN (53 + 14 + CCM_TAG)
typedef struct { uint8_t f[OTA_ASK_LEN]; int16_t len; } ota_ask_t;
typedef struct { uint8_t f[OTA_FRAME_MAX]; int16_t len; } ota_frame_t;
static QueueHandle_t ota_ask_q, ota_data_q;
#define MACF "%02x:%02x:%02x:%02x:%02x:%02x"
#define MACA(m) (m)[0], (m)[1], (m)[2], (m)[3], (m)[4], (m)[5]

static void aes_block(void *ctx, const uint8_t in[16], uint8_t out[16]) {
    mbedtls_aes_crypt_ecb(ctx, MBEDTLS_AES_ENCRYPT, in, out);
}

// Fingerprint = first 4 bytes of SHA-256("ackwave-key" + key): says which key
// without giving it away. tools/web.py computes the same.
static void key_fingerprint(const uint8_t *k, uint8_t fp[4]) {
    uint8_t h[32], buf[11 + 16];
    memcpy(buf, "ackwave-key", 11);
    memcpy(buf + 11, k, 16);
    mbedtls_sha256(buf, sizeof buf, h, 0);
    memcpy(fp, h, 4);
    memset(buf, 0, sizeof buf);
}

static void key_apply(const uint8_t *k) {
    xSemaphoreTake(key_lock, portMAX_DELAY);
    have_key = k != NULL;
    if (k) {
        mbedtls_aes_setkey_enc(&key_ctx, k, 128);
        key_fingerprint(k, key_fp);
    }
    xSemaphoreGive(key_lock);
}

// The boards' keys and their newest counters are saved together ("pkeys"),
// so after a restart the hub still refuses recordings: of an earlier boot,
// and of the current one older than the saved mark (replay_mark). Written
// when a key changes, a board restarts or its seq passes a mark (~8 min).
static void pkeys_save(void) {             // with key_lock held
    static peer_keys_t t;
    t = pkeys;
    for (int i = 0; i < MAX_PEERS; i++) t.k[i].seq = replay_mark(t.k[i].seq);
    nvs_put("pkeys", &t, sizeof t);
    memset(&t, 0, sizeof t);
}

static void pkeys_load(void) {
    if (!nvs_take("pkeys", &pkeys, sizeof pkeys)) memset(&pkeys, 0, sizeof pkeys);
    for (int i = 0; i < MAX_PEERS; i++)
        if (pkeys.k[i].used) mbedtls_aes_setkey_enc(&peer_ctx[i], pkeys.k[i].key, 128);
}

// PEERKEY,<mac>,<fingerprint> per board key held (none: no line)
static void print_peerkeys(void) {
    xSemaphoreTake(key_lock, portMAX_DELAY);
    for (int i = 0; i < MAX_PEERS; i++)
        if (pkeys.k[i].used) {
            uint8_t fp[4];
            key_fingerprint(pkeys.k[i].key, fp);
            printf("PEERKEY," MACF ",%02x%02x%02x%02x\n", MACA(pkeys.k[i].mac), fp[0], fp[1], fp[2], fp[3]);
        }
    xSemaphoreGive(key_lock);
}

// A board's links (SATL,<board>,<target>:<flags>:<ks>:<kl>,...) and, every
// 10 s, who it hears (SURV,<board>,<mac>:<kind>:<rssi>,...); hub only
static void print_tofs(const uint8_t *who, const rep_tof_t *e);
static void print_tofh(const uint8_t *who, const rep_tofh_t *e);
static void print_extra(const uint8_t *who, const rep_extra_t *x) {
    for (int i = 0; i < x->n_tof; i++) print_tofs(who, &x->tof[i]);   // what it timed (TOF)
    if (x->has_tofh) print_tofh(who, &x->tofh);
    static char line[24 + REP_SEEN_MAX * 28];
    if (x->has_ml) {                     // its learned model's last second (ML and FEAT lines, as a board prints its own)
        printf("ML," MACF ",%u,%d,%d,%d\n", MACA(who), x->ml_motion,
               (int)(x->ml_p[0] * 100 / 255), (int)(x->ml_p[1] * 100 / 255), (int)(x->ml_p[2] * 100 / 255));
        printf("FEAT," MACF ",%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f\n", MACA(who), x->ml_f[0] / 1000.0,
               x->ml_f[1] / 1000.0, x->ml_f[2] / 1000.0, x->ml_f[3] / 1000.0, x->ml_f[4] / 1000.0,
               x->ml_f[5] / 1000.0, x->ml_f[6] / 1000.0, x->ml_f[7] / 1000.0);
    }
    if (x->has_breath)                   // its latest breathing reading (BREATH lines, as a board prints its own)
        printf("BREATH," MACF ",%s,%.1f,%u,%u\n", MACA(who),
               x->br_level == BR_CLEAR ? "clear" : x->br_level == BR_POSSIBLE ? "possible" : "none",
               x->br_rate2 / 2.0, x->br_prom, x->br_agree);
    if (x->n_links) {
        int k = snprintf(line, sizeof line, "SATL," MACF, MACA(who));
        for (int i = 0; i < x->n_links && k < (int)sizeof line - 32; i++)
            k += snprintf(line + k, sizeof line - (size_t)k, "," MACF ":%u:%u:%u", MACA(x->link[i].mac),
                          x->link[i].flags, x->link[i].ks, x->link[i].kl);
        printf("%s\n", line);
    }
    if (x->has_cfg) {                    // SATC,<mac>,<devices>,<boards>,<sens>,<devhz>,<sound>,<vol>,<hz>,
        const rep_cfg_t *c = &x->cfg;    //   <led mode>,<bright>,<pattern>,<rgb>,<out mode>,<secs>,<slot>|<slot>[,buzzer|no-buzzer[,slots12]]
        int k = snprintf(line, sizeof line, "SATC," MACF ",%d,%d,%u,%u,%s,%u,%u,%s,%u,%s,%06" PRIx32 ",%s,%u,", MACA(who),
                         c->pol & POL_DEVICES ? 1 : 0, c->pol & POL_BOARDS ? 1 : 0, c->sens, c->devhz,
                         c->snd_mode <= SND_ALARM ? SND_NAMES[c->snd_mode] : "?", c->snd_vol, c->snd_hz,
                         c->led_mode < 3 ? LED_MODE_NAMES[c->led_mode] : "?", c->led_bright,
                         c->led_pat < LED_PATS ? LED_PAT_NAMES[c->led_pat] : "?", c->led_rgb & 0xFFFFFF,
                         c->out_mode <= OUT_MODE_ON ? OUT_MODE_NAMES[c->out_mode] : "?", c->out_secs);
        for (int i = 0; i < c->n_slots && k < (int)sizeof line - 20; i++)
            k += snprintf(line + k, sizeof line - (size_t)k, "%s" MACF, i ? "|" : "", MACA(c->slot[i]));
        if (c->pol & CFG_HW)             // + its buzzer, when it says (newer firmware)
            snprintf(line + k, sizeof line - (size_t)k, ",%s%s", c->pol & CFG_BUZZER ? "buzzer" : "no-buzzer",
                     c->pol & CFG_SLOTS ? ",slots12" : "");   // + its 12 poke slots (older boards: 4)
        printf("%s\n", line);
    }
    if (x->has_build)                    // SATB,<mac>,<build>,<compiled>: its firmware
        printf("SATB," MACF ",%s,%s\n", MACA(who), x->ver, x->when);
    if (x->has_stats)                    // SATS,<mac>,<poke>,<ack>,<drop>,<qfull>,<apcap>,<tx_err>,<peer hz>: its counters /s
        printf("SATS," MACF ",%u,%u,%u,%u,%u,%u,%u\n", MACA(who), x->st.poke, x->st.ack, x->st.drop,
               x->st.qfull, x->st.apcap, x->st.tx_err, x->st.peer_hz);
    if (x->n_seen) {
        int k = snprintf(line, sizeof line, "SURV," MACF, MACA(who));
        for (int i = 0; i < x->n_seen && k < (int)sizeof line - 32; i++)
            k += snprintf(line + k, sizeof line - (size_t)k, "," MACF ":%u:%d", MACA(x->seen[i].mac),
                          x->seen[i].kind, x->seen[i].rssi);
        printf("%s\n", line);
    }
}

// HUB,<mac>,<channel found>,<reports sent>,<answered> or HUB,none
static void print_hub(void) {
    if (!have_hub) { printf("HUB,none\n"); return; }
    printf("HUB," MACF ",%d,%" PRIu32 ",%" PRIu32 "\n", MACA(hub_mac), hubl.ch, n_rep, n_rep_ack);
}

static void print_key(void) {
    if (have_key) printf("KEY,%02x%02x%02x%02x\n", key_fp[0], key_fp[1], key_fp[2], key_fp[3]);
    else printf("KEY,none\n");
}
static portMUX_TYPE seen_mux = portMUX_INITIALIZER_UNLOCKED;
static QueueHandle_t q;
static uint8_t my_mac[6];
static volatile uint32_t cal_request;   // set by the button, consumed by print_task
static bool btn_ok;                      // button pin configured

// Shared with the Wi-Fi task. All 32-bit, and every task that writes them is
// pinned to the Wi-Fi core, so reads/writes are atomic and ordered. print_task
// (unpinned: the CSI maths would crowd the Wi-Fi core) only reads them, as
// single aligned 32-bit loads, or goes through seen_mux.
static volatile int      cur_ch = 1;
static volatile uint32_t ch_epoch = 0;       // bumps on every channel change
static volatile uint32_t last_seen_ms = 0;
static volatile int      found_ch = 0;
static volatile int      csa_ch = 0;
static volatile uint32_t csa_at_ms = 0;
static volatile bool     scanning = false;
static poke_state_t      pk = {-1, 0};

// The network we watch. Written only at boot (before Wi-Fi starts), read by the
// beacon callback; a new choice is saved and the board restarts.
static char my_ssid[33];
// Access points chosen one by one (APS): when set, they are "ours" instead of
// every access point named my_ssid. Same lifetime rules as my_ssid.
static ap_list_t aps;
// While sweeping with a chosen list: per channel, which list entries were heard
// (bit i = aps.mac[i]) and the strongest of them (beacon callback writes)
static volatile int sweep_hits[MAX_CH + 1], sweep_best[MAX_CH + 1];
static volatile bool     net_collect = false;  // SCAN running: note every beacon
static net_list_t        nets;                 // written by the Wi-Fi task while collecting
static volatile uint32_t scan_request;         // set by run_cmd, done by control_task
static uint32_t          scan_done_ms;         // when the last scan finished (control_task)

// A choice made from the PC is saved together with the build default it
// replaced, so flashing a build with a different default (a new
// my_network.h) makes that default win again.
static void ssid_load(void) {
    nvs_handle_t h;
    char saved[33] = "", base[33] = "";
    size_t n1 = sizeof saved, n2 = sizeof base;
    if (nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_str(h, "ssid", saved, &n1) != ESP_OK) saved[0] = '\0';
        if (nvs_get_str(h, "dflt", base, &n2) != ESP_OK) base[0] = '\0';
        nvs_close(h);
    }
    const char *use = saved[0] && strcmp(base, MY_SSID) == 0 ? saved : MY_SSID;
    strncpy(my_ssid, use, sizeof my_ssid - 1);
    my_ssid[sizeof my_ssid - 1] = '\0';
    // The chosen access points, under the same rule: a new build default wins
    aps.n = 0;
    uint8_t blob[MAX_APS * 6];
    size_t nb = sizeof blob;
    if (strcmp(base, MY_SSID) == 0 && nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_blob(h, "aps", blob, &nb) == ESP_OK && nb % 6 == 0 && nb <= sizeof blob) {
            aps.n = (int)(nb / 6);
            memcpy(aps.mac, blob, nb);
        }
        nvs_close(h);
    }
}

// l = NULL or empty: forget the list (watch the network by name again)
static bool aps_save(const ap_list_t *l) {
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READWRITE, &h) != ESP_OK) return false;
    esp_err_t e = l && l->n ? nvs_set_blob(h, "aps", l->mac, (size_t)l->n * 6) : nvs_erase_key(h, "aps");
    bool ok = (e == ESP_OK || e == ESP_ERR_NVS_NOT_FOUND) && nvs_set_str(h, "dflt", MY_SSID) == ESP_OK;
    ok = ok && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    return ok;
}

// name = NULL: forget the choice (back to the build default)
static bool ssid_save(const char *name) {
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READWRITE, &h) != ESP_OK) return false;
    // Forgetting it erases only the network keys: other saved settings (the LED) stay
#define GONE(e) ((e) == ESP_OK || (e) == ESP_ERR_NVS_NOT_FOUND)
    bool ok = name ? nvs_set_str(h, "ssid", name) == ESP_OK && nvs_set_str(h, "dflt", MY_SSID) == ESP_OK
                   : GONE(nvs_erase_key(h, "ssid")) && GONE(nvs_erase_key(h, "dflt"));
    ok = ok && GONE(nvs_erase_key(h, "aps"));                 // a network by name: no list
#undef GONE
    ok = ok && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    return ok;
}

static void print_network(void) {
    const char *how = !my_ssid[0] ? "none" : strcmp(my_ssid, MY_SSID) == 0 ? "default" : "chosen";
    printf("NETWORK,%s,%s\n", how, my_ssid);
}

// APS,<n>[,<mac>...]: the chosen access points (0 = the network by name)
static void print_aps(void) {
    char line[24 + MAX_APS * 18];
    int k = snprintf(line, sizeof line, "APS,%d", aps.n);
    for (int i = 0; i < aps.n; i++)
        k += snprintf(line + k, sizeof line - (size_t)k, ",%02x:%02x:%02x:%02x:%02x:%02x",
                      aps.mac[i][0], aps.mac[i][1], aps.mac[i][2], aps.mac[i][3], aps.mac[i][4], aps.mac[i][5]);
    printf("%s\n", line);
}

static poke_tas_t my_tas;                         // our poke addresses (set once, before CSI starts)
static volatile uint32_t n_poke, n_tx_err, n_ack, n_ap, n_drop, n_qfull, n_reply;
static volatile uint32_t n_lost, n_apcap;
static uint32_t n_badseal, n_replay;             // reports that didn't open (wrong key, forged) / not newer                 // CSI lines not sent: USB buffer full (print_task only)

static inline uint32_t now_ms(void) { return (uint32_t)(esp_timer_get_time() / 1000); }
static inline uint32_t now_us(void) { return (uint32_t)esp_timer_get_time(); }

// The poke task visits the hub's channel for a moment to send a report; ch_lock
// keeps that from crossing a real channel change. Created in app_main.
static SemaphoreHandle_t ch_lock;

static void set_ch(int ch) {
    if (ch_lock) xSemaphoreTake(ch_lock, portMAX_DELAY);
    esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
    cur_ch = ch;
    ch_epoch++;
    if (ch_lock) xSemaphoreGive(ch_lock);
}

// ---------------- Optional buzzer ----------------
// A piezo can't be detected electrically, so it's opt-in via BUZZER_GPIO.
// Any setup failure just disables it; capture keeps running.
// Sounds are short tunes played by their own task, so a beep never holds up
// sensing; a new tune cuts off the one playing.
static bool buzzer_ok;
static QueueHandle_t tune_q;

typedef struct { uint16_t hz, ms, hz2; } note_t;  // hz 0 = rest; hz2 set = glide hz -> hz2
#define TUNE_NOTES 8
typedef struct { note_t n[TUNE_NOTES]; uint8_t vol; } tune_t;  // ends at the first ms == 0; vol % (0 = BUZZER_VOL)
static int buzz_vol = BUZZER_VOL;            // volume of the tune playing (buzzer task only)
// Settings the PC can change with SOUND (until the next restart)
static volatile int snd_mode = MOTION_ALARM ? SND_ALARM : SND_BEEP;
static volatile int snd_vol = BUZZER_VOL;    // default volume, % (1-50)
static volatile int snd_hz = BUZZER_HZ;      // motion chime pitch

// Long-window threshold x100, changeable with SENS until the next restart
// (print_task applies it; off_long keeps the build's on/off ratio)
static volatile int sens_x100, sens_build_x100;

static void print_sens(void) { printf("SENS,%d\n", sens_x100); }

// ---------------- Settings saved on the board ----------------
// What you set from the dashboard is kept in NVS, so the board does the same
// when unplugged from the PC (a charger, a power bank), after RST too. Holding
// BOOT for 5 s puts them back to the build's (settings_reset). Each value is
// written only when it changes.
static void nvs_put(const char *key, const void *v, size_t n) {
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READWRITE, &h) != ESP_OK) return;
    if (v) nvs_set_blob(h, key, v, n); else nvs_erase_key(h, key);
    nvs_commit(h);
    nvs_close(h);
}
static bool nvs_take(const char *key, void *v, size_t n) {
    nvs_handle_t h;
    size_t got = n;
    bool ok = false;
    if (nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {
        ok = nvs_get_blob(h, key, v, &got) == ESP_OK && got == n;
        nvs_close(h);
    }
    return ok;
}
static int saved_sens;                         // SENS saved on the board, 0 = none (print_task applies it)
static volatile int devhz_saved;               // DEVHZ saved on the board, 0 = the default
// Device pokes/s now: what you set, else 200 on a satellite and POKE_HZ on the
// hub or a board on its own (its USB carries every CSI line)
static int devhz_now(void) {
    if (devhz_saved) return devhz_saved;
    return have_hub && memcmp(hub_mac, my_mac, 6) != 0 ? SAT_DEV_HZ : POKE_HZ;
}
static volatile uint8_t policy = POL_DEVICES | POL_BOARDS;   // what we may poke (POLICY, saved)
static volatile int peer_hz = PEERHZ_DEFAULT;  // pokes/s to each other board (POLICY's 3rd number, saved)
_Static_assert(MAX_DEVS == 12, "SATC says slots12");
static volatile int board_slots;               // bit k: device slot k holds another board (policy_apply)
static void print_policy(void) {
    printf("POLICY,%d,%d,%d\n", policy & POL_DEVICES ? 1 : 0, policy & POL_BOARDS ? 1 : 0, peer_hz);
    printf("SLOTS,%d\n", MAX_DEVS);          // poke slots this firmware has
}
static char my_ver[BUILD_VER_MAX + 1], my_when[BUILD_WHEN_MAX + 1];   // our build (set at boot, then read only)
static void build_load(void) {
    const esp_app_desc_t *d = esp_app_get_description();
    char when[sizeof d->date + sizeof d->time + 1];
    snprintf(when, sizeof when, "%s %s", d->date, d->time);
    build_clean(my_ver, (const uint8_t *)d->version, (int)sizeof d->version, sizeof my_ver);   // stops at its 0
    build_clean(my_when, (const uint8_t *)when, (int)strlen(when), sizeof my_when);
}
// BUILD,<git describe>,<compiled>: at boot and every 5 s
static void print_build(void) { printf("BUILD,%s,%s\n", my_ver, my_when); }
static rep_stats_t my_stats;                   // our counters /s over the last STATS_MS (control_task, under seen_mux)
static bool my_stats_ok;
static void print_devhz(void) { printf("DEVHZ,%d,%s\n", devhz_now(), devhz_saved ? "set" : "default"); }
typedef struct { int8_t mode; uint8_t vol; uint16_t hz; } snd_saved_t;

// Rising = something started, falling = it ended, low = a problem.
// Motion uses BUZZER_HZ and a minor third above it.
static const tune_t TUNE_HELLO  = {{{BUZZER_SOFT_HZ, 70, 0}, {3000, 70, 0}, {BUZZER_HZ, 120, 0}}, 0};  // rising chirp
static const tune_t TUNE_TICK   = {{{3000, 30, 0}}, 0};                                          // got the command
static const tune_t TUNE_READY  = {{{BUZZER_SOFT_HZ, 50, 0}, {0, 80, 0}, {BUZZER_SOFT_HZ, 50, 0}}, 0}; // two soft blips
// Every sound stays near snd_hz: a piezo is only loud close to its resonance
// (one OSEPP buzzer: 3800-4500 Hz), so a wide sweep or a big interval is quiet.
#define SND_HI(hz) ((hz) * 9 / 8)               // a whole tone up
// Motion started and ended must be easy to tell apart by ear, but the pitch
// can barely move, so they differ in rhythm and shape instead:
//   started: "di-di-DIIING", two quick taps, then a long high note
//   ended:   "dooooo", one smooth slide down, no taps
static tune_t tune_motion(bool start) {
    uint16_t lo = (uint16_t)snd_hz, hi = (uint16_t)SND_HI(snd_hz);
    tune_t up = {{{lo, 60, 0}, {0, 60, 0}, {lo, 60, 0}, {0, 60, 0}, {hi, 400, 0}}, 0};
    tune_t down = {{{hi, 650, lo}}, 0};
    return start ? up : down;
}

// SOUND,test in beep mode: started, a pause, then ended, to hear both
static tune_t tune_motion_test(void) {
    tune_t t = tune_motion(true), end = tune_motion(false);
    t.n[5] = (note_t){0, 700, 0};
    t.n[6] = end.n[0];
    return t;
}

// Alarm: a two-tone (hi-lo) siren, looped while motion lasts, at the set volume
static tune_t tune_siren(void) {
    uint16_t lo = (uint16_t)snd_hz, hi = (uint16_t)SND_HI(snd_hz);
    tune_t t = {{{lo, 350, 0}, {hi, 350, 0}, {lo, 350, 0}, {hi, 350, 0}}, 0};
    return t;
}
#define SIREN_EVERY_US 1400000
static const tune_t TUNE_LOST   = {{{2000, 120, 0}, {1500, 120, 0}, {1000, 300, 0}}, 0};               // doo-doo-dooo
static const tune_t TUNE_FOUND  = {{{1500, 80, 0}, {0, 30, 0}, {2500, 120, 0}}, 0};                    // doo-dee

static void buzzer_set(bool on) {
#if BUZZER_ACTIVE
    gpio_set_level(BUZZER_GPIO, on);
#else
    int v = buzz_vol < 1 ? 1 : buzz_vol > 50 ? 50 : buzz_vol;      // past 50 % gets quieter again
    ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, on ? (uint32_t)v * 1024 / 100 : 0);
    ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
#endif
}

// Pitch of the next note (passive piezo only; an active buzzer has its own)
static void buzzer_pitch(int hz) {
#if !BUZZER_ACTIVE
    ledc_set_freq(LEDC_LOW_SPEED_MODE, LEDC_TIMER_0, hz);
#else
    (void)hz;
#endif
}

static void buzzer_task(void *arg) {
    tune_t t;
    xQueueReceive(tune_q, &t, portMAX_DELAY);
    for (;;) {
        bool cut = false;
        buzz_vol = t.vol ? t.vol : snd_vol;
        for (int i = 0; i < TUNE_NOTES && t.n[i].ms && !cut; i++) {
            note_t n = t.n[i];
            if (n.hz) buzzer_pitch(n.hz);
            buzzer_set(n.hz != 0);
            if (n.hz && n.hz2 && n.hz2 != n.hz) {    // glide: even steps in pitch, every 2 ms
                int64_t t0 = esp_timer_get_time(), len = (int64_t)n.ms * 1000;
                for (;;) {
                    int64_t el = esp_timer_get_time() - t0;
                    if (el >= len) break;
                    buzzer_pitch((int)(n.hz * powf((float)n.hz2 / n.hz, (float)el / len)));
                    if (xQueueReceive(tune_q, &t, pdMS_TO_TICKS(2)) == pdTRUE) { cut = true; break; }
                }
            } else {
                cut = xQueueReceive(tune_q, &t, pdMS_TO_TICKS(n.ms)) == pdTRUE;
            }
        }
        buzzer_set(false);
        if (!cut) xQueueReceive(tune_q, &t, portMAX_DELAY);
    }
}

static void buzzer_play(const tune_t *t) {
    if (buzzer_ok) xQueueOverwrite(tune_q, t);
}

// Automatic sounds (status, motion): silent while SOUND,off
static void buzzer_auto(const tune_t *t) {
    if (snd_mode != SND_OFF) buzzer_play(t);
}

static void buzzer_stop(void) {
    tune_t quiet = {{{0, 1, 0}}, 0};
    buzzer_play(&quiet);
}

static void print_sound(void) {
    printf(buzzer_ok ? "SOUND,%s,%d,%d\n" : "SOUND,%s,%d,%d,no-buzzer\n",
           SND_NAMES[snd_mode], snd_vol, snd_hz);
}

static void buzzer_init(void) {
    buzzer_ok = false;
    if (BUZZER_GPIO < 0) { printf("BUZZER,off\n"); return; }
    esp_err_t err;
#if BUZZER_ACTIVE
    gpio_config_t io = { .pin_bit_mask = 1ULL << BUZZER_GPIO, .mode = GPIO_MODE_OUTPUT };
    err = gpio_config(&io);
    if (err == ESP_OK) err = gpio_set_drive_capability(BUZZER_GPIO, GPIO_DRIVE_CAP_3);  // ~40 mA: louder
#else
    ledc_timer_config_t t = {
        .speed_mode = LEDC_LOW_SPEED_MODE, .duty_resolution = LEDC_TIMER_10_BIT,
        .timer_num = LEDC_TIMER_0, .freq_hz = BUZZER_HZ, .clk_cfg = LEDC_AUTO_CLK,
    };
    err = ledc_timer_config(&t);
    if (err == ESP_OK) {
        ledc_channel_config_t c = {
            .gpio_num = BUZZER_GPIO, .speed_mode = LEDC_LOW_SPEED_MODE,
            .channel = LEDC_CHANNEL_0, .timer_sel = LEDC_TIMER_0, .duty = 0,
        };
        err = ledc_channel_config(&c);
    }
    if (err == ESP_OK) err = gpio_set_drive_capability(BUZZER_GPIO, GPIO_DRIVE_CAP_3);  // ~40 mA: louder
#endif
    if (err == ESP_OK) {
        tune_q = xQueueCreate(1, sizeof(tune_t));
        if (!tune_q || xTaskCreate(buzzer_task, "buzzer", 2048, NULL, 2, NULL) != pdPASS)
            err = ESP_ERR_NO_MEM;
    }
    if (err != ESP_OK) {
        printf("BUZZER,error,%s\n", esp_err_to_name(err));   // keep going without it
        return;
    }
    buzzer_ok = true;
    buzzer_set(false);
    printf("BUZZER,gpio%d\n", BUZZER_GPIO);
}


// ---------------- Status LED (on-board WS2812) ----------------
// red = motion (brighter = stronger), amber fading over 30 s = motion just
// ended, quick dim purple = a blip too faint to count, slow blue pulse =
// calibrating, dim yellow = looking for the router, off = still.
// Only led_task writes it (led_update, every 10 ms: the effects need it); print_task and control_task set the inputs.
// A missing LED can't be detected; on a pin with nothing on it this is harmless.
static bool led_ok;
static volatile bool led_motion, led_cal;    // set by print_task
static volatile uint8_t led_strength;        // motion score / threshold x10 (10 = at threshold)
static volatile uint8_t led_quick = 10;      // the same of the fast window (0.5 s) alone: the effects speed up and calm down with it
static volatile bool led_searching;          // looking for the router (control_task)
static volatile uint32_t led_blip_ms;        // when a too-faint blip was last seen, 0 = never
static volatile uint32_t led_ended_ms;       // when motion last ended, 0 = never
// What the LED shows (LEDSET): saved on the board, so it also holds on a power bank.
// Written by run_cmd (control task), read by led_update: a change halfway through a read is one 10 ms frame.
static led_cfg_t led_cfg;
static led_pres_t led_pres;                  // presence's colour and effect (LEDPRES), its own key "ledp"
static volatile uint32_t pres_until_ms;      // PRES from the Pi: someone here until then, 0 = no
static live_breath_t led_breath;             // the breath the "live" look follows
static portMUX_TYPE breath_mux = portMUX_INITIALIZER_UNLOCKED;   // print_task hears it, control_task shows it

static void led_pres_load(void) {
    memset(&led_pres, 0, sizeof led_pres);
    nvs_handle_t h;
    led_pres_t c;
    size_t n = sizeof c;
    if (nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_blob(h, "ledp", &c, &n) == ESP_OK && n == sizeof c && c.pattern < PRES_PATS)
            led_pres = c;
        nvs_close(h);
    }
}
static bool led_pres_save(const led_pres_t *c) {     // NULL: forget it (off)
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READWRITE, &h) != ESP_OK) return false;
    esp_err_t e = c ? nvs_set_blob(h, "ledp", c, sizeof *c) : nvs_erase_key(h, "ledp");
    bool ok = (e == ESP_OK || e == ESP_ERR_NVS_NOT_FOUND) && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    return ok;
}
static void print_led_pres(void) {
    if (!led_pres.on) printf("LEDPRES,off\n");
    else printf("LEDPRES,%s,%06" PRIx32 "\n", PRES_PAT_NAMES[led_pres.pattern], led_pres.rgb);
}

static void led_load(void) {
    led_cfg = led_cfg_default(LED_BRIGHT);
    nvs_handle_t h;
    led_cfg_t c;
    size_t n = sizeof c;
    if (nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_blob(h, "led", &c, &n) == ESP_OK && n == sizeof c && c.mode <= LED_MODE_OFF &&
            c.pattern < LED_PATS && c.bright >= 1)
            led_cfg = c;
        nvs_close(h);
    }
}

// c = NULL: forget it (back to the build's settings)
static bool led_save(const led_cfg_t *c) {
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READWRITE, &h) != ESP_OK) return false;
    esp_err_t e = c ? nvs_set_blob(h, "led", c, sizeof *c) : nvs_erase_key(h, "led");
    bool ok = (e == ESP_OK || e == ESP_ERR_NVS_NOT_FOUND) && nvs_commit(h) == ESP_OK;
    nvs_close(h);
    return ok;
}

static void print_led(void) {
    printf("LEDSET,%s,%d,%s,%06" PRIx32 "\n", LED_MODE_NAMES[led_cfg.mode], led_cfg.bright,
           LED_PAT_NAMES[led_cfg.pattern], led_cfg.rgb);
}
static rmt_channel_handle_t led_chan;
static rmt_encoder_handle_t led_enc;

static void led_init(void) {
    led_ok = false;
    if (LED_GPIO < 0) { printf("LED,off\n"); return; }
    rmt_tx_channel_config_t tc = {
        .gpio_num = LED_GPIO, .clk_src = RMT_CLK_SRC_DEFAULT,
        .resolution_hz = 10000000, .mem_block_symbols = 48, .trans_queue_depth = 2,
    };
    esp_err_t err = rmt_new_tx_channel(&tc, &led_chan);
    if (err == ESP_OK) {
        rmt_bytes_encoder_config_t bc = {           // WS2812 bit timing, 0.1 us ticks
            .bit0 = { .level0 = 1, .duration0 = 3, .level1 = 0, .duration1 = 9 },
            .bit1 = { .level0 = 1, .duration0 = 9, .level1 = 0, .duration1 = 3 },
            .flags.msb_first = 1,
        };
        err = rmt_new_bytes_encoder(&bc, &led_enc);
    }
    if (err == ESP_OK) err = rmt_enable(led_chan);
    if (err != ESP_OK) {
        printf("LED,error,%s\n", esp_err_to_name(err));   // keep going without it
        return;
    }
    led_ok = true;
    printf("LED,gpio%d\n", LED_GPIO);
}

static bool led_rgb(uint8_t r, uint8_t g, uint8_t b) {
    static uint8_t grb[3];                   // must outlive the transfer
    if (!led_ok || rmt_tx_wait_all_done(led_chan, 10) != ESP_OK) return false;
    grb[0] = g; grb[1] = r; grb[2] = b;
    rmt_transmit_config_t t = { .loop_count = 0 };
    return rmt_transmit(led_chan, led_enc, grb, sizeof grb, &t) == ESP_OK;
}

static void led_hello(void) {                // white for 0.5 s at power-on (unless off)
    if (led_cfg.mode == LED_MODE_OFF) return;
    if (!led_rgb(led_cfg.bright, led_cfg.bright, led_cfg.bright)) return;
    vTaskDelay(pdMS_TO_TICKS(500));
    led_rgb(0, 0, 0);
}

static uint32_t clock_ms(void) { return (uint32_t)(esp_timer_get_time() / 1000); }

// EXT from the PC: a device link it watches sees motion. Held EXT_HOLD_MS after
// each EXT,1, so the LED and buzzer fall back to the board's own verdict on
// their own if the PC goes away. Never touches the detector or STATE.
static volatile uint32_t ext_until_ms;       // 0 = none
static bool ext_on(void) {
    uint32_t u = ext_until_ms;
    return u && (int32_t)(u - clock_ms()) > 0;
}

static volatile uint32_t ota_until_ms;       // the update window (three presses) is open until then; 0 = shut
static volatile bool ota_busy;               // an update has the radio: no pokes, reports or channel changes
static void led_update(bool searching) {
    static uint32_t shown = UINT32_MAX;      // last colour sent, 0x00RRGGBB
    if (!led_ok) return;
    uint32_t now = clock_ms(), pu = pres_until_ms;
    if (ota_until_ms) {                      // whatever the LED is set to: someone is standing there
        uint32_t w = now % (ota_busy ? 250 : 1000) < (ota_busy ? 125 : 500) ? 0x002830 : 0;   // cyan: slow = waiting, fast = updating
        if (w != shown && led_rgb((uint8_t)(w >> 16), (uint8_t)(w >> 8), (uint8_t)w)) shown = w;
        return;
    }
    bool pres = pu && (int32_t)(pu - now) > 0;
    taskENTER_CRITICAL(&breath_mux);
    live_breath_t lb = led_breath;           // the float work outside the lock
    taskEXIT_CRITICAL(&breath_mux);
    static live_breath_t shown_breath;       // its phase lives here
    shown_breath.rate = lb.rate; shown_breath.heard_ms = lb.heard_ms;
    int live = live_step(&shown_breath, now);
    static led_fx_t fx;                      // effects: faster with stronger movement, calm for presence
    bool moving = led_motion || ext_on();
    led_fx_step(&fx, now, moving ? led_fx_mhz(led_cfg.pattern, led_motion ? led_quick : 10) : led_fx_pres_mhz(&led_pres));
    led_cfg_t look = led_fx(led_cfg, &fx, led_quick);
    led_pres_t plook = led_fx_pres(led_pres, &fx);
    uint32_t c = led_pick_live(&look, &plook, pres, searching, led_cal, led_motion, ext_on(), led_strength,
                               led_ended_ms, led_blip_ms, now, live);
    if (c != shown && led_rgb((uint8_t)(c >> 16), (uint8_t)(c >> 8), (uint8_t)c))
        shown = c;                           // else retry next time
}
static void led_task(void *arg) {
    (void)arg;
    while (true) {
        led_update(led_searching);
        vTaskDelay(pdMS_TO_TICKS(10) ? pdMS_TO_TICKS(10) : 1);
    }
}

// ---------------- Light output (OUT) ----------------
// A pin for a light module: off, on with motion (the LED's verdict: the board's
// own plus EXT), or always on. Saved on the board ("out"). The pin is set to
// inactive and made an output only after the settings are read (out_init), and
// only control_task (out_update, run_cmd) drives it after that.
typedef struct { int8_t mode; uint8_t pad; uint16_t pad2; int32_t secs; } out_saved_t;
static int out_mode = OUT_MODE, out_secs = OUT_OFF_S;
static out_state_t out_st;
static bool out_ok;

static void out_pin(bool on) {
#if OUT_GPIO >= 0
    if (out_ok) gpio_set_level(OUT_GPIO, on == (bool)OUT_ACTIVE_HIGH);
#else
    (void)on;
#endif
}

static void print_out(void) {
    printf("OUT,%s,%d,%s\n", OUT_MODE_NAMES[out_mode], out_secs,
           !out_ok ? "none" : out_st.on ? "on" : "off");
}

static void out_load(void) {
    out_saved_t o;
    if (nvs_take("out", &o, sizeof o) && o.mode >= OUT_MODE_OFF && o.mode <= OUT_MODE_ON &&
        o.secs >= 0 && o.secs <= OUT_OFF_MAX) {
        out_mode = o.mode; out_secs = (int)o.secs;
    }
}

static void out_init(void) {
    out_ok = false;
#if OUT_GPIO < 0
    printf("OUT,nopin\n");
#else
    gpio_set_level(OUT_GPIO, !OUT_ACTIVE_HIGH);          // inactive before it becomes an output
    gpio_config_t io = { .pin_bit_mask = 1ULL << OUT_GPIO, .mode = GPIO_MODE_OUTPUT };
    esp_err_t err = gpio_config(&io);
    if (err == ESP_OK) err = gpio_set_level(OUT_GPIO, !OUT_ACTIVE_HIGH);
    if (err != ESP_OK) { printf("OUT,error,%s\n", esp_err_to_name(err)); return; }
    out_ok = true;
    printf("OUT,gpio%d\n", OUT_GPIO);
#endif
}

static void out_update(void) {
    if (!out_ok) return;
    bool was = out_st.on;
    bool on = out_step(&out_st, out_mode, out_secs, led_motion || ext_on(), clock_ms());
    if (on != was) { out_pin(on); print_out(); }
}

// ---------------- Probe mode (hardware bring-up) ----------------
#if CSI_PROBE
typedef struct {
    char     what;              // 'c' = CSI callback, 'a' = ACK frame seen by sniffer
    int8_t   verdict, rssi;
    uint8_t  sig_mode, rate;
    uint16_t len;
    int16_t  pending;
    uint32_t t_us, dt_us, rx_ts;
    uint8_t  mac[6], dmac[6];
} probe_rec_t;
static QueueHandle_t probe_q;

static void probe_task(void *arg) {
    probe_rec_t r;
    for (;;) {
        if (!xQueueReceive(probe_q, &r, portMAX_DELAY)) continue;
        const uint8_t *m = r.mac, *d = r.dmac;
        printf("PROBE,%c,%" PRIu32 ",%02x:%02x:%02x:%02x:%02x:%02x,"
               "%02x:%02x:%02x:%02x:%02x:%02x,%u,%u,%u,%d,%" PRIu32 ",%d,%d,%" PRIu32 "\n",
               r.what, r.t_us, m[0], m[1], m[2], m[3], m[4], m[5],
               d[0], d[1], d[2], d[3], d[4], d[5], r.sig_mode, r.rate, r.len,
               r.rssi, r.dt_us, r.pending, r.verdict, r.rx_ts);
    }
}
#endif

// ---------------- Time of flight, listening (tools/tof.py) ----------------
// TOF,<minutes> starts it, TOF,0 stops it; never saved, off after a restart. Then every 10 s, per pair:
// TOFT,<listener>,<poker>,<target>,<n>,<sum>,<sum^2>,<rssi poke>,<rssi ack>, totals since it began, in
// ticks of 25 ns (csi_core.h), and every minute the spread, TOFH,<listener>,<poker>,<target>,<base>,<c>:<c>...
// (counts per tick from base on). A satellite sends the same in its reports and the hub prints them. On USB also, now and then,
// TOFRAW,<target>,<poke's radio header>,<its ACK's> in hex: the header's reserved words may hold
// more than the 25 ns clock found there.
#define TOF_TAIL_MS 120000                        // reported this long after it ends: the last totals get through
typedef struct { uint8_t target[6]; wifi_pkt_rx_ctrl_t poke, ack; } tof_raw_t;
static tof_t tof;                                 // under tof_mux
static portMUX_TYPE tof_mux = portMUX_INITIALIZER_UNLOCKED;   // taken inside seen_mux, never around it
static wifi_pkt_rx_ctrl_t tof_poke_ctrl;          // Wi-Fi task only
static QueueHandle_t tof_q;
static volatile bool tof_on, tof_tell;            // timing now; still reporting
static volatile uint32_t tof_end_ms;

static void print_tofs(const uint8_t *who, const rep_tof_t *e) {
    printf("TOFT," MACF "," MACF "," MACF ",%" PRIu32 ",%" PRIu64 ",%" PRIu64 ",%d,%d\n", MACA(who), MACA(e->peer),
           MACA(e->target), e->n, e->sum, e->sum2, e->rssi_poke, e->rssi_ack);
}
static void print_tofh(const uint8_t *who, const rep_tofh_t *e) {
    char s[REP_TOFH_BINS * 6 + 1];
    int k = 0;
    for (int b = 0; b < REP_TOFH_BINS; b++) k += snprintf(s + k, sizeof s - (size_t)k, b ? ":%u" : "%u", e->bin[b]);
    printf("TOFH," MACF "," MACF "," MACF ",%u,%s\n", MACA(who), MACA(e->peer), MACA(e->target), e->base, s);
}
static uint32_t rx_word2(const wifi_pkt_rx_ctrl_t *c) { uint32_t w; memcpy(&w, (const uint8_t *)c + 8, 4); return w; }

static void tof_task(void *arg) {
    static tof_raw_t r;
    uint32_t last = now_ms();
    for (;;) {
        if (xQueueReceive(tof_q, &r, pdMS_TO_TICKS(500))) {
            const uint8_t *a = (const uint8_t *)&r.poke, *b = (const uint8_t *)&r.ack;
            static char hex[4 * sizeof(wifi_pkt_rx_ctrl_t) + 2];   // one printf: no other line lands inside
            int k = 0;
            for (size_t i = 0; i < sizeof r.poke; i++) k += sprintf(hex + k, "%02x", a[i]);
            hex[k++] = ',';
            for (size_t i = 0; i < sizeof r.ack; i++) k += sprintf(hex + k, "%02x", b[i]);
            printf("TOFRAW," MACF ",%s\n", MACA(r.target), hex);
        }
        uint32_t now = now_ms();
        if (tof_on && (int32_t)(now - tof_end_ms) >= 0) { tof_on = false; printf("TOF,off\n"); }
        if (tof_tell && !tof_on && (int32_t)(now - tof_end_ms) >= TOF_TAIL_MS) tof_tell = false;
        if (!tof_tell || now - last < 10000) continue;
        last = now;
        for (int i = 0; i < TOF_MAX; i++) {
            int at = i - 1;                       // this one, if it is used
            rep_tof_t e;
            taskENTER_CRITICAL(&tof_mux);
            bool got = tof.l[i].used && tof_take(&tof, &at, &e, 1) && at == i;
            taskEXIT_CRITICAL(&tof_mux);
            if (got) print_tofs(my_mac, &e);
        }
        static int turn;
        if (++turn % 6) continue;                 // the spreads: once a minute
        for (int i = 0; i < 2 * TOF_MAX; i++) {
            int at = i - 1;
            static rep_tofh_t h;
            taskENTER_CRITICAL(&tof_mux);
            bool got = tof_take_bins(&tof, &at, &h) && at == i;
            taskEXIT_CRITICAL(&tof_mux);
            if (got) print_tofh(my_mac, &h);
        }
    }
}

static void tof_cmd(int minutes) {                // control task
    uint32_t now = now_ms();
    if (minutes > 0) {
        if (!tof_q) {                             // the first time: nothing is set aside for it until then
            tof_q = xQueueCreate(4, sizeof(tof_raw_t));
            if (!tof_q || xTaskCreate(tof_task, "tof", 4096, NULL, 3, NULL) != pdPASS) {
                if (tof_q) { vQueueDelete(tof_q); tof_q = NULL; }
                printf("TOF,error,no-memory\n");
                return;
            }
        }
        if (!tof_on) {                            // a new run counts from zero; a longer one goes on
            taskENTER_CRITICAL(&tof_mux);
            memset(&tof, 0, sizeof tof);
            taskEXIT_CRITICAL(&tof_mux);
        }
        tof_end_ms = now + (uint32_t)minutes * 60000u;
        tof_tell = tof_on = true;
        printf("TOF,on,%d\n", minutes);
    } else {
        if (tof_on) tof_end_ms = now;
        tof_on = false;
        printf("TOF,off\n");
    }
}

static void tof_frame(const wifi_promiscuous_pkt_t *pkt, wifi_promiscuous_pkt_type_t type) {
    int fine = tof_fine(rx_word2(&pkt->rx_ctrl));
    int len = (int)pkt->rx_ctrl.sig_len - 4;
    if (type == WIFI_PKT_CTRL && len >= 10 && pkt->payload[0] == 0xD4) {
        static uint32_t nth;
        taskENTER_CRITICAL(&tof_mux);
        int k = tof_ack(&tof, pkt->payload, len, pkt->rx_ctrl.timestamp, fine, pkt->rx_ctrl.rssi);
        tof_raw_t r = { .poke = tof_poke_ctrl, .ack = pkt->rx_ctrl };
        if (k >= 0) memcpy(r.target, tof.l[k].target, 6);
        taskEXIT_CRITICAL(&tof_mux);
        if (k >= 0 && nth++ % 50 == 0) xQueueSend(tof_q, &r, 0);
        return;
    }
    taskENTER_CRITICAL(&seen_mux);               // peers
    taskENTER_CRITICAL(&tof_mux);
    bool mine = tof_poke(&tof, &peers, type == WIFI_PKT_DATA ? pkt->payload : NULL, len, pkt->rx_ctrl.timestamp, fine, pkt->rx_ctrl.rssi);
    taskEXIT_CRITICAL(&tof_mux);
    taskEXIT_CRITICAL(&seen_mux);
    if (mine) tof_poke_ctrl = pkt->rx_ctrl;
}

// ---------------- Wi-Fi callbacks (run in the Wi-Fi task) ----------------
// Beacon sniffer: learns BSSIDs by SSID, tracks real channel, catches CSA
static void promisc_cb(void *buf, wifi_promiscuous_pkt_type_t type) {
    if (tof_on) tof_frame(buf, type);
    const wifi_promiscuous_pkt_t *pkt = buf;
    if (type == WIFI_PKT_CTRL && is_ack_to(pkt->payload, (int)pkt->rx_ctrl.sig_len - 4, rep_ta))
        rep_acked = 1;                                 // the hub got our report
#if CSI_PROBE
    if (type == WIFI_PKT_CTRL) {
        const uint8_t *f = pkt->payload;
        int flen = (int)pkt->rx_ctrl.sig_len - 4;
        if (f && flen >= 10 && f[0] == 0xD4) {            // any ACK, any receiver
            probe_rec_t r = { .what = 'a', .t_us = now_us(), .rssi = pkt->rx_ctrl.rssi,
                              .sig_mode = pkt->rx_ctrl.sig_mode, .rate = pkt->rx_ctrl.rate,
                              .dt_us = now_us() - pk.sent_us, .pending = pk.node,
                              .rx_ts = pkt->rx_ctrl.timestamp };
            memcpy(r.dmac, f + 4, 6);
            xQueueSend(probe_q, &r, 0);
        }
        return;
    }
#endif
    if (type == WIFI_PKT_CTRL) {                        // RTS, block ACKs, power-save polls: who sent them
        taskENTER_CRITICAL(&seen_mux);
        seen_note(&seen, &nodes, pkt->payload, (int)pkt->rx_ctrl.sig_len - 4, pkt->rx_ctrl.rssi, now_ms());
        taskEXIT_CRITICAL(&seen_mux);
        return;
    }
    if (type == WIFI_PKT_DATA) {
        const uint8_t *f = pkt->payload;
        int flen = (int)pkt->rx_ctrl.sig_len - 4;
        int rssi = pkt->rx_ctrl.rssi;
        taskENTER_CRITICAL(&seen_mux);
        // A peer board's poke to our router is not a device of ours
        if (!(flen >= 24 && (f[1] & 0x03) == 1 && peer_poke_addr(&peers, f + 10)))
            seen_note(&seen, &nodes, f, flen, rssi, now_ms());
        taskEXIT_CRITICAL(&seen_mux);
        if (flen >= 24 && (f[1] & 0x03) == 1) {        // sent by a device: if we poke it,
            int dn = node_find(&nodes, f + 10);        // its signal and channel matter
            if (dn >= MAX_APS) {
                gate_rssi(&gate, dn, rssi);
                node_ch[dn] = pkt->rx_ctrl.channel;
            }
        }
        return;
    }
    if (type != WIFI_PKT_MGMT) return;
    {
        int fl = (int)pkt->rx_ctrl.sig_len - 4;
        if (ord_q && have_hub && is_order_to(pkt->payload, fl, rep_ta)) {   // the hub's order to us
            ord_rx_t o = { .len = (int16_t)fl };
            memcpy(o.f, pkt->payload, (size_t)fl);
            xQueueSend(ord_q, &o, 0);
            return;
        }
    }
    {
        int fl = (int)pkt->rx_ctrl.sig_len - 4;    // an update: a board asks (hub), the hub answers (board)
        if (ota_ask_q && fl <= OTA_ASK_LEN && ota_is(pkt->payload, fl, OTA_ASK_V, my_mac)) {
            ota_ask_t a = { .len = (int16_t)fl };
            memcpy(a.f, pkt->payload, (size_t)fl);
            xQueueSend(ota_ask_q, &a, 0);
            return;
        }
        if (ota_busy && ota_data_q && ota_is(pkt->payload, fl, OTA_DATA_V, my_mac)) {
            static ota_frame_t d;                  // Wi-Fi task only
            d.len = (int16_t)fl;
            memcpy(d.f, pkt->payload, (size_t)fl);
            xQueueSend(ota_data_q, &d, 0);
            return;
        }
    }
    hello_t hl;
    if (parse_hello(pkt->payload, (int)pkt->rx_ctrl.sig_len - 4, &hl)) {
        const uint8_t *pmac = hl.mac;
        if (memcmp(pmac, my_mac, 6) == 0) return;
        if (hl.sealed) {                           // a report to us (the hub): opened in the control task
            if (sat_q && memcmp(pkt->payload + 4, my_mac, 6) == 0) {
                int fl = (int)pkt->rx_ctrl.sig_len - 4;
                sat_rx_t r = { .rssi = (int8_t)pkt->rx_ctrl.rssi, .len = (int16_t)(fl < REPORT_MAX_LEN ? fl : REPORT_MAX_LEN) };
                memcpy(r.f, pkt->payload, r.len);
                xQueueSend(sat_q, &r, 0);          // full: skipped, the next comes in 0.5 s
                // an order waiting for this board: sent now, while it listens on our channel
                uint32_t t = now_ms();
                int due = -1;
                taskENTER_CRITICAL(&ord_mux);
                for (int i = 0; i < MAX_PEERS && due < 0; i++)
                    if (ord_wait[i].used && memcmp(ord_wait[i].ta, pkt->payload + 10, 6) == 0 &&
                        (int32_t)(t - ord_wait[i].sent_ms) >= ORDER_EVERY_MS) {
                        ord_wait[i].sent_ms = t;
                        due = i;
                    }
                taskEXIT_CRITICAL(&ord_mux);
                if (due >= 0 && ord_tx_q) xQueueSend(ord_tx_q, &due, 0);
            }
            return;
        }
        int rssi = pkt->rx_ctrl.rssi;
        if (have_hub && memcmp(pmac, hub_mac, 6) == 0 && hl.ch >= 1 && hl.ch <= MAX_CH)
            hub_heard(&hubl, hl.ch);               // the hub's own hello: that's its channel
        taskENTER_CRITICAL(&seen_mux);
        bool fresh = peer_find(&peers, pmac, now_ms()) < 0;
        peer_note(&peers, pmac, hl.bssid, pkt->rx_ctrl.channel, rssi, now_ms());
        if (fresh) seen_forget_peer(&seen, pmac);
        taskEXIT_CRITICAL(&seen_mux);

        int dn = node_find(&nodes, pmac);          // poked like a device: its signal and channel
        if (dn >= MAX_APS) {
            gate_rssi(&gate, dn, rssi);
            node_ch[dn] = pkt->rx_ctrl.channel;
        }
        return;
    }
    beacon_info_t b;
    parse_beacon(pkt->payload, (int)pkt->rx_ctrl.sig_len - 4, my_ssid, &b);
    if (b.ok && net_collect)
        net_note(&nets, b.ssid, b.ssid_len, b.bssid, b.ds_ch ? b.ds_ch : pkt->rx_ctrl.channel,
                 pkt->rx_ctrl.rssi);
    int li = aps.n ? ap_list_index(&aps, b.bssid) : -1;
    if (!b.ok || (aps.n ? li < 0 : !b.ssid_match)) return;
    if (scanning && li >= 0) {                     // sweeping: note where each chosen AP is
        int c = b.ds_ch ? b.ds_ch : pkt->rx_ctrl.channel;
        if (c >= 1 && c <= MAX_CH) {
            sweep_hits[c] |= 1 << li;
            if (!sweep_best[c] || pkt->rx_ctrl.rssi > sweep_best[c]) sweep_best[c] = pkt->rx_ctrl.rssi;
        }
    }

    int idx = node_add(&nodes, b.bssid);
    last_seen_ms = now_ms();
    found_ch = b.ds_ch ? b.ds_ch : pkt->rx_ctrl.channel;
    if (idx >= 0) {
        node_ch[idx] = found_ch;
        gate_rssi(&gate, idx, pkt->rx_ctrl.rssi);
    }

    if (!scanning && !csa_ch && csa_should_switch(b.csa_ch, cur_ch, MAX_CH)) {
        csa_at_ms = now_ms() + (uint32_t)b.csa_cnt * 103;   // 1 TU ≈ 1.024 ms
        csa_ch = b.csa_ch;                                  // set last
    }
}

static csi_pkt_t s_pkt;   // CSI callbacks run serially in the Wi-Fi task

static void csi_cb(void *ctx, wifi_csi_info_t *info) {
    if (!info || !info->buf) return;
    uint32_t t = now_us();
#if CSI_PROBE
    int16_t was_pending = (int16_t)pk.node;
#endif
    int node = -1;
    int kind = classify_csi_tas(&nodes, &pk, &my_tas, info->mac, info->dmac,
                                info->rx_ctrl.sig_mode, info->len, t, ACK_WIN_US, &node);
#if CSI_PROBE
    probe_rec_t r = { .what = 'c', .t_us = t, .rssi = info->rx_ctrl.rssi,
                      .sig_mode = info->rx_ctrl.sig_mode, .rate = info->rx_ctrl.rate,
                      .len = info->len, .dt_us = t - pk.sent_us, .pending = was_pending,
                      .verdict = (int8_t)kind, .rx_ts = info->rx_ctrl.timestamp };
    memcpy(r.mac, info->mac, 6);
    memcpy(r.dmac, info->dmac, 6);
    xQueueSend(probe_q, &r, 0);
#endif
    if (kind == CSI_DROP) { n_drop++; return; }
    if (kind == CSI_REPLY) { n_reply++; return; }
    if (kind == CSI_KIND_ACK) { n_ack++; gate_ack(&gate, node); }
    else {
        n_ap++;
        static uint32_t ap_last_us[MAX_NODES], ap_all_us;   // Wi-Fi task only
        if (node >= 0 && node < MAX_NODES && (!ap_csi_keep(&ap_last_us[node], t, AP_CSI_GAP_US) ||
                                              !ap_csi_keep(&ap_all_us, t, AP_CSI_ALL_GAP_US))) {
            n_apcap++;                                    // a busy router's own traffic: thinned
            return;
        }
    }
    last_seen_ms = now_ms();

    s_pkt.ts = esp_timer_get_time();
    s_pkt.src = (uint8_t)node;
    s_pkt.kind = (uint8_t)kind;
    s_pkt.ch = info->rx_ctrl.channel;
    s_pkt.rssi = info->rx_ctrl.rssi;
    s_pkt.sig_mode = info->rx_ctrl.sig_mode;
    s_pkt.cwb = info->rx_ctrl.cwb;
    s_pkt.len = info->len > CSI_OUT_LEN ? CSI_OUT_LEN : info->len;
    memcpy(s_pkt.buf, info->buf, s_pkt.len);
    if (info->first_word_invalid && s_pkt.len >= 4) memset(s_pkt.buf, 0, 4);
    if (xQueueSend(q, &s_pkt, 0) != pdTRUE) n_qfull++;   // never block the Wi-Fi task
}

// ---------------- Tasks ----------------
// The next number for a frame sealed with our key (reports, asks), and our report as it is now
static void next_seq(sat_report_t *r) {
    taskENTER_CRITICAL(&seen_mux);
    bool wrap = ++my_rep.seq > HELLO_SEQ_MAX;
    if (wrap) my_rep.seq = 1;
    my_rep.up_s = (uint32_t)(esp_timer_get_time() / 1000000);
    *r = my_rep;
    taskEXIT_CRITICAL(&seen_mux);
    if (wrap) { boot_id++; nvs_put("boot", &boot_id, sizeof boot_id); }   // ~97 days at 2/s
}
#if POKE_HZ > 0
// Polite Wi-Fi: Null frame to the AP at 6 Mbps; its OFDM ACK gives us CSI.
// Two schedules on one 1 ms tick (poke_sched_step): APs get POKE_HZ/s whatever
// happens, and the device links share their own DEVHZ/s (200 on a satellite,
// shared by up to 12 links); a slot with no device to
// poke stays silent. Hellos and reports ride on device turns.
static void poke_task(void *arg) {
    uint8_t frame[NULL_FRAME_LEN];
    static uint8_t hello[REPORT_MAX_LEN];
    static rep_extra_t ext;
    int n_reports = 0;
    uint32_t next_report = HELLO_EVERY_MS / 2;     // between hellos
    int rr[2] = {0, 0};
    uint32_t next_hello = 0;
    poke_sched_t sched = {0, 0};
    static peer_cap_t cap;                         // pokes to other boards: at most peer_hz each
    TickType_t wake = xTaskGetTickCount();
    const TickType_t period = 1;                   // 1 ms (CONFIG_FREERTOS_HZ=1000): the schedule decides
    for (;;) {
        vTaskDelayUntil(&wake, period);
        int devs = poke_sched_step(&sched, POKE_HZ, devhz_now());   // APs: POKE_HZ; devices: DEVHZ
        peer_cap_tick(&cap, peer_hz);
        if (devs < 0) continue;
        if (scanning || ota_busy) continue;
        // Twice a second a device slot says hello to the other boards, on our
        // channel; between those, a report goes to the hub on its channel.
        // Both at a fixed rate (only once our router is found)
        uint32_t tn = now_ms();
        if (devs && node_count(&nodes) > 0 && deadline_passed(tn, next_hello)) {
            next_hello = tn + HELLO_EVERY_MS;
            int hn = build_hello(hello, my_mac, nodes.mac[0], cur_ch);
            esp_wifi_80211_tx(WIFI_IF_STA, hello, hn, true);
            continue;
        }
        if (devs && node_count(&nodes) > 0 && deadline_passed(tn, next_report)) {
            next_report = tn + HELLO_EVERY_MS;
            if (!have_key || !have_hub || memcmp(hub_mac, my_mac, 6) == 0) continue;
            sat_report_t r;
            next_seq(&r);
            // our links' scores every time; who we hear (the survey) every 20th report (10 s)
            taskENTER_CRITICAL(&seen_mux);
            ext.n_links = my_links.n_links;
            memcpy(ext.link, my_links.link, sizeof ext.link);
            ext.n_seen = 0;
            ext.has_order = have_ord;
            ext.has_ml = my_ml.has_ml;
            ext.ml_motion = my_ml.ml_motion;
            memcpy(ext.ml_p, my_ml.ml_p, sizeof ext.ml_p);
            memcpy(ext.ml_f, my_ml.ml_f, sizeof ext.ml_f);
            ext.has_breath = my_breath.has_breath;
            ext.br_level = my_breath.br_level; ext.br_rate2 = my_breath.br_rate2;
            ext.br_prom = my_breath.br_prom; ext.br_agree = my_breath.br_agree;
            ext.ord_boot = ord_mk[0];
            ext.ord_n = ord_mk[1];
            bool listen = n_reports % 4 == 0 || !deadline_passed(tn, ord_listen_ms);
            ext.has_cfg = n_reports % 20 == 10;          // our settings and slots every 10 s (not with the survey: size)
            ext.has_stats = ext.has_cfg && my_stats_ok;   // our counters with it (not with the survey: size)
            if (ext.has_stats) ext.st = my_stats;
            ext.has_build = ext.has_cfg;                  // and our build
            if (ext.has_build) { memcpy(ext.ver, my_ver, sizeof ext.ver); memcpy(ext.when, my_when, sizeof ext.when); }
            if (ext.has_cfg) {
                rep_cfg_t *c = &ext.cfg;
                c->pol = (uint8_t)(policy | CFG_HW | CFG_SLOTS | (buzzer_ok ? CFG_BUZZER : 0));
                c->sens = (uint16_t)sens_x100; c->devhz = (uint16_t)devhz_now();
                c->snd_mode = (uint8_t)snd_mode; c->snd_vol = (uint8_t)snd_vol; c->snd_hz = (uint16_t)snd_hz;
                c->led_mode = led_cfg.mode; c->led_pat = led_cfg.pattern; c->led_bright = led_cfg.bright;
                c->led_rgb = led_cfg.rgb;
                c->out_mode = (uint8_t)out_mode; c->out_secs = (uint16_t)(out_secs > 65535 ? 65535 : out_secs);
                c->n_slots = 0;
                for (int k = 0; k < MAX_DEVS; k++)
                    if (node_active(&nodes, DEV_NODE(k))) memcpy(c->slot[c->n_slots++], nodes.mac[DEV_NODE(k)], 6);
            }
            ext.n_tof = 0;
            ext.has_tofh = false;
            if (tof_tell && !ext.has_cfg && n_reports % 20 != 0) {   // not with the config or the survey: size
                static int tof_next, bin_next;
                taskENTER_CRITICAL(&tof_mux);
                if (n_reports % 2) ext.has_tofh = tof_take_bins(&tof, &bin_next, &ext.tofh);   // the spread and the totals by turns
                else ext.n_tof = tof_take(&tof, &tof_next, ext.tof, REP_TOF_MAX);
                taskEXIT_CRITICAL(&tof_mux);
            }
            if (n_reports++ % 20 == 0) {
                for (int i = 0; i < node_count(&nodes) && ext.n_seen < REP_SEEN_MAX; i++)
                    if (gate.rssi_x16[i]) {
                        rep_seen_t *e = &ext.seen[ext.n_seen++];
                        memcpy(e->mac, nodes.mac[i], 6); e->kind = RS_ROUTER; e->rssi = (int8_t)(gate.rssi_x16[i] / 16);
                    }
                for (int i = 0; i < MAX_PEERS && ext.n_seen < REP_SEEN_MAX; i++)
                    if (peers.p[i].used && (int32_t)(tn - peers.p[i].last_ms) <= PEER_GONE_MS) {
                        rep_seen_t *e = &ext.seen[ext.n_seen++];
                        memcpy(e->mac, peers.p[i].mac, 6); e->kind = RS_BOARD; e->rssi = (int8_t)(peers.p[i].rssi_x16 / 16);
                    }
                for (int i = 0; i < MAX_SEEN && ext.n_seen < REP_SEEN_MAX; i++)
                    if (seen.d[i].used && seen.d[i].rssi_x16 && (int32_t)(tn - seen.d[i].last_ms) < 120000) {
                        rep_seen_t *e = &ext.seen[ext.n_seen++];
                        memcpy(e->mac, seen.d[i].mac, 6); e->kind = RS_DEVICE; e->rssi = (int8_t)(seen.d[i].rssi_x16 / 16);
                    }
            }
            taskEXIT_CRITICAL(&seen_mux);
            xSemaphoreTake(key_lock, portMAX_DELAY);
            int hn = build_report(hello, my_mac, hub_mac, nodes.mac[0], cur_ch, &r, &ext, boot_id, aes_block, &key_ctx);
            xSemaphoreGive(key_lock);
            // On the hub's channel for a moment (no detector reset: not a channel change)
            xSemaphoreTake(ch_lock, portMAX_DELAY);
            int home = cur_ch, ch = hub_next_ch(&hubl, home, MAX_CH);
            if (ch != home) esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
            rep_acked = 0;
            pk.node = -1;                                  // no poke ACK to match meanwhile
            esp_wifi_80211_tx(WIFI_IF_STA, hello, hn, true);
            vTaskDelay(pdMS_TO_TICKS(5));                  // the ACK comes within µs; the frame may wait to go out
            bool acked = rep_acked;
            // Every 4th report (and for a while after an order) we stay a moment
            // on the hub's channel: an order for us comes right after the ACK
            if (acked && listen && ch != home) vTaskDelay(pdMS_TO_TICKS(15));
            if (ch != home) esp_wifi_set_channel(home, WIFI_SECOND_CHAN_NONE);
            xSemaphoreGive(ch_lock);
            n_rep++;
            if (acked) n_rep_ack++;
            if (hub_result(&hubl, acked, MAX_CH)) {        // found it on another channel: remember
                int32_t c = hubl.ch;
                nvs_put("hubch", &c, sizeof c);
            }
            continue;
        }
        int target = next_poke_target(&nodes, node_ch, cur_ch, &rr[devs], &gate, devs);
        if (target < 0) continue;
        if (devs && !peer_cap_take(&cap, target, board_slots)) continue;   // a board's turn over its cap: rest
        uint8_t ta[6];
        poke_ta(my_mac, target, ta);
        build_null_frame(frame, nodes.mac[target], ta);
        pk.node = -1;                        // no ACK matched while we update
        pk.sent_us = now_us();
        pk.node = target;
#if BOARD_HT_POKE
        // Another board: send the poke at HT MCS0. Its ACK stays legacy OFDM (a reply
        // uses a basic rate), so our own ACK link is unchanged; the other board gets an
        // HT frame (LLTF + HT-LTF) to measure. Back to 6 Mbps for everything else.
        bool ht = target >= DEV_NODE(0) && (board_slots >> (target - DEV_NODE(0)) & 1);
        if (ht) esp_wifi_config_80211_tx_rate(WIFI_IF_STA, WIFI_PHY_RATE_MCS0_LGI);
#endif
        if (esp_wifi_80211_tx(WIFI_IF_STA, frame, sizeof frame, true) == ESP_OK) {
            n_poke++;
            gate_sent(&gate, target);
        } else {
            pk.node = -1;
            n_tx_err++;
        }
#if BOARD_HT_POKE
        if (ht) esp_wifi_config_80211_tx_rate(WIFI_IF_STA, WIFI_PHY_RATE_6M);
#endif
    }
}
#endif

static int sweep(void) {
    int prev = cur_ch, got = 0;
    scanning = true;
    csa_ch = 0;
    for (int c = 0; c <= MAX_CH; c++) sweep_hits[c] = sweep_best[c] = 0;
    // A network by name: the first channel it is heard on. Chosen access
    // points: every channel, then the one with the most of them
    for (int ch = 1; ch <= MAX_CH && (aps.n || !got); ch++) {
        found_ch = 0;
        set_ch(ch);
        vTaskDelay(pdMS_TO_TICKS(DWELL_MS));
        int f = found_ch;
        if (!aps.n && f >= 1 && f <= MAX_CH) got = f;
    }
    if (aps.n) {
        int hits[MAX_CH + 1], best[MAX_CH + 1];
        for (int c = 0; c <= MAX_CH; c++) { hits[c] = sweep_hits[c]; best[c] = sweep_best[c]; }
        got = aps_best_channel(hits, best, MAX_CH);
    }
    for (int k = 0; got && k < MAX_DEVS; k++)    // devices restored at boot: on the router's channel
        if (node_active(&nodes, DEV_NODE(k)) && node_ch[DEV_NODE(k)] == 0) node_ch[DEV_NODE(k)] = got;
    set_ch(got ? got : prev);
    scanning = false;
    last_seen_ms = now_ms();
    return got;
}

// True if `mac` was heard on our network (copied out under the lock)
static bool seen_has(const uint8_t *mac) {
    bool found = false;
    taskENTER_CRITICAL(&seen_mux);
    for (int i = 0; i < MAX_SEEN && !found; i++)
        found = seen.d[i].used && memcmp(seen.d[i].mac, mac, 6) == 0;
    taskEXIT_CRITICAL(&seen_mux);
    return found;
}

static bool peer_has(const uint8_t *mac) {
    taskENTER_CRITICAL(&seen_mux);
    bool found = peer_find(&peers, mac, now_ms()) >= 0;
    taskEXIT_CRITICAL(&seen_mux);
    return found;
}

// PEER,<mac>,<rssi>,<hellos>,<age_ms>,<ch>,<same router 1/0>: other boards heard
static void print_peers(void) {
    peer_list_t copy;
    taskENTER_CRITICAL(&seen_mux);
    copy = peers;
    taskEXIT_CRITICAL(&seen_mux);
    uint32_t now = now_ms();
    for (int i = 0; i < MAX_PEERS; i++) {
        const peer_t *e = &copy.p[i];
        uint32_t age = now - e->last_ms;
        if (!e->used || (int32_t)age > PEER_GONE_MS) continue;
        if ((int32_t)age < 0) age = 0;
        printf("PEER," MACF ",%d,%" PRIu32 ",%" PRIu32 ",%d,%d\n", MACA(e->mac), e->rssi_x16 / 16,
               e->n, age, e->ch, node_is_ap(node_find(&nodes, e->bssid)) ? 1 : 0);
    }
}

// The poked devices, saved so the board pokes them again after a restart or away from the PC
static void devs_save(void) {
    uint8_t blob[MAX_DEVS * 6];
    int n = 0;
    for (int k = 0; k < MAX_DEVS; k++)
        if (node_active(&nodes, DEV_NODE(k))) memcpy(blob + 6 * n++, nodes.mac[DEV_NODE(k)], 6);
    uint8_t old[MAX_DEVS * 6];
    size_t on = 0;
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READONLY, &h) == ESP_OK) {   // unchanged: no write
        on = sizeof old;
        if (nvs_get_blob(h, "devs", old, &on) != ESP_OK) on = 0;
        nvs_close(h);
    }
    if (on == (size_t)n * 6 && memcmp(old, blob, on) == 0) return;
    nvs_put("devs", n ? blob : NULL, (size_t)n * 6);
}

// Boot: poke the saved devices again (their channel is set once the router is found)
static void devs_load(void) {
    uint8_t blob[MAX_DEVS * 6];
    size_t n = sizeof blob;
    nvs_handle_t h;
    if (nvs_open("ackwave", NVS_READONLY, &h) != ESP_OK) return;
    if (nvs_get_blob(h, "devs", blob, &n) != ESP_OK || n % 6) n = 0;
    nvs_close(h);
    for (int k = 0; k < (int)(n / 6) && k < MAX_DEVS; k++) {
        gate_reset(&gate, DEV_NODE(k));
        node_ch[DEV_NODE(k)] = 0;
        dev_set(&nodes, k, blob + 6 * k);
    }
}

static __attribute__((unused)) void print_poking(void) {   // unused when POKE_HZ = 0
    for (int k = 0; k < MAX_DEVS; k++)
        if (node_active(&nodes, DEV_NODE(k)))
            printf("POKING,%d," MACF "\n", DEV_NODE(k), MACA(nodes.mac[DEV_NODE(k)]));
}

// The poke policy, enforced on what we poke now: no device slots at all with
// devices off; none holding another board with boards off. Run at boot, on
// POLICY and every few seconds (a board heard later is found then).
static void policy_apply(void) {
    bool changed = false;
    int bs = 0;
    for (int k = 0; k < MAX_DEVS; k++) {
        if (!node_active(&nodes, DEV_NODE(k))) continue;
        bool board = peer_has(nodes.mac[DEV_NODE(k)]);
        if (!(policy & POL_DEVICES) || (!(policy & POL_BOARDS) && board)) {
            printf("UNPOKED," MACF ",policy\n", MACA(nodes.mac[DEV_NODE(k)]));
            dev_clear(&nodes, k);
            changed = true;
        } else if (board) {
            bs |= 1 << k;                  // capped at peer_hz (poke_task)
        }
    }
    board_slots = bs;
    if (changed) devs_save();
}

// POKE / UNPOKE from the PC. Only devices already heard on our network.
static void sat_cmd(const char *line);
static void run_cmd(const char *line) {
    if (strncmp(line, "SATCMD,", 7) == 0) { sat_cmd(line); return; }
    uint8_t mac[6];
    int cmd = parse_cmd(line, mac);
    char name[33];
    int hz, hz2, vol, beep_ms = parse_beep(line, &hz, &vol);
    int glide_ms = parse_glide(line, &hz, &hz2, &vol);
    int dhc, dhv, plc, plv, phz = peer_hz;
    int snd, smode, svol, shz, sens, sx, na, ledc, ext, kc, pk, hc, oc, omode, osecs, mlc, mla, mlb, mln;
    float mlv[MLW_VALS_MAX];
    uint8_t newkey[16], pmac[6];
    ap_list_t new_aps;
    led_cfg_t new_led;
    led_pres_t new_pres;
    int presc, pres_s, tof_min;
    if (glide_ms > 0) {
        tune_t t = {{{(uint16_t)hz, (uint16_t)glide_ms, (uint16_t)hz2}}, (uint8_t)vol};
        buzzer_play(&t);
        printf("GLIDE,%d,%d,%d,%d\n", glide_ms, hz, hz2, vol ? vol : snd_vol);
    } else if (beep_ms > 0) {
        parse_beep(line, &hz, &vol);
        tune_t t = {{{(uint16_t)(hz ? hz : snd_hz), (uint16_t)beep_ms, 0}}, (uint8_t)vol};
        buzzer_play(&t);
        printf(buzzer_ok ? "BEEP,%d,%d,%d\n" : "BEEP,%d,%d,%d,no-buzzer\n",
               beep_ms, hz ? hz : snd_hz, vol ? vol : snd_vol);
    } else if ((snd = parse_sound(line, &smode, &svol, &shz)) != SOUND_BAD) {
        if (snd == SOUND_DEFAULT) {
            snd_mode = MOTION_ALARM ? SND_ALARM : SND_BEEP;
            snd_vol = BUZZER_VOL;
            snd_hz = BUZZER_HZ;
            nvs_put("snd", NULL, 0);
        } else if (snd == SOUND_SET) {
            snd_saved_t before = { (int8_t)snd_mode, (uint8_t)snd_vol, (uint16_t)snd_hz };
            snd_mode = smode;
            if (svol > 0) snd_vol = svol;
            if (shz > 0) snd_hz = shz;
            snd_saved_t now_ = { (int8_t)snd_mode, (uint8_t)snd_vol, (uint16_t)snd_hz };
            if (memcmp(&before, &now_, sizeof now_) != 0) nvs_put("snd", &now_, sizeof now_);
        }
        if (snd == SOUND_TEST) {         // the current mode's sound
            tune_t t = snd_mode == SND_ALARM ? tune_siren() : tune_motion_test();
            buzzer_play(&t);             // even when off: asked for
        } else if (snd != SOUND_QUERY && snd_mode == SND_OFF) {
            buzzer_stop();               // cut whatever is playing
        }
        print_sound();
    } else if ((kc = parse_key(line, newkey)) != KEY_BAD) {
        if (kc == KEY_SET) {
            uint8_t back[16];
            nvs_put("key", newkey, 16);
            if (nvs_take("key", back, sizeof back) && memcmp(back, newkey, 16) == 0) key_apply(newkey);
            else printf("KEY,error,not-saved\n");
            memset(back, 0, sizeof back);
        } else if (kc == KEY_CLEAR) {
            nvs_put("key", NULL, 0);
            key_apply(NULL);
        }
        memset(newkey, 0, sizeof newkey);
        print_key();
    } else if ((pk = parse_peerkey(line, pmac, newkey)) != PK_BAD) {
        xSemaphoreTake(key_lock, portMAX_DELAY);
        int i = peer_key_find(&pkeys, pmac);
        bool changed = false, full = false;
        if (pk == PK_SET) {
            bool same = i >= 0 && memcmp(pkeys.k[i].key, newkey, 16) == 0;
            i = peer_key_set(&pkeys, pmac, newkey);
            full = i < 0;
            if (!full && !same) {
                mbedtls_aes_setkey_enc(&peer_ctx[i], newkey, 128);
                changed = true;
            }
        } else if (pk == PK_CLEAR_ONE && i >= 0) {
            memset(&pkeys.k[i], 0, sizeof pkeys.k[i]);
            changed = true;
        } else if (pk == PK_CLEAR_ALL) {
            memset(&pkeys, 0, sizeof pkeys);
            changed = true;
        }
        if (changed) pkeys_save();
        xSemaphoreGive(key_lock);
        memset(newkey, 0, sizeof newkey);
        printf("PEERKEYS,%s\n", full ? "full" : changed ? "saved" : "unchanged");
        print_peerkeys();
    } else if ((hc = parse_hub(line, pmac)) != HUB_BAD) {
        if (hc == HUB_SET && (!have_hub || memcmp(hub_mac, pmac, 6) != 0)) {
            memcpy(hub_mac, pmac, 6);
            nvs_put("hub", hub_mac, 6);
            have_hub = true;
        } else if (hc == HUB_CLEAR && have_hub) {
            nvs_put("hub", NULL, 0);
            have_hub = false;
        }
        print_hub();
    } else if ((ext = parse_ext(line)) >= 0) {
        ext_until_ms = ext ? (clock_ms() + EXT_HOLD_MS) | 1 : 0;   // print_task reports changes
    } else if ((ledc = parse_led(line, &new_led)) != LED_BAD) {
        if (ledc == LED_SET) led_cfg = new_led;
        else if (ledc == LED_DEFAULT) led_cfg = led_cfg_default(LED_BRIGHT);
        if (ledc != LED_QUERY && !led_save(ledc == LED_SET ? &led_cfg : NULL))
            printf("LEDSET,error,not-saved\n");
        print_led();
    } else if ((presc = parse_ledpres(line, &new_pres)) != LED_BAD) {
        if (presc == LED_SET) led_pres = new_pres;
        else if (presc == LED_DEFAULT) memset(&led_pres, 0, sizeof led_pres);
        if (presc != LED_QUERY && !led_pres_save(presc == LED_SET ? &led_pres : NULL))
            printf("LEDPRES,error,not-saved\n");
        print_led_pres();
    } else if ((tof_min = parse_tof(line)) >= 0) {
        tof_cmd(tof_min);
    } else if ((pres_s = parse_pres(line)) >= 0) {
        pres_until_ms = pres_s ? (clock_ms() + (uint32_t)pres_s * 1000u) | 1 : 0;
    } else if ((mlc = parse_mlw(line, &mla, &mlb, mlv, &mln)) != MLW_BAD) {
        if (mlc == MLW_BEGIN) {
            memset(&ml_load, 0, sizeof ml_load);
            ml_load.nh = (uint8_t)mla; ml_load.no = (uint8_t)mlb;
            ml_load.np = (uint16_t)ml_param_count(mla, mlb);
            ml_load_n = 0;
        } else if (mlc == MLW_VALUES) {
            if (ml_load_n < 0 || mla != ml_load_n || mla + mln > ml_load.np) {
                printf("MLW,error,out-of-order,%d\n", ml_load_n);
                return;
            }
            memcpy(ml_load.p + mla, mlv, sizeof(float) * (size_t)mln);
            ml_load_n += mln;
            printf("MLW,got,%d\n", ml_load_n);
            return;
        } else if (mlc == MLW_COMMIT) {
            if (ml_load_n != ml_load.np || mla != ml_load.np || !ml_model_ok(&ml_load)) {
                printf("MLW,error,incomplete,%d\n", ml_load_n);
                return;
            }
            int nxt = 1 - ml_cur;
            ml_models[nxt] = ml_load;
            ml_cur = nxt;                    // print_task uses it from the next second
            ml_from_pc = true;
            nvs_put("mlw", &ml_load, sizeof ml_load);
            ml_load_n = -1;
        } else if (mlc == MLW_DEFAULT) {
            int nxt = 1 - ml_cur;
            ml_model_default(&ml_models[nxt]);
            ml_cur = nxt;
            ml_from_pc = false;
            nvs_put("mlw", NULL, 0);
        }
        printf("MLW,%s,%d,%d,%d\n", ml_from_pc ? "loaded" : "built-in", ml_models[ml_cur].nh, ml_models[ml_cur].no,
               ml_models[ml_cur].np);
    } else if ((oc = parse_out(line, &omode, &osecs)) != OUT_BAD) {
        if (oc == OUT_DEFAULT) {
            out_mode = OUT_MODE; out_secs = OUT_OFF_S;
            nvs_put("out", NULL, 0);
        } else if (oc == OUT_SET) {
            int bm = out_mode, bs = out_secs;
            out_mode = omode;
            if (osecs >= 0) out_secs = osecs;
            if (out_mode != bm || out_secs != bs) {
                out_saved_t o = { .mode = (int8_t)out_mode, .secs = out_secs };
                nvs_put("out", &o, sizeof o);
            }
        }
        if (oc != OUT_QUERY && out_ok) {     // takes effect now, not at the next poll
            out_step(&out_st, out_mode, out_secs, led_motion || ext_on(), clock_ms());
            out_pin(out_st.on);
        }
        print_out();
    } else if ((sens = parse_sens(line, &sx)) != SENS_BAD) {
        if (sens == SENS_SET) {
            if (sx != sens_x100) { int16_t v = (int16_t)sx; nvs_put("sens", &v, sizeof v); }
            sens_x100 = sx;
        } else if (sens == SENS_DEFAULT && sens_build_x100) {
            sens_x100 = sens_build_x100;
            nvs_put("sens", NULL, 0);
        }
        print_sens();
    } else if ((plc = parse_policy_hz(line, &plv, &phz)) != POLICY_BAD) {
        if (plc != POLICY_QUERY && (uint8_t)plv != policy) {
            uint8_t v = (uint8_t)plv;
            if (plc == POLICY_DEFAULT) nvs_put("pol", NULL, 0);
            else nvs_put("pol", &v, sizeof v);
            policy = v;
            policy_apply();
        }
        if (plc != POLICY_QUERY && phz != peer_hz) {
            int16_t v = (int16_t)phz;
            if (plc == POLICY_DEFAULT) nvs_put("peerhz", NULL, 0);
            else nvs_put("peerhz", &v, sizeof v);
            peer_hz = phz;
        }
        print_policy();
    } else if ((dhc = parse_devhz(line, &dhv)) != DEVHZ_BAD) {
        if (dhc == DEVHZ_SET && dhv != devhz_saved) {
            int16_t v = (int16_t)dhv;
            nvs_put("devhz", &v, sizeof v);
            devhz_saved = dhv;
        } else if (dhc == DEVHZ_DEFAULT) {
            nvs_put("devhz", NULL, 0);
            devhz_saved = 0;
        }
        print_devhz();
    } else if (is_restart(line)) {         // RESTART: answered, then a clean start (USB or an order from the hub)
        printf("RESTART,ok\n");
        fflush(stdout);
        buzzer_auto(&TUNE_TICK);
        vTaskDelay(pdMS_TO_TICKS(300));    // the line (and a hub's ACK of our last report) gets out first
        esp_restart();
    } else if (cmd == CMD_SCAN) {
        // Commands wait in the USB buffer while a scan runs, so a SCAN sent
        // during one arrives just after it: that scan already answered it.
        if (scan_done_ms && !older_than(now_ms(), scan_done_ms, 2000))
            printf("NETS,ignored,just-scanned\n");
        else
            scan_request = 1;
    } else if ((na = parse_aps(line, &new_aps)) != APS_BAD) {
        if (na == APS_QUERY) {
            print_aps();
        } else if (aps_save(na == APS_CLEAR ? NULL : &new_aps)) {
            printf("APS,saved,%d\n", na);
            fflush(stdout);
            buzzer_auto(&TUNE_TICK);
            vTaskDelay(pdMS_TO_TICKS(300));
            esp_restart();                 // start clean with the new list
        } else {
            printf("APS,error,not-saved\n");
        }
    } else if (parse_use(line, name) > 0 || (strncmp(line, "USE_DEFAULT", 11) == 0 &&
                                             strchr("\r\n", line[11]))) {   // exactly (strchr finds the 0 too)
        bool dflt = line[3] == '_';
        if (ssid_save(dflt ? NULL : name)) {
            printf("NETWORK,saved,%s\n", dflt ? MY_SSID : name);
            fflush(stdout);
            buzzer_auto(&TUNE_TICK);
            vTaskDelay(pdMS_TO_TICKS(300));
            esp_restart();                 // start clean on the new network
        }
        printf("NETWORK,error,not-saved\n");
    } else if (cmd == CMD_CAL) {
        cal_request = 1;
        buzzer_auto(&TUNE_TICK);
        printf("BUTTON,recalibrate,pc\n");
    } else if (cmd == CMD_UNPOKE_ALL) {
        for (int k = 0; k < MAX_DEVS; k++) dev_clear(&nodes, k);
        devs_save();
        printf("UNPOKED,all\n");
    } else if (cmd == CMD_UNPOKE) {
        int n = node_find(&nodes, mac);
        if (n >= MAX_APS) dev_clear(&nodes, n - MAX_APS);
        devs_save();
        printf("UNPOKED," MACF "\n", MACA(mac));
    } else if (cmd == CMD_POKE) {
        bool is_new;
        int k = dev_slot_for(&nodes, mac, &is_new);
        if (node_is_ap(node_find(&nodes, mac))) {
            printf("REFUSED," MACF ",is-an-ap\n", MACA(mac));
        } else if (!(policy & POL_DEVICES)) {
            printf("REFUSED," MACF ",policy-devices-off\n", MACA(mac));
        } else if (!(policy & POL_BOARDS) && peer_has(mac)) {
            printf("REFUSED," MACF ",policy-boards-off\n", MACA(mac));
        } else if (!seen_has(mac) && !peer_has(mac)) {
            printf("REFUSED," MACF ",not-seen-on-network\n", MACA(mac));
        } else if (k < 0) {
            printf("REFUSED," MACF ",full\n", MACA(mac));
        } else {
            if (is_new) {                  // slot is idle: nothing else writes it now
                gate_reset(&gate, DEV_NODE(k));
                node_ch[DEV_NODE(k)] = cur_ch;
                dev_set(&nodes, k, mac);
                devs_save();
            }
            if (peer_has(mac)) board_slots |= 1 << k;   // another board: capped from its first poke
            printf("POKING,%d," MACF "\n", DEV_NODE(k), MACA(mac));
        }
    } else {
        printf("REFUSED,bad-command\n");
    }
}

// ---------------- USB output ----------------
// All output goes over the USB port through the driver's 32 KB buffer, which
// rides out a PC that stops reading for a moment (about 0.6 s of data at the
// busiest). stdout is replaced by a line-buffered stream whose every flush is
// queued whole or not at all (counted in n_lost): a line is never cut in half,
// and with no PC reading, nothing waits.
#define USB_TX_BUF 32768
#define LINE_MAX_LEN 1024                // longest line (a CSI line is ~175 bytes)
static bool usb_ok;
static char usb_line_buf[LINE_MAX_LEN];

static int usb_write(void *cookie, const char *buf, int n) {
    (void)cookie;
    if (n > 0 && usb_serial_jtag_write_bytes(buf, n, 0) != n) n_lost++;
    return n;                            // dropped or sent: never an error, never a wait
}

static void usb_init(void) {
    usb_serial_jtag_driver_config_t c = { .tx_buffer_size = USB_TX_BUF, .rx_buffer_size = 512 };
    usb_ok = usb_serial_jtag_driver_install(&c) == ESP_OK;
    if (!usb_ok) return;                 // keep the default console
    usb_serial_jtag_vfs_use_driver();    // the old console stream too (tasks started earlier)
    FILE *f = funopen(NULL, NULL, usb_write, NULL, NULL);
    if (!f) return;
    setvbuf(f, usb_line_buf, _IOLBF, sizeof usb_line_buf);
    _REENT_STDOUT(_GLOBAL_REENT) = f;    // tasks created from now on
    stdout = f;                          // this one
}

static void put_line(const char *line, int n) {
    fwrite(line, 1, n, stdout);          // one line: one flush, under stdout's lock
}

// Commands from the PC (never blocks, works with no PC attached)
#ifdef UPDATE_KEY
static void ota_self(void);
#endif
static volatile bool usb_line;                  // the PC or Pi has sent us a command since boot
static void poll_cmds(void) {
    static cmd_rx_t rx;                    // an overlong line is dropped whole (csi_core.h)
    uint8_t c;
    while (usb_ok && usb_serial_jtag_read_bytes(&c, 1, 0) == 1) {
        const char *line = cmd_rx_feed(&rx, (char)c);
        if (!line) continue;
        usb_line = true;
#ifdef UPDATE_KEY
        if (strncmp(line, "OTASELF", 7) == 0) { ota_self(); continue; }
#endif
        run_cmd(line);
    }
}

static void print_devices(void) {
    seen_list_t copy;
    taskENTER_CRITICAL(&seen_mux);
    copy = seen;
    taskEXIT_CRITICAL(&seen_mux);
    uint32_t now = now_ms();
    for (int i = 0; i < MAX_SEEN; i++) {
        const seen_dev_t *e = &copy.d[i];
        if (!e->used) continue;
        uint32_t age = now - e->last_ms;
        if ((int32_t)age < 0) age = 0;
        printf("DEV," MACF ",%d,%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%d\n", MACA(e->mac),
               e->rssi_x16 / 16, e->n_tx, e->n_rx, age, e->ap);
    }
}

// SCAN: visit every channel, note every network's beacons, list them.
// Pokes pause meanwhile; the channel change makes the detector start over.
static void net_scan(void) {
    int prev = cur_ch;
    scanning = true;
    csa_ch = 0;
    memset(&nets, 0, sizeof nets);
    net_collect = true;
    for (int ch = 1; ch <= MAX_CH; ch++) {
        set_ch(ch);
        vTaskDelay(pdMS_TO_TICKS(2 * DWELL_MS));   // two beacon intervals
    }
    net_collect = false;
    vTaskDelay(pdMS_TO_TICKS(5));                // a callback in flight finishes
    set_ch(prev);
    scanning = false;
    last_seen_ms = now_ms();
    for (int i = 0; i < nets.count; i++) {
        char name[33];
        for (int j = 0; j < 33; j++) {           // one line per network, always
            char c = nets.n[i].ssid[j];
            name[j] = c && (unsigned char)c < 0x20 ? '?' : c;
        }
        printf("NET,%d,%d,%s\n", nets.n[i].ch, nets.n[i].rssi, name);
        for (int a = 0; a < nets.n[i].n_ap; a++)   // its access points (mesh nodes etc.)
            printf("NETAP," MACF ",%d,%d,%s\n", MACA(nets.n[i].ap[a]), nets.n[i].ap_ch[a],
                   nets.n[i].ap_rssi[a], name);
    }
    printf("NETS,done,%d\n", nets.count);
    scan_done_ms = now_ms() | 1;
}

// BOOT held 5 s: the settings saved from the dashboard go back to the build's
// (buzzer, sensitivity, LED, light output, poked devices). The network is kept: it has its own
// "back to default". Confirmed by three white flashes.
static void settings_reset(void) {
    nvs_put("snd", NULL, 0);
    nvs_put("sens", NULL, 0);
    nvs_put("devs", NULL, 0);
    nvs_put("out", NULL, 0);
    nvs_put("devhz", NULL, 0);
    devhz_saved = 0;
    nvs_put("pol", NULL, 0);
    policy = POL_DEVICES | POL_BOARDS;
    nvs_put("peerhz", NULL, 0);
    peer_hz = PEERHZ_DEFAULT;
    led_save(NULL);
    snd_mode = MOTION_ALARM ? SND_ALARM : SND_BEEP;
    snd_vol = BUZZER_VOL;
    snd_hz = BUZZER_HZ;
    if (sens_build_x100) sens_x100 = sens_build_x100;
    led_cfg = led_cfg_default(LED_BRIGHT);
    led_pres_save(NULL);
    memset(&led_pres, 0, sizeof led_pres);
    out_mode = OUT_MODE; out_secs = OUT_OFF_S;   // out_update applies it at the next poll
    for (int k = 0; k < MAX_DEVS; k++) dev_clear(&nodes, k);
    printf("BUTTON,reset-settings\n");
    for (int i = 0; i < 3; i++) {
        led_rgb(60, 60, 60); vTaskDelay(pdMS_TO_TICKS(150));
        led_rgb(0, 0, 0); vTaskDelay(pdMS_TO_TICKS(150));
    }
    buzzer_auto(&TUNE_READY);
    print_sound(); print_sens(); print_led(); print_led_pres(); print_out();
    printf("UNPOKED,all\n");
}

// The only task that changes channels
// Hub: sends an order the Wi-Fi callback found due (right after that board's report)
static void ord_tx_task(void *arg) {
    static uint8_t f[ORDER_MAX_LEN];
    int i;
    for (;;) {
        if (xQueueReceive(ord_tx_q, &i, portMAX_DELAY) != pdTRUE || i < 0 || i >= MAX_PEERS) continue;
        int len = 0;
        taskENTER_CRITICAL(&ord_mux);
        if (ord_wait[i].used) { len = ord_wait[i].len; memcpy(f, ord_wait[i].f, (size_t)len); }
        taskEXIT_CRITICAL(&ord_mux);
        if (len) esp_wifi_80211_tx(WIFI_IF_STA, f, len, true);
    }
}

// SATCMD,<board>,<command>: the hub sends <command> to that board (its key
// must be held). One order waits per board; a newer one replaces it.
// Answers SATCMD,<board>,queued,<n> / done,<n> / failed,<n> / error,<why>.
static void sat_cmd(const char *line) {
    uint8_t mac[6];
    const char *cmd;
    if (!parse_satcmd(line, mac, &cmd)) {
        printf("SATCMD,error,bad-command\n");
        return;
    }
    static uint8_t f[ORDER_MAX_LEN];
    xSemaphoreTake(key_lock, portMAX_DELAY);
    int ki = peer_key_find(&pkeys, mac);
    uint32_t n = (ord_count + 1) & HELLO_SEQ_MAX;
    int len = ki >= 0 ? build_order(f, my_mac, mac, cur_ch, boot_id, n, cmd, aes_block, &peer_ctx[ki]) : 0;
    xSemaphoreGive(key_lock);
    if (ki < 0) { printf("SATCMD," MACF ",error,no-key\n", MACA(mac)); return; }
    if (!len || !order_allowed(cmd)) { printf("SATCMD," MACF ",error,not-allowed\n", MACA(mac)); return; }
    ord_count = n;
    uint32_t t = now_ms();
    int slot = -1;
    taskENTER_CRITICAL(&ord_mux);
    for (int i = 0; i < MAX_PEERS; i++)
        if (ord_wait[i].used && memcmp(ord_wait[i].mac, mac, 6) == 0) slot = i;
    for (int i = 0; i < MAX_PEERS && slot < 0; i++)
        if (!ord_wait[i].used) slot = i;
    if (slot >= 0) {
        ord_wait_t *w = &ord_wait[slot];
        w->used = true;
        memcpy(w->mac, mac, 6);
        poke_ta(mac, REPORT_NODE, w->ta);
        w->n = n; w->since_ms = t; w->sent_ms = t - ORDER_EVERY_MS;
        w->len = (int16_t)len;
        memcpy(w->f, f, (size_t)len);
    }
    taskEXIT_CRITICAL(&ord_mux);
    if (slot < 0) printf("SATCMD," MACF ",error,full\n", MACA(mac));
    else printf("SATCMD," MACF ",queued,%" PRIu32 "\n", MACA(mac), n);
}

// Hub: a board's report says which order it did last; old orders give up
static void sat_cmd_check(const uint8_t *mac, const rep_extra_t *x) {
    uint32_t t = now_ms();
    for (int i = 0; i < MAX_PEERS; i++) {
        bool done = false, gone = false;
        uint32_t n = 0;
        uint8_t m[6];
        taskENTER_CRITICAL(&ord_mux);
        ord_wait_t *w = &ord_wait[i];
        if (w->used) {
            memcpy(m, w->mac, 6);
            n = w->n;
            done = mac && x && x->has_order && memcmp(w->mac, mac, 6) == 0 &&
                   x->ord_boot == boot_id && x->ord_n >= w->n;
            gone = !done && older_than(t, w->since_ms, ORDER_GIVE_UP_MS);
            if (done || gone) w->used = false;
        }
        taskEXIT_CRITICAL(&ord_mux);
        if (done) printf("SATCMD," MACF ",done,%" PRIu32 "\n", MACA(m), n);
        if (gone) printf("SATCMD," MACF ",failed,%" PRIu32 "\n", MACA(m), n);
    }
}

// Board: an order from our hub. Carried out once, if newer than the last one
// (saved first: a restarting command like USE comes back to a board that
// already says "done"), and only if it's a command allowed from the air.
static void order_take(const ord_rx_t *rx) {
    order_t o;
    xSemaphoreTake(key_lock, portMAX_DELAY);
    bool ok = have_key && order_open(rx->f, rx->len, my_mac, aes_block, &key_ctx, &o);
    xSemaphoreGive(key_lock);
    if (!ok || !have_hub || memcmp(o.hub, hub_mac, 6) != 0) { n_badseal++; return; }
    if (have_ord && !replay_newer(o.boot, o.n, ord_mk[0], ord_mk[1])) return;   // done already, or a recording
    ord_mk[0] = o.boot; ord_mk[1] = o.n;
    have_ord = true;
    nvs_put("ordmk", ord_mk, sizeof ord_mk);
    ord_listen_ms = now_ms() + 30000;
    if (!order_allowed(o.line)) {
        printf("ORDER,refused,%s\n", o.line);
        return;
    }
    printf("ORDER,%s\n", o.line);
    fflush(stdout);
    run_cmd(o.line);
}

// ---------------- Updates over the boards' own link (ota_core.h) ----------------
// Our own image's tag, right behind it in flash. False: this build wasn't signed.
static bool ota_own(ota_info_t *o) {
    const esp_partition_t *p = esp_ota_get_running_partition();
    esp_image_metadata_t md;
    uint8_t raw[OTA_TAG_LEN];
    esp_partition_pos_t pos = { .offset = p->address, .size = p->size };
    return esp_image_get_metadata(&pos, &md) == ESP_OK && md.image_len <= p->size - OTA_TAG_LEN &&
           esp_partition_read(p, md.image_len, raw, sizeof raw) == ESP_OK &&
           ota_parse_info(raw, sizeof raw, p->size, o) && o->size == md.image_len;
}

// Hub: a board's ask. Answered from our own flash; the board checks what it gets.
static void ota_answer(ota_ask_t *a) {
    static int own = -1;                        // our tag: -1 not looked yet, 0 none
    static ota_info_t me;
    static uint8_t chunk[OTA_CHUNK], f[OTA_FRAME_MAX];
    ota_msg_t m;
    xSemaphoreTake(key_lock, portMAX_DELAY);
    int ki = peer_key_find(&pkeys, a->f + 40);
    bool ok = ki >= 0 && ota_open(a->f, a->len, OTA_ASK_V, my_mac, aes_block, &peer_ctx[ki], &m) &&
              replay_newer(m.boot, m.n, pkeys.k[ki].boot, pkeys.k[ki].seq);
    if (ok) {
        bool save = replay_save_due(pkeys.k[ki].boot, pkeys.k[ki].seq, m.boot, m.n);
        pkeys.k[ki].boot = m.boot;
        pkeys.k[ki].seq = m.n;
        if (save) pkeys_save();
    }
    xSemaphoreGive(key_lock);
    if (!ok) { n_badseal++; return; }
    if (own < 0) own = ota_own(&me);
    uint32_t off = m.a;
    bool info = off == OTA_INFO_OFF;
    if (!info && (!own || off >= me.size)) return;
    if (info || off % (64 * OTA_CHUNK) == 0 || me.size - off <= OTA_BUF)
        printf("OTASRV," MACF ",%" PRId32 ",%" PRIu32 "\n", MACA(m.from), info ? -1 : (int32_t)off, own ? me.size : 0);
    for (int i = 0; i < (info ? 1 : OTA_BURST); i++) {
        int len = info ? (own ? OTA_TAG_LEN : 0) : me.size - off < OTA_CHUNK ? (int)(me.size - off) : OTA_CHUNK;
        if (!info && (len <= 0 || esp_partition_read(esp_ota_get_running_partition(), off, chunk, (size_t)len) != ESP_OK)) return;
        ord_count = (ord_count + 1) & HELLO_SEQ_MAX;
        if (!ord_count) return;                 // 16 million frames in one boot: no nonce twice, restart first
        xSemaphoreTake(key_lock, portMAX_DELAY);
        int n = ota_seal(f, OTA_DATA_V, my_mac, m.from, cur_ch, boot_id, ord_count, m.n, off, info ? me.raw : chunk, len,
                         aes_block, &peer_ctx[ki]);
        xSemaphoreGive(key_lock);
        for (int t = 0; t < 20 && esp_wifi_80211_tx(WIFI_IF_STA, f, n, true) != ESP_OK; t++) vTaskDelay(pdMS_TO_TICKS(2));
        off += (uint32_t)len;
    }
}

#ifdef UPDATE_KEY
static bool ota_signed(const ota_info_t *o) {   // by the owner's key
    static const uint8_t pub[65] = UPDATE_KEY;
    uint8_t h[32];
    mbedtls_ecp_group g;
    mbedtls_ecp_point q;
    mbedtls_mpi r, s;
    mbedtls_ecp_group_init(&g); mbedtls_ecp_point_init(&q);
    mbedtls_mpi_init(&r); mbedtls_mpi_init(&s);
    bool ok = mbedtls_sha256(o->raw, OTA_SIGNED, h, 0) == 0 &&
              mbedtls_ecp_group_load(&g, MBEDTLS_ECP_DP_SECP256R1) == 0 &&
              mbedtls_ecp_point_read_binary(&g, &q, pub, sizeof pub) == 0 && mbedtls_ecp_check_pubkey(&g, &q) == 0 &&
              mbedtls_mpi_read_binary(&r, o->raw + OTA_SIGNED, 32) == 0 &&
              mbedtls_mpi_read_binary(&s, o->raw + OTA_SIGNED + 32, 32) == 0 &&
              mbedtls_ecdsa_verify(&g, h, sizeof h, &q, &r, &s) == 0;
    mbedtls_mpi_free(&r); mbedtls_mpi_free(&s);
    mbedtls_ecp_point_free(&q); mbedtls_ecp_group_free(&g);
    return ok;
}

// The other slot being filled: begin, write, then finish (the SHA-256 the signature
// vouches for, the tag behind the image, and that slot starts next, on trial)
typedef struct { const esp_partition_t *p; esp_ota_handle_t h; mbedtls_sha256_context sha; bool open; } ota_wr_t;
static void ota_drop(ota_wr_t *w) {
    if (!w->open) return;
    esp_ota_abort(w->h);
    mbedtls_sha256_free(&w->sha);
    w->open = false;
}
static bool ota_begin(ota_wr_t *w) {
    w->p = esp_ota_get_next_update_partition(NULL);
    if (!w->p || esp_ota_begin(w->p, OTA_WITH_SEQUENTIAL_WRITES, &w->h) != ESP_OK) return false;
    mbedtls_sha256_init(&w->sha);
    mbedtls_sha256_starts(&w->sha, 0);
    return w->open = true;
}
static bool ota_write(ota_wr_t *w, const uint8_t *b, int n) {
    mbedtls_sha256_update(&w->sha, b, (size_t)n);
    return esp_ota_write(w->h, b, (size_t)n) == ESP_OK;
}
static bool ota_finish(ota_wr_t *w, const ota_info_t *o) {
    uint8_t h[32];
    mbedtls_sha256_finish(&w->sha, h);
    if (memcmp(h, o->sha, 32) != 0 || esp_ota_write(w->h, o->raw, OTA_TAG_LEN) != ESP_OK) { ota_drop(w); return false; }
    mbedtls_sha256_free(&w->sha);
    w->open = false;
    return esp_ota_end(w->h) == ESP_OK && esp_ota_set_boot_partition(w->p) == ESP_OK;
}

// One ask, and its answer into rx (or, for OTA_INFO_OFF, into o). True when all of it came.
static bool ota_ask(uint32_t off, int ch, ota_rx_t *rx, ota_info_t *o, bool *none) {
    static uint8_t f[OTA_FRAME_MAX];
    static ota_frame_t d;                       // ota_task only
    sat_report_t r;
    next_seq(&r);
    xSemaphoreTake(key_lock, portMAX_DELAY);
    int n = ota_seal(f, OTA_ASK_V, my_mac, hub_mac, ch, boot_id, r.seq, off, 0, NULL, 0, aes_block, &key_ctx);
    xSemaphoreGive(key_lock);
    xQueueReset(ota_data_q);
    rx->ask = r.seq;
    rx->have = 0;
    esp_wifi_80211_tx(WIFI_IF_STA, f, n, true);
    uint32_t t0 = now_ms();
    while (now_ms() - t0 < 200) {               // the hub looks every 50 ms
        if (xQueueReceive(ota_data_q, &d, pdMS_TO_TICKS(20)) != pdTRUE) continue;
        ota_msg_t m;
        xSemaphoreTake(key_lock, portMAX_DELAY);
        bool ok = ota_open(d.f, d.len, OTA_DATA_V, my_mac, aes_block, &key_ctx, &m);
        xSemaphoreGive(key_lock);
        if (!ok || memcmp(m.from, hub_mac, 6) != 0) { n_badseal++; continue; }
        if (off != OTA_INFO_OFF) { if (ota_take(rx, &m)) return true; continue; }
        if (m.a != rx->ask || m.b != OTA_INFO_OFF) continue;
        const esp_partition_t *p = esp_ota_get_next_update_partition(NULL);
        *none = !(p && ota_parse_info(m.data, m.len, p->size, o));
        return !*none;
    }
    return false;
}

// The update itself. 1: done, restart; 0: nothing for us; -1: the hub didn't answer or it broke off
static int ota_get(ota_rx_t *rx) {
    static ota_info_t o, me;
    static ota_wr_t w;
    bool none = false, got = false;
    int ch = hubl.ch >= 1 && hubl.ch <= MAX_CH ? hubl.ch : cur_ch;
    for (int i = 0; i < 3 * (MAX_CH + 1) && !got && !none; i++) {   // where the hub was last, then every channel
        if (i >= 3) ch = i / 3;
        if (i % 3 == 0) esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
        got = ota_ask(OTA_INFO_OFF, ch, rx, &o, &none);
    }
    if (none) { printf("OTA,none\n"); return 0; }
    if (!got) { printf("OTA,no-hub\n"); return -1; }
    if (!ota_signed(&o)) { printf("OTA,refused,not-signed\n"); return 0; }
    if (ota_own(&me) && o.num <= me.num) { printf("OTA,newest,%s\n", me.ver); return 0; }
    printf("OTA,begin,%s,%" PRIu32 "\n", o.ver, o.size);
    if (!ota_begin(&w)) { printf("OTA,error,flash\n"); return 0; }
    rx->size = o.size;
    rx->got = 0;
    for (int miss = 0; rx->got < o.size;) {
        if (!ota_ask(rx->got, ch, rx, NULL, NULL)) {
            if (++miss >= 50) { ota_drop(&w); printf("OTA,lost,%" PRIu32 "\n", rx->got); return -1; }
            continue;
        }
        miss = 0;
        if (!ota_write(&w, rx->buf, rx->have)) { ota_drop(&w); printf("OTA,error,flash\n"); return 0; }
        rx->got += (uint32_t)rx->have;
    }
    if (!ota_finish(&w, &o)) { printf("OTA,refused,damaged\n"); return -1; }
    printf("OTA,done,%s\n", o.ver);
    return 1;
}

static void ota_task(void *arg) {
    ota_rx_t *rx = arg;
    for (;;) {
        while (!ota_until_ms) vTaskDelay(pdMS_TO_TICKS(100));
        ota_busy = true;
        vTaskDelay(pdMS_TO_TICKS(100));         // a report on its way finishes
        xSemaphoreTake(ch_lock, portMAX_DELAY); // nobody changes the channel meanwhile
        int r = ota_get(rx);
        if (r <= 0) esp_wifi_set_channel(cur_ch, WIFI_SECOND_CHAN_NONE);
        xSemaphoreGive(ch_lock);
        if (r > 0) {
            buzzer_play(&TUNE_READY);
            vTaskDelay(pdMS_TO_TICKS(600));
            esp_restart();
        }
        last_seen_ms = now_ms();
        ota_busy = false;
        if (r < 0 && (int32_t)(ota_until_ms - now_ms()) > 0) {   // again soon, sensing meanwhile
            vTaskDelay(pdMS_TO_TICKS(5000));
            if ((int32_t)(ota_until_ms - now_ms()) > 0) continue;
        }
        ota_until_ms = 0;
        printf("OTA,closed\n");
        buzzer_play(&TUNE_TICK);
    }
}

// The hub's trial of everything but the radio (USB only): its own image, checked and
// copied to the other slot, which starts on trial
static void ota_self_run(void) {
    static ota_info_t me;
    static ota_wr_t w;
    static uint8_t b[OTA_CHUNK];
    if (!ota_own(&me)) { printf("OTA,error,this-build-has-no-tag\n"); return; }
    if (!ota_signed(&me)) { printf("OTA,refused,not-signed\n"); return; }
    ota_info_t bad = me;
    bad.raw[12] ^= 1;                           // a changed number: the signature must not hold
    if (ota_signed(&bad)) { printf("OTA,error,took-a-forged-tag\n"); return; }
    const esp_partition_t *p = esp_ota_get_running_partition();
    if (!ota_begin(&w)) { printf("OTA,error,flash\n"); return; }
    for (uint32_t at = 0; at < me.size;) {
        int n = me.size - at < sizeof b ? (int)(me.size - at) : (int)sizeof b;
        if (esp_partition_read(p, at, b, (size_t)n) != ESP_OK || !ota_write(&w, b, n)) { ota_drop(&w); printf("OTA,error,flash\n"); return; }
        at += (uint32_t)n;
        if (at % (32 * OTA_CHUNK) == 0) vTaskDelay(1);
    }
    if (!ota_finish(&w, &me)) { printf("OTA,refused,damaged\n"); return; }
    printf("OTA,done,%s\n", me.ver);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(300));
    esp_restart();
}
static void ota_self_task(void *arg) {           // its own task: a signature needs more stack than ours has
    ota_self_run();
    vTaskDelete(NULL);
}
static void ota_self(void) {
    if (xTaskCreate(ota_self_task, "ota_self", 8192, NULL, 4, NULL) != pdPASS) printf("OTA,error,no-memory\n");
}
#endif

static void ota_window(void) {                  // three presses (control task)
#ifdef UPDATE_KEY
    static ota_rx_t *rx;
    if (!have_key || !have_hub || memcmp(hub_mac, my_mac, 6) == 0) {   // the hub itself updates over USB
        printf("OTA,error,no-hub-set\n");
        return;
    }
    if (!rx) {                                  // the first time: nothing is set aside for it until then
        rx = malloc(sizeof *rx);
        if (!ota_data_q) ota_data_q = xQueueCreate(OTA_BURST + 1, sizeof(ota_frame_t));
        if (!rx || !ota_data_q || xTaskCreate(ota_task, "ota", 8192, rx, 5, NULL) != pdPASS) {
            free(rx);
            rx = NULL;
            printf("OTA,error,no-memory\n");
            return;
        }
    }
    ota_until_ms = (now_ms() + OTA_WINDOW_MS) | 1;
    printf("OTA,open\n");
    buzzer_play(&TUNE_READY);
#else
    printf("OTA,off\n");                        // built without a key: USB only
#endif
}

// A new firmware on trial stays once it does its job: a board whose hub answers
// its reports, a hub (or a board on its own) that hears its PC. Else the old one returns.
static void ota_trial(void) {
    static int st = -1;                         // -1 not looked, 0 no trial
    if (st < 0) {
        esp_ota_img_states_t s;
        st = esp_ota_get_state_partition(esp_ota_get_running_partition(), &s) == ESP_OK && s == ESP_OTA_IMG_PENDING_VERIFY;
        const esp_partition_t *p = esp_ota_get_running_partition(), *bad = esp_ota_get_last_invalid_partition();
        printf("SLOT,%s,%s%s\n", p->label, st ? "trial" : "kept", bad ? ",undone" : "");
    }
    if (!st) return;
    uint32_t up = (uint32_t)(esp_timer_get_time() / 1000);
    bool sat = have_hub && memcmp(hub_mac, my_mac, 6) != 0;
    if (up > 30000 && (sat ? n_rep_ack >= 5 : usb_line)) {
        st = 0;
        printf("SLOT,%s\n", esp_ota_mark_app_valid_cancel_rollback() == ESP_OK ? "kept" : "error");
    } else if (up > OTA_TRIAL_MS) {
        printf("SLOT,undo\n");
        fflush(stdout);
        vTaskDelay(pdMS_TO_TICKS(200));
        esp_ota_mark_app_invalid_rollback_and_reboot();
        st = 0;                                 // no old one to go back to
    }
}

static void control_task(void *arg) {
    int printed = 0;
    bool need_scan = true;                 // find the AP immediately at boot
    uint32_t next_stats = now_ms() + STATS_MS;
    printf("ME,%02x:%02x:%02x:%02x:%02x:%02x\n", my_mac[0], my_mac[1], my_mac[2],
           my_mac[3], my_mac[4], my_mac[5]);
    print_build();
    print_network();
    print_aps();
    print_led();
    print_led_pres();
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(POLL_MS));
        poll_cmds();
        // SAT,<mac>,<rssi>,<seq>,<flags>,<k_short>,<k_long>,<acks>,<router rssi>,<links>,<up_s>,<router>,<ch>
        // Only reports sealed with our key, and never one heard before
        sat_rx_t sr;
        while (sat_q && xQueueReceive(sat_q, &sr, 0) == pdTRUE) {
            hello_t hh;
            sat_report_t rp;
            static rep_extra_t rx;
            if (!parse_hello(sr.f, sr.len, &hh)) continue;
            xSemaphoreTake(key_lock, portMAX_DELAY);
            int ki = peer_key_find(&pkeys, hh.mac);       // not one of ours: not read
            bool ok = ki >= 0 && hello_open(sr.f, sr.len, aes_block, &peer_ctx[ki], &rp, &rx);
            bool fresh = ok && replay_newer(hh.boot, hh.seq, pkeys.k[ki].boot, pkeys.k[ki].seq);
            if (fresh) {
                bool save = replay_save_due(pkeys.k[ki].boot, pkeys.k[ki].seq, hh.boot, hh.seq);
                pkeys.k[ki].boot = hh.boot;
                pkeys.k[ki].seq = hh.seq;
                if (save) pkeys_save();
            }
            xSemaphoreGive(key_lock);
            if (ki >= 0 && !ok) n_badseal++;
            if (ok && !fresh) n_replay++;
            if (!fresh) continue;
            printf("SAT," MACF ",%d,%" PRIu32 ",%u,%u,%u,%u,%d,%u,%" PRIu32 "," MACF ",%d\n", MACA(hh.mac),
                   sr.rssi, rp.seq, rp.flags, rp.k_short, rp.k_long, rp.acks, rp.rssi, rp.n_dev, rp.up_s,
                   MACA(hh.bssid), hh.ch);          // + its router and its own channel
            print_extra(hh.mac, &rx);
            sat_cmd_check(hh.mac, &rx);
        }
        sat_cmd_check(NULL, NULL);             // orders nobody confirmed: given up
        ord_rx_t orx;
        while (ord_q && xQueueReceive(ord_q, &orx, 0) == pdTRUE) order_take(&orx);
        ota_ask_t oa;
        while (ota_ask_q && xQueueReceive(ota_ask_q, &oa, 0) == pdTRUE) ota_answer(&oa);
        ota_trial();
        led_searching = !my_ssid[0] && !aps.n; // no network chosen yet: yellow
        out_update();

        for (int n = node_count(&nodes); printed < n; printed++) {
            const uint8_t *m = nodes.mac[printed];
            printf("LEARNED,%d,%02x:%02x:%02x:%02x:%02x:%02x\n", printed,
                   m[0], m[1], m[2], m[3], m[4], m[5]);
        }

#if CAL_BUTTON_GPIO >= 0
        static btn_t btn;                  // short press: recalibrate; held 5 s: reset settings
        int act = btn_ok ? btn_step(&btn, gpio_get_level(CAL_BUTTON_GPIO) == 0, POLL_MS) : BTN_NONE;
        if (act == BTN_SHORT) {
            cal_request = 1;
            buzzer_auto(&TUNE_TICK);
            printf("BUTTON,recalibrate\n");
            static ota_btn_t ob;           // three in a row: look for an update
            if (ota_press(&ob, now_ms())) ota_window();
        } else if (act == BTN_LONG) {
            settings_reset();
        }
#endif

        if (ota_busy) continue;            // the radio is the update's: no scans or channel changes
        uint32_t now = now_ms();
        if (deadline_passed(now, next_stats)) {
            next_stats = now + STATS_MS;
            // Re-sent so a capture started after boot still knows who's who
            printf("ME,%02x:%02x:%02x:%02x:%02x:%02x\n", my_mac[0], my_mac[1], my_mac[2],
                   my_mac[3], my_mac[4], my_mac[5]);
            for (int i = 0; i < printed; i++) {
                const uint8_t *m = nodes.mac[i];
                printf("LEARNED,%d,%02x:%02x:%02x:%02x:%02x:%02x\n", i,
                       m[0], m[1], m[2], m[3], m[4], m[5]);
            }
#if POKE_HZ > 0
            int best_ap = ap_best_rssi_x16(&nodes, node_ch, cur_ch, &gate);
            for (int i = 0; i < MAX_NODES; i++)
                if (node_active(&nodes, i)) {
                    int st = gate_state(&gate, i);
                    printf("GATE,%d,%d,%d,%d,%s\n", i, gate.rssi_x16[i] / 16, gate.yield[i],
                           gate.sent[i], st == GATE_OK && ap_is_far(&gate, i, best_ap)
                           ? "far" : gate_name(st));
                }
            policy_apply();
            print_poking();
#endif
            print_policy();
            print_build();
            print_devices();
            print_peers();
            print_peerkeys();                // then KEY, which closes the list for the PC
            print_hub();
            print_key();
            if (n_badseal || n_replay)
                printf("SEAL,%" PRIu32 ",%" PRIu32 "\n", n_badseal, n_replay);
            print_network();
            print_aps();
            print_led();
            print_led_pres();
            print_sound();                   // so the PC sees a change it missed (e.g. a restart)
            print_out();
            if (sens_x100) print_sens();
            {   // the same counters per second, for our reports (the hub prints them as SATS)
                static uint32_t last[6], last_ms;
                uint32_t cur[6] = { n_poke, n_ack, n_drop, n_qfull, n_apcap, n_tx_err };
                uint32_t dt = now - last_ms;
                if (last_ms && dt > 0) {
                    uint16_t r[6];
                    for (int i = 0; i < 6; i++) {
                        uint32_t v = (uint32_t)((uint64_t)(cur[i] - last[i]) * 1000u / dt);
                        r[i] = (uint16_t)(v > 65535 ? 65535 : v);
                    }
                    taskENTER_CRITICAL(&seen_mux);
                    my_stats = (rep_stats_t){ r[0], r[1], r[2], r[3], r[4], r[5], (uint16_t)peer_hz };
                    my_stats_ok = true;
                    taskEXIT_CRITICAL(&seen_mux);
                }
                memcpy(last, cur, sizeof last);
                last_ms = now;
            }
            printf("STATS,%" PRId64 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32
                   ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "\n", esp_timer_get_time(), n_poke,
                   n_tx_err, n_ack, n_ap, n_drop, n_qfull, n_reply, n_lost, n_apcap);
        }

        int pending = csa_ch;
        if (pending && deadline_passed(now, csa_at_ms)) {        // announced hop
            csa_ch = 0;
            set_ch(pending);
            last_seen_ms = now_ms();
            printf("CHANNEL,%" PRId64 ",%d,csa\n", esp_timer_get_time(), pending);
            continue;
        }

        if (scan_request) {
            scan_request = 0;
            net_scan();
            continue;
        }
        if (!my_ssid[0] && !aps.n) continue;   // nothing to look for until USE or APS

        now = now_ms();                    // the prints above can block
        if (need_scan || older_than(now, last_seen_ms, LOST_MS)) {  // silent hop
            need_scan = false;
            led_searching = true;
            int ch = sweep();
            printf("CHANNEL,%" PRId64 ",%d,%s\n", esp_timer_get_time(),
                   ch, ch ? "scan" : "lost");
            static bool lost;                  // sound once per loss, not every sweep
            if (!ch && !lost) buzzer_auto(&TUNE_LOST);
            if (ch && lost) buzzer_auto(&TUNE_FOUND);
            lost = !ch;
        }
    }
}

static void print_calib(const motion_det_t *d, int64_t ts) {
    float f = d->floor;
    printf("CALIB,%" PRId64 ",%s,%s,%d,%d,%d\n", ts, md_phase_name(d->phase),
           md_why_name(d->why), (int)(f * 1e6f), (int)(d->c.on_short * f * 1e6f),
           (int)(d->c.on_long * f * 1e6f));
}

// Prints every packet and runs the on-device motion detector
static void print_task(void *arg) {
    static char line[1024];
    static motion_det_t det;                 // ~48 KB: keep it off the stack
    md_cfg_t cfg;
    md_cfg_default(&cfg);
#ifdef MD_ON_SHORT
    cfg.on_short = MD_ON_SHORT;
    cfg.off_short = MD_ON_SHORT * (2.0f / 2.8f);
#endif
#ifdef MD_ON_LONG
    cfg.on_long = MD_ON_LONG;
    cfg.off_long = MD_ON_LONG * (1.2f / 1.4f);
#endif
    md_init(&det, &cfg, esp_timer_get_time());
    const float off_ratio = cfg.off_long / cfg.on_long;
    int sens_cur = sens_build_x100 = sens_x100 = (int)lroundf(cfg.on_long * 100);
    if (saved_sens) sens_x100 = saved_sens;  // applied below like a SENS from the PC
    print_sens();
    uint32_t epoch = ch_epoch;
    int64_t next_calib = 0;
    int64_t beep_at = -1;                    // when to beep for the current motion, -1 = no
    bool beeped = false;                     // this motion got its beep: sound its end too
    int64_t last_beep = INT64_MIN / 2;       // when the last motion beep played
    int64_t next_whoop = -1;                 // alarm mode: next whoop, -1 = alarm off
    bool ext_was = false, ext_beeped = false;  // EXT: a device link's motion, from the PC
    // Link watch: a weak link is noisy and looks like motion, so no beeps then
    int64_t link_from = 0;
    int link_acks = 0, link_rssi_sum = 0;
    int link_rate = 0, link_rssi_now = -127;     // the last 5 s, for our hellos
    bool link_weak = false;
    csi_pkt_t p;
    for (;;) {
        if (!xQueueReceive(q, &p, portMAX_DELAY)) continue;
        if (sens_x100 != sens_cur) {             // SENS from the PC
            sens_cur = sens_x100;
            det.c.on_long = sens_cur / 100.0f;
            det.c.off_long = det.c.on_long * off_ratio;
        }
        if (epoch != ch_epoch) {                 // channel changed: new baselines
            epoch = ch_epoch;
            md_reset(&det, esp_timer_get_time());
        }
        if (cal_request) {
            cal_request = 0;
            md_recalibrate(&det, p.ts, (int64_t)CAL_DELAY_S * 1000000, MD_WHY_BUTTON);
        }
        int n = format_csi_line(line, sizeof line, &p);
        if (n > 0) put_line(line, n);

        if (p.kind == 1 && p.src < MAX_APS) { link_acks++; link_rssi_sum += p.rssi; }
        if (p.ts - link_from >= 5000000) {   // every 5 s
            int rate = (int)((int64_t)link_acks * 1000000 / (p.ts - link_from));
            int rssi = link_acks ? link_rssi_sum / link_acks : -127;
            bool weak = link_from > 0 && (rate < LINK_MIN_ACKS || rssi < LINK_MIN_RSSI);
            link_rate = rate;
            link_rssi_now = rssi;
            if (weak != link_weak)
                printf("LINK,%" PRId64 ",%s,%d,%d\n", p.ts, weak ? "weak" : "ok", rate, rssi);
            link_weak = weak;
            link_from = p.ts;
            link_acks = link_rssi_sum = 0;
        }
        md_update(&det, p.src, p.kind, p.ts, p.rssi, p.buf, p.len);
        if (p.src == 0 && p.kind == 1) {     // the learned model on the router link: every second
            static ml_state_t mls;
            static ml_quiet_t mlq;
            static ml_vote_t mlv;
            static bool mls_ready;
            if (!mls_ready) { ml_init(&mls); mls_ready = true; }
            float af[N_SC];
            if (lltf_amplitudes(p.buf, p.len, af) && ml_feed(&mls, p.ts, af, p.rssi)) {
                ml_quiet_add(&mlq, mls.f);
                float pr[3];
                float pm = ml_forward(&ml_models[ml_cur], mls.f, &mlq, pr);
                ml_vote(&mlv, pm > 0.5f);
                taskENTER_CRITICAL(&seen_mux);
                my_ml.has_ml = true;
                my_ml.ml_motion = mlv.motion;
                for (int k = 0; k < 3; k++) my_ml.ml_p[k] = (uint8_t)(pr[k] * 255.0f + 0.5f);
                for (int k = 0; k < 8; k++) {
                    float v = mls.f[k] * 1000.0f;
                    my_ml.ml_f[k] = (int16_t)(v > 32767 ? 32767 : v < -32767 ? -32767 : v);
                }
                taskEXIT_CRITICAL(&seen_mux);
                // ML,<board>,<moving 0/1>,<p empty>,<p still>,<p moving> (%), then its 8 features
                printf("ML," MACF ",%d,%d,%d,%d\n", MACA(my_mac), mlv.motion,
                       (int)(pr[0] * 100 + 0.5f), (int)(pr[1] * 100 + 0.5f), (int)(pr[2] * 100 + 0.5f));
                printf("FEAT," MACF ",%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f\n", MACA(my_mac), mls.f[0], mls.f[1],
                       mls.f[2], mls.f[3], mls.f[4], mls.f[5], mls.f[6], mls.f[7]);
            }
        }
        if (p.src == 0 && p.kind == 1) {     // breathing on the router link: every 2 s
            static br_state_t br;
            static bool br_ready;
            if (!br_ready) { br_init(&br); br_ready = true; }
            float am[N_SC];
            if (lltf_amplitudes(p.buf, p.len, am) && br_feed(&br, p.ts, am)) {
                float pr = br.prom > 255.0f ? 255.0f : br.prom;
                live_breath_t lb = led_breath;       // only this task writes it
                uint32_t lnow = clock_ms();
                if (lb.rate > 0 && lnow - lb.heard_ms > LIVE_HOLD_MS) lb.rate = 0;   // ended: only a clear one starts it again
                live_heard(&lb, br.level == BR_CLEAR, br.level == BR_POSSIBLE, br.rate, lnow);
                taskENTER_CRITICAL(&breath_mux);
                led_breath = lb;
                taskEXIT_CRITICAL(&breath_mux);
                taskENTER_CRITICAL(&seen_mux);
                my_breath.has_breath = true;
                my_breath.br_level = (uint8_t)br.level;
                my_breath.br_rate2 = (uint8_t)(br.rate * 2.0f);
                my_breath.br_prom = (uint8_t)pr;
                my_breath.br_agree = (uint8_t)(br.agree * 100.0f);
                taskEXIT_CRITICAL(&seen_mux);
                // BREATH,<board>,<none|possible|clear>,<rate /min>,<prominence>,<agree %>
                printf("BREATH," MACF ",%s,%.1f,%.0f,%d\n", MACA(my_mac),
                       br.level == BR_CLEAR ? "clear" : br.level == BR_POSSIBLE ? "possible" : "none",
                       br.rate, br.prom, (int)(br.agree * 100.0f));
            }
        }
        int change = md_eval(&det, p.ts);
        {                                    // LED inputs: strength, faint blips
            float ms, ml, f = det.floor;
            md_max_scores(&det, p.ts, &ms, &ml);
            if (f > 0) {
                float k = ms / (det.c.on_short * f), kl = ml / (det.c.on_long * f);
                led_quick = k > 25 ? 250 : (uint8_t)(k * 10.0f);
                k = (kl > k ? kl : k) * 10.0f;
                led_strength = k > 255 ? 255 : k < 0 ? 0 : (uint8_t)k;
                if (!det.motion && ms > det.c.on_short * f) led_blip_ms = clock_ms() | 1;
            }
        }
        static int64_t next_links;           // our links' scores for the report, 4 times a second
        if (p.ts >= next_links) {
            next_links = p.ts + 250000;
            rep_extra_t lx = {0};
            int64_t stale = (int64_t)(det.c.stale_s * 1e6f);
            for (int node = 0; node < MAX_NODES && lx.n_links < REP_LINKS_MAX; node++) {
                if (!node_active(&nodes, node)) continue;
                const md_stream_t *ack = &det.s[md_slot(node, CSI_KIND_ACK)], *own = node < MAX_APS ? &det.s[md_slot(node, CSI_KIND_AP)] : ack;
                const md_stream_t *st = md_live(ack, p.ts, stale) && ack->score_s >= 0 ? ack
                                      : md_live(own, p.ts, stale) && own->score_s >= 0 ? own : NULL;
                if (!st) continue;
                rep_link_t *e = &lx.link[lx.n_links++];
                memcpy(e->mac, nodes.mac[node], 6);
                e->flags = (uint8_t)((st == ack ? RL_ACK : 0) | (node < MAX_APS ? RL_AP : RL_DEVICE));
                e->ks = rep_k20(st->score_s, det.floor);
                e->kl = rep_k20(st->score_l, det.floor);
            }
            taskENTER_CRITICAL(&seen_mux);
            my_links = lx;
            taskEXIT_CRITICAL(&seen_mux);
        }
        {                                    // what our hellos say about us
            float ms, ml, f = det.floor;
            md_max_scores(&det, p.ts, &ms, &ml);
            int nd = 0;
            for (int k = 0; k < MAX_DEVS; k++) nd += node_active(&nodes, DEV_NODE(k));
            taskENTER_CRITICAL(&seen_mux);
            my_rep.flags = (uint8_t)((det.motion ? REP_MOTION : 0) |
                                     (det.phase > MD_CAL_COLLECT ? REP_CALIBRATED : 0) |
                                     (link_weak ? REP_WEAK : 0));
            my_rep.k_short = rep_k(ms, det.c.on_short * f);
            my_rep.k_long = rep_k(ml, det.c.on_long * f);
            my_rep.acks = (uint8_t)(link_rate > 255 ? 255 : link_rate);
            my_rep.rssi = (int8_t)(link_rssi_now < -127 ? -127 : link_rssi_now);
            my_rep.n_dev = (uint8_t)nd;
            taskEXIT_CRITICAL(&seen_mux);
        }
        bool cal = det.phase <= MD_CAL_COLLECT;  // no quiet level yet
        if (led_cal && !cal) buzzer_auto(&TUNE_READY);   // calibrated: watching now
        led_cal = cal;
        led_motion = det.motion;
        if (md_take_cal_event(&det) || p.ts >= next_calib) {
            next_calib = p.ts + CALIB_EVERY_US;
            print_calib(&det, p.ts);
        }
        if (change) {
            float ms, ml;
            md_max_scores(&det, p.ts, &ms, &ml);
            printf("STATE,%" PRId64 ",%s,%d,%d\n", p.ts, change > 0 ? "motion" : "still",
                   (int)(ms * 1000), (int)(ml * 1000));
            beep_at = change > 0 ? p.ts + (int64_t)BEEP_AFTER_MS * 1000 : -1;
            if (change < 0 && beeped && snd_mode != SND_OFF) {
                tune_t t = tune_motion(false);
                buzzer_play(&t);
            }
            if (change < 0) led_ended_ms = clock_ms() | 1;
            beeped = false;
        }
        if (beep_at >= 0 && p.ts >= beep_at) {  // lasted long enough: not a brief blip
            beep_at = -1;
            if (snd_mode == SND_ALARM && det.motion && !link_weak) {
                next_whoop = p.ts;           // sounds until motion ends
                beeped = true;
            } else if (snd_mode == SND_BEEP && det.motion && !link_weak &&
                       p.ts - last_beep >= (int64_t)BEEP_GAP_MS * 1000) {
                tune_t t = tune_motion(true);
                buzzer_play(&t);
                beeped = true;
                last_beep = p.ts;
            }
        }
        // A device link the PC watches sees motion: the same sounds, while the
        // board's own verdict is still (its own motion has its own sounds above)
        bool ext = ext_on();
        if (ext != ext_was) {
            printf("EXT,%d\n", ext ? 1 : 0);
            if (!ext) led_ended_ms = clock_ms() | 1;
            if (ext && !det.motion) {
                if (snd_mode == SND_ALARM) {
                    if (next_whoop < 0) next_whoop = p.ts;
                    ext_beeped = true;
                } else if (snd_mode == SND_BEEP && p.ts - last_beep >= (int64_t)BEEP_GAP_MS * 1000) {
                    tune_t t = tune_motion(true);
                    buzzer_play(&t);
                    ext_beeped = true;
                    last_beep = p.ts;
                }
            } else if (!ext && ext_beeped && !det.motion && snd_mode == SND_BEEP) {
                tune_t t = tune_motion(false);
                buzzer_play(&t);
            }
            if (!ext) ext_beeped = false;
            ext_was = ext;
        }
        bool alarm_on = (det.motion && !link_weak) || (ext && ext_beeped);
        if (next_whoop >= 0) {
            if (!alarm_on || snd_mode != SND_ALARM) {
                next_whoop = -1;             // motion over, link went bad or mode changed: stop
                if (det.motion || ext) buzzer_stop();
            } else if (p.ts >= next_whoop) {
                tune_t t = tune_siren();
                buzzer_play(&t);
                next_whoop = p.ts + SIREN_EVERY_US;
            }
        }
    }
}

void app_main(void) {
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    usb_init();
    build_load();
    ssid_load();
    led_load();
    led_pres_load();
    out_load();
    out_init();                              // never fatal; inactive until out_update
    snd_saved_t sv;                          // the buzzer as last set (saved), else the build's
    if (nvs_take("snd", &sv, sizeof sv) && sv.mode >= 0 && sv.mode <= SND_ALARM && sv.vol >= 1 &&
        sv.vol <= SOUND_VOL_MAX && sv.hz >= 100) {
        snd_mode = sv.mode; snd_vol = sv.vol; snd_hz = sv.hz;
    }
    int16_t ss;
    if (nvs_take("sens", &ss, sizeof ss) && ss >= SENS_MIN && ss <= SENS_MAX) saved_sens = ss;
    int16_t dh;
    if (nvs_take("devhz", &dh, sizeof dh) && dh >= DEVHZ_MIN && dh <= DEVHZ_MAX) devhz_saved = dh;
    uint8_t pol;
    if (nvs_take("pol", &pol, sizeof pol) && pol <= (POL_DEVICES | POL_BOARDS)) policy = pol;
    int16_t ph;
    if (nvs_take("peerhz", &ph, sizeof ph) && ph >= PEERHZ_MIN && ph <= PEERHZ_MAX) peer_hz = ph;

    key_lock = xSemaphoreCreateMutex();
    configASSERT(key_lock);
    mbedtls_aes_init(&key_ctx);
    for (int i = 0; i < MAX_PEERS; i++) mbedtls_aes_init(&peer_ctx[i]);
    if (!nvs_take("boot", &boot_id, sizeof boot_id)) boot_id = 0;
    boot_id++;                               // every start: a new nonce space, newer than any recording
    nvs_put("boot", &boot_id, sizeof boot_id);
    pkeys_load();
    ch_lock = xSemaphoreCreateMutex();
    configASSERT(ch_lock);
    have_hub = nvs_take("hub", hub_mac, 6);
    have_ord = nvs_take("ordmk", ord_mk, sizeof ord_mk);
    ml_model_default(&ml_models[0]);
    if (nvs_take("mlw", &ml_load, sizeof ml_load) && ml_model_ok(&ml_load)) { ml_models[0] = ml_load; ml_from_pc = true; }
    ml_cur = 0;
    int32_t hch;
    if (nvs_take("hubch", &hch, sizeof hch)) hubl.ch = hch;
    uint8_t k[16];
    if (nvs_take("key", k, sizeof k)) key_apply(k);
    memset(k, 0, sizeof k);
    gate_init(&gate);
    gate.keep_far = aps.n > 0;             // chosen one by one: never skipped as "far"
    devs_load();                           // the devices it poked before (saved)
    policy_apply();                        // ...only what the poke policy allows
    buzzer_init();                           // never fatal
    buzzer_play(&TUNE_HELLO);                // power-on chirp: shows the wiring works
    print_sound();
    led_init();                              // never fatal
    led_hello();
#if CAL_BUTTON_GPIO >= 0
    gpio_config_t btn = { .pin_bit_mask = 1ULL << CAL_BUTTON_GPIO, .mode = GPIO_MODE_INPUT,
                          .pull_up_en = GPIO_PULLUP_ENABLE };
    btn_ok = gpio_config(&btn) == ESP_OK;
    printf(btn_ok ? "BUTTON,gpio%d\n" : "BUTTON,error,gpio%d\n", CAL_BUTTON_GPIO);
#endif

    // Queues + printers must exist before CSI is enabled
    q = xQueueCreate(64, sizeof(csi_pkt_t));         // 64 x ~150 B: deeper, less RAM than 32 x 400
    configASSERT(q);
    sat_q = xQueueCreate(16, sizeof(sat_rx_t));      // NULL: no SAT lines, sensing goes on
    ord_q = xQueueCreate(2, sizeof(ord_rx_t));       // NULL: no orders taken, sensing goes on
    ord_tx_q = xQueueCreate(8, sizeof(int));
    ota_ask_q = xQueueCreate(4, sizeof(ota_ask_t));  // NULL: no updates handed out
    xTaskCreate(print_task, "csi_print", 4608, NULL, 5, NULL);
#if CSI_PROBE
    probe_q = xQueueCreate(64, sizeof(probe_rec_t));
    configASSERT(probe_q);
    xTaskCreate(probe_task, "csi_probe", 3072, NULL, 4, NULL);
#endif

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    // Station mode (never connects): needed to transmit the poke frames
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, my_mac));
    poke_ta(my_mac, REPORT_NODE, rep_ta);
    poke_tas_init(&my_tas, my_mac);          // before CSI starts: the callback reads it
    // 6 Mbps OFDM, so the AP's ACK is OFDM too (1 Mbps 11b ACKs have no CSI)
    ESP_ERROR_CHECK(esp_wifi_config_80211_tx_rate(WIFI_IF_STA, WIFI_PHY_RATE_6M));

    wifi_promiscuous_filter_t filt = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_DATA |
                       WIFI_PROMIS_FILTER_MASK_CTRL
    };
    wifi_promiscuous_filter_t ctrl = { .filter_mask = WIFI_PROMIS_CTRL_FILTER_MASK_ACK | WIFI_PROMIS_CTRL_FILTER_MASK_RTS |
                       WIFI_PROMIS_CTRL_FILTER_MASK_BA | WIFI_PROMIS_CTRL_FILTER_MASK_BAR | WIFI_PROMIS_CTRL_FILTER_MASK_PSPOLL };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filt));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_ctrl_filter(&ctrl));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(promisc_cb));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    set_ch(1);

    wifi_csi_config_t csi = {
        .lltf_en = true, .htltf_en = true, .stbc_htltf2_en = true,
        .ltf_merge_en = true, .channel_filter_en = false,
        .manu_scale = false, .shift = 0,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    if (led_ok) xTaskCreate(led_task, "led", 2560, NULL, 3, NULL);
    xTaskCreatePinnedToCore(control_task, "ch_ctrl", 4608, NULL, 6, NULL, WIFI_CORE);
    if (ord_tx_q) xTaskCreatePinnedToCore(ord_tx_task, "ord_tx", 2048, NULL, 7, NULL, WIFI_CORE);
#if POKE_HZ > 0
    xTaskCreatePinnedToCore(poke_task, "poke", 3584, NULL, 5, NULL, WIFI_CORE);
#endif
}
