/*
 * Added to Nordic's radio_test sample for Backscatter Bench (not part of the SDK).
 *
 * Auto-cycle: at power-up the emitter starts a carrier on/off cycle on its
 * own, so it needs only a power cable. On/off times, total run time, channel,
 * power and whether to start at power-up are saved in a 2 KB flash page and
 * survive power cycles. The cycle stops for good after its total time so a
 * forgotten board does not radiate indefinitely.
 *
 * Reference advertiser: transmits genuine BLE ADV_NONCONN_IND packets on
 * advertising channel 37 (2402 MHz): BLE access address, CRC-24 and data
 * whitening done by the radio. A known-good packet for checking a phone, a
 * sniffer or the scanner's packet detector before the backscatter tag works.
 * It drives the radio directly, only while radio_test is idle (after cancel
 * radio_test leaves interrupts, shortcuts, timer and PPI all off).
 *
 * Idle beacon: whenever nothing else is using the radio, the emitter
 * advertises "BENCH-EMIT-xxxx" (last 4 hex digits of its device ID) once a
 * second at 0 dBm on channels 37, 38 and 39, so it shows up by name in
 * scanners and phones. It pauses while the carrier, a radio test, the
 * schedule or the reference advertiser is active; `beacon off` disables it
 * (saved).
 *
 * LEDs (forwarded from the app core): LED1 = carrier on, LED2 = auto-cycle
 * running, LED3 = reference advertiser running, LED4 = heartbeat.
 *
 * Shell:
 *   info | bench_status | auto_cfg
 *   auto_set <on_s> <off_s> <total_min> <channel> <dBm> [at_boot 0|1]
 *   auto_start | auto_off
 *   ref_adv <seconds> [interval_ms=100] [dBm=0] [name=BENCH-REF] | ref_adv stop
 *   beacon on | off | status
 */

#include <stdlib.h>
#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/shell/shell.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/flash.h>
#include <zephyr/storage/flash_map.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/crc.h>
#include <hal/nrf_radio.h>
#if defined(NRF_VREQCTRL)
#include <hal/nrf_vreqctrl.h>
#endif
#include "radio_test.h"

#define FW_VERSION "1.3.0"
#define START_DELAY_MS 2000   /* let radio_test_init and the clock settle */

/* ---- saved configuration ------------------------------------------------ */

#define CFG_MAGIC 0xB5E10001UL

struct cfg {
	uint32_t magic;
	uint16_t on_s, off_s, total_min;
	uint8_t channel;        /* MHz above 2400 */
	int8_t dbm;
	uint8_t at_boot;
	uint8_t beacon_off;     /* 0 = idle beacon on (also what older settings read as) */
	uint8_t pad[2];
	uint32_t crc;
};
BUILD_ASSERT(sizeof(struct cfg) % 4 == 0, "flash writes are word-sized");

static const struct cfg cfg_default = {
	.magic = CFG_MAGIC, .on_s = 10, .off_s = 10, .total_min = 30,
	.channel = 10, .dbm = 3, .at_boot = 0,
};
static struct cfg cfg;

#define CFG_DEV    FIXED_PARTITION_DEVICE(cfg_partition)
#define CFG_OFFSET FIXED_PARTITION_OFFSET(cfg_partition)
#define CFG_SIZE   FIXED_PARTITION_SIZE(cfg_partition)

static uint32_t cfg_crc(const struct cfg *c)
{
	return crc32_ieee((const uint8_t *)c, offsetof(struct cfg, crc));
}

static bool cfg_load(void)
{
	struct cfg c;

	if (flash_read(CFG_DEV, CFG_OFFSET, &c, sizeof(c)) == 0 &&
	    c.magic == CFG_MAGIC && c.crc == cfg_crc(&c)) {
		cfg = c;
		return true;
	}
	cfg = cfg_default;
	return false;
}

static int cfg_save(void)
{
	cfg.magic = CFG_MAGIC;
	cfg.crc = cfg_crc(&cfg);
	int err = flash_erase(CFG_DEV, CFG_OFFSET, CFG_SIZE);

	return err ? err : flash_write(CFG_DEV, CFG_OFFSET, &cfg, sizeof(cfg));
}

