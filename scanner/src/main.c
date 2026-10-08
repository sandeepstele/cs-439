/*
 * Band scanner for the nRF5340 network core, with a flash log so it can run
 * on a power-only cable and be read out later.
 *
 * Steps the radio across 2400..2480 MHz in 1 MHz steps. On each channel it
 * enters RX and samples RSSI for a fixed dwell, keeping the peak and the
 * average. Peak-hold is what catches bursty signals.
 *
 * RSSI is -RSSISAMPLE dBm, uncorrected, the same reading Nordic's DTM uses.
 * Good for finding peaks and comparing on/off, not for absolute power.
 *
 * Logging: every power-up starts a new session and appends one record every
 * LOG_PERIOD_MS (peak and average for all 81 channels over that period)
 * until the log partition is full. Nothing is ever overwritten; `log_erase`
 * clears it.
 *
 * Shell (over remote_shell on the app core):
 *   scan [dwell_us] [sweeps] [start] [end] [occ_dBm]   peak-hold sweep;
 *                                            occ_dBm adds channel occupancy
 *   watch <channel> [ms]                     live, one channel
 *   burst <ch> [ms] [thresh] [expect_us] [tol_us]   packet detector
 *   rx <37|38|39> [ms] [max] [filter]        capture raw BLE advertising packets
 *   log_status | log_stop | log_start | log_dump | log_erase
 *   info                                     firmware version and limits
 *
 * LEDs (forwarded from the app core): LED1 toggles every logged sweep,
 * LED2 = logging, LED3 = log full, LED4 = a shell measurement is running.
 */

#include <stdlib.h>
#include <zephyr/kernel.h>
#include <zephyr/shell/shell.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/flash.h>
#include <zephyr/storage/flash_map.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/clock_control/nrf_clock_control.h>
#include <hal/nrf_radio.h>
#include <hal/nrf_timer.h>

#define FW_VERSION "1.3.0"

#define CH_FIRST 0      /* MHz above 2400 */
#define CH_LAST  80
#define N_CH     (CH_LAST - CH_FIRST + 1)

#define LOG_PERIOD_MS 2000
#define LOG_DWELL_US  2000
#define LOG_MAGIC     0xB5C4

/* Never matched in practice; keeps the radio sitting in RX instead of
 * receiving a packet and dropping to RXIDLE, where RSSI is not sampled.
 */
#define DUMMY_ADDRESS 0xA5C3E1F0UL

struct log_rec {
	uint16_t magic;
	uint8_t session;
	uint8_t sweeps;          /* sweeps folded into this record */
	uint32_t t_ms;           /* since this session's power-up */
	uint8_t peak[N_CH];      /* raw RSSISAMPLE, i.e. -dBm; smaller = stronger */
	uint8_t avg[N_CH];
	uint8_t pad[2];
} __packed;
BUILD_ASSERT(sizeof(struct log_rec) % 4 == 0, "flash writes are word-sized");

#define LOG_DEV    FIXED_PARTITION_DEVICE(log_partition)
#define LOG_OFFSET FIXED_PARTITION_OFFSET(log_partition)
#define LOG_SIZE   FIXED_PARTITION_SIZE(log_partition)
#define LOG_CAP    (LOG_SIZE / sizeof(struct log_rec))

static const struct device *const flash_dev = LOG_DEV;
static uint8_t rx_buf[8];
static K_MUTEX_DEFINE(radio_lock);

static uint32_t log_next;      /* index of the next free record */
static uint8_t log_session;    /* this power-up's session number */
static atomic_t log_on;

/* ---- LEDs ------------------------------------------------------------- */

enum { LED_SWEEP, LED_LOGGING, LED_FULL, LED_BUSY };
static const struct gpio_dt_spec leds[] = {
	GPIO_DT_SPEC_GET(DT_ALIAS(led0), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led1), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led2), gpios),
	GPIO_DT_SPEC_GET(DT_ALIAS(led3), gpios),
};

static void leds_init(void)
{
	for (int i = 0; i < ARRAY_SIZE(leds); i++) {
		if (gpio_is_ready_dt(&leds[i])) {
			gpio_pin_configure_dt(&leds[i], GPIO_OUTPUT_INACTIVE);
		}
	}
}

static void led_set(int i, bool on)
{
	gpio_pin_set_dt(&leds[i], on);
}

static void leds_update_log(void)
{
	led_set(LED_LOGGING, atomic_get(&log_on) && log_next < LOG_CAP);
	led_set(LED_FULL, log_next >= LOG_CAP);
}

