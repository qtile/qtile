#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "client-base.h"
#include "xdg-shell-client-protocol.h"

#define WINDOW_WIDTH 300
#define WINDOW_HEIGHT 300
#define POPUP_WIDTH 200
#define POPUP_HEIGHT 200

struct test_state {
    struct client_state base;

    struct xdg_wm_base *xdg_wm_base;
    struct wl_surface *surface;
    struct xdg_surface *xdg_surface;
    struct xdg_toplevel *toplevel;
    struct buffer *buffer;

    struct wl_surface *popup_surface;
    struct xdg_surface *popup_xdg_surface;
    struct xdg_popup *popup;
    struct buffer *popup_buffer;
    bool popup_done;

    struct wl_keyboard *keyboard;
    uint32_t keypress;
};

static void toplevel_close(void *data, struct xdg_toplevel *toplevel) {
    (void)data;
    (void)toplevel;
    exit(0);
}

static void toplevel_configure(void *data, struct xdg_toplevel *toplevel, int32_t width,
                               int32_t height, struct wl_array *states) {
    (void)data;
    (void)toplevel;
    (void)width;
    (void)height;
    (void)states;
}

static const struct xdg_toplevel_listener toplevel_listener = {
    .configure = toplevel_configure,
    .close = toplevel_close,
};

static void xdg_surface_configure(void *data, struct xdg_surface *xdg_surface, uint32_t serial) {
    struct test_state *state = data;
    xdg_surface_ack_configure(xdg_surface, serial);
    wl_surface_commit(state->surface);
}

static const struct xdg_surface_listener xdg_surface_listener = {
    .configure = xdg_surface_configure,
};

static void popup_xdg_surface_configure(void *data, struct xdg_surface *xdg_surface,
                                        uint32_t serial) {
    struct test_state *state = data;
    xdg_surface_ack_configure(xdg_surface, serial);
    if (state->popup_surface != NULL) {
        wl_surface_commit(state->popup_surface);
    }
}

static const struct xdg_surface_listener popup_xdg_surface_listener = {
    .configure = popup_xdg_surface_configure,
};

static void popup_destroy(struct test_state *state) {
    if (state->popup != NULL) {
        xdg_popup_destroy(state->popup);
        state->popup = NULL;
    }
    if (state->popup_xdg_surface != NULL) {
        xdg_surface_destroy(state->popup_xdg_surface);
        state->popup_xdg_surface = NULL;
    }
    if (state->popup_surface != NULL) {
        wl_surface_destroy(state->popup_surface);
        state->popup_surface = NULL;
    }
    if (state->popup_buffer != NULL) {
        destroy_buffer(state->popup_buffer);
        state->popup_buffer = NULL;
    }
}

static void popup_configure(void *data, struct xdg_popup *popup, int32_t x, int32_t y,
                            int32_t width, int32_t height) {
    (void)data;
    (void)popup;
    (void)x;
    (void)y;
    (void)width;
    (void)height;
}

static void popup_done(void *data, struct xdg_popup *popup) {
    struct test_state *state = data;
    state->popup_done = true;
    popup_destroy(state);
}

static const struct xdg_popup_listener popup_listener = {
    .configure = popup_configure,
    .popup_done = popup_done,
};

static void wm_ping(void *data, struct xdg_wm_base *wm, uint32_t serial) {
    (void)data;
    xdg_wm_base_pong(wm, serial);
}

static const struct xdg_wm_base_listener xdg_wm_base_listener = {
    .ping = wm_ping,
};

static void keyboard_keymap(void *data, struct wl_keyboard *keyboard, uint32_t format, int fd,
                            uint32_t size) {
    (void)data;
    (void)keyboard;
    (void)format;
    (void)size;
    close(fd);
}

static void keyboard_enter(void *data, struct wl_keyboard *keyboard, uint32_t serial,
                           struct wl_surface *surface, struct wl_array *keys) {
    (void)data;
    (void)keyboard;
    (void)serial;
    (void)surface;
    (void)keys;
}