/* Output powers, per SoC. "carrier" = what radio_test's output_power accepts
 * (+3 on the nRF5340 uses the high-voltage mode); "radio" = values the
 * TXPOWER register takes directly, used by the reference advertiser.
 * radio_test's -30 dBm is left out on the nRF5340: that enumerator is
 * deprecated and really gives -40 dBm (confirmed on the bench).
 */
#if defined(CONFIG_SOC_SERIES_NRF53X) || defined(CONFIG_SOC_SERIES_NRF53)
static const int8_t carrier_dbm[] = { 3, 2, 1, 0, -1, -2, -3, -4, -5, -6, -7, -8, -12, -16, -20, -40 };
static const int8_t radio_dbm[] = { 0, -1, -2, -3, -4, -5, -6, -7, -8, -12, -16, -20, -40 };
#define FICR_ID(i) (NRF_FICR_NS->INFO.DEVICEID[i])
#else
static const int8_t carrier_dbm[] = { 8, 7, 6, 5, 4, 3, 2, 0, -4, -8, -12, -16, -20, -40 };
static const int8_t radio_dbm[] = { 8, 7, 6, 5, 4, 3, 2, 0, -4, -8, -12, -16, -20, -40 };
#define FICR_ID(i) (NRF_FICR->DEVICEID[i])
#endif

static bool in_list(const int8_t *l, size_t n, int d)
{
	for (size_t i = 0; i < n; i++) {
		if (l[i] == d) {
			return true;
		}
	}
	return false;
}

static bool carrier_dbm_ok(int d)
{
	return in_list(carrier_dbm, ARRAY_SIZE(carrier_dbm), d);
}

static bool radio_dbm_ok(int d)
{
	return in_list(radio_dbm, ARRAY_SIZE(radio_dbm), d);
}

static void print_list(const struct shell *sh, const char *key, const int8_t *l, size_t n)
{
	shell_fprintf(sh, SHELL_NORMAL, " %s=", key);
	for (size_t i = 0; i < n; i++) {
		shell_fprintf(sh, SHELL_NORMAL, i ? ",%d" : "%d", l[i]);
	}
}

/* ---- LEDs --------------------------------------------------------------- */

enum { LED_CARRIER, LED_AUTO, LED_REF, LED_BEAT };
static const struct gpio_dt_spec leds[] = {
	GPIO_DT_SPEC_GET(DT_ALIAS(led0), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led1), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led2), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led3), gpios),
};

/* ---- shared state ------------------------------------------------------- */

static K_MUTEX_DEFINE(mode_lock);       /* serialises auto / ref / manual handover */
static atomic_t auto_running, auto_phase_on, ref_running, boot_cancelled;
static int64_t auto_end_ms, ref_end_ms;
static uint32_t ref_sent;
static K_SEM_DEFINE(auto_go, 0, 1);
static K_SEM_DEFINE(auto_stop, 0, 1);
static K_SEM_DEFINE(ref_go, 0, 1);
static K_SEM_DEFINE(ref_stop, 0, 1);
static K_SEM_DEFINE(auto_idle, 1, 1);   /* taken while a cycle runs */
static K_SEM_DEFINE(ref_idle, 1, 1);

static struct radio_test_config carrier;

static void carrier_off(void)
{
	radio_test_cancel(UNMODULATED_TX);
}

/* Stop requests wait at most STOP_WAIT for the worker to finish, so a stuck
 * worker shows up as an error message instead of a dead shell.
 */
#define STOP_WAIT K_SECONDS(3)

static int auto_request_stop(void)
{
	int err = 0;

	if (atomic_get(&auto_running)) {
		k_sem_give(&auto_stop);
		err = k_sem_take(&auto_idle, STOP_WAIT);
		if (!err) {
			k_sem_give(&auto_idle);
		} else {
			printk("auto-cycle: did not stop within 3 s\n");
		}
	}
	carrier_off();
	return err;
}

static int ref_request_stop(void)
{
	int err = 0;

	if (atomic_get(&ref_running)) {
		k_sem_give(&ref_stop);
		err = k_sem_take(&ref_idle, STOP_WAIT);
		if (!err) {
			k_sem_give(&ref_idle);
		} else {
			printk("ref_adv: did not stop within 3 s\n");
		}
	}
	return err;
}

/* ---- auto-cycle --------------------------------------------------------- */