/* ---- radio ------------------------------------------------------------ */

static void clock_init(void)
{
	struct onoff_manager *mgr =
		z_nrf_clock_control_get_onoff(CLOCK_CONTROL_NRF_SUBSYS_HF);
	struct onoff_client cli;
	int err, res;

	sys_notify_init_spinwait(&cli.notify);
	err = onoff_request(mgr, &cli);
	if (err < 0) {
		printk("HFXO request failed: %d\n", err);
		return;
	}
	do {
		err = sys_notify_fetch_result(&cli.notify, &res);
	} while (err);
}

static void radio_init(void)
{
	nrf_radio_power_set(NRF_RADIO, false);
	nrf_radio_power_set(NRF_RADIO, true);

	nrf_radio_mode_set(NRF_RADIO, NRF_RADIO_MODE_BLE_1MBIT);

	nrf_radio_packet_conf_t pc = {
		.lflen = 0, .s0len = 0, .s1len = 0,
		.plen = NRF_RADIO_PREAMBLE_LENGTH_8BIT,
		.maxlen = sizeof(rx_buf), .statlen = 0,
		.balen = 3, .big_endian = false, .whiteen = false,
	};
	nrf_radio_packet_configure(NRF_RADIO, &pc);
	nrf_radio_base0_set(NRF_RADIO, DUMMY_ADDRESS << 8);
	nrf_radio_prefix0_set(NRF_RADIO, DUMMY_ADDRESS >> 24);
	nrf_radio_rxaddresses_set(NRF_RADIO, 1);
	nrf_radio_packetptr_set(NRF_RADIO, rx_buf);
	/* If a packet ever does match, go straight back to receiving. */
	nrf_radio_shorts_set(NRF_RADIO, NRF_RADIO_SHORT_END_START_MASK);
}

static void radio_disable(void)
{
	nrf_radio_shorts_set(NRF_RADIO, 0);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_DISABLED);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_DISABLE);
	while (!nrf_radio_event_check(NRF_RADIO, NRF_RADIO_EVENT_DISABLED)) {
	}
	nrf_radio_shorts_set(NRF_RADIO, NRF_RADIO_SHORT_END_START_MASK);
}

static void rx_start(uint8_t ch)
{
	nrf_radio_frequency_set(NRF_RADIO, 2400 + ch);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_READY);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_RXEN);
	while (!nrf_radio_event_check(NRF_RADIO, NRF_RADIO_EVENT_READY)) {
	}
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_START);
}

static uint8_t rssi_sample(void)
{
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_RSSIEND);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_RSSISTART);
	while (!nrf_radio_event_check(NRF_RADIO, NRF_RADIO_EVENT_RSSIEND)) {
	}
	return nrf_radio_rssi_sample_get(NRF_RADIO);
}

/* Sample one channel for dwell_us. Raw values: smaller is stronger. If
 * `above` is given, also count samples at or above the level occ_raw.
 */
static void measure_raw(uint8_t ch, uint32_t dwell_us, uint8_t *best,
			uint32_t *sum, uint32_t *n, uint8_t occ_raw, uint32_t *above)
{
	uint32_t t0 = k_cycle_get_32();

	k_mutex_lock(&radio_lock, K_FOREVER);
	rx_start(ch);
	do {
		uint8_t raw = rssi_sample();

		if (raw < *best) {
			*best = raw;
		}
		*sum += raw;
		(*n)++;
		if (above && raw <= occ_raw) {
			(*above)++;
		}
	} while (k_cyc_to_us_floor32(k_cycle_get_32() - t0) < dwell_us);
	radio_disable();
	k_mutex_unlock(&radio_lock);
}

static void measure(uint8_t ch, uint32_t dwell_us, int *peak, int *mean)
{
	uint8_t best = 0xFF;
	uint32_t sum = 0, n = 0;

	measure_raw(ch, dwell_us, &best, &sum, &n, 0, NULL);
	*peak = -(int)best;
	*mean = -(int)((sum + n / 2) / n);
}

/* ---- log -------------------------------------------------------------- */

static int log_read(uint32_t i, struct log_rec *r)
{
	return flash_read(flash_dev, LOG_OFFSET + i * sizeof(*r), r, sizeof(*r));
}

/* Find the first free record and the highest session number so far. */
static void log_scan(void)
{
	struct log_rec r;
	uint8_t last = 0;

	for (log_next = 0; log_next < LOG_CAP; log_next++) {
		if (log_read(log_next, &r) || r.magic != LOG_MAGIC) {
			break;
		}
		last = r.session;
	}
	log_session = last + 1;
}

