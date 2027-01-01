#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "client-base.h"
#include "tearing-control-v1-client-protocol.h"

struct test_state {
    struct client_state base;
    struct wl_surface *surface;
    struct wp_tearing_control_manager_v1 *tearing_manager;
    struct wp_tearing_control_v1 *tearing_control;
};

static void registry_handler(struct client_state *base, struct wl_registry *registry, uint32_t name,
                             const char *interface, uint32_t version) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(interface, wp_tearing_control_manager_v1_interface.name) == 0) {
        uint32_t bind_ver = version < 1 ? version : 1;
        state->tearing_manager =
            wl_registry_bind(registry, name, &wp_tearing_control_manager_v1_interface, bind_ver);
    }
}

static bool ensure_surface(struct test_state *state) {
    if (state->base.compositor == NULL) {
        test_error("wl_compositor not bound");
        return false;
    }
    if (state->surface == NULL) {
        state->surface = wl_compositor_create_surface(state->base.compositor);
        if (state->surface == NULL) {
            test_error("failed to create wl_surface");
            return false;
        }
    }
    return true;
}

static bool ensure_tearing_control(struct test_state *state) {
    if (state->tearing_manager == NULL) {
        test_error("wp_tearing_control_manager_v1 not advertised");
        return false;
    }
    if (!ensure_surface(state)) {
        return false;
    }
    if (state->tearing_control == NULL) {
        state->tearing_control = wp_tearing_control_manager_v1_get_tearing_control(
            state->tearing_manager, state->surface);
        if (state->tearing_control == NULL) {
            test_error("failed to create wp_tearing_control_v1");
            return false;
        }
    }
    return true;
}

static bool dispatch_command(struct client_state *base, const char *cmd, const char *arg) {
    struct test_state *state = (struct test_state *)base;

    if (strcmp(cmd, "has_manager") == 0) {
        if (state->tearing_manager != NULL) {
            test_ok();
        } else {
            test_error("missing wp_tearing_control_manager_v1");
        }
        return true;
    }

    if (strcmp(cmd, "set_hint") == 0) {
        if (!ensure_tearing_control(state)) {
            return true;
        }

        enum wp_tearing_control_v1_presentation_hint hint;
        if (arg != NULL && strcmp(arg, "async") == 0) {
            hint = WP_TEARING_CONTROL_V1_PRESENTATION_HINT_ASYNC;
        } else if (arg != NULL && strcmp(arg, "vsync") == 0) {
            hint = WP_TEARING_CONTROL_V1_PRESENTATION_HINT_VSYNC;
        } else {
            test_error("expected 'async' or 'vsync'");
            return true;
        }

        wp_tearing_control_v1_set_presentation_hint(state->tearing_control, hint);
        wl_display_flush(base->display);
        test_ok();
        return true;
    }

    if (strcmp(cmd, "commit") == 0) {
        if (!ensure_surface(state)) {
            return true;
        }
        wl_surface_commit(state->surface);
        wl_display_flush(base->display);
        test_ok();
        return true;
    }

    if (strcmp(cmd, "destroy_surface") == 0) {
        if (state->surface != NULL) {
            wl_surface_destroy(state->surface);
            state->surface = NULL;
            wl_display_flush(base->display);
        }
        test_ok();
        return true;
    }

    if (strcmp(cmd, "destroy_control") == 0) {
        if (state->tearing_control != NULL) {
            wp_tearing_control_v1_destroy(state->tearing_control);
            state->tearing_control = NULL;
            wl_display_flush(base->display);
        }
        test_ok();
        return true;
    }

    if (strcmp(cmd, "quit") == 0) {
        return false;
    }

    test_error("unknown command");
    return true;
}

void setup(struct client_state *base) {
    struct test_state *state = (struct test_state *)base;
    state->surface = NULL;
    state->tearing_manager = NULL;
    state->tearing_control = NULL;
}

void cleanup(struct client_state *base) {
    struct test_state *state = (struct test_state *)base;
    if (state->tearing_control != NULL) {
        wp_tearing_control_v1_destroy(state->tearing_control);
        state->tearing_control = NULL;
    }
    if (state->surface != NULL) {
        wl_surface_destroy(state->surface);
        state->surface = NULL;
    }
    if (state->tearing_manager != NULL) {
        wp_tearing_control_manager_v1_destroy(state->tearing_manager);
        state->tearing_manager = NULL;
    }
}

int main(void) {
    struct test_state state = {0};

    const struct client_ops ops = {
        .setup = setup,
        .registry_global = registry_handler,
        .dispatch_command = dispatch_command,
        .cleanup = cleanup,
    };

    return client_run(&state.base, &ops);
}
