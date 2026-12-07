#include <string.h>

#include <zephyr/device.h>
#include <zephyr/drivers/display.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/init.h>
#include <zephyr/kernel.h>
#include <lvgl.h>
#include <zmk/activity.h>
#include <zmk/display.h>

#if IS_ENABLED(CONFIG_ZMK_BLE)
#include <zephyr/bluetooth/gatt.h>
#include <zmk/ble.h>
#endif

#define LABEL_LEN 96
#define FRAME_MS 220
#define PREFIX "CDX1 "
#define LINE_SIZE (sizeof(PREFIX "000 ") + LABEL_LEN)

struct notification {
    unsigned seconds;
    char label[LABEL_LEN + 1];
};

static const struct device *const oled = DEVICE_DT_GET(DT_CHOSEN(zephyr_display));
static struct k_spinlock pending_lock;
static struct notification pending;

// Only the display work queue touches LVGL objects or animation state.
static lv_obj_t *overlay;
static lv_obj_t *session_label;
static int64_t started;
static int64_t expires;
static bool scrolling;
static unsigned frame;

// Two-pixel tiles keep the cloud silhouette and its cut-out >_ legible.
static const char *const cloud[] = {
    "      ####",
    "    ######## ###",
    "   ##############",
    "   ###############",
    " ####  ###########",
    " #####  ##########",
    " ######  ########",
    " #####  ##########",
    "  ###  ###    #####",
    "   #######    #####",
    "  ################",
    "   ######## #####",
    "    #### #######",
    "          ####",
};

// Relative to the cloud's top-left tile. The planted foot alternates with a kick.
static const lv_point_t limbs[][16] = {
    {{2, 8}, {1, 8}, {0, 7}, {-1, 6}, {-2, 5}, {-2, 4},
     {18, 8}, {19, 9}, {20, 10}, {21, 10}, {22, 9},
     {6, 13}, {6, 14}, {5, 15}, {12, 14}, {13, 14}},
    {{2, 8}, {1, 9}, {0, 10}, {-1, 10}, {-2, 9}, {-3, 9},
     {18, 8}, {19, 7}, {20, 6}, {21, 5}, {21, 4},
     {6, 13}, {5, 14}, {4, 14}, {12, 14}, {13, 15}},
};

static void draw_dancer(lv_event_t *event) {
    lv_area_t area;
    lv_obj_get_coords(lv_event_get_target(event), &area);
    int x = (area.x1 + area.x2) / 2 - 19 + (frame ? 2 : -2);
    int y = area.y1 + (frame ? 1 : 3);
    lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(event);
    lv_draw_rect_dsc_t ink;
    lv_draw_rect_dsc_init(&ink);
    ink.bg_color = lv_color_white();
    for (size_t row = 0; row < ARRAY_SIZE(cloud); row++) {
        const char *pixels = cloud[row];
        for (int col = 0; pixels[col];) {
            if (pixels[col] == ' ') {
                col++;
                continue;
            }
            int start = col;
            while (pixels[col] == '#') {
                col++;
            }
            lv_area_t span = {x + 2 * start, y + 2 * row, x + 2 * col - 1, y + 2 * row + 1};
            lv_draw_rect(ctx, &ink, &span);
        }
    }
    for (size_t i = 0; i < ARRAY_SIZE(limbs[frame]); i++) {
        lv_point_t tile = limbs[frame][i];
        int left = x + 2 * tile.x;
        int top = y + 2 * tile.y;
        lv_area_t pixel = {left, top, left + 1, top + 1};
        lv_draw_rect(ctx, &ink, &pixel);
    }
}

