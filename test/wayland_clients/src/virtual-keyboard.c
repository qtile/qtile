#define _GNU_SOURCE

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <xkbcommon/xkbcommon.h>

#include "client-base.h"
#include "virtual-keyboard-unstable-v1-client-protocol.h"

// Standard XKB modifier bitmasks for US QWERTY keymap
#define MOD_SHIFT (1U << 0)   // 0x01
#define MOD_CONTROL (1U << 2) // 0x04
#define MOD_ALT (1U << 3)     // 0x08
#define MOD_SUPER (1U << 6)   // 0x40

struct test_state {
    struct client_state base;
    struct zwp_virtual_keyboard_manager_v1 *vkeyboard_mgr;
    struct zwp_virtual_keyboard_v1 *vkeyboard;
    uint32_t active_mods;
    struct xkb_context *xkb_context;
    struct xkb_keymap *xkb_keymap;
    struct xkb_state *xkb_state;
};

// Standard US QWERTY keymap in XKB v1 format, with an explicit KEYPAD type so
// the test does not depend on the installed xkeyboard-config version
static const char *default_xkb_keymap = "xkb_keymap {\n"
                                        "   xkb_keycodes  { include \"evdev+aliases(qwerty)\" };\n"
                                        "   xkb_types     {\n"
                                        "       include \"complete\"\n"
                                        "       type \"KEYPAD\" {\n"
                                        "           modifiers = Shift + NumLock;\n"
                                        "           map[None] = Level1;\n"
                                        "           map[Shift] = Level2;\n"
                                        "           map[NumLock] = Level2;\n"
                                        "           map[Shift+NumLock] = Level1;\n"
                                        "           level_name[Level1] = \"Base\";\n"
                                        "           level_name[Level2] = \"Number\";\n"
                                        "       };\n"
                                        "   };\n"
                                        "   xkb_compat    { include \"complete\" };\n"
                                        "   xkb_symbols   { include \"pc+us+inet(evdev)\" };\n"
                                        "   xkb_geometry  { include \"pc(pc105)\" };\n"
                                        "};\n";

static int create_memfd_with_data(const char *data, size_t size) {
    int fd = memfd_create("test-virtual-keyboard-keymap", MFD_CLOEXEC);
    if (fd < 0) {
        return -1;
    }

    // Expand memory size
    if (ftruncate(fd, size) < 0) {
        close(fd);
        return -1;
    }

    // Memory map and write the keymap string into the fd
    void *ptr = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (ptr == MAP_FAILED) {
        close(fd);
        return -1;
    }

    memcpy(ptr, data, size);
    munmap(ptr, size);

    return fd;
}

int send_virtual_keyboard_keymap(struct zwp_virtual_keyboard_v1 *vkeyboard) {
    size_t keymap_size = strlen(default_xkb_keymap) + 1; // Include null terminator

    int fd = create_memfd_with_data(default_xkb_keymap, keymap_size);
    if (fd < 0) {
        return -1;
    }

    zwp_virtual_keyboard_v1_keymap(vkeyboard, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd,
                                   (uint32_t)keymap_size);

    // Compositor duplicates/maps the fd upon receiving the request; we close our local fd
    close(fd);
    return 0;
}

static void init_xkb_state(struct test_state *state) {
    state->xkb_context = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (state->xkb_context == NULL) {
        test_error("failed to create XKB context");
        return;
    }

    state->xkb_keymap =
        xkb_keymap_new_from_string(state->xkb_context, default_xkb_keymap,
                                   XKB_KEYMAP_FORMAT_TEXT_V1, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (state->xkb_keymap == NULL) {
        test_error("failed to create XKB keymap");
        return;
    }

    state->xkb_state = xkb_state_new(state->xkb_keymap);
    if (state->xkb_state == NULL) {
        test_error("failed to create XKB state");
    }
}

static void registry_handler(struct client_state *base, struct wl_registry *registry, uint32_t name,
                             const char *interface, uint32_t version) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(interface, zwp_virtual_keyboard_manager_v1_interface.name) == 0) {
        state->vkeyboard_mgr =
            wl_registry_bind(registry, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    }

    if (state->vkeyboard == NULL && state->vkeyboard_mgr != NULL && state->base.seat != NULL) {
        state->vkeyboard = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(
            state->vkeyboard_mgr, state->base.seat);
        send_virtual_keyboard_keymap(state->vkeyboard);
        init_xkb_state(state);
    }
}

