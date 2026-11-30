#ifndef MENU_H
#define MENU_H

#include <stddef.h>
#include <stdint.h>

#include "../netdisk/netdisk.h"

typedef enum { MENU_FAILED, MENU_PLAY, MENU_DASHBOARD, MENU_UNLOAD_DASHBOARD } menu_choice_t;

menu_choice_t run_menu(netdisk_t *module, const char *server, uint32_t *volume, uint32_t *patch_mask,
                       uint32_t *vnic_disabled, char *error, size_t error_size);

#endif