static void logger(void)
{
	static struct log_rec r;
	uint32_t sum[N_CH], n[N_CH];

	while (1) {
		leds_update_log();
		if (!atomic_get(&log_on) || log_next >= LOG_CAP) {
			k_sleep(K_MSEC(200));
			continue;
		}

		memset(&r, 0xFF, sizeof(r));
		memset(sum, 0, sizeof(sum));
		memset(n, 0, sizeof(n));
		r.magic = LOG_MAGIC;
		r.session = log_session;
		r.sweeps = 0;
		r.t_ms = k_uptime_get_32();

		while (k_uptime_get_32() - r.t_ms < LOG_PERIOD_MS &&
		       atomic_get(&log_on)) {
			for (int ch = CH_FIRST; ch <= CH_LAST; ch++) {
				measure_raw(ch, LOG_DWELL_US, &r.peak[ch],
					    &sum[ch], &n[ch], 0, NULL);
				k_yield();   /* keep the shell responsive */
			}
			if (r.sweeps < UINT8_MAX) {
				r.sweeps++;
			}
			gpio_pin_toggle_dt(&leds[LED_SWEEP]);
		}
		if (r.sweeps == 0) {
			continue;   /* stopped before a full sweep */
		}
		for (int ch = CH_FIRST; ch <= CH_LAST; ch++) {
			r.avg[ch] = (sum[ch] + n[ch] / 2) / n[ch];
		}
		if (flash_write(flash_dev, LOG_OFFSET + log_next * sizeof(r),
				&r, sizeof(r)) == 0) {
			log_next++;
		} else {
			printk("log write failed at %u, stopping\n", log_next);
			atomic_set(&log_on, 0);
		}
	}
}