static void push_modifiers(struct test_state *state) {
    if (state->vkeyboard == NULL) {
        test_error("no virtual keyboard.");
        return;
    }

    uint32_t depressed = state->active_mods;
    uint32_t latched = 0;
    uint32_t locked = 0;
    uint32_t group = 0;
    if (state->xkb_state != NULL) {
        depressed |= xkb_state_serialize_mods(state->xkb_state, XKB_STATE_MODS_DEPRESSED);
        latched = xkb_state_serialize_mods(state->xkb_state, XKB_STATE_MODS_LATCHED);
        locked = xkb_state_serialize_mods(state->xkb_state, XKB_STATE_MODS_LOCKED);
        group = xkb_state_serialize_layout(state->xkb_state, XKB_STATE_LAYOUT_EFFECTIVE);
    }
    zwp_virtual_keyboard_v1_modifiers(state->vkeyboard, depressed, latched, locked, group);
}

static void send_modifiers(struct test_state *state) {
    push_modifiers(state);
    do_roundtrip(&state->base);
    test_ok();
}

static void send_key(struct test_state *state, uint32_t keycode, uint32_t key_state) {
    if (state->vkeyboard == NULL) {
        test_error("no virtual keyboard.");
        return;
    }

    // Ensure compositor has active modifier state before sending keypress
    push_modifiers(state);
    do_roundtrip(&state->base);

    uint32_t time_ms = 0;
    zwp_virtual_keyboard_v1_key(state->vkeyboard, time_ms, keycode, key_state);
    if (state->xkb_state != NULL) {
        xkb_state_update_key(state->xkb_state, keycode + 8,
                             key_state == WL_KEYBOARD_KEY_STATE_PRESSED ? XKB_KEY_DOWN
                                                                        : XKB_KEY_UP);
        // Key events can change the modifier/lock state, so update the compositor.
        push_modifiers(state);
    }
    // wl_display_flush(client->display);
    do_roundtrip(&state->base);
    test_ok();
}

static bool dispatch_command(struct client_state *base, const char *cmd, const char *arg) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(cmd, "press") == 0) {
        if (arg == NULL) {
            test_error("press requires a keycode.");
        } else {
            send_key(state, atoi(arg), WL_KEYBOARD_KEY_STATE_PRESSED);
        }
    } else if (strcmp(cmd, "release") == 0) {
        if (arg == NULL) {
            test_error("release requires a keycode.");
        } else {
            send_key(state, atoi(arg), WL_KEYBOARD_KEY_STATE_RELEASED);
        }
    } else if (strcmp(cmd, "tap") == 0) {
        if (arg == NULL) {
            test_error("tap requires a keycode.");
        } else {
            send_key(state, atoi(arg), WL_KEYBOARD_KEY_STATE_PRESSED);
            send_key(state, atoi(arg), WL_KEYBOARD_KEY_STATE_RELEASED);
        }
    } else if (strcmp(cmd, "set_modifier") == 0) {
        if (arg == NULL) {
            test_error("set_modifier requires a modifier name.");
        } else if (strcmp(arg, "shift") == 0) {
            state->active_mods |= MOD_SHIFT;
            send_modifiers(state);
        } else if (strcmp(arg, "control") == 0) {
            state->active_mods |= MOD_CONTROL;
            send_modifiers(state);
        } else if (strcmp(arg, "alt") == 0) {
            state->active_mods |= MOD_ALT;
            send_modifiers(state);
        } else if (strcmp(arg, "super") == 0) {
            state->active_mods |= MOD_SUPER;
            send_modifiers(state);
        } else {
            test_error("Unknown modifier: %s", arg);
        }
    } else if (strcmp(cmd, "clear_modifiers") == 0) {
        state->active_mods = 0;
        send_modifiers(state);
    } else if (strcmp(cmd, "quit") == 0) {
        return false;
    }
    return true;
}

void cleanup(struct client_state *base) {
    struct test_state *state = (struct test_state *)base;

    if (state->vkeyboard) {
        zwp_virtual_keyboard_v1_destroy(state->vkeyboard);
    }
    if (state->vkeyboard_mgr) {
        zwp_virtual_keyboard_manager_v1_destroy(state->vkeyboard_mgr);
    }
    if (state->xkb_state) {
        xkb_state_unref(state->xkb_state);
    }
    if (state->xkb_keymap) {
        xkb_keymap_unref(state->xkb_keymap);
    }
    if (state->xkb_context) {
        xkb_context_unref(state->xkb_context);
    }
}

int main(void) {
    struct test_state state = {0};

    const struct client_ops ops = {.registry_global = registry_handler,
                                   .dispatch_command = dispatch_command,
                                   .cleanup = cleanup};

    return client_run(&state.base, &ops);
}
