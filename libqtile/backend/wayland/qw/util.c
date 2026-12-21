#include "util.h"
#include "server.h"
#include "xdg-view.h"
#include <math.h>
#include <string.h>
#include <wlr/config.h>
#include <wlr/types/wlr_foreign_toplevel_management_v1.h>
#include <wlr/types/wlr_keyboard.h>
#include <wlr/types/wlr_subcompositor.h>
#include <wlr/types/wlr_xdg_shell.h>
#if WLR_HAS_XWAYLAND
#include "xwayland-view.h"
#endif

// Array of Linux input event button codes (from linux/input-event-codes.h)
// These codes represent mouse buttons and scroll events
static const uint32_t button_mappings[] = {
    // BTN_LEFT (left mouse button)
    0x110,
    // BTN_MIDDLE (middle mouse button)
    0x112,
    // BTN_RIGHT (right mouse button)
    0x111,
    BUTTON_SCROLL_UP,
    BUTTON_SCROLL_DOWN,
    BUTTON_SCROLL_LEFT,
    BUTTON_SCROLL_RIGHT,
    // BTN_SIDE (side mouse button)
    0x113,
    // BTN_EXTRA (extra mouse button)
    0x114,
};

int qw_util_get_button_idx(uint32_t button_code) {
    // Calculate the number of elements in the mappings array
    int n = sizeof(button_mappings) / sizeof(button_mappings[0]);

    for (int i = 0; i < n; ++i) {
        if (button_code == button_mappings[i]) {
            // Return the 1-based index of the button mapping
            return i + 1;
        }
    }

    return 0;
}

uint32_t qw_util_get_button_code(int button_idx) {
    int n = sizeof(button_mappings) / sizeof(button_mappings[0]);

    if (button_idx < 1 || button_idx > n) {
        return 0;
    }

    return button_mappings[button_idx - 1];
}

int qw_util_get_modifier_code(const char *codestr) {
    struct code_mapping {
        const char *name;
        enum wlr_keyboard_modifier mod;
    };

    // Mapping from modifier key names to Wayland keyboard modifier enums
    // clang-format off
    struct code_mapping mappings[] = {
        {"shift", WLR_MODIFIER_SHIFT},
        {"lock", WLR_MODIFIER_CAPS},
        {"control", WLR_MODIFIER_CTRL},
        {"mod1", WLR_MODIFIER_ALT},
        {"mod2", WLR_MODIFIER_MOD2},
        {"mod3", WLR_MODIFIER_MOD3},
        {"mod4", WLR_MODIFIER_LOGO},
        {"mod5", WLR_MODIFIER_MOD5}
    };
    // clang-format on

    size_t n = sizeof(mappings) / sizeof(mappings[0]);

    // Search for the modifier name matching the input string
    for (size_t i = 0; i < n; ++i) {
        if (strcmp(codestr, mappings[i].name) == 0) {
            return mappings[i].mod;
        }
    }

    return -1;
}

xkb_keysym_t qwu_keysym_from_name(const char *name) {
    return xkb_keysym_from_name(name, XKB_KEYSYM_CASE_INSENSITIVE);
}

bool qw_surfaces_on_same_output(struct wlr_surface *surface_a, struct wlr_surface *surface_b) {
    if (surface_a == NULL || surface_b == NULL) {
        return false;
    }

    struct wlr_surface_output *output_a;
    wl_list_for_each(output_a, &surface_a->current_outputs, link) {
        struct wlr_surface_output *output_b;
        wl_list_for_each(output_b, &surface_b->current_outputs, link) {
            if (output_a->output == output_b->output) {
                return true;
            }
        }
    }
    return false;
}

struct qw_view *qw_view_from_wlr_surface(struct wlr_surface *surface, bool *is_layer_surface,
                                         bool *is_session_lock_surface) {
    bool dummy_is_layer_surface, dummy_is_session_lock_surface;
    if (is_layer_surface == NULL)
        is_layer_surface = &dummy_is_layer_surface;
    if (is_session_lock_surface == NULL)
        is_session_lock_surface = &dummy_is_session_lock_surface;

    *is_layer_surface = false;
    *is_session_lock_surface = false;

    struct wlr_xdg_surface *xdg_surface;
    xdg_surface = wlr_xdg_surface_try_from_wlr_surface(surface);
    if (xdg_surface != NULL) {
        struct qw_xdg_view *xdg_view = xdg_surface->data;
        if (xdg_view != NULL) {
            return &xdg_view->base;
        }
        return NULL;
    }

#if WLR_HAS_XWAYLAND
    struct wlr_xwayland_surface *xwayland_surface;
    xwayland_surface = wlr_xwayland_surface_try_from_wlr_surface(surface);
    if (xwayland_surface != NULL) {
        struct qw_xwayland_view *xwayland_view = xwayland_surface->data;
        if (xwayland_view != NULL) {
            return &xwayland_view->base;
        }
        return NULL;
    }
#endif

    struct wlr_subsurface *subsurface;
    subsurface = wlr_subsurface_try_from_wlr_surface(surface);
    if (subsurface != NULL) {
        return qw_view_from_wlr_surface(subsurface->parent, is_layer_surface,
                                        is_session_lock_surface);
    }

    if (wlr_layer_surface_v1_try_from_wlr_surface(surface) != NULL) {
        *is_layer_surface = true;
        return NULL;
    }

    if (wlr_session_lock_surface_v1_try_from_wlr_surface(surface) != NULL) {
        *is_session_lock_surface = true;
        return NULL;
    }

    return NULL;
}

void qw_util_premultiply_rgba(const float rgba[4], float opacity, float out[4]) {
    float alpha = rgba[3] * opacity;

    out[0] = rgba[0] * alpha;
    out[1] = rgba[1] * alpha;
    out[2] = rgba[2] * alpha;
    out[3] = alpha;
}

struct wlr_box qw_util_scale_box_outward(int x, int y, int width, int height, double scale,
                                         int buffer_width, int buffer_height) {
    int x0 = (int)floor(x * scale);
    int y0 = (int)floor(y * scale);
    int x1 = (int)ceil((x + width) * scale);
    int y1 = (int)ceil((y + height) * scale);
    int max_x = (int)(buffer_width * scale);
    int max_y = (int)(buffer_height * scale);
    if (x1 > max_x)
        x1 = max_x;
    if (y1 > max_y)
        y1 = max_y;
    return (struct wlr_box){.x = x0, .y = y0, .width = x1 - x0, .height = y1 - y0};
}