static void keyboard_leave(void *data, struct wl_keyboard *keyboard, uint32_t serial,
                           struct wl_surface *surface) {
    (void)data;
    (void)keyboard;
    (void)serial;
    (void)surface;
}

static void keyboard_key(void *data, struct wl_keyboard *keyboard, uint32_t serial, uint32_t time,
                         uint32_t key, uint32_t state) {
    (void)keyboard;
    (void)serial;
    (void)time;

    struct test_state *test_state = data;
    if (state == WL_KEYBOARD_KEY_STATE_PRESSED) {
        test_state->keypress = key;
    }
}

static void keyboard_modifiers(void *data, struct wl_keyboard *keyboard, uint32_t serial,
                               uint32_t depressed, uint32_t latched, uint32_t locked,
                               uint32_t group) {
    (void)data;
    (void)keyboard;
    (void)serial;
    (void)depressed;
    (void)latched;
    (void)locked;
    (void)group;
}

static void keyboard_repeat_info(void *data, struct wl_keyboard *keyboard, int32_t rate,
                                 int32_t delay) {
    (void)data;
    (void)keyboard;
    (void)rate;
    (void)delay;
}

static const struct wl_keyboard_listener keyboard_listener = {
    .keymap = keyboard_keymap,
    .enter = keyboard_enter,
    .leave = keyboard_leave,
    .key = keyboard_key,
    .modifiers = keyboard_modifiers,
    .repeat_info = keyboard_repeat_info,
};

static void seat_capabilities(void *data, struct wl_seat *seat, uint32_t capabilities) {
    struct test_state *state = data;

    if ((capabilities & WL_SEAT_CAPABILITY_KEYBOARD) && state->keyboard == NULL) {
        state->keyboard = wl_seat_get_keyboard(seat);
        wl_keyboard_add_listener(state->keyboard, &keyboard_listener, state);
    } else if (!(capabilities & WL_SEAT_CAPABILITY_KEYBOARD) && state->keyboard != NULL) {
        wl_keyboard_destroy(state->keyboard);
        state->keyboard = NULL;
    }
}

static void seat_name(void *data, struct wl_seat *seat, const char *name) {
    (void)data;
    (void)seat;
    (void)name;
}

static const struct wl_seat_listener seat_listener = {
    .capabilities = seat_capabilities,
    .name = seat_name,
};

static void registry_handler(struct client_state *base, struct wl_registry *registry, uint32_t name,
                             const char *interface, uint32_t version) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(interface, xdg_wm_base_interface.name) == 0) {
        state->xdg_wm_base = wl_registry_bind(registry, name, &xdg_wm_base_interface, 1);
        xdg_wm_base_add_listener(state->xdg_wm_base, &xdg_wm_base_listener, state);
    } else if (strcmp(interface, wl_seat_interface.name) == 0) {
        // The seat is already bound but we want a listener for keyboard events
        wl_seat_add_listener(base->seat, &seat_listener, state);
    }
}

static void cmd_show(struct test_state *state, const char *title) {
    if (state->surface != NULL) {
        test_error("window already exists");
        return;
    }

    state->surface = wl_compositor_create_surface(state->base.compositor);
    state->xdg_surface = xdg_wm_base_get_xdg_surface(state->xdg_wm_base, state->surface);
    state->toplevel = xdg_surface_get_toplevel(state->xdg_surface);

    xdg_surface_add_listener(state->xdg_surface, &xdg_surface_listener, state);
    xdg_toplevel_add_listener(state->toplevel, &toplevel_listener, state);
    xdg_toplevel_set_title(state->toplevel, title != NULL ? title : "popup-focus");

    // Fixed size so qtile floats the window
    xdg_toplevel_set_min_size(state->toplevel, WINDOW_WIDTH, WINDOW_HEIGHT);
    xdg_toplevel_set_max_size(state->toplevel, WINDOW_WIDTH, WINDOW_HEIGHT);

    wl_surface_commit(state->surface);
    do_roundtrip(&state->base);

    state->buffer = create_buffer(&state->base, WINDOW_WIDTH, WINDOW_HEIGHT, 0xFF606060);
    wl_surface_attach(state->surface, state->buffer->wl_buffer, 0, 0);
    wl_surface_damage_buffer(state->surface, 0, 0, INT32_MAX, INT32_MAX);
    wl_surface_commit(state->surface);
    do_roundtrip(&state->base);

    test_ok();
}