K_THREAD_DEFINE(logger_tid, 2048, logger, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

/* ---- shell ------------------------------------------------------------ */

static int parse_u32(const struct shell *sh, const char *s, uint32_t lo,
		     uint32_t hi, uint32_t *out)
{
	char *end;
	unsigned long v = strtoul(s, &end, 10);

	if (*end != '\0' || v < lo || v > hi) {
		shell_error(sh, "'%s' must be %u..%u", s, lo, hi);
		return -EINVAL;
	}
	*out = v;
	return 0;
}

static int cmd_scan(const struct shell *sh, size_t argc, char **argv)
{
	uint32_t dwell_us = 2000, sweeps = 1, first = CH_FIRST, last = CH_LAST;
	static uint8_t best[N_CH];
	static uint32_t n[N_CH], above[N_CH];
	int peak[N_CH], mean[N_CH];
	int occ_dbm = 0;

	if ((argc > 1 && parse_u32(sh, argv[1], 10, 100000, &dwell_us)) ||
	    (argc > 2 && parse_u32(sh, argv[2], 1, 1000, &sweeps)) ||
	    (argc > 3 && parse_u32(sh, argv[3], CH_FIRST, CH_LAST, &first)) ||
	    (argc > 4 && parse_u32(sh, argv[4], first, CH_LAST, &last))) {
		return -EINVAL;
	}
	if (argc > 5) {
		occ_dbm = atoi(argv[5]);
		if (occ_dbm > -10 || occ_dbm < -127) {
			shell_error(sh, "occupancy threshold must be -127..-10 dBm");
			return -EINVAL;
		}
	}

	for (uint32_t ch = first; ch <= last; ch++) {
		peak[ch] = -127;
		mean[ch] = 0;
		above[ch] = 0;
		n[ch] = 0;
	}
	led_set(LED_BUSY, true);
	for (uint32_t s = 0; s < sweeps; s++) {
		for (uint32_t ch = first; ch <= last; ch++) {
			uint32_t sm = 0, cnt = 0;

			best[ch] = 0xFF;
			measure_raw(ch, dwell_us, &best[ch], &sm, &cnt,
				    (uint8_t)(-occ_dbm), occ_dbm ? &above[ch] : NULL);
			peak[ch] = MAX(peak[ch], -(int)best[ch]);
			mean[ch] += -(int)((sm + cnt / 2) / cnt);
			n[ch] += cnt;
		}
	}
	led_set(LED_BUSY, false);

	/* One line each so a host script can parse them. */
	shell_fprintf(sh, SHELL_NORMAL, "MAX %u", first);
	for (uint32_t ch = first; ch <= last; ch++) {
		shell_fprintf(sh, SHELL_NORMAL, " %d", peak[ch]);
	}
	shell_fprintf(sh, SHELL_NORMAL, "\nAVG %u", first);
	for (uint32_t ch = first; ch <= last; ch++) {
		shell_fprintf(sh, SHELL_NORMAL, " %d", mean[ch] / (int)sweeps);
	}
	if (occ_dbm) {
		/* Occupancy: percent of RSSI samples at or above occ_dbm. */
		shell_fprintf(sh, SHELL_NORMAL, "\nOCC %u %d", first, occ_dbm);
		for (uint32_t ch = first; ch <= last; ch++) {
			shell_fprintf(sh, SHELL_NORMAL, " %u",
				      (unsigned)((above[ch] * 100 + n[ch] / 2) / MAX(n[ch], 1u)));
		}
	}
	shell_fprintf(sh, SHELL_NORMAL, "\n");
	return 0;
}

static int cmd_watch(const struct shell *sh, size_t argc, char **argv)
{
	uint32_t ch, ms = 1000;
	int p, m;

	if (parse_u32(sh, argv[1], CH_FIRST, CH_LAST, &ch) ||
	    (argc > 2 && parse_u32(sh, argv[2], 1, 60000, &ms))) {
		return -EINVAL;
	}
	led_set(LED_BUSY, true);
	measure(ch, ms * 1000, &p, &m);
	led_set(LED_BUSY, false);
	shell_print(sh, "CH %u %u MHz peak %d dBm avg %d dBm over %u ms",
		    ch, 2400 + ch, p, m, ms);
	return 0;
}

static int cmd_log_status(const struct shell *sh, size_t argc, char **argv)
{
	shell_print(sh, "LOG recording=%d session=%u records=%u/%u period_ms=%u",
		    (int)atomic_get(&log_on), log_session, log_next,
		    (unsigned)LOG_CAP, LOG_PERIOD_MS);
	return 0;
}

static int cmd_log_stop(const struct shell *sh, size_t argc, char **argv)
{
	atomic_set(&log_on, 0);
	k_mutex_lock(&radio_lock, K_FOREVER);   /* wait out a sweep in progress */
	k_mutex_unlock(&radio_lock);
	return cmd_log_status(sh, argc, argv);
}

static int cmd_log_start(const struct shell *sh, size_t argc, char **argv)
{
	atomic_set(&log_on, 1);
	return cmd_log_status(sh, argc, argv);
}

static int cmd_log_dump(const struct shell *sh, size_t argc, char **argv)
{
	static const char hex[] = "0123456789abcdef";
	static char line[2 * N_CH + 1];
	struct log_rec r;
	uint32_t count = log_next;

	shell_print(sh, "DUMP %u ch %u-%u", count, CH_FIRST, CH_LAST);
	for (uint32_t i = 0; i < count; i++) {
		if (log_read(i, &r)) {
			shell_error(sh, "read failed at %u", i);
			return -EIO;
		}
		shell_fprintf(sh, SHELL_NORMAL, "R %u %u %u ", r.session,
			      r.t_ms, r.sweeps);
		for (int k = 0; k < N_CH; k++) {
			line[2 * k] = hex[r.peak[k] >> 4];
			line[2 * k + 1] = hex[r.peak[k] & 0xF];
		}
		line[2 * N_CH] = '\0';
		shell_fprintf(sh, SHELL_NORMAL, "%s ", line);
		for (int k = 0; k < N_CH; k++) {
			line[2 * k] = hex[r.avg[k] >> 4];
			line[2 * k + 1] = hex[r.avg[k] & 0xF];
		}
		shell_fprintf(sh, SHELL_NORMAL, "%s\n", line);
		k_msleep(40);   /* ~340 chars per line at 115200 baud */
	}
	shell_print(sh, "END");
	return 0;
}

static int cmd_log_erase(const struct shell *sh, size_t argc, char **argv)
{
	int err;

	atomic_set(&log_on, 0);
	k_mutex_lock(&radio_lock, K_FOREVER);
	err = flash_erase(flash_dev, LOG_OFFSET, LOG_SIZE);
	k_mutex_unlock(&radio_lock);
	if (err) {
		shell_error(sh, "erase failed: %d", err);
		return err;
	}
	log_next = 0;
	log_session = 1;
	shell_print(sh, "log erased; recording stays off until log_start or "
		    "the next power-up");
	return 0;
}

/* ---- packet detector ---------------------------------------------------- */

/* TIMER1 free-runs at 1 MHz while a detection window is open, so every burst
 * gets a start and end time in microseconds independent of how fast the
 * sampling loop happens to run (about 3 us per RSSI sample).
 */
#define TMR           NRF_TIMER1
#define BURST_LIST    64
#define FLOOR_US      20000   /* noise-floor estimate before detection */
#define SETTLE_US     100     /* ignore RSSI right after RX start */
#define HOLD_US       4       /* a dip shorter than this does not end a burst */
#define MIN_BURST_US  8       /* shorter than this is a spike, not a packet */
#define HIST_BIN_US   16
#define HIST_BINS     64      /* 0..1024 us, plus one overflow bin */

struct burst { uint32_t start, len; uint8_t peak; };

static void tmr_start(void)
{
	nrf_timer_task_trigger(TMR, NRF_TIMER_TASK_STOP);
	nrf_timer_mode_set(TMR, NRF_TIMER_MODE_TIMER);
	nrf_timer_bit_width_set(TMR, NRF_TIMER_BIT_WIDTH_32);
	nrf_timer_prescaler_set(TMR, 4);              /* 16 MHz / 2^4 = 1 MHz */
	nrf_timer_task_trigger(TMR, NRF_TIMER_TASK_CLEAR);
	nrf_timer_task_trigger(TMR, NRF_TIMER_TASK_START);
}

static inline uint32_t tmr_us(void)
{
	nrf_timer_task_trigger(TMR, nrf_timer_capture_task_get(0));
	return nrf_timer_cc_get(TMR, NRF_TIMER_CC_CHANNEL0);
}

static void tmr_stop(void)
{
	nrf_timer_task_trigger(TMR, NRF_TIMER_TASK_STOP);
}

static int cmd_burst(const struct shell *sh, size_t argc, char **argv)
{
	static struct burst list[BURST_LIST];
	static uint32_t floor_hist[256], len_hist[HIST_BINS + 1];
	uint32_t ch, ms = 2000, rel = 10, expect = 0, tol = 12;
	int abs_thr = 0;
	bool use_abs = false;

	if (parse_u32(sh, argv[1], CH_FIRST, CH_LAST, &ch) ||
	    (argc > 2 && parse_u32(sh, argv[2], 10, 30000, &ms))) {
		return -EINVAL;
	}
	if (argc > 3) {
		/* "-70" = absolute dBm threshold, "12" = dB above the floor */
		if (argv[3][0] == '-') {
			use_abs = true;
			abs_thr = atoi(argv[3]);
		} else if (parse_u32(sh, argv[3], 1, 60, &rel)) {
			return -EINVAL;
		}
	}
	if ((argc > 4 && parse_u32(sh, argv[4], 0, 10000, &expect)) ||
	    (argc > 5 && parse_u32(sh, argv[5], 1, 1000, &tol))) {
		return -EINVAL;
	}

	k_mutex_lock(&radio_lock, K_FOREVER);
	led_set(LED_BUSY, true);
	tmr_start();
	rx_start(ch);

	/* Floor: median RSSI over FLOOR_US, after the receiver settles. */
	uint32_t t0 = tmr_us(), nf = 0;

	memset(floor_hist, 0, sizeof(floor_hist));
	while (tmr_us() - t0 < SETTLE_US) {
		(void)rssi_sample();
	}
	t0 = tmr_us();
	while (tmr_us() - t0 < FLOOR_US) {
		floor_hist[rssi_sample()]++;
		nf++;
	}
	uint32_t acc = 0, floor_raw;

	for (floor_raw = 0; floor_raw < 255; floor_raw++) {
		acc += floor_hist[floor_raw];
		if (acc * 2 >= nf) {
			break;
		}
	}
	int floor_dbm = -(int)floor_raw;
	int thr_dbm = use_abs ? abs_thr : floor_dbm + (int)rel;
	uint32_t thr_raw = (uint32_t)(-thr_dbm);   /* above threshold <=> raw <= thr_raw */

	/* Detection, all times in us from the start of the window. */
	memset(len_hist, 0, sizeof(len_hist));
	uint32_t n = 0, count = 0, spikes = 0, listed = 0;
	uint32_t len_min = UINT32_MAX, len_max = 0, gap_min = UINT32_MAX, gap_max = 0;
	uint64_t len_sum = 0, gap_sum = 0, peak_sum = 0;
	uint32_t m_count = 0, m_first = 0, m_last = 0;
	uint32_t b_start = 0, b_last = 0, prev_start = 0;
	uint8_t pk = 0xFF, best = 0xFF;
	bool in = false;
	uint32_t t1 = tmr_us(), now = t1, win = ms * 1000;

	for (;;) {
		uint8_t r = rssi_sample();

		now = tmr_us() - t1;
		n++;
		if (r <= thr_raw) {
			if (!in) {
				in = true;
				b_start = now;
				pk = r;
			} else if (r < pk) {
				pk = r;
			}
			b_last = now;
		}
		bool done = now >= win;

		if (in && (now - b_last >= HOLD_US || done)) {
			uint32_t len = b_last - b_start + 1;

			in = false;
			if (len < MIN_BURST_US) {
				spikes++;
			} else {
				if (count) {
					uint32_t g = b_start - prev_start;

					gap_sum += g;
					gap_min = MIN(gap_min, g);
					gap_max = MAX(gap_max, g);
				}
				prev_start = b_start;
				count++;
				len_sum += len;
				len_min = MIN(len_min, len);
				len_max = MAX(len_max, len);
				peak_sum += pk;
				best = MIN(best, pk);
				len_hist[MIN(len / HIST_BIN_US, (uint32_t)HIST_BINS)]++;
				if (expect && len + tol >= expect && len <= expect + tol) {
					if (!m_count) {
						m_first = b_start;
					}
					m_last = b_start;
					m_count++;
				}
				if (listed < BURST_LIST) {
					list[listed++] = (struct burst){ b_start, len, pk };
				}
			}
		}
		if (done) {
			break;
		}
	}

	radio_disable();
	tmr_stop();
	led_set(LED_BUSY, false);
	k_mutex_unlock(&radio_lock);

	shell_print(sh, "BURST ch=%u mhz=%u ms=%u floor=%d thr=%d samples=%u "
		    "ns_per_sample=%u count=%u spikes=%u",
		    ch, 2400 + ch, ms, floor_dbm, thr_dbm, n,
		    (uint32_t)(((uint64_t)now * 1000) / MAX(n, 1u)), count, spikes);
	if (count) {
		shell_print(sh, "DUR_US min=%u mean=%u max=%u", len_min,
			    (uint32_t)(len_sum / count), len_max);
		shell_print(sh, "PEAK_DBM max=%d mean=%d", -(int)best,
			    -(int)((peak_sum + count / 2) / count));
	}
	if (count > 1) {
		shell_print(sh, "GAP_US min=%u mean=%u max=%u", gap_min,
			    (uint32_t)(gap_sum / (count - 1)), gap_max);
	}
	shell_fprintf(sh, SHELL_NORMAL, "HIST_US %u", HIST_BIN_US);
	for (int i = 0; i <= HIST_BINS; i++) {
		shell_fprintf(sh, SHELL_NORMAL, " %u", len_hist[i]);
	}
	shell_fprintf(sh, SHELL_NORMAL, "\n");
	if (expect) {
		shell_print(sh, "MATCH expect_us=%u tol_us=%u count=%u interval_us=%u",
			    expect, tol, m_count,
			    m_count > 1 ? (m_last - m_first) / (m_count - 1) : 0);
	}
	for (uint32_t i = 0; i < listed; i++) {
		shell_print(sh, "B %u %u %d", list[i].start, list[i].len,
			    -(int)list[i].peak);
	}
	shell_print(sh, "END");
	return 0;
}

/* ---- BLE advertising capture --------------------------------------------- */

/* The radio matches the advertising access address but does no de-whitening
 * and no CRC check: it hands over the raw on-air bytes after the address, a
 * fixed RX_LEN of them, so the host can de-whiten, check the CRC itself and
 * see exactly which bits of a damaged packet are wrong.
 */
#define ADV_AA     0x8E89BED6UL
#define RX_LEN     42          /* header 2 + payload up to 37 + CRC 3 */
#define RX_MAX     200

struct rxpkt { uint32_t t_us; int8_t rssi; uint8_t b[RX_LEN]; };

/* BLE data whitening (x^7 + x^4 + 1, seeded with the channel index): the same
 * operation whitens and de-whitens. Used here only to filter on the board.
 */
static void ble_dewhiten(const uint8_t *in, uint8_t *out, size_t n, uint8_t ch)
{
	uint8_t lfsr = 0x01;   /* bit i = register position i; position 0 preset to 1 */

	for (int i = 0; i < 6; i++) {
		if (ch & (1 << (5 - i))) {
			lfsr |= 1 << (i + 1);
		}
	}
	for (size_t k = 0; k < n; k++) {
		uint8_t o = 0;

		for (int i = 0; i < 8; i++) {
			uint8_t bit = (lfsr >> 6) & 1;

			o |= (((in[k] >> i) & 1) ^ bit) << i;
			lfsr = (uint8_t)((lfsr << 1) & 0x7F);
			lfsr |= bit;                       /* position 0 <- output */
			if (bit) {
				lfsr ^= 1 << 4;                /* position 4 ^= output */
			}
		}
		out[k] = o;
	}
}

/* Filter: 12 hex digits = advertiser address (as printed, MSB first);
 * anything else = text that must appear in the payload (e.g. a name).
 */
struct rxfilter { bool on, by_addr; uint8_t addr[6]; char text[32]; size_t tlen; };

static bool rx_filter_parse(const char *f, struct rxfilter *rf)
{
	size_t n = strlen(f);

	memset(rf, 0, sizeof(*rf));
	rf->on = true;
	if (n == 12 && strspn(f, "0123456789abcdefABCDEF") == 12) {
		for (int i = 0; i < 6; i++) {
			char b[3] = { f[2 * i], f[2 * i + 1], 0 };

			rf->addr[5 - i] = (uint8_t)strtoul(b, NULL, 16);   /* on air: LSB first */
		}
		rf->by_addr = true;
		return true;
	}
	if (n == 0 || n >= sizeof(rf->text)) {
		return false;
	}
	memcpy(rf->text, f, n);
	rf->tlen = n;
	return true;
}

static bool rx_filter_match(const struct rxfilter *rf, const uint8_t *pdu)
{
	if (!rf->on) {
		return true;
	}
	if (rf->by_addr) {
		return memcmp(pdu + 2, rf->addr, 6) == 0;
	}
	for (size_t i = 8; i + rf->tlen <= RX_LEN - 3; i++) {
		if (memcmp(pdu + i, rf->text, rf->tlen) == 0) {
			return true;
		}
	}
	return false;
}

static int cmd_rx(const struct shell *sh, size_t argc, char **argv)
{
	static struct rxpkt pk[RX_MAX];
	static uint8_t raw[RX_LEN];
	static const uint16_t mhz_of[] = { 2402, 2426, 2480 };
	static uint8_t clear[RX_LEN];
	static struct rxfilter rf;
	uint32_t adv, ms = 2000, max = RX_MAX, n = 0, dropped = 0, seen = 0;

	if (parse_u32(sh, argv[1], 37, 39, &adv) ||
	    (argc > 2 && parse_u32(sh, argv[2], 10, 30000, &ms)) ||
	    (argc > 3 && parse_u32(sh, argv[3], 1, RX_MAX, &max))) {
		return -EINVAL;
	}
	memset(&rf, 0, sizeof(rf));
	if (argc > 4 && !rx_filter_parse(argv[4], &rf)) {
		shell_error(sh, "filter: 12 hex digits (address) or up to 31 characters of text");
		return -EINVAL;
	}
	uint16_t mhz = mhz_of[adv - 37];
	nrf_radio_packet_conf_t pc = {
		.lflen = 0, .s0len = 0, .s1len = 0,
		.plen = NRF_RADIO_PREAMBLE_LENGTH_8BIT,
		.maxlen = RX_LEN, .statlen = RX_LEN, .balen = 3,
		.big_endian = false, .whiteen = false,
	};

	k_mutex_lock(&radio_lock, K_FOREVER);
	led_set(LED_BUSY, true);
	nrf_radio_packet_configure(NRF_RADIO, &pc);
	nrf_radio_base0_set(NRF_RADIO, (ADV_AA << 8) & 0xFFFFFF00UL);
	nrf_radio_prefix0_set(NRF_RADIO, (ADV_AA >> 24) & 0xFF);
	nrf_radio_rxaddresses_set(NRF_RADIO, 1);
	nrf_radio_crc_configure(NRF_RADIO, 0, NRF_RADIO_CRC_ADDR_INCLUDE, 0);   /* off */
	nrf_radio_frequency_set(NRF_RADIO, mhz);
	nrf_radio_packetptr_set(NRF_RADIO, raw);
	nrf_radio_shorts_set(NRF_RADIO, NRF_RADIO_SHORT_READY_START_MASK |
					NRF_RADIO_SHORT_ADDRESS_RSSISTART_MASK);
	tmr_start();
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_END);
	nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_READY);
	nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_RXEN);

	uint32_t t1 = tmr_us(), win = ms * 1000;

	while (tmr_us() - t1 < win) {
		if (!nrf_radio_event_check(NRF_RADIO, NRF_RADIO_EVENT_END)) {
			continue;
		}
		nrf_radio_event_clear(NRF_RADIO, NRF_RADIO_EVENT_END);
		uint32_t t_end = tmr_us() - t1;

		seen++;
		if (rf.on) {
			ble_dewhiten(raw, clear, RX_LEN, (uint8_t)adv);
			if (!rx_filter_match(&rf, clear)) {
				nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_START);
				continue;
			}
		}
		if (n < max) {
			/* preamble 8 us + address 32 us + RX_LEN bytes before END */
			pk[n].t_us = t_end > (40 + RX_LEN * 8) ? t_end - 40 - RX_LEN * 8 : 0;
			pk[n].rssi = -(int)nrf_radio_rssi_sample_get(NRF_RADIO);
			memcpy(pk[n].b, raw, RX_LEN);
			n++;
		} else {
			dropped++;
		}
		nrf_radio_task_trigger(NRF_RADIO, NRF_RADIO_TASK_START);   /* RXIDLE -> RX */
	}

	radio_disable();
	tmr_stop();
	radio_init();            /* back to the sweep configuration */
	led_set(LED_BUSY, false);
	k_mutex_unlock(&radio_lock);

	shell_print(sh, "RX ch=%u mhz=%u ms=%u count=%u dropped=%u len=%u seen=%u filter=%s",
		    adv, mhz, ms, n, dropped, RX_LEN, seen, argc > 4 ? argv[4] : "-");
	for (uint32_t i = 0; i < n; i++) {
		static const char hex[] = "0123456789abcdef";
		char line[2 * RX_LEN + 1];

		for (int k = 0; k < RX_LEN; k++) {
			line[2 * k] = hex[pk[i].b[k] >> 4];
			line[2 * k + 1] = hex[pk[i].b[k] & 0xF];
		}
		line[2 * RX_LEN] = '\0';
		shell_print(sh, "P %u %d %s", pk[i].t_us, pk[i].rssi, line);
		k_msleep(12);    /* ~100 chars per line; stay under the 115200-baud link */
	}
	shell_print(sh, "END");
	return 0;
}