static void auto_thread(void)
{
	k_sleep(K_MSEC(START_DELAY_MS));
	if (cfg.at_boot && !atomic_get(&boot_cancelled)) {
		printk("auto-cycle: starting at power-up (saved setting)\n");
		k_sem_give(&auto_go);
	}

	for (;;) {
		/* k_sem_reset() on auto_go (from auto_off / ref_adv) releases this
		 * wait with -EAGAIN: that is a cancel, not a start.
		 */
		if (k_sem_take(&auto_go, K_FOREVER) != 0) {
			continue;
		}
		k_sem_take(&auto_idle, K_FOREVER);
		k_sem_reset(&auto_stop);
		printk("auto-cycle: start (uptime %ld s)\n", (long)(k_uptime_get() / 1000));
		atomic_set(&auto_running, 1);

		struct cfg c = cfg;
		const int64_t end = k_uptime_get() + (int64_t)c.total_min * 60000;

		auto_end_ms = end;
		carrier.type = UNMODULATED_TX;
		carrier.mode = NRF_RADIO_MODE_BLE_1MBIT;
		carrier.params.unmodulated_tx.txpower = c.dbm;
		carrier.params.unmodulated_tx.channel = c.channel;
		printk("auto-cycle: %d MHz, %d dBm, %u s on / %u s off for %u min\n",
		       2400 + c.channel, c.dbm, c.on_s, c.off_s, c.total_min);

		while (k_uptime_get() < end) {
			radio_test_start(&carrier);
			atomic_set(&auto_phase_on, 1);
			if (k_sem_take(&auto_stop, K_SECONDS(c.on_s)) == 0) {
				break;
			}
			carrier_off();
			atomic_set(&auto_phase_on, 0);
			if (c.off_s && k_sem_take(&auto_stop, K_SECONDS(c.off_s)) == 0) {
				break;
			}
		}
		carrier_off();
		atomic_set(&auto_phase_on, 0);
		atomic_set(&auto_running, 0);
		k_sem_give(&auto_idle);
		printk("auto-cycle: finished, carrier off\n");
	}
}

K_THREAD_DEFINE(auto_tid, 3072, auto_thread, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

/* ---- reference advertiser ----------------------------------------------- */

#define ADV_CH37_MHZ   2402
#define ADV_CH37_INDEX 37
#define ADV_AA         0x8E89BED6UL
#define NAME_MAX_LEN   26        /* 31-byte AdvData: 3 (flags) + 2 + name */

static uint8_t adv_pdu[2 + 37];   /* S0 (header), LENGTH, payload */
static int8_t ref_dbm;
static uint32_t ref_interval_ms, ref_seconds;
static char ref_name[NAME_MAX_LEN + 1] = "BENCH-REF";

/* ADV_NONCONN_IND with flags and a complete local name, into pdu. */
static void adv_build(uint8_t *pdu, const char *name)
{
	uint32_t id0 = FICR_ID(0), id1 = FICR_ID(1);
	uint8_t *p = &pdu[2];
	size_t nl = strlen(name);

	pdu[0] = 0x02 | 0x40;             /* ADV_NONCONN_IND, TxAdd = random */
	/* AdvA: random static address from the device ID, two top bits set */
	p[0] = id0; p[1] = id0 >> 8; p[2] = id0 >> 16; p[3] = id0 >> 24;
	p[4] = id1; p[5] = ((id1 >> 8) & 0x3F) | 0xC0;
	p += 6;
	*p++ = 2; *p++ = 0x01; *p++ = 0x04;            /* flags: BR/EDR not supported */
	*p++ = nl + 1; *p++ = 0x09;                    /* complete local name */
	memcpy(p, name, nl);
	p += nl;
	pdu[1] = p - &pdu[2];
}

static void ref_build(void)
{
	adv_build(adv_pdu, ref_name);
}

static const uint16_t adv_mhz[3] = { 2402, 2426, 2480 };   /* channels 37, 38, 39 */

static void adv_radio_setup(const uint8_t *pdu, int8_t dbm, uint8_t adv_ch)
{
	nrf_radio_packet_conf_t pc = {
		.lflen = 8, .s0len = 1, .s1len = 0,
		.plen = NRF_RADIO_PREAMBLE_LENGTH_8BIT,
		.maxlen = 37, .statlen = 0, .balen = 3,
		.big_endian = false, .whiteen = true,
	};

	nrf_radio_int_disable(NRF_RADIO, ~0);
	nrf_radio_mode_set(NRF_RADIO, NRF_RADIO_MODE_BLE_1MBIT);
	nrf_radio_packet_configure(NRF_RADIO, &pc);
	nrf_radio_base0_set(NRF_RADIO, (ADV_AA << 8) & 0xFFFFFF00UL);
	nrf_radio_prefix0_set(NRF_RADIO, (ADV_AA >> 24) & 0xFF);
	nrf_radio_txaddress_set(NRF_RADIO, 0);
	nrf_radio_crc_configure(NRF_RADIO, 3, NRF_RADIO_CRC_ADDR_SKIP, 0x00065B);
	nrf_radio_crcinit_set(NRF_RADIO, 0x555555);
	nrf_radio_datawhiteiv_set(NRF_RADIO, adv_ch);
	nrf_radio_frequency_set(NRF_RADIO, adv_mhz[adv_ch - 37]);
#if defined(NRF_VREQCTRL)
	nrf_vreqctrl_radio_high_voltage_set(NRF_VREQCTRL, false);
#endif
	nrf_radio_txpower_set(NRF_RADIO, (nrf_radio_txpower_t)dbm);
	nrf_radio_packetptr_set(NRF_RADIO, (uint8_t *)pdu);
	nrf_radio_shorts_set(NRF_RADIO, NRF_RADIO_SHORT_READY_START_MASK |
					NRF_RADIO_SHORT_END_DISABLE_MASK);
}

/* Wait for an event for at most `us` microseconds. */
static bool radio_wait(nrf_radio_event_t ev, uint32_t us)
{
	uint32_t t0 = k_cycle_get_32();

	while (!nrf_radio_event_check(NRF_RADIO, ev)) {
		if (k_cyc_to_us_floor32(k_cycle_get_32() - t0) > us) {
			return false;
		}
	}
	return true;
}

static void radio_force_disable(void)
{
	nrf_radio_shorts_set(NRF_RADIO, 0);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_DISABLED);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_DISABLE);
	(void)radio_wait(NRF_RADIO_EVENT_DISABLED, 1000);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_DISABLED);
}

