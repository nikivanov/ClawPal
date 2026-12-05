#include "buddy_usb_link.h"

#if CLAWPAL_USB_LINK

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include "buddy_usb_frame.h"
#include "driver/usb_serial_jtag.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/sockets.h"

/* Four channels keep lwIP inside its 16 sockets: each channel holds two (this end and the HTTP
 * server's), beside the server's own two, discovery's and this link's datagram socket. */
#define LINK_SLOTS 4
/* A channel whose buffer stays full this long, because its socket isn't being read, is closed. */
#define LINK_SEND_TIMEOUT_S 5
/* What each channel holds for its socket while the HTTP server is busy with another one: more than
 * the largest message (a 6 KB pc.stats), so a busy server never makes one channel wait on another. */
#define LINK_PENDING_BYTES 16384
/* The USB driver's receive buffer: what arrives while it is full is dropped, so the PC keeps under
 * BUDDY_USB_WINDOW bytes in flight, counted back with CREDIT frames every LINK_CREDIT_STEP bytes. */
#define LINK_RX_BUFFER 8192
#define LINK_CREDIT_STEP 1024
_Static_assert(BUDDY_USB_WINDOW + BUDDY_USB_MAX_ENCODED <= LINK_RX_BUFFER, "the PC's window must fit the receive buffer");

static const char *TAG = "usb_link";

typedef struct {
    bool used;
    uint8_t chan;
    int fd;
    bool closing; /* the TX task closes the socket and frees the slot */
    bool notify;  /* ...and tells the PC with a CLOSE */
    /* Bytes from the PC the socket hasn't taken yet, in PSRAM. Sockets are written without blocking:
     * a full one waits here, and the TX task sends the rest when it has room. */
    uint8_t *pending;
    size_t pending_length;
} slot_t;

static slot_t slots[LINK_SLOTS];
static int datagram_fd = -1;
static uint16_t allowed_tcp, allowed_udp;
/* Only the TX task closes sockets, and both tasks use them only while holding table_lock, which
 * nothing holds while it waits: a socket number is never reused under the other task, and a socket
 * that isn't being read never holds up the others (the HTTP server reads one request at a time). */
static SemaphoreHandle_t table_lock, usb_lock;

static void link_send(uint8_t type, uint8_t chan, const void *payload, size_t length)
{
    static uint8_t encoded[BUDDY_USB_MAX_ENCODED];
    xSemaphoreTake(usb_lock, portMAX_DELAY);
    size_t remaining = buddy_usb_encode(type, chan, payload, length, encoded, sizeof(encoded));
    const uint8_t *next = encoded;
    while (remaining) {
        int written = usb_serial_jtag_write_bytes(next, remaining, pdMS_TO_TICKS(1000));
        if (written <= 0) break; /* nobody is reading on the PC; the frame is lost */
        next += written;
        remaining -= (size_t)written;
    }
    xSemaphoreGive(usb_lock);
}

static slot_t *find_slot_locked(uint8_t chan)
{
    for (int i = 0; i < LINK_SLOTS; ++i)
        if (slots[i].used && !slots[i].closing && slots[i].chan == chan) return &slots[i];
    return NULL;
}

static void close_slot_locked(slot_t *slot, bool notify)
{
    if (!slot || slot->closing) return;
    slot->closing = true;
    slot->notify = notify;
    shutdown(slot->fd, SHUT_RDWR); /* wakes the TX task's select() */
}

/* Sends what the socket takes now, without waiting; closes the channel if the socket has failed. */
static void flush_locked(slot_t *slot)
{
    while (slot->pending_length) {
        int count = send(slot->fd, slot->pending, slot->pending_length, MSG_DONTWAIT);
        if (count > 0) {
            slot->pending_length -= (size_t)count;
            memmove(slot->pending, slot->pending + count, slot->pending_length);
        } else if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            return;
        } else {
            close_slot_locked(slot, true);
            return;
        }
    }
}

static void close_all(void)
{
    xSemaphoreTake(table_lock, portMAX_DELAY);
    for (int i = 0; i < LINK_SLOTS; ++i) if (slots[i].used) close_slot_locked(&slots[i], false);
    xSemaphoreGive(table_lock);
}

static uint16_t read_port(const buddy_usb_frame_t *frame)
{
    return (uint16_t)(frame->payload[0] | (frame->payload[1] << 8));
}