static int cmd_info(const struct shell *sh, size_t argc, char **argv)
{
	shell_print(sh, "INFO role=scanner fw=%s board=%s soc=%s built=\"%s %s\" log_cap=%u "
		    "period_ms=%u channels=%u-%u features=scan,watch,burst,occ,log,rx",
		    FW_VERSION, CONFIG_BOARD_TARGET, CONFIG_SOC, __DATE__, __TIME__,
		    (unsigned)LOG_CAP, LOG_PERIOD_MS, 2400 + CH_FIRST, 2400 + CH_LAST);
	return 0;
}

SHELL_CMD_ARG_REGISTER(burst, NULL,
	"Packet detector: burst <channel> [ms=2000] [thresh: dB above floor (10) or -dBm] "
	"[expect_us] [tol_us=12]",
	cmd_burst, 2, 4);
SHELL_CMD_REGISTER(info, NULL, "Firmware version and limits", cmd_info);
SHELL_CMD_ARG_REGISTER(rx, NULL,
	"Capture raw BLE advertising packets: rx <37|38|39> [ms=2000] [max=200] [address|text]",
	cmd_rx, 2, 3);
SHELL_CMD_ARG_REGISTER(scan, NULL,
	"Peak-hold sweep: scan [dwell_us=2000] [sweeps=1] [start=0] [end=80] [occ_dBm]",
	cmd_scan, 1, 5);
SHELL_CMD_ARG_REGISTER(watch, NULL,
	"One channel: watch <channel 0..80> [ms=1000]",
	cmd_watch, 2, 1);
SHELL_CMD_REGISTER(log_status, NULL, "Recording state and fill", cmd_log_status);
SHELL_CMD_REGISTER(log_stop, NULL, "Stop recording", cmd_log_stop);
SHELL_CMD_REGISTER(log_start, NULL, "Resume recording", cmd_log_start);
SHELL_CMD_REGISTER(log_dump, NULL, "Print every record (hex)", cmd_log_dump);
SHELL_CMD_REGISTER(log_erase, NULL, "Erase the whole log", cmd_log_erase);

int main(void)
{
	leds_init();
	clock_init();
	radio_init();
	log_scan();
	if (log_next < LOG_CAP) {
		atomic_set(&log_on, 1);
	}
	leds_update_log();
	printk("band scanner %s ready: session %u, %u/%u records used\n",
	       FW_VERSION, log_session, log_next, (unsigned)LOG_CAP);
	return 0;
}