static uint32_t ref_errors;

/* One advertisement: TXEN -> READY -> START -> END -> DISABLE via shortcuts.
 * Takes about 40 us ramp-up plus the air time (< 400 us); 2 ms is generous.
 */
static void ref_send_one(void)
{
	if (nrf_radio_state_get(NRF_RADIO) != NRF_RADIO_STATE_DISABLED) {
		radio_force_disable();
	}
	nrf_radio_shorts_set(NRF_RADIO, NRF_RADIO_SHORT_READY_START_MASK |
					NRF_RADIO_SHORT_END_DISABLE_MASK);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_DISABLED);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_TXEN);
	if (!radio_wait(NRF_RADIO_EVENT_DISABLED, 2000)) {
		ref_errors++;
		radio_force_disable();
	}
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_DISABLED);
}

static void ref_thread(void)
{
	for (;;) {
		if (k_sem_take(&ref_go, K_FOREVER) != 0) {
			continue;
		}
		k_sem_take(&ref_idle, K_FOREVER);
		k_sem_reset(&ref_stop);
		atomic_set(&ref_running, 1);
		ref_sent = 0;
		ref_errors = 0;
		ref_end_ms = k_uptime_get() + (int64_t)ref_seconds * 1000;
		ref_build();
		adv_radio_setup(adv_pdu, ref_dbm, ADV_CH37_INDEX);
		printk("ref_adv: \"%s\" on 2402 MHz, %d dBm, every %u ms for %u s\n",
		       ref_name, ref_dbm, ref_interval_ms, ref_seconds);

		while (k_uptime_get() < ref_end_ms) {
			ref_send_one();
			ref_sent++;
			/* BLE adds a random 0-10 ms advDelay to every interval */
			uint32_t wait = ref_interval_ms + sys_rand32_get() % 11;

			if (k_sem_take(&ref_stop, K_MSEC(wait)) == 0) {
				break;
			}
		}
		nrf_radio_shorts_set(NRF_RADIO, 0);
		atomic_set(&ref_running, 0);
		k_sem_give(&ref_idle);
		printk("ref_adv: stopped after %u packets, %u errors\n", ref_sent, ref_errors);
	}
}