static void cmd_popup(struct test_state *state) {
    if (state->surface == NULL) {
        test_error("popup requires a window");
        return;
    }
    if (state->popup != NULL) {
        test_error("popup already exists");
        return;
    }

    state->popup_done = false;

    struct xdg_positioner *positioner = xdg_wm_base_create_positioner(state->xdg_wm_base);
    xdg_positioner_set_size(positioner, POPUP_WIDTH, POPUP_HEIGHT);
    xdg_positioner_set_anchor_rect(positioner, 0, 0, 1, 1);
    xdg_positioner_set_anchor(positioner, XDG_POSITIONER_ANCHOR_BOTTOM_RIGHT);
    xdg_positioner_set_gravity(positioner, XDG_POSITIONER_GRAVITY_BOTTOM_RIGHT);

    state->popup_surface = wl_compositor_create_surface(state->base.compositor);
    state->popup_xdg_surface =
        xdg_wm_base_get_xdg_surface(state->xdg_wm_base, state->popup_surface);
    state->popup = xdg_surface_get_popup(state->popup_xdg_surface, state->xdg_surface, positioner);
    xdg_positioner_destroy(positioner);

    xdg_surface_add_listener(state->popup_xdg_surface, &popup_xdg_surface_listener, state);
    xdg_popup_add_listener(state->popup, &popup_listener, state);

    // Grab the seat before the initial commit; the compositor ignores the serial.
    xdg_popup_grab(state->popup, state->base.seat, 0);

    wl_surface_commit(state->popup_surface);
    do_roundtrip(&state->base);

    state->popup_buffer = create_buffer(&state->base, POPUP_WIDTH, POPUP_HEIGHT, 0xFF206020);
    wl_surface_attach(state->popup_surface, state->popup_buffer->wl_buffer, 0, 0);
    wl_surface_damage_buffer(state->popup_surface, 0, 0, INT32_MAX, INT32_MAX);
    wl_surface_commit(state->popup_surface);
    do_roundtrip(&state->base);

    test_ok();
}

static bool dispatch_command(struct client_state *base, const char *command, const char *arg) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(command, "show") == 0) {
        cmd_show(state, arg);
    } else if (strcmp(command, "popup") == 0) {
        cmd_popup(state);
    } else if (strcmp(command, "get_keypress") == 0) {
        test_message("key: %u", state->keypress);
        test_ok();
    } else if (strcmp(command, "clear_keypress") == 0) {
        state->keypress = 0;
        test_ok();
    } else if (strcmp(command, "get_popup_done") == 0) {
        if (state->popup_done) {
            test_true();
        } else {
            test_false();
        }
    } else {
        test_error("unknown command: %s", command);
    }

    return true;
}

static void cleanup(struct client_state *base) {
    struct test_state *state = (struct test_state *)base;

    popup_destroy(state);

    if (state->toplevel != NULL) {
        xdg_toplevel_destroy(state->toplevel);
        state->toplevel = NULL;
    }
    if (state->xdg_surface != NULL) {
        xdg_surface_destroy(state->xdg_surface);
        state->xdg_surface = NULL;
    }
    if (state->surface != NULL) {
        wl_surface_destroy(state->surface);
        state->surface = NULL;
    }
    if (state->buffer != NULL) {
        destroy_buffer(state->buffer);
        state->buffer = NULL;
    }
}

int main(void) {
    struct test_state state = {0};

    const struct client_ops ops = {
        .registry_global = registry_handler,
        .dispatch_command = dispatch_command,
        .cleanup = cleanup,
    };

    return client_run(&state.base, &ops);
}