static void open_channel(const buddy_usb_frame_t *frame)
{
    uint8_t status = 1;
    xSemaphoreTake(table_lock, portMAX_DELAY);
    slot_t *free_slot = NULL;
    for (int i = 0; i < LINK_SLOTS && !free_slot; ++i) if (!slots[i].used) free_slot = &slots[i];
    if (frame->length == 2 && read_port(frame) == allowed_tcp && !find_slot_locked(frame->chan) && free_slot) {
        int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        struct sockaddr_in server = {.sin_family = AF_INET, .sin_port = htons(allowed_tcp), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
        uint8_t *pending = heap_caps_malloc(LINK_PENDING_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (pending && fd >= 0 && connect(fd, (struct sockaddr *)&server, sizeof(server)) == 0) {
            *free_slot = (slot_t){.used = true, .chan = frame->chan, .fd = fd, .pending = pending};
            status = 0;
        } else {
            if (fd >= 0) close(fd);
            free(pending);
        }
    }
    xSemaphoreGive(table_lock);
    if (status) ESP_LOGW(TAG, "Refused channel %u", frame->chan);
    link_send(BUDDY_USB_OPENED, frame->chan, &status, 1);
}

static void write_channel(const buddy_usb_frame_t *frame)
{
    const int64_t give_up = esp_timer_get_time() + LINK_SEND_TIMEOUT_S * 1000000LL;
    xSemaphoreTake(table_lock, portMAX_DELAY);
    slot_t *slot = find_slot_locked(frame->chan);
    bool unknown = slot == NULL;
    /* Only this channel's own full buffer makes the link wait, and never with the table locked. */
    while (slot && slot->pending_length + frame->length > LINK_PENDING_BYTES) {
        flush_locked(slot);
        if (slot->closing) { slot = NULL; break; }
        if (slot->pending_length + frame->length <= LINK_PENDING_BYTES) break;
        if (esp_timer_get_time() >= give_up) {
            ESP_LOGW(TAG, "Channel %u stopped reading; closing it", frame->chan);
            close_slot_locked(slot, true);
            slot = NULL;
            break;
        }
        xSemaphoreGive(table_lock);
        vTaskDelay(pdMS_TO_TICKS(5));
        xSemaphoreTake(table_lock, portMAX_DELAY);
        slot = find_slot_locked(frame->chan);
    }
    if (slot) {
        memcpy(slot->pending + slot->pending_length, frame->payload, frame->length);
        slot->pending_length += frame->length;
        flush_locked(slot);
    }
    xSemaphoreGive(table_lock);
    /* Data for a channel this side no longer has: say so, so the PC stops using it. */
    if (unknown) link_send(BUDDY_USB_CLOSE, frame->chan, NULL, 0);
}

/* Bytes read from the USB port and not yet counted back to the PC (the RX task's own). */
static uint32_t unreported;

static void send_credit(void)
{
    uint16_t value = (uint16_t)(unreported > 0xFFFF ? 0xFFFF : unreported);
    unreported -= value;
    uint8_t payload[2] = {(uint8_t)(value & 0xFF), (uint8_t)(value >> 8)};
    link_send(BUDDY_USB_CREDIT, 0, payload, sizeof(payload));
}

static void handle(const buddy_usb_frame_t *frame)
{
    switch (frame->type) {
    case BUDDY_USB_RESET:
        close_all();
        /* A new PC session: settle the count, which also tells it this display counts. */
        send_credit();
        break;
    case BUDDY_USB_OPEN:
        open_channel(frame);
        break;
    case BUDDY_USB_DATA:
        write_channel(frame);
        break;
    case BUDDY_USB_CLOSE:
        xSemaphoreTake(table_lock, portMAX_DELAY);
        close_slot_locked(find_slot_locked(frame->chan), false);
        xSemaphoreGive(table_lock);
        break;
    case BUDDY_USB_DGRAM:
        if (frame->length > 2 && read_port(frame) == allowed_udp) {
            struct sockaddr_in target = {.sin_family = AF_INET, .sin_port = htons(allowed_udp), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
            sendto(datagram_fd, frame->payload + 2, frame->length - 2, 0, (struct sockaddr *)&target, sizeof(target));
        }
        break;
    default:
        break;
    }
}

static void rx_task(void *argument)
{
    static buddy_usb_decoder_t decoder;
    static uint8_t buffer[512];
    buddy_usb_frame_t frame;
    buddy_usb_decoder_init(&decoder);
    for (;;) {
        int count = usb_serial_jtag_read_bytes(buffer, sizeof(buffer), portMAX_DELAY);
        for (int i = 0; i < count; ++i) {
            ++unreported;
            if (buddy_usb_decoder_feed(&decoder, buffer[i], &frame)) handle(&frame);
        }
        /* Counted once handled, so a PC waiting for room knows the bytes have left the buffer. */
        if (unreported >= LINK_CREDIT_STEP) send_credit();
    }
}

static void tx_task(void *argument)
{
    static uint8_t buffer[BUDDY_USB_MAX_PAYLOAD];
    for (;;) {
        fd_set readable, writable;
        FD_ZERO(&readable);
        FD_ZERO(&writable);
        int highest = datagram_fd;
        FD_SET(datagram_fd, &readable);
        uint8_t closed[LINK_SLOTS];
        int closed_count = 0;
        xSemaphoreTake(table_lock, portMAX_DELAY);
        for (int i = 0; i < LINK_SLOTS; ++i) {
            if (!slots[i].used) continue;
            if (slots[i].closing) {
                close(slots[i].fd);
                free(slots[i].pending);
                if (slots[i].notify) closed[closed_count++] = slots[i].chan;
                slots[i] = (slot_t){0};
                continue;
            }
            FD_SET(slots[i].fd, &readable);
            if (slots[i].pending_length) FD_SET(slots[i].fd, &writable);
            if (slots[i].fd > highest) highest = slots[i].fd;
        }
        xSemaphoreGive(table_lock);
        for (int i = 0; i < closed_count; ++i) link_send(BUDDY_USB_CLOSE, closed[i], NULL, 0);

        struct timeval wait = {.tv_usec = 50000};
        if (select(highest + 1, &readable, &writable, NULL, &wait) <= 0) continue;
        if (FD_ISSET(datagram_fd, &readable)) {
            struct sockaddr_in source;
            socklen_t size = sizeof(source);
            int count = recvfrom(datagram_fd, buffer + 2, sizeof(buffer) - 2, 0, (struct sockaddr *)&source, &size);
            if (count > 0) {
                uint16_t port = ntohs(source.sin_port);
                buffer[0] = (uint8_t)(port & 0xFF);
                buffer[1] = (uint8_t)(port >> 8);
                link_send(BUDDY_USB_DGRAM, 0, buffer, (size_t)count + 2);
            }
        }
        for (int i = 0; i < LINK_SLOTS; ++i) {
            xSemaphoreTake(table_lock, portMAX_DELAY);
            /* Room again in a socket that had to leave bytes waiting. */
            if (slots[i].used && !slots[i].closing && slots[i].pending_length && FD_ISSET(slots[i].fd, &writable))
                flush_locked(&slots[i]);
            bool ready = slots[i].used && !slots[i].closing && FD_ISSET(slots[i].fd, &readable);
            int fd = slots[i].fd;
            uint8_t chan = slots[i].chan;
            xSemaphoreGive(table_lock);
            if (!ready) continue;
            int count = recv(fd, buffer, sizeof(buffer), MSG_DONTWAIT);
            if (count > 0) {
                link_send(BUDDY_USB_DATA, chan, buffer, (size_t)count);
            } else if (count == 0 || (errno != EAGAIN && errno != EWOULDBLOCK)) {
                xSemaphoreTake(table_lock, portMAX_DELAY);
                close_slot_locked(&slots[i], true);
                xSemaphoreGive(table_lock);
            }
        }
    }
}

esp_err_t buddy_usb_link_start(uint16_t tcp_port, uint16_t udp_port)
{
    allowed_tcp = tcp_port;
    allowed_udp = udp_port;
    table_lock = xSemaphoreCreateMutex();
    usb_lock = xSemaphoreCreateMutex();
    ESP_RETURN_ON_FALSE(table_lock && usb_lock, ESP_ERR_NO_MEM, TAG, "Locks");
    usb_serial_jtag_driver_config_t config = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    config.rx_buffer_size = LINK_RX_BUFFER;
    config.tx_buffer_size = 4096;
    ESP_RETURN_ON_ERROR(usb_serial_jtag_driver_install(&config), TAG, "USB Serial/JTAG driver");
    datagram_fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    ESP_RETURN_ON_FALSE(datagram_fd >= 0, ESP_ERR_NO_MEM, TAG, "Datagram socket");
    struct sockaddr_in local = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    ESP_RETURN_ON_FALSE(bind(datagram_fd, (struct sockaddr *)&local, sizeof(local)) == 0, ESP_FAIL, TAG, "Datagram bind");
    /* Before any channel exists: the PC drops whatever it had open with an earlier boot. */
    link_send(BUDDY_USB_RESET, 0, NULL, 0);
    send_credit();
    ESP_RETURN_ON_FALSE(xTaskCreate(rx_task, "usb_link_rx", 4096, NULL, 5, NULL) == pdPASS &&
                        xTaskCreate(tx_task, "usb_link_tx", 4096, NULL, 5, NULL) == pdPASS, ESP_ERR_NO_MEM, TAG, "Tasks");
    ESP_LOGI(TAG, "PC link on the USB port: TCP %u, discovery %u", tcp_port, udp_port);
    return ESP_OK;
}

#else

esp_err_t buddy_usb_link_start(uint16_t tcp_port, uint16_t udp_port)
{
    (void)tcp_port;
    (void)udp_port;
    return ESP_ERR_NOT_SUPPORTED;
}

#endif