K_THREAD_DEFINE(ref_tid, 2048, ref_thread, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

/* ---- idle beacon -------------------------------------------------------- */

#define BEACON_INTERVAL_MS 1000

static uint8_t beacon_pdu[2 + 37];
static char beacon_name[20];
static uint32_t beacon_sent;
static atomic_t beacon_active;   /* last attempt actually transmitted */

static void beacon_thread(void)
{
	snprintk(beacon_name, sizeof(beacon_name), "BENCH-EMIT-%04X",
		 (unsigned)(FICR_ID(0) & 0xFFFF));
	adv_build(beacon_pdu, beacon_name);
	k_sleep(K_MSEC(START_DELAY_MS + 500));

	for (;;) {
		k_sleep(K_MSEC(BEACON_INTERVAL_MS + sys_rand32_get() % 11));
		if (cfg.beacon_off || atomic_get(&auto_running) || atomic_get(&ref_running)) {
			atomic_set(&beacon_active, 0);
			continue;
		}
		/* No other thread may start a radio test while the three packets go
		 * out (about 1 ms); interrupts still run.
		 */
		k_sched_lock();
		bool idle = !radio_test_busy() &&
			    nrf_radio_state_get(NRF_RADIO) == NRF_RADIO_STATE_DISABLED;

		if (idle) {
			for (uint8_t ch = 37; ch <= 39; ch++) {
				adv_radio_setup(beacon_pdu, 0, ch);
				ref_send_one();
			}
			nrf_radio_shorts_set(NRF_RADIO, 0);
		}
		k_sched_unlock();
		atomic_set(&beacon_active, idle);
		if (idle) {
			beacon_sent++;
		}
	}
}

K_THREAD_DEFINE(beacon_tid, 1536, beacon_thread, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

/* ---- LEDs --------------------------------------------------------------- */

static void led_thread(void)
{
	for (int i = 0; i < ARRAY_SIZE(leds); i++) {
		if (gpio_is_ready_dt(&leds[i])) {
			gpio_pin_configure_dt(&leds[i], GPIO_OUTPUT_INACTIVE);
		}
	}
	for (uint32_t tick = 0;; tick++) {
		uint32_t st = nrf_radio_state_get(NRF_RADIO);
		bool tx = st == NRF_RADIO_STATE_TXRU || st == NRF_RADIO_STATE_TXIDLE ||
			  st == NRF_RADIO_STATE_TX;

		gpio_pin_set_dt(&leds[LED_CARRIER], tx && !atomic_get(&ref_running));
		gpio_pin_set_dt(&leds[LED_AUTO], atomic_get(&auto_running));
		gpio_pin_set_dt(&leds[LED_REF], atomic_get(&ref_running));
		gpio_pin_set_dt(&leds[LED_BEAT], (tick % 20) == 0);
		k_sleep(K_MSEC(50));
	}
}

K_THREAD_DEFINE(led_tid, 1024, led_thread, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

static uint32_t reset_reason;

static int cfg_init(void)
{
	/* RESETREAS: why we booted. Cleared so the next boot is fresh. */
#if defined(NRF_RESET_NS)
	reset_reason = NRF_RESET_NS->RESETREAS;
	NRF_RESET_NS->RESETREAS = reset_reason;
#else
	reset_reason = NRF_POWER->RESETREAS;
	NRF_POWER->RESETREAS = reset_reason;
#endif
	bool loaded = cfg_load();

	printk("emitter %s: reset reason 0x%x, settings %s\n", FW_VERSION, reset_reason,
	       loaded ? "loaded from flash" : "defaults");
	return 0;
}
SYS_INIT(cfg_init, APPLICATION, 99);

/* ---- shell -------------------------------------------------------------- */

static int arg_long(const struct shell *sh, const char *s, long lo, long hi, long *out)
{
	char *end;
	long v = strtol(s, &end, 10);

	if (*end != '\0' || v < lo || v > hi) {
		shell_error(sh, "'%s' must be %ld..%ld", s, lo, hi);
		return -EINVAL;
	}
	*out = v;
	return 0;
}

static void print_cfg(const struct shell *sh)
{
	shell_print(sh, "CFG on_s=%u off_s=%u total_min=%u channel=%u mhz=%u dbm=%d at_boot=%u",
		    cfg.on_s, cfg.off_s, cfg.total_min, cfg.channel, 2400 + cfg.channel,
		    cfg.dbm, cfg.at_boot);
}

static int cmd_info(const struct shell *sh, size_t argc, char **argv)
{
	shell_fprintf(sh, SHELL_NORMAL, "INFO role=emitter fw=%s board=%s soc=%s built=\"%s %s\"",
		      FW_VERSION, CONFIG_BOARD_TARGET, CONFIG_SOC, __DATE__, __TIME__);
	print_list(sh, "powers", carrier_dbm, ARRAY_SIZE(carrier_dbm));
	print_list(sh, "ref_powers", radio_dbm, ARRAY_SIZE(radio_dbm));
	shell_fprintf(sh, SHELL_NORMAL, " features=carrier,cycle,ref_adv,modulated,sweep,beacon beacon=%s\n",
		      cfg.beacon_off ? "off" : beacon_name);
	print_cfg(sh);
	return 0;
}

static int cmd_bench_status(const struct shell *sh, size_t argc, char **argv)
{
	int64_t now = k_uptime_get();
	uint32_t st = nrf_radio_state_get(NRF_RADIO);

	long auto_left = atomic_get(&auto_running) ? (long)MAX(0, (auto_end_ms - now) / 1000) : 0;
	long ref_left = atomic_get(&ref_running) ? (long)MAX(0, (ref_end_ms - now) / 1000) : 0;

	shell_print(sh, "STATUS radio_state=%u auto=%d auto_phase=%s auto_left_s=%ld "
		    "ref=%d ref_sent=%u ref_errors=%u ref_left_s=%ld uptime_s=%ld reset=0x%x "
		    "beacon=%d beacon_active=%d beacon_sent=%u beacon_name=%s",
		    st, (int)atomic_get(&auto_running),
		    atomic_get(&auto_phase_on) ? "on" : "off", auto_left,
		    (int)atomic_get(&ref_running), ref_sent, ref_errors, ref_left,
		    (long)(now / 1000), reset_reason, !cfg.beacon_off,
		    (int)atomic_get(&beacon_active), beacon_sent, beacon_name);
	return 0;
}

static int cmd_auto_cfg(const struct shell *sh, size_t argc, char **argv)
{
	print_cfg(sh);
	return 0;
}

static int cmd_auto_set(const struct shell *sh, size_t argc, char **argv)
{
	long on, off, total, ch, dbm, boot = cfg.at_boot;

	if (arg_long(sh, argv[1], 1, 3600, &on) || arg_long(sh, argv[2], 0, 3600, &off) ||
	    arg_long(sh, argv[3], 1, 240, &total) || arg_long(sh, argv[4], 0, 80, &ch) ||
	    arg_long(sh, argv[5], -40, 8, &dbm) ||
	    (argc > 6 && arg_long(sh, argv[6], 0, 1, &boot))) {
		return -EINVAL;
	}
	if (!carrier_dbm_ok(dbm)) {
		shell_error(sh, "power %ld dBm not supported on this SoC (see info)", dbm);
		return -EINVAL;
	}
	k_mutex_lock(&mode_lock, K_FOREVER);
	cfg.on_s = on; cfg.off_s = off; cfg.total_min = total;
	cfg.channel = ch; cfg.dbm = dbm; cfg.at_boot = boot;
	int err = cfg_save();

	k_mutex_unlock(&mode_lock);
	if (err) {
		shell_error(sh, "saving failed: %d", err);
		return err;
	}
	shell_print(sh, "saved; used by auto_start and %s",
		    boot ? "at every power-up" : "not at power-up");
	print_cfg(sh);
	return 0;
}

static int cmd_auto_start(const struct shell *sh, size_t argc, char **argv)
{
	k_mutex_lock(&mode_lock, K_FOREVER);
	ref_request_stop();
	auto_request_stop();
	k_sem_give(&auto_go);
	k_mutex_unlock(&mode_lock);
	shell_print(sh, "auto-cycle started");
	print_cfg(sh);
	return 0;
}

static int cmd_auto_off(const struct shell *sh, size_t argc, char **argv)
{
	k_mutex_lock(&mode_lock, K_FOREVER);
	atomic_set(&boot_cancelled, 1);   /* also cancels a pending power-up start */
	k_sem_reset(&auto_go);
	auto_request_stop();
	k_mutex_unlock(&mode_lock);
	shell_print(sh, "autostart stopped, carrier off");
	return 0;
}

static int cmd_ref_adv(const struct shell *sh, size_t argc, char **argv)
{
	long secs, interval = 100, dbm = 0;

	if (!strcmp(argv[1], "stop")) {
		ref_request_stop();
		shell_print(sh, "ref_adv stopped after %u packets", ref_sent);
		return 0;
	}
	if (arg_long(sh, argv[1], 1, 3600, &secs) ||
	    (argc > 2 && arg_long(sh, argv[2], 20, 10240, &interval)) ||
	    (argc > 3 && arg_long(sh, argv[3], -40, 8, &dbm))) {
		return -EINVAL;
	}
	if (!radio_dbm_ok(dbm)) {
		shell_error(sh, "power %ld dBm not supported on this SoC (see info)", dbm);
		return -EINVAL;
	}
	if (argc > 4 && strlen(argv[4]) > NAME_MAX_LEN) {
		shell_error(sh, "name longer than %d characters", NAME_MAX_LEN);
		return -EINVAL;
	}

	k_mutex_lock(&mode_lock, K_FOREVER);
	atomic_set(&boot_cancelled, 1);
	k_sem_reset(&auto_go);
	auto_request_stop();      /* also cancels any radio_test carrier */
	ref_request_stop();
	ref_seconds = secs;
	ref_interval_ms = interval;
	ref_dbm = dbm;
	if (argc > 4) {
		strcpy(ref_name, argv[4]);
	}
	k_sem_give(&ref_go);
	k_mutex_unlock(&mode_lock);

	ref_build();
	/* air time: preamble 1 + access address 4 + header 2 + payload + CRC 3, at 1 us/bit */
	shell_print(sh, "REF name=%s mhz=%u dbm=%ld interval_ms=%ld seconds=%ld airtime_us=%u",
		    ref_name, ADV_CH37_MHZ, dbm, interval, secs, (1 + 4 + 2 + adv_pdu[1] + 3) * 8);
	return 0;
}

static int cmd_beacon(const struct shell *sh, size_t argc, char **argv)
{
	if (argc > 1 && (!strcmp(argv[1], "on") || !strcmp(argv[1], "off"))) {
		k_mutex_lock(&mode_lock, K_FOREVER);
		cfg.beacon_off = !strcmp(argv[1], "off");
		int err = cfg_save();

		k_mutex_unlock(&mode_lock);
		if (err) {
			shell_error(sh, "saving failed: %d", err);
			return err;
		}
	} else if (argc > 1 && strcmp(argv[1], "status")) {
		shell_error(sh, "usage: beacon on|off|status");
		return -EINVAL;
	}
	shell_print(sh, "BEACON enabled=%d name=%s active=%d sent=%u interval_ms=%u channels=37,38,39 dbm=0",
		    !cfg.beacon_off, beacon_name, (int)atomic_get(&beacon_active), beacon_sent,
		    BEACON_INTERVAL_MS);
	return 0;
}

SHELL_CMD_REGISTER(info, NULL, "Firmware version and saved auto-cycle settings", cmd_info);
SHELL_CMD_ARG_REGISTER(beacon, NULL, "Idle beacon: beacon on|off|status (saved)", cmd_beacon, 1, 1);
SHELL_CMD_REGISTER(bench_status, NULL, "Auto-cycle and reference advertiser state", cmd_bench_status);
SHELL_CMD_REGISTER(auto_cfg, NULL, "Show saved auto-cycle settings", cmd_auto_cfg);
SHELL_CMD_ARG_REGISTER(auto_set, NULL,
	"Save auto-cycle: auto_set <on_s> <off_s> <total_min> <channel> <dBm> [at_boot 0|1]",
	cmd_auto_set, 6, 1);
SHELL_CMD_REGISTER(auto_start, NULL, "Start the auto-cycle now with the saved settings", cmd_auto_start);
SHELL_CMD_REGISTER(auto_off, NULL, "Stop the auto-cycle (carrier off)", cmd_auto_off);
SHELL_CMD_ARG_REGISTER(ref_adv, NULL,
	"Reference BLE advert on 2402 MHz: ref_adv <seconds> [interval_ms=100] [dBm=0] "
	"[name=BENCH-REF] | ref_adv stop",
	cmd_ref_adv, 2, 3);
