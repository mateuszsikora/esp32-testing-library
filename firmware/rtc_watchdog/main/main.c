/* The classic ESP32's RTC watchdog armed into deep sleep, then RTC_CNTL across the resets a test
 * gives it. A boot count in RTC slow memory that no reset initialises (RTC_NOINIT_ATTR), started
 * again at a power-on, picks what each boot does:
 *
 *   1. arms stage 0 to reset the system (RESET_SYSTEM) 0.5 s on, the watchdog counting in sleep
 *      (WDT_PAUSE_IN_SLP cleared), and sleeps with a 1 s timer wake;
 *   2. the same with stage 0 resetting the RTC domain too (RESET_RTC), and a 2 s timer wake;
 *   3. the same RESET_RTC stage with WDT_PAUSE_IN_SLP left set, as wdt_hal_init sets it, and a 1 s
 *      timer wake;
 *   4. and every boot after it writes a marker into RTC_CNTL_STORE0, which ESP-IDF reserves and
 *      leaves alone, and returns: the test resets it from there.
 *
 * Every boot first prints its count, the ROM's reset reason, the wake cause, SLEEP_EN and
 * DG_WRAP_PD_EN as app_main finds them, STORE0, and the RTC slow-clock counter. */
#include <inttypes.h>
#include <stdio.h>

#include "esp_attr.h"
#include "esp_rom_sys.h"
#include "esp_sleep.h"
#include "hal/wdt_hal.h"
#include "soc/rtc.h"
#include "soc/rtc_cntl_reg.h"
#include "soc/soc.h"

#define MAGIC 0x5e5510f1u
/* 0.5 s of the 150 kHz RTC slow clock the watchdog counts. */
#define STAGE_TICKS 75000

static RTC_NOINIT_ATTR uint32_t magic;
static RTC_NOINIT_ATTR uint32_t boots;

static void arm(wdt_stage_action_t action, bool pause_in_sleep) {
    wdt_hal_context_t wdt;
    wdt_hal_init(&wdt, WDT_RWDT, 0, false);
    wdt_hal_write_protect_disable(&wdt);
    if (!pause_in_sleep) {
        REG_CLR_BIT(RTC_CNTL_WDTCONFIG0_REG, RTC_CNTL_WDT_PAUSE_IN_SLP);
    }
    wdt_hal_config_stage(&wdt, WDT_STAGE0, STAGE_TICKS, action);
    wdt_hal_enable(&wdt);
    wdt_hal_write_protect_enable(&wdt);
}

static void sleep_ms(unsigned ms) {
    printf("rtc_watchdog: sleeping %u ms\n", ms);
    fflush(stdout);
    esp_sleep_enable_timer_wakeup((uint64_t)ms * 1000);
    esp_deep_sleep_start();
}

void app_main(void) {
    uint32_t state = REG_READ(RTC_CNTL_STATE0_REG);
    uint32_t power = REG_READ(RTC_CNTL_DIG_PWC_REG);
    int reset = esp_rom_get_reset_reason(0);
    if (reset == RESET_REASON_CHIP_POWER_ON || magic != MAGIC) {
        magic = MAGIC;
        boots = 0;
    }
    ++boots;
    printf("rtc_watchdog: boot=%" PRIu32 " rom=%d wake=%d SLEEP_EN=%d DG_WRAP_PD_EN=%d"
           " STORE0=0x%08" PRIx32 " rtc=%" PRIu64 "\n",
           boots, reset, (int)esp_sleep_get_wakeup_cause(), !!(state & RTC_CNTL_SLEEP_EN),
           !!(power & RTC_CNTL_DG_WRAP_PD_EN), REG_READ(RTC_CNTL_STORE0_REG), rtc_time_get());
    fflush(stdout);
    switch (boots) {
    case 1:
        arm(WDT_STAGE_ACTION_RESET_SYSTEM, false);
        sleep_ms(1000);
        break;
    case 2:
        arm(WDT_STAGE_ACTION_RESET_RTC, false);
        sleep_ms(2000);
        break;
    case 3:
        arm(WDT_STAGE_ACTION_RESET_RTC, true);
        sleep_ms(1000);
        break;
    default:
        REG_WRITE(RTC_CNTL_STORE0_REG, MAGIC);
        printf("rtc_watchdog: waiting\n");
        break;
    }
}