static void create_overlay(void) {
    overlay = lv_obj_create(lv_layer_top());
    lv_obj_remove_style_all(overlay);
    lv_obj_set_size(overlay, LV_PCT(100), LV_PCT(100));
    lv_obj_set_style_bg_color(overlay, lv_color_black(), 0);
    lv_obj_set_style_bg_opa(overlay, LV_OPA_COVER, 0);
    lv_obj_set_style_text_color(overlay, lv_color_white(), 0);
    lv_obj_set_style_text_font(overlay, &lv_font_unscii_8, 0);
    lv_obj_clear_flag(overlay, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(overlay, draw_dancer, LV_EVENT_DRAW_MAIN, NULL);

    lv_obj_t *heading = lv_label_create(overlay);
    lv_label_set_text_static(heading, "Codex done!");
    lv_obj_align(heading, LV_ALIGN_TOP_MID, 0, 37);
    session_label = lv_label_create(overlay);
    lv_obj_set_width(session_label, LV_PCT(100));
    lv_obj_set_style_text_align(session_label, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_anim_speed(session_label, 52, 0);
    lv_obj_align(session_label, LV_ALIGN_BOTTOM_MID, 0, -4);
}

static bool idle_blanks_display(void) {
    return IS_ENABLED(CONFIG_ZMK_DISPLAY_BLANK_ON_IDLE) &&
           zmk_activity_get_state() != ZMK_ACTIVITY_ACTIVE;
}

static void render(struct k_work *work);
static K_WORK_DELAYABLE_DEFINE(animation, render);

static void render(struct k_work *work) {
    int64_t now = k_uptime_get();
    k_spinlock_key_t key = k_spin_lock(&pending_lock);
    struct notification next = pending;
    pending.seconds = 0;
    k_spin_unlock(&pending_lock, key);

    if (next.seconds) {
        if (!overlay) {
            create_overlay();
        }
        // Reset the marquee so an overlapping completion starts at its first word.
        lv_label_set_text(session_label, next.label);
        lv_label_set_long_mode(session_label, LV_LABEL_LONG_SCROLL_CIRCULAR);
        scrolling = strlen(next.label) > 16;
        started = now;
        expires = now + next.seconds * 1000;
    } else if (!overlay) {
        return;
    } else if (now >= expires) {
        lv_obj_del(overlay);
        overlay = NULL;
        lv_refr_now(NULL);
        if (idle_blanks_display()) {
            display_blanking_on(oled);
        }
        return;
    }

    unsigned pose = ((now - started) / FRAME_MS) % ARRAY_SIZE(limbs);
    bool changed_pose = next.seconds || pose != frame;
    if (changed_pose) {
        frame = pose;
        lv_obj_invalidate(overlay);
    }
    // ZMK stops the LVGL tick when idle. Drive these frames on the same queue.
    lv_refr_now(NULL);
    bool idle = idle_blanks_display();
    if (next.seconds || (idle && changed_pose)) {
        display_blanking_off(oled);
    }
    int interval = (idle && scrolling) ? FRAME_MS / 4 : FRAME_MS;
    k_work_reschedule_for_queue(zmk_display_work_q(), &animation,
                                K_MSEC(MIN(interval, expires - now)));
}

// Both transports deliver the same payload. USB removes its newline framing first.
static bool accept_line(const char *line, size_t length) {
    const size_t digits = sizeof(PREFIX) - 1;
    const size_t label = digits + 4;
    if (length <= label || length >= LINE_SIZE || memcmp(line, PREFIX, digits) ||
        line[label - 1] != ' ') {
        return false;
    }
    struct notification next = {0};
    for (size_t i = digits; i < digits + 3; i++) {
        if (line[i] < '0' || line[i] > '9') {
            return false;
        }
        next.seconds = next.seconds * 10 + (line[i] - '0');
    }
    if (!next.seconds || next.seconds > 300 || !zmk_display_is_initialized()) {
        return false;
    }
    for (size_t i = label; i < length; i++) {
        if ((uint8_t)line[i] < ' ' || (uint8_t)line[i] > '~') {
            return false;
        }
    }
    memcpy(next.label, line + label, length - label);
    k_spinlock_key_t key = k_spin_lock(&pending_lock);
    pending = next;
    k_spin_unlock(&pending_lock, key);
    k_work_reschedule_for_queue(zmk_display_work_q(), &animation, K_NO_WAIT);
    return true;
}

#if IS_ENABLED(CONFIG_ZMK_BLE)
#define CODEX_UUID(last) BT_UUID_DECLARE_128(\
    BT_UUID_128_ENCODE(0xab7ca930, 0x7142, 0x48ae, 0xb15b, last))

static ssize_t write_notification(struct bt_conn *conn, const struct bt_gatt_attr *attr,
                                  const void *buf, uint16_t len, uint16_t offset, uint8_t flags) {
    struct bt_conn_info info;
    if (bt_conn_get_info(conn, &info) || info.role != BT_CONN_ROLE_PERIPHERAL ||
        bt_addr_le_cmp(bt_conn_get_dst(conn), zmk_ble_active_profile_addr()) != 0) {
        return BT_GATT_ERR(BT_ATT_ERR_AUTHORIZATION);
    }
    if (offset + len >= LINE_SIZE) {
        return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
    }
    // Zephyr reassembles prepared writes and calls us once on execute.
    if (flags & BT_GATT_WRITE_FLAG_PREPARE) {
        return 0;
    }
    if (offset) {
        return BT_GATT_ERR(BT_ATT_ERR_INVALID_OFFSET);
    }
    if ((flags & BT_GATT_WRITE_FLAG_CMD) || !accept_line(buf, len)) {
        return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
    }
    return len;
}

static struct bt_gatt_cep notification_cep = {.properties = BT_GATT_CEP_RELIABLE_WRITE};

BT_GATT_SERVICE_DEFINE(kilroy_notifications,
    BT_GATT_PRIMARY_SERVICE(CODEX_UUID(0xa482b571f31c)),
    BT_GATT_CHARACTERISTIC(CODEX_UUID(0xa482b571f31d), BT_GATT_CHRC_WRITE | BT_GATT_CHRC_EXT_PROP,
        BT_GATT_PERM_WRITE_ENCRYPT | BT_GATT_PERM_PREPARE_WRITE, NULL, write_notification, NULL),
    BT_GATT_CEP(&notification_cep));
#endif

#if IS_ENABLED(CONFIG_USB_CDC_ACM)
static void receive(const struct device *uart, void *unused) {
    static char line[LINE_SIZE - 1];
    static size_t length;
    uint8_t chunk[32];

    while (uart_irq_update(uart) && uart_irq_rx_ready(uart)) {
        int count = uart_fifo_read(uart, chunk, sizeof(chunk));
        if (count <= 0) {
            break;
        }
        for (int i = 0; i < count; i++) {
            uint8_t byte = chunk[i];
            if (byte == '\n') {
                if (length <= sizeof(line)) {
                    accept_line(line, length);
                }
                length = 0;
            } else if (length < sizeof(line) && byte >= ' ' && byte <= '~') {
                line[length++] = byte;
            } else {
                length = sizeof(line) + 1;
            }
        }
    }
}

static int notification_init(void) {
    const struct device *uart = DEVICE_DT_GET(DT_NODELABEL(codex_uart));
    if (!device_is_ready(uart)) {
        return -ENODEV;
    }
    int err = uart_irq_callback_user_data_set(uart, receive, NULL);
    if (!err) {
        uart_irq_rx_enable(uart);
    }
    return err;
}

SYS_INIT(notification_init, APPLICATION, CONFIG_APPLICATION_INIT_PRIORITY);
#endif
